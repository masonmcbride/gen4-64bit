"""Regression tests for script conversion and portable dependency files."""
import argparse
import importlib.util
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest
import contextlib
import io
import sys
import textwrap
from unittest.mock import patch

# Match the module search path used when executing the production runner.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'cmake'))
import profile_build as proofs

spec = importlib.util.spec_from_file_location(
    "converter", Path(__file__).resolve().parents[1] / "cmake/assets/asset_manifest.py"
)
converter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(converter)

runner_spec = importlib.util.spec_from_file_location(
    'build_progress', Path(__file__).resolve().parents[1] / 'cmake/profile_build.py')
progress = importlib.util.module_from_spec(runner_spec)
runner_spec.loader.exec_module(progress)
trace_spec = importlib.util.spec_from_file_location(
    'build_trace', Path(__file__).resolve().parents[1] / 'cmake/trace_build.py')
trace = importlib.util.module_from_spec(trace_spec)
trace_spec.loader.exec_module(trace)


class StartupMeasurement(unittest.TestCase):
    def setUp(self):
        spec=importlib.util.spec_from_file_location('measure_startup',Path(__file__).resolve().parents[1]/'tools/measure_startup.py')
        self.measure=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.measure)

    def test_actual_presentation_time_and_isolated_runtime_writes(self):
        with tempfile.TemporaryDirectory(dir=DepfilePaths.work) as directory:
            root=Path(directory);report=root/'reports';report.mkdir()
            runtime={key:root/name for key,name in (('save','test.sav'),('firmware','firmware.bin'),('cartridge','test.nds'))}
            for path in runtime.values():path.write_bytes(b'original')
            launcher=root/'run_cmd'
            launcher.write_text('#!'+sys.executable+'\n'+textwrap.dedent('''\
                import os,time
                from pathlib import Path
                Path(os.environ['HEARTGOLD_SAVE']).write_bytes(b'test writes only to its copy')
                print('HG_STARTUP stage=main ns='+str(time.clock_gettime_ns(time.CLOCK_MONOTONIC)),flush=True)
                presented=time.perf_counter_ns()
                time.sleep(0.04)
                print('HG_STARTUP stage=first_present ns='+str(time.clock_gettime_ns(time.CLOCK_MONOTONIC))+' presented_ns='+str(presented),flush=True)
                time.sleep(10)
            '''));launcher.chmod(0o700)
            with patch.object(self.measure,'ROOT',root):
                result=self.measure.trial(report,'test',1,runtime,None)
            self.assertGreaterEqual(result['first_present_ms'],0)
            self.assertGreater(result['stages_ms']['first_present']-result['first_present_ms'],30)
            self.assertFalse(result['timed_out'])
            self.assertTrue(all(path.read_bytes()==b'original' for path in runtime.values()))

    def test_clean_retains_runtime_inputs_and_records_without_archiving_binaries(self):
        with tempfile.TemporaryDirectory(dir=DepfilePaths.work) as directory:
            root=Path(directory);build=root/'build/game';build.mkdir(parents=True)
            report=root/'reports';report.mkdir()
            (build/'logs').mkdir();(build/'logs/cold-build.log').write_text('retained')
            (build/'test.sav').write_bytes(b'save');(build/'heartgold').write_bytes(b'disposable executable')
            with patch.object(self.measure,'ROOT',root),patch.object(self.measure,'BUILD',build):
                self.measure.clean(report,'test')
            self.assertFalse(build.exists())
            self.assertEqual((root/'local-runtime/preserved-before-clean/test.sav').read_bytes(),b'save')
            self.assertEqual((report/'test-previous-build-records/logs/cold-build.log').read_text(),'retained')
            self.assertFalse(list(report.rglob('heartgold')))


class FixtureCompilation(unittest.TestCase):
    def test_first_preparation_is_reusable_when_ir_output_now_exists(self):
        from fixture_state import workspace, run
        compiler=subprocess.check_output(['xcrun','--find','clang'],text=True).strip()
        with tempfile.TemporaryDirectory(dir=DepfilePaths.work) as directory:
            root=Path(directory);work=root/'work';work.mkdir()
            source=work/'provider.c';source.write_text('int value(void){return 7;}\n')
            output=work/'provider.ll'
            command=[compiler,'-S','-emit-llvm',str(source),'-o',str(output)]
            with workspace(root,self,work=work):
                with patch.dict(os.environ,HEARTGOLD_TEST_STATE='prepare'):
                    first=run(command,capture_output=True,text=True,check=True)
                self.assertFalse(first.cache_hit)
                with patch.dict(os.environ,HEARTGOLD_TEST_STATE='consume'):
                    second=run(command,capture_output=True,text=True,check=True)
                    self.assertTrue(second.cache_hit)
                    source.write_text('int value(void){return 8;}\n')
                    with self.assertRaisesRegex(RuntimeError,'missing or stale'):
                        run(command,capture_output=True,text=True,check=True)


class TestEvidence(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory(dir=DepfilePaths.work)
        self.addCleanup(self.temporary.cleanup)
        self.root=Path(self.temporary.name).resolve()
        self.build=self.root/'build/game';self.build.mkdir(parents=True)
        self.source=self.root/'source.cpp';self.source.write_text('old')
        self.artifact=self.build/'active.o';self.artifact.write_bytes(b'object')
        for attribute,value in [('test_proofs_ROOT',self.root),('test_proofs_SOURCES',('source.cpp',))]:
            patched=patch.object(proofs,attribute,value);patched.start();self.addCleanup(patched.stop)
        patched=patch.object(proofs,'test_proofs_context',return_value=dict(tests=1,toolchain='first'))
        self.context=patched.start();self.addCleanup(patched.stop)
        patched=patch.dict(os.environ,{'HEARTGOLD_FULL_TESTS':'0'})
        patched.start();self.addCleanup(patched.stop)

    def record(self):
        self.assertTrue(proofs.test_proofs_perform(self.build,False))

    def test_fresh_record_reuses_file_digests_after_context_changes(self):
        self.record();self.context.return_value=dict(tests=1,toolchain='changed')
        self.assertFalse(proofs.test_proofs_perform(self.build,True))
        with patch.object(proofs,'test_proofs_file_hash',side_effect=AssertionError('unchanged file rehashed')):
            self.record()
            self.assertTrue(proofs.test_proofs_perform(self.build,True))

    def test_changed_bytes_invalidate_even_with_preserved_size_and_mtime(self):
        self.record();before=self.source.stat()
        self.source.write_text('new');os.utime(self.source,ns=(before.st_atime_ns,before.st_mtime_ns))
        self.assertFalse(proofs.test_proofs_perform(self.build,True))
        self.record();self.assertTrue(proofs.test_proofs_perform(self.build,True))

    def test_active_artifact_changes_and_inventory_changes_invalidate(self):
        self.record();self.artifact.write_bytes(b'changed')
        self.assertFalse(proofs.test_proofs_perform(self.build,True));self.record()
        extra=self.build/'new-input.bin';extra.write_bytes(b'new')
        self.assertFalse(proofs.test_proofs_perform(self.build,True));self.record()
        extra.unlink();self.assertFalse(proofs.test_proofs_perform(self.build,True))

    def test_archived_provider_generations_do_not_invalidate_active_inputs(self):
        archive=self.build/'provider-closure170.previous-test';archive.mkdir()
        (archive/'old.o').write_bytes(b'old');self.record()
        (archive/'old.o').write_bytes(b'changed')
        self.assertTrue(proofs.test_proofs_perform(self.build,True))
        active=self.build/'provider-closure170';active.mkdir();(active/'current.o').write_bytes(b'active')
        self.assertFalse(proofs.test_proofs_perform(self.build,True))

    def test_failed_receipt_and_explicit_full_testing_cannot_reuse_success(self):
        import json
        self.record();path=proofs.test_proofs_receipt_path(self.build);receipt=json.loads(path.read_text())
        receipt['full_suite_passed']=False;path.write_text(json.dumps(receipt))
        self.assertFalse(proofs.test_proofs_perform(self.build,True))
        self.record()
        with patch.dict(os.environ,{'HEARTGOLD_FULL_TESTS':'1'}):
            self.assertFalse(proofs.test_proofs_perform(self.build,True))


class BuildTrace(unittest.TestCase):
    def test_compile_category_uses_object_target_not_include_paths(self):
        command = ['clang', '-I/tmp/heartgold_overlay_12/include', '-o',
                   'CMakeFiles/heartgold_main.dir/main.c.o', '-c', 'main.c']
        self.assertEqual(trace.group('compile', command), 'Native game object compilation')
        command[3] = 'CMakeFiles/heartgold_overlay_12.dir/main.c.o'
        self.assertEqual(trace.group('compile', command), 'Native overlay object compilation')

    def test_overlaps_partition_wall_time_without_double_counting(self):
        rows = [dict(start=1, end=5, group='A'), dict(start=3, end=7, group='B'),
                dict(start=4, end=6, group='C')]
        result = trace.distribution(rows, 0, 10)
        self.assertEqual(sum(result.values()), 10)
        self.assertEqual(result['A'], 2)
        self.assertEqual(result['A + B'], 1)
        self.assertEqual(result['A + B + C'], 1)
        self.assertEqual(result['B + C'], 1)
        self.assertEqual(result['B'], 1)
        self.assertEqual(sum(v for k, v in result.items() if k.startswith('Make ')), 4)

    def test_real_make_rules_preserve_compile_database_and_exit_status(self):
        import json
        import time
        with tempfile.TemporaryDirectory(dir=DepfilePaths.work, prefix='rule trace ') as name:
            source = Path(name)
            build = source / 'binary'
            records = source / 'records'
            driver = Path(trace.__file__).resolve()
            (source / 'main.c').write_text('int main(void){return 0;}\n')
            (source / 'CMakeLists.txt').write_text('''cmake_minimum_required(VERSION 3.24)
project(Trace C)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
set(trace_prefix [==["'''+sys.executable+'" -B "'+str(driver)+'''"]==])
foreach(kind COMPILE LINK CUSTOM)
 string(TOLOWER "${kind}" lower)
 set_property(GLOBAL PROPERTY RULE_LAUNCH_${kind} "${trace_prefix} ${lower}")
endforeach()
add_custom_command(OUTPUT "${CMAKE_BINARY_DIR}/marker"
 COMMAND "${CMAKE_COMMAND}" -E touch "${CMAKE_BINARY_DIR}/marker")
add_custom_target(generate_marker ALL DEPENDS "${CMAKE_BINARY_DIR}/marker")
add_executable(check main.c)
''')
            def run(command, **kwargs):
                result = subprocess.run(list(map(str, command)), capture_output=True, text=True, **kwargs)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            run(['cmake', '-S', source, '-B', build, '-G', 'Unix Makefiles'])
            commands = json.loads((build / 'compile_commands.json').read_text())
            self.assertNotIn(str(driver), commands[0]['command'])
            start = time.monotonic()
            env = dict(os.environ, HEARTGOLD_COMMAND_TRACE=str(records))
            run(['cmake', '--build', build, '-j2'], env=env)
            end = time.monotonic()
            run([build / 'check'])
            report = trace.report(records, start, end)
            self.assertEqual(report['commands'], 3)
            self.assertAlmostEqual(sum(report['wall_partition'].values()), end-start)
            result = subprocess.run([sys.executable, str(driver), 'custom', sys.executable,
                '-c', 'raise SystemExit(7)'], env=env)
            self.assertEqual(result.returncode, 7)


class BuildProgress(unittest.TestCase):
    def test_audio_renderer_environment_selects_build_and_rejects_typos(self):
        with tempfile.TemporaryDirectory(dir=DepfilePaths.work) as directory:
            build = Path(directory)
            for mode in ('original', 'enhanced'):
                with patch.dict(os.environ, {'HEARTGOLD_AUDIO_RENDERER': mode}):
                    command = progress.configuration_command(build, build, '/cc', '/cxx', sys.executable, False)
                    self.assertIn('-DHEARTGOLD_AUDIO_RENDERER=' + mode, command)
            with patch.dict(os.environ, {'HEARTGOLD_AUDIO_RENDERER': 'typo'}):
                with self.assertRaisesRegex(ValueError, 'original or enhanced'):
                    progress.configuration_command(build, build, '/cc', '/cxx', sys.executable, False)

    def test_configuration_uses_cmake_dependencies_and_glob_checks(self):
        with tempfile.TemporaryDirectory(dir=DepfilePaths.work, prefix='configure check ') as name:
            source=Path(name);build=source/'binary'
            (source/'settings.cmake').write_text('# initial\n')
            (source/'CMakeLists.txt').write_text('''cmake_minimum_required(VERSION 3.24)
project(Regeneration NONE)
include("${CMAKE_SOURCE_DIR}/settings.cmake")
file(GLOB inputs CONFIGURE_DEPENDS "${CMAKE_SOURCE_DIR}/*.input")
file(APPEND "${CMAKE_BINARY_DIR}/visits" "configured\\n")
''')
            def run(command):
                result=subprocess.run(command,capture_output=True,text=True)
                self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            def command(tracing=False):
                return progress.configuration_command(source,build,'/cc','/cxx',sys.executable,tracing)
            run(command())
            check=command()
            self.assertEqual(check[-1],'build.ninja')
            visits=build/'visits'
            before=visits.read_text();run(check);self.assertEqual(visits.read_text(),before)
            def older_configuration():
                path=build/'build.ninja';state=path.stat()
                os.utime(path,ns=(state.st_atime_ns,state.st_mtime_ns-2_000_000_000))
            older_configuration();(source/'settings.cmake').write_text('# changed\n')
            run(check);self.assertEqual(visits.read_text(),before+'configured\n')
            older_configuration();(source/'new.input').write_text('new inventory\n')
            run(check);self.assertEqual(visits.read_text(),before+'configured\nconfigured\n')
            self.assertIn('-DHEARTGOLD_TRACE_BUILD=ON',command(True))

    def test_production_cmake_rejects_partial_or_unverified_game_graphs(self):
        root = Path(__file__).resolve().parents[1]
        cc = subprocess.check_output(['xcrun', '--find', 'clang'], text=True).strip()
        cxx = subprocess.check_output(['xcrun', '--find', 'clang++'], text=True).strip()
        cases = [('Unix Makefiles', [], 'production game requires Ninja'),
                 ('Ninja', ['-DHEARTGOLD_NATIVE_OVERLAYS=OFF'],
                  'requires the complete native image graph')]
        for generator, options, diagnostic in cases:
            with self.subTest(generator=generator), tempfile.TemporaryDirectory(dir=DepfilePaths.work) as directory:
                result = subprocess.run(['cmake', '-S', str(root), '-B', directory,
                    '-G', generator, '-DCMAKE_C_COMPILER=' + cc,
                    '-DCMAKE_CXX_COMPILER=' + cxx, '-DHEARTGOLD_BUILD_GAME=ON', *options],
                    capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(diagnostic, result.stdout + result.stderr)

    def test_entrypoint_configures_production_for_fresh_and_older_caches(self):
        for cached in (False, True):
            with self.subTest(cached=cached), tempfile.TemporaryDirectory(dir=DepfilePaths.work) as directory:
                build = Path(directory) / 'build/game'
                build.mkdir(parents=True)
                if cached:
                    (build / 'CMakeCache.txt').write_text('HEARTGOLD_GUEST32_LLVM_DIR:PATH=\n')
                with patch.object(progress, '__file__', str(Path(directory)/'cmake/profile_build.py')), patch.object(progress, 'Runner') as runner, patch.object(sys, 'argv',
                        ['profile_build.py', '--build', str(build), '--compiler', '/cc', '--cxx', '/cxx']):
                    runner.return_value.run.side_effect = RuntimeError('configure reached')
                    with self.assertRaisesRegex(RuntimeError, 'configure reached'):
                        progress.main()
                    command = runner.return_value.run.call_args.args[1]
                    self.assertIn('-DHEARTGOLD_BUILD_GAME=ON', command)
                    self.assertIn('-DHEARTGOLD_NATIVE_OVERLAYS=ON', command)
                    self.assertEqual(command[command.index('-G') + 1], 'Ninja')

    def test_entrypoint_rejects_alternate_build_before_creating_runner(self):
        with patch.object(progress, 'Runner') as runner, patch.object(sys, 'argv',
                ['profile_build.py', '--build', '/tmp/heartgold-alternate', '--compiler', '/cc', '--cxx', '/cxx']), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                progress.main()
            self.assertEqual(error.exception.code, 2)
            runner.assert_not_called()

    def test_pipe_failure_keeps_stderr_status_and_full_log(self):
        with tempfile.TemporaryDirectory(dir=DepfilePaths.work) as directory:
            runner = progress.Runner(directory)
            output, errors = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                with self.assertRaises(SystemExit) as failed:
                    runner.run('Failure', [sys.executable, '-c',
                        'import sys; print("diagnostic", file=sys.stderr); sys.exit(7)'])
            self.assertEqual(failed.exception.code, 7)
            self.assertIn('diagnostic', errors.getvalue())
            self.assertIn('diagnostic', (runner.logs/'failure.log').read_text())
            self.assertNotIn('\x1b', output.getvalue())
            self.assertNotIn('\r', output.getvalue())

    def test_large_combined_output_does_not_deadlock(self):
        with tempfile.TemporaryDirectory(dir=DepfilePaths.work) as directory:
            runner = progress.Runner(directory)
            with contextlib.redirect_stdout(io.StringIO()):
                runner.run('Pipes', [sys.executable, '-c',
                    'import sys; sys.stdout.write("x"*100000); sys.stderr.write("y"*100000)'])
            self.assertEqual((runner.logs/'pipes.log').stat().st_size, 200000)

    def test_make_progress_and_expensive_activity_are_visible_in_pipes(self):
        with tempfile.TemporaryDirectory(dir=DepfilePaths.work) as directory:
            runner = progress.Runner(directory)
            output = io.StringIO()
            lines = ['[ 32%] Building C object main.o',
                     '[ 79%] Generating provider-closure170/complete.stamp',
                     'described 100 / 836',
                     '[100%] Built target heartgold_guest32_provider_closure',
                     '[100%] Linking CXX executable heartgold']
            with contextlib.redirect_stdout(output):
                runner.run('Native build', [sys.executable, '-c',
                    'print(' + repr('\n'.join(lines)) + ')'])
            text = output.getvalue()
            self.assertIn('graph 32%', text)
            self.assertIn('CPU-heavy: provider pipeline', text)
            self.assertNotIn('observed ', text)
            self.assertIn('described 100 / 836', text)
            self.assertIn('Executable linkage', text)
            self.assertNotIn('\x1b', text)

    def test_measured_components_exclude_previous_build_profiles(self):
        import json
        with tempfile.TemporaryDirectory(dir=DepfilePaths.work) as directory:
            build = Path(directory)
            assets = build/'asset-plans'; assets.mkdir()
            stale = assets/'messages-profile.json'
            stale.write_text(json.dumps(dict(seconds=12, jobs=829, executed=829)))
            cutoff = stale.stat().st_mtime_ns+1
            os.utime(stale, ns=(cutoff-100, cutoff-100))
            fresh = assets/'graphics-profile.json'
            fresh.write_text(json.dumps(dict(seconds=.7, jobs=3282, executed=0)))
            os.utime(fresh, ns=(cutoff+100, cutoff+100))
            values = progress.native_component_timings(build, cutoff)
            self.assertNotIn('Text encoding', values)
            self.assertEqual(values['Graphics/resource staging'], dict(seconds=.7, executed=0, jobs=3282))

    def test_terminal_bar_uses_make_percent(self):
        with tempfile.TemporaryDirectory(dir=DepfilePaths.work) as directory:
            runner = progress.Runner(directory)
            runner.tty = True
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                runner.run('Native build', [sys.executable, '-c',
                    'import time; print("[ 37%] Building C object main.o", flush=True); time.sleep(0.2)'])
            self.assertIn('37%', output.getvalue())
            self.assertIn('stage ', output.getvalue())
            self.assertNotIn('step ', output.getvalue())

    def test_compact_terminal_keeps_recent_filenames_and_complete_log(self):
        with tempfile.TemporaryDirectory(dir=DepfilePaths.work) as directory:
            runner = progress.Runner(directory)
            runner.tty = True
            output = io.StringIO()
            lines = '\n'.join('[ 37%] Building C object CMakeFiles/game.dir/src/'+name+'.c.o'
                              for name in ['old', 'battle', 'party', 'pokedex'])
            with contextlib.redirect_stdout(output):
                runner.run('Native build', [sys.executable, '-c',
                    'import time; print('+repr(lines)+', flush=True); time.sleep(0.2)'])
            for name in ['battle.c', 'party.c', 'pokedex.c']:
                self.assertIn(name, output.getvalue())
            self.assertIn('\x1b[3A', output.getvalue())
            self.assertIn('old.c.o', (runner.logs/'native-build.log').read_text())


class InitializerConversion(unittest.TestCase):
    def test_battle_equ_constants_preserve_values(self):
        self.assertEqual(converter.build_heartgold_script_normalize_initializers('    .equ FALSE 0\n    .equ TRUE 1\n'),
                         '    .equ FALSE, 0\n    .equ TRUE, 1\n')
        self.assertEqual(converter.build_heartgold_script_normalize_initializers('.equ TRUE, 1\n'), '.equ TRUE, 1\n')

    def test_tabs_and_lowercase_n_in_argument(self):
        self.assertEqual(
            converter.build_heartgold_script_normalize_initializers("\tInitScriptEntry_OnResume entry, 0\n"),
            "\tInitScriptEntry_OnResume entry\n",
        )

    def test_both_macros_and_zero_script_id(self):
        self.assertEqual(
            converter.build_heartgold_script_normalize_initializers(
                "  InitScriptEntry_OnTransition 0, 0\n\n"
                "  InitScriptEntry_OnResume 17\n"
            ),
            "  InitScriptEntry_OnTransition 0\n\n  InitScriptEntry_OnResume 17\n",
        )

    def test_does_not_consume_next_line_or_other_macros(self):
        source = "OtherMacro 1, 0\nInitScriptEntry_OnResume \nnext, 0\n"
        self.assertEqual(converter.build_heartgold_script_normalize_initializers(source), source)

    def test_rejects_unverified_argument_changes(self):
        for arguments in ("entry, 1", "entry, 0, 0", ", 0", "entry, unknown"):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                converter.build_heartgold_script_normalize_initializers("InitScriptEntry_OnResume " + arguments)


class ObjectAdmission(unittest.TestCase):
    def test_real_arm_objects_preserve_acceptance_and_rejection(self):
        root = Path(__file__).resolve().parents[1]
        cache = (DepfilePaths.work / 'CMakeCache.txt').read_text()

        def tool(name):
            return next(line.split('=', 1)[1] for line in cache.splitlines()
                        if line.startswith(name + ':'))

        cases = (
            ('rodata', '.section .rodata\n.byte 1, 2, 3\n', b'\x01\x02\x03'),
            ('data', '.data\n.byte 4, 5\n', b'\x04\x05'),
            ('relocation', '.data\n.word unresolved\n', 'unresolved relocations'),
            ('code', '.text\n.word 0\n', 'unexpected executable code'),
            ('mixed', '.data\n.byte 1\n.section .rodata\n.byte 2\n', 'data sections'),
            ('empty', '.data\n', 'data sections'),
        )
        with tempfile.TemporaryDirectory(prefix='script admission ', dir=DepfilePaths.work) as directory:
            work = Path(directory)
            for name, assembly, expected in cases:
                with self.subTest(name=name):
                    source = work / (name + '.s')
                    binary = work / (name + '.bin')
                    source.write_text(assembly)
                    binary.write_bytes(b'stale output')
                    argv = [str(converter.__file__),
                            '--source', str(source), '--binary', str(binary),
                            '--work-dir', str(work), '--game', str(root / 'upstream/pokeheartgold'),
                            '--libntr', str(root / 'upstream/libntr'),
                            '--generated-files', str(DepfilePaths.work / 'generated/files'),
                            '--clang', tool('CMAKE_C_COMPILER'),
                            '--objcopy', tool('HG_ASSET_OBJCOPY'),
                            '--readelf', tool('HG_ASSET_READELF')]
                    with patch.object(sys, 'argv', argv), patch.object(converter, 'build_heartgold_script_run', wraps=converter.build_heartgold_script_run) as calls:
                        if isinstance(expected, bytes):
                            converter.build_heartgold_script_main()
                            self.assertEqual(binary.read_bytes(), expected)
                            self.assertIn(converter.build_heartgold_script_depfile_escape(source),
                                          (work / (name + '.d')).read_text())
                        else:
                            with self.assertRaisesRegex(ValueError, expected):
                                converter.build_heartgold_script_main()
                            self.assertFalse(binary.exists())
                        inspections = [c for c in calls.call_args_list
                                       if c.args[0][0] == tool('HG_ASSET_READELF')]
                        self.assertEqual(len(inspections), 1)


class DepfilePaths(unittest.TestCase):
    def test_make_tracks_paths_with_spaces_and_special_characters(self):
        with tempfile.TemporaryDirectory(prefix="script paths ", dir=self.work) as directory:
            root = Path(directory)
            target = root / "output file.bin"
            source = root / "source $cash #map.inc"
            target.write_text("output")
            source.write_text("input")
            os.utime(source, (100, 100))
            os.utime(target, (200, 200))
            escaped_target = converter.build_heartgold_script_depfile_escape(target)
            escaped_source = converter.build_heartgold_script_depfile_escape(source)
            dep = root / "generated.d"
            dep.write_text(f"{escaped_target}: {escaped_source}\n")
            makefile = root / "Makefile"
            makefile.write_text(
                f"include {converter.build_heartgold_script_depfile_escape(dep)}\n"
                f"{escaped_target}:\n\t@echo REBUILT\n"
            )
            command = ["make", "--no-print-directory", "-f", str(makefile), "-n", str(target)]
            unchanged = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(unchanged.returncode, 0, unchanged.stderr)
            self.assertNotIn("REBUILT", unchanged.stdout)
            os.utime(source, (300, 300))
            changed = subprocess.run(command, text=True, capture_output=True)
            self.assertEqual(changed.returncode, 0, changed.stderr)
            self.assertIn("REBUILT", changed.stdout)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", type=Path, required=True)
    arguments, remaining = parser.parse_known_args()
    DepfilePaths.work = arguments.work.resolve()
    unittest.main(argv=[__file__, *remaining])
