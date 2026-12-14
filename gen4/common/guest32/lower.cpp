// Guest32 sequential-RAM IR compiler. SPDX-License-Identifier: MIT
// Input is unoptimized, 32-bit Clang IR. Output uses a private native ABI:
// guest pointers become i32 offsets; the first argument is the host RAM base.
#include "llvm/ADT/MapVector.h"
#include "llvm/ADT/PostOrderIterator.h"
#include "llvm/IR/IRBuilder.h"
#include "llvm/IR/Module.h"
#include "llvm/TargetParser/Triple.h"
#include "llvm/IRReader/IRReader.h"
#include "llvm/IR/Verifier.h"
#include "llvm/Support/SourceMgr.h"
#include "llvm/Support/FileSystem.h"
#include "llvm/Transforms/Utils/PromoteMemToReg.h"
#include "llvm/IR/Dominators.h"
#include "llvm/IR/StructuralHash.h"
#include "llvm/IR/DebugInfo.h"
#include "llvm/Analysis/ValueTracking.h"
#include <map>
#include <functional>
#include <optional>
#include <chrono>
using namespace llvm;

[[noreturn]] static void reject(const Twine &S) {
  errs() << "guest32: unsupported: " << S << '\n'; exit(1);
}
static Type *valueType(Type *T) {
  if (auto *P = dyn_cast<PointerType>(T)) {
    if (P->getAddressSpace()) reject("nondefault address space");
    return Type::getInt32Ty(T->getContext());
  }
  if (T->isIntegerTy() || T->isFloatingPointTy() || T->isVoidTy()) return T;
  if(auto *A=dyn_cast<ArrayType>(T))return ArrayType::get(valueType(A->getElementType()),A->getNumElements());
  if(auto *S=dyn_cast<StructType>(T)){
    SmallVector<Type*> Fields;for(Type *F:S->elements())Fields.push_back(valueType(F));
    return StructType::get(T->getContext(),Fields,S->isPacked());
  }
  reject("aggregate/vector value or call ABI");
}
// Guest compiler ABI, image and rule contracts. SPDX-License-Identifier: MIT

// abi.h
// Compile-time typed boundaries. No dynamic import table. SPDX-License-Identifier: MIT
#include "llvm/Support/JSON.h"
#include "llvm/Support/MemoryBuffer.h"
#include <set>

struct BoundaryType {
  std::string type, role;
  uint32_t bytes = 0;
  int bytesArg = -1, aliasArg = -1;
  bool nullable = false;
};
struct Boundary {
  std::string native;
  int64_t entryOwner = -1;
  std::vector<BoundaryType> args;
  BoundaryType result;
};
struct Placement { uint32_t offset, size; };

class ABI {
  static void keys(const json::Object &O, std::initializer_list<StringRef> Allowed) {
    for (const auto &K : O) {
      bool Found = false; for (StringRef A : Allowed) if (StringRef(K.first) == A) Found = true;
      if (!Found) reject("unknown ABI key " + K.first);
    }
  }
  static std::string str(const json::Object &O, StringRef K) {
    auto S = O.getString(K); if (!S) reject("missing ABI string " + K); return S->str();
  }
  static uint32_t number(const json::Object &O, StringRef K) {
    auto N = O.getInteger(K); if (!N || *N < 0 || *N > UINT32_MAX) reject("invalid ABI number " + K);
    return (uint32_t)*N;
  }
  static BoundaryType type(const json::Value &V, bool Result) {
    auto *O = V.getAsObject(); if (!O) reject("ABI type must be object");
    keys(*O, {"type", "role", "bytes", "bytes_arg", "argument", "nullable"});
    BoundaryType T; T.type = str(*O, "type");
    if (T.type != "ptr") {
      if (O->size() != 1 || (T.type != "i32" && T.type != "i64" &&
          T.type != "f32" && T.type != "f64" && !(Result && T.type == "void")))
        reject("unsupported ABI scalar/type " + T.type);
      return T;
    }
    T.role = str(*O, "role");
    if (Result ? (T.role != "alias" && T.role != "owned") :
                 (T.role != "borrow" && T.role != "consume")) reject("ABI pointer ownership role");
    auto Nullable = O->getBoolean("nullable"); if (!Nullable) reject("ABI pointer needs nullable boolean");
    T.nullable = *Nullable;
    if (bool(O->get("bytes")) == bool(O->get("bytes_arg"))) reject("ABI pointer needs exactly one extent");
    if (O->get("bytes")) T.bytes = number(*O, "bytes");
    else {
      uint32_t N = number(*O,"bytes_arg"); if (N > INT32_MAX) reject("extent argument overflow"); T.bytesArg = N;
    }
    if (T.role == "alias") {
      uint32_t N = number(*O,"argument"); if (N > INT32_MAX) reject("alias argument overflow"); T.aliasArg = N;
    }
    else if (O->get("argument")) reject("argument only valid on alias result");
    return T;
  }
  static void signatures(const json::Object *O, std::map<std::string, Boundary> &Dest) {
    if (!O) return;
    for (const auto &Entry : *O) {
      auto *S = Entry.second.getAsObject(); if (!S) reject("ABI function must be object");
      keys(*S, {"native", "args", "result", "entry_owner"});
      Boundary B; B.native = str(*S, "native");
      if(S->get("entry_owner"))B.entryOwner=number(*S,"entry_owner");
      if (B.native.empty()) reject("empty native symbol");
      auto *Args = S->getArray("args"); auto *Ret = S->get("result");
      if (!Args || !Ret) reject("missing ABI arguments/result");
      for (const auto &A : *Args) B.args.push_back(type(A, false));
      B.result = type(*Ret, true);
      auto Check = [&](const BoundaryType &T) {
        if (T.bytesArg >= 0 && ((size_t)T.bytesArg >= B.args.size() || B.args[T.bytesArg].type != "i32"))
          reject("extent must reference an i32 argument");
        if (T.aliasArg >= 0 && ((size_t)T.aliasArg >= B.args.size() || B.args[T.aliasArg].type != "ptr"))
          reject("alias must reference pointer argument");
      };
      for (const auto &A : B.args) Check(A); Check(B.result);
      Dest.emplace(Entry.first.str(), std::move(B));
    }
  }
public:
  std::map<std::string, Boundary> calls, exports;
  std::map<std::string, Placement> globals;
  std::map<std::string, uint32_t> absoluteSymbols;
  static Type *nativeType(LLVMContext &C, const BoundaryType &T) {
    if (T.type == "ptr") return PointerType::getUnqual(C);
    if (T.type == "void") return Type::getVoidTy(C);
    if (T.type == "i32") return Type::getInt32Ty(C);
    if (T.type == "i64") return Type::getInt64Ty(C);
    if (T.type == "f32") return Type::getFloatTy(C);
    if (T.type == "f64") return Type::getDoubleTy(C);
    reject("unknown ABI type");
  }
  static FunctionType *nativeSignature(LLVMContext &C, const Boundary &S) {
    SmallVector<Type *> A{PointerType::getUnqual(C)};
    for (const auto &T : S.args) A.push_back(nativeType(C, T));
    return FunctionType::get(nativeType(C, S.result), A, false);
  }
  static void checkGuest(const Function &F, const Boundary &S) {
    if (F.isVarArg() || F.arg_size() != S.args.size() || F.getCallingConv() != CallingConv::C)
      reject("guest ABI signature: " + F.getName());
    if (F.getReturnType() != nativeType(F.getContext(), S.result)) reject("guest ABI return: " + F.getName());
    unsigned I = 0; for (const Argument &A : F.args()) {
      if (A.getType() != nativeType(F.getContext(), S.args[I++]) || A.hasByValAttr() || A.hasStructRetAttr())
        reject("guest ABI argument: " + F.getName());
    }
  }
  void read(StringRef Path, Module &Native) {
    auto Buffer = MemoryBuffer::getFile(Path); if (!Buffer) reject("cannot read ABI manifest");
    auto Parsed = json::parse((*Buffer)->getBuffer());
    if (!Parsed) { consumeError(Parsed.takeError()); reject("invalid ABI JSON"); }
    auto *Root = Parsed->getAsObject(); if (!Root) reject("ABI root must be object");
    readObject(*Root);
    validate(Native);
  }
  void readObject(const json::Object &Object) {
    const auto *Root = &Object;
    keys(*Root, {"version", "calls", "exports", "globals", "absolute_symbols"});
    if (Root->getInteger("version") != 1) reject("ABI version");
    for (StringRef K : {"calls","exports","globals","absolute_symbols"})
      if (Root->get(K) && !Root->getObject(K)) reject("ABI section must be object: " + K);
    signatures(Root->getObject("calls"), calls); signatures(Root->getObject("exports"), exports);
    if (auto *A = Root->getObject("absolute_symbols")) for (const auto &Entry : *A)
      absoluteSymbols.emplace(Entry.first.str(), number(*A, Entry.first));
    if (auto *G = Root->getObject("globals")) for (const auto &Entry : *G) {
      auto *O = Entry.second.getAsObject(); if (!O) reject("global placement must be object");
      keys(*O, {"offset", "size"});
      Placement P{number(*O, "offset"), number(*O, "size")};
      if (P.offset < 4096 || !P.size || (uint64_t)P.offset+P.size > UINT32_MAX) reject("invalid global placement");
      globals.emplace(Entry.first.str(), P);
    }
    for (const auto &A : absoluteSymbols)
      if (globals.count(A.first)) reject("absolute symbol also has storage: " + A.first);
  }
  void validate(Module &Native) const {
    for (const auto &E : calls) {
      if(E.second.entryOwner>=0)reject("entry_owner is only valid on native exports");
      Function *F = Native.getFunction(E.second.native);
      if (!F || F->getFunctionType() != nativeSignature(Native.getContext(), E.second) ||
          F->getCallingConv() != CallingConv::C) reject("native ABI signature: " + E.second.native);
    }
    for (const auto &E : exports) {
      Function *F = Native.getFunction(E.second.native);
      if (!F || F->getFunctionType() != nativeSignature(Native.getContext(), E.second) ||
          F->getCallingConv() != CallingConv::C) reject("native callback ABI signature: " + E.second.native);
    }
  }
};

// These helpers also guard callbacks; no host address is truncated into a word.
static Value *runtime(IRBuilder<> &B, Module &M, StringRef Name, Type *Ret, ArrayRef<Value *> Args) {
  SmallVector<Type *> Types; for (Value *A : Args) Types.push_back(A->getType());
  return B.CreateCall(M.getOrInsertFunction(Name, FunctionType::get(Ret, Types, false)), Args);
}
static Value *extent(IRBuilder<> &B, const BoundaryType &T, ArrayRef<Value *> Args) {
  return T.bytesArg >= 0 ? Args[T.bytesArg] : B.getInt32(T.bytes);
}
static Value *decode(IRBuilder<> &B, Module &M, Value *Base, Value *Offset, const BoundaryType &T, ArrayRef<Value *> Args) {
  return runtime(B, M, "g32_resolve", B.getPtrTy(), {Base, Offset, extent(B,T,Args), B.getInt32(T.nullable)});
}
static Value *encode(IRBuilder<> &B, Module &M, Value *Base, Value *Pointer, const BoundaryType &T, ArrayRef<Value *> Args) {
  return runtime(B, M, "g32_encode", B.getInt32Ty(), {Base, Pointer, extent(B,T,Args), B.getInt32(T.nullable)});
}
static void postconditions(IRBuilder<> &B, Module &M, Value *Base, const Boundary &S,
                           ArrayRef<Value *> Args, Value *Result, Value *Epoch) {
  for (unsigned I = 0; I < S.args.size(); ++I) if (S.args[I].role == "consume")
    runtime(B,M,"g32_check_consumed",B.getVoidTy(),{Base,Args[I]});
  if (S.result.type == "ptr") {
    if (S.result.role == "owned") runtime(B,M,"g32_check_owned",B.getVoidTy(),{Base,Result,Epoch});
    else runtime(B,M,"g32_check_alias",B.getVoidTy(),{Base,Result,Args[S.result.aliasArg]});
  }
}
static Value *bridgeCall(IRBuilder<> &B,Module &M,Value *Base,const Boundary &S,ArrayRef<Value*> GuestArgs){
  if(GuestArgs.size()!=S.args.size())reject("typed boundary argument count");
  SmallVector<Value*> NativeArgs{Base};
  Value *Epoch=S.result.role=="owned"?runtime(B,M,"g32_epoch",B.getInt64Ty(),{Base}):nullptr;
  for(unsigned I=0;I<S.args.size();++I)NativeArgs.push_back(S.args[I].type=="ptr"?decode(B,M,Base,GuestArgs[I],S.args[I],GuestArgs):GuestArgs[I]);
  Value *R=B.CreateCall(M.getOrInsertFunction(S.native,ABI::nativeSignature(M.getContext(),S)),NativeArgs);
  if(S.result.type=="ptr")R=encode(B,M,Base,R,S.result,GuestArgs);
  postconditions(B,M,Base,S,GuestArgs,R,Epoch);return R;
}

// image.h
// Symbol identity and constants in a relocatable guest image. MIT
#include "llvm/ADT/StringMap.h"
#include <memory>
#include "llvm/IR/Operator.h"
#include "llvm/IR/IntrinsicInst.h"
#include "llvm/IR/Intrinsics.h"
static Function *directCallee(const CallBase &Call){return dyn_cast<Function>(Call.getCalledOperand()->stripPointerCasts());}
static std::string typeText(Type *T){std::string S;raw_string_ostream OS(S);T->print(OS);return S;}
static json::Value describeType(Type *T){
  if(auto *A=dyn_cast<ArrayType>(T))return json::Object{{"array",(int64_t)A->getNumElements()},{"element",describeType(A->getElementType())}};
  if(auto *S=dyn_cast<StructType>(T)){json::Array E;for(Type *T:S->elements())E.push_back(describeType(T));return json::Object{{"struct",std::move(E)}};}
  return typeText(T);
}
// Context-free signature shapes are decoded once with the image snapshot.
// Only LLVM's interned types are materialized in the calling worker's context.
struct ImageType {
  enum Kind { Void, Pointer, Float, Double, Integer, Array, Struct } kind;
  uint64_t extent=0;
  std::vector<ImageType> children;
  static ImageType read(const json::Value &V){
    if(auto S=V.getAsString()){
      if(*S=="void")return {Void};if(*S=="ptr")return {Pointer};
      if(*S=="float")return {Float};if(*S=="double")return {Double};
      unsigned N=0;
      if(S->starts_with("i") && !S->drop_front().getAsInteger(10,N) && N && N<=IntegerType::MAX_INT_BITS)
        return {Integer,N};
    }
    if(auto *O=V.getAsObject()){
      if(auto N=O->getInteger("array")){
        auto *Element=O->get("element");
        if(*N<0 || !Element)reject("image array signature");
        return {Array,(uint64_t)*N,{read(*Element)}};
      }
      if(auto *A=O->getArray("struct")){
        ImageType T{Struct};for(const auto &E:*A)T.children.push_back(read(E));return T;
      }
    }
    reject("unsupported image signature type");
  }
  Type *get(LLVMContext &C) const {
    switch(kind){
      case Void:return Type::getVoidTy(C);
      case Pointer:return PointerType::getUnqual(C);
      case Float:return Type::getFloatTy(C);
      case Double:return Type::getDoubleTy(C);
      case Integer:return IntegerType::get(C,extent);
      case Array:return ArrayType::get(children.front().get(C),extent);
      case Struct:{SmallVector<Type*> Fields;for(const auto &E:children)Fields.push_back(E.get(C));return StructType::get(C,Fields);}
    }
    llvm_unreachable("image signature kind");
  }
};
struct ImageSignature {
  ImageType result;
  std::vector<ImageType> params;
  bool varargs;
  FunctionType *get(LLVMContext &C) const {
    SmallVector<Type*> Args;for(const auto &T:params)Args.push_back(T.get(C));
    return FunctionType::get(result.get(C),Args,varargs);
  }
};
static std::string symbolKey(const GlobalValue &G){
  return G.hasLocalLinkage()?G.getParent()->getSourceFileName()+"|"+G.getName().str():G.getName().str();
}
static bool sourceInlineDefinition(const Function &F,bool Local){
  if(F.isDeclaration() || !F.hasLinkOnceODRLinkage() || F.hasComdat())return false;
  auto *SP=F.getSubprogram();if(!SP || !SP->getLine())return false;
  std::string Origin=(SP->getDirectory()+"/"+SP->getFilename()).str();
  StringRef Source=F.getParent()->getSourceFileName();
  if(Local && (Origin!=Source || !(Source.ends_with(".cpp") || Source.ends_with(".cc") || Source.ends_with(".cxx"))))return false;
  auto File=MemoryBuffer::getFile(Origin);if(!File)return false;
  StringRef Text=(*File)->getBuffer();unsigned Line=1;
  while(Line<SP->getLine() && Text.contains('\n')){Text=Text.split('\n').second;++Line;}
  Text=Text.split('\n').first.ltrim();
  if(Line!=SP->getLine())return false;
  StringRef Explicit=Text;
  bool Inline=Explicit.consume_front("inline") && !Explicit.empty() &&
              (Explicit.front()==' ' || Explicit.front()=='\t');
  // C++ definitions at their in-class declaration are implicitly inline.
  // Out-of-class definitions, headers and qualified same-line definitions
  // are excluded; merely having a class scope is not sufficient evidence.
  auto *Class=dyn_cast<DICompositeType>(SP->getScope());
  auto *Declaration=SP->getDeclaration();
  bool InClass=Class && !Class->isForwardDecl() && Declaration &&
      Declaration->getLine()==SP->getLine() && Declaration->getFile()==SP->getFile() &&
      Declaration->getScope()==SP->getScope() && !Text.split('(').first.contains("::");
  bool Generated=Class && SP->isArtificial() && Declaration &&
      Declaration->getScope()==SP->getScope() && Class->getFile()==SP->getFile();
  StringRef Friend=Text;
  bool FriendDefinition=Friend.consume_front("friend") && !Friend.empty() &&
      (Friend.front()==' ' || Friend.front()=='\t');
  if(!Inline && !InClass && !Generated && !FriendDefinition)return false;
  return true;
}
static bool privateInlineEligible(const Function &F){
  if(!sourceInlineDefinition(F,false))return false;
  StringRef Source=F.getParent()->getSourceFileName();
  if(!(Source.ends_with(".cpp") || Source.ends_with(".cc") || Source.ends_with(".cxx")))return false;
  for(const Use &U:F.uses()){
    auto *Call=dyn_cast<CallBase>(U.getUser());
    if(!Call || &U!=&Call->getCalledOperandUse())return false;
  }
  return true;
}
struct CodeSymbol {
  uint32_t address;
  std::string key,name,source,native;
  std::shared_ptr<const ImageSignature> signature;
  FunctionType *type(LLVMContext &C) const { return signature->get(C); }
  bool local, signReturn, addressTaken, definition,coalesce;
  std::vector<bool> used;
  bool returnsTwice=false,noReturn=false,executable=true,nativeBoundary=false;
  std::string returnHook;
  std::vector<unsigned> returnArguments;
  // Optional original overlay owner; absent for resident/legacy catalogs.
  int64_t overlayOwner=-1;
};
struct RegisterEdge {
  std::string source,function,target,previous,mode; unsigned line,argument,offset,resultBytes;
  std::string global;
};
// A dictionary of field names plus fixed-width rows avoids reparsing identical
// object keys for every code identity. Object catalogs retain their original
// representation; both forms feed the same semantic validation below.
struct CodeRecord {
  const json::Object *object=nullptr;
  const json::Array *row=nullptr;
  const StringMap<unsigned> &fields;
  uint64_t present=0;
  CodeRecord(const json::Value &V,const StringMap<unsigned> &Fields)
      : fields(Fields) {
    if(fields.empty()){
      object=V.getAsObject();if(!object)reject("image code record object");
    }else{
      row=V.getAsArray();
      if(!row || row->size()!=fields.size()+1)reject("image code row width");
      auto Mask=(*row)[0].getAsInteger();
      if(!Mask || *Mask<0 || (uint64_t)*Mask>>fields.size())reject("image code row presence mask");
      present=*Mask;
    }
  }
  const json::Value *get(StringRef Key) const {
    if(object)return object->get(Key);
    auto Field=fields.find(Key);
    if(Field==fields.end() || !(present&(uint64_t(1)<<Field->second)))return nullptr;
    return &(*row)[Field->second+1];
  }
  std::optional<int64_t> getInteger(StringRef K) const {auto *V=get(K);return V?V->getAsInteger():std::nullopt;}
  std::optional<bool> getBoolean(StringRef K) const {auto *V=get(K);return V?V->getAsBoolean():std::nullopt;}
  std::optional<StringRef> getString(StringRef K) const {auto *V=get(K);return V?V->getAsString():std::nullopt;}
  const json::Array *getArray(StringRef K) const {auto *V=get(K);return V?V->getAsArray():nullptr;}
};
struct Image {
  bool directCallsOnly=false;
  std::map<std::string,std::string> dispatchOwners;
  std::string dispatcherImage;
  std::vector<RegisterEdge> registerEdges;
  StringMap<StringMap<std::vector<unsigned>>> registerByFunction;
  std::vector<std::string> callbackKeys;
  ArrayRef<unsigned> edgesFor(StringRef Source,StringRef Function) const {
    auto Unit=registerByFunction.find(Source);
    if(Unit==registerByFunction.end())return {};
    auto Found=Unit->second.find(Function);
    return Found==Unit->second.end()?ArrayRef<unsigned>():ArrayRef<unsigned>(Found->second);
  }
  std::map<std::string,CodeSymbol> codes;
  void read(StringRef Path){
    auto B=MemoryBuffer::getFile(Path);if(!B)reject("image catalog file");
    StringRef Bytes=(*B)->getBuffer();if(Bytes.consume_front("HGCAT1\n")){readBinary(Bytes);return;}
    auto J=json::parse(Bytes);if(!J){consumeError(J.takeError());reject("image catalog JSON");}
    directCallsOnly=J->getAsObject()->getBoolean("direct_calls_only").value_or(false);
    dispatcherImage=J->getAsObject()->getString("dispatcher_image").value_or("").str();
    if(auto *Owners=J->getAsObject()->getObject("dispatch_owners"))for(const auto &Pair:*Owners){
      auto Owner=Pair.second.getAsString();
      if(!Owner || dispatcherImage.empty())reject("indirect dispatch ownership contract");
      dispatchOwners.emplace(Pair.first.str(),Owner->str());
    }
    if(auto *E=J->getAsObject()->getArray("register_edges"))for(auto &V:*E){auto &O=*V.getAsObject();
      registerEdges.push_back({O.getString("source")->str(),O.getString("function")->str(),O.getString("target")->str(),O.getString("previous").value_or("").str(),O.getString("mode")->str(),(unsigned)*O.getInteger("line"),(unsigned)O.getInteger("argument").value_or(0),(unsigned)O.getInteger("offset").value_or(0),(unsigned)O.getInteger("result_bytes").value_or(0),O.getString("global").value_or("").str()});
    }
    StringMap<unsigned> Fields;
    if(auto *FieldValue=J->getAsObject()->get("code_fields")){
      auto *Names=FieldValue->getAsArray();
      if(!Names || Names->empty() || Names->size()>63)reject("image code field dictionary");
      for(const auto &Name:*Names){
        auto Key=Name.getAsString();
        if(!Key || !Fields.try_emplace(*Key,Fields.size()).second)reject("image code field dictionary");
      }
    }
    auto *A=J->getAsObject()->getArray("codes");if(!A)reject("image code catalog");
    std::map<uint32_t,std::string> Addresses;
    for(auto &V:*A){CodeRecord O(V,Fields);std::vector<ImageType> Args;
      auto Address=O.getInteger("address");
      if(!Address || *Address<0 || (uint64_t)*Address>UINT32_MAX)
        reject("guest code identity is not a 32-bit value");
      // Direct-only header definitions have no pointer identity assigned yet.
      // Zero is not an executable callback identity or permission to invent one.
      if(!*Address && O.getBoolean("address_taken").value_or(false))
        reject("addressable guest code identity must be nonzero");
      for(auto &T:*O.getArray("params"))Args.push_back(ImageType::read(T));
      CodeSymbol S{(uint32_t)*O.getInteger("address"),O.getString("key")->str(),O.getString("name")->str(),O.getString("source")->str(),O.getString("native")->str(),
        std::make_shared<ImageSignature>(ImageSignature{ImageType::read(*O.get("return")),std::move(Args),O.getBoolean("varargs").value_or(false)}),O.getBoolean("local").value_or(false),O.getBoolean("sign_return").value_or(false),O.getBoolean("address_taken").value_or(false),O.getBoolean("definition").value_or(false),O.getBoolean("coalesce").value_or(false),{}};
      S.used.push_back(true);
      S.returnsTwice=O.getBoolean("returns_twice").value_or(false);
      S.noReturn=O.getBoolean("noreturn").value_or(false);
      S.executable=O.getBoolean("executable").value_or(true);
      if(O.get("overlay_owner")){
        auto Owner=O.getInteger("overlay_owner");
        if(!Owner || *Owner<0 || (uint64_t)*Owner>UINT32_MAX)
          reject("invalid guest callback overlay owner");
        S.overlayOwner=*Owner;
      }
      S.returnHook=O.getString("return_hook").value_or("").str();
      if(auto *Arguments=O.getArray("return_arguments"))for(auto &V:*Arguments){
        auto Index=V.getAsInteger();if(!Index || *Index<0 || (uint64_t)*Index>=S.signature->params.size())reject("return hook argument index");
        S.returnArguments.push_back(*Index);
      }
      if(auto *U=O.getArray("used_flat"))for(auto &V:*U)S.used.push_back(V.getAsBoolean().value_or(true));
      if(codes.count(S.key))reject("duplicate guest code key: "+S.key);
      if(S.address){
        auto Prior=Addresses.find(S.address);
        if(Prior!=Addresses.end())reject("duplicate guest code identity: "+Prior->second+" / "+S.key);
        Addresses.emplace(S.address,S.key);
      }
      codes.emplace(S.key,std::move(S));
    }
    prepareIndexes();
  }
  void prepareIndexes(){
    registerByFunction.clear();callbackKeys.clear();
    for(unsigned I=0;I<registerEdges.size();++I){
      const auto &E=registerEdges[I];registerByFunction[E.source][E.function].push_back(I);
    }
    for(const auto &Pair:codes)if(Pair.second.addressTaken && Pair.second.executable)
      callbackKeys.push_back(Pair.first);
  }
  void readBinary(StringRef Bytes){
    auto Need=[&](uint64_t N){if(N>Bytes.size())reject("truncated binary image catalog");};
    auto U32=[&](){Need(4);uint32_t V=0;for(unsigned I=0;I<4;++I)V|=uint32_t(uint8_t(Bytes[I]))<<(8*I);Bytes=Bytes.drop_front(4);return V;};
    auto U64=[&](){uint64_t L=U32();return L|(uint64_t(U32())<<32);};
    auto Count=[&](unsigned Width){uint32_t N=U32();if(N>Bytes.size()/Width)reject("binary image table extent");return N;};
    uint32_t Flags=U32(),Dispatcher=U32();if(Flags>1)reject("binary image flags");directCallsOnly=Flags;
    std::vector<std::string> Strings;
    for(uint32_t N=Count(4);N;--N){uint32_t Size=U32();Need(Size);Strings.push_back(Bytes.take_front(Size).str());Bytes=Bytes.drop_front(Size);}
    auto Text=[&](uint32_t I)->const std::string&{if(I>=Strings.size())reject("binary image string index");return Strings[I];};
    dispatcherImage=Text(Dispatcher);
    std::vector<std::vector<uint32_t>> Lists;
    for(uint32_t N=Count(4);N;--N){std::vector<uint32_t> L;for(uint32_t K=Count(4);K;--K)L.push_back(U32());Lists.push_back(std::move(L));}
    auto List=[&](uint32_t I)->const std::vector<uint32_t>&{if(I>=Lists.size())reject("binary image list index");return Lists[I];};
    std::vector<ImageType> Types;
    std::vector<uint64_t> Weights;uint64_t Budget=Bytes.size();
    for(uint32_t N=Count(16);N;--N){
      uint32_t Kind=U32();uint64_t Extent=U64();const auto &Children=List(U32());
      if(Kind>ImageType::Struct)reject("binary image type kind");
      if((Kind==ImageType::Array && Children.size()!=1) ||
         (Kind!=ImageType::Array && Kind!=ImageType::Struct && !Children.empty()) ||
         (Kind==ImageType::Integer && (!Extent || Extent>IntegerType::MAX_INT_BITS)) ||
         (Kind!=ImageType::Integer && Kind!=ImageType::Array && Extent))reject("binary image type shape");
      ImageType T{ImageType::Kind(Kind),Extent};uint64_t Weight=1;
      for(uint32_t I:Children){if(I>=Types.size() || Weights[I]>Budget-std::min(Budget,Weight))reject("binary image type reference");Weight+=Weights[I];}
      if(Weight>Budget)reject("binary image type expansion");Budget-=Weight;
      for(uint32_t I:Children)T.children.push_back(Types[I]);
      Types.push_back(std::move(T));Weights.push_back(Weight);
    }
    auto TypeAt=[&](uint32_t I)->const ImageType&{if(I>=Types.size())reject("binary image type index");return Types[I];};
    std::vector<std::shared_ptr<const ImageSignature>> Signatures;
    for(uint32_t N=Count(12);N;--N){
      ImageSignature S{TypeAt(U32()),{},false};const auto &Params=List(U32());uint32_t Varargs=U32();if(Varargs>1)reject("binary image varargs");S.varargs=Varargs;
      for(uint32_t I:Params)S.params.push_back(TypeAt(I));
      Signatures.push_back(std::make_shared<ImageSignature>(std::move(S)));
    }
    std::map<uint32_t,std::string> Addresses;
    for(uint32_t N=Count(48);N;--N){
      CodeSymbol S{};S.address=U32();S.key=Text(U32());S.name=Text(U32());S.source=Text(U32());S.native=Text(U32());
      uint32_t Signature=U32(),F=U32();if(Signature>=Signatures.size() || F>255)reject("binary image code flags/signature");
      S.signature=Signatures[Signature];S.local=F&1;S.signReturn=F&2;S.addressTaken=F&4;S.definition=F&8;S.coalesce=F&16;
      S.returnsTwice=F&32;S.noReturn=F&64;S.executable=F&128;S.returnHook=Text(U32());
      for(uint32_t B:List(U32())){if(B>1)reject("binary image argument use");S.used.push_back(B);}
      if(S.used.empty() || !S.used.front())reject("binary image RAM argument use");
      for(uint32_t I:List(U32())){if(I>=S.signature->params.size())reject("return hook argument index");S.returnArguments.push_back(I);}
      uint64_t Owner=U64();if(Owner!=UINT64_MAX && Owner>UINT32_MAX)reject("invalid guest callback overlay owner");S.overlayOwner=Owner==UINT64_MAX?-1:int64_t(Owner);
      if(!S.address && S.addressTaken)reject("addressable guest code identity must be nonzero");
      if(codes.count(S.key))reject("duplicate guest code key: "+S.key);
      if(S.address && !Addresses.emplace(S.address,S.key).second)reject("duplicate guest code identity");
      codes.emplace(S.key,std::move(S));
    }
    for(uint32_t N=Count(40);N;--N){
      RegisterEdge E;E.source=Text(U32());E.function=Text(U32());E.target=Text(U32());E.previous=Text(U32());E.mode=Text(U32());E.global=Text(U32());
      E.line=U32();E.argument=U32();E.offset=U32();E.resultBytes=U32();registerEdges.push_back(std::move(E));
    }
    for(uint32_t N=Count(8);N;--N){std::string Key=Text(U32()),Owner=Text(U32());if(dispatcherImage.empty() || !dispatchOwners.emplace(Key,Owner).second)reject("indirect dispatch ownership contract");}
    if(!Bytes.empty())reject("trailing binary image bytes");
    prepareIndexes();
  }
};
static bool hasArgumentHomes(FunctionType *T){return T->isVarArg() && T->getNumParams()!=0;}
static FunctionType *guestSignature(FunctionType *T,LLVMContext &C){
  SmallVector<Type*> A{PointerType::getUnqual(C)};
  std::function<void(Type*)> Add=[&](Type *P){if(auto *X=dyn_cast<ArrayType>(P)){for(unsigned I=0;I<X->getNumElements();++I)Add(X->getElementType());}else A.push_back(valueType(P));};
  for(Type *P:T->params())Add(P);
  // Original MSL va_start takes the address of the last named argument. Native
  // ARM64 varargs do not have that layout. Pass one explicit guest home address.
  if(hasArgumentHomes(T))A.push_back(Type::getInt32Ty(C));
  return FunctionType::get(valueType(T->getReturnType()),A,T->isVarArg() && !hasArgumentHomes(T));
}
static void flattenValue(IRBuilder<> &B,Value *V,SmallVectorImpl<Value*> &Out){
  if(auto *A=dyn_cast<ArrayType>(V->getType()))for(unsigned I=0;I<A->getNumElements();++I)flattenValue(B,B.CreateExtractValue(V,{I}),Out);
  else Out.push_back(V);
}
static Value *rebuildArgument(IRBuilder<> &B,Type *T,Function::arg_iterator &A){
  if(auto *X=dyn_cast<ArrayType>(T)){
    Value *V=PoisonValue::get(valueType(T));
    for(unsigned I=0;I<X->getNumElements();++I)V=B.CreateInsertValue(V,rebuildArgument(B,X->getElementType(),A),{I});
    return V;
  }
  return &*A++;
}
static bool scalarCompatible(Type *From,Type *To){
  if(From==To)return true;
  return From->isIntegerTy() && To->isIntegerTy() && From->getIntegerBitWidth()<=32 && To->getIntegerBitWidth()<=32;
}
static Value *adaptScalar(IRBuilder<> &B,Value *V,Type *T,bool Sign=false){
  if(V->getType()==T)return V;
  if(!scalarCompatible(V->getType(),T))reject("incompatible guest call scalar "+typeText(V->getType())+" -> "+typeText(T));
  return Sign?B.CreateSExtOrTrunc(V,T):B.CreateZExtOrTrunc(V,T);
}
static Value *guestCall(IRBuilder<> &B,FunctionCallee Callee,ArrayRef<Value*> Args,Type *Return,bool SignReturn,bool Extra,const std::vector<bool> *Used=nullptr,bool Homes=false){
  SmallVector<Value*> Flat;for(Value *A:Args)flattenValue(B,A,Flat);Args=Flat;
  FunctionType *T=Callee.getFunctionType();
  if(Homes){
    unsigned Fixed=T->getNumParams()-2;
    if(Args.size()<Fixed+1)reject("missing fixed variadic argument: "+Callee.getCallee()->getName());
    SmallVector<Value*> Passed{Args[0]},Words;
    uint64_t Bytes=0;
    for(unsigned I=1;I<Args.size();++I){
      Value *V=I<=Fixed?adaptScalar(B,Args[I],T->getParamType(I)):Args[I];
      Type *K=V->getType();
      if(!K->isIntegerTy() && !K->isDoubleTy())reject("unsupported ARM32 argument home type");
      if(I>Fixed && K->isIntegerTy() && K->getIntegerBitWidth()<32)reject("unpromoted variadic integer");
      if(K->isIntegerTy() && K->getIntegerBitWidth()>64)reject("oversized ARM32 argument home");
      Bytes+=alignTo((K->getPrimitiveSizeInBits().getFixedValue()+7)/8,4);
      Words.push_back(V);if(I<=Fixed)Passed.push_back(V);
    }
    Value *Frame=runtime(B,*B.GetInsertBlock()->getModule(),"g32_frame_enter",B.getPtrTy(),{Args[0]});
    auto &M=*B.GetInsertBlock()->getModule();
    Value *Home=runtime(B,M,"g32_stack_alloc",B.getInt32Ty(),{Args[0],Frame,B.getInt64(Bytes),B.getInt32(4)});
    uint64_t Offset=0;
    for(Value *V:Words){
      unsigned Size=(V->getType()->getPrimitiveSizeInBits().getFixedValue()+7)/8;
      Value *P=runtime(B,M,"g32_resolve",B.getPtrTy(),{Args[0],B.CreateAdd(Home,B.getInt32(Offset)),B.getInt32(Size),B.getInt32(0)});
      B.CreateAlignedStore(V,P,Align(1));Offset+=alignTo(Size,4);
    }
    Passed.push_back(Home);Value *R=B.CreateCall(Callee,Passed);
    runtime(B,M,"g32_frame_leave",B.getVoidTy(),{Args[0],Frame});
    if(Return->isVoidTy())return R;
    if(T->getReturnType()->isVoidTy())reject("void variadic provider used as value");
    return adaptScalar(B,R,Return,SignReturn);
  }
  // Separately reconstructed original declarations may spell an ARM register
  // pair as two words. Reconstitute only complete, aligned 64-bit lanes for a
  // known definition; never extend one word or discard a high word.
  if(Extra && !T->isVarArg() && Args.size()>T->getNumParams()){
    SmallVector<Value*> Packed{Args[0]};unsigned Source=1,Lane=0;bool Valid=true;
    for(unsigned I=1;I<T->getNumParams();++I){
      Type *Want=T->getParamType(I);
      if(Source>=Args.size()){Valid=false;break;}
      if(Want->isIntegerTy(64) && Args[Source]->getType()->isIntegerTy(32)){
        if((Lane&1) || Source+1>=Args.size() || !Args[Source+1]->getType()->isIntegerTy(32)){Valid=false;break;}
        Value *Low=B.CreateZExt(Args[Source],Want),*High=B.CreateZExt(Args[Source+1],Want);
        Packed.push_back(B.CreateOr(Low,B.CreateShl(High,32)));Source+=2;Lane+=2;
      }else{
        if(!scalarCompatible(Args[Source]->getType(),Want)){Valid=false;break;}
        Packed.push_back(Args[Source++]);Lane+=Want->isIntegerTy(64)?2:1;
      }
    }
    if(Valid && Source==Args.size()){Flat=Packed;Args=Flat;}
  }
  if(Args.size()<T->getNumParams()){
    for(unsigned I=Args.size();I<T->getNumParams();++I){
      if(!Used || I>=Used->size() || (*Used)[I])reject("missing observable guest argument: "+Callee.getCallee()->getName()+" argument "+Twine(I-1));
      Flat.push_back(PoisonValue::get(T->getParamType(I)));
    }
    Args=Flat;
  }
  if(!T->isVarArg() && !Extra && Args.size()!=T->getNumParams())
    reject("guest call argument count: "+Callee.getCallee()->getName()+" got "+Twine(Args.size())+" expected "+Twine(T->getNumParams()));
  SmallVector<Value*> Passed;
  for(unsigned I=0;I<T->getNumParams();++I)Passed.push_back(adaptScalar(B,Args[I],T->getParamType(I)));
  if(T->isVarArg())for(unsigned I=T->getNumParams();I<Args.size();++I)Passed.push_back(Args[I]);
  Value *R=B.CreateCall(Callee,Passed);
  if(Return->isVoidTy())return R;
  if(T->getReturnType()->isVoidTy())reject("void guest provider used as value: "+Callee.getCallee()->getName());
  return adaptScalar(B,R,Return,SignReturn);
}
static json::Object argumentUse(Argument &Arg){
  bool Observed=false;json::Array Dependencies;std::set<Value*> Visited;
  std::function<void(Value*)> Walk=[&](Value *V){
    if(!Visited.insert(V).second)return;
    for(Use &U:V->uses()){
      auto *I=dyn_cast<Instruction>(U.getUser());if(!I){Observed=true;continue;}
      if(auto *Call=dyn_cast<CallBase>(I)){
        Function *F=directCallee(*Call);
        if(!F || F->isIntrinsic() || &U==&Call->getCalledOperandUse()){Observed=true;continue;}
        for(unsigned J=0;J<Call->arg_size();++J)if(Call->getArgOperand(J)==V)
          Dependencies.push_back(json::Object{{"function",symbolKey(*F)},{"argument",(int64_t)J}});
      }else if(isa<BinaryOperator,CastInst,GetElementPtrInst,SelectInst,PHINode,ICmpInst,FCmpInst,ExtractValueInst,InsertValueInst>(I))Walk(I);
      else Observed=true;
    }
  };Walk(&Arg);
  return json::Object{{"observed",Observed},{"dependencies",std::move(Dependencies)}};
}
static std::string dispatchType(Type *T){
  if(auto *A=dyn_cast<ArrayType>(T))return "["+std::to_string(A->getNumElements())+":"+dispatchType(A->getElementType())+"]";
  if(auto *S=dyn_cast<StructType>(T)){
    std::string Result="{";for(unsigned I=0;I<S->getNumElements();++I){if(I)Result+=",";Result+=dispatchType(S->getElementType(I));}
    return Result+"}";
  }
  return typeText(T);
}
static Function *indirectDispatcher(Module &Out,const Image &Img,const ABI &Interfaces,Module &Input,StringRef Prefix,FunctionType *Site,
    std::map<FunctionType*,Function*> &Cache){
  if(Img.directCallsOnly)reject("indirect call requires executable code catalog");
  if(Cache.count(Site))return Cache.at(Site);
  LLVMContext &C=Out.getContext();SmallVector<Type*> A{PointerType::getUnqual(C),Type::getInt32Ty(C)};
  for(unsigned I=1;I<Site->getNumParams();++I)A.push_back(Site->getParamType(I));
  auto Scalar=[](Type *T){return T->isIntegerTy() || T->isFloatingPointTy() || T->isPointerTy() || T->isVoidTy();};
  bool Eligible=Scalar(Site->getReturnType());for(Type *T:Site->params())Eligible&=Scalar(T);
  std::string Name="guest_indirect";bool Shared=!Img.dispatcherImage.empty() && Interfaces.calls.empty() && Eligible,Owner=true;
  if(Shared){
    std::string Key=dispatchType(Site->getReturnType());
    for(Type *T:Site->params())Key+="|"+dispatchType(T);
    auto Found=Img.dispatchOwners.find(Key);
    if(Found==Img.dispatchOwners.end())reject("missing indirect dispatch owner: "+Key);
    Owner=Found->second==Input.getSourceFileName();
    Name="guest32_dispatch_"+Img.dispatcherImage+"_";
    for(unsigned char Ch:Key){Name+="0123456789abcdef"[Ch>>4];Name+="0123456789abcdef"[Ch&15];}
    if(Out.getNamedValue(Name))reject("indirect dispatch symbol collision");
  }
  auto *F=Function::Create(FunctionType::get(Site->getReturnType(),A,false),
      Shared?GlobalValue::ExternalLinkage:GlobalValue::InternalLinkage,Name,Out);
  if(Shared && !Owner){Cache[Site]=F;return F;}
  Cache[Site]=F;auto *Entry=BasicBlock::Create(C,"entry",F),*Bad=BasicBlock::Create(C,"bad_signature_or_identity",F);
  IRBuilder<> B(Entry);auto *S=B.CreateSwitch(F->getArg(1),Bad);
  SmallVector<Value*> Values{F->getArg(0)};for(unsigned I=2;I<F->arg_size();++I)Values.push_back(F->getArg(I));
  for(const auto &Key:Img.callbackKeys){
    const CodeSymbol &K=Img.codes.at(Key);
    if(!K.definition && !Interfaces.calls.count(K.name))continue;
    FunctionType *T=guestSignature(K.type(C),C);
    unsigned Fixed=T->getNumParams()-(hasArgumentHomes(K.type(C))?1:0);
    if(Values.size()<Fixed)continue;
    if(!Site->getReturnType()->isVoidTy() && !scalarCompatible(T->getReturnType(),Site->getReturnType()))continue;
    bool Match=true;for(unsigned I=0;I<Fixed;++I)if(!scalarCompatible(Values[I]->getType(),T->getParamType(I)))Match=false;
    if(!Match)continue;
    auto *Case=BasicBlock::Create(C,"code_"+Twine(K.address),F);S->addCase(B.getInt32(K.address),Case);
    IRBuilder<> D(Case);
    Value *R=nullptr;
    auto Boundary=Interfaces.calls.find(K.name);
    if(!K.local && Boundary!=Interfaces.calls.end()){
      if(K.overlayOwner>=0)reject("overlay callback cannot use a native boundary: "+K.name);
      if(Values.size()!=Boundary->second.args.size()+1)reject("indirect native boundary shape");
      R=bridgeCall(D,Out,Values[0],Boundary->second,ArrayRef<Value*>(Values).drop_front());
      if(!Site->getReturnType()->isVoidTy())R=adaptScalar(D,R,Site->getReturnType(),K.signReturn);
    }else{
      auto Target=Out.getOrInsertFunction(K.native,T);
      if(K.overlayOwner>=0)
        runtime(D,Out,"g32_check_code_image",D.getVoidTy(),
          {Values[0],D.getInt32(K.address),D.getInt32(K.overlayOwner),Target.getCallee()});
      // Address-taken local functions have globally unique generated identities.
      // Their guest-ABI entry must remain bindable by a peer image dispatcher.
      R=guestCall(D,Target,Values,Site->getReturnType(),K.signReturn,true,nullptr,hasArgumentHomes(K.type(C)));
    }
    if(Site->getReturnType()->isVoidTy())D.CreateRetVoid();else D.CreateRet(R);
  }
  IRBuilder<> D(Bad);runtime(D,Out,"g32_bad_code",D.getVoidTy(),{F->getArg(0),F->getArg(1)});D.CreateUnreachable();
  return F;
}
static Value *constantValue(Value *X,IRBuilder<> &B,const DataLayout &DL,
    std::map<const Value*,Value*> &Values,const Image &Img,std::map<const GlobalVariable*,GlobalVariable*> &External){
  if(Values.count(X))return Values.at(X);
  if(auto *G=dyn_cast<GlobalVariable>(X)){
    if(External.count(G))return B.CreateLoad(B.getInt32Ty(),External.at(G));
  }
  if(auto *F=dyn_cast<Function>(X)){
    auto I=Img.codes.find(symbolKey(*F));if(I==Img.codes.end())reject("missing guest code identity: "+F->getName());
    if(!I->second.definition && !I->second.nativeBoundary){
      // A declaration is not proof that a code coordinate exists. In particular
      // linker absolute symbols written as functions must not become invented
      // callback IDs. Retain a genuine unresolved coordinate until its owning
      // original provider or linker contract supplies it.
      Module &M=*B.GetInsertBlock()->getModule();std::string Name="guest32_code_address_"+F->getName().str();
      auto *Coordinate=M.getNamedGlobal(Name);
      if(!Coordinate)Coordinate=new GlobalVariable(M,B.getInt32Ty(),true,GlobalValue::ExternalLinkage,nullptr,Name);
      return B.CreateLoad(B.getInt32Ty(),Coordinate);
    }
    if(!I->second.address)reject("addressable guest code identity must be nonzero");
    return B.getInt32(I->second.address);
  }
  if(isa<ConstantPointerNull>(X))return B.getInt32(0);
  if(isa<ConstantInt,ConstantFP>(X))return X;
  if(isa<UndefValue>(X))return UndefValue::get(valueType(X->getType()));
  if(isa<PoisonValue>(X))return PoisonValue::get(valueType(X->getType()));
  if(isa<ConstantAggregateZero>(X))return Constant::getNullValue(valueType(X->getType()));
  if(auto *K=dyn_cast<Constant>(X);K && K->getType()->isAggregateType()){
    Type *T=K->getType();Value *Result=PoisonValue::get(valueType(T));
    unsigned Count=isa<StructType>(T)?cast<StructType>(T)->getNumElements():cast<ArrayType>(T)->getNumElements();
    for(unsigned I=0;I<Count;++I)Result=B.CreateInsertValue(Result,constantValue(K->getAggregateElement(I),B,DL,Values,Img,External),{I});
    return Result;
  }
  if(auto *E=dyn_cast<ConstantExpr>(X)){
    Value *A=constantValue(E->getOperand(0),B,DL,Values,Img,External);
    if(auto *G=dyn_cast<GEPOperator>(E)){
      APInt Offset(32,0);if(!G->accumulateConstantOffset(DL,Offset))reject("nonconstant constant GEP");
      return B.CreateAdd(A,B.getInt32(Offset.getZExtValue()));
    }
    Type *T=valueType(E->getType());
    if(E->getOpcode()==Instruction::IntToPtr || E->getOpcode()==Instruction::PtrToInt)return B.CreateZExtOrTrunc(A,T);
    if(Instruction::isCast(E->getOpcode()))return A->getType()==T?A:B.CreateCast((Instruction::CastOps)E->getOpcode(),A,T);
    if(E->getNumOperands()==2)return B.CreateBinOp((Instruction::BinaryOps)E->getOpcode(),A,constantValue(E->getOperand(1),B,DL,Values,Img,External));
  }
  reject("unmapped SSA/constant value");
}
static void initializeConstant(IRBuilder<> &B,Module &Out,const DataLayout &DL,Value *Base,uint32_t Offset,Constant *K,
    std::map<const Value*,Value*> &Values,const Image &Img,std::map<const GlobalVariable*,GlobalVariable*> &External){
  Type *T=K->getType();
  // The owning initializer has already zeroed the entire original object,
  // including padding. Do not emit a second resolver/store for every zero byte.
  if(K->isNullValue())return;
  if(auto *Data=dyn_cast<ConstantDataSequential>(K)){
    SmallVector<uint8_t> Bytes;
    for(unsigned I=0;I<Data->getNumElements();++I){
      Constant *E=Data->getElementAsConstant(I);APInt Bits;
      if(auto *N=dyn_cast<ConstantInt>(E))Bits=N->getValue();
      else if(auto *N=dyn_cast<ConstantFP>(E))Bits=N->getValueAPF().bitcastToAPInt();
      else reject("unsupported constant data element");
      unsigned Size=DL.getTypeAllocSize(E->getType()).getFixedValue();
      Bits=Bits.zextOrTrunc(Size*8);
      for(unsigned J=0;J<Size;++J)Bytes.push_back((uint8_t)Bits.extractBitsAsZExtValue(8,J*8));
    }
    auto *Template=ConstantDataArray::get(Out.getContext(),Bytes);
    auto *Storage=new GlobalVariable(Out,Template->getType(),true,GlobalValue::PrivateLinkage,Template,"guest_initializer_bytes");
    Value *Dest=runtime(B,Out,"g32_resolve",B.getPtrTy(),{Base,B.getInt32(Offset),B.getInt32(Bytes.size()),B.getInt32(0)});
    B.CreateMemCpy(Dest,Align(1),Storage,Align(1),Bytes.size());return;
  }
  if(auto *S=dyn_cast<StructType>(T)){
    for(unsigned I=0;I<S->getNumElements();++I)initializeConstant(B,Out,DL,Base,Offset+DL.getStructLayout(S)->getElementOffset(I),K->getAggregateElement(I),Values,Img,External);
  } else if(auto *A=dyn_cast<ArrayType>(T)){
    for(unsigned I=0;I<A->getNumElements();++I)initializeConstant(B,Out,DL,Base,Offset+I*DL.getTypeAllocSize(A->getElementType()).getFixedValue(),K->getAggregateElement(I),Values,Img,External);
  } else {
    Value *P=runtime(B,Out,"g32_resolve",B.getPtrTy(),{Base,B.getInt32(Offset),B.getInt32(DL.getTypeStoreSize(T).getFixedValue()),B.getInt32(0)});
    B.CreateAlignedStore(constantValue(K,B,DL,Values,Img,External),P,Align(1));
  }
}

// coverage.h
// Exhaustive admission diagnostics, independent of fail-fast code emission. MIT
#include "llvm/IR/DebugInfoMetadata.h"
static json::Array coverage(Module &M, const ABI &A) {
  json::Array Issues;
  auto Add = [&](StringRef Kind, StringRef Reason, const Function *F, const Instruction *I, StringRef Symbol = "") {
    std::string Op; if (I) { raw_string_ostream S(Op); I->print(S); }
    json::Object O{{"kind",Kind},{"reason",Reason},{"function",F ? F->getName() : ""},
                   {"symbol",Symbol},{"llvm",Op},{"source",M.getSourceFileName()},{"line",0},{"column",0}};
    if (I && I->getDebugLoc()) {
      auto *L = I->getDebugLoc().get();
      O["source"] = (L->getDirectory()+"/"+L->getFilename()).str();
      O["line"] = (int64_t)L->getLine(); O["column"] = (int64_t)L->getColumn();
    }
    Issues.push_back(std::move(O));
  };
  for (GlobalVariable &G : M.globals()) {
    if (G.use_empty()) continue;
    if (G.isDeclaration() && !A.globals.count(G.getName().str()))
      Add("global-placement","shared guest image coordinate required",nullptr,nullptr,G.getName());
    else if (G.hasInitializer() && !G.getInitializer()->isNullValue())
      Add("static-data","guest bytes and relocations required",nullptr,nullptr,G.getName());
  }
  for (Function &F : M) if (!F.isDeclaration()) {
    if (F.isVarArg()) Add("varargs","guest argument homes and traversal required",&F,nullptr);
    for (const Argument &Arg : F.args()) if (Arg.hasByValAttr() || Arg.hasStructRetAttr())
      Add("aggregate-call","guest aggregate argument classification required",&F,nullptr,Arg.getName());
    for (BasicBlock &BB : F) for (Instruction &I : BB) {
      if (auto *X = dyn_cast<AllocaInst>(&I)) {
        if (!isAllocaPromotable(X)) Add("guest-frame","addressable guest stack object required",&F,&I);
      } else if (auto *X = dyn_cast<CallInst>(&I)) {
        auto *Callee = directCallee(*X);
        if (!Callee) Add("indirect-call","guest code identity and typed dispatch required",&F,&I);
        else if (Callee->isDeclaration() && !A.calls.count(Callee->getName().str()))
          Add(Callee->isIntrinsic()?"intrinsic":"external-call",
              Callee->isIntrinsic()?"guest intrinsic semantics required":"guest provider or typed native boundary required",&F,&I,Callee->getName());
      } else if (auto *X = dyn_cast<LoadInst>(&I)) {
        if (X->isVolatile() || X->isAtomic()) Add("memory-effect","volatile/atomic effect semantics required",&F,&I);
      } else if (auto *X = dyn_cast<StoreInst>(&I)) {
        if (X->isVolatile() || X->isAtomic()) Add("memory-effect","volatile/atomic effect semantics required",&F,&I);
      } else if (!isa<PHINode,GetElementPtrInst,BinaryOperator,ICmpInst,CastInst,SelectInst,
                      CondBrInst,UncondBrInst,ReturnInst>(I))
        Add("instruction","instruction lowering required",&F,&I,I.getOpcodeName());
      for (Value *V : I.operands()) {
        if (isa<ConstantExpr>(V)) Add("constant-expression","guest constant-expression elaboration required",&F,&I);
        if (isa<Function>(V) && !isa<CallInst>(I)) Add("code-value","stored guest function identity required",&F,&I);
      }
    }
  }
  return Issues;
}

// rules.h
// Closed, versioned contracts for the existing lowerer. SPDX-License-Identifier: MIT
// This registry selects no arbitrary code and never supplies unknown ABI facts.
#include "rules_catalog.h"
#include "llvm/IR/Metadata.h"
#include <algorithm>

class Rules {
  struct Rule {
    std::string id, operation;
    unsigned version, phase;
    std::set<std::string> requires, provides, depends, incompatible;
  };
  std::map<std::string,Rule> rules;
  std::map<std::string,std::string> operations;
  std::vector<std::string> order;
  std::map<std::string,uint64_t> applications;
  // These are implementation capabilities, not assertions accepted from JSON.
  const std::map<std::string,std::set<std::string>> requirements{
    {"layout",{}}, {"allocation",{"guest32-layout"}},
    {"interior",{"guest32-layout"}}, {"memory",{"guest32-layout"}},
    {"pointer-word",{"guest32-layout"}}, {"aggregate",{"guest32-layout"}},
    {"integer",{"guest32-layout"}}, {"callback",{"guest32-layout","image-catalog"}},
    {"bulk-memory",{"guest32-layout"}}, {"static-data",{"guest32-layout"}},
    {"boundary",{"guest32-layout","typed-boundary"}},
  };
  static std::string string(const json::Object &o,StringRef k) {
    auto v=o.getString(k);if(!v || v->empty())reject("rule missing string "+k);return v->str();
  }
  static std::set<std::string> strings(const json::Object &o,StringRef k) {
    auto *a=o.getArray(k);if(!a)reject("rule missing array "+k);
    std::set<std::string> r;for(auto &v:*a){auto s=v.getAsString();if(!s || s->empty() || !r.insert(s->str()).second)reject("invalid rule array "+k);}return r;
  }
public:
  explicit Rules(StringRef text) {
    auto j=json::parse(text);if(!j)reject("rule JSON: "+toString(j.takeError()));
    auto *root=j->getAsObject();if(!root || root->getInteger("schema")!=1)reject("rule schema version");
    for(auto &k:*root)if(k.first!="schema" && k.first!="rules")reject("unknown rule catalog field "+k.first);
    auto *list=root->getArray("rules");if(!list)reject("missing rules");
    for(auto &v:*list){
      auto *o=v.getAsObject();if(!o)reject("rule must be object");
      for(auto &k:*o)if(k.first!="id" && k.first!="version" && k.first!="operation" && k.first!="phase" && k.first!="requires" && k.first!="provides" && k.first!="depends" && k.first!="incompatible" && k.first!="invariants" && k.first!="evidence" && k.first!="tests" && k.first!="status")reject("unknown rule field "+k.first);
      Rule r; r.id=string(*o,"id");r.operation=string(*o,"operation");
      auto version=o->getInteger("version"),phase=o->getInteger("phase");
      if(version!=1 || !phase || *phase<0 || *phase>1)reject("unsupported rule version/phase");
      r.version=*version;r.phase=*phase;
      if(string(*o,"status")!="admitted")reject("rule is not explicitly admitted: "+r.id);
      r.requires=strings(*o,"requires");r.provides=strings(*o,"provides");r.depends=strings(*o,"depends");r.incompatible=strings(*o,"incompatible");
      for(StringRef field:{"invariants","evidence","tests"})if(strings(*o,field).empty())reject("rule lacks evidence/invariants/tests: "+r.id);
      if(!requirements.count(r.operation) || r.requires!=requirements.at(r.operation))reject("unsupported rule preconditions: "+r.id);
      if(r.phase!=(r.operation=="layout"?0u:1u))reject("rule phase mismatch: "+r.id);
      std::set<std::string> provides=r.operation=="layout"?std::set<std::string>{"guest32-layout"}:std::set<std::string>{};
      if(r.provides!=provides)reject("rule cannot assert representation facts: "+r.id);
      if(!rules.emplace(r.id,r).second)reject("duplicate rule identity: "+r.id);
      if(!operations.emplace(r.operation,r.id).second)reject("ambiguous competing rules for "+r.operation);
    }
    // DFS is finite over the immutable rule graph; no fixpoint or retry loop.
    std::map<std::string,unsigned> state;
    std::function<void(const std::string&)> visit=[&](const std::string &id){
      if(!rules.count(id))reject("unknown rule dependency: "+id);
      if(state[id]==1)reject("rule dependency cycle: "+id);
      if(state[id]==2)return;state[id]=1;
      const auto &r=rules.at(id);
      for(const auto &bad:r.incompatible)if(rules.count(bad))reject("incompatible rules: "+id+" / "+bad);
      for(const auto &dep:r.depends){visit(dep);if(rules.at(dep).phase>r.phase)reject("backward rule phase: "+id);}
      state[id]=2;order.push_back(id);
    };
    for(auto &p:rules)visit(p.first);
    for(const auto &p:requirements)if(!operations.count(p.first))reject("missing implemented rule family: "+p.first);
    for(const auto &p:rules)if(p.second.operation!="layout"){
      if(!p.second.depends.count(operations.at("layout")))reject("rule requires explicit layout dependency: "+p.first);
      // Operation rules consume facts established by phase zero or verified
      // external contracts. They do not produce facts for another instruction.
      if(p.second.depends.size()!=1)reject("unsupported operation dependency: "+p.first);
    }
  }
  void apply(StringRef operation,Module &out,const std::set<std::string> &facts) {
    const auto &r=rules.at(operations.at(operation.str()));
    for(const auto &f:r.requires)if(!facts.count(f))reject("rule precondition unknown: "+r.id+" requires "+f);
    ++applications[r.id];
  }
  void layout(const DataLayout &dl,Module &out,std::set<std::string> &facts) {
    if(dl.getPointerSizeInBits()!=32 || dl.isBigEndian() || dl.getIndexSizeInBits(0)!=32)reject("rule layout needs little-endian 32-bit pointers and indices");
    apply("layout",out,facts);facts.insert("guest32-layout");
  }
  void instruction(const Instruction &i,Module &out,const std::set<std::string> &facts) {
    StringRef op;
    if(isa<AllocaInst>(i))op="allocation";
    else if(isa<GetElementPtrInst>(i))op="interior";
    else if(isa<LoadInst>(i) || isa<StoreInst>(i))op="memory";
    else if(i.getOpcode()==Instruction::PtrToInt || i.getOpcode()==Instruction::IntToPtr)op="pointer-word";
    else if(isa<InsertValueInst>(i) || isa<ExtractValueInst>(i))op="aggregate";
    else if(isa<BinaryOperator>(i) && i.getType()->isIntegerTy())op="integer";
    else if(isa<MemIntrinsic>(i))op="bulk-memory";
    else if(auto *c=dyn_cast<CallBase>(&i);c && !c->getCalledFunction())op="callback";
    if(op=="callback" && !facts.count("image-catalog"))
      reject("indirect call requires original image catalog (rule precondition unknown: g32.callback)");
    if(!op.empty())apply(op,out,facts);
  }
  void evidence(Module &out) {
    auto *m=out.getOrInsertNamedMetadata("guest32.rules");auto &c=out.getContext();
    for(const auto &id:order)if(applications.count(id))m->addOperand(MDNode::get(c,{MDString::get(c,id),MDString::get(c,std::to_string(rules.at(id).version)),MDString::get(c,std::to_string(applications.at(id)))}));
  }
};

// storage_contract.h
// Structural storage proof for existing resident definitions. MIT.
// This describes LLVM storage, never a callable ABI or an admission waiver.
static llvm::json::Value storageShape(llvm::Type *T,const llvm::DataLayout &DL){
  using namespace llvm;
  json::Object O;
  if(!T->isSized()){O["kind"]="unsized";return O;}
  O["size"]=(int64_t)DL.getTypeAllocSize(T).getFixedValue();
  if(T->isPointerTy())O["kind"]="pointer";
  else if(T->isIntegerTy()){O["kind"]="integer";O["bits"]=(int64_t)T->getIntegerBitWidth();}
  else if(T->isFloatingPointTy()){O["kind"]="float";O["bits"]=(int64_t)T->getPrimitiveSizeInBits().getFixedValue();}
  else if(auto *A=dyn_cast<ArrayType>(T)){O["kind"]="array";O["count"]=(int64_t)A->getNumElements();O["element"]=storageShape(A->getElementType(),DL);}
  else if(auto *S=dyn_cast<StructType>(T)){
    O["kind"]="struct";json::Array Fields;const auto *L=DL.getStructLayout(S);
    for(unsigned i=0;i<S->getNumElements();i++)Fields.push_back(json::Object{{"offset",(int64_t)L->getElementOffset(i)},{"type",storageShape(S->getElementType(i),DL)}});
    O["fields"]=std::move(Fields);
  }else O["kind"]="unsupported";
  return O;
}
static bool storageBytes(llvm::Constant *C,const llvm::DataLayout &DL,std::vector<uint8_t> &B,uint64_t At){
  using namespace llvm;
  if(!C || !C->getType()->isSized())return false;
  if(C->isNullValue() && !C->getType()->isPointerTy())return true;
  if(auto *I=dyn_cast<ConstantInt>(C)){
    unsigned N=DL.getTypeStoreSize(I->getType()).getFixedValue();
    for(unsigned i=0;i<N;i++)B[At+i]=(uint8_t)I->getValue().extractBitsAsZExtValue(std::min(8u,I->getBitWidth()-i*8),i*8);
    return true;
  }
  if(auto *F=dyn_cast<ConstantFP>(C))return storageBytes(ConstantInt::get(C->getContext(),F->getValueAPF().bitcastToAPInt()),DL,B,At);
  if(auto *A=dyn_cast<ArrayType>(C->getType())){
    auto Stride=DL.getTypeAllocSize(A->getElementType()).getFixedValue();
    for(uint64_t i=0;i<A->getNumElements();i++)if(!storageBytes(C->getAggregateElement((unsigned)i),DL,B,At+i*Stride))return false;
    return true;
  }
  if(auto *S=dyn_cast<StructType>(C->getType())){
    auto *L=DL.getStructLayout(S);
    for(unsigned i=0;i<S->getNumElements();i++)if(!storageBytes(C->getAggregateElement(i),DL,B,At+L->getElementOffset(i)))return false;
    return true;
  }
  return false;
}
static std::optional<llvm::json::Object> readStorageContract(const char *input){
  using namespace llvm;
  LLVMContext C;SMDiagnostic E;auto M=parseIRFile(input,E,C);
  if(!M){E.print("guest32 storage",errs());return std::nullopt;}
  if(verifyModule(*M,&errs()))return std::nullopt;
  json::Array Globals;
  for(auto &G:M->globals())if(!G.isDeclaration()){
    std::vector<uint8_t> B(M->getDataLayout().getTypeAllocSize(G.getValueType()).getFixedValue());
    std::string Hex;
    if(storageBytes(G.getInitializer(),M->getDataLayout(),B,0))for(uint8_t V:B){Hex+="0123456789abcdef"[V>>4];Hex+="0123456789abcdef"[V&15];}
    Globals.push_back(json::Object{
    {"name",G.getName().str()},{"local",G.hasLocalLinkage()},{"constant",G.isConstant()},
    {"alignment",(int64_t)G.getAlign().valueOrOne().value()},
    {"shape",storageShape(G.getValueType(),M->getDataLayout())},{"initial_bytes",Hex}});
  }
  return json::Object{{"source",std::string(M->getSourceFileName())},
    {"pointer_bits",(int64_t)M->getDataLayout().getPointerSizeInBits()},{"globals",std::move(Globals)}};
}
static int storageContract(const char *input,const char *output){
  auto Result=readStorageContract(input);if(!Result)return 1;
  std::error_code EC;llvm::raw_fd_ostream O(output,EC);if(EC)return 1;
  O<<llvm::formatv("{0:2}\n",llvm::json::Value(std::move(*Result)));
  return 0;
}
static int storageContracts(const char *input,const char *output){
  using namespace llvm;
  auto Buffer=MemoryBuffer::getFile(input);if(!Buffer){errs()<<"Cannot read storage inputs\n";return 1;}
  auto Request=json::parse((*Buffer)->getBuffer());
  if(!Request){errs()<<toString(Request.takeError())<<'\n';return 1;}
  auto *Paths=Request->getAsArray();if(!Paths){errs()<<"Storage inputs must be an array\n";return 1;}
  json::Object Results;
  for(auto &Value:*Paths){
    auto Path=Value.getAsString();if(!Path || Results.get(*Path)){errs()<<"Invalid/duplicate storage input\n";return 1;}
    auto Result=readStorageContract(Path->str().c_str());if(!Result)return 1;
    Results[*Path]=std::move(*Result);
  }
  // Publish only after every module has parsed and passed LLVM verification.
  std::error_code EC;raw_fd_ostream O(output,EC);if(EC)return 1;
  O<<formatv("{0}\n",json::Value(std::move(Results)));
  return 0;
}

// native_semantics.h
// Native rules are independent of the guest32 operation catalog.
#include "llvm/Support/JSON.h"
namespace llvm { class Module; }
// Analysis and application use the same prepared IR and deterministic locators.
// Application returns the same receipts; the caller checks them before publishing.
llvm::json::Array nativeSemanticRules(llvm::Module &, const llvm::json::Array &tables,
                                     const llvm::json::Array &globals, bool apply);
llvm::json::Array nativeResourceRules(llvm::Module &, const llvm::json::Array &effects);
llvm::json::Array nativeResourceFusions(llvm::Module &, const llvm::json::Array &contracts,
                                      bool apply);
llvm::json::Array nativeAllocationRules(llvm::Module &, const llvm::json::Array &contracts);
llvm::json::Array nativeCallRules(llvm::Module &, const llvm::json::Object &signatures,
                                 const llvm::json::Array &globals, bool apply);






int semanticSlotsMain(int argc, char **argv);
int objectSymbolsMain(const char *Input,const char *Output);
struct LowerTimes { double parse=0, catalog=0, transform=0, output=0; };
static int lowerOne(int argc, char **argv, LLVMContext *SharedContext=nullptr,
                    const Image *PreparedImage=nullptr, LowerTimes *Times=nullptr,
                    raw_ostream *JobLog=nullptr, const ABI *PreparedABI=nullptr) {
  raw_ostream &Log=JobLog?*JobLog:outs();
  auto Previous=std::chrono::steady_clock::now();
  auto Mark=[&](double LowerTimes::*Field){
    auto Now=std::chrono::steady_clock::now();
    if(Times)Times->*Field=std::chrono::duration<double>(Now-Previous).count();
    Previous=Now;
  };
  if(argc==4 && StringRef(argv[1])=="--object-symbols")return objectSymbolsMain(argv[2],argv[3]);
  if(argc==3 && StringRef(argv[1])=="--check-image"){Image I;I.read(argv[2]);return 0;}
  if(argc==3 && StringRef(argv[1])=="--check-rules") {
    auto B=MemoryBuffer::getFile(argv[2]);if(!B)reject("cannot read rule catalog");
    Rules Checked((*B)->getBuffer());return 0;
  }
  if(argc==4 && StringRef(argv[1])=="--storage-contract")return storageContract(argv[2],argv[3]);
  if(argc==4 && StringRef(argv[1])=="--storage-contracts")return storageContracts(argv[2],argv[3]);
  if (argc > 1 && StringRef(argv[1]) == "--semantic-slots")
    return semanticSlotsMain(argc - 1, argv + 1);
  if (argc < 3) { errs() << "usage: guest32-lower input.ll output.ll [--asan] [--abi file --native-ir file] [--entry symbol] [--prefix text]\n"; return 2; }
  bool Asan = false, GuestExternals=false, TypedState=false; std::string AbiPath, NativePath, Prefix, Report, ImagePath, SourceDump, TargetTriple, TargetLayout;
  std::set<std::string> Entries,PrivateInlines;
  for (int I = 3; I < argc; ++I) {
    StringRef Flag(argv[I]);
    if (Flag == "--typed-state") {TypedState=true;continue;}
    if (Flag == "--asan") { Asan = true; continue; }
    if (Flag == "--guest-externals") { GuestExternals=true;continue; }
    if (++I == argc) reject("missing option value");
    if (Flag == "--abi") AbiPath = argv[I];
    else if (Flag == "--native-ir") NativePath = argv[I];
    else if (Flag == "--entry") Entries.insert(argv[I]);
    else if (Flag == "--private-inline") PrivateInlines.insert(argv[I]);
    else if (Flag == "--prefix") Prefix = argv[I];
    else if (Flag == "--diagnose") Report = argv[I];
    else if (Flag == "--image") ImagePath = argv[I];
    else if (Flag == "--source-ir") SourceDump = argv[I];
    else if (Flag == "--target-triple") TargetTriple = argv[I];
    else if (Flag == "--target-data-layout") TargetLayout = argv[I];
    else reject("unknown option " + Flag);
  }
  if (AbiPath.empty() != NativePath.empty()) reject("--abi and --native-ir are required together");
  LLVMContext OwnedContext; LLVMContext &C=SharedContext?*SharedContext:OwnedContext;
  SMDiagnostic E;
  auto In = parseIRFile(argv[1], E, C);
  if (!In) { E.print(argv[0], errs()); return 1; }
  if (verifyModule(*In, &errs())) return 1;
  Mark(&LowerTimes::parse);
  if(!SourceDump.empty()){
    std::error_code EC;raw_fd_ostream OS(SourceDump,EC);
    if(EC){errs()<<EC.message()<<'\n';return 1;}
    In->print(OS,nullptr);OS.close();if(OS.has_error())return 1;
  }
  for(const auto &Name:PrivateInlines){
    Function *F=In->getFunction(Name);
    if(!F || !privateInlineEligible(*F))reject("unproved translation-unit inline identity: "+Name);
    F->setLinkage(GlobalValue::InternalLinkage);
    F->setVisibility(GlobalValue::DefaultVisibility);
    F->setMetadata("guest32.private.inline",MDNode::get(C,{}));
  }
  ABI OwnedABI;
  const ABI &Interfaces=PreparedABI?*PreparedABI:OwnedABI;
  if (!AbiPath.empty()) {
    auto Native = parseIRFile(NativePath, E, C);
    if (!Native) { E.print(argv[0], errs()); return 1; }
    if (verifyModule(*Native, &errs())) return 1;
    if (Native->getDataLayout().getPointerSizeInBits() != 64) reject("native ABI needs 64-bit pointers");
    if(PreparedABI)Interfaces.validate(*Native);
    else OwnedABI.read(AbiPath, *Native);
    for (const auto &S : Interfaces.calls) if (Function *F = In->getFunction(S.first)) ABI::checkGuest(*F,S.second);
    for (const auto &S : Interfaces.exports) {
      Function *F = In->getFunction(S.first);
      if (!F || F->isDeclaration()) reject("export has no guest definition: " + S.first);
      ABI::checkGuest(*F,S.second);
    }
  }
  Image LocalImage;
  const Image *SelectedImage=PreparedImage;
  if(!SelectedImage){
    if(!ImagePath.empty())LocalImage.read(ImagePath);
    SelectedImage=&LocalImage;
  }
  // Keep immutable ownership shared. Entry/native-boundary views alone copy.
  if(!Entries.empty() || !Interfaces.calls.empty()){
    if(SelectedImage!=&LocalImage)LocalImage=*SelectedImage;
    if(!Entries.empty())LocalImage.dispatcherImage.clear();
    if(!Interfaces.calls.empty())
      for(auto &Pair:LocalImage.codes)Pair.second.nativeBoundary=Interfaces.calls.count(Pair.second.name);
    SelectedImage=&LocalImage;
  }
  const Image &Img=*SelectedImage;
  Mark(&LowerTimes::catalog);
  if (!Report.empty()) {
    for(Function &F:*In)if(!F.isDeclaration()){
      SmallVector<AllocaInst*> A;for(Instruction &I:F.getEntryBlock())if(auto *X=dyn_cast<AllocaInst>(&I))if(isAllocaPromotable(X))A.push_back(X);
      DominatorTree DT(F);PromoteMemToReg(A,DT);
    }
    auto Issues = coverage(*In,Interfaces);
    json::Array Functions,Globals,Calls;
    for(Function &F:*In)if(!F.isIntrinsic()){
      bool AddressTaken=false;
      for(Use &U:F.uses()){auto *Call=dyn_cast<CallBase>(U.getUser());if(!Call || &U!=&Call->getCalledOperandUse())AddressTaken=true;}
      json::Array Args;for(Argument &A:F.args())Args.push_back(describeType(A.getType()));
      json::Array Uses;for(Argument &A:F.args())Uses.push_back(argumentUse(A));
      std::string Origin;unsigned OriginLine=0;
      if(auto *SP=F.getSubprogram()){Origin=(SP->getDirectory()+"/"+SP->getFilename()).str();OriginLine=SP->getLine();}
      Functions.push_back(json::Object{{"name",F.getName()},{"key",symbolKey(F)},{"params",std::move(Args)},
        {"return",describeType(F.getReturnType())},{"varargs",F.isVarArg()},{"local",F.hasLocalLinkage()},
        {"definition",!F.isDeclaration()},{"source",In->getSourceFileName()},{"sign_return",F.hasRetAttribute(Attribute::SExt)},{"address_taken",AddressTaken},{"argument_uses",std::move(Uses)},
        {"origin",Origin},{"origin_line",(int64_t)OriginLine},{"body_hash",F.isDeclaration()?"":formatv("{0:x}",StructuralHash(F,true)).str()}});
      Functions.back().getAsObject()->try_emplace("returns_twice",F.hasFnAttribute(Attribute::ReturnsTwice));
      Functions.back().getAsObject()->try_emplace("noreturn",F.hasFnAttribute(Attribute::NoReturn));
      Functions.back().getAsObject()->try_emplace("referenced",!F.use_empty());
      Functions.back().getAsObject()->try_emplace("private_inline_eligible",privateInlineEligible(F));
      Functions.back().getAsObject()->try_emplace("private_inline",F.getMetadata("guest32.private.inline")!=nullptr);
      Functions.back().getAsObject()->try_emplace("inline_definition",sourceInlineDefinition(F,false));
    }
    for(GlobalVariable &G:In->globals())if(G.getValueType()->isSized())Globals.push_back(json::Object{{"name",G.getName()},{"key",symbolKey(G)},
      {"size",(int64_t)In->getDataLayout().getTypeAllocSize(G.getValueType()).getFixedValue()},
      {"alignment",(int64_t)G.getAlign().valueOrOne().value()},{"definition",!G.isDeclaration()},{"local",G.hasLocalLinkage()}});
    for(Function &F:*In)if(!F.isDeclaration())for(BasicBlock &BB:F)for(Instruction &I:BB)if(auto *Call=dyn_cast<CallInst>(&I)){
      Function *Target=directCallee(*Call);if(Target && Target->isIntrinsic())continue;
      json::Array Args;for(Value *A:Call->args())Args.push_back(describeType(A->getType()));
      std::string Text;raw_string_ostream OS(Text);I.print(OS);
      json::Object O{{"function",F.getName()},{"target",Target?symbolKey(*Target):""},{"args",std::move(Args)},
        {"return",describeType(Call->getType())},{"result_used",!Call->use_empty()},{"llvm",Text},{"source",In->getSourceFileName()},{"line",0},{"column",0}};
      if(I.getDebugLoc()){O["line"]=(int64_t)I.getDebugLoc().getLine();O["column"]=(int64_t)I.getDebugLoc().getCol();}
      Calls.push_back(std::move(O));
    }
    json::Object O{{"source",In->getSourceFileName()},{"issues",std::move(Issues)},{"functions",std::move(Functions)},{"globals",std::move(Globals)},{"calls",std::move(Calls)}};
    std::error_code EC;raw_fd_ostream OS(Report,EC);if(EC)reject("coverage output");
    OS << formatv("{0:2}",json::Value(std::move(O))) << '\n';return 0;
  }
  std::set<Function *> Selected;
  std::function<void(Function *)> Select = [&](Function *F) {
    if (!Selected.insert(F).second) return;
    for (BasicBlock &BB : *F) for (Instruction &I : BB) if (auto *Call = dyn_cast<CallInst>(&I)) {
      Function *Callee = directCallee(*Call);
      if (Callee && !Callee->isDeclaration() && !Interfaces.calls.count(Callee->getName().str())) Select(Callee);
    }
  };
  if (Entries.empty()) { for (Function &F : *In) if (!F.isDeclaration()) Select(&F); }
  else for (const auto &Name : Entries) {
    Function *F = In->getFunction(Name); if (!F || F->isDeclaration()) reject("missing entry definition: " + Name);
    Select(F);
  }
  for (const auto &S : Interfaces.exports) Select(In->getFunction(S.first));
  std::set<GlobalVariable *> Globals;
  std::function<void(Value *)> Reference = [&](Value *V) {
    if (auto *G = dyn_cast<GlobalVariable>(V)) Globals.insert(G);
    else if (auto *K = dyn_cast<ConstantExpr>(V)) for (Value *A : K->operands()) Reference(A);
  };
  for (Function *F : Selected) for (BasicBlock &BB : *F) for (Instruction &I : BB)
    for (Value *A : I.operands()) Reference(A);
  if(GuestExternals)for(GlobalVariable &G:In->globals())if(G.hasInitializer()){
    Globals.insert(&G);
    std::function<void(Constant*)> Visit=[&](Constant *K){
      if(auto *G=dyn_cast<GlobalVariable>(K)){Globals.insert(G);return;}
      if(isa<Function>(K))return;
      for(Value *V:K->operands())if(auto *A=dyn_cast<Constant>(V))Visit(A);
    };Visit(G.getInitializer());
  }
  const DataLayout DL = In->getDataLayout();
  if (DL.getPointerSizeInBits() != 32 || DL.isBigEndian())
    reject("requires little-endian 32-bit source layout");
  std::map<const AllocaInst*,unsigned> ArgumentHomes;
  // Debug argument declarations identify source formal storage, rather than a
  // local copy that happens to be initialized from a formal argument.
  for(Function *F:Selected)if(hasArgumentHomes(F->getFunctionType())){
    SmallVector<unsigned> Offsets;unsigned Offset=0;
    for(Argument &A:F->args()){
      Offsets.push_back(Offset);Offset+=alignTo(DL.getTypeAllocSize(A.getType()).getFixedValue(),4);
    }
    for(Instruction &I:F->getEntryBlock())if(auto *AI=dyn_cast<AllocaInst>(&I))
      for(auto *D:findDVRDeclares(AI))if(unsigned Arg=D->getVariable()->getArg()){
        if(Arg>Offsets.size())reject("variadic debug argument index");
        ArgumentHomes[AI]=Offsets[Arg-1];
      }
  }
  // Only promotion, never guest optimization, precedes address elaboration.
  for (Function &F : *In) if (Selected.count(&F)) {
    SmallVector<AllocaInst *> A;
    for (Instruction &I : F.getEntryBlock()) if (auto *AI = dyn_cast<AllocaInst>(&I)) {
      if (!isAllocaPromotable(AI)) {
        if (AbiPath.empty()) reject("addressable guest stack frame in " + F.getName());
      } else if(!ArgumentHomes.count(AI))A.push_back(AI);
    }
    DominatorTree DT(F); PromoteMemToReg(A, DT);
    if(F.isVarArg() && GuestExternals && !hasArgumentHomes(F.getFunctionType()))
      reject("variadic definition without named argument homes in "+F.getName());
  }
  Module Out("guest32", C);
  if (TargetTriple.empty() != TargetLayout.empty())
    reject("--target-triple and --target-data-layout are required together");
  Out.setTargetTriple(Triple(TargetTriple.empty() ? "arm64-apple-macosx14.0.0" : TargetTriple));
  Out.setDataLayout(TargetLayout.empty() ? "e-m:o-i64:64-i128:128-n32:64-S128" : TargetLayout);
  if (Out.getDataLayout().getPointerSizeInBits() != 64 || Out.getDataLayout().isBigEndian())
    reject("native output requires a little-endian 64-bit target");
  Rules Contracts(Guest32Rules);
  std::set<std::string> RepresentationFacts;
  Contracts.layout(DL,Out,RepresentationFacts);
  if(!ImagePath.empty())RepresentationFacts.insert("image-catalog");
  std::map<const Value *, Value *> V;
  std::map<const Function *, Function *> Functions;
  std::map<FunctionType*,Function*> Dispatchers;
  std::map<const GlobalVariable*,GlobalVariable*> ExternalAddresses;
  uint64_t Next = 4096;
  // Explicit placements may intentionally overlap (interior labels). Automatic
  // definitions must never accidentally alias any explicitly placed image byte.
  for (const auto &G : Interfaces.globals)
    Next = std::max(Next,(uint64_t)G.second.offset + G.second.size);
  for (GlobalVariable &G : In->globals()) {
    if (!Globals.count(&G)) continue;
    auto Absolute = Interfaces.absoluteSymbols.find(G.getName().str());
    if (Absolute != Interfaces.absoluteSymbols.end()) {
      if (!G.isDeclaration() || G.isThreadLocal() || G.getAddressSpace())
        reject("absolute symbol must be an ordinary external declaration: " + G.getName());
      for (User *U : G.users()) {
        auto *Expression = dyn_cast<ConstantExpr>(U);
        if (!Expression || Expression->getOpcode() != Instruction::PtrToInt ||
            !Expression->getType()->isIntegerTy(32))
          reject("absolute symbol requires a 32-bit address value, not storage: " + G.getName());
      }
      V[&G] = ConstantInt::get(Type::getInt32Ty(C), Absolute->second);
      continue;
    }
    auto Placement = Interfaces.globals.find(G.getName().str());
    if (G.getAddressSpace()) reject("nondefault global address space");
    if (G.isThreadLocal()) reject("TLS global requires guest thread ownership");
    if (G.isDeclaration() && Placement == Interfaces.globals.end()) {
      if(!GuestExternals)reject("external global image placement: " + G.getName());
      ExternalAddresses[&G]=new GlobalVariable(Out,Type::getInt32Ty(C),true,GlobalValue::ExternalLinkage,nullptr,Prefix+"address_"+G.getName());
      continue;
    }
    if (!G.getValueType()->isSized()) {
      // Taking the address of an incomplete external type requires no guessed
      // layout or allocation. Only its owning image's verified coordinate is
      // consumed; typed dereferences still require a concrete LLVM type.
      if(!GuestExternals || !G.isDeclaration() || Placement==Interfaces.globals.end())
        reject("unproved unsized global definition");
      V[&G]=ConstantInt::get(Type::getInt32Ty(C),Placement->second.offset);
      continue;
    }
    if (G.hasInitializer() && !G.getInitializer()->isNullValue() && !GuestExternals)
      reject("nonzero static initializer/relocation");
    Next = alignTo(Next, DL.getABITypeAlign(G.getValueType()));
    auto Size = DL.getTypeAllocSize(G.getValueType()).getFixedValue();
    if (Placement != Interfaces.globals.end()) {
      if (Size > Placement->second.size) reject("global declaration exceeds placement: " + G.getName());
      V[&G] = ConstantInt::get(Type::getInt32Ty(C), Placement->second.offset);
      if(GuestExternals && G.hasInitializer() && !G.hasLocalLinkage())
        new GlobalVariable(Out,Type::getInt32Ty(C),true,GlobalValue::ExternalLinkage,
          ConstantInt::get(Type::getInt32Ty(C),Placement->second.offset),Prefix+"address_"+G.getName());
      Log << G.getName() << " " << Placement->second.offset << " " << Placement->second.size << '\n';
      Next = std::max(Next,(uint64_t)Placement->second.offset + Placement->second.size);
      continue;
    }
    if (!Size) reject("zero-sized global");
    if (Next + Size > UINT32_MAX) reject("global address overflow");
    V[&G] = ConstantInt::get(Type::getInt32Ty(C), Next);
    Log << G.getName() << " " << Next << " " << Size << '\n';
    Next += Size;
  }
  for (Function &F : *In) {
    auto Absolute = Interfaces.absoluteSymbols.find(F.getName().str());
    if (Absolute != Interfaces.absoluteSymbols.end()) {
      if (!F.isDeclaration() || F.isIntrinsic() || F.hasLocalLinkage())
        reject("absolute function symbol must be an external declaration: " + F.getName());
      if (Img.codes.count(symbolKey(F)))
        reject("absolute function symbol also has code identity: " + F.getName());
      for (User *U : F.users()) {
        auto *Expression = dyn_cast<ConstantExpr>(U);
        if (!Expression || Expression->getOpcode() != Instruction::PtrToInt ||
            !Expression->getType()->isIntegerTy(32))
          reject("absolute function symbol requires a 32-bit address value, not a call: " + F.getName());
      }
      V[&F] = ConstantInt::get(Type::getInt32Ty(C), Absolute->second);
      continue;
    }
    if (!Selected.count(&F) && !(GuestExternals && F.isDeclaration() && !F.isIntrinsic())) continue;
    if (F.isVarArg() && !GuestExternals) reject("varargs");
    // Flattening omits zero-length array elements; validate their types too.
    for (Argument &A : F.args()) valueType(A.getType());
    FunctionType *NativeType=guestSignature(F.getFunctionType(),C);
    auto Canonical=Img.codes.find(symbolKey(F));
    if(GuestExternals && Canonical!=Img.codes.end() && Canonical->second.definition)NativeType=guestSignature(Canonical->second.type(C),C);
    std::string Name=(Prefix+F.getName()).str();
    if(GuestExternals && Canonical!=Img.codes.end())Name=Canonical->second.native;
    auto *NF = Function::Create(NativeType,
                               F.hasLocalLinkage() && !GuestExternals?GlobalValue::InternalLinkage:GlobalValue::ExternalLinkage, Name, Out);
    if(F.hasLocalLinkage() && GuestExternals &&
       (Canonical==Img.codes.end() || !Canonical->second.addressTaken))
      NF->setVisibility(GlobalValue::HiddenVisibility);
    if(GuestExternals && !F.isDeclaration() && Canonical!=Img.codes.end() && Canonical->second.coalesce)NF->setLinkage(GlobalValue::WeakODRLinkage);
    if (Asan) NF->addFnAttr(Attribute::SanitizeAddress);
    if(F.hasFnAttribute(Attribute::ReturnsTwice) || (Canonical!=Img.codes.end() && Canonical->second.returnsTwice))NF->addFnAttr(Attribute::ReturnsTwice);
    if(F.hasFnAttribute(Attribute::NoReturn) || (Canonical!=Img.codes.end() && Canonical->second.noReturn))NF->addFnAttr(Attribute::NoReturn);
    Functions[&F] = NF;
    if(GuestExternals && !F.isDeclaration() && !F.hasLocalLinkage() && Canonical!=Img.codes.end()){
      auto Linkage=Canonical->second.coalesce?GlobalValue::WeakODRLinkage:GlobalValue::ExternalLinkage;
      new GlobalVariable(Out,Type::getInt32Ty(C),true,Linkage,
        ConstantInt::get(Type::getInt32Ty(C),Canonical->second.address),"guest32_code_address_"+F.getName());
    }
  }
  for (Function &F : *In) if (Selected.count(&F)) {
    Function *NF = Functions.at(&F);
    auto Arg = NF->arg_begin(); Value *Base = &*Arg++; Base->setName("ram");
    std::map<const BasicBlock *, BasicBlock *> Blocks;
    for (BasicBlock &BB : F) Blocks[&BB] = BasicBlock::Create(C, BB.getName(), NF);
    IRBuilder<> Arguments(Blocks.at(&F.getEntryBlock()));
    for(Argument &A:F.args())V[&A]=rebuildArgument(Arguments,A.getType(),Arg);
    auto Owner=Img.codes.find(symbolKey(F));
    if(GuestExternals && Owner!=Img.codes.end() && Owner->second.overlayOwner>=0){
      if(!Owner->second.address)reject("overlay entry requires stable code identity");
      runtime(Arguments,Out,"g32_check_code_image",Arguments.getVoidTy(),
        {Base,Arguments.getInt32(Owner->second.address),Arguments.getInt32(Owner->second.overlayOwner),NF});
    }
    Value *Homes=hasArgumentHomes(F.getFunctionType())?&*Arg:nullptr;
    Value *ImplicitR0=!Homes && Arg!=NF->arg_end()?&*Arg:nullptr;
    auto FunctionEdges=Img.edgesFor(In->getSourceFileName(),F.getName());
    bool HasFrame=false;
    for(BasicBlock &BB:F)for(Instruction &I:BB)if(isa<AllocaInst>(I))HasFrame=true;
    for(Argument &A:F.args())HasFrame|=A.hasByValAttr();
    for(unsigned Index:FunctionEdges)if(Img.registerEdges[Index].mode=="indirect-result")HasFrame=true;
    Value *Frame=nullptr;
    if(HasFrame){IRBuilder<> B(Blocks.at(&F.getEntryBlock()));Frame=runtime(B,Out,"g32_frame_enter",B.getPtrTy(),{Base});}
    // One original result home per static call, allocated once per invocation.
    // Repeated calls in loops reuse this home instead of growing guest RAM.
    std::map<const Instruction*,Value*> ResultHomes;
    for(BasicBlock &BB:F)for(Instruction &I:BB)if(auto *Call=dyn_cast<CallInst>(&I)){
      auto *Callee=directCallee(*Call);if(!Callee || !I.getDebugLoc())continue;
      for(unsigned Index:FunctionEdges)if(const auto &E=Img.registerEdges[Index];E.mode=="indirect-result" && E.target==Callee->getName() && E.line==I.getDebugLoc().getLine()){
        if(ResultHomes.count(&I) || E.resultBytes!=4 || !Call->getType()->isIntegerTy(32))reject("indirect result home shape");
        IRBuilder<> B(Blocks.at(&F.getEntryBlock()));
        ResultHomes[&I]=runtime(B,Out,"g32_stack_alloc",B.getInt32Ty(),{Base,Frame,B.getInt64(E.resultBytes),B.getInt32(4)});
      }
    }
    for(Argument &A:F.args())if(A.hasByValAttr()){
      IRBuilder<> B(Blocks.at(&F.getEntryBlock()));Type *T=A.getParamByValType();
      uint64_t Size=DL.getTypeAllocSize(T).getFixedValue();
      Value *Copy=runtime(B,Out,"g32_stack_alloc",B.getInt32Ty(),{Base,Frame,B.getInt64(Size),B.getInt32(DL.getABITypeAlign(T).value())});
      Value *Dest=runtime(B,Out,"g32_resolve",B.getPtrTy(),{Base,Copy,B.getInt32(Size),B.getInt32(0)});
      Value *Source=runtime(B,Out,"g32_resolve",B.getPtrTy(),{Base,V.at(&A),B.getInt32(Size),B.getInt32(0)});
      B.CreateMemCpy(Dest,Align(1),Source,Align(1),Size);V[&A]=Copy;
    }
    IRBuilder<> *Current=nullptr;
    auto Get = [&](Value *X) -> Value * {return constantValue(X,*Current,DL,V,Img,ExternalAddresses);};
    // Create all PHIs before translating edges, including loop backedges.
    for (BasicBlock &BB : F) for (PHINode &P : BB.phis())
      V[&P] = PHINode::Create(valueType(P.getType()), P.getNumIncomingValues(), "", Blocks.at(&BB));
    // LLVM block layout is not dominance order. Lower reachable definitions
    // before their non-PHI uses; PHIs/backedges remain resolved in the final
    // edge pass. Keep original unreachable blocks as well, without inventing
    // reachability or changing the original CFG.
    SmallVector<BasicBlock *> Order;
    std::set<BasicBlock *> Visited;
    for(BasicBlock *BB:ReversePostOrderTraversal<Function *>(&F)){
      Order.push_back(BB);Visited.insert(BB);
    }
    for(BasicBlock &BB:F)if(!Visited.count(&BB))Order.push_back(&BB);
    for (BasicBlock *Original : Order) {
      BasicBlock &BB=*Original;
      IRBuilder<> B(Blocks.at(&BB));
      Current=&B;
      Value *PreviousResult=nullptr;std::string PreviousTarget;
      bool PreviousSign=false,PreviousZero=false;
      std::function<Value*(Type*,Value*,bool)> LoadGuest;
      std::function<void(Type*,Value*,Value*,bool)> StoreGuest;
      auto Span=[&](Value *Offset,Type *T){
        if(!AbiPath.empty())return runtime(B,Out,"g32_resolve",B.getPtrTy(),{Base,Offset,B.getInt32(DL.getTypeStoreSize(T).getFixedValue()),B.getInt32(0)});
        return B.CreateGEP(B.getInt8Ty(),Base,B.CreateZExt(Offset,B.getInt64Ty()));
      };
      LoadGuest=[&](Type *T,Value *Offset,bool Volatile)->Value*{
        if(T->isAggregateType()){
          Value *Result=PoisonValue::get(valueType(T));
          unsigned Count=isa<StructType>(T)?cast<StructType>(T)->getNumElements():cast<ArrayType>(T)->getNumElements();
          for(unsigned J=0;J<Count;++J){
            Type *E=isa<StructType>(T)?cast<StructType>(T)->getElementType(J):cast<ArrayType>(T)->getElementType();
            uint64_t N=isa<StructType>(T)?DL.getStructLayout(cast<StructType>(T))->getElementOffset(J):J*DL.getTypeAllocSize(E).getFixedValue();
            Result=B.CreateInsertValue(Result,LoadGuest(E,B.CreateAdd(Offset,B.getInt32(N)),Volatile),{J});
          }return Result;
        }
        if(TypedState && DL.getTypeStoreSize(T).getFixedValue()<=8){
          Value *Bits=runtime(B,Out,"g32_read_bits",B.getInt64Ty(),{Base,Offset,B.getInt32(DL.getTypeStoreSize(T).getFixedValue()),B.getInt32(Volatile)});
          Type *VT=valueType(T);if(VT->isIntegerTy())return B.CreateZExtOrTrunc(Bits,VT);
          return B.CreateBitCast(B.CreateTrunc(Bits,IntegerType::get(C,VT->getPrimitiveSizeInBits().getFixedValue())),VT);
        }
        auto *L=B.CreateAlignedLoad(valueType(T),Span(Offset,T),Align(1));L->setVolatile(Volatile);return L;
      };
      StoreGuest=[&](Type *T,Value *Offset,Value *Value,bool Volatile){
        if(T->isAggregateType()){
          unsigned Count=isa<StructType>(T)?cast<StructType>(T)->getNumElements():cast<ArrayType>(T)->getNumElements();
          for(unsigned J=0;J<Count;++J){
            Type *E=isa<StructType>(T)?cast<StructType>(T)->getElementType(J):cast<ArrayType>(T)->getElementType();
            uint64_t N=isa<StructType>(T)?DL.getStructLayout(cast<StructType>(T))->getElementOffset(J):J*DL.getTypeAllocSize(E).getFixedValue();
            StoreGuest(E,B.CreateAdd(Offset,B.getInt32(N)),B.CreateExtractValue(Value,{J}),Volatile);
          }return;
        }
        if(TypedState && DL.getTypeStoreSize(T).getFixedValue()<=8){
          llvm::Value *Bits=Value;
          if(!Bits->getType()->isIntegerTy())Bits=B.CreateBitCast(Bits,IntegerType::get(C,Bits->getType()->getPrimitiveSizeInBits().getFixedValue()));
          Bits=B.CreateZExtOrTrunc(Bits,B.getInt64Ty());
          runtime(B,Out,"g32_write_bits",B.getVoidTy(),{Base,Offset,B.getInt32(DL.getTypeStoreSize(T).getFixedValue()),Bits,B.getInt32(Volatile)});return;
        }
        auto *S=B.CreateAlignedStore(Value,Span(Offset,T),Align(1));S->setVolatile(Volatile);
      };
      for (Instruction &I : BB) {
        if (isa<PHINode>(I)) continue;
        Contracts.instruction(I,Out,RepresentationFacts);
        Value *R = nullptr;
        if (auto *A = dyn_cast<AllocaInst>(&I)) {
          if(ArgumentHomes.count(A)){
            if(!Homes)reject("missing variadic formal home");
            V[&I]=B.CreateAdd(Homes,B.getInt32(ArgumentHomes.at(A)));continue;
          }
          Value *Bytes=B.CreateMul(B.CreateZExtOrTrunc(Get(A->getArraySize()),B.getInt64Ty()),B.getInt64(DL.getTypeAllocSize(A->getAllocatedType()).getFixedValue()));
          R=runtime(B,Out,"g32_stack_alloc",B.getInt32Ty(),{Base,Frame,Bytes,B.getInt32(A->getAlign().value())});
        } else if (auto *G = dyn_cast<GetElementPtrInst>(&I)) {
          SmallMapVector<Value *, APInt, 4> Vars; APInt Const(32, 0);
          if (!G->collectOffset(DL, 32, Vars, Const)) reject("nonlinear GEP");
          R = B.CreateAdd(Get(G->getPointerOperand()), B.getInt32(Const.getZExtValue()));
          for (auto &Term : Vars) {
            Value *Index = B.CreateSExtOrTrunc(Get(Term.first), B.getInt32Ty());
            R = B.CreateAdd(R, B.CreateMul(Index, B.getInt32(Term.second.getZExtValue())));
          }
        } else if (auto *L = dyn_cast<LoadInst>(&I)) {
          if (L->isAtomic() || (L->isVolatile() && !GuestExternals)) reject("atomic/volatile effect");
          R = LoadGuest(L->getType(),Get(L->getPointerOperand()),L->isVolatile());
        } else if (auto *S = dyn_cast<StoreInst>(&I)) {
          if (S->isAtomic() || (S->isVolatile() && !GuestExternals)) reject("atomic/volatile effect");
          StoreGuest(S->getValueOperand()->getType(),Get(S->getPointerOperand()),Get(S->getValueOperand()),S->isVolatile());R=nullptr;
        } else if(auto *X=dyn_cast<ExtractValueInst>(&I)){
          R=B.CreateExtractValue(Get(X->getAggregateOperand()),X->getIndices());
        } else if(auto *X=dyn_cast<InsertValueInst>(&I)){
          R=B.CreateInsertValue(Get(X->getAggregateOperand()),Get(X->getInsertedValueOperand()),X->getIndices());
        } else if(I.getOpcode()==Instruction::FNeg){
          R=B.CreateFNeg(Get(I.getOperand(0)));
        } else if (auto *X = dyn_cast<BinaryOperator>(&I)) {
          R = B.CreateBinOp(X->getOpcode(), Get(X->getOperand(0)), Get(X->getOperand(1)));
        } else if (auto *X = dyn_cast<ICmpInst>(&I)) {
          R = B.CreateICmp(X->getPredicate(), Get(X->getOperand(0)), Get(X->getOperand(1)));
        } else if (auto *X = dyn_cast<FCmpInst>(&I)) {
          R=B.CreateFCmp(X->getPredicate(),Get(X->getOperand(0)),Get(X->getOperand(1)));
        } else if (auto *X = dyn_cast<CastInst>(&I)) {
          Value *A = Get(X->getOperand(0)); Type *T = valueType(X->getType());
          if (X->getOpcode() == Instruction::PtrToInt || X->getOpcode() == Instruction::IntToPtr)
            R = B.CreateZExtOrTrunc(A, T);
          else if (A->getType() == T) R = A;
          else R = B.CreateCast(X->getOpcode(), A, T);
        } else if (auto *X = dyn_cast<SelectInst>(&I)) {
          R = B.CreateSelect(Get(X->getCondition()), Get(X->getTrueValue()), Get(X->getFalseValue()));
        } else if (auto *X = dyn_cast<CondBrInst>(&I)) {
          R = B.CreateCondBr(Get(X->getCondition()), Blocks.at(X->getSuccessor(0)), Blocks.at(X->getSuccessor(1)));
        } else if (auto *X = dyn_cast<UncondBrInst>(&I)) {
          R = B.CreateBr(Blocks.at(X->getSuccessor(0)));
        } else if (auto *X = dyn_cast<SwitchInst>(&I)) {
          auto *S=B.CreateSwitch(Get(X->getCondition()),Blocks.at(X->getDefaultDest()),X->getNumCases());
          for(auto Case:X->cases())S->addCase(Case.getCaseValue(),Blocks.at(Case.getCaseSuccessor()));R=S;
        } else if (auto *X = dyn_cast<ReturnInst>(&I)) {
          auto Contract=Img.codes.find(symbolKey(F));
          if(Contract!=Img.codes.end() && !Contract->second.returnHook.empty()){
            SmallVector<Value*> Args{Base};
            for(unsigned Index:Contract->second.returnArguments)Args.push_back(V.at(F.getArg(Index)));
            runtime(B,Out,Contract->second.returnHook,B.getVoidTy(),Args);
          }
          if(Frame){
            if(X->getReturnValue() && X->getReturnValue()->getType()->isPointerTy())
              runtime(B,Out,"g32_check_return",B.getVoidTy(),{Base,Frame,Get(X->getReturnValue())});
            runtime(B,Out,"g32_frame_leave",B.getVoidTy(),{Base,Frame});
          }
          R = X->getReturnValue() ? B.CreateRet(Get(X->getReturnValue())) : B.CreateRetVoid();
        } else if(isa<UnreachableInst>(I)){
          R=B.CreateUnreachable();
        } else if (auto *X = dyn_cast<CallInst>(&I)) {
          Function *Callee = directCallee(*X);
          if(!Callee && GuestExternals){
            SmallVector<Value*> Args{Base};SmallVector<Type*> Types;
            for(Value *A:X->args())flattenValue(B,Get(A),Args);
            for(Value *A:Args)Types.push_back(A->getType());
            FunctionType *Site=FunctionType::get(valueType(X->getType()),Types,false);
            auto *Dispatcher=indirectDispatcher(Out,Img,Interfaces,*In,Prefix,Site,Dispatchers);
            Args.insert(Args.begin()+1,Get(X->getCalledOperand()));
            R=B.CreateCall(Dispatcher,Args);V[&I]=R;continue;
          }
          if(Callee && Callee->isIntrinsic()){
            if(auto *M=dyn_cast<MemIntrinsic>(X)){
              Value *N=Get(M->getLength());
              auto Resolve=[&](Value *P){return runtime(B,Out,"g32_memory_span",B.getPtrTy(),{Base,Get(P),N});};
              Value *Dest=Resolve(M->getRawDest());
              if(auto *T=dyn_cast<MemTransferInst>(M)){
                if(isa<MemMoveInst>(M))R=B.CreateMemMove(Dest,Align(1),Resolve(T->getRawSource()),Align(1),N,M->isVolatile());
                else R=B.CreateMemCpy(Dest,Align(1),Resolve(T->getRawSource()),Align(1),N,M->isVolatile());
              }
              else R=B.CreateMemSet(Dest,Get(cast<MemSetInst>(M)->getValue()),N,Align(1),M->isVolatile());
            } else if(Callee->getIntrinsicID()==Intrinsic::fmuladd){
              SmallVector<Value*> Args;for(Value *A:X->args())Args.push_back(Get(A));
              R=B.CreateCall(Intrinsic::getOrInsertDeclaration(&Out,Intrinsic::fmuladd,{X->getType()}),Args);
            } else {
              switch(Callee->getIntrinsicID()){
              case Intrinsic::ctlz:case Intrinsic::cttz:case Intrinsic::ctpop:case Intrinsic::bswap:
              case Intrinsic::bitreverse:case Intrinsic::fshl:case Intrinsic::fshr:case Intrinsic::fabs:
              case Intrinsic::abs:case Intrinsic::smax:case Intrinsic::smin:case Intrinsic::umax:case Intrinsic::umin:
              case Intrinsic::sqrt:case Intrinsic::floor:case Intrinsic::ceil:case Intrinsic::trunc:
              case Intrinsic::round:case Intrinsic::roundeven:{
                SmallVector<Value*> Args;for(Value *A:X->args())Args.push_back(Get(A));
                R=B.CreateCall(Out.getOrInsertFunction(Callee->getName(),Callee->getFunctionType()),Args);break;
              }
              default:reject("intrinsic "+Callee->getName());
              }
            }
            V[&I]=R;continue;
          }
          auto Boundary = Interfaces.calls.find(Callee ? Callee->getName().str() : "");
          if (Boundary != Interfaces.calls.end()) {
            const auto &S = Boundary->second; SmallVector<Value *> GuestArgs;
            if(X->arg_size()!=S.args.size() || X->getType()!=ABI::nativeType(C,S.result))reject("callsite ABI signature: "+Callee->getName());
            auto BoundaryFacts=RepresentationFacts;BoundaryFacts.insert("typed-boundary");
            Contracts.apply("boundary",Out,BoundaryFacts);
            for (Value *A : X->args()) GuestArgs.push_back(Get(A));
            R = bridgeCall(B,Out,Base,S,GuestArgs);
            V[&I] = R; continue;
          }
          if (!Callee || !Functions.count(Callee))
            reject("external/indirect call boundary: " + I.getFunction()->getName() +
                   " -> " + (Callee ? Callee->getName() : StringRef("<indirect>")));
          SmallVector<Value *> Args{Base}; for (Value *A : X->args()) Args.push_back(Get(A));
          auto K=Img.codes.find(symbolKey(*Callee));
          bool Known=K!=Img.codes.end() && K->second.definition;
          const RegisterEdge *Edge=nullptr;
          for(unsigned Index:FunctionEdges)if(const auto &E=Img.registerEdges[Index];E.target==Callee->getName() && I.getDebugLoc() && E.line==I.getDebugLoc().getLine()){
            if(Edge)reject("duplicate register edge");Edge=&E;
          }
          if(Edge && Edge->mode=="previous-result"){
            if(X->arg_size()!=0 || Edge->argument!=0)reject("register result edge argument shape");
            if(PreviousTarget!=Edge->previous || !PreviousResult || !PreviousResult->getType()->isIntegerTy())reject("register edge producer mismatch in "+F.getName());
            if(PreviousResult->getType()->getIntegerBitWidth()>32)reject("register result exceeds one ARM register");
            Value *Word=PreviousResult;
            if(Word->getType()->getIntegerBitWidth()<32){
              if(PreviousSign==PreviousZero)reject("unproved upper ARM result bits");
              Word=PreviousSign?B.CreateSExt(Word,B.getInt32Ty()):B.CreateZExt(Word,B.getInt32Ty());
            }
            Args.push_back(Word);
          }else if(Edge && Edge->mode=="live-in"){
            if(!ImplicitR0)reject("missing register live-in");Args.push_back(ImplicitR0);
          }else if(Edge && Edge->mode=="dominating-global"){
            if(X->arg_size()!=0 || Edge->global.empty())reject("register global-value call shape");
            // Recover the original tested load through a linear predecessor
            // chain. Never reload mutable storage or guess a register value.
            BasicBlock *Next=&BB;LoadInst *Saved=nullptr;std::set<BasicBlock*> Seen;
            for(Instruction &Before:BB){
              if(&Before==&I)break;
              if(auto *Call=dyn_cast<CallInst>(&Before);Call && (!Call->getCalledFunction() || !Call->getCalledFunction()->isIntrinsic()))
                reject("register global-value has intervening call");
            }
            while(Seen.insert(Next).second){
              BasicBlock *Pred=Next->getSinglePredecessor();if(!Pred)break;
              auto *Branch=dyn_cast<CondBrInst>(Pred->getTerminator());
              auto *Cmp=Branch?dyn_cast<ICmpInst>(Branch->getCondition()):nullptr;
              auto *Zero=Cmp?dyn_cast<Constant>(Cmp->getOperand(1)):nullptr;
              auto *Load=Cmp?dyn_cast<LoadInst>(Cmp->getOperand(0)):nullptr;
              if(Load && (Load->getType()->isIntegerTy(32) || Load->getType()->isPointerTy()) && Zero && Zero->isNullValue() &&
                 Cmp->getPredicate()==ICmpInst::ICMP_NE && Branch->getSuccessor(0)==Next){
                int64_t Offset=0;auto *Global=dyn_cast<GlobalVariable>(GetPointerBaseWithConstantOffset(Load->getPointerOperand(),Offset,DL));
                if(Global && Global->getName()==Edge->global && Offset==Edge->offset){Saved=Load;break;}
              }
              for(Instruction &Before:*Pred)if(auto *Call=dyn_cast<CallInst>(&Before))
                if(!Call->getCalledFunction() || !Call->getCalledFunction()->isIntrinsic())reject("register global-value has intervening call");
              Next=Pred;
            }
            if(!Saved)reject("register global-value producer mismatch");
            Args.push_back(Get(Saved));
          }else if(Edge && Edge->mode=="branch-value"){
            // Original r0 is the saved field tested by the incoming branch.
            // Require that exact SSA load, not a later reload after callbacks.
            BasicBlock *Pred=BB.getSinglePredecessor();
            auto *Branch=Pred?dyn_cast<CondBrInst>(Pred->getTerminator()):nullptr;
            auto *Cmp=Branch?dyn_cast<ICmpInst>(Branch->getCondition()):nullptr;
            auto *Zero=Cmp?dyn_cast<ConstantInt>(Cmp->getOperand(1)):nullptr;
            auto *Load=Cmp?dyn_cast<LoadInst>(Cmp->getOperand(0)):nullptr;
            if(X->arg_size()!=0 || !Branch || Branch->getSuccessor(0)!=&BB || !Cmp ||
               Cmp->getPredicate()!=ICmpInst::ICMP_NE || !Zero || !Zero->isZero() ||
               !Load || !Load->getType()->isIntegerTy(32) || Edge->argument>=F.arg_size())
              reject("register branch-value shape mismatch");
            int64_t Offset=0;
            Value *Origin=GetPointerBaseWithConstantOffset(Load->getPointerOperand(),Offset,DL);
            if(Origin!=F.getArg(Edge->argument) || Offset!=Edge->offset)
              reject("register branch-value field mismatch");
            Args.push_back(Get(Load));
          }
          Type *ResultType=X->use_empty()?B.getVoidTy():valueType(X->getType());
          bool Preserved=Edge && Edge->mode=="preserved-argument";
          bool IndirectResult=Edge && Edge->mode=="indirect-result";
          if(IndirectResult){
            if(!Known || !K->second.type(C)->getReturnType()->isVoidTy() ||
               K->second.type(C)->getNumParams()==0 || !K->second.type(C)->getParamType(0)->isPointerTy() ||
               !ResultHomes.count(&I))reject("indirect result provider shape");
            Args.insert(Args.begin()+1,ResultHomes.at(&I));
          }
          R = guestCall(B,Functions.at(Callee),Args,(Preserved || IndirectResult)?B.getVoidTy():ResultType,K!=Img.codes.end() && K->second.signReturn,
                        X->getFunctionType()->isVarArg() || (GuestExternals && Known),Known?&K->second.used:nullptr,
                        hasArgumentHomes(Known?K->second.type(C):Callee->getFunctionType()));
          if(IndirectResult){
            Value *Address=runtime(B,Out,"g32_resolve",B.getPtrTy(),{Base,ResultHomes.at(&I),B.getInt32(4),B.getInt32(0)});
            auto *Loaded=B.CreateLoad(B.getInt32Ty(),Address);Loaded->setAlignment(Align(4));R=Loaded;
          }
          if(Preserved){if(Edge->argument+1>=Args.size())reject("register return argument index");R=adaptScalar(B,Args[Edge->argument+1],ResultType);}
          PreviousResult=R;PreviousTarget=Callee->getName().str();
          PreviousSign=X->hasRetAttr(Attribute::SExt) || Callee->hasRetAttribute(Attribute::SExt);
          PreviousZero=X->hasRetAttr(Attribute::ZExt) || Callee->hasRetAttribute(Attribute::ZExt);
        } else reject("instruction " + Twine(I.getOpcodeName()));
        V[&I] = R;
      }
    }
    for (BasicBlock &BB : F) for (PHINode &P : BB.phis()) {
      auto *NP = cast<PHINode>(V.at(&P));
      for (unsigned J = 0; J < P.getNumIncomingValues(); ++J)
        { IRBuilder<> Edge(Blocks.at(P.getIncomingBlock(J))->getTerminator());Current=&Edge;
          NP->addIncoming(Get(P.getIncomingValue(J)), Blocks.at(P.getIncomingBlock(J))); }
    }
  }
  if(GuestExternals){
    // One explicit, caller-invoked initializer per original C member.
    auto *Init=Function::Create(FunctionType::get(Type::getVoidTy(C),{PointerType::getUnqual(C)},false),GlobalValue::ExternalLinkage,
      Prefix+"initialize_"+Twine(hash_value(In->getSourceFileName())).str(),Out);
    IRBuilder<> B(BasicBlock::Create(C,"entry",Init));Value *Base=Init->getArg(0);
    for(GlobalVariable &G:In->globals())if(G.hasInitializer() && V.count(&G)){
      Contracts.apply("static-data",Out,RepresentationFacts);
      uint32_t Offset=(uint32_t)cast<ConstantInt>(V.at(&G))->getZExtValue();
      Value *P=runtime(B,Out,"g32_resolve",B.getPtrTy(),{Base,B.getInt32(Offset),B.getInt32(DL.getTypeAllocSize(G.getValueType()).getFixedValue()),B.getInt32(0)});
      B.CreateMemSet(P,B.getInt8(0),DL.getTypeAllocSize(G.getValueType()).getFixedValue(),Align(1));
      initializeConstant(B,Out,DL,Base,Offset,G.getInitializer(),V,Img,ExternalAddresses);
    }
    B.CreateRetVoid();
  }
  for (const auto &Entry : Interfaces.exports) {
    auto BoundaryFacts=RepresentationFacts;BoundaryFacts.insert("typed-boundary");
    Contracts.apply("boundary",Out,BoundaryFacts);
    const auto &S = Entry.second;
    if(S.entryOwner>=0){
      if(S.result.type=="ptr")reject("owner-bound pointer export requires a verified data lifetime contract");
      auto Code=Img.codes.find(symbolKey(*In->getFunction(Entry.first)));
      if(Code==Img.codes.end() || Code->second.overlayOwner!=S.entryOwner)
        reject("native export lacks matching original image owner: "+Entry.first);
    }
    if (Out.getFunction(S.native)) reject("export symbol collision: " + S.native);
    auto *Wrapper = Function::Create(ABI::nativeSignature(C,S),GlobalValue::ExternalLinkage,S.native,Out);
    if (Asan) Wrapper->addFnAttr(Attribute::SanitizeAddress);
    IRBuilder<> B(BasicBlock::Create(C,"entry",Wrapper));
    auto A = Wrapper->arg_begin(); Value *Base = &*A++;
    Value *Scope=nullptr;
    if(S.entryOwner>=0){
      Scope=runtime(B,Out,"g32_begin_entry_context",B.getPtrTy(),{Base,B.getInt32(S.entryOwner),Wrapper});
      Base=runtime(B,Out,"g32_entry_context_arena",B.getPtrTy(),{Scope});
    }
    SmallVector<Value *> NativeArgs, GuestArgs, CallArgs{Base};
    for (; A != Wrapper->arg_end(); ++A) NativeArgs.push_back(&*A);
    Value *Epoch = S.result.role == "owned" ? runtime(B,Out,"g32_epoch",B.getInt64Ty(),{Base}) : nullptr;
    for (unsigned J = 0; J < S.args.size(); ++J) {
      Value *G = S.args[J].type == "ptr" ? encode(B,Out,Base,NativeArgs[J],S.args[J],NativeArgs) : NativeArgs[J];
      GuestArgs.push_back(G); CallArgs.push_back(G);
    }
    Value *R = B.CreateCall(Functions.at(In->getFunction(Entry.first)),CallArgs);
    postconditions(B,Out,Base,S,GuestArgs,R,Epoch);
    if (S.result.type == "ptr") R = decode(B,Out,Base,R,S.result,GuestArgs);
    if(Scope)runtime(B,Out,"g32_end_entry_context",B.getVoidTy(),{Scope});
    if (S.result.type == "void") B.CreateRetVoid(); else B.CreateRet(R);
  }
  Contracts.evidence(Out);
  if (verifyModule(Out, &errs())) return 1;
  Mark(&LowerTimes::transform);
  std::error_code EC; raw_fd_ostream OS(argv[2], EC);
  if (EC) { errs() << EC.message() << '\n'; return 1; }
  Out.print(OS, nullptr);
  OS.close();if(OS.has_error())return 1;
  Mark(&LowerTimes::output);
  return 0;
}

// Finite declared job batch: private worker contexts, shared work within a worker.
// SPDX-License-Identifier: MIT
#include <atomic>
#include <filesystem>
#include <thread>

static int lowerBatch(const char *Request,const char *Report){
  auto Begin=std::chrono::steady_clock::now();
  auto Buffer=MemoryBuffer::getFile(Request);if(!Buffer)reject("lower batch request");
  StringRef Header=(*Buffer)->getBuffer(),Payload;
  bool Packed=Header.consume_front("HGABI1\n");
  if(Packed){
    size_t End=Header.find('\n');uint64_t Size=0;
    if(End==StringRef::npos || Header.take_front(End).getAsInteger(10,Size))reject("lower batch header length");
    Header=Header.drop_front(End+1);
    if(Size>Header.size())reject("truncated lower batch header");
    Payload=Header.drop_front(Size);Header=Header.take_front(Size);
  }
  auto Parsed=json::parse(Header);
  if(!Parsed){consumeError(Parsed.takeError());reject("lower batch JSON");}
  auto *Root=Parsed->getAsObject();if(!Root)reject("lower batch object");
  auto Workers=Root->getInteger("workers");
  auto *Rows=Root->getArray("jobs");
  if(!Workers || *Workers<1 || *Workers>64 || !Rows)reject("lower batch worker/job declaration");
  std::vector<std::vector<std::string>> Jobs;
  std::set<std::string> Inputs,Outputs;
  std::map<std::string,std::string> CanonicalPaths;
  auto Canonical=[&](const std::string &Path){
    auto Found=CanonicalPaths.find(Path);
    if(Found!=CanonicalPaths.end())return Found->second;
    return CanonicalPaths.emplace(Path,std::filesystem::weakly_canonical(Path).string()).first->second;
  };
  Inputs.insert(Canonical(Request));
  Outputs.insert(Canonical(Report));
  for(const auto &Row:*Rows){
    auto *Arguments=Row.getAsArray();
    if(!Arguments || Arguments->size()<3)reject("lower batch argument vector");
    std::vector<std::string> Args;
    for(const auto &Argument:*Arguments){
      auto Text=Argument.getAsString();if(!Text || Text->contains('\0'))reject("lower batch argument string");
      Args.push_back(Text->str());
    }
    if(Args[1].empty() || Args[1][0]=='-')reject("lower batch requires an IR input");
    Inputs.insert(Canonical(Args[1]));
    if(!Outputs.insert(Canonical(Args[2])).second)reject("duplicate lower batch output owner");
    for(size_t I=3;I<Args.size();++I){
      if(Args[I]=="--image" || Args[I]=="--native-ir" || Args[I]=="--abi"){
        if(++I==Args.size())reject("lower batch option value");
        Inputs.insert(Canonical(Args[I]));
      }else if(Args[I]=="--source-ir" || Args[I]=="--diagnose"){
        if(++I==Args.size())reject("lower batch option value");
        if(!Outputs.insert(Canonical(Args[I])).second)reject("duplicate lower batch output owner");
      }
    }
    Jobs.push_back(std::move(Args));
  }
  for(const auto &Path:Outputs)if(Inputs.count(Path))reject("lower batch output overwrites input");
  // Decode each distinct ABI once. Worker jobs share immutable native maps.
  // Standalone/legacy requests retain the file-based ABI interface.
  std::vector<ABI> ABIs;
  std::map<std::string,size_t> ABIPaths;
  if(Packed || Root->get("abi_lengths") || Root->get("abi_paths")){
    auto *Lengths=Root->getArray("abi_lengths");auto *Paths=Root->getObject("abi_paths");
    if(!Packed || !Lengths || !Paths)reject("lower batch ABI table");
    std::vector<StringRef> Buffers;
    for(const auto &Length:*Lengths){
      auto Size=Length.getAsInteger();
      if(!Size || *Size<0 || (uint64_t)*Size>Payload.size())reject("truncated lower batch ABI buffer");
      Buffers.push_back(Payload.take_front(*Size));Payload=Payload.drop_front(*Size);
    }
    if(!Payload.empty())reject("trailing lower batch ABI bytes");
    ABIs.resize(Buffers.size());
    std::atomic<size_t> NextABI{0};
    std::vector<std::thread> Decoders;
    for(unsigned I=0;I<std::min<size_t>(*Workers,Buffers.size());++I)
      Decoders.emplace_back([&]{
        while(true){
          size_t Index=NextABI.fetch_add(1);if(Index>=Buffers.size())break;
          auto Value=json::parse(Buffers[Index]);
          if(!Value){consumeError(Value.takeError());reject("lower batch ABI JSON");}
          auto *Object=Value->getAsObject();if(!Object)reject("lower batch ABI object");
          ABIs[Index].readObject(*Object);
        }
      });
    for(auto &Decoder:Decoders)Decoder.join();
    for(const auto &Path:*Paths){
      auto Index=Path.second.getAsInteger();
      if(!Index || *Index<0 || (uint64_t)*Index>=ABIs.size())reject("lower batch ABI index");
      ABIPaths.emplace(Path.first.str(),*Index);
    }
    for(const auto &Args:Jobs)for(size_t I=3;I<Args.size();++I)
      if(Args[I]=="--abi"){
        if(++I==Args.size() || !ABIPaths.count(Args[I]))reject("missing lower batch ABI buffer");
      }
  }
  if(auto EC=sys::fs::remove(Report))reject("cannot invalidate lower batch report: "+EC.message());
  struct Result { int Status=0;double Seconds=0;LowerTimes Times;std::string Log; };
  std::vector<Result> Results(Jobs.size());
  std::atomic<size_t> Next{0};std::atomic<bool> Failed{false};
  // One authoritative immutable catalog per declared path, shared by all jobs.
  // Dense job slots hold direct pointers; no worker rediscovers catalog identity.
  auto CatalogBegin=std::chrono::steady_clock::now();
  std::map<std::string,Image> Images;
  std::vector<const Image*> JobImages(Jobs.size(),nullptr);
  for(size_t J=0;J<Jobs.size();++J)for(size_t I=3;I<Jobs[J].size();++I)
    if(Jobs[J][I]=="--image"){
      const auto &Path=Jobs[J][++I];
      auto [Found,Inserted]=Images.try_emplace(CanonicalPaths.at(Path));
      if(Inserted)Found->second.read(Path);
      JobImages[J]=&Found->second;
    }
  double CatalogSeconds=std::chrono::duration<double>(std::chrono::steady_clock::now()-CatalogBegin).count();
  std::vector<std::thread> Threads;
  for(unsigned Worker=0;Worker<std::min<size_t>(*Workers,Jobs.size());++Worker)
    Threads.emplace_back([&]{
      LLVMContext Context;
      while(!Failed){
        size_t Index=Next.fetch_add(1);if(Index>=Jobs.size())break;
        auto &Args=Jobs[Index];std::vector<char*> Argv;
        for(auto &Arg:Args)Argv.push_back(Arg.data());
        auto Started=std::chrono::steady_clock::now();
        auto &R=Results[Index];
        raw_string_ostream Log(R.Log);
        const ABI *PreparedABI=nullptr;
        for(size_t I=3;I<Args.size();++I)if(Args[I]=="--abi"){
          auto Found=ABIPaths.find(Args[++I]);
          if(Found!=ABIPaths.end())PreparedABI=&ABIs[Found->second];
        }
        R.Status=lowerOne(Argv.size(),Argv.data(),&Context,JobImages[Index],&R.Times,&Log,PreparedABI);
        R.Seconds=std::chrono::duration<double>(std::chrono::steady_clock::now()-Started).count();
        if(R.Status)Failed=true;
      }
    });
  for(auto &Thread:Threads)Thread.join();
  if(Failed)return 1; // No successful batch report, hence no successful receipts.
  json::Array Records;
  for(size_t I=0;I<Jobs.size();++I){auto &R=Results[I];
    Records.push_back(json::Object{{"output",Jobs[I][2]},{"seconds",R.Seconds},{"stdout",R.Log},
      {"parse_seconds",R.Times.parse},{"catalog_seconds",R.Times.catalog},
      {"transform_seconds",R.Times.transform},{"output_seconds",R.Times.output}});
  }
  double Seconds=std::chrono::duration<double>(std::chrono::steady_clock::now()-Begin).count();
  std::error_code EC;raw_fd_ostream OS(Report,EC);if(EC)reject("lower batch report");
  OS<<formatv("{0:2}",json::Value(json::Object{{"jobs",std::move(Records)},
     {"catalog_loads",(int64_t)Images.size()},{"catalog_prepare_seconds",CatalogSeconds},{"abi_loads",(int64_t)ABIs.size()},
     {"abi_paths",(int64_t)ABIPaths.size()},{"seconds",Seconds}}))<<'\n';
  OS.close();return OS.has_error()?1:0;
}


int main(int argc,char **argv){
  if(argc==4 && StringRef(argv[1])=="--lower-batch")return lowerBatch(argv[2],argv[3]);
  return lowerOne(argc,argv);
}

// native_semantics.cpp
#include "llvm/ADT/SmallPtrSet.h"
#include "llvm/Analysis/AssumptionCache.h"
#include "llvm/Analysis/LazyValueInfo.h"
#include "llvm/Analysis/ValueTracking.h"
#include "llvm/IR/Constants.h"
#include "llvm/IR/ConstantRange.h"
#include "llvm/IR/Dominators.h"
#include "llvm/IR/IRBuilder.h"
#include "llvm/IR/InstIterator.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/Operator.h"
#include "llvm/IR/CFG.h"
#include "llvm/IR/GlobalAlias.h"
#include <map>
#include <set>

namespace NativeSemantics {
// Evidence-driven native address transports and registered table views.
// SPDX-License-Identifier: MIT
using namespace llvm;
namespace {
bool zero(Value *v) { auto *c=dyn_cast<ConstantInt>(v);return c && c->isZero(); }
// A pointer-typed leaf alone is insufficient: inttoptr is used for MMIO and
// guest identities. Never recover high bits from those numeric domains.
bool nativeRoot(Value *v, SmallPtrSetImpl<Value*> &seen,const std::set<std::string> *globals) {
 if(!seen.insert(v).second)return true;
 if(!v->getType()->isPointerTy()||v->getType()->getPointerAddressSpace()!=0)return false;
 // Pointer-typed loads can be raw serialized views. Their representation needs
 // the connected storage proof; a typed load alone cannot establish it.
 if(isa<LoadInst>(v))return false;
 if(auto *g=dyn_cast<GlobalVariable>(v))return
  (!g->isDeclaration()&&!g->isExternallyInitialized())||(globals&&globals->count(g->getName().str()));
 if(auto *a=dyn_cast<GlobalAlias>(v))return nativeRoot(a->getAliasee(),seen,globals);
 if(isa<IntToPtrInst>(v))return false;
 if(auto *c=dyn_cast<ConstantExpr>(v))if(c->getOpcode()==Instruction::IntToPtr)return false;
 if(auto *g=dyn_cast<GEPOperator>(v))return nativeRoot(g->getPointerOperand(),seen,globals);
 if(auto *p=dyn_cast<PHINode>(v)) {
  for(auto &x:p->incoming_values())if(!nativeRoot(x,seen,globals))return false;
  return true;
 }
 if(auto *s=dyn_cast<SelectInst>(v))return nativeRoot(s->getTrueValue(),seen,globals)&&nativeRoot(s->getFalseValue(),seen,globals);
 if(auto *c=dyn_cast<BitCastOperator>(v))return nativeRoot(c->getOperand(0),seen,globals);
 // Function/code identities are governed by the existing callback ABI rules.
 if(auto *c=dyn_cast<CallBase>(v))return c->getCalledFunction()!=nullptr;
 return isa<Argument>(v)||isa<AllocaInst>(v)||isa<ConstantPointerNull>(v);
}
struct Transport {
 const std::set<std::string> *globals;
 explicit Transport(const std::set<std::string> *globals=nullptr):globals(globals) {}
 SmallPtrSet<Value*,32> nodes;
 bool root=false, narrow=false;
 std::string reason;
 bool visit(Value *v) {
  if(!nodes.insert(v).second)return true;
  if(zero(v))return true;
  if(auto *c=dyn_cast<PtrToIntOperator>(v)) {
   if(!c->getType()->isIntegerTy(32)&&!c->getType()->isIntegerTy(64)) {reason="subword pointer observation is not a native address transport";return false;}
   SmallPtrSet<Value*,32> seen;
   if(!nativeRoot(c->getPointerOperand(),seen,globals)){reason="native-address leaf has no storage/ABI proof (numeric, MMIO, code or external symbol)";return false;}
   root=true;narrow|=c->getType()->getIntegerBitWidth()<64;return true;
  }
  if(auto *c=dyn_cast<CastInst>(v)) {
   if(c->isIntegerCast()) {
    if((!c->getType()->isIntegerTy(32)&&!c->getType()->isIntegerTy(64))||
       (!c->getOperand(0)->getType()->isIntegerTy(32)&&!c->getOperand(0)->getType()->isIntegerTy(64))) {
     reason="subword or extended integer representation needs a separate domain proof";return false;
    }
    narrow|=c->getType()->getIntegerBitWidth()<64;
    return visit(c->getOperand(0));
   }
  }
  if(auto *p=dyn_cast<PHINode>(v)) {
   for(auto &x:p->incoming_values())if(!visit(x))return false;
   return true;
  }
  if(auto *s=dyn_cast<SelectInst>(v))return visit(s->getTrueValue())&&visit(s->getFalseValue());
  reason=isa<BinaryOperator>(v)?"integer arithmetic needs an address-domain and overflow proof":
         isa<LoadInst>(v)?"memory transport needs a connected storage/alias proof":
         isa<CallBase>(v)?"call result needs an authoritative native ABI summary":
         "scalar or unknown transport leaf";
  return false;
 }
};
Value *recover(Value *v,std::map<Value*,Value*> &values) {
 if(auto it=values.find(v);it!=values.end())return it->second;
 auto *ptr=PointerType::getUnqual(v->getContext());
 if(zero(v))return ConstantPointerNull::get(ptr);
 if(auto *c=dyn_cast<PtrToIntOperator>(v))return c->getPointerOperand();
 if(auto *c=dyn_cast<CastInst>(v))return recover(c->getOperand(0),values);
 if(auto *p=dyn_cast<PHINode>(v)) {
  auto *n=PHINode::Create(ptr,p->getNumIncomingValues(),"native.address",p);
  values[v]=n;
  for(unsigned j=0;j<p->getNumIncomingValues();++j)n->addIncoming(recover(p->getIncomingValue(j),values),p->getIncomingBlock(j));
  return n;
 }
 auto *s=cast<SelectInst>(v);IRBuilder<> b(s);
 auto *a=recover(s->getTrueValue(),values),*c=recover(s->getFalseValue(),values);
 return values[v]=b.CreateSelect(s->getCondition(),a,c,"native.address");
}
json::Object site(Instruction &i,unsigned ordinal,StringRef rule) {
 std::string ir;raw_string_ostream out(ir);i.print(out);
 return json::Object{{"function",i.getFunction()->getName().str()},
  {"instruction",int64_t(ordinal)},{"ir",ir},{"rule",rule.str()},{"version",1}};
}
// Collect pointer and scalar leaves in the actual frontend's record type.
// Reject target-dependent integer types and packed/vector/opaque aggregates.
bool leaves(Type *t,const DataLayout &dl,uint64_t base,std::map<uint64_t,Type*> &out) {
 if(t->isPointerTy() || t->isIntegerTy(8) || t->isIntegerTy(16) || t->isIntegerTy(32)) {
  out[base]=t;return true;
 }
 if(auto *s=dyn_cast<StructType>(t)) {
  if(s->isOpaque()||s->isPacked())return false;
  auto *l=dl.getStructLayout(s);
  for(unsigned j=0;j<s->getNumElements();++j)if(!leaves(s->getElementType(j),dl,base+l->getElementOffset(j),out))return false;
  return true;
 }
 if(auto *a=dyn_cast<ArrayType>(t)) {
  if(a->getNumElements()>4096)return false;
  for(uint64_t j=0;j<a->getNumElements();++j)if(!leaves(a->getElementType(),dl,base+j*dl.getTypeAllocSize(a->getElementType()),out))return false;
  return true;
 }
 return false;
}
// Exact finite affine form, with source signed-overflow guarantees. An
// unflagged modular multiplication must remain an original-width operation.
struct Affine { Value *index=nullptr;uint64_t offset=0;bool valid=false; };
Affine affine(Value *v,uint64_t stride) {
 if(auto *c=dyn_cast<ConstantInt>(v))return c->getBitWidth()<=64?Affine{nullptr,c->getZExtValue(),true}:Affine{};
 if(auto *c=dyn_cast<SExtInst>(v))return affine(c->getOperand(0),stride);
 if(auto *b=dyn_cast<BinaryOperator>(v)) {
  if(b->getOpcode()==Instruction::Add && b->hasNoSignedWrap()) {
   for(unsigned j=0;j<2;++j)if(auto *c=dyn_cast<ConstantInt>(b->getOperand(j))) {
    if(c->isNegative()||c->getBitWidth()>64)return {};
    auto a=affine(b->getOperand(1-j),stride);
    if(UINT64_MAX-a.offset<c->getZExtValue())return {};
    a.offset+=c->getZExtValue();return a;
   }
  }
  if(b->getOpcode()==Instruction::Mul && b->hasNoSignedWrap())
   for(unsigned j=0;j<2;++j)if(auto *c=dyn_cast<ConstantInt>(b->getOperand(j)))
    if(c->equalsInt(stride))return {b->getOperand(1-j),0,true};
  if(b->getOpcode()==Instruction::Shl && b->hasNoSignedWrap())
   if(auto *c=dyn_cast<ConstantInt>(b->getOperand(1)))
    if(c->getZExtValue()<63 && (uint64_t(1)<<c->getZExtValue())==stride)return {b->getOperand(0),0,true};
 }
 return {};
}
bool typedConsumers(Value *v,Type *record,Type *leaf,SmallPtrSetImpl<Value*> &seen) {
 if(!seen.insert(v).second)return true;
 if(v->use_empty())return false;
 for(auto *u:v->users()) {
  if(auto *l=dyn_cast<LoadInst>(u)) {
   if(l->getPointerOperand()!=v || l->getType()!=leaf || l->isAtomic()||l->isVolatile())return false;
  }else if(auto *g=dyn_cast<GetElementPtrInst>(u)) {
   if(g->getSourceElementType()!=record || g->getPointerOperand()!=v)return false;
   // Typed record indexing is already native. Retain its range/field semantics.
  }else return false;
 }
 return true;
}
} // namespace

json::Array nativeSemanticRules(Module &m,const json::Array &tables,const json::Array &globalFacts,bool apply) {
 json::Array rows;
 std::set<std::string> globals;for(auto &v:globalFacts)globals.insert(v.getAsString()->str());
 std::map<std::string,const json::Object*> contracts;
 for(auto &t:tables)if(auto *o=t.getAsObject()) {
  auto name=o->getString("symbol")->str();
  if(contracts.count(name))contracts[name]=nullptr;else contracts[name]=o;
 }
 const auto &dl=m.getDataLayout();
 // Original ARM32 ABI. Leaf restrictions below exclude long/enum/vector or
 // packed-layout guesses; storage contracts must independently agree.
 DataLayout arm("e-p:32:32-i64:64-v128:64:128-a:0:32-n32-S64");
 for(auto &f:m)if(!f.isDeclaration()) {
  AssumptionCache ac(f);LazyValueInfo lvi(&f,&ac);
  SmallVector<Instruction*> work;for(auto &i:instructions(f))work.push_back(&i);
  unsigned ordinal=0;
  for(auto *i:work) {
   ++ordinal;
   if(auto *c=dyn_cast<IntToPtrInst>(i)) {
    Transport t(&globals);bool proved=t.visit(c->getOperand(0))&&t.root&&t.narrow;
    // Numeric inttoptr constants are identities, not failed native transports.
    if(!t.root && (isa<Constant>(c->getOperand(0))||isa<Argument>(c->getOperand(0))))continue;
    auto row=site(*i,ordinal,"R1");row["domain"]=proved?"native-pointer":"unknown";
    row["status"]=proved?"transformed":"blocked";
    row["reason"]=proved?"native roots; casts/PHI/select/null only; integer observations retained":
       (t.reason.empty()?"no proved loss of native pointer bits":t.reason);
    if(proved&&apply) {
     std::map<Value*,Value*> values;auto *v=recover(c->getOperand(0),values);
     c->replaceAllUsesWith(v); // Retain original nodes for unrelated low-bit observers.
    }
    rows.push_back(std::move(row));
   }
   auto *g=dyn_cast<GetElementPtrInst>(i);
   if(!g)continue;
   auto *global=dyn_cast<GlobalVariable>(g->getPointerOperand()->stripPointerCasts());
   if(!global)continue;
   auto found=contracts.find(global->getName().str());
   if(found==contracts.end()) {
    if(!g->getSourceElementType()->isIntegerTy(8))continue;
    std::map<uint64_t,Type*> ls;
    if(!leaves(global->getValueType(),dl,0,ls)||!llvm::any_of(ls,[](auto &v){return v.second->isPointerTy();}))continue;
    auto row=site(*i,ordinal,"R2");row["owner"]=global->getName().str();row["domain"]="unknown-table";
    row["status"]="blocked";row["reason"]="pointer-bearing storage has no validated original/native registry contract";
    rows.push_back(std::move(row));continue;
   }
   if(!found->second||global->hasLocalLinkage()) {
    auto row=site(*i,ordinal,"R2");row["owner"]=global->getName().str();row["domain"]="unknown-table";
    row["status"]="blocked";row["reason"]="storage identity is ambiguous or locally shadows a registered provider";
    rows.push_back(std::move(row));continue;
   }
   auto &contract=*found->second;
   auto row=site(*i,ordinal,"R2");row["owner"]=global->getName().str();row["domain"]="native-table";
   row["status"]="blocked";
   auto prove=[&]()->std::string {
    auto *a=dyn_cast<ArrayType>(global->getValueType());
    if(!a||!a->getNumElements()||a->getNumElements()>4096)return "storage declaration is not a bounded typed array";
    auto *record=a->getElementType();
    std::map<uint64_t,Type*> oldLeaves,newLeaves;
    if(!leaves(a,arm,0,oldLeaves)||!leaves(a,dl,0,newLeaves))return "record contains unsupported or target-dependent leaves";
    if(int64_t(arm.getTypeAllocSize(a))!=contract.getInteger("source_size"))return "original type extent disagrees with registered storage";
    if(int64_t(dl.getTypeAllocSize(a))!=contract.getInteger("native_size"))return "native type extent disagrees with registered storage";
    auto pointers=[](auto &ls){std::set<int64_t> r;for(auto &[o,t]:ls)if(t->isPointerTy())r.insert(o);return r;};
    auto positions=[](const json::Array *a){std::set<int64_t> r;if(a)for(auto &v:*a)r.insert(*v.getAsInteger());return r;};
    if(pointers(oldLeaves)!=positions(contract.getArray("source_pointers"))||pointers(newLeaves)!=positions(contract.getArray("native_pointers")))return "pointer slots (including null) disagree with storage contract";
    auto translate=[&](uint64_t offset) {
     uint64_t target=offset;
     for(auto p:pointers(oldLeaves))if(uint64_t(p)<offset)target+=4;
     if(auto *insertions=contract.getArray("insertions"))for(auto &v:*insertions) {
      auto &o=*v.getAsObject();if(uint64_t(*o.getInteger("offset"))<=offset)target+=*o.getInteger("bytes");
     }
     return target;
    };
    auto nativeLeaf=newLeaves.begin();
    for(auto &[offset,t]:oldLeaves) {
     if(nativeLeaf==newLeaves.end()||nativeLeaf->second!=t||translate(offset)!=nativeLeaf->first)return "scalar/pointer field correspondence disagrees with registered insertions";
     if(!t->isPointerTy()) {
      auto width=arm.getTypeStoreSize(t).getFixedValue();
      if(translate(offset+width-1)!=nativeLeaf->first+width-1)return "registered insertion splits a scalar field";
     }
     ++nativeLeaf;
    }
    uint64_t oldStride=arm.getTypeAllocSize(record),newStride=dl.getTypeAllocSize(record);
    row["original_stride"]=int64_t(oldStride);row["native_stride"]=int64_t(newStride);
    if(g->getSourceElementType()==a) {
     row["status"]="already-correct";
     return "typed native array indexing agrees with registered storage; no representation rewrite required (range/lifetime not certified)";
    }
    if(!g->getSourceElementType()->isIntegerTy(8)||g->getNumIndices()!=1)return "consumer is neither typed array indexing nor a supported byte view";
    if(oldStride==newStride){row["status"]="already-correct";return "selected record stride is already native; no rewrite required";}
    auto expression=affine(g->idx_begin()->get(),oldStride);
    if(!expression.valid)return "offset needs a proved affine record index and nonmodular arithmetic";
    if(!expression.index)return "constant byte coordinate needs original-versus-native source provenance; equal offsets are not evidence";
    uint64_t field=expression.offset%oldStride,extra=expression.offset/oldStride;
    std::map<uint64_t,Type*> oldRecord,newRecord;
    leaves(record,arm,0,oldRecord);leaves(record,dl,0,newRecord);
    auto leaf=oldRecord.find(field);
    if(leaf==oldRecord.end())return "byte offset does not select a declared field";
    auto target=newRecord.begin();auto original=oldRecord.begin();
    while(original->first!=field){++original;++target;}
    SmallPtrSet<Value*,32> seen;
    if(!typedConsumers(g,field==0?record:nullptr,leaf->second,seen))return "raw alias escapes beyond typed record/field consumers";
    if(expression.index) {
     if(!expression.index->getType()->isIntegerTy()||expression.index->getType()->getIntegerBitWidth()>64)return "unsupported index width";
     auto range=lvi.getConstantRange(expression.index,g,false);
     if(range.isEmptySet()||range.getSignedMin().isNegative()||
        range.getSignedMax().getZExtValue()>=a->getNumElements()||
        extra>=a->getNumElements()-range.getSignedMax().getZExtValue())return "record index bounds are not proved";
    }else if(extra>=a->getNumElements())return "constant record index outside storage";
    row["original_field_offset"]=int64_t(field);row["native_field_offset"]=int64_t(target->first);
    row["status"]="transformed";
    if(apply) {
     IRBuilder<> b(g);auto *i64=b.getInt64Ty();Value *index=b.getInt64(extra);
     if(expression.index)index=b.CreateAdd(b.CreateSExtOrTrunc(expression.index,i64),index);
     auto *address=b.CreateGEP(a,global,{b.getInt64(0),index},"native.record");
     if(target->first)address=b.CreateGEP(b.getInt8Ty(),address,b.getInt64(target->first),"native.field");
     g->replaceAllUsesWith(address);
    }
    return "registered storage, ARM32/native leaf layouts, typed consumer and bounded affine index agree";
   };
   row["reason"]=prove();rows.push_back(std::move(row));
  }
 }
 return rows;
}

namespace {
Value *uncast(Value *v) {
 while(auto *c=dyn_cast<CastInst>(v)) {
  if(!c->isIntegerCast())break;v=c->getOperand(0);
 }
 return v;
}
// A service's cancellation proof refers to typed paths, not native byte offsets.
bool fieldAddress(Value *v,Value *owner,StringRef type,unsigned field) {
 auto *g=dyn_cast<GetElementPtrInst>(v);
 if(!g||g->getPointerOperand()!=owner||g->getNumIndices()!=2)return false;
 auto *s=dyn_cast<StructType>(g->getSourceElementType());
 if(!s||s->getName()!=type)return false;
 auto idx=g->idx_begin();auto *a=dyn_cast<ConstantInt>(idx->get());++idx;
 auto *b=dyn_cast<ConstantInt>(idx->get());return a&&a->isZero()&&b&&b->equalsInt(field);
}
bool complementKey(Value *v,Value *key) {
 auto *x=dyn_cast<BinaryOperator>(uncast(v));
 if(!x||x->getOpcode()!=Instruction::Xor)return false;
 for(unsigned j=0;j<2;++j)if(auto *c=dyn_cast<ConstantInt>(x->getOperand(j)))if(c->isMinusOne()) {
  auto *shift=dyn_cast<BinaryOperator>(uncast(x->getOperand(1-j)));
  if(!shift||shift->getOpcode()!=Instruction::Shl)return false;
  auto *one=dyn_cast<ConstantInt>(shift->getOperand(0));
  return one&&one->isOne()&&uncast(shift->getOperand(1))==key;
 }
 return false;
}
bool cancellation(Function &f,const json::Object &effect) {
 auto *proof=effect.getObject("cancel_before_destroy");if(!proof)return true;
 auto ownerIndex=effect.getInteger("owner_argument"),keyIndex=effect.getInteger("key_argument");
 if(!ownerIndex||!keyIndex||unsigned(*ownerIndex)>=f.arg_size()||unsigned(*keyIndex)>=f.arg_size())return false;
 auto *owner=f.getArg(*ownerIndex),*key=f.getArg(*keyIndex);
 auto type=proof->getString("type");auto field=proof->getInteger("mask_field");
 auto release=proof->getString("release");if(!type||!field||!release)return false;
 SmallVector<StoreInst*> cancels;
 for(auto &i:instructions(f))if(auto *s=dyn_cast<StoreInst>(&i)) {
  if(s->isAtomic()||s->isVolatile()||!fieldAddress(s->getPointerOperand(),owner,*type,*field))continue;
  auto *b=dyn_cast<BinaryOperator>(uncast(s->getValueOperand()));
  if(!b||b->getOpcode()!=Instruction::And)continue;
  for(unsigned j=0;j<2;++j)if(auto *l=dyn_cast<LoadInst>(uncast(b->getOperand(j))))
   if(fieldAddress(l->getPointerOperand(),owner,*type,*field)&&complementKey(b->getOperand(1-j),key))cancels.push_back(s);
 }
 if(cancels.empty())return false;
 // Dominance alone is insufficient if an intervening store or callback can
 // reinstate the pending bit. Unknown effects cannot validate this boundary.
 for(auto &i:instructions(f)) {
  if(auto *c=dyn_cast<CallBase>(&i)) {
   auto *d=c->getCalledFunction();if(!d||d->getName()!=*release)return false;
  }
  if(auto *s=dyn_cast<StoreInst>(&i)) {
   if(llvm::is_contained(cancels,s))continue;
   if(getUnderlyingObject(s->getPointerOperand())!=owner)continue;
   Value *address=s->getPointerOperand();bool separate=false;
   while(auto *g=dyn_cast<GetElementPtrInst>(address)) {
    if(g->getPointerOperand()==owner) {
     auto *record=dyn_cast<StructType>(g->getSourceElementType());
     if(record&&record->getName()==*type&&g->getNumIndices()==2) {
      auto idx=g->idx_begin();auto *z=dyn_cast<ConstantInt>(idx->get());++idx;
      auto *n=dyn_cast<ConstantInt>(idx->get());
      separate=z&&z->isZero()&&n&&!n->equalsInt(*field);
     }
     break;
    }
    address=g->getPointerOperand();
   }
   if(!separate)return false;
  }
 }
 DominatorTree dt(f);bool sawRelease=false;
 for(auto &i:instructions(f)) {
  bool boundary=isa<ReturnInst>(i);
  if(auto *c=dyn_cast<CallBase>(&i))if(auto *d=c->getCalledFunction())
   if(d->getName()==*release){boundary=true;sawRelease=true;}
  if(boundary&&!llvm::any_of(cancels,[&](StoreInst *s){return dt.dominates(s,&i);}))return false;
 }
 return sawRelease;
}
std::string valueText(Value *v) {
 std::string s;raw_string_ostream o(s);v->printAsOperand(o,false);return s;
}
}

json::Array nativeResourceRules(Module &m,const json::Array &effects) {
 std::map<std::string,const json::Object*> summaries;
 for(auto &v:effects)if(auto *s=v.getAsObject())summaries[s->getString("function")->str()]=s;
 json::Array rows;
 for(auto &f:m)if(!f.isDeclaration()) {
  if(auto found=summaries.find(f.getName().str());found!=summaries.end())
   if(found->second->getObject("cancel_before_destroy")) {
    auto row=site(*f.getEntryBlock().begin(),0,"R5");row["effect"]="cancel-before-destroy";
    bool valid=cancellation(f,*found->second);row["status"]=valid?"validated":"rejected";
    row["reason"]=valid?"matching owner/key mask cancellation dominates every release and return, including the null-resource path":
                              "required owner/key cancellation does not dominate every release and return";
    rows.push_back(std::move(row));
   }
  struct Event {CallBase *call;const json::Object *summary;Value *owner,*key;unsigned ordinal;};
  SmallVector<Event> events;unsigned ordinal=0;
  for(auto &i:instructions(f)) {
   ++ordinal;auto *c=dyn_cast<CallBase>(&i);if(!c)continue;
   auto *d=c->getCalledFunction();if(!d)continue;
   auto found=summaries.find(d->getName().str());if(found==summaries.end())continue;
   auto &s=*found->second;auto owner=s.getInteger("owner_argument"),key=s.getInteger("key_argument");
   if(!owner||*owner<0||unsigned(*owner)>=c->arg_size())continue;
   Value *k=nullptr;if(key&&*key>=0&&unsigned(*key)<c->arg_size())k=uncast(c->getArgOperand(*key));
   events.push_back({c,&s,c->getArgOperand(*owner)->stripPointerCasts(),k,ordinal});
  }
  DominatorTree dt(f);
  for(auto &e:events) {
   auto kind=*e.summary->getString("effect");
   auto row=site(*e.call,e.ordinal,kind=="external-view"?"R6":"R5");
   row["effect"]=kind.str();row["callee"]=e.call->getCalledFunction()->getName().str();
   row["owner"]=valueText(e.owner);if(e.key)row["key"]=valueText(e.key);
   row["domain"]=e.summary->getString("domain")->str();
   row["status"]="obligation";
   row["reason"]=kind=="external-view"?"raw unpack boundary: input extent, asset type, native-view ownership and transitive consumers require proof":
                 "event indexed; incoming owner lifetime and asynchronous/callback ordering remain obligations";
   if(kind=="schedule") {
    Event *previous=nullptr;
    for(auto &p:events)if(&p!=&e&&p.owner==e.owner&&p.key==e.key&&dt.dominates(p.call,e.call))
     if(!previous||dt.dominates(previous->call,p.call))previous=&p;
    if(previous) {
     auto prior=*previous->summary->getString("effect");
     if(prior=="destroy") {
      row["status"]="violation";
      row["reason"]="schedule follows a dominating destroy of the same owner/key; cancellation at destruction cannot legalize this producer";
      row["previous_instruction"]=int64_t(previous->ordinal);
      // An unknown intervening owner consumer can reacquire or transfer it.
      for(auto &i:instructions(f))if(auto *c=dyn_cast<CallBase>(&i))
       if(c!=previous->call&&c!=e.call&&dt.dominates(previous->call,c)&&dt.dominates(c,e.call)) {
        auto *d=c->getCalledFunction();if(d&&summaries.count(d->getName().str()))continue;
        for(auto &arg:c->args())if(arg->stripPointerCasts()==e.owner) {
         row["status"]="obligation";row["reason"]="owner escapes to an unknown effect between destroy and schedule";
        }
       }
     }
    }
   }
   rows.push_back(std::move(row));
  }
 }
 return rows;
}

// Fuse a proved resource loader/unpacker pair into its existing retained native
// getter. No new decoder, allocation policy, raw-byte view or runtime provider.
namespace {
bool closedOwner(Value *root,CallInst *unpack,StringRef release,unsigned &visited,
                 std::string &reason) {
 auto &m=*unpack->getModule();SmallVector<Value*> pending{root};SmallPtrSet<Value*,32> seen;
 std::set<std::pair<StructType*,unsigned>> fields;
 auto field=[](Value *address)->std::optional<std::pair<StructType*,unsigned>> {
  auto *g=dyn_cast<GetElementPtrInst>(address);if(!g||g->getNumIndices()!=2)return std::nullopt;
  auto *s=dyn_cast<StructType>(g->getSourceElementType());if(!s||s->isOpaque())return std::nullopt;
  auto idx=g->idx_begin();auto *zeroIndex=dyn_cast<ConstantInt>(idx->get());++idx;
  auto *member=dyn_cast<ConstantInt>(idx->get());
  if(!zeroIndex||!zeroIndex->isZero()||!member||member->getZExtValue()>=s->getNumElements())return std::nullopt;
  return std::make_pair(s,unsigned(member->getZExtValue()));
 };
 while(!pending.empty()) {
  auto *value=pending.pop_back_val();if(!seen.insert(value).second)continue;
  if(seen.size()>4096){reason="owner graph exceeds finite proof bound";return false;}
  for(auto *u:value->users()) {
   if(u==unpack)continue;
   if(auto *r=dyn_cast<ReturnInst>(u)) {
    auto *f=r->getFunction();
    if(!f->hasLocalLinkage()){reason="returned owner escapes the closed module";return false;}
    for(auto *fu:f->users()) {
     auto *call=dyn_cast<CallInst>(fu);
     if(!call||call->getCalledFunction()!=f){reason="returned owner crosses an indirect or address-taken boundary";return false;}
     pending.push_back(call);
    }
   }else if(auto *s=dyn_cast<StoreInst>(u)) {
    if(s->getValueOperand()!=value||s->isAtomic()||s->isVolatile()){reason="owner has a raw or volatile storage observer";return false;}
    auto key=field(s->getPointerOperand());if(!key){reason="owner escapes to unproved storage";return false;}
    // Typed field loads alone do not exclude raw observers of their enclosing
    // allocation. Until that graph is proved, admit only nonescaping local
    // aggregate storage. In particular, a callback context is not a proof.
    auto *storage=dyn_cast<AllocaInst>(getUnderlyingObject(s->getPointerOperand()));
    if(!storage){reason="owner stored in an enclosing allocation needs a complete raw-alias/callback ownership proof";return false;}
    SmallVector<Value*> addresses{storage};SmallPtrSet<Value*,32> aliases;
    while(!addresses.empty()) {
     auto *address=addresses.pop_back_val();if(!aliases.insert(address).second)continue;
     for(auto *alias:address->users()) {
      if(auto *g=dyn_cast<GetElementPtrInst>(alias)){addresses.push_back(g);continue;}
      if(auto *l=dyn_cast<LoadInst>(alias)) {if(!l->getType()->isAggregateType()&&!l->isAtomic()&&!l->isVolatile())continue;}
      if(auto *store=dyn_cast<StoreInst>(alias)) {if(store->getPointerOperand()==address&&!store->getValueOperand()->getType()->isAggregateType()&&!store->isAtomic()&&!store->isVolatile())continue;}
      reason="enclosing owner storage has an unproved raw observer";return false;
     }
    }
    if(fields.insert(*key).second)for(auto &f:m)for(auto &i:instructions(f))if(auto *g=dyn_cast<GetElementPtrInst>(&i))
     if(field(g)==key)for(auto *alias:g->users()) {
      if(auto *l=dyn_cast<LoadInst>(alias)) {
       if(l->isAtomic()||l->isVolatile()||!l->getType()->isPointerTy()){reason="owner slot has a fixed-width or volatile observer";return false;}
       pending.push_back(l);
      }else if(auto *store=dyn_cast<StoreInst>(alias)) {
       if(store->getPointerOperand()!=g||store->isAtomic()||store->isVolatile()||!store->getValueOperand()->getType()->isPointerTy()){reason="owner slot has an incompatible store";return false;}
      }else {reason="owner slot address escapes its typed storage graph";return false;}
     }
   }else if(auto *call=dyn_cast<CallInst>(u)) {
    auto *f=call->getCalledFunction();
    if(f&&f->getName()==release&&call->arg_size()==1&&call->getArgOperand(0)==value)continue;
    if(!f||f->isDeclaration()||!f->hasLocalLinkage()){reason="owner escapes to an unknown service or cross-module consumer";return false;}
    for(unsigned j=0;j<call->arg_size();++j)if(call->getArgOperand(j)==value) {
     if(j>=f->arg_size()){reason="owner escapes through varargs";return false;}
     pending.push_back(f->getArg(j));
    }
   }else if(auto *c=dyn_cast<ICmpInst>(u)) {
    if(!c->isEquality()||(!isa<ConstantPointerNull>(c->getOperand(0))&&!isa<ConstantPointerNull>(c->getOperand(1)))){reason="owner address identity is observed";return false;}
   }else if(isa<PHINode>(u)||isa<SelectInst>(u)||isa<BitCastInst>(u))pending.push_back(cast<Value>(u));
   else {reason="owner has a raw-byte or unproved alias observer";return false;}
  }
 }
 visited=seen.size();return true;
}
}
json::Array nativeResourceFusions(Module &m,const json::Array &contracts,bool apply) {
 json::Array rows;
 for(auto &f:m)if(!f.isDeclaration()) {
  DominatorTree dt(f);SmallVector<CallInst*> calls;std::map<Instruction*,unsigned> locators;
  unsigned ordinal=0;for(auto &i:instructions(f)){locators[&i]=++ordinal;if(auto *c=dyn_cast<CallInst>(&i))calls.push_back(c);}
  for(auto *raw:calls)for(auto &v:contracts) {
   auto &contract=*v.getAsObject();auto *unpacker=raw->getCalledFunction();
   if(!unpacker||unpacker->getName()!=*contract.getString("unpack"))continue;
   if(raw->arg_size())if(auto *load=dyn_cast<CallInst>(raw->getArgOperand(0)))
    if(load->getCalledFunction()&&load->getCalledFunction()->getName()!=*contract.getString("load"))continue;
   auto row=site(*raw,locators[raw],"R6");row["domain"]="serialized-resource-to-retained-native-view";
   row["status"]="blocked";
   auto prove=[&]()->std::string {
    if(raw->arg_size()!=2||!raw->getType()->isIntegerTy(32)||!raw->getArgOperand(1)->getType()->isPointerTy())return "unpack signature differs from typed service contract";
    auto *load=dyn_cast<CallInst>(raw->getArgOperand(0));
    if(!load||!load->getCalledFunction()||load->getCalledFunction()->getName()!=*contract.getString("load"))return "raw resource does not come directly from the contracted loader";
    if(load->arg_size()!=5||!load->getType()->isPointerTy()||load->getParent()!=raw->getParent())return "load/unpack ownership requires a straight-line pair";
    if(load->getCallingConv()!=CallingConv::C||raw->getCallingConv()!=CallingConv::C||load->isMustTailCall()||raw->isMustTailCall()||load->hasOperandBundles()||raw->hasOperandBundles())return "nonstandard calling convention or operand bundle";
    if(auto *required=contract.getArray("require_zero_arguments"))for(auto &v:*required) {
     auto index=v.getAsInteger();
     if(!index||*index<0||*index>=5||!zero(load->getArgOperand(*index)))return "allocation direction or compression policy differs from retained getter contract";
    }
    if(!dt.dominates(raw->getArgOperand(1),load))return "native-view output address is not available before allocation";
    for(auto *i=load->getNextNode();i&&i!=raw;i=i->getNextNode())
     if(i->mayHaveSideEffects()||i->mayReadFromMemory())return "intervening effects prevent loader/unpacker fusion";
    for(auto *u:load->users())if(u!=raw) {
     auto *i=dyn_cast<Instruction>(u);if(!i||!dt.dominates(raw,i))return "owner escapes before native-view construction";
    }
    unsigned graphValues=0;std::string ownerReason;
    if(!closedOwner(load,raw,*contract.getString("release"),graphValues,ownerReason))return ownerReason;
    SmallVector<Value*> args;SmallVector<Type*> types;
    auto *mapping=contract.getArray("arguments");if(!mapping)return "missing getter argument mapping";
    for(auto &a:*mapping) {
     Value *value=nullptr;
     if(auto index=a.getAsInteger()){if(*index<0||*index>=5)return "invalid getter argument index";value=load->getArgOperand(*index);}
     else if(a.getAsString()==StringRef("output"))value=raw->getArgOperand(1);
     if(!value||(!value->getType()->isIntegerTy(32)&&!value->getType()->isPointerTy()))return "getter argument lacks native service ABI proof";
     args.push_back(value);types.push_back(value->getType());
    }
    auto *signature=FunctionType::get(load->getType(),types,false);
    auto getterName=*contract.getString("get");
    if(auto *existing=m.getFunction(getterName))if(existing->getFunctionType()!=signature||existing->getCallingConv()!=CallingConv::C)return "getter declaration disagrees with native service ABI";
    row["loader"]=load->getCalledFunction()->getName().str();row["getter"]=getterName.str();
    row["status"]="transformed";row["allocation_direction"]="head";
    row["owner_graph_values"]=int64_t(graphValues);
    row["ownership"]="one retained allocation; unchanged caller release or returned ownership; native view borrows that owner";
    if(apply) {
     IRBuilder<> b(load);auto target=m.getOrInsertFunction(getterName,signature);
     auto *owner=b.CreateCall(target,args,"native.resource.owner");
     IRBuilder<> at(raw);auto *valid=at.CreateICmpNE(owner,ConstantPointerNull::get(cast<PointerType>(owner->getType())));
     raw->replaceAllUsesWith(at.CreateZExt(valid,raw->getType()));
     raw->eraseFromParent();load->replaceAllUsesWith(owner);load->eraseFromParent();
    }
    return "source-owned retained getter; matching allocation policy; no raw observer; complete output/owner lifetime and service ABI mapping";
   };
   row["reason"]=prove();rows.push_back(std::move(row));break;
  }
 }
 return rows;
}

json::Array nativeAllocationRules(Module &m,const json::Array &contracts) {
 json::Array rows;const auto &dl=m.getDataLayout();
 DataLayout arm("e-p:32:32-i64:64-v128:64:128-a:0:32-n32-S64");
 for(auto &f:m)if(!f.isDeclaration()) {
  unsigned ordinal=0;
  for(auto &i:instructions(f)) {
   ++ordinal;auto *call=dyn_cast<CallBase>(&i);if(!call||!call->getCalledFunction())continue;
   for(auto &v:contracts) {
    auto &contract=*v.getAsObject();if(call->getCalledFunction()->getName()!=*contract.getString("function"))continue;
    auto arg=contract.getInteger("size_argument");if(!arg||*arg<0||unsigned(*arg)>=call->arg_size())continue;
    auto row=site(i,ordinal,"R2");row["operation"]="allocation-extent";
    row["domain"]="native-allocation";row["status"]="obligation";
    row["requested_bytes"]=valueText(call->getArgOperand(*arg));
    auto *size=dyn_cast<ConstantInt>(call->getArgOperand(*arg));
    json::Array layouts;std::map<std::string,Type*> types;
    SmallVector<Value*> pending{call};SmallPtrSet<Value*,32> seen;
    while(!pending.empty()) {
     auto *value=pending.pop_back_val();if(!seen.insert(value).second)continue;
     for(auto *u:value->users()) {
      if(auto *g=dyn_cast<GetElementPtrInst>(u)) {
       if(g->getPointerOperand()==value)if(auto *s=dyn_cast<StructType>(g->getSourceElementType()))if(s->hasName())types[s->getName().str()]=s;
      }else if(isa<PHINode>(u)||isa<SelectInst>(u)||isa<BitCastInst>(u))pending.push_back(cast<Value>(u));
     }
    }
    bool candidate=false;
    for(auto &[name,t]:types) {
     std::map<uint64_t,Type*> ls;
     if(!leaves(t,dl,0,ls)||!llvm::any_of(ls,[](auto &v){return v.second->isPointerTy();}))continue;
     auto original=arm.getTypeAllocSize(t).getFixedValue(),native=dl.getTypeAllocSize(t).getFixedValue();
     auto alignment=dl.getABITypeAlign(t).value();
     json::Object layout{{"type",cast<StructType>(t)->getName().str()},
         {"original_bytes",int64_t(original)},{"native_bytes",int64_t(native)},
         {"native_alignment",int64_t(alignment)}};
     if(size&&size->getZExtValue()==original&&original<native) {
      candidate=true;layout["reason"]="original extent matches a widened native typed consumer; complete allocation/clear/copy/alias and peak-live-byte proofs are still required";
      if(alignment>uint64_t(contract.getInteger("minimum_alignment").value_or(1)))
       layout["alignment_obligation"]="allocator contract does not guarantee this native type alignment";
     }else layout["reason"]="typed consumer indexed; numeric size alone proves neither owner shape nor array count";
     layouts.push_back(std::move(layout));
    }
    row["layouts"]=std::move(layouts);
    row["reason"]=candidate?"representation-dependent allocation candidate; resizing rejected until the connected owner graph and allocator contract are proved":
      "allocation inventoried; source type/count, alignment, aliases, byte observers and simultaneous lifetimes remain proof obligations";
    if(candidate)row["status"]="blocked";
    rows.push_back(std::move(row));break;
   }
  }
 }
 return rows;
}

json::Array nativeCallRules(Module &m,const json::Object &signatures,const json::Array &globalFacts,bool apply) {
 json::Array rows;SmallVector<Function*> declarations;
 std::set<std::string> globals;for(auto &v:globalFacts)globals.insert(v.getAsString()->str());
 for(auto &f:m)if(f.isDeclaration())declarations.push_back(&f);
 std::map<Instruction*,unsigned> locators;
 for(auto &f:m){unsigned n=0;for(auto &i:instructions(f))locators[&i]=++n;}
 auto spelling=[](Type *t){std::string s;raw_string_ostream o(s);t->print(o);return s;};
 for(auto *old:declarations) {
  auto *sig=signatures.getObject(old->getName());if(!sig)continue;
  auto *types=sig->getArray("argument_types");if(!types||types->size()!=old->arg_size())continue;
  SmallVector<unsigned> changed;
  for(unsigned j=0;j<old->arg_size();++j)
   if((*types)[j].getAsString()==StringRef("ptr")&&!old->getArg(j)->getType()->isPointerTy())changed.push_back(j);
  if(changed.empty())continue;
  SmallVector<CallInst*> calls;bool closed=true;
  for(auto *u:old->users()) {
   auto *c=dyn_cast<CallInst>(u);
   if(!c||c->getCalledFunction()!=old)closed=false;else calls.push_back(c);
  }
  // LLVM use-list order is not a stable site ordering across bitcode/text.
  llvm::sort(calls,[&](auto *a,auto *b){
   if(a->getFunction()->getName()!=b->getFunction()->getName())return a->getFunction()->getName()<b->getFunction()->getName();
   return locators[a]<locators[b];
  });
  std::string reason;
  auto prove=[&]()->bool {
   if(!closed){reason="function address escapes the proved direct-call component";return false;}
   if(sig->getString("conflict")){reason="authoritative native provider signatures conflict";return false;}
   if(old->isVarArg()||sig->getBoolean("variadic").value_or(true)||old->getCallingConv()!=CallingConv::C||
      sig->getInteger("calling_convention")!=int64_t(CallingConv::C)){reason="variadic or non-C ABI is outside pointer transport admission";return false;}
   if(sig->getString("return_type")!=spelling(old->getReturnType())||
      (!old->getReturnType()->isVoidTy()&&!old->getReturnType()->isIntegerTy()&&!old->getReturnType()->isPointerTy())) {
    reason="return ABI needs an independent complete boundary proof";return false;
   }
   for(unsigned j=0;j<old->arg_size();++j) {
    if(llvm::is_contained(changed,j)) {
     if(!old->getArg(j)->getType()->isIntegerTy(32)&&!old->getArg(j)->getType()->isIntegerTy(64)){
      reason="pointer transport has an unsupported original argument width";return false;
     }
    }else if((*types)[j].getAsString()!=spelling(old->getArg(j)->getType())||
             (!old->getArg(j)->getType()->isIntegerTy()&&!old->getArg(j)->getType()->isPointerTy())) {
     reason="unrelated argument ABI differs or requires aggregate legalization";return false;
    }
   }
   auto supported=[](AttributeSet attrs) {
    for(auto a:attrs)if(!a.hasAttribute(Attribute::NoUndef)&&!a.hasAttribute(Attribute::SExt)&&!a.hasAttribute(Attribute::ZExt))return false;
    return true;
   };
   for(auto j:changed)if(!supported(old->getAttributes().getParamAttrs(j))){reason="parameter attributes need an independent ABI proof";return false;}
   for(auto *c:calls) {
    if(c->arg_size()!=old->arg_size()||c->getCallingConv()!=CallingConv::C||c->isMustTailCall()||c->hasOperandBundles()) {
     reason="call-site convention, arity, tail boundary or operand bundle is unproved";return false;
    }
    for(auto j:changed) {
     Transport t(&globals);auto *value=c->getArgOperand(j);
     if(!supported(c->getAttributes().getParamAttrs(j))||!t.visit(value)||(!t.root&&!zero(value))) {
      reason="not every direct caller supplies a proved native pointer or null";return false;
     }
    }
   }
   reason="complete native provider ABI agrees; all direct callers carry proved native addresses; no function-address escape";return true;
  };
  bool admitted=prove();
  for(auto *c:calls) {
   auto row=site(*c,locators[c],"R4");row["related_rule"]="R1";
   json::Array transports;bool narrowing=false;
   for(auto j:changed) {
    Transport t(&globals);auto *value=c->getArgOperand(j);bool native=t.visit(value)&&t.root;
    transports.push_back(json::Object{{"argument",int64_t(j)},
      {"source_bits",int64_t(value->getType()->isIntegerTy()?value->getType()->getIntegerBitWidth():0)},
      {"kind",zero(value)?"null":native?"native-address":"unknown"},
      {"narrowed",native&&t.narrow}});
    narrowing|=native&&t.narrow;
   }
   row["pointer_transports"]=std::move(transports);
   row["recovers_narrowed_address"]=admitted&&narrowing;
   row["provider_signature"]=json::Object(*sig);
   row["callee"]=old->getName().str();row["domain"]="native-pointer-call-transport";
   row["status"]=admitted?"transformed":"blocked";row["reason"]=reason;rows.push_back(std::move(row));
  }
  if(!admitted||!apply||calls.empty())continue;
  SmallVector<Type*> targetTypes;for(auto &a:old->args())targetTypes.push_back(a.getType());
  auto *ptr=PointerType::getUnqual(m.getContext());for(auto j:changed)targetTypes[j]=ptr;
  auto name=old->getName().str();old->setName(name+".native.old");
  auto *target=Function::Create(FunctionType::get(old->getReturnType(),targetTypes,false),old->getLinkage(),name,m);
  target->copyAttributesFrom(old);
  for(auto j:changed){target->removeParamAttr(j,Attribute::SExt);target->removeParamAttr(j,Attribute::ZExt);}
  for(auto *c:calls) {
   SmallVector<Value*> args;for(auto &a:c->args())args.push_back(a);
   std::map<Value*,Value*> values;for(auto j:changed)args[j]=recover(args[j],values);
   IRBuilder<> b(c);auto *nc=b.CreateCall(target,args);nc->setAttributes(c->getAttributes());
   nc->setCallingConv(c->getCallingConv());nc->setTailCallKind(c->getTailCallKind());nc->copyMetadata(*c);
   for(auto j:changed){nc->removeParamAttr(j,Attribute::SExt);nc->removeParamAttr(j,Attribute::ZExt);}
   c->replaceAllUsesWith(nc);c->eraseFromParent();
  }
  old->eraseFromParent();
 }
 return rows;
}

}

json::Array nativeSemanticRules(Module &m,const json::Array &tables,const json::Array &globalFacts,bool apply) { return NativeSemantics::nativeSemanticRules(m,tables,globalFacts,apply); }

json::Array nativeResourceRules(Module &m,const json::Array &effects) { return NativeSemantics::nativeResourceRules(m,effects); }

json::Array nativeResourceFusions(Module &m,const json::Array &contracts,bool apply) { return NativeSemantics::nativeResourceFusions(m,contracts,apply); }

json::Array nativeAllocationRules(Module &m,const json::Array &contracts) { return NativeSemantics::nativeAllocationRules(m,contracts); }

json::Array nativeCallRules(Module &m,const json::Object &signatures,const json::Array &globalFacts,bool apply) { return NativeSemantics::nativeCallRules(m,signatures,globalFacts,apply); }

// semantic_slots.cpp
#include "llvm/ADT/PostOrderIterator.h"
#include "llvm/ADT/SmallPtrSet.h"
#include "llvm/ADT/DenseMap.h"
#include "llvm/Analysis/LazyValueInfo.h"
#include "llvm/Analysis/AssumptionCache.h"
#include "llvm/IR/ConstantRange.h"
#include "llvm/IR/Constants.h"
#include "llvm/IR/DebugInfo.h"
#include "llvm/IR/Dominators.h"
#include "llvm/IR/IRBuilder.h"
#include "llvm/IR/InstIterator.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/Operator.h"
#include "llvm/IR/Verifier.h"
#include "llvm/IRReader/IRReader.h"
#include "llvm/Support/FileSystem.h"
#include "llvm/Support/JSON.h"
#include "llvm/Support/MemoryBuffer.h"
#include "llvm/Support/SourceMgr.h"
#include "llvm/Support/Signals.h"
#include "llvm/Transforms/Utils/PromoteMemToReg.h"
#include <map>
#include <set>
#include <algorithm>
#include <cstdlib>
#include <chrono>
#include <atomic>
#include <thread>
#include <sys/resource.h>
#include <memory>
#include <optional>
#include <vector>

namespace NativeSlots {
// Source-preserving native pointer-slot legalization. SPDX-License-Identifier: MIT
// Runs before optimization. Never supplies missing original call arguments.
using namespace llvm;
namespace {
[[noreturn]] void fail(const Twine &s) { errs()<<"semantic slots: "<<s<<'\n'; exit(1); }
struct Unit { LLVMContext context; std::unique_ptr<Module> module; std::string path; json::Object profile; };
void prepare(Module &m) {
  StripDebugInfo(m);
  for(auto &f:m) if(!f.isDeclaration()) {
    DominatorTree dt(f);
    // Promoting a local pointer alias can expose another promotable alloca.
    // Iterate only LLVM's nonescaping alloca proof, never arbitrary memory.
    for(;;) {
      SmallVector<AllocaInst*> allocas;
      for(auto &i:f.getEntryBlock()) if(auto *a=dyn_cast<AllocaInst>(&i))
        if(isAllocaPromotable(a)) allocas.push_back(a);
      if(allocas.empty())break;
      PromoteMemToReg(allocas,dt);
    }
  }
}
using ProfileClock=std::chrono::steady_clock;
static double profileSeconds(ProfileClock::time_point start) {
 return std::chrono::duration<double>(ProfileClock::now()-start).count();
}
static json::Object profilePhases;
static uint64_t profileAddressCalls=0,profileAddressHits=0,profilePointerCalls=0,profileRangeCalls=0;
static unsigned profileAddressDepth=0,profileReturnRounds=0,profileStoreRounds=0;
static uint64_t profileCalleeBlocks=0,profileFlowEdges=0,profileRootVisits=0,profileSizeVisits=0;
std::unique_ptr<Unit> readUnit(StringRef path) {
  auto u=std::make_unique<Unit>();u->path=path.str(); SMDiagnostic d;
  auto parseStart=ProfileClock::now();
  u->module=parseIRFile(path,d,u->context);
  double parseSeconds=profileSeconds(parseStart);
  if(!u->module) { d.print("semantic slots",errs());fail("cannot read input"); }
  if(u->module->getDataLayout().getPointerSize()!=8) fail("promotion requires a native 64-bit module; guest layout must remain separate");
  auto prepareStart=ProfileClock::now();
  prepare(*u->module);
  double prepareSeconds=profileSeconds(prepareStart);
  uint64_t instructionsCount=0,functionsCount=0;
  for(auto &f:*u->module)if(!f.isDeclaration()) {
   ++functionsCount; for(auto &bb:f)instructionsCount+=bb.size();
  }
  uint64_t bytes=0; (void)sys::fs::file_size(path,bytes);
  u->profile=json::Object{{"path",path.str()},{"ir_bytes",int64_t(bytes)},
   {"functions",int64_t(functionsCount)},{"instructions",int64_t(instructionsCount)},
   {"parse_seconds",parseSeconds},{"prepare_seconds",prepareSeconds}};
  return u;
}
// Each module owns its LLVMContext and profile. Readers share no IR objects;
// ordered result slots preserve deterministic analysis and report ordering.
std::vector<std::unique_ptr<Unit>> readUnits(const json::Array &paths) {
 std::vector<std::unique_ptr<Unit>> units(paths.size());
 std::atomic<size_t> next{0};
 unsigned count=std::min<size_t>(8,paths.size());
 std::vector<std::thread> readers;readers.reserve(count);
 for(unsigned j=0;j<count;++j)readers.emplace_back([&] {
  for(;;) {
   size_t i=next.fetch_add(1,std::memory_order_relaxed);if(i>=paths.size())break;
   units[i]=readUnit(*paths[i].getAsString());
  }
 });
 for(auto &reader:readers)reader.join();
 return units;
}
json::Value readJSON(StringRef path) {
  auto b=MemoryBuffer::getFile(path);if(!b)fail("cannot read "+path);
  auto j=json::parse((*b)->getBuffer());if(!j)fail(toString(j.takeError()));return std::move(*j);
}
void writeJSON(StringRef path,json::Value j) {
 std::error_code ec;raw_fd_ostream o(path,ec);if(ec)fail(ec.message());o<<formatv("{0:2}\n",j);
}
std::string key(StructType *s,unsigned i) { return s->getName().str()+":"+std::to_string(i); }
using Fields=std::set<std::string>;
using Env=std::map<const Argument*,ConstantRange>;
using AddressPath=SmallVector<Value*,32>;
// A query is existential reachability over by-value type edges. Pointer
// pointees deliberately are not edges: owning a pointer is not owning its data.
// Type bodies stay immutable throughout analysis/validation. Cache complete
// queries only, so a cycle's temporary visited state never becomes a false fact.
class TypeReachability {
 std::map<std::set<std::string>,DenseMap<Type*,bool>> completed;
public:
 uint64_t queries=0,hits=0,visitedNodes=0;
 bool contains(Type *root,const std::set<std::string> &targets) {
  ++queries;
  auto &results=completed[targets];
  if(auto found=results.find(root);found!=results.end()){++hits;return found->second;}
  SmallVector<Type*,16> pending{root};SmallPtrSet<Type*,32> visited;
  bool result=false;
  while(!pending.empty()) {
   auto *type=pending.pop_back_val();
   if(!visited.insert(type).second)continue;
   ++visitedNodes;
   if(auto *record=dyn_cast<StructType>(type)) {
    if(record->hasName() && targets.count(record->getName().str())){result=true;break;}
    if(!record->isOpaque())for(auto *element:record->elements())pending.push_back(element);
   }else if(auto *array=dyn_cast<ArrayType>(type))pending.push_back(array->getElementType());
  }
  results[root]=result;return result;
 }
};
struct World {
 TypeReachability typeReachability;
 std::vector<std::unique_ptr<Unit>> units;
 std::map<std::string,Function*> definitions;
 std::map<std::string,std::string> conflicts;
 std::map<std::string,std::pair<std::string,unsigned>> fieldTypes;
 std::map<std::string,Fields> rejected;
 std::map<std::string,Fields> storageLinks;
 std::set<std::string> candidates;
 std::map<Function*,std::vector<CallBase*>> callers;
 DenseMap<Value*,Fields> addressCache;
 std::map<std::string,Fields> callCache;
 std::set<Function*> addressReturning;
 std::map<Function*,std::set<BasicBlock*>> reachable;
 std::map<Function*,std::unique_ptr<AssumptionCache>> assumptions;
 std::map<Function*,std::unique_ptr<LazyValueInfo>> ranges;
 std::map<Function*,std::unique_ptr<DominatorTree>> dominators;
 std::set<std::pair<std::string,unsigned>> releases;
 Function *definition(Function *f) {
  if(!f)return nullptr;if(!f->isDeclaration())return f;
  auto p=definitions.find(f->getName().str());return p==definitions.end()?nullptr:p->second;
 }
 ConstantRange project(Value *target,Value *expression,ConstantRange allowed,unsigned depth=0) {
  auto full=ConstantRange::getFull(target->getType()->getIntegerBitWidth());
  if(depth>16)return full;if(target==expression)return allowed;
  if(auto *c=dyn_cast<CastInst>(expression))if(c->getOperand(0)->getType()->isIntegerTy()) {
   unsigned bits=c->getOperand(0)->getType()->getIntegerBitWidth();
   if(c->getOpcode()==Instruction::ZExt || c->getOpcode()==Instruction::SExt) {
    auto domain=ConstantRange::getFull(bits).castOp(c->getOpcode(),allowed.getBitWidth());
    return project(target,c->getOperand(0),allowed.intersectWith(domain).truncate(bits),depth+1);
   }
  }
  return full;
 }
 ConstantRange range(Value *v,const Env &env,Instruction *at,unsigned depth=0) {
  ++profileRangeCalls;
  unsigned bits=v->getType()->getIntegerBitWidth();auto full=ConstantRange::getFull(bits);
  if(depth>32)return full;
  if(auto *c=dyn_cast<ConstantInt>(v))return ConstantRange(c->getValue());
  ConstantRange r=full;
  if(auto *a=dyn_cast<Argument>(v)) {auto p=env.find(a);if(p!=env.end())r=p->second;}
  if(auto *c=dyn_cast<CastInst>(v))if(c->getOperand(0)->getType()->isIntegerTy())r=range(c->getOperand(0),env,at,depth+1).castOp(c->getOpcode(),bits);
  if(auto *b=dyn_cast<BinaryOperator>(v))r=range(b->getOperand(0),env,at,depth+1).binaryOp(b->getOpcode(),range(b->getOperand(1),env,at,depth+1));
  if(auto *cmp=dyn_cast<ICmpInst>(v))if(cmp->getOperand(0)->getType()->isIntegerTy()) {
   auto lhs=range(cmp->getOperand(0),env,at,depth+1),rhs=range(cmp->getOperand(1),env,at,depth+1);
   if(lhs.icmp(cmp->getPredicate(),rhs))r=ConstantRange(APInt(1,1));
   else if(lhs.icmp(CmpInst::getInversePredicate(cmp->getPredicate()),rhs))r=ConstantRange(APInt(1,0));
  }
  if(at) {
   auto *f=at->getFunction();auto &lvi=ranges[f];if(!lvi) {auto &ac=assumptions[f];ac=std::make_unique<AssumptionCache>(*f);lvi=std::make_unique<LazyValueInfo>(f,ac.get());}
   r=r.intersectWith(lvi->getConstantRange(v,at,false));
   auto &dt=dominators[f];if(!dt)dt=std::make_unique<DominatorTree>(*f);
   for(auto &bb:*f)if(dt->dominates(&bb,at->getParent()))if(auto *br=dyn_cast<CondBrInst>(bb.getTerminator())) {
    bool yes=dt->dominates(br->getSuccessor(0),at->getParent()),no=dt->dominates(br->getSuccessor(1),at->getParent());
    if(yes==no)continue;
    if(auto *cmp=dyn_cast<ICmpInst>(br->getCondition())) {
     Value *x=cmp->getOperand(0);auto *constant=dyn_cast<ConstantInt>(cmp->getOperand(1));auto pred=cmp->getPredicate();
     if(!constant){constant=dyn_cast<ConstantInt>(x);x=cmp->getOperand(1);pred=CmpInst::getSwappedPredicate(pred);}
     if(constant){if(no)pred=CmpInst::getInversePredicate(pred);auto allowed=ConstantRange::makeExactICmpRegion(pred,constant->getValue());r=r.intersectWith(project(v,x,allowed));}
    }
   }
  }
  return r;
 }
 std::optional<int64_t> number(Value *v,const Env &env) {
  if(!v->getType()->isIntegerTy())return {};
  // Respect integer truncation/extension. Stripping a cast could select the
  // default arm for (u8)287 instead of the original arm for 31.
  auto r=range(v,env,nullptr);if(auto *n=r.getSingleElement())if(n->getSignificantBits()<=64)return n->getSExtValue();
  return {};
 }
 Fields addresses(Value *v,const Env &env={},unsigned depth=0,AddressPath seen={}) {
  ++profileAddressCalls;profileAddressDepth=std::max(profileAddressDepth,depth);
  if(!v->getType()->isPointerTy())return {};
  if(depth==0 && env.empty()) {
   auto p=addressCache.find(v);if(p!=addressCache.end()){++profileAddressHits;return p->second;}
   auto r=address(v,env,depth,std::move(seen));addressCache[v]=r;return r;
  }
  return address(v,env,depth,std::move(seen));
 }
 Fields address(Value *v,const Env &env,unsigned depth,AddressPath seen) {
  // This path is bounded by the same recursion limit as before. Copying its
  // contiguous pointer span preserves branch-local cycle detection without
  // allocating a tree node for every ancestor on every recursive call.
  if(depth>32 || std::find(seen.begin(),seen.end(),v)!=seen.end())return {"<unproved-alias>"};
  seen.push_back(v);
  if(auto *a=dyn_cast<Argument>(v)) {
   Fields r;
   auto *owner=definition(a->getParent());
   // An argument's callers range over all invocations, not just the currently
   // specialized outer accessor path. Do not cache a path-pruned alias union.
   auto savedReachable=std::move(reachable);reachable.clear();
   for(auto *c:callers[owner])if(a->getArgNo()<c->arg_size()) {
    auto q=addresses(c->getArgOperand(a->getArgNo()),{},depth+1,seen);r.insert(q.begin(),q.end());
   }
   reachable=std::move(savedReachable);return r;
  }
  if(auto *g=dyn_cast<GEPOperator>(v)) {
   Type *t=g->getSourceElementType();Fields result;
   bool first=true;
   for(Value *idx:g->indices()) {
    if(first){first=false;continue;}
    if(auto *s=dyn_cast<StructType>(t)) {
     auto *n=dyn_cast<ConstantInt>(idx);if(!n)return {};
     unsigned i=n->getZExtValue();if(i>=s->getNumElements())return {};
     auto k=key(s,i);fieldTypes[k]={s->getName().str(),i};result={k};t=s->getElementType(i);
    } else if(auto *a=dyn_cast<ArrayType>(t))t=a->getElementType();else return {};
   }
   if(!result.empty())return result;
   return addresses(g->getPointerOperand(),env,depth+1,seen);
  }
  if(auto *p=dyn_cast<PHINode>(v)) {
   Fields r;for(unsigned i=0;i<p->getNumIncomingValues();i++) {
    auto q=reachable.find(p->getFunction());if(q!=reachable.end()&&!q->second.count(p->getIncomingBlock(i)))continue;
    auto a=addresses(p->getIncomingValue(i),env,depth+1,seen);r.insert(a.begin(),a.end());
   }return r;
  }
  if(auto *s=dyn_cast<SelectInst>(v)) {
   auto r=addresses(s->getTrueValue(),env,depth+1,seen),q=addresses(s->getFalseValue(),env,depth+1,seen);r.insert(q.begin(),q.end());return r;
  }
  if(auto *c=dyn_cast<CastInst>(v))return addresses(c->getOperand(0),env,depth+1,seen);
  if(auto *call=dyn_cast<CallBase>(v)) {
   Function *f=definition(call->getCalledFunction());if(!f || f->isDeclaration())return {};
   if(!addressReturning.count(f))return {};
   Env e;for(unsigned i=0;i<std::min<unsigned>(call->arg_size(),f->arg_size());i++)if(call->getArgOperand(i)->getType()->isIntegerTy() && f->getArg(i)->getType()->isIntegerTy()) {
    auto r=range(call->getArgOperand(i),env,call);unsigned bits=f->getArg(i)->getType()->getIntegerBitWidth();
    if(r.getBitWidth()!=bits) {
     if(r.getBitWidth()<bits && call->paramHasAttr(i,Attribute::SExt))r=r.signExtend(bits);
     else if(r.getBitWidth()<bits && call->paramHasAttr(i,Attribute::ZExt))r=r.zeroExtend(bits);
     else r=ConstantRange::getFull(bits);
    }
    e.insert_or_assign(f->getArg(i),r);
   }
   std::string cacheKey;raw_string_ostream cacheStream(cacheKey);cacheStream<<static_cast<const void*>(f);for(auto &[arg,r]:e)cacheStream<<":"<<arg->getArgNo()<<"="<<r;
   auto cached=callCache.find(cacheKey);if(cached!=callCache.end())return cached->second;
   std::set<BasicBlock*> reached;SmallVector<BasicBlock*> pending{&f->getEntryBlock()};Fields r;SmallVector<Value*> returns;
   while(!pending.empty()) {
    auto *b=pending.pop_back_val();if(!reached.insert(b).second)continue;
    auto *term=b->getTerminator();
    if(auto *ret=dyn_cast<ReturnInst>(term)) {
     if(ret->getReturnValue()) returns.push_back(ret->getReturnValue());
    }else if(auto *sw=dyn_cast<SwitchInst>(term)) {
     if(auto n=number(sw->getCondition(),e)) {
      auto *target=sw->getDefaultDest();for(auto c:sw->cases())if(c.getCaseValue()->getSExtValue()==*n)target=c.getCaseSuccessor();pending.push_back(target);
     }else {
      auto r=range(sw->getCondition(),e,sw);if(std::getenv("HG_SLOT_RANGE_TRACE"))errs()<<"selector "<<f->getName()<<" "<<r<<'\n';pending.push_back(sw->getDefaultDest());
      for(auto c:sw->cases())if(r.contains(c.getCaseValue()->getValue()))pending.push_back(c.getCaseSuccessor());
     }
    }else if(auto *br=dyn_cast<BranchInst>(term)) {
     if(br->isConditional()) {if(auto n=number(br->getCondition(),e))pending.push_back(br->getSuccessor(*n?0:1));else {pending.push_back(br->getSuccessor(0));pending.push_back(br->getSuccessor(1));}}
     else pending.push_back(br->getSuccessor(0));
    }else for(unsigned i=0;i<term->getNumSuccessors();i++)pending.push_back(term->getSuccessor(i));
   }
   auto previous=reachable.find(f);bool had=previous!=reachable.end();std::set<BasicBlock*> saved;if(had)saved=previous->second;
   reachable[f]=std::move(reached);
   for(auto *rv:returns){auto a=addresses(rv,e,depth+1,seen);r.insert(a.begin(),a.end());}
   if(had)reachable[f]=std::move(saved);else reachable.erase(f);
   callCache[cacheKey]=r;
   return r;
  }
  return {};
 }
 bool pointerValue(Value *v,unsigned depth=0) {
  ++profilePointerCalls;
  if(depth>20)return false;
  if(v->getType()->isPointerTy() && v->getType()->getPointerAddressSpace())return false;
  if(auto *c=dyn_cast<CallBase>(v)) {auto *f=definition(c->getCalledFunction());return f && f->getReturnType()->isPointerTy() && !f->getReturnType()->getPointerAddressSpace() && !conflicts.count(f->getName().str());}
  if(auto *c=dyn_cast<CastInst>(v)) {
   if(isa<PtrToIntInst>(c)||isa<IntToPtrInst>(c)||isa<BitCastInst>(c))return pointerValue(c->getOperand(0),depth+1);
   return false;
  }
  if(auto *l=dyn_cast<LoadInst>(v)) {
   if(l->getType()->isPointerTy())return true;
   auto a=addresses(l->getPointerOperand());return !a.empty() && std::all_of(a.begin(),a.end(),[&](auto &k){return candidates.count(k);});
  }
  if(auto *s=dyn_cast<SelectInst>(v)) {
   bool a=pointerValue(s->getTrueValue(),depth+1),b=pointerValue(s->getFalseValue(),depth+1);
   return (a||b) && (a||matchZero(s->getTrueValue())) && (b||matchZero(s->getFalseValue()));
  }
  if(auto *p=dyn_cast<PHINode>(v)) {
   bool any=false;for(auto &x:p->incoming_values())if(x!=p) {bool pointer=pointerValue(x,depth+1);any|=pointer;if(!pointer&&!matchZero(x))return false;}return any;
  }
  if(auto *g=dyn_cast<GEPOperator>(v))return pointerValue(g->getPointerOperand(),depth+1);
  if(auto *c=dyn_cast<ConstantExpr>(v)) {
   if(c->getOpcode()==Instruction::IntToPtr)return false;
   if(c->isCast())return pointerValue(c->getOperand(0),depth+1);
  }
  if(v->getType()->isPointerTy())return isa<Argument>(v)||isa<AllocaInst>(v)||isa<GlobalValue>(v)||isa<ConstantPointerNull>(v);
  return false;
 }
 Fields valueFields(Value *v,std::set<Value*> seen={}) {
  if(!seen.insert(v).second)return {};
  if(auto *l=dyn_cast<LoadInst>(v))return addresses(l->getPointerOperand());
  if(auto *c=dyn_cast<CastInst>(v))return valueFields(c->getOperand(0),seen);
  Fields r;
  if(auto *p=dyn_cast<PHINode>(v))for(auto &a:p->incoming_values()){auto q=valueFields(a,seen);r.insert(q.begin(),q.end());}
  if(auto *s=dyn_cast<SelectInst>(v))for(auto *a:{s->getTrueValue(),s->getFalseValue()}){auto q=valueFields(a,seen);r.insert(q.begin(),q.end());}
  return r;
 }
 void reject(const Fields &f,StringRef reason) {for(auto &k:f)if(candidates.count(k))rejected[k].insert(reason.str());}
 // Validate every use of an integer-carried pointer before changing its type.
 void uses(Value *v,const Fields &f,std::set<Value*> &seen) {
  if(isa<Constant>(v))return;
  if(v->getType()->isPointerTy())return;
  if(!seen.insert(v).second)return;
  for(User *user:v->users()) {
   if(auto *c=dyn_cast<CastInst>(user)) {
    if(isa<IntToPtrInst>(c)||isa<PtrToIntInst>(c)||isa<BitCastInst>(c))uses(c,f,seen);else reject(f,"integer width conversion observes pointer representation");
   }else if(auto *s=dyn_cast<StoreInst>(user)) {
    if(s->getValueOperand()!=v){reject(f,"pointer-carried value used as an untyped address");continue;}
    auto a=addresses(s->getPointerOperand());if(a.empty())reject(f,"pointer value escapes to unproved storage");
    for(auto &k:a)if(!candidates.count(k))reject(f,"pointer value escapes to nonpromoted storage");
   }else if(auto *c=dyn_cast<ICmpInst>(user)) {
    if(!c->isEquality() || !(isa<ConstantPointerNull>(c->getOperand(1)) || matchZero(c->getOperand(1))))reject(f,"non-null pointer comparison observes integer representation");
   }else if(isa<PHINode>(user)||isa<SelectInst>(user))uses(cast<Value>(user),f,seen);
   else if(auto *c=dyn_cast<CallBase>(user)) {
    auto *d=definition(c->getCalledFunction());
    if(d && conflicts.count(d->getName().str()))reject(f,"ambiguous original provider ABI");
    for(unsigned i=0;i<c->arg_size();i++)if(c->getArgOperand(i)==v && (!d || i>=d->arg_size() || !d->getArg(i)->getType()->isPointerTy() || d->getArg(i)->getType()->getPointerAddressSpace()))reject(f,"integer pointer escapes across an unproved call boundary");
   }else reject(f,"unsupported pointer-value consumer");
  }
 }
 static bool matchZero(Value *v) {auto *c=dyn_cast<ConstantInt>(v);return c && c->isZero();}
 void analyze() {
  auto phaseStart=ProfileClock::now();
  auto checkpoint=[&](const char *name) {
   double seconds=profileSeconds(phaseStart);profilePhases[name]=seconds;
   errs()<<"ABI phase: "<<name<<" "<<seconds<<"s\n";phaseStart=ProfileClock::now();
  };
  errs()<<"semantic slots: indexing "<<units.size()<<" native modules\n";
  for(auto &u:units) for(auto &f:*u->module)if(!f.isDeclaration() && !f.hasLocalLinkage()) {
   auto n=f.getName().str();auto p=definitions.find(n);
   if(p==definitions.end())definitions[n]=&f;
   else if(p->second->arg_size()!=f.arg_size() || p->second->getReturnType()->isPointerTy()!=f.getReturnType()->isPointerTy())conflicts[n]="inconsistent original definitions";
   else for(unsigned j=0;j<f.arg_size();j++)if(p->second->getArg(j)->getType()->isPointerTy()!=f.getArg(j)->getType()->isPointerTy())conflicts[n]="inconsistent original argument representations";
  }
  for(auto &u:units)for(auto &f:*u->module)for(auto &i:instructions(f))if(auto *c=dyn_cast<CallBase>(&i))
   if(auto *d=definition(c->getCalledFunction()))callers[d].push_back(c);
  checkpoint("definitions_and_callers");
  bool changed=true;
  while(changed) {
   ++profileReturnRounds;
   changed=false;
   for(auto &u:units)for(auto &f:*u->module)if(!f.isDeclaration() && f.getReturnType()->isPointerTy() && !addressReturning.count(&f)) {
    SmallVector<Value*> pending;std::set<Value*> seen;bool found=false;
    for(auto &bb:f)if(auto *r=dyn_cast<ReturnInst>(bb.getTerminator()))if(r->getReturnValue())pending.push_back(r->getReturnValue());
    while(!pending.empty()) {auto *v=pending.pop_back_val();if(!seen.insert(v).second)continue;
     if(isa<GEPOperator>(v)||isa<Argument>(v))found=true;
     if(auto *c=dyn_cast<CallBase>(v))if(addressReturning.count(definition(c->getCalledFunction())))found=true;
     if(auto *p=dyn_cast<PHINode>(v))for(auto &a:p->incoming_values())pending.push_back(a);
     if(auto *s=dyn_cast<SelectInst>(v)){pending.push_back(s->getTrueValue());pending.push_back(s->getFalseValue());}
     if(auto *c=dyn_cast<CastInst>(v))pending.push_back(c->getOperand(0));
    }
    if(found){addressReturning.insert(&f);changed=true;}
   }
  }
  checkpoint("address_returning_fixed_point");
  errs()<<"semantic slots: resolving pointer stores\n";
  changed=true;
  while(changed) {
   ++profileStoreRounds;
   changed=false;
   for(auto &u:units)for(auto &f:*u->module)for(auto &i:instructions(f))if(auto *s=dyn_cast<StoreInst>(&i)) {
    if(!s->getValueOperand()->getType()->isIntegerTy(32) || !pointerValue(s->getValueOperand()))continue;
    auto a=addresses(s->getPointerOperand());for(auto &k:a)if(fieldTypes.count(k))changed|=candidates.insert(k).second;
   }
  }
  checkpoint("pointer_store_fixed_point");
  for(auto &u:units)for(auto &f:*u->module)for(auto &i:instructions(f))if(auto *s=dyn_cast<StoreInst>(&i)) {
   auto from=valueFields(s->getValueOperand()),to=addresses(s->getPointerOperand());
   for(auto &a:from)for(auto &b:to)if(candidates.count(a)&&candidates.count(b)){storageLinks[a].insert(b);storageLinks[b].insert(a);}
  }
  checkpoint("storage_links");
  for(auto &u:units)for(auto &f:*u->module)for(auto &i:instructions(f)) {
   if(auto *g=dyn_cast<GetElementPtrInst>(&i)) {
    auto a=addresses(g->getPointerOperand());bool zero=true;for(auto &idx:g->indices())zero&=matchZero(idx);
    if(!zero)reject(a,"arithmetic on a pointer-slot address");
   }
   if(auto *c=dyn_cast<PtrToIntInst>(&i))reject(addresses(c->getPointerOperand()),"pointer-slot address escapes as an integer");
   if(auto *s=dyn_cast<StoreInst>(&i))if(s->getValueOperand()->getType()->isPointerTy())reject(addresses(s->getValueOperand()),"slot address escapes to unresolved memory alias");
   if(auto *c=dyn_cast<CallBase>(&i))for(unsigned j=0;j<c->arg_size();j++) {
    auto a=addresses(c->getArgOperand(j));if(a.empty())continue;
    auto *d=definition(c->getCalledFunction());
    if(!d || d->isDeclaration() || j>=d->arg_size())reject(a,"slot address escapes to an unknown or raw-byte consumer");
   }
   Value *address=nullptr;Value *stored=nullptr;
   if(auto *s=dyn_cast<StoreInst>(&i)){address=s->getPointerOperand();stored=s->getValueOperand();}
   if(auto *l=dyn_cast<LoadInst>(&i))address=l->getPointerOperand();
   if(address) {
    auto a=addresses(address);bool relevant=false;for(auto &k:a)relevant|=candidates.count(k);
    if(!relevant)continue;
    // A pre-existing native pointer view needs no integer representation
    // rewrite, even through a dynamic accessor. Its access width is unchanged.
    if((stored && stored->getType()->isPointerTy()) || (isa<LoadInst>(i) && i.getType()->isPointerTy()))continue;
    if(std::getenv("HG_SLOT_TRACE")) {errs()<<"slot access "<<f.getName()<<": "<<i<<" ->";for(auto &k:a)errs()<<" "<<k;errs()<<'\n';}
    for(auto &k:a)if(!candidates.count(k))reject(a,"accessor may alias a nonpromoted field");
    if(auto *l=dyn_cast<LoadInst>(&i)) {
     if(l->isVolatile()||l->isAtomic()||!l->getType()->isIntegerTy(32))reject(a,"fixed-width or volatile slot observation");
     std::set<Value*> seen;uses(l,a,seen);
    }
    if(auto *s=dyn_cast<StoreInst>(&i)) {
     if(s->isVolatile()||s->isAtomic()||(!pointerValue(stored)&&!matchZero(stored)))reject(a,"nonpointer or volatile slot store");
     if(pointerValue(stored)){std::set<Value*> seen;uses(stored,a,seen);}
    }
   }
  }
  checkpoint("consumer_validation");
  // Constant/global slot-address aliases are not ordinary scalar SSA. Refuse
  // promotion rather than losing those aliases behind a pointer load.
  for(auto &u:units) {
   SmallVector<Constant*> pending;std::set<Constant*> seen;
   for(auto &g:u->module->globals())if(g.hasInitializer())pending.push_back(g.getInitializer());
   for(auto &a:u->module->aliases())pending.push_back(a.getAliasee());
   while(!pending.empty()) {auto *c=pending.pop_back_val();if(!seen.insert(c).second)continue;
    if(auto *g=dyn_cast<GEPOperator>(c)) {
     reject(addresses(c),"constant slot-address alias requires legalization");
     // Clang folds constant field addresses to byte GEPs, so their source
     // element type no longer describes the original record member.
     if(auto *base=dyn_cast<GlobalVariable>(g->getPointerOperand()->stripPointerCasts()))
      for(auto &k:candidates)if(typeReachability.contains(base->getValueType(),{fieldTypes[k].first}))rejected[k].insert("constant byte alias into promoted owner requires legalization");
    }
    for(auto &v:c->operands())if(auto *child=dyn_cast<Constant>(v))pending.push_back(child);
   }
  }
  checkpoint("constant_alias_validation");
  errs()<<"semantic slots: checked "<<candidates.size()<<" candidate fields\n";
 }
};
}
namespace {
void validateLayouts(World &w) {
 auto phaseStart=ProfileClock::now();
 auto checkpoint=[&](const char *name) {
  double seconds=profileSeconds(phaseStart);profilePhases[name]=seconds;
  errs()<<"ABI layout phase: "<<name<<" "<<seconds<<"s\n";phaseStart=ProfileClock::now();
 };
 for(auto &u:w.units) {
  auto &m=*u->module;const auto &dl=m.getDataLayout();
  for(auto &k:w.candidates) {
   auto [name,index]=w.fieldTypes.at(k);auto *s=StructType::getTypeByName(m.getContext(),name);if(!s)continue;
   if(s->isOpaque() || index>=s->getNumElements() || s->isPacked() || !s->getElementType(index)->isIntegerTy(32)){w.rejected[k].insert("packed or incompatible field declaration");continue;}
   // This bounded promotion uses existing native padding. There is no guessed
   // sizeof constant rewrite: all enclosing extents, alignments and strides
   // must remain identical. Layout-changing components remain guest32.
   SmallVector<Type*> es(s->elements());es[index]=PointerType::getUnqual(m.getContext());
   auto *replacement=StructType::get(m.getContext(),es,s->isPacked());
   auto *a=dl.getStructLayout(s),*b=dl.getStructLayout(replacement);
   if(a->getSizeInBytes()!=b->getSizeInBytes() || a->getAlignment()!=b->getAlignment())w.rejected[k].insert("native allocation extent/stride change is not proved");
   for(unsigned i=0;i<s->getNumElements();i++)if(a->getElementOffset(i)!=b->getElementOffset(i))w.rejected[k].insert("native field offset change is not proved");
  }
 }
 checkpoint("layout_struct_compatibility");
 // Whole-object byte observations and fixed-offset aliases must be identified
 // before admitting a field, even when its native extent fits existing padding.
 std::set<std::string> types;for(auto &k:w.candidates)types.insert(w.fieldTypes[k].first);
 DenseMap<Value*,std::set<std::string>> roots;
 DenseMap<Value*,std::set<uint64_t>> rootSizes;
 for(auto &u:w.units)for(auto &f:*u->module)for(auto &i:instructions(f)) {
  if(auto *g=dyn_cast<GetElementPtrInst>(&i))for(auto &name:types)if(w.typeReachability.contains(g->getSourceElementType(),{name})) {
   roots[g->getPointerOperand()].insert(name);rootSizes[g->getPointerOperand()].insert(u->module->getDataLayout().getTypeAllocSize(g->getSourceElementType()));
  }
  if(auto *a=dyn_cast<AllocaInst>(&i))for(auto &name:types)if(w.typeReachability.contains(a->getAllocatedType(),{name})) {
   roots[a].insert(name);rootSizes[a].insert(u->module->getDataLayout().getTypeAllocSize(a->getAllocatedType()));
  }
 }
 checkpoint("layout_typed_roots");
 DenseMap<Value*,SmallVector<Value*>> flow;
 const auto staticRoots=roots;
 const auto staticSizes=rootSizes;
 auto edge=[&](Value *from,Value *to){if(from->getType()->isPointerTy() && to->getType()->isPointerTy()){flow[from].push_back(to);++profileFlowEdges;}};
 std::map<Function*,std::set<unsigned>> returnedArguments;
 for(auto &u:w.units)for(auto &f:*u->module)if(!f.isDeclaration() && f.getReturnType()->isPointerTy()) {
  SmallVector<Value*> pending;std::set<Value*> seen;
  for(auto &bb:f)if(auto *r=dyn_cast<ReturnInst>(bb.getTerminator()))if(r->getReturnValue())pending.push_back(r->getReturnValue());
  while(!pending.empty()) {auto *v=pending.pop_back_val();if(!seen.insert(v).second)continue;
   if(auto *arg=dyn_cast<Argument>(v))if(arg->getParent()==&f)returnedArguments[&f].insert(arg->getArgNo());
   if(auto *cast=dyn_cast<CastInst>(v))pending.push_back(cast->getOperand(0));
   if(auto *phi=dyn_cast<PHINode>(v))for(auto &a:phi->incoming_values())pending.push_back(a);
   if(auto *sel=dyn_cast<SelectInst>(v)){pending.push_back(sel->getTrueValue());pending.push_back(sel->getFalseValue());}
  }
 }
 checkpoint("layout_return_argument_summaries");
 for(auto &u:w.units)for(auto &f:*u->module)for(auto &i:instructions(f)) {
  if(auto *p=dyn_cast<PHINode>(&i))for(auto &v:p->incoming_values()){edge(v,p);edge(p,v);}
  if(auto *c=dyn_cast<CastInst>(&i)){edge(c->getOperand(0),c);edge(c,c->getOperand(0));}
  if(auto *s=dyn_cast<SelectInst>(&i)){edge(s->getTrueValue(),s);edge(s->getFalseValue(),s);}
  if(auto *c=dyn_cast<CallBase>(&i))if(auto *d=w.definition(c->getCalledFunction()))if(!d->isDeclaration()) {
   for(unsigned j=0;j<std::min<unsigned>(d->arg_size(),c->arg_size());j++)if(!w.releases.count({d->getName().str(),j})) {
    auto *arg=c->getArgOperand(j);auto *formal=d->getArg(j);edge(arg,formal);
    // A callee's actual typed GEP is a caller constraint. Only static type
    // requirements flow backward; dynamically accumulated owner facts do not
    // unify unrelated clients of a generic void-pointer function.
    if(auto r=staticRoots.find(formal);r!=staticRoots.end())roots[arg].insert(r->second.begin(),r->second.end());
    if(auto r=staticSizes.find(formal);r!=staticSizes.end())rootSizes[arg].insert(r->second.begin(),r->second.end());
   }
   if(c->getType()->isPointerTy())for(auto &bb:*d)if((++profileCalleeBlocks, true))if(auto *ret=dyn_cast<ReturnInst>(bb.getTerminator()))if(auto *rv=ret->getReturnValue()) {
    if(auto r=staticRoots.find(rv);r!=staticRoots.end())roots[c].insert(r->second.begin(),r->second.end());
    if(auto r=staticSizes.find(rv);r!=staticSizes.end())rootSizes[c].insert(r->second.begin(),r->second.end());
   }
   // Returned argument aliases are specialized per call. Common allocator and
   // release implementations never unify all callers' allocation identities.
   for(auto j:returnedArguments[d])if(j<c->arg_size())edge(c->getArgOperand(j),c);
  }
 }
 checkpoint("layout_flow_graph");
 SmallVector<std::pair<Value*,std::string>> pending;
 for(auto &[value,names]:roots)for(auto &name:names)pending.emplace_back(value,name);
 while(!pending.empty()) {
  ++profileRootVisits;
  auto [value,name]=pending.pop_back_val();auto found=flow.find(value);if(found==flow.end())continue;
  for(auto *to:found->second)if(roots[to].insert(name).second)pending.emplace_back(to,name);
 }
 checkpoint("layout_root_propagation");
 SmallVector<std::pair<Value*,uint64_t>> sizes;
 for(auto &[value,extents]:rootSizes)for(auto extent:extents)sizes.emplace_back(value,extent);
 while(!sizes.empty()) {
  ++profileSizeVisits;
  auto [value,extent]=sizes.pop_back_val();auto found=flow.find(value);if(found==flow.end())continue;
  for(auto *to:found->second)if(rootSizes[to].insert(extent).second)sizes.emplace_back(to,extent);
 }
 checkpoint("layout_extent_propagation");
 for(auto &u:w.units)for(auto &f:*u->module)for(auto &i:instructions(f)) {
  auto rejectTypes=[&](const std::set<std::string> &ts,StringRef why){for(auto &k:w.candidates)if(ts.count(w.fieldTypes[k].first))w.rejected[k].insert(why.str());};
  if(auto *cast=dyn_cast<PtrToIntInst>(&i))rejectTypes(roots[cast->getPointerOperand()],"owner address carried as an integer requires logical-address proof");
  if(auto *g=dyn_cast<GetElementPtrInst>(&i))if(g->getSourceElementType()->isIntegerTy(8) && !roots[g->getPointerOperand()].empty())rejectTypes(roots[g->getPointerOperand()],("fixed byte offset into promoted owner: "+f.getName()).str());
  if(auto *c=dyn_cast<CallBase>(&i)) {
   auto *fn=c->getCalledFunction();auto n=fn?fn->getName():StringRef();
   bool bytes=n.contains("memcpy")||n.contains("memmove")||n.contains("memcmp")||n=="fwrite"||n=="write";
   if(bytes)for(auto &v:c->args())rejectTypes(roots[v],("raw-byte or serialized owner observation: "+f.getName()).str());
   auto *definition=w.definition(fn);
   if(!definition || definition->isDeclaration())for(unsigned j=0;j<c->arg_size();j++) {
    auto *arg=c->getArgOperand(j);if(roots[arg].empty() || c->doesNotAccessMemory())continue;
    bool fullZero=false;
    if(j==0 && (n=="memset" || n=="__memset_chk" || n.starts_with("llvm.memset.")) && c->arg_size()>=3 && World::matchZero(c->getArgOperand(1))) {
     if(auto *count=dyn_cast<ConstantInt>(c->getArgOperand(2))) {
      auto &extents=rootSizes[arg];fullZero=!extents.empty() && std::all_of(extents.begin(),extents.end(),[&](auto size){return size==count->getZExtValue();});
     }
    }
    if(!fullZero)rejectTypes(roots[arg],"owner escapes to an unproved byte-observing boundary: "+(fn?n.str():std::string("<indirect>")));
   }
  }
  if(auto *s=dyn_cast<StoreInst>(&i))if(w.typeReachability.contains(s->getValueOperand()->getType(),types))for(auto &k:w.candidates)w.rejected[k].insert("aggregate value copy requires field legalization");
  if(auto *l=dyn_cast<LoadInst>(&i))if(w.typeReachability.contains(l->getType(),types))for(auto &k:w.candidates)w.rejected[k].insert("aggregate value load requires field legalization");
 }
 checkpoint("layout_byte_observation_checks");
 bool changed=true;
 while(changed) {
  changed=false;
  for(auto &[field,links]:w.storageLinks)if(!w.rejected[field].empty())for(auto &other:links)
   if(w.rejected[other].empty()){w.rejected[other].insert("connected pointer-storage component is blocked");changed=true;}
 }
 checkpoint("layout_blocked_component_propagation");
}
json::Object signature(Function &f) {
 auto spelling=[](Type *t){std::string s;raw_string_ostream o(s);t->print(o);return s;};
 json::Array args,types;for(auto &a:f.args()){args.push_back(a.getType()->isPointerTy());types.push_back(spelling(a.getType()));}
 return json::Object{{"pointer_return",f.getReturnType()->isPointerTy()},{"pointer_args",std::move(args)},
  {"return_type",spelling(f.getReturnType())},{"argument_types",std::move(types)},
  {"variadic",f.isVarArg()},{"calling_convention",int64_t(f.getCallingConv())}};
}
void apply(World &w,Unit &u,const json::Object &plan,StringRef output) {
 bool nativeInput=false;
 if(auto *modules=plan.getArray("modules"))for(auto &v:*modules)nativeInput|=v.getAsString()==StringRef(u.path);
 // Legacy slot fixtures may apply a storage plan to separately emitted IR.
 // They do not authorize new native semantic rewrites of an uncensused input.
 if(auto *tables=plan.getArray("native_tables");tables&&nativeInput) {
  json::Array globals;if(auto *a=plan.getArray("native_globals"))globals=*a;
  auto actual=nativeSemanticRules(*u.module,*tables,globals,false);
  if(auto *fusions=plan.getArray("resource_fusions"))
   for(auto &r:nativeResourceFusions(*u.module,*fusions,false))actual.push_back(std::move(r));
  if(auto *allocations=plan.getArray("allocation_contracts"))
   for(auto &r:nativeAllocationRules(*u.module,*allocations))actual.push_back(std::move(r));
  if(auto *signatures=plan.getObject("signatures"))
   for(auto &r:nativeCallRules(*u.module,*signatures,globals,false))actual.push_back(std::move(r));
  json::Array expected;
  if(auto *sites=plan.getArray("native_sites"))for(auto &v:*sites) {
   auto row=*v.getAsObject();
   if(row.getString("module")==StringRef(u.path)) {row.erase("module");expected.push_back(std::move(row));}
  }
  json::Value actualEvidence(std::move(actual)),expectedEvidence(std::move(expected));
  if(actualEvidence!=expectedEvidence) {
   writeJSON((output+".actual-sites.json").str(),actualEvidence);
   writeJSON((output+".expected-sites.json").str(),expectedEvidence);
   fail("native semantic site evidence changed before application: "+output);
  }
  if(auto *fusions=plan.getArray("resource_fusions"))(void)nativeResourceFusions(*u.module,*fusions,true);
  if(auto *signatures=plan.getObject("signatures"))(void)nativeCallRules(*u.module,*signatures,globals,true);
  (void)nativeSemanticRules(*u.module,*tables,globals,true);
 }
 auto &m=*u.module;auto &ctx=m.getContext();auto *ptr=PointerType::getUnqual(ctx);std::set<std::string> admitted;
 for(auto &row:*plan.getArray("slots")) {
  auto &r=*row.getAsObject();auto name=r.getString("struct")->str();unsigned idx=*r.getInteger("field");
  admitted.insert(name+":"+std::to_string(idx));
 }
 std::map<Value*,Value*> values;std::set<Instruction*> remove;
 std::map<Function*,Function*> functions;
 for(auto &entry:*plan.getObject("signatures")) {
  auto *old=m.getFunction(entry.first);if(!old || !old->isDeclaration())continue;
  auto &sig=*entry.second.getAsObject();auto *args=sig.getArray("pointer_args");SmallVector<Type*> ts;
  // Missing arguments are an independent ARM register-recovery obligation.
  // Never add a parameter at a call site that did not provide its value.
  if(old->arg_size()!=args->size())continue;
  bool change=false;unsigned j=0;for(auto &a:old->args()) {bool p=*(*args)[j++].getAsBoolean();auto *t=p?ptr:a.getType();ts.push_back(t);change|=t!=a.getType();}
  Type *ret=*sig.getBoolean("pointer_return")?ptr:old->getReturnType();change|=ret!=old->getReturnType();
  if(!change)continue;
  // Do not rewrite an unrelated ABI mismatch in this module.
  bool related=false;for(auto *user:old->users())if(auto *call=dyn_cast<CallBase>(user)) {
   if(ret==ptr)for(auto *cu:call->users())if(auto *s=dyn_cast<StoreInst>(cu))for(auto &k:w.addresses(s->getPointerOperand()))related|=admitted.count(k);
   for(auto &a:call->args())if(auto *l=dyn_cast<LoadInst>(a))for(auto &k:w.addresses(l->getPointerOperand()))related|=admitted.count(k);
  }
  if(!related)continue;
  std::string name=old->getName().str();old->setName(name+".slot.old");auto *nf=Function::Create(FunctionType::get(ret,ts,old->isVarArg()),old->getLinkage(),name,m);
  nf->setCallingConv(old->getCallingConv());nf->setAttributes(old->getAttributes());
  if(ret==ptr){nf->removeRetAttr(Attribute::SExt);nf->removeRetAttr(Attribute::ZExt);}
  for(unsigned j=0;j<ts.size();j++)if(ts[j]==ptr){nf->removeParamAttr(j,Attribute::SExt);nf->removeParamAttr(j,Attribute::ZExt);}
  functions[old]=nf;
 }
 // Create pointer SSA nodes before wiring their users, including loop PHIs.
 for(auto &f:m)for(auto &i:instructions(f)) {
  if(auto *cast=dyn_cast<PtrToIntInst>(&i)) {
   bool relevant=false;
   for(auto *user:cast->users())if(auto *s=dyn_cast<StoreInst>(user))for(auto &k:w.addresses(s->getPointerOperand()))relevant|=admitted.count(k);
   if(relevant){values[cast]=cast->getPointerOperand();remove.insert(cast);}
  }
  if(auto *l=dyn_cast<LoadInst>(&i)) {
   if(l->getType()->isPointerTy())continue;
   bool relevant=false;for(auto &k:w.addresses(l->getPointerOperand()))relevant|=admitted.count(k);
   if(relevant){IRBuilder<> b(l);auto *load=b.CreateLoad(ptr,l->getPointerOperand(),"slot.pointer");load->setAlignment(l->getAlign());values[l]=load;remove.insert(l);}
  }
  if(auto *c=dyn_cast<CallInst>(&i))if(functions.count(c->getCalledFunction())) {
   auto *nf=functions[c->getCalledFunction()];SmallVector<Value*> args;for(auto &a:c->args())args.push_back(a);
   // Placeholder pointer arguments are wired below after slot loads exist.
   for(unsigned j=0;j<args.size();j++)if(nf->getFunctionType()->getParamType(j)==ptr && !args[j]->getType()->isPointerTy())args[j]=PoisonValue::get(ptr);
   IRBuilder<> b(c);auto *nc=b.CreateCall(nf,args);nc->setCallingConv(c->getCallingConv());nc->setAttributes(c->getAttributes());
   if(nf->getReturnType()==ptr){nc->removeRetAttr(Attribute::SExt);nc->removeRetAttr(Attribute::ZExt);}
   for(unsigned j=0;j<args.size();j++)if(nf->getFunctionType()->getParamType(j)==ptr){nc->removeParamAttr(j,Attribute::SExt);nc->removeParamAttr(j,Attribute::ZExt);}
   values[c]=nc;remove.insert(c);
  }
 }
 bool changed=true;
 while(changed) {changed=false;for(auto &f:m)for(auto &i:instructions(f)) {
  if(values.count(&i))continue;
  if(auto *c=dyn_cast<CastInst>(&i))if(values.count(c->getOperand(0))) {if(isa<IntToPtrInst>(c)||isa<PtrToIntInst>(c)||isa<BitCastInst>(c)){values[c]=values[c->getOperand(0)];remove.insert(c);changed=true;}}
  if(auto *p=dyn_cast<PHINode>(&i)) {bool any=false;for(auto &a:p->incoming_values())any|=values.count(a);if(any){auto *np=PHINode::Create(ptr,p->getNumIncomingValues(),"slot.phi",p);values[p]=np;remove.insert(p);changed=true;}}
  if(auto *s=dyn_cast<SelectInst>(&i))if(values.count(s->getTrueValue())||values.count(s->getFalseValue())) {IRBuilder<> b(s);values[s]=b.CreateSelect(s->getCondition(),PoisonValue::get(ptr),PoisonValue::get(ptr),"slot.select");remove.insert(s);changed=true;}
 }}
 auto mapped=[&](Value *v)->Value* {if(values.count(v))return values.at(v);if(World::matchZero(v))return ConstantPointerNull::get(ptr);return v;};
 for(auto &[old,nv]:values) {
  if(auto *p=dyn_cast<PHINode>(old)) {auto *np=cast<PHINode>(nv);for(unsigned j=0;j<p->getNumIncomingValues();j++)np->addIncoming(mapped(p->getIncomingValue(j)),p->getIncomingBlock(j));}
  if(auto *s=dyn_cast<SelectInst>(old)) {auto *ns=cast<SelectInst>(nv);ns->setOperand(1,mapped(s->getTrueValue()));ns->setOperand(2,mapped(s->getFalseValue()));}
  if(auto *c=dyn_cast<CallBase>(old))if(auto *nc=dyn_cast<CallBase>(nv))for(unsigned j=0;j<c->arg_size();j++)if(nc->getFunctionType()->getParamType(j)==ptr)nc->setArgOperand(j,mapped(c->getArgOperand(j)));
 }
 SmallVector<Instruction*> work;for(auto &f:m)for(auto &i:instructions(f))work.push_back(&i);
 for(auto *i:work)if(!remove.count(i)) {
  if(auto *s=dyn_cast<StoreInst>(i)) {
   if(s->getValueOperand()->getType()->isPointerTy())continue;
   bool relevant=false;for(auto &k:w.addresses(s->getPointerOperand()))relevant|=admitted.count(k);
   if(relevant){auto *v=mapped(s->getValueOperand());if(!v->getType()->isPointerTy())fail("unproved pointer store during application");IRBuilder<> b(s);auto *store=b.CreateStore(v,s->getPointerOperand());store->setAlignment(s->getAlign());remove.insert(s);}
  }
  if(auto *c=dyn_cast<ICmpInst>(i))if(values.count(c->getOperand(0))||values.count(c->getOperand(1))) {
   IRBuilder<> b(c);auto *n=b.CreateICmp(c->getPredicate(),mapped(c->getOperand(0)),mapped(c->getOperand(1)));c->replaceAllUsesWith(n);remove.insert(c);
  }
  if(auto *c=dyn_cast<CallBase>(i))for(unsigned j=0;j<c->arg_size();j++)if(values.count(c->getArgOperand(j)) && c->getFunctionType()->getParamType(j)==ptr)c->setArgOperand(j,mapped(c->getArgOperand(j)));
 }
 for(auto *i:remove)for(auto *user:i->users())if(auto *ui=dyn_cast<Instruction>(user))if(!remove.count(ui))fail("unlegalized integer pointer consumer in "+ui->getFunction()->getName());
 for(auto *i:remove)i->dropAllReferences();for(auto *i:remove)i->eraseFromParent();
 for(auto &[old,nf]:functions){if(!old->use_empty())fail("unlegalized function-address boundary");old->eraseFromParent();}
 for(auto &row:*plan.getArray("slots")) {
  auto &r=*row.getAsObject();auto name=*r.getString("struct");unsigned idx=*r.getInteger("field");auto *s=StructType::getTypeByName(ctx,name);if(!s)continue;
  SmallVector<Type*> es(s->elements());es[idx]=ptr;s->setBody(es,s->isPacked());
 }
 for(auto &f:m)for(auto &i:instructions(f))if(auto *g=dyn_cast<GetElementPtrInst>(&i)) {
  SmallVector<Value*> indices(g->indices());
  g->setResultElementType(GetElementPtrInst::getIndexedType(g->getSourceElementType(),indices));
 }
 // LLVM 23 upgrades the old nocapture optimization annotation to captures().
 // Apple's production LLVM reader predates that spelling. Intrinsic effects
 // are recovered by that reader; omit only this redundant optimizer promise,
 // retaining argument extension, alignment, ABI and memory-effect attributes.
 for(auto &f:m) {
  for(unsigned j=0;j<f.arg_size();j++)f.removeParamAttr(j,Attribute::Captures);
  for(auto &i:instructions(f))if(auto *c=dyn_cast<CallBase>(&i))for(unsigned j=0;j<c->arg_size();j++)c->removeParamAttr(j,Attribute::Captures);
 }
 if(verifyModule(m,&errs()))fail("invalid promoted module");
 std::error_code ec;raw_fd_ostream o(output,ec);if(ec)fail(ec.message());m.print(o,nullptr);
}
}
int semanticSlotsMain(int argc,char **argv) {
 sys::PrintStackTraceOnErrorSignal(argv[0]);
 if(argc!=4 && argc!=5)fail("usage: --semantic-slots analyze manifest.json plan.json | apply plan.json input.ll output.ll");
 World w;
 if(StringRef(argv[1])=="analyze") {
  auto input=readJSON(argv[2]);auto *paths=input.getAsArray();json::Array lifetimes;
  if(auto *object=input.getAsObject()) {
   paths=object->getArray("modules");
   if(auto *boundaries=object->getArray("lifetimes"))for(auto &b:*boundaries) {
    auto &r=*b.getAsObject();w.releases.insert({r.getString("function")->str(),unsigned(*r.getInteger("argument"))});lifetimes.push_back(b);
   }
  }
  if(!paths)fail("missing native module list");w.units=readUnits(*paths);
  auto analysisStart=ProfileClock::now();
  w.analyze();
  profilePhases["analysis_total_seconds"]=profileSeconds(analysisStart);
  auto layoutStart=ProfileClock::now();validateLayouts(w);
  profilePhases["layout_validation_seconds"]=profileSeconds(layoutStart);
  auto reportStart=ProfileClock::now();
  json::Array slots,blocked,modules,accessors,affected;json::Object signatures;
  for(auto &[name,f]:w.definitions)signatures[name]=signature(*f);
  // A new call legalization requires agreement of complete provider types,
  // including scalar widths and calling conventions across all definitions.
  for(auto &u:w.units)for(auto &f:*u->module)if(!f.isDeclaration()&&!f.hasLocalLinkage()) {
   auto found=signatures.find(f.getName());
   if(found!=signatures.end()&&found->second!=json::Value(signature(f)))w.conflicts[f.getName().str()]="complete native provider ABI differs";
  }
  for(auto &[name,reason]:w.conflicts)if(auto *o=signatures.getObject(name))(*o)["conflict"]=reason;
  std::map<std::string,json::Array> providerModules;
  for(auto &u:w.units)for(auto &f:*u->module)if(!f.isDeclaration()&&!f.hasLocalLinkage())
   providerModules[f.getName().str()].push_back(u->path);
  for(auto &[name,providers]:providerModules)(*signatures.getObject(name))["provider_modules"]=std::move(providers);
  for(auto &k:w.candidates) {
   auto [name,index]=w.fieldTypes[k];json::Object row{{"struct",name},{"field",index}};
   if(w.rejected[k].empty()) {
    for(auto &u:w.units)if(auto *s=StructType::getTypeByName(u->context,name)) {
     auto *layout=u->module->getDataLayout().getStructLayout(s);
     row["native_layout"]=json::Object{{"size",int64_t(layout->getSizeInBytes())},{"alignment",int64_t(layout->getAlignment().value())},{"slot_offset",int64_t(layout->getElementOffset(index))},{"old_slot_bytes",4},{"new_slot_bytes",8},{"offsets_and_allocation_extents_preserved",true}};break;
    }
    slots.push_back(std::move(row));
   }else {json::Array reasons;for(auto &r:w.rejected[k])reasons.push_back(r);row["reasons"]=std::move(reasons);blocked.push_back(std::move(row));}
  }
  for(auto &u:w.units) {
   modules.push_back(u->path);bool accessor=false,touched=false;
   for(auto &slot:slots) {
    auto &r=*slot.getAsObject();auto name=*r.getString("struct");auto k=name.str()+":"+std::to_string(*r.getInteger("field"));
    if(StructType::getTypeByName(u->context,name))touched=true;
    for(auto &f:*u->module)for(auto &i:instructions(f)) {
     if(auto *g=dyn_cast<GetElementPtrInst>(&i))if(w.addresses(g).count(k))accessor=true;
     if(auto *c=dyn_cast<CallBase>(&i))if(w.addresses(c).count(k))touched=true;
    }
   }
   if(accessor)accessors.push_back(u->path);
   if(touched)affected.push_back(u->path);
  }
  json::Array tables,sites,effects,resourceSites,fusions,resourceProviders,allocations,globals;
  std::set<std::string> nativeGlobals;
  for(auto &u:w.units)for(auto &g:u->module->globals())
   if(!g.isDeclaration()&&!g.hasLocalLinkage()&&!g.isExternallyInitialized()&&!g.getAddressSpace())nativeGlobals.insert(g.getName().str());
  for(auto &name:nativeGlobals)globals.push_back(name);
  if(auto *o=input.getAsObject())if(auto *a=o->getArray("native_tables"))tables=*a;
  if(auto *o=input.getAsObject())if(auto *a=o->getArray("resource_effects"))effects=*a;
  if(auto *o=input.getAsObject())if(auto *a=o->getArray("resource_fusions"))fusions=*a;
  if(auto *o=input.getAsObject())if(auto *a=o->getArray("allocation_contracts"))allocations=*a;
  std::set<std::string> getters;
  for(auto &v:fusions)getters.insert(v.getAsObject()->getString("get")->str());
  for(auto &u:w.units) {
   for(auto &name:getters)if(auto *f=u->module->getFunction(name))if(!f->isDeclaration()) {
    auto row=signature(*f);row["function"]=name;row["module"]=u->path;resourceProviders.push_back(std::move(row));
   }
   for(auto &r:nativeResourceRules(*u->module,effects)) {
    auto &o=*r.getAsObject();o["module"]=u->path;
    if(o.getString("status")==StringRef("rejected"))fail("resource contract rejected in "+o.getString("function")->str()+": "+o.getString("reason")->str());
    resourceSites.push_back(std::move(r));
   }
   auto rows=nativeSemanticRules(*u->module,tables,globals,false);bool transformed=false;
   for(auto &r:nativeResourceFusions(*u->module,fusions,false))rows.push_back(std::move(r));
   for(auto &r:nativeAllocationRules(*u->module,allocations))rows.push_back(std::move(r));
   for(auto &r:nativeCallRules(*u->module,signatures,globals,false))rows.push_back(std::move(r));
   for(auto &r:rows) {
    auto &o=*r.getAsObject();o["module"]=u->path;
    transformed|=o.getString("status")==StringRef("transformed");sites.push_back(std::move(r));
   }
   bool exists=false;for(auto &v:affected)exists|=v.getAsString()==StringRef(u->path);
   if(transformed&&!exists)affected.push_back(u->path);
  }
  auto count=slots.size();writeJSON(argv[3],json::Object{{"schema",1},{"slots",std::move(slots)},{"blocked",std::move(blocked)},{"signatures",std::move(signatures)},{"modules",std::move(modules)},{"lifetimes",std::move(lifetimes)},{"accessor_modules",std::move(accessors)},{"affected_modules",std::move(affected)},{"native_tables",std::move(tables)},{"native_sites",std::move(sites)},{"resource_sites",std::move(resourceSites)},{"resource_fusions",std::move(fusions)},{"resource_providers",std::move(resourceProviders)},{"allocation_contracts",std::move(allocations)},{"native_globals",std::move(globals)},{"layout_policy","slot promotions preserve native offsets/extents/alignment; native table views require independent registered layout and bounded typed index proof; guest32 excluded"}});
  profilePhases["report_seconds"]=profileSeconds(reportStart);
  json::Array profileModules;
  for(auto &unit:w.units)profileModules.push_back(std::move(unit->profile));
  struct rusage usage{};getrusage(RUSAGE_SELF,&usage);
  writeJSON(std::string(argv[3])+".profile.json",json::Object{
   {"phases",std::move(profilePhases)},{"modules",std::move(profileModules)},
   {"address_calls",int64_t(profileAddressCalls)},{"address_cache_hits",int64_t(profileAddressHits)},
   {"max_address_recursion",int64_t(profileAddressDepth)},{"pointer_value_calls",int64_t(profilePointerCalls)},
   {"contains_type_queries",int64_t(w.typeReachability.queries)},
   {"contains_type_cache_hits",int64_t(w.typeReachability.hits)},
   {"contains_type_nodes_visited",int64_t(w.typeReachability.visitedNodes)},
   {"callee_return_blocks_scanned",int64_t(profileCalleeBlocks)},
   {"ownership_flow_edges",int64_t(profileFlowEdges)},
   {"ownership_root_worklist_visits",int64_t(profileRootVisits)},
   {"ownership_extent_worklist_visits",int64_t(profileSizeVisits)},
   {"integer_range_calls",int64_t(profileRangeCalls)},{"functions_with_range_analysis",int64_t(w.ranges.size())},
   {"return_fixed_point_rounds",int64_t(profileReturnRounds)},{"store_fixed_point_rounds",int64_t(profileStoreRounds)},
   {"peak_rss_platform_units",int64_t(usage.ru_maxrss)},
   {"cpu_user_seconds",double(usage.ru_utime.tv_sec)+usage.ru_utime.tv_usec/1e6},
   {"cpu_system_seconds",double(usage.ru_stime.tv_sec)+usage.ru_stime.tv_usec/1e6}});
  outs()<<"admitted semantic pointer slots: "<<count<<'\n';return 0;
 }
 if(StringRef(argv[1])=="apply" && argc==5) {
  auto plan=readJSON(argv[2]);auto u=readUnit(argv[3]);
  // Accessor summaries are reconstructed from the exact analyzed modules.
  for(auto &p:*plan.getAsObject()->getArray("accessor_modules"))if(*p.getAsString()!=StringRef(argv[3]))w.units.push_back(readUnit(*p.getAsString()));
  w.units.push_back(std::move(u));
  w.analyze();apply(w,*w.units.back(),*plan.getAsObject(),argv[4]);return 0;
 }
 fail("invalid semantic-slot command");
}

}

int semanticSlotsMain(int argc,char **argv) { return NativeSlots::semanticSlotsMain(argc,argv); }

// object_symbols.cpp
#include "llvm/BinaryFormat/MachO.h"
#include "llvm/Object/Archive.h"
#include "llvm/Object/ArchiveWriter.h"
#include "llvm/Object/MachO.h"
#include "llvm/Object/COFF.h"
#include "llvm/Support/Error.h"
#include "llvm/Support/FileSystem.h"
#include "llvm/Support/FormatVariadic.h"
#include "llvm/Support/JSON.h"
#include "llvm/Support/Path.h"
#include <set>

namespace NativeObjects {
// Source-owned Mach-O symbol inventory. SPDX-License-Identifier: MIT
using namespace llvm;
using namespace llvm::object;
namespace {
ExitOnError Checked("guest32 object inventory: ");
struct Table {
  std::set<std::string> defined, undefined;
  json::Array hardware;
};
void scan(Binary &B,Table &T,const std::set<std::string> &Hardware) {
  if(auto *A=dyn_cast<Archive>(&B)) {
    Error E=Error::success();
    for(const auto &Child:A->children(E)) {
      auto Member=Checked(Child.getAsBinary());
      scan(*Member,T,Hardware);
    }
    Checked(std::move(E));return;
  }
  if(auto *C=dyn_cast<COFFObjectFile>(&B)) {
    if(!C->isRelocatableObject())
      Checked(createStringError(inconvertibleErrorCode(),"expected COFF relocatable object"));
    for(const auto &S:C->symbols()) {
      auto Sym=C->getCOFFSymbol(S);
      if(Sym.getStorageClass()!=COFF::IMAGE_SYM_CLASS_EXTERNAL)continue;
      std::string Name=Checked(S.getName()).str();
      if(Sym.getSectionNumber()==COFF::IMAGE_SYM_UNDEFINED && !Sym.getValue()) {
        T.undefined.insert(Name);continue;
      }
      if(Sym.getSectionNumber()>0 && Hardware.count(Name)) {
        auto Section=Checked(S.getSection());
        StringRef Kind=Section->isText()?"T":Section->isData()?"D":"S";
        T.hardware.push_back(json::Object{{"name",Name},{"kind",Kind}});
      }
      T.defined.insert(Name);
    }
    return;
  }
  auto *M=dyn_cast<MachOObjectFile>(&B);
  if(!M)Checked(createStringError(inconvertibleErrorCode(),"expected original native Mach-O object/archive"));
  for(const auto &S:M->symbols()) {
    auto Raw=S.getRawDataRefImpl();
    uint8_t Type;uint16_t Desc;uint64_t Value;
    if(M->is64Bit()) {auto N=M->getSymbol64TableEntry(Raw);Type=N.n_type;Desc=N.n_desc;Value=N.n_value;}
    else {auto N=M->getSymbolTableEntry(Raw);Type=N.n_type;Desc=N.n_desc;Value=N.n_value;}
    if((Type&MachO::N_STAB) || !(Type&MachO::N_EXT))continue;
    std::string Name=Checked(S.getName()).str();
    unsigned Kind=Type&MachO::N_TYPE;
    if(Kind==MachO::N_UNDF && !Value) {T.undefined.insert(Name);continue;}
    if(Kind==MachO::N_SECT && Hardware.count(Name)) {
      auto Section=Checked(S.getSection());
      StringRef SectionName=Checked(Section->getName());
      StringRef Segment=M->getSectionFinalSegmentName(Section->getRawDataRefImpl());
      StringRef Letter=Segment=="__TEXT" && SectionName=="__text"?"T":
                       Segment=="__DATA" && SectionName=="__data"?"D":"S";
      // Keep occurrences, including multiple definitions within one archive.
      T.hardware.push_back(json::Object{{"name",Name},{"kind",Letter}});
    }
    if((Type&MachO::N_PEXT) || (Desc&(MachO::N_WEAK_REF|MachO::N_WEAK_DEF)))continue;
    T.defined.insert(Name);
  }
}
json::Array names(const std::set<std::string> &Names) {
  json::Array Result;for(const auto &Name:Names)Result.push_back(Name);return Result;
}
}
int objectSymbolsMain(const char *Input,const char *Output) {
  auto Buffer=Checked(errorOrToExpected(MemoryBuffer::getFile(Input)));
  auto Request=Checked(json::parse(Buffer->getBuffer()));
  auto *O=Request.getAsObject();
  if(!O || !O->getArray("paths") || !O->getArray("hardware_symbols"))
    Checked(createStringError(inconvertibleErrorCode(),"object inventory request schema"));
  std::set<std::string> Hardware;
  auto *Archives=O->getObject("archives");
  if(O->get("archives") && !Archives)
    Checked(createStringError(inconvertibleErrorCode(),"archives must map object paths to archive paths"));
  std::set<std::string> Inputs,Outputs;
  for(const auto &V:*O->getArray("paths")) {
    auto Path=V.getAsString();
    if(!Path || !Inputs.insert(Path->str()).second)
      Checked(createStringError(inconvertibleErrorCode(),"invalid or duplicate inventory artifact"));
  }
  if(Archives)for(const auto &Entry:*Archives) {
    auto Output=Entry.second.getAsString();
    if(!Inputs.count(Entry.first.str()) || !Output || Inputs.count(Output->str()) ||
       !Outputs.insert(Output->str()).second)
      Checked(createStringError(inconvertibleErrorCode(),"invalid or duplicate archive ownership"));
  }
  for(const auto &V:*O->getArray("hardware_symbols")) {
    auto S=V.getAsString();if(!S)Checked(createStringError(inconvertibleErrorCode(),"hardware identity must be a string"));
    Hardware.insert(S->str());
  }
  json::Object Tables;
  for(const auto &V:*O->getArray("paths")) {
    auto Path=V.getAsString();if(!Path)Checked(createStringError(inconvertibleErrorCode(),"artifact path must be a string"));
    auto Member=Checked(NewArchiveMember::getFile(*Path,true));
    auto B=Checked(createBinary(Member.Buf->getMemBufferRef()));
    Table T;scan(*B,T,Hardware);
    if(Archives)if(auto Output=Archives->getString(*Path)) {
      if(!isa<MachOObjectFile>(B.get()) && !isa<COFFObjectFile>(B.get()))
        Checked(createStringError(inconvertibleErrorCode(),"provider archive input must be a Mach-O or COFF object"));
      Member.MemberName=sys::path::filename(*Path);
      auto Kind=Member.detectKindFromObject();
      Checked(writeArchive(*Output,ArrayRef<NewArchiveMember>(Member),
          SymtabWritingMode::NormalSymtab,Kind,true,false));
    }
    json::Object Record{{"defined",names(T.defined)},
        {"undefined",names(T.undefined)},{"hardware",std::move(T.hardware)}};
    if(Archives)if(auto Output=Archives->getString(*Path))Record["archive"]=*Output;
    if(!Tables.try_emplace(*Path,std::move(Record)).second)
      Checked(createStringError(inconvertibleErrorCode(),"duplicate inventory artifact"));
  }
  std::error_code EC;raw_fd_ostream OS(Output,EC);
  if(EC)Checked(errorCodeToError(EC));
  OS<<formatv("{0}",json::Value(std::move(Tables)))<<'\n';return 0;
}

}

int objectSymbolsMain(const char *Input,const char *Output) { return NativeObjects::objectSymbolsMain(Input,Output); }
