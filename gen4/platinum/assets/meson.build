# Only native resource processors and their data recipes belong to this project.
project('platinum-resources', 'c', 'cpp', meson_version: '>=1.12.0',
        default_options: ['buildtype=plain', 'warning_level=0', 'default_library=static'])
fs = import('fs')
cc = meson.get_compiler('c')
add_project_arguments(cc.get_supported_arguments('-ftrivial-auto-var-init=zero'), language: 'c')
# nitrobtx and nitrogfx pass FILE pointers into libpng. Build it against the
# same MSYS C runtime as those tools, separate from the native Windows game.
if fs.is_dir('libpng')
    configure_file(input: 'libpng/scripts/pnglibconf.h.prebuilt', output: 'pnglibconf.h', copy: true)
    png_inc = include_directories('.', 'libpng')
    png = static_library('png', files(
        'libpng/png.c', 'libpng/pngerror.c', 'libpng/pngget.c', 'libpng/pngmem.c',
        'libpng/pngpread.c', 'libpng/pngread.c', 'libpng/pngrio.c', 'libpng/pngrtran.c',
        'libpng/pngrutil.c', 'libpng/pngset.c', 'libpng/pngtrans.c', 'libpng/pngwio.c',
        'libpng/pngwrite.c', 'libpng/pngwtran.c', 'libpng/pngwutil.c'),
        include_directories: png_inc, c_args: ['-DPNG_ARM_NEON_OPT=0'], native: true)
    meson.override_dependency('libpng', declare_dependency(link_with: png,
        include_directories: png_inc, dependencies: [cc.find_library('z'), cc.find_library('m')]), native: true)
endif
public_includes = include_directories('include', 'asm')
toplevel_includes = include_directories('.')
subdir('generated')
subdir('tools/nitroarc')
subdir('tools/enumproc')
subdir('tools/dataproc')
subdir('tools/msgenc')
subdir('tools/jsoncnv')
subdir('tools/nitrobtx')
subdir('tools/nitrogfx')
subdir('tools/nitrosfx')
subdir('tools/ordergen')
subdir('tools/scripts')
copy_exe = find_program('cp')
# Keep the variable names consumed by the upstream resource recipes.
make_script_bin_sh = find_program('script.sh')
arm_none_eabi_gcc_exe = find_program('compile-data.sh')
arm_none_eabi_objcopy_exe = find_program('llvm-objcopy')
subdir('res')
trainer_ai = custom_target('trainer_ai.bin',
    output: 'trainer_ai.bin',
    input: files('src/battle/trainer_ai/script.s'),
    command: [
        make_script_bin_sh,
        '-i', meson.global_source_root() / 'include',
        '-i', meson.global_source_root() / 'asm',
        '-i', meson.global_build_root(),
        '--depfile', '@DEPFILE@',
        '--enumproc', enumproc_exe,
        '--assembler', arm_none_eabi_gcc_exe,
        '--objcopy', arm_none_eabi_objcopy_exe,
        '--output', '@OUTPUT@',
        '@INPUT@',
    ],
    depends: c_consts_generators,
    depfile: '@BASENAME@.d',
)
custom_target('resources',
    input: [nitrofs_files, trainer_ai, c_consts_generators, h_headers, naix_headers, embed_headers],
    depends: map_data_stamp,
    output: 'resources',
    command: [import('python').find_installation(), '-c', 'open("resources", "w").close()'],
)
