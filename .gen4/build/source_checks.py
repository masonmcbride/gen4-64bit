"""Compile and link original engine units, without substituting their headers.

This is a component regression, not a full launcher or gameplay check.
"""
import json
from pathlib import Path
import subprocess
import sys

def build(root, output, game, config, target, toolchain, env, run):
    upstream=root/'upstream'/config['upstream']
    sdk=root/'upstream/libntr'
    generated=output/'generated'
    flags=['-std=c11','-O2','-UNDEBUG','-DSDK_PORT','-DSDK_64BIT','-DSDK_BUILD_WIN64','-DSDK_NATIVE_G3','-DSDK_VERSION_MAJOR=4',
           '-DSDK_X86' if target=='windows-x86_64' else '-DSDK_AARCH64',
           '-I'+str(sdk/'include'),'-I'+str(generated/'include'),'-I'+str(upstream/'include')]
    cc=toolchain/'bin'/('x86_64-w64-mingw32-clang' if target=='windows-x86_64' else 'aarch64-w64-mingw32-clang')
    obj=output/'obj/sources';obj.mkdir(parents=True,exist_ok=True)
    if config['implementation']=='heartgold':
        generator=upstream/'tools/gen_fx_consts'
        host_generator=output/'bin/tools/gen_fx_consts'
        host_generator.parent.mkdir(exist_ok=True)
        (generated/'include/nitro/fx').mkdir(parents=True,exist_ok=True)
        host_command=['cc','-DSOURCE_DIR="'+str(sdk/'gen/nitro/fx')+'"',
                      *(generator/name for name in ['main.c','fx_data.c','fx_encode.c']),'-lm','-o',host_generator]
        run(host_command,output/'logs/source-fx-generator-build.log',env)
        subprocess.run([str(host_generator),'include/nitro/fx/fx_const.h'],cwd=generated,check=True)
        flags+=['-idirafter',str(upstream/'lib/include'),*('-D'+s for s in config['defines'])]
        sources=[upstream/'src/string_util.c',root/'.gen4/tests/test_heartgold_string.c']
        name='test_original_string'
    else:
        # The exact minimal header environment used by cmake/platinum.cmake.
        flags+=['-DSDK_DATA_ONLY','-DPM_KEEP_ASSERTS','-include','nitro/types.h','-include','global/assert.h']
        sources=[upstream/'src/charcode.c',upstream/'src/charcode_util.c',root/'.gen4/platinum/tests/test_platinum_charcode.c']
        name='test_original_charcode'
    objects=[]
    for source in sources:
        dest=obj/(source.stem+'.obj')
        run([cc,*flags,'-c',source,'-o',dest],output/'logs'/('source-'+source.stem+'.log'),env)
        objects.append(dest)
    run([cc,*objects,'-o',output/'bin'/(name+'.exe')],output/'logs/source-link.log',env)
    return name
