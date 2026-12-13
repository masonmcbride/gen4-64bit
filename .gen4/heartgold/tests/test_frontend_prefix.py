"""Real Clang parity and invalidation for session-local target header prefixes."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'compiler/guest32'))
from image import incremental_source_compiler_PrefixSession as PrefixSession, incremental_source_compiler_guarded_header as guarded_header


class PrefixTests(unittest.TestCase):
    def test_only_complete_guards_allow_repeated_source_includes(self):
        valid = '#ifndef H\n#define H\n#if VALUE\nint x;\n#endif\n#endif\n'
        self.assertTrue(guarded_header(valid))
        self.assertFalse(guarded_header(valid+'int outside;\n'))
        self.assertFalse(guarded_header('#ifndef H\n#define H\n#else\nint repeated;\n#endif\n'))
        self.assertFalse(guarded_header('#ifndef H\n#define H\n#undef H\n#endif\n'))

    def temporary(self):
        context = tempfile.TemporaryDirectory(dir=BUILD, prefix='frontend prefix ')
        self.addCleanup(context.cleanup)
        return Path(context.name)

    def emit(self, flags, source, output, directory):
        command = [*flags, '-Xclang', '-disable-O0-optnone', '-Xclang', '-disable-llvm-passes',
                   '-emit-llvm', '-c', str(source), '-o', str(output)]
        result = subprocess.run(command, cwd=directory, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        return output.read_bytes()

    def test_exact_ir_for_both_target_layouts_and_full_debug(self):
        work = self.temporary()
        header = work/'types.h'
        header.write_text('#ifndef PREFIX_TYPES_H\n#define PREFIX_TYPES_H\n'
                          'typedef __UINTPTR_TYPE__ Word;\n'
                          'typedef struct { void *pointer; Word value; int count; } Record;\n'
                          '#endif\n')
        source = work/'source.c'
        source.write_text('#include "types.h"\n'
                          'const char *file = __FILE__, *base = __BASE_FILE__;\n'
                          'Word evaluate(Record value, ...) {\n'
                          ' __builtin_va_list args; __builtin_va_start(args, value);\n'
                          ' Word extra=__builtin_va_arg(args,Word); __builtin_va_end(args);\n'
                          ' return value.value+(Word)value.pointer+extra+sizeof(value);\n}\n')
        apple = subprocess.check_output(['xcrun', '--find', 'clang'], text=True).strip()
        for name, compiler, target in [('native', apple, []),
                                       ('guest', CLANG, ['-target', 'armv5-apple-darwin', '-ffreestanding'])]:
            with self.subTest(target=name):
                flags = [str(compiler), *target, '-O2', '-g', '-I'+str(work)]
                expected = self.emit(flags, source, work/'direct.bc', work)
                session = PrefixSession(work/name, [(flags, source, work)], minimum_uses=1)
                actual, inputs = session.apply(flags, source, work)
                self.assertIn('-include-pch', actual)
                self.assertIn(str(header), inputs)
                self.assertEqual(self.emit(actual, source, work/'prefix.bc', work), expected)
                session.verify()

    def test_source_macros_before_include_are_not_hoisted(self):
        work = self.temporary()
        header = work/'types.h'
        header.write_text('#ifndef PREFIX_H\n#define PREFIX_H\n#ifndef VALUE\n#define VALUE 3\n#endif\n#endif\n')
        source = work/'source.c'
        source.write_text('#define VALUE 9\n#include "types.h"\nint value(void){return VALUE;}\n')
        flags = [str(CLANG), '-I'+str(work)]
        session = PrefixSession(work/'prefix', [(flags, source, work)], minimum_uses=1)
        actual, inputs = session.apply(flags, source, work)
        self.assertEqual(actual, flags)
        self.assertEqual(inputs, ())

    def test_header_context_builtins_use_the_original_frontend(self):
        work = self.temporary()
        header = work/'types.h'
        header.write_text('#ifndef PREFIX_H\n#define PREFIX_H\nstatic const char *name=__BASE_FILE__;\n#endif\n')
        source = work/'source.c'
        source.write_text('#include "types.h"\nconst char *value(void){return name;}\n')
        flags = [str(CLANG), '-I'+str(work)]
        session = PrefixSession(work/'prefix', [(flags, source, work)], minimum_uses=1)
        actual, inputs = session.apply(flags, source, work)
        self.assertEqual(actual, flags)
        self.assertEqual(inputs, ())
        self.assertEqual(session.events[0]['fallback'], 'context_dependent_prefix')

    def test_source_preamble_edit_cannot_authorize_a_stale_prefix(self):
        work = self.temporary()
        header, source = work/'types.h', work/'source.c'
        header.write_text('#ifndef PREFIX_H\n#define PREFIX_H\n'
                          '#ifndef VALUE\n#define VALUE 3\n#endif\n#endif\n')
        source.write_text('#include "types.h"\nint value(void){return VALUE;}\n')
        flags = [str(CLANG), '-I'+str(work)]
        session = PrefixSession(work/'prefix', [(flags, source, work)], minimum_uses=1)
        source.write_text('#define VALUE 9\n#include "types.h"\nint value(void){return VALUE;}\n')
        session.apply(flags, source, work)
        with self.assertRaisesRegex(ValueError, 'changed'):
            session.verify()

    def test_effective_vfs_headers_refresh_without_generated_dependency_edges(self):
        work = self.temporary()
        source, header, private = work/'source.c', work/'types.h', work/'effective.h'
        source.write_text('#include "types.h"\nint number(void){return VALUE;}\n')
        header.write_text('#error original header must be hidden\n')
        def write_header(value):
            private.write_text('#ifndef PREFIX_H\n#define PREFIX_H\n#define VALUE '+str(value)+'\n#endif\n')
        write_header(3)
        overlay = work/'frontend.json'
        overlay.write_text(json.dumps(dict(version=0, roots=[dict(type='file', name=str(header),
            **{'external-contents':str(private), 'use-external-name':False})])))
        flags = [str(CLANG), '-I'+str(work), '-ivfsoverlay', str(overlay)]
        virtual = {str(header):str(private)}
        output, dep = work/'source.bc', work/'source.d'
        def compile():
            session = PrefixSession(work/'prefix', [(flags, source, work)],
                                    virtual_files=virtual, minimum_uses=1)
            actual, inputs = session.apply(flags, source, work)
            self.assertIn('-include-pch', actual)
            command = [*actual, '-c', '-emit-llvm', str(source), '-o', str(output), '-MD', '-MF', str(dep)]
            # run() follows the caller's cwd, matching production discovery.
            previous = Path.cwd()
            try:
                os.chdir(work)
                result = session.run(command, [output], inputs=[source], depfile=dep,
                                     prefix_inputs=inputs, virtual_files=virtual)
            finally:
                os.chdir(previous)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn(str(session.root), dep.read_text())
            evidence = json.loads(output.with_name(output.name+'.receipt.json').read_text())
            self.assertIn(str(private), evidence['inputs'])
            self.assertNotIn(str(header), evidence['inputs'])
            session.verify()
            return result
        first = compile()
        self.assertFalse(first.cache_hit)
        old = output.read_bytes()
        self.assertTrue(compile().cache_hit)
        write_header(7)
        self.assertFalse(compile().cache_hit)
        self.assertNotEqual(old, output.read_bytes())
        pch = next((work/'prefix').glob('*/prefix.pch'))
        pch.write_bytes(b'corrupt private AST')
        self.assertTrue(compile().cache_hit)
        shim = next((work/'prefix').glob('*/prefix.h'))
        shim.write_text('#undef VALUE\n#define VALUE 12345\n')
        # A fresh session regenerates its scaffolding before trusting the PCH.
        output.unlink()
        self.assertFalse(compile().cache_hit)
        clean = work/'reference.bc'
        reference = subprocess.run([*flags,'-c','-emit-llvm',str(source),'-o',str(clean)],
                                   capture_output=True,text=True)
        self.assertEqual(reference.returncode,0,reference.stderr)
        self.assertEqual(output.read_bytes(),clean.read_bytes())

    def test_new_optional_prefix_dependency_invalidates_existing_ir(self):
        work = self.temporary()
        source, header = work/'source.c', work/'types.h'
        header.write_text('#ifndef PREFIX_H\n#define PREFIX_H\n'
                          '#if __has_include("optional.h")\n#include "optional.h"\n'
                          '#else\n#define VALUE 3\n#endif\n#endif\n')
        source.write_text('#include "types.h"\nint number(void){return VALUE;}\n')
        flags = [str(CLANG), '-I'+str(work)]
        output, dep = work/'source.bc', work/'source.d'
        def compile():
            session = PrefixSession(work/'prefix', [(flags, source, work)], minimum_uses=1)
            actual, inputs = session.apply(flags, source, work)
            result = session.run([*actual, '-c', '-emit-llvm', str(source), '-o', str(output),
                                  '-MD', '-MF', str(dep)], [output], inputs=[source],
                                 depfile=dep, prefix_inputs=inputs)
            self.assertEqual(result.returncode, 0, result.stderr)
            session.verify()
            return result
        self.assertFalse(compile().cache_hit)
        original = output.read_bytes()
        self.assertTrue(compile().cache_hit)
        (work/'optional.h').write_text('#define VALUE 7\n')
        self.assertFalse(compile().cache_hit)
        self.assertNotEqual(original, output.read_bytes())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--build', type=Path, required=True)
    parser.add_argument('--clang', type=Path, required=True)
    arguments, remaining = parser.parse_known_args()
    BUILD, CLANG = arguments.build.resolve(), arguments.clang.resolve()
    unittest.main(argv=[sys.argv[0], *remaining])
