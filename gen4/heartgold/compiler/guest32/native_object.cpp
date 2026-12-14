// Lightweight execution of census-approved object actions. SPDX-License-Identifier: MIT
#include "nlohmann/json.hpp"
#include <CommonCrypto/CommonDigest.h>
#include <mach/mach_time.h>
#include <spawn.h>
#include <sys/wait.h>
#include <unistd.h>
#include <cerrno>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <iterator>
#include <optional>
#include <string>
#include <vector>
using J=nlohmann::json;
namespace fs=std::filesystem;
extern char **environ;
static int fail(const std::string &s){std::cerr<<"native-object: "<<s<<'\n';return 1;}
static std::string read(const fs::path &p){
 if(p=="/dev/stdin"){std::string s{std::istreambuf_iterator<char>(std::cin),std::istreambuf_iterator<char>()};if(std::cin.bad())throw std::runtime_error("cannot read fingerprint request stream");return s;}
 std::ifstream f(p,std::ios::binary|std::ios::ate);if(!f)throw std::runtime_error("cannot read: "+p.string());
 auto n=f.tellg();if(n<0)throw std::runtime_error("invalid file extent");
 std::string s(size_t(n),'\0');f.seekg(0);if(!s.empty()&&!f.read(s.data(),s.size()))throw std::runtime_error("incomplete read: "+p.string());return s;
}
static std::string hash(const std::string &s){
 CC_SHA256_CTX c;CC_SHA256_Init(&c);
 for(size_t i=0;i<s.size();){size_t n=std::min<size_t>(s.size()-i,1u<<20);CC_SHA256_Update(&c,s.data()+i,CC_LONG(n));i+=n;}
 unsigned char bytes[32];CC_SHA256_Final(bytes,&c);constexpr char hex[]="0123456789abcdef";std::string out(64,'0');
 for(unsigned i=0;i<32;++i){out[2*i]=hex[bytes[i]>>4];out[2*i+1]=hex[bytes[i]&15];}return out;
}
static bool starts(const std::string &s,const char *p){return s.rfind(p,0)==0;}
static bool ends(const std::string &s,const char *p){size_t n=std::char_traits<char>::length(p);return s.size()>=n&&s.compare(s.size()-n,n,p)==0;}
static std::string escape(const std::string &s){std::string out;for(char c:s){if(c=='\\'||c==' '||c=='#')out+='\\';if(c=='$')out+='$';out+=c;}return out;}
static uint64_t now(){mach_timebase_info_data_t scale;mach_timebase_info(&scale);return uint64_t((__uint128_t(mach_absolute_time())*scale.numer)/scale.denom);}
static void write(const fs::path &p,const std::string &s){if(p=="/dev/stdout"){std::cout<<s;std::cout.flush();if(!std::cout)throw std::runtime_error("cannot publish fingerprint stream");return;}std::ofstream f(p,std::ios::binary);f<<s;f.close();if(!f)throw std::runtime_error("cannot publish: "+p.string());}
// Parallel content snapshots with per-file identity checks. SPDX-License-Identifier: MIT
#include <atomic>
#include <mutex>
#include <set>
#include <thread>
#include <sys/stat.h>

static J snapshotIdentity(const std::string &path) {
 struct stat s;if(stat(path.c_str(),&s))throw std::runtime_error("cannot stat proof input: "+path);
 if(!S_ISREG(s.st_mode))throw std::runtime_error("proof input is not a regular file: "+path);
 return J::array({uint64_t(s.st_dev),uint64_t(s.st_ino),int64_t(s.st_size),
   int64_t(s.st_mtimespec.tv_sec)*1000000000+s.st_mtimespec.tv_nsec,
   int64_t(s.st_ctimespec.tv_sec)*1000000000+s.st_ctimespec.tv_nsec});
}
static int fingerprintFiles(const char *input,const char *output) {
 uint64_t started=now();J request=J::parse(read(input));
 auto paths=request.at("files").get<std::vector<std::string>>();unsigned workers=request.value("workers",8u);
 if(!workers||workers>64)throw std::runtime_error("invalid fingerprint worker count");
 const J previous=request.value("previous",J::object());
 std::set<std::string> seen;
 auto destination=fs::absolute(output).lexically_normal();
 if(destination==fs::absolute(input).lexically_normal())throw std::runtime_error("proof report overwrites request");
 for(auto &path:paths)if(!seen.insert(path).second||destination==fs::absolute(path).lexically_normal())throw std::runtime_error("duplicate or overwritten proof input");
 std::vector<J> records(paths.size());std::atomic<size_t> next{0},reused{0};std::atomic<bool> failed{false};std::mutex lock;std::string error;
 std::vector<std::thread> threads;
 for(unsigned w=0;w<std::min<size_t>(workers,paths.size());++w)threads.emplace_back([&]{
  while(!failed){size_t i=next++;if(i>=paths.size())break;
   try{
    auto &path=paths[i];J before=snapshotIdentity(path);auto old=previous.find(path);
    if(old!=previous.end()&&old->is_object()&&old->value("identity",J())==before&&old->contains("sha256")&&(*old)["sha256"].is_string()){
      records[i]=*old;++reused;continue;
    }
    auto digest=hash(read(path));
    if(snapshotIdentity(path)!=before)throw std::runtime_error("input modified during proof snapshot: "+path);
    records[i]=J{{"identity",std::move(before)},{"sha256",std::move(digest)}};
   }catch(const std::exception &e){std::lock_guard<std::mutex> guard(lock);failed=true;error=e.what();return;}
  }
 });
 for(auto &thread:threads)thread.join();if(failed)throw std::runtime_error(error);
 J files=J::object();for(size_t i=0;i<paths.size();++i)files[paths[i]]=std::move(records[i]);
 write(output,J{{"files",std::move(files)},{"count",paths.size()},{"reused",size_t(reused)},
   {"seconds",double(now()-started)/1e9}}.dump()+"\n");return 0;
}


int main(int argc,char **argv){try{
 if(argc==4 && std::string(argv[1])=="--fingerprint-files")return fingerprintFiles(argv[2],argv[3]);
 if(argc<5 || (std::string(argv[1])!="--approved-object"&&std::string(argv[1])!="--approved-object-check"))return fail("expected approved-object mode, registry and compiler command");
 bool check=std::string(argv[1])=="--approved-object-check";std::vector<std::string> flags;std::string source,output,depfile;
 for(int i=3;i<argc;++i){std::string a=argv[i];
  if(a=="-o"||a=="-MF"||a=="-MT"||a=="-MQ"){
   if(i+1>=argc)return fail("missing output/dependency argument");if(a=="-o")output=argv[i+1];if(a=="-MF")depfile=argv[i+1];++i;
  }else if(a=="-c"||a=="-MD"||a=="-MMD"||a=="-MP")continue;
  else if(!starts(a,"-")&&(ends(a,".c")||ends(a,".cpp")||ends(a,".cc")))source=a;
  else flags.push_back(a);
 }
 if(source.empty()||output.empty()||flags.empty())return fail("production command lacks source/output/compiler");
 auto begin=output.find("CMakeFiles/");auto end=begin==std::string::npos?begin:output.find(".dir/",begin);
 if(end==std::string::npos)return fail("not a production object target");auto target=output.substr(begin+11,end-begin-11);
 auto approval=fs::path(argv[2]).parent_path()/"members"/hash(target+"|"+fs::absolute(source).lexically_normal().string())/"codegen.json";
 if(!fs::is_regular_file(approval))return fail("production IR approval missing; run build.sh: "+approval.string());
 auto bytes=read(approval);auto row=J::parse(bytes);
 if(row.value("native_approval_version",0)!=1)return fail("fresh native object approval required");
 if(row.at("command_flags")!=flags||row.at("command_source")!=source)return fail("changed production command requires a fresh semantic-slot census: "+source);
 bool transformed=row.at("transformed");std::string ir=row.at(transformed?"native_ir":"ir"),expected=row.at(transformed?"native_sha256":"ir_sha256");
 if(hash(read(ir))!=expected)return fail("production IR receipt changed: "+ir);
 std::vector<std::string> command{flags.front()};
 for(size_t i=1;i<flags.size();++i){auto &a=flags[i];
  if(a=="-arch"||a=="-isysroot"||a=="-target"){
   if(i+1>=flags.size())return fail("missing target option argument");command.push_back(a);command.push_back(flags[++i]);
  }else if(a=="-fPIC"||a=="-fpic"||a=="-fPIE"||a=="-fpie"||a=="-fno-pic"||a=="-fno-pie"||starts(a,"-O")||starts(a,"-g")||starts(a,"-fsanitize=")||starts(a,"-fno-sanitize=")||starts(a,"-mmacosx-version-min=")||starts(a,"-fstack-protector"))command.push_back(a);
 }
 command.insert(command.end(),{"-c",ir,"-o",output});if(check){std::cout<<J(command).dump()<<'\n';return 0;}
 std::vector<char*> args;for(auto &arg:command)args.push_back(arg.data());args.push_back(nullptr);
 pid_t child;uint64_t start=now();int error=posix_spawnp(&child,command[0].c_str(),nullptr,nullptr,args.data(),environ);
 if(error)return fail("cannot execute approved compiler: "+std::to_string(error));int status;
 while(waitpid(child,&status,0)<0){if(errno!=EINTR)return fail("cannot wait for approved compiler");}
 uint64_t finish=now();int result=WIFEXITED(status)?WEXITSTATUS(status):128+WTERMSIG(status);
 if(const char *trace=std::getenv("HEARTGOLD_RUN_TRACE")){
  const char *phase=std::getenv("HEARTGOLD_TRACE_PHASE");J record={{"start",double(start)/1e9},{"end",double(finish)/1e9},{"start_ns",start},{"end_ns",finish},{"elapsed_ns",finish-start},{"pid",child},{"parent_pid",getpid()},{"phase",phase?phase:""},{"command",command},{"directory",fs::current_path().string()},{"status",result}};
  auto path=fs::path(trace)/"subprocesses"/(std::to_string(getpid())+"-native-"+std::to_string(start)+".json");
  try{write(path,record.dump()+"\n");}catch(const std::exception &e){std::cerr<<"Build trace write failed: "<<e.what()<<'\n';}
 }
 if(result)return result;
 if(!depfile.empty()){
  std::string text=escape(output)+": "+escape(approval.string())+" "+escape(ir);
  auto inputs=row.value("codegen_inputs",J::object());
  for(auto &input:inputs.items())text+=" "+escape(input.key());write(depfile,text+"\n");
 }
 if(transformed)write(output+".semantic-slot.json",J{{"source",row.at("source")},{"native_ir",ir},{"native_sha256",expected},{"object_sha256",hash(read(output))},{"approval_sha256",hash(bytes)}}.dump()+"\n");
 return 0;
}catch(const std::exception &e){return fail(e.what());}}
