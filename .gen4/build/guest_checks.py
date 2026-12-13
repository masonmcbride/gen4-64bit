"""Run the reference lowering method with an explicitly derived Windows layout."""
import hashlib
import re
from pathlib import Path

def build(root, output, game, config, target, toolchain, env, run):
    llvm=Path(env.get('GEN4_LLVM_ROOT',root/'build/toolchains/LLVM-23.1.7-Linux-X64'))
    lowerer=output/'bin/tools/guest32-lower'
    if not lowerer.exists(): raise ValueError('Build --stage compiler for this game/target first.')
    generated=output/'generated/guest32';generated.mkdir(parents=True,exist_ok=True)
    upstream=root/'upstream'/config['upstream'];sdk=root/'upstream/libntr'
    cc=toolchain/'bin'/('x86_64-w64-mingw32-clang' if target=='windows-x86_64' else 'aarch64-w64-mingw32-clang')
    probe=generated/'target.c';probe.write_text('int gen4_target;\n')
    run([cc,'-S','-emit-llvm',probe,'-o',generated/'target.ll'],output/'logs/guest-target-layout.log',env)
    text=(generated/'target.ll').read_text()
    triple=re.search(r'target triple = "([^"]+)"',text)[1]
    layout=re.search(r'target datalayout = "([^"]+)"',text)[1]
    front=[llvm/'bin/clang','--target=armv5te-none-eabi','-ffreestanding','-fno-builtin','-O0','-fsigned-char',
           '-fno-short-enums','-Xclang','-disable-O0-optnone','-Xclang','-disable-llvm-passes',
           '-I'+str(generated.parent/'include'),'-S','-emit-llvm']
    if game=='platinum':
        original=upstream/'src/charcode_util.c';data=original.read_bytes()
        # The same complete-input guard and unused string.h removal as the reference.
        if hashlib.sha256(data).hexdigest()!='aa54f023379504eef807b760bbcef9f1ac12feb25ebcf11334ce89f67f8f54d7':
            raise ValueError('Review the original charcode freestanding adaptation for changed source.')
        source=generated/'charcode_util.c';source.write_bytes(data.replace(b'#include <string.h>\n',b''))
        front+=['-DSDK_DATA_ONLY','-DSDK_32BIT','-I'+str(sdk/'include'),'-I'+str(upstream/'include'),'-include','nitro/types.h']
        entries=['CharCode_Copy','CharCode_Length','CharCode_Compare']
        native=['charcode','charcode_util'];defines=['-DGEN4_PLATINUM']
    else:
        source=upstream/'src/string_util.c'
        # Original guest SDK headers retain the DS layouts; native SDK headers
        # are used independently by --stage sources. Keep legacy diagnostics.
        front+=['-DSDK_ARM9','-DSDK_VERSION_MAJOR=4','-Wno-error=implicit-int',
                '-I'+str(upstream/'include'),'-I'+str(upstream/'lib/include'),'-I'+str(upstream/'lib/NitroSDK/include')]
        entries=['CopyU16StringArray','StringLength','StringNotEqual'];native=['string_util'];defines=[]
    run([*front,source,'-o',generated/'guest.arm.ll'],output/'logs/guest-frontend.log',env)
    command=[lowerer,generated/'guest.arm.ll',generated/'native.ll','--target-triple',triple,'--target-data-layout',layout,'--prefix','g32_']
    for entry in entries:command+=['--entry',entry]
    run(command,output/'logs/guest-lower.log',env)
    obj=output/'obj/sources/guest32.obj'
    run([cc,'-O2','-c',generated/'native.ll','-o',obj],output/'logs/guest-object.log',env)
    run([cc,'-std=c11','-O2','-UNDEBUG',*defines,root/'.gen4/tests/test_guest32_windows.c',obj,
         *(output/'obj/sources'/(name+'.obj') for name in native),'-o',output/'bin/test_guest32.exe'],output/'logs/guest-link.log',env)
