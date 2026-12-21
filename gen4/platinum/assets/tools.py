"""Compile resource tools directly from the pinned Platinum checkout."""
from pathlib import Path
import os
import re
import shutil
import subprocess

HERE = Path(__file__).resolve().parent
BATCH = {'nitrogfx', 'nitrosfx', 'nitrobtx', 'msgenc'}


def windows_source(path, output):
    # Adapt the upstream tools in the build tree, leaving Git checkouts untouched.
    source = path.read_text()
    if path.name == 'cli.c':
        # Reuse the portable option parser already present in nitrobtx.
        source = source.replace('#include <getopt.h>', '#define OPTPARSE_IMPLEMENTATION\n#include <external/optparse/optparse.h>')
        source = source.replace('    int c;\n    while ((c = getopt(argc, argv, optstring))',
                                '    struct optparse opts;\n    optparse_init(&opts, argv);\n    int c;\n    while ((c = optparse(&opts, optstring))')
        source = re.sub(r'\b(optarg|optopt|optind)\b', r'opts.\1', source)
    elif path.name == 'main.c' and 'libgen.h' in source:
        source = source.replace('#include <libgen.h>', '')
    elif path.name == 'outputs.c':
        # UCRT tmpfile can require write access at the volume root. Use a
        # binary, delete-on-close file in the resource output directory.
        source = '#include <process.h>\n' + source.replace('FILE *stream = tmpfile();', '''
    static unsigned serial;
    char path[64];
    snprintf(path, sizeof(path), "gen4-%d-%u.tmp", _getpid(), serial++);
    FILE *stream = fopen(path, "w+bTD");''')
    elif path.name == 'driver.c' and 'static OpenFile open[' in source:
        # The UCRT declares open() in io.h.
        source = re.sub(r'\bopen(?=\[)', 'open_files', source)
    elif path.parts[-2:] == ('nitrogfx', 'gfx.c'):
        # The int VLA for league_banner.png alone exceeds a 1 MiB Windows
        # stack. Each entry only records whether a tile has been seen.
        mask = (r'int tileMask\[outputHeight \* outputWidth\];[^\n]*\n'
                r'    memset\(tileMask, 0, outputHeight \* outputWidth \* sizeof\(int\)\);')
        allocation = r'''unsigned char *tileMask = calloc((size_t)outputHeight * outputWidth, sizeof(*tileMask));
    if (!tileMask)
        FATAL_ERROR("Failed to allocate tile mask.\n");'''
        source, count = re.subn(mask, lambda _: allocation, source)
        if count != 1 or source.count('free(cellInfo);') != 1:
            raise ValueError(f'Unexpected nitrogfx tile mask layout in {path}')
        source = source.replace('free(cellInfo);', 'free(tileMask);\n    free(cellInfo);')
    elif path.name == 'mapproc.c':
        # Match the same three ScriptEntry productions as the upstream regexes.
        source = source.replace('#include <regex.h>', '#include <ctype.h>')
        source = source[:source.index('static regex_t')] + source[source.index('static void ScanLocalScriptLabels'):]
        source = source[:source.index('        regmatch_t match')] + r'''        const char *s = line;
        while (isspace((unsigned char)*s)) s++;
        if (strncmp(s, "ScriptEntry", 11)) continue;
        s += 11;
        if (!strncmp(s, "End", 3) && !isalnum((unsigned char)s[3]) && s[3] != '_') break;
        int space = isspace((unsigned char)*s);
        while (isspace((unsigned char)*s)) s++;
        if (space && (isalpha((unsigned char)*s) || *s == '_')) {
            const char *start = s;
            while (isalnum((unsigned char)*s) || *s == '_') s++;
            char *name = String_Format("%.*s", (int)(s - start), start);
''' + source[source.index('            Buffer_Push(&sLocalScriptLabels, dp_symbol, .value = id++'):]
        source = source.replace('else if (regexec(&sScriptEntryAny, line, 0, NULL, 0) == 0)', 'else')
        source = re.sub(r'    (?:SetupScriptEntryPatterns\(\)|regfree\(&sScriptEntry\w*\));', '', source)
    else:
        return path
    output.write_text(source)
    return output


def build_tools(source, inputs, pool):
    tools = source / 'tools'
    obj = Path('tools/obj')
    obj.mkdir(parents=True, exist_ok=True)
    windows = os.name == 'nt'
    llvm = Path(os.environ['GEN4_LLVM_ROOT']) / 'bin'
    suffix = '.exe' if windows else ''
    cc, cxx = (llvm / (name + suffix) for name in ('clang', 'clang++'))
    common = ['-O1', '-DNDEBUG', '-w', '-ftrivial-auto-var-init=zero', '-I' + str(inputs / 'include')]
    if windows:
        common += ['-D_CRT_SECURE_NO_WARNINGS', '-DNOMINMAX',
                   '-I' + str(HERE.parents[1] / 'build/cmake/windows/crt')]
        if not os.environ.get('GEN4_MINGW'):
            common.append('-fms-runtime-lib=static')
    tasks, links = [], []

    def compile_sources(files, includes=(), flags=(), batch=False):
        objects = []
        for file in files:
            cpp = file.suffix == '.cpp'
            out = obj / f'{len(tasks)}-{file.stem}.o'
            args = [cxx if cpp else cc, *common, '-std=c++17' if cpp else '-std=gnu17',
                    *('-I' + str(directory) for directory in includes), *flags]
            if batch and file.name in ('main.c', 'msgenc.cpp'):
                args.append('-Dmain=convert')
            if windows and not cpp:
                args += ['-I' + str(file.parent), '-include', HERE / 'windows.h.in']
                file = windows_source(file, out.with_suffix('.c'))
            tasks.append([*args, '-c', file, '-o', out])
            objects.append(out)
        return objects

    def link(name, members, *, cpp=False, png=False):
        target = Path('tools') / (name + suffix)
        target.parent.mkdir(parents=True, exist_ok=True)
        args = [cxx if cpp else cc, *members]
        if windows:
            args += ['-fuse-ld=lld', '-static' if os.environ.get('GEN4_MINGW') else '-fms-runtime-lib=static',
                     '-lshlwapi']
        if png:
            libraries = ('libpng16.lib', 'zlib.lib') if windows else ('liblibpng16.a', 'libzlib.a')
            args += [inputs / 'lib' / lib for lib in libraries]
        links.append([*args, '-o', target])

    arc = tools / 'nitroarc'
    arc_headers = arc / 'lib/include'
    narc = compile_sources([arc / 'lib/nitroarc.c'], [arc_headers])
    link('nitroarc/nitroarc', narc + compile_sources(sorted((arc / 'src').glob('*.c')), [arc_headers]))
    enums = tools / 'enumproc'
    expr = compile_sources([enums / 'libenum.c', enums / 'libexpr.c'])
    link('enumproc/enumproc', expr + compile_sources([enums / 'enumproc.c']))
    data = tools / 'dataproc'
    headers = data / 'lib/include'
    json = compile_sources([inputs / 'src/yyjson.c', data / 'lib/dataproc.c', data / 'lib/json.c'], [headers])
    core = compile_sources(sorted((data / 'src/common').glob('*.c')),
                           [data / 'src', headers, arc_headers, enums, tools / 'nitrobtx/include'],
                           ['-DREPO_INCLUDE="../platinum-source/include"', '-DREPO_BUILD="."',
                            '-DTEMPLATES_DIR="../platinum-source/tools/dataproc/data"'])
    buildgen = compile_sources([data / 'src/buildgen/buildgen.c'], [data / 'src'])
    for entry in [*sorted((data / 'src').glob('*proc.c')), *sorted((data / 'src/maps').glob('*.c'))]:
        includes = [source / 'include', source / 'asm', '.', source, data / 'src', headers, 'generated']
        driver = compile_sources([entry], includes)
        name = entry.stem
        if name == 'generator':
            name = 'mapgen'
            driver += buildgen
        link('dataproc/' + name, driver + core + json + narc + expr)

    batch = compile_sources([HERE / 'batch.c'])
    shutil.copyfile(HERE / 'batch.c', obj / 'batch.cpp')
    cpp_batch = compile_sources([obj / 'batch.cpp'])
    for name in sorted(BATCH):
        root = tools / name
        cpp = name == 'msgenc'
        files = sorted(root.rglob('*.cpp' if cpp else '*.c'))
        includes = [headers] if cpp else [root / 'include']
        objects = compile_sources(files, includes, batch=True)
        link(name + '/' + name, objects + (cpp_batch + json if cpp else batch),
             cpp=cpp, png=name in ('nitrobtx', 'nitrogfx'))

    def run(command):
        subprocess.run(command, check=True)
    list(pool.map(run, tasks))
    list(pool.map(run, links))
