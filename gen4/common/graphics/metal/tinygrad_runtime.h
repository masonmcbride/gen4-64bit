/* SPDX-License-Identifier: MIT */
#ifndef HG_TINYGRAD_RUNTIME_H
#define HG_TINYGRAD_RUNTIME_H
#include <dlfcn.h>
#include <filesystem>
#include <cstdio>
#include <cstdlib>

/* Optional Python embedding uses stable exported C entry points, loaded only
 * when requested. The default native renderer has no Python link dependency.
 * Interpreter/module/pipeline live for the renderer's process lifetime. */
class HG_TinygradRuntime {
    using Object=void;
    void *library=nullptr;
    Object *encodeFunction=nullptr;
    int (*gilEnsure)()=nullptr;
    void (*gilRelease)(int)=nullptr;
    Object *(*call)(Object *,const char *,...)=nullptr;
    int (*truth)(Object *)=nullptr;
    void (*decref)(Object *)=nullptr;
    void (*printError)()=nullptr;
    template<class T> bool symbol(T &target,const char *name) {
        target=reinterpret_cast<T>(dlsym(library,name));
        if(!target)std::fprintf(stderr,"tinygrad: missing Python symbol %s\n",name);
        return target!=nullptr;
    }
public:
    bool initialize(const char *source,uint64_t registryID) {
        namespace fs=std::filesystem;
        // Launchers supply the checkout that owns the executable. Standalone
        // tests can include this header through relative paths containing "..".
        const char *project = std::getenv("GEN4_PROJECT_DIR");
        const fs::path directory = project && *project ? fs::path(project) / "gen4/common/graphics/metal"
                                                     : fs::path(__FILE__).lexically_normal().parent_path();
        const auto root = directory.parent_path().parent_path().parent_path().parent_path();
        const char *overrideLibrary=std::getenv("HEARTGOLD_TINYGRAD_PYTHON_LIBRARY");
        const fs::path pythonLibrary=overrideLibrary?fs::path(overrideLibrary):
            root/"build/tinygrad/python/cpython-3.12.12-macos-aarch64-none/lib/libpython3.12.dylib";
        const char *overridePackages=std::getenv("HEARTGOLD_TINYGRAD_SITE_PACKAGES");
        const fs::path packages=overridePackages?fs::path(overridePackages):root/"build/tinygrad/venv/lib/python3.12/site-packages";
        if(!fs::exists(packages/"tinygrad/__init__.py")) {
            std::fprintf(stderr,"tinygrad runtime is not installed. Run ./run_cmd --setup-tinygrad\n");return false;
        }
        library=dlopen(pythonLibrary.c_str(),RTLD_NOW|RTLD_GLOBAL);
        if(!library){std::fprintf(stderr,"tinygrad Python load failed: %s\n",dlerror());return false;}
        int (*initialized)();void (*initialize)(int);void *(*saveThread)();
        wchar_t *(*decode)(const char *,size_t *);void (*setHome)(const wchar_t *);
        Object *(*sysGet)(const char *),*(*unicode)(const char *),*(*importModule)(const char *);
        Object *(*attribute)(Object *,const char *);int (*insert)(Object *,long,Object *);
        if(!symbol(initialized,"Py_IsInitialized")||!symbol(initialize,"Py_InitializeEx")||
           !symbol(saveThread,"PyEval_SaveThread")||!symbol(decode,"Py_DecodeLocale")||!symbol(setHome,"Py_SetPythonHome")||
           !symbol(gilEnsure,"PyGILState_Ensure")||!symbol(gilRelease,"PyGILState_Release")||
           !symbol(sysGet,"PySys_GetObject")||!symbol(unicode,"PyUnicode_FromString")||
           !symbol(insert,"PyList_Insert")||!symbol(importModule,"PyImport_ImportModule")||
           !symbol(attribute,"PyObject_GetAttrString")||!symbol(call,"PyObject_CallFunction")||
           !symbol(truth,"PyObject_IsTrue")||!symbol(decref,"Py_DecRef")||!symbol(printError,"PyErr_Print"))return false;
        if(!initialized()) {
            // Python's home must refer to the base installation, not the game
            // executable or a virtual environment without the standard library.
            wchar_t *home=decode(pythonLibrary.parent_path().parent_path().c_str(),nullptr);
            if(!home)return false;
            setHome(home); // Must remain alive for the interpreter's lifetime.
            initialize(0);saveThread();
        }
        int gil=gilEnsure();bool ok=true;
        Object *path=sysGet("path");
        for(const auto &entry:{packages,directory}) {
            Object *value=unicode(entry.c_str());
            if(!value || insert(path,0,value))ok=false;
            if(value)decref(value);
        }
        Object *module=ok?importModule("tinygrad_backend"):nullptr;
        Object *factory=module?attribute(module,"create_backend"):nullptr;
        if(factory)encodeFunction=call(factory,"sK",source,(unsigned long long)registryID);
        if(factory)decref(factory);if(module)decref(module);
        if(!encodeFunction)printError();gilRelease(gil);
        return encodeFunction!=nullptr;
    }
    bool encode(id<MTLCommandBuffer> command,id<MTLTexture> color,id<MTLTexture> attributes,
                id<MTLTexture> output,id<MTLBuffer> registers) {
        if(!encodeFunction)return false;
        auto pointer=[](id object){return (unsigned long long)(uintptr_t)(__bridge void *)object;};
        int gil=gilEnsure();
        Object *result=call(encodeFunction,"KKKKKII",pointer(command),pointer(color),pointer(attributes),
            pointer(output),pointer(registers),(unsigned)color.width,(unsigned)color.height);
        bool ok=result && truth(result)==1;
        if(result)decref(result);if(!ok)printError();gilRelease(gil);return ok;
    }
};
#endif
