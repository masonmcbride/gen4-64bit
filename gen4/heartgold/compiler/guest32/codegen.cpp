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

static int fail(const Twine &Message){errs()<<"guest32-codegen: "<<Message<<'\n';return 1;}

static int frontendMain(const char *Request,const char *Report,const char *Program){
  auto Begin=std::chrono::steady_clock::now();
  auto Buffer=MemoryBuffer::getFile(Request);if(!Buffer)return fail("cannot read request");
  auto Parsed=json::parse((*Buffer)->getBuffer());
  if(!Parsed){consumeError(Parsed.takeError());return fail("invalid JSON");}
  auto *Root=Parsed->getAsObject();if(!Root)return fail("expected object");
  auto *Rows=Root->getArray("jobs");auto Workers=Root->getInteger("workers");
  if(!Rows || !Workers || *Workers<1 || *Workers>64)return fail("invalid jobs/workers");
  auto Trace=Root->getString("trace");
  auto Granularity=Root->getInteger("trace_granularity").value_or(1000);
  if(Granularity<0 || Granularity>1000000)return fail("invalid trace granularity");
  if(Trace)timeTraceProfilerInitialize(Granularity,"HeartGold source compiler");
  auto Cleanup=scope_exit([&]{if(Trace)timeTraceProfilerCleanup();});
  struct Job {std::vector<std::string> Flags;std::string Source,Output,Dep,Target,Format;size_t Group;};
  std::vector<Job> Jobs;
  std::map<std::vector<std::string>,size_t> Groups;
  std::vector<std::shared_ptr<clang::CompilerInvocation>> Bases;
  std::map<std::string,std::string> CanonicalPaths;
  auto Canonical=[&](StringRef P){
    auto Key=P.str();auto Found=CanonicalPaths.find(Key);
    if(Found!=CanonicalPaths.end())return Found->second;
    return CanonicalPaths.emplace(Key,std::filesystem::weakly_canonical(Key).string()).first->second;
  };
  std::set<std::string> Inputs{Canonical(Program),Canonical(Request),Canonical(HG_CLANG_EXECUTABLE)}, Outputs{Canonical(Report)};
  for(const auto &Row:*Rows){
    auto *O=Row.getAsObject();if(!O)return fail("expected job object");
    auto S=O->getString("source"),Out=O->getString("output"),D=O->getString("depfile");
    auto *F=O->getArray("flags");if(!S || !Out || !D || !F || F->empty())return fail("invalid source job");
    Job J;J.Source=S->str();J.Output=Out->str();J.Dep=D->str();
    J.Target=O->getString("dep_target").value_or(*Out).str();
    J.Format=O->getString("format").value_or("llvm").str();
    if(J.Format!="llvm" && J.Format!="bc")return fail("unsupported source output format");
    for(const auto &A:*F){auto V=A.getAsString();if(!V)return fail("expected flag string");J.Flags.push_back(V->str());}
    if(Canonical(J.Flags[0])!=Canonical(HG_CLANG_EXECUTABLE))return fail("frontend compiler differs from linked Clang");
    Inputs.insert(Canonical(J.Source));
    if(!Outputs.insert(Canonical(J.Output)).second || !Outputs.insert(Canonical(J.Dep)).second)return fail("duplicate frontend output owner");
    auto Key=J.Flags;Key.push_back(sys::path::extension(J.Source).str());Key.push_back(J.Format);
    auto Existing=Groups.find(Key);
    if(Existing==Groups.end()){
      clang::DiagnosticOptions Options;
      auto Diagnostics=clang::CompilerInstance::createDiagnostics(*vfs::getRealFileSystem(),Options);
      clang::driver::Driver Driver(J.Flags.front(),sys::getDefaultTargetTriple(),*Diagnostics);
      std::vector<std::string> Command=J.Flags;
      Command.insert(Command.end(),{J.Format=="bc"?"-c":"-S","-emit-llvm",J.Source,"-o",J.Output,"-MD","-MF",J.Dep});
      SmallVector<const char*> Args;for(auto &A:Command)Args.push_back(A.c_str());
      std::unique_ptr<clang::driver::Compilation> Plan(Driver.BuildCompilation(Args));
      if(!Plan || Plan->getJobs().size()!=1 || Diagnostics->hasErrorOccurred())return fail("invalid driver action");
      auto CC1=Plan->getJobs().begin()->getArguments();
      if(CC1.empty() || StringRef(CC1[0])!="-cc1")return fail("expected cc1");
      auto Base=std::make_shared<clang::CompilerInvocation>();
      if(!clang::CompilerInvocation::CreateFromArgs(*Base,ArrayRef(CC1).drop_front(),*Diagnostics,J.Flags[0].c_str()))return fail("cannot parse invocation");
      if(Base->getFrontendOpts().ProgramAction!=(J.Format=="bc"?clang::frontend::EmitBC:clang::frontend::EmitLLVM) || Base->getFrontendOpts().Inputs.size()!=1)return fail("expected source IR action");
      Base->getFrontendOpts().DisableFree=false;
      J.Group=Bases.size();Groups.emplace(Key,J.Group);Bases.push_back(Base);
    }else J.Group=Existing->second;
    Jobs.push_back(std::move(J));
  }
  if(Trace && !Outputs.insert(Canonical(*Trace)).second)return fail("duplicate trace output owner");
  for(const auto &P:Outputs)if(Inputs.count(P))return fail("frontend output overwrites an input");
  if(auto EC=sys::fs::remove(Report))return fail("cannot invalidate frontend report: "+EC.message());
  InitializeAllTargets();InitializeAllTargetMCs();InitializeAllAsmPrinters();InitializeAllAsmParsers();
  struct Result {bool Success=false;double Seconds=0;std::string Diagnostics;};
  std::vector<Result> Results(Jobs.size());std::atomic<size_t> Next{0};
  std::atomic<bool> Failed{false};std::vector<std::thread> Threads;
  for(unsigned W=0;W<std::min<size_t>(*Workers,Jobs.size());++W)Threads.emplace_back([&]{
    if(Trace)timeTraceProfilerInitialize(Granularity,"HeartGold source compiler");
    std::map<size_t,IntrusiveRefCntPtr<clang::FileManager>> Managers;
    while(!Failed){
      size_t I=Next.fetch_add(1);if(I>=Jobs.size())break;
      auto Started=std::chrono::steady_clock::now();auto &J=Jobs[I];auto &R=Results[I];
      std::optional<TimeTraceScope> Span;
      if(Trace)Span.emplace("Source frontend",J.Output);
      auto Invocation=std::make_shared<clang::CompilerInvocation>(*Bases[J.Group]);
      auto Kind=Invocation->getFrontendOpts().Inputs.front().getKind();
      Invocation->getFrontendOpts().Inputs.clear();Invocation->getFrontendOpts().Inputs.emplace_back(J.Source,Kind);
      Invocation->getFrontendOpts().OutputFile=J.Output;
      Invocation->getCodeGenOpts().MainFileName=sys::path::filename(J.Source).str();
      Invocation->getDependencyOutputOpts().OutputFile=J.Dep;
      SmallString<128> Target;clang::quoteMakeTarget(J.Target,Target);
      Invocation->getDependencyOutputOpts().Targets={Target.str().str()};
      raw_string_ostream Log(R.Diagnostics);clang::TextDiagnosticPrinter Printer(Log,Invocation->getDiagnosticOpts());
      LLVMContext Context;
      clang::CompilerInstance Compiler(Invocation);Compiler.createDiagnostics(&Printer,false);
      Compiler.setVerboseOutputStream(Log);
      auto &Manager=Managers[J.Group];
      if(Manager){Compiler.setFileManager(Manager);Compiler.setVirtualFileSystem(Manager->getVirtualFileSystemPtr());}
      else {Compiler.createVirtualFileSystem();Compiler.createFileManager();Manager=Compiler.getFileManagerPtr();}
      if(J.Format=="bc") {
        clang::EmitBCAction Action(&Context);R.Success=Compiler.ExecuteAction(Action);
      }else {
        clang::EmitLLVMAction Action(&Context);R.Success=Compiler.ExecuteAction(Action);
      }
      R.Seconds=std::chrono::duration<double>(std::chrono::steady_clock::now()-Started).count();
      if(!R.Success)Failed=true;
    }
    if(Trace)timeTraceProfilerFinishThread();
  });
  for(auto &T:Threads)T.join();
  if(Trace)if(auto E=timeTraceProfilerWrite(*Trace,""))return fail(toString(std::move(E)));
  json::Array Records;
  for(size_t I=0;I<Jobs.size();++I){
    if(!Results[I].Success){errs()<<Jobs[I].Source<<":\n"<<Results[I].Diagnostics;return fail("frontend failed");}
    Records.push_back(json::Object{{"output",Jobs[I].Output},{"seconds",Results[I].Seconds},{"stderr",Results[I].Diagnostics}});
  }
  std::error_code EC;raw_fd_ostream OS(Report,EC);if(EC)return fail("cannot write report");
  OS<<formatv("{0:2}",json::Value(json::Object{{"jobs",std::move(Records)},
    {"driver_expansions",int64_t(Bases.size())},{"seconds",std::chrono::duration<double>(std::chrono::steady_clock::now()-Begin).count()}}))<<'\n';
  OS.close();return OS.has_error()?1:0;
}


int main(int argc,char **argv){

  if(argc==4 && StringRef(argv[1])=="--frontend")return frontendMain(argv[2],argv[3],argv[0]);
  if(argc!=3)return fail("expected request and report paths");
  auto Begin=std::chrono::steady_clock::now();
  auto Buffer=MemoryBuffer::getFile(argv[1]);if(!Buffer)return fail("cannot read request");
  auto Parsed=json::parse((*Buffer)->getBuffer());
  if(!Parsed){consumeError(Parsed.takeError());return fail("invalid request JSON");}
  auto *Root=Parsed->getAsObject();if(!Root)return fail("request must be an object");
  auto *Rows=Root->getArray("jobs");auto Workers=Root->getInteger("workers");
  if(!Rows || !Workers || *Workers<1 || *Workers>64)return fail("invalid jobs/worker declaration");
  std::map<std::string,std::string> CanonicalPaths;
  auto Canonical=[&](const std::string &Path){
    auto Found=CanonicalPaths.find(Path);
    if(Found!=CanonicalPaths.end())return Found->second;
    return CanonicalPaths.emplace(Path,std::filesystem::weakly_canonical(Path).string()).first->second;
  };
  std::set<std::string> Inputs{Canonical(argv[0]),Canonical(argv[1])},Outputs{Canonical(argv[2])};
  std::vector<std::vector<std::string>> Jobs;
  std::string Clang;
  for(const auto &Row:*Rows){
    auto *Arguments=Row.getAsArray();if(!Arguments || Arguments->size()!=6)return fail("expected clang -O2 -c input -o output");
    std::vector<std::string> Command;
    for(const auto &Argument:*Arguments){
      auto Text=Argument.getAsString();
      if(!Text || Text->empty() || Text->contains('\0'))return fail("invalid command argument");
      Command.push_back(Text->str());
    }
    if(Command[1]!="-O2" || Command[2]!="-c" || Command[4]!="-o")return fail("unsupported codegen command");
    if(Clang.empty())Clang=Command[0];
    if(Command[0]!=Clang || Canonical(Clang)!=Canonical(HG_CLANG_EXECUTABLE))return fail("compiler differs from linked Clang installation");
    Inputs.insert(Canonical(Command[3]));
    if(!Outputs.insert(Canonical(Command[5])).second)return fail("duplicate output owner");
    Jobs.push_back(std::move(Command));
  }
  Inputs.insert(Canonical(HG_CLANG_EXECUTABLE));
  for(const auto &Output:Outputs)if(Inputs.count(Output))return fail("output overwrites an input");
  if(auto EC=sys::fs::remove(argv[2]))return fail("cannot invalidate report: "+EC.message());
  json::Array Records;
  if(!Jobs.empty()){
    // Expand the actual driver command once, rather than maintaining a second
    // copy of target, SDK, optimization, relocation and codegen defaults.
    clang::DiagnosticOptions Options;
    auto Diagnostics=clang::CompilerInstance::createDiagnostics(*vfs::getRealFileSystem(),Options);
    clang::driver::Driver Driver(Clang,sys::getDefaultTargetTriple(),*Diagnostics);
    SmallVector<const char*> Args;for(auto &Arg:Jobs.front())Args.push_back(Arg.c_str());
    std::unique_ptr<clang::driver::Compilation> Plan(Driver.BuildCompilation(Args));
    if(!Plan || Plan->getJobs().size()!=1 || Diagnostics->hasErrorOccurred())return fail("expected one native compiler action");
    auto CC1=Plan->getJobs().begin()->getArguments();
    if(CC1.empty() || StringRef(CC1[0])!="-cc1")return fail("expected Clang frontend options");
    auto Base=std::make_shared<clang::CompilerInvocation>();
    if(!clang::CompilerInvocation::CreateFromArgs(*Base,ArrayRef(CC1).drop_front(),*Diagnostics,Clang.c_str()))return fail("cannot parse native compiler invocation");
    if(Base->getFrontendOpts().ProgramAction!=clang::frontend::EmitObj ||
       Base->getFrontendOpts().Inputs.size()!=1 ||
       Base->getFrontendOpts().Inputs.front().getKind().getLanguage()!=clang::Language::LLVM_IR)
      return fail("expected IR-to-object action");
    // CLI cc1 exits after one module. Batch workers release each module's
    // compiler allocations normally; this changes memory lifetime, not passes.
    Base->getFrontendOpts().DisableFree=false;
    InitializeNativeTarget();InitializeNativeTargetAsmPrinter();InitializeNativeTargetAsmParser();
    struct Result {bool Success=false;double Seconds=0;std::string Diagnostics;};
    std::vector<Result> Results(Jobs.size());
    std::atomic<size_t> Next{0};std::atomic<bool> Failed{false};
    std::vector<std::thread> Threads;
    for(unsigned W=0;W<std::min<size_t>(*Workers,Jobs.size());++W)Threads.emplace_back([&]{
      LLVMContext Context;
      while(!Failed){
        size_t I=Next.fetch_add(1);if(I>=Jobs.size())break;
        auto Started=std::chrono::steady_clock::now();auto &Result=Results[I];
        auto Invocation=std::make_shared<clang::CompilerInvocation>(*Base);
        Invocation->getFrontendOpts().Inputs.clear();
        Invocation->getFrontendOpts().Inputs.emplace_back(Jobs[I][3],clang::InputKind(clang::Language::LLVM_IR));
        Invocation->getFrontendOpts().OutputFile=Jobs[I][5];
        Invocation->getCodeGenOpts().MainFileName=sys::path::filename(Jobs[I][3]).str();
        raw_string_ostream Log(Result.Diagnostics);
        clang::TextDiagnosticPrinter Printer(Log,Invocation->getDiagnosticOpts());
        clang::CompilerInstance Compiler(Invocation);Compiler.createDiagnostics(&Printer,false);
        Compiler.setVerboseOutputStream(Log);
        clang::EmitObjAction Action(&Context);
        Result.Success=Compiler.ExecuteAction(Action);
        Result.Seconds=std::chrono::duration<double>(std::chrono::steady_clock::now()-Started).count();
        if(!Result.Success)Failed=true;
      }
    });
    for(auto &Thread:Threads)Thread.join();
    if(Failed){
      for(size_t I=0;I<Jobs.size();++I)if(!Results[I].Success && !Results[I].Diagnostics.empty())
        errs()<<Jobs[I][3]<<":\n"<<Results[I].Diagnostics;
      return fail("native compilation batch failed");
    }
    for(size_t I=0;I<Jobs.size();++I)Records.push_back(json::Object{
      {"output",Jobs[I][5]},{"seconds",Results[I].Seconds},{"stderr",Results[I].Diagnostics}});
  }
  double Seconds=std::chrono::duration<double>(std::chrono::steady_clock::now()-Begin).count();
  std::error_code EC;raw_fd_ostream OS(argv[2],EC);if(EC)return fail("cannot write report");
  OS<<formatv("{0:2}",json::Value(json::Object{{"jobs",std::move(Records)},
      {"driver_expansions",Jobs.empty()?0:1},{"seconds",Seconds}}))<<'\n';
  OS.close();return OS.has_error()?1:0;
}
