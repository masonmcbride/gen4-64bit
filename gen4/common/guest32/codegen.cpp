// Finite source/IR compiler batches using the installed Clang driver's options.
// SPDX-License-Identifier: MIT
#include "clang/Basic/CodeGenOptions.h"
#include "clang/Basic/FileManager.h"
#include "clang/Basic/MakeSupport.h"
#include "clang/CodeGen/CodeGenAction.h"
#include "clang/Driver/Compilation.h"
#include "clang/Driver/Driver.h"
#include "clang/Driver/Job.h"
#include "clang/Frontend/CompilerInstance.h"
#include "clang/Frontend/CompilerInvocation.h"
#include "clang/Frontend/TextDiagnosticPrinter.h"
#include "llvm/IR/LLVMContext.h"
#include "llvm/ADT/ScopeExit.h"
#include "llvm/Support/TimeProfiler.h"
#include "llvm/Support/FileSystem.h"
#include "llvm/Support/JSON.h"
#include "llvm/Support/MemoryBuffer.h"
#include "llvm/Support/Path.h"
#include "llvm/Support/TargetSelect.h"
#include "llvm/Support/VirtualFileSystem.h"
#include "llvm/TargetParser/Host.h"
#include <atomic>
#include <chrono>
#include <filesystem>
#include <set>
#include <map>
#include <optional>
#include <thread>
using namespace llvm;

namespace {
using Clock = std::chrono::steady_clock;
using Invocation = clang::CompilerInvocation;
using Arguments = std::vector<std::string>;

int fail(const Twine &message) {
  errs() << "guest32-codegen: " << message << '\n';
  return 1;
}

struct Job {
  Arguments flags;
  std::string source, output, depfile, target;
  clang::frontend::ActionKind action = clang::frontend::EmitObj;
  size_t group;
};

struct Result {
  std::string diagnostics;
  double seconds = 0;
  bool success = false;
};

bool readArguments(const json::Array *values, Arguments &args) {
  if (!values || values->empty()) return false;
  for (auto &value : *values) {
    auto text = value.getAsString();
    if (!text || text->empty() || text->contains('\0')) return false;
    args.push_back(text->str());
  }
  return true;
}

bool parseJob(const json::Value &row, bool frontend, Job &job) {
  if (!frontend) {
    Arguments args;
    if (!readArguments(row.getAsArray(), args) || args.size() != 6 ||
        args[1] != "-O2" || args[2] != "-c" || args[4] != "-o") return false;
    job.flags.assign(args.begin(), args.begin() + 3);
    job.source = args[3];
    job.output = args[5];
    return true;
  }
  auto obj = row.getAsObject();
  if (!obj || !readArguments(obj->getArray("flags"), job.flags)) return false;
  auto source = obj->getString("source"), output = obj->getString("output"), dep = obj->getString("depfile");
  if (!source || !output || !dep || source->empty() || output->empty() || dep->empty() ||
      source->contains('\0') || output->contains('\0') || dep->contains('\0')) return false;
  job.source = source->str();
  job.output = output->str();
  job.depfile = dep->str();
  job.target = obj->getString("dep_target").value_or(*output).str();
  auto format = obj->getString("format").value_or("llvm");
  if (format != "llvm" && format != "bc") return false;
  job.action = format == "bc" ? clang::frontend::EmitBC : clang::frontend::EmitLLVM;
  job.flags.insert(job.flags.end(), {format == "bc" ? "-c" : "-S", "-emit-llvm"});
  return true;
}

// Expand each distinct driver command once, preserving Clang's target and SDK defaults.
std::shared_ptr<Invocation> expand(const Job &job) {
  clang::DiagnosticOptions options;
  auto diagnostics = clang::CompilerInstance::createDiagnostics(*vfs::getRealFileSystem(), options);
  clang::driver::Driver driver(job.flags.front(), sys::getDefaultTargetTriple(), *diagnostics);
  SmallVector<const char *> args;
  for (auto &flag : job.flags) args.push_back(flag.c_str());
  args.append({job.source.c_str(), "-o", job.output.c_str()});
  if (!job.depfile.empty()) args.append({"-MD", "-MF", job.depfile.c_str()});
  std::unique_ptr<clang::driver::Compilation> plan(driver.BuildCompilation(args));
  if (!plan || plan->getJobs().size() != 1 || diagnostics->hasErrorOccurred()) return {};
  auto cc1 = plan->getJobs().begin()->getArguments();
  auto base = std::make_shared<Invocation>();
  if (cc1.empty() || StringRef(cc1[0]) != "-cc1" ||
      !Invocation::CreateFromArgs(*base, ArrayRef(cc1).drop_front(), *diagnostics, args.front())) return {};
  auto &opts = base->getFrontendOpts();
  if (opts.ProgramAction != job.action || opts.Inputs.size() != 1) return {};
  if (job.action == clang::frontend::EmitObj &&
      opts.Inputs.front().getKind().getLanguage() != clang::Language::LLVM_IR) return {};
  opts.DisableFree = false; // A worker must reclaim compiler allocations between jobs.
  return base;
}

using FileManager = IntrusiveRefCntPtr<clang::FileManager>;

bool compile(const Job &job, const Invocation &base, FileManager &files, LLVMContext &context, Result &result) {
  auto invocation = std::make_shared<Invocation>(base);
  auto &opts = invocation->getFrontendOpts();
  auto kind = opts.Inputs.front().getKind();
  opts.Inputs.clear();
  opts.Inputs.emplace_back(job.source, kind);
  opts.OutputFile = job.output;
  invocation->getCodeGenOpts().MainFileName = sys::path::filename(job.source).str();
  if (!job.depfile.empty()) {
    SmallString<128> target;
    clang::quoteMakeTarget(job.target, target);
    invocation->getDependencyOutputOpts().OutputFile = job.depfile;
    invocation->getDependencyOutputOpts().Targets = {target.str().str()};
  }
  raw_string_ostream log(result.diagnostics);
  clang::TextDiagnosticPrinter printer(log, invocation->getDiagnosticOpts());
  clang::CompilerInstance compiler(invocation);
  compiler.createDiagnostics(&printer, false);
  compiler.setVerboseOutputStream(log);
  if (job.action == clang::frontend::EmitObj) {
    clang::EmitObjAction action(&context);
    return compiler.ExecuteAction(action);
  }
  if (files) {
    compiler.setFileManager(files);
    compiler.setVirtualFileSystem(files->getVirtualFileSystemPtr());
  } else {
    compiler.createVirtualFileSystem();
    compiler.createFileManager();
    files = compiler.getFileManagerPtr();
  }
  if (job.action == clang::frontend::EmitBC) {
    clang::EmitBCAction action(&context);
    return compiler.ExecuteAction(action);
  }
  clang::EmitLLVMAction action(&context);
  return compiler.ExecuteAction(action);
}
} // namespace

int main(int argc, char **argv) {
  bool frontend = argc == 4 && StringRef(argv[1]) == "--frontend";
  if (!frontend && argc != 3) return fail("expected request and report paths");
  auto request = argv[argc - 2], report = argv[argc - 1];
  auto begin = Clock::now();
  auto buffer = MemoryBuffer::getFile(request);
  if (!buffer) return fail("cannot read request");
  auto parsed = json::parse((*buffer)->getBuffer());
  if (!parsed) return fail(toString(parsed.takeError()));
  auto root = parsed->getAsObject();
  if (!root) return fail("expected object");
  auto rows = root->getArray("jobs");
  auto workers = root->getInteger("workers");
  if (!rows || !workers || *workers < 1 || *workers > 64) return fail("invalid jobs/workers");
  bool reportFailures = frontend && root->getBoolean("report_failures").value_or(false);
  auto trace = root->getString("trace");
  auto granularity = root->getInteger("trace_granularity").value_or(1000);
  if (granularity < 0 || granularity > 1000000) return fail("invalid trace granularity");

  std::vector<Job> jobs;
  std::vector<std::shared_ptr<Invocation>> bases;
  std::map<Arguments, size_t> groups;
  std::map<std::string, std::string> paths;
  auto canonical = [&](StringRef path) {
    auto [entry, added] = paths.try_emplace(path.str());
    if (added) entry->second = std::filesystem::weakly_canonical(entry->first).string();
    return entry->second;
  };
  auto clang = canonical(GEN4_CLANG_EXECUTABLE);
  std::set<std::string> inputs{canonical(argv[0]), canonical(request), clang}, outputs{canonical(report)};
  for (const auto &row : *rows) {
    auto &job = jobs.emplace_back();
    if (!parseJob(row, frontend, job)) return fail("invalid compiler job");
    if (canonical(job.flags.front()) != clang || (!frontend && job.flags != jobs.front().flags))
      return fail("compiler differs from linked Clang installation");
    inputs.insert(canonical(job.source));
    if (!outputs.insert(canonical(job.output)).second ||
        (frontend && !outputs.insert(canonical(job.depfile)).second)) return fail("duplicate output owner");
    auto key = job.flags;
    if (frontend) key.push_back(sys::path::extension(job.source).str());
    auto [group, added] = groups.emplace(std::move(key), bases.size());
    if (added && !bases.emplace_back(expand(job))) return fail("invalid driver action");
    job.group = group->second;
  }
  if (trace && !outputs.insert(canonical(*trace)).second) return fail("duplicate trace output owner");
  for (auto &path : outputs)
    if (inputs.count(path)) return fail("output overwrites an input");
  if (auto ec = sys::fs::remove(report)) return fail("cannot invalidate report: " + ec.message());

  InitializeAllTargets();
  InitializeAllTargetMCs();
  InitializeAllAsmPrinters();
  InitializeAllAsmParsers();
  auto startTrace = [&] { if (trace) timeTraceProfilerInitialize(granularity, "Gen4 source compiler"); };
  startTrace();
  auto cleanup = scope_exit([&] { if (trace) timeTraceProfilerCleanup(); });
  std::vector<Result> results(jobs.size());
  std::atomic<size_t> next{0};
  std::atomic<bool> failed{false};
  auto worker = [&] {
    startTrace();
    std::vector<FileManager> files(bases.size());
    LLVMContext native;
    while (!failed) {
      auto i = next.fetch_add(1);
      if (i >= jobs.size()) break;
      auto started = Clock::now();
      auto &job = jobs[i];
      auto &result = results[i];
      std::optional<TimeTraceScope> span;
      if (trace) span.emplace("Source frontend", job.output);
      std::optional<LLVMContext> source;
      auto &context = frontend ? source.emplace() : native;
      result.success = compile(job, *bases[job.group], files[job.group], context, result);
      result.seconds = std::chrono::duration<double>(Clock::now() - started).count();
      if (!result.success && !reportFailures) failed = true;
    }
    if (trace) timeTraceProfilerFinishThread();
  };
  std::vector<std::thread> threads;
  for (size_t i = 0; i < std::min<size_t>(*workers, jobs.size()); ++i) threads.emplace_back(worker);
  for (auto &thread : threads) thread.join();
  if (trace)
    if (auto error = timeTraceProfilerWrite(*trace, "")) return fail(toString(std::move(error)));

  json::Array records;
  for (size_t i = 0; i < jobs.size(); ++i) {
    auto &result = results[i];
    if (!result.success && !result.diagnostics.empty() && !reportFailures)
      errs() << jobs[i].source << ":\n" << result.diagnostics;
    records.push_back(json::Object{{"output", jobs[i].output}, {"seconds", result.seconds},
                                   {"returncode", result.success ? 0 : 1}, {"stderr", result.diagnostics}});
  }
  if (failed) return fail("compiler batch failed");
  std::error_code ec;
  raw_fd_ostream os(report, ec);
  if (ec) return fail("cannot write report");
  json::Object data{{"jobs", std::move(records)}, {"driver_expansions", int64_t(bases.size())},
                    {"seconds", std::chrono::duration<double>(Clock::now() - begin).count()}};
  os << formatv("{0:2}", json::Value(std::move(data))) << '\n';
  os.close();
  return os.has_error() ? 1 : 0;
}
