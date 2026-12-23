"""Run the current native checks and summarize CTest's JUnit results."""
import argparse
import gzip
import hashlib
import json
import re
import struct
import shlex
from struct import iter_unpack, unpack_from
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import tempfile
import unittest
from unittest.mock import patch

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "gen4/build"))
import build as project
import dependencies
import windows_llvm


if not __debug__:
    raise RuntimeError("Python assertions are disabled. Run checks without -O or PYTHONOPTIMIZE.")


class CommandLog:
    """Capture each probe and require its declared exit status, including deliberate traps."""

    def __init__(self, timeout=None):
        self.commands = []
        self.timeout = timeout

    def modes(self, probe, variants):
        """Run disjoint outputs in pairs, keeping evidence in declaration order."""
        jobs = int(os.environ.get("CTEST_PARALLEL_LEVEL") or 0) or os.cpu_count() or 1
        if jobs < 8:
            return [probe(self, *mode) for mode in variants]
        cases = [(CommandLog(self.timeout), *mode) for mode in variants]
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                return list(pool.map(lambda case: probe(*case), cases))
        finally:
            for child, *_ in cases:
                self.commands.extend(child.commands)

    def __call__(self, command, *, expected=0, stream=None):
        argv = list(map(str, command))
        started = time.perf_counter()
        result = subprocess.run(argv, capture_output=True, text=True, timeout=self.timeout)
        self.commands.append(dict(command=argv, returncode=result.returncode,
                                  seconds=time.perf_counter() - started, stdout=result.stdout, stderr=result.stderr))
        output = result.stdout + result.stderr
        accepted = expected if isinstance(expected, tuple) else (expected,)
        if result.returncode not in accepted:
            raise AssertionError(f"{shlex.join(argv)}\nExpected status {expected}, got {result.returncode}\n{output}")
        return getattr(result, stream) if stream else output

    def save(self, path):
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(json.dumps(self.commands, indent=2) + "\n")


@dataclass(frozen=True)
class Check:
    name: str
    seconds: float
    status: str
    output: str = ""
    area: str = ""


def summarize(title, checks, elapsed, log, report=None):
    counts = Counter(check.status for check in checks)
    print(f"{title}  {counts['passed']} passed · {counts['failed']} failed · "
          f"{counts['skipped']} skipped  ({elapsed:.2f}s)")
    areas = {}
    for check in checks:
        if check.area:
            areas.setdefault(check.area, Counter())[check.status] += 1
    if areas:
        print("  " + " · ".join(f"{name} {tally['passed']}/{tally.total()}"
                                 for name, tally in sorted(areas.items())))
    for check in checks:
        if check.status != "passed":
            print(f"  {check.status.upper()}  {check.name} ({check.seconds:.2f}s)")
            if check.output:
                print(check.output.rstrip())
    slow = sorted((check for check in checks if check.seconds >= 0.5),
                  key=lambda check: check.seconds, reverse=True)[:3]
    if slow:
        print("  Slowest  " + ", ".join(f"{c.name} {c.seconds:.2f}s" for c in slow))
    print(f"  Log  {log}")
    if report:
        print(f"  JUnit  {report}")
    print(flush=True)

TITLES = {"heartgold": "HeartGold", "platinum": "Platinum", "all": "Gen4"}


CARDS = ("raikou-shinsegae", "raikou-cgv")
FRAMES = [f"{i:02}.bin" for i in range(9)] + ["09-title.bin"]


ADDRESS_NAME = re.compile(r"(?:sub_|ov\d{1,3}_)[0-9A-Fa-f]{8}$")


def matching_sha1(path, expected):
    with path.open("rb") as binary:
        actual = hashlib.file_digest(binary, "sha1").hexdigest()
    if actual != expected:
        raise ValueError(f"{path}: SHA-1 {actual}, expected {expected}")
    return actual


def function_symbols(nef, readelf):
    output = subprocess.check_output([readelf, "--symbols", "--wide", nef], text=True)
    for line in output.splitlines():
        fields = line.split(maxsplit=7)
        if len(fields) == 8 and fields[3] == "FUNC" and fields[6].isdigit():
            address, size, section, name = fields[1], fields[2], fields[6], fields[7]
            if not name.startswith("$"):
                yield int(section), int(address, 16), int(size, 0), name


def code_inventory(nef, readelf):
    symbols = list(function_symbols(nef, readelf))
    by_extent = {}
    for section, address, size, name in symbols:
        if size:
            by_extent.setdefault((section, address & ~1, size), set()).add(name)
    return {
        "sized_function_symbols": sum(size > 0 for _, _, size, _ in symbols),
        "zero_size_function_symbols_excluding_mapping_symbols": sum(size == 0 for _, _, size, _ in symbols),
        "distinct_nonzero_function_extents": len(by_extent),
        "extents_with_address_style_names": sum(
            any(ADDRESS_NAME.fullmatch(name) for name in names) for names in by_extent.values()
        ),
    }


def inventory(args):
    rom = args.build / "pokeplatinum.us.nds"
    with rom.open("rb") as f:
        header = f.read(0x58)
    if len(header) != 0x58 or header[0xC:0x10] != b"CPUE" or header[0x1E] not in (0, 1):
        raise ValueError(f"{rom}: expected a US Platinum ROM header")
    revision = header[0x1E]
    expected = (args.source / f"platinum.us/rom_rev{revision}.sha1").read_text().split()[0]
    digest = matching_sha1(rom, expected)
    arm7, = args.build.glob("subprojects/*/components/ichneumon/ichneumon_sub.nef")
    fnt_offset, fnt_size, fat_offset, fat_size, overlay_offset, overlay_size = unpack_from("<6I", header, 0x40)
    with rom.open("rb") as f:
        f.seek(overlay_offset)
        overlay_table = f.read(overlay_size)
    records = list(iter_unpack("<8I", overlay_table))
    ids = [record[0] for record in records]
    if len(set(ids)) != len(ids):
        raise ValueError("ARM9 overlay table has duplicate IDs")
    inventory = {
        "rom_revision": revision,
        "rom_sha1": digest,
        "arm9": code_inventory(args.build / "main.nef", args.readelf),
        "arm7": code_inventory(arm7, args.readelf),
        "nitrofs": {"fnt_offset": fnt_offset, "fnt_bytes": fnt_size, "fat_offset": fat_offset, "fat_bytes": fat_size},
        "arm9_overlay_ids": ids,
        "arm9_overlay_flags": dict(Counter(record[-1] >> 24 for record in records)),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(inventory, indent=2) + "\n")


def charcode(args):
    from unicorn import UC_ARCH_ARM, UC_MODE_THUMB, Uc
    from unicorn.arm_const import (
        UC_ARM_REG_LR, UC_ARM_REG_PC, UC_ARM_REG_R0, UC_ARM_REG_R1,
        UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_SP, UC_CPU_ARM_946,
    )

    MAIN = 0x02000000
    WORK = 0x02400000
    RETURN = WORK + 0x1000
    REGISTER_ARGS = (UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3)



    expected = next(
        line.split()[0] for line in (args.source / "platinum.us/sbins_shared.sha1").read_text().splitlines()
        if line.endswith(" *main.sbin")
    )
    arm9 = args.build / "main.sbin"
    matching_sha1(arm9, expected)
    code = arm9.read_bytes()
    addresses = {
        name: address for _, address, size, name in function_symbols(args.build / "main.nef", args.readelf)
        if name.startswith("CharCode_") and size and MAIN <= address < MAIN + len(code)
    }

    cpu = Uc(UC_ARCH_ARM, UC_MODE_THUMB)
    cpu.ctl_set_cpu_model(UC_CPU_ARM_946)
    cpu.mem_map(MAIN, (len(code) + 0xFFF) & ~0xFFF)
    cpu.mem_write(MAIN, code)
    cpu.mem_map(WORK, 0x3000)

    def call(name, *values):
        for register, value in zip(REGISTER_ARGS, values):
            cpu.reg_write(register, value)
        cpu.reg_write(UC_ARM_REG_SP, WORK + 0x3000)
        cpu.reg_write(UC_ARM_REG_LR, RETURN | 1)
        cpu.emu_start(addresses[f"CharCode_{name}"] | 1, RETURN, count=20000)
        if cpu.reg_read(UC_ARM_REG_PC) != RETURN:
            raise RuntimeError(f"CharCode_{name} did not return")
        return cpu.reg_read(UC_ARM_REG_R0)

    def load_codes(address, count):
        return list(struct.unpack(f"<{count}H", cpu.mem_read(address, count * 2)))

    def save_codes(address, *values):
        cpu.mem_write(address, struct.pack(f"<{len(values)}H", *values))

    native = subprocess.check_output([args.native.resolve()], text=True)
    native_results = {line.split()[0]: list(map(int, line.split()[1:])) for line in native.splitlines()}
    source, result, format_arg = WORK + 0x100, WORK + 0x200, WORK + 0x300
    save_codes(source, *native_results.pop("input"))
    copy_end = call("Copy", result, source)
    arm_results = {
        "copy": [(copy_end - result) // 2, call("Length", result), call("Compare", result, source), *load_codes(result, 3)]
    }
    int_end = call("FromInt", result, 12, 2, 3)
    arm_results["digits"] = [(int_end - result) // 2, *load_codes(result, 4)]
    save_codes(format_arg, 0xFFFE, 0x0100, 2, 7, 9, 0xFFFF)
    arm_results["format"] = [
        call("IsFormatArg", format_arg), call("FormatArgType", format_arg),
        call("FormatArgParam", format_arg, 0), call("FormatArgParam", format_arg, 1),
        (call("SkipFormatArg", format_arg) - format_arg) // 2,
    ]
    if native_results != arm_results:
        raise ValueError(f"ARM9 results {arm_results} differ from native results {native_results}")
    print("Matched ARM9 and native charcode output for copying, number formatting and format arguments.")


def ds_checks():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("build", type=Path)
    parser.add_argument("--readelf", default="arm-none-eabi-readelf")
    parser.add_argument("--native", type=Path, help="Run the optional Unicorn charcode comparison")
    parser.add_argument("--output", type=Path, help="Write an image inventory")
    args = parser.parse_args(sys.argv[2:])
    if not args.output and not args.native:
        parser.error("select --output or --native")
    if args.output:
        inventory(args)
    if args.native:
        charcode(args)


class DependencyTests(unittest.TestCase):
    def setUp(self):
        scratch = ROOT / "build/tmp"
        scratch.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "workspace"
        self.root.mkdir()
        origin = Path(temporary.name) / "origin"
        origin.mkdir()
        self.git(origin, "init", "-b", "main")
        self.git(origin, "config", "user.name", "Workspace Test")
        self.git(origin, "config", "user.email", "workspace@example.invalid")
        (origin / "source.c").write_text("int first;\n")
        self.git(origin, "add", "source.c")
        self.git(origin, "commit", "-m", "Fixture source")
        self.pin = {"url": str(origin), "revision": dependencies.git(origin, "rev-parse", "HEAD")}
        self.name = "upstream/pokeplatinum"
        self.checkout = self.root / self.name
        self.lock = self.root / "sources.lock.json"
        fixture = patch.multiple(dependencies, ROOT=self.root, LOCK_FILE=self.lock)
        fixture.start()
        self.addCleanup(fixture.stop)
        self.write_lock()

    def write_lock(self):
        self.lock.write_text(json.dumps({
            "schema": 1,
            "repositories": {self.name: self.pin},
        }))

    @staticmethod
    def git(path, *args):
        subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)

    def test_rule_trace_preserves_status(self):
        directory = self.root / "rules"
        command = [sys.executable, "-c", "raise SystemExit(7)"]
        result = subprocess.run([sys.executable, "-B", ROOT / "gen4/build/trace_build.py", "compile", *command],
                                env=dict(os.environ, HEARTGOLD_COMMAND_TRACE=str(directory)))
        self.assertEqual(result.returncode, 7)
        report, = directory.glob("*.json")
        record = json.loads(report.read_text())
        self.assertEqual((record["command"], record["status"]), (command, 7))
        self.assertIn("available", record["resources"])

    def test_windows_install_copies_only_the_linked_game_and_resources(self):
        from desktop import install_windows_runtime
        games, output = self.root / "games", self.root / "build"
        games.mkdir()
        binary = output / "bin"
        binary.mkdir(parents=True)
        manifest = output / "generated/overlay-link/archives.tsv"
        manifest.parent.mkdir(parents=True)
        manifest.write_text("main\tplatinum.exe\tunused.a\n2\tplatinum-ov2.dll\n")
        for name in ("platinum.exe", "platinum-ov2.dll", "test.exe", "platinum-ov9.dll"):
            (binary / name).write_text(name)
        cartridge = output / "platinum-source-cartridge.nds"
        cartridge.write_bytes(b"resources")
        def install():
            return install_windows_runtime(games, "platinum", output, cartridge, os.environ, lambda *_: None)
        install()
        package = games / "runtime/platinum"
        self.assertEqual({p.name for p in (package / "bin").iterdir()}, {"platinum.exe", "platinum-ov2.dll"})
        self.assertEqual((package / "generated/cartridge" / cartridge.name).read_bytes(), b"resources")
        (binary / "platinum.exe").write_bytes(b"update")
        (binary / "platinum-ov2.dll").unlink()
        with self.assertRaises(FileNotFoundError):
            install()
        self.assertEqual((package / "bin/platinum.exe").read_bytes(), b"platinum.exe")
        (binary / "platinum-ov2.dll").write_bytes(b"overlay")
        install()
        self.assertEqual((package / "bin/platinum.exe").read_bytes(), b"update")
        manifest.write_text("main\tplatinum.exe\n2\t../test.exe\n")
        with self.assertRaisesRegex(ValueError, "Unexpected game image"):
            install()
        manifest.write_text("main\tplatinum.exe\n2\tlinked\tsource.lib\n")
        self.assertEqual({p.name for p in install()}, {"platinum.exe", cartridge.name})
        manifest.write_text("main\tplatinum.exe\n2\tlinked\n2\tlinked\n")
        with self.assertRaisesRegex(ValueError, "Unexpected overlay"):
            install()

    def test_windows_build_uses_only_managed_python(self):
        script = (ROOT / "build.ps1").read_text()
        self.assertIn("Get-BuildDownload $tools.windows_uv", script)
        self.assertIn("Get-FileHash -Algorithm SHA256", script)
        self.assertIn("UV_PYTHON_INSTALL_DIR", script)
        self.assertIn("UV_CACHE_DIR", script)
        self.assertNotIn("uv python dir", script)
        for key in ("TEMP", "TMP", "TMPDIR", "APPDATA", "LOCALAPPDATA"):
            self.assertIn('set "' + key + '=', (ROOT / "build.cmd").read_text())
        self.assertIn("--managed-python", script)
        self.assertIn("venv --clear --managed-python", script)
        self.assertIn("Scripts\\python.exe", script)
        self.assertIn('& $python -X utf8 -E -s -B', script)
        for file in ("build.ps1", "build.cmd", "play.cmd", "gen4/build/benchmark.ps1"):
            self.assertNotRegex((ROOT / file).read_text().lower(), r"\.zip\b|\.bundle|source_kit|--package")
        self.assertNotRegex(script.lower(), r"(?m)^\s*&?\s*(?:python|py)(?:\.exe)?\s|tools\.tar|pacman|msys|mingw")
        pins = (ROOT / "gen4/build/sources.lock.json").read_text().lower()
        self.assertNotRegex(pins, r"download.visualstudio|microsoft.windows.sdk|windows_runtime|msys|python-build-standalone")
        tools = json.loads(pins)["toolchains"]
        self.assertIn(f"/{tools['uv_version']}/", tools["windows_uv"]["url"])
        for name, wheel in zip(["cmake", "ninja"], tools["windows_wheels"], strict=True):
            self.assertIn(f"/{name}-{tools[name + '_version']}-", wheel["url"])
            self.assertTrue(wheel["url"].endswith("win_amd64.whl"))
        self.assertEqual(project.settings("windows-x86_64")["GEN4_TRIPLE"], "x86_64-pc-windows-msvc")

    def test_windows_ninja_package_paths(self):
        from importlib.metadata import PackagePath
        from pathlib import PureWindowsPath

        site = self.root / "Lib/site-packages"
        site.mkdir(parents=True)
        ninja = self.root / "Scripts/ninja.exe"
        ninja.parent.mkdir()
        ninja.touch()
        with patch("importlib.metadata.distribution") as distribution:
            package = distribution.return_value
            # Emulate Windows path handling on every test host.
            package.locate_file.side_effect = lambda p: site / PureWindowsPath(p).as_posix()
            for name in (r"..\..\Scripts\ninja.exe", "../../Scripts/ninja.exe"):
                with self.subTest(record=name):
                    package.files = [PackagePath("ninja/__init__.py"), PackagePath(name)]
                    for entry in package.files:
                        entry.dist = package
                    self.assertEqual(project.windows_ninja(), ninja.resolve())
            package.files = []
            with self.assertRaisesRegex(SystemExit, "ninja.exe"):
                project.windows_ninja()

    def test_windows_llvm_download(self):
        import io
        import zipfile
        tools = json.loads((ROOT / "gen4/build/sources.lock.json").read_text())["toolchains"]
        source = tools["windows_llvm"]
        self.assertTrue(source["url"].startswith("https://github.com/mstorsjo/llvm-mingw/releases/download/"))
        self.assertLess(sum(block["size"] for block in source["ranges"]), 81_000_000)
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as stream:
            for name in windows_llvm.BIN:
                stream.writestr("sdk/bin/" + name, name.encode())
            stream.writestr("sdk/include/c++/v1/vector", b"vector")
            skipped = stream.fp.tell()
            stream.writestr("sdk/bin/lldb.exe", b"unused")
            end = stream.fp.tell()
        data = archive.getvalue()
        pin = dict(version="23.1.7", url="https://example.invalid/sdk.zip", ranges=[], archive_sha256=hashlib.sha256(data).hexdigest())
        cache = self.root / "downloads"
        cache.mkdir()
        for start, buf in ((0, data[:skipped]), (end, data[end:])):
            block = dict(start=start, size=len(buf), sha256=hashlib.sha256(buf).hexdigest())
            pin["ranges"].append(block)
            (cache / block["sha256"]).write_bytes(buf)
        with patch("windows_llvm.subprocess.run", side_effect=AssertionError("unexpected network access")):
            installed = windows_llvm.install(pin, cache, self.root / "tools")
            self.assertEqual((installed / "bin/clang++.exe").read_bytes(), b"clang++.exe")
            self.assertEqual((installed / "include/c++/v1/vector").read_bytes(), b"vector")
            self.assertFalse((installed / "bin/lldb.exe").exists())
        broken = cache / block["sha256"]
        broken.write_bytes(bytes(len(buf)))
        with patch.dict(os.environ, SystemRoot=str(self.root)), patch("windows_llvm.subprocess.run"):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                windows_llvm.install(pin, cache, self.root / "other")
        self.assertFalse((self.root / "other/sdk").exists())

    def test_player_build_and_update(self):
        import windows_player as player
        from argparse import Namespace
        options = Namespace(jobs=2, verbose=False, clean=False)
        source = self.root / "gen4/platinum/main.c"
        source.parent.mkdir(parents=True)
        source.write_text("first")
        for file in ("build.cmd", "build.ps1"):
            (self.root / file).touch()
        profile = self.root / "profile/platinum/save"
        profile.parent.mkdir(parents=True)
        profile.write_bytes(b"saved")
        original = self.root / "build/local.txt"
        original.parent.mkdir()
        original.write_text("unrelated")
        staged = []
        def compile_game(command, cwd, env):
            staged.append(cwd)
            self.assertTrue(cwd.is_relative_to(self.root / "build"))
            (cwd / "upstream").mkdir()
            for name in player.files("platinum"):
                path = cwd / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes((cwd / "gen4/platinum/main.c").read_bytes())
            return subprocess.CompletedProcess(command, 0)
        def build():
            return player.build_games(self.root, ["platinum"], options)
        with patch("windows_player.subprocess.run", side_effect=compile_game):
            self.assertEqual(build(), 0)
            self.assertEqual(build(), 0)
            self.assertEqual(len(staged), 1)
            shared = self.root / "gen4/heartgold/compiler/native_sources.py"
            shared.parent.mkdir(parents=True)
            shared.write_text("# Both games use this compiler.")
            self.assertEqual(build(), 0)
            self.assertEqual(len(staged), 2)
            source.write_text("second")
            self.assertEqual(build(), 0)
            self.assertEqual(len(staged), 3)
            exe = self.root / "games/Platinum.exe"
            self.assertEqual(exe.read_text(), "second")
            exe.write_text("broken")
            self.assertEqual(build(), 0)
            self.assertEqual(exe.read_text(), "second")
        with patch("windows_player.subprocess.run", return_value=subprocess.CompletedProcess([], 1)):
            source.write_text("third")
            self.assertEqual(build(), 1)
        self.assertEqual(exe.read_text(), "second")
        self.assertEqual(profile.read_bytes(), b"saved")
        self.assertEqual(original.read_text(), "unrelated")
        self.assertFalse(any(path.exists() for path in staged))

    def test_installer_cleanup_preserves_modified_and_unrelated_files(self):
        cache = self.root / 'downloads'
        cache.mkdir()
        data = b'verified installer'
        pin = dict(url='https://example.invalid/tool', size=len(data), sha256=hashlib.sha256(data).hexdigest())
        lock = dict(windows_uv=pin, windows_wheels=[dict(pin, url='https://example.invalid/modified')],
                    windows_llvm=dict(ranges=[pin]))
        for name in ('tool', pin['sha256']):
            (cache / name).write_bytes(data)
        (cache / 'modified').write_bytes(b'local changes')
        (cache / 'notes').write_text('keep')
        windows_llvm.discard_installers(lock, cache)
        self.assertEqual({path.name for path in cache.iterdir()}, {'modified', 'notes'})
        self.assertEqual((cache / 'modified').read_bytes(), b'local changes')

    def test_windows_locked_game_rolls_back_update(self):
        import windows_player as player
        stage = self.root / "build/staging"
        paths = player.files("heartgold")
        for folder, data in ((self.root, b"working"), (stage, b"new")):
            for name in paths:
                target = folder / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
        receipt = self.root / "build/heartgold.json"
        receipt.write_text("original")
        replace = os.replace
        def locked(source, target):
            if source == self.root / paths[1]:
                raise PermissionError("Game running")
            replace(source, target)
        with patch("windows_player.os.replace", side_effect=locked), self.assertRaises(PermissionError):
            player.publish(self.root, stage, "heartgold", "updated")
        self.assertEqual(receipt.read_text(), "original")
        for name in paths:
            self.assertEqual((self.root / name).read_bytes(), b"working")

    def test_player_size_limit_only_evicts_verified_compiler_downloads(self):
        import windows_player as player
        cache = self.root / "build/downloads"
        cache.mkdir(parents=True)
        data = b"compiler"
        digest = hashlib.sha256(data).hexdigest()
        block = dict(size=len(data), sha256=digest)
        pin = self.root / "gen4/build/sources.lock.json"
        pin.parent.mkdir(parents=True)
        pin.write_text(json.dumps({"toolchains": {"windows_llvm": {"ranges": [block]}}}))
        work = self.root / "build/tmp/uv"
        work.mkdir(parents=True)
        (work / "uv.exe").write_bytes(b"temporary tool")
        download = cache / digest
        download.write_bytes(data)
        retained = player.size(self.root, exclude=work)
        with patch.dict(os.environ, GEN4_BUILD_WORK=str(work)), patch.object(player, "LIMIT", retained):
            player.footprint(self.root, 0, 0)
            self.assertTrue(download.exists())
            local = cache / "my-notes"
            local.write_bytes(b"keep")
            player.footprint(self.root, 0, 0)
            self.assertFalse(download.exists())
            download.write_bytes(b"modified")
            player.footprint(self.root, 0, 0)
            self.assertEqual(download.read_bytes(), b"modified")
            self.assertEqual(local.read_bytes(), b"keep")

    def test_windows_auto_fetch_and_reuse(self):
        lock = {"repositories": {self.name: self.pin}, "toolchains": {"windows": {"glslang": self.pin}},
                "platinum_subprojects": {"metang": self.pin}}
        # Use a real local Git remote and verify that subsequent builds stay offline.
        origin = Path(self.pin["url"])
        (origin / ".gitignore").write_text("subprojects/\n")
        self.git(origin, "add", ".gitignore")
        self.git(origin, "commit", "-m", "Ignore nested checkout")
        self.pin["revision"] = dependencies.git(origin, "rev-parse", "HEAD")
        self.lock.write_text(json.dumps(lock))
        compiled = []
        def build_tools():
            compiled.append(dependencies.git(self.root / "upstream/windows/glslang", "rev-parse", "HEAD"))
        dependencies.setup("platinum", windows=True, build_tools=build_tools)
        self.assertEqual(compiled, [self.pin["revision"]])
        nested = self.checkout / "subprojects/metang"
        self.assertEqual(dependencies.git(nested, "rev-parse", "HEAD"), self.pin["revision"])
        with patch.object(dependencies, "clone") as fetch:
            dependencies.setup("platinum", windows=True)
            fetch.assert_not_called()

    def test_platform_source_selection(self):
        with patch.object(dependencies, "LOCK_FILE", ROOT / "gen4/build/sources.lock.json"):
            def selected(game, windows):
                with patch.object(dependencies, "clone") as fetch, patch.object(dependencies, "validate"), patch.object(dependencies, "git"):
                    dependencies.setup(game, windows=windows)
                    return {call.args[0].relative_to(self.root).as_posix() for call in fetch.call_args_list}
            for windows, base in ((True, "upstream/windows/"), (False, "upstream/assets/")):
                shared = {"upstream/pokeheartgold", "upstream/libntr", base + "libpng", base + "zlib"}
                if windows:
                    shared.update({base + "Vulkan-Headers", base + "glslang"})
                self.assertEqual(selected("heartgold", windows), shared)
                self.assertEqual(selected("platinum", windows), shared | {
                    "upstream/pokeplatinum", base + "yyjson", "upstream/pokeplatinum/subprojects/metang"})
        for file in ("build.cmd", "build.ps1", "gen4/build/benchmark.ps1", "README.md"):
            self.assertNotRegex((ROOT / file).read_text(), r"--dependencies|--approve|LOCK_ID|--depth[ =]1")

    def test_macos_tool_archive_verification(self):
        pin = dict(url="https://example.invalid/tool.whl", size=4, sha256=hashlib.sha256(b"tool").hexdigest())
        archive = self.root / "tool.whl"
        archive.write_bytes(b"bad!")
        with patch("subprocess.run") as download:
            download.side_effect = lambda args, **kwargs: args[-1].write_bytes(b"oops")
            with self.assertRaisesRegex(ValueError, "verification failed"):
                dependencies.macos_archive(pin, self.root)
            self.assertEqual(archive.read_bytes(), b"bad!")
            download.side_effect = lambda args, **kwargs: args[-1].write_bytes(b"tool")
            self.assertEqual(dependencies.macos_archive(pin, self.root).read_bytes(), b"tool")
            self.assertEqual(dependencies.macos_archive(pin, self.root), archive)
            self.assertEqual(download.call_count, 2)

    def test_ninja_cache_reuse_and_compiler_migration(self):
        from trace_build import configuration_command
        env = dict(GEN4_CMAKE_BUILD_TYPE="Release", GEN4_OUTPUT_ROOT="out", PLATINUM_ASSETS="resources")
        with patch.dict(os.environ, env):
            for game in ("heartgold", "platinum"):
                source = self.root / game
                obj = self.root / "obj" / game
                obj.mkdir(parents=True)
                args = (source, obj, "clang", "clang++", "python", False, {})
                config = configuration_command(*args)
                self.assertNotIn("--fresh", config)
                options = [s[2:] for s in config if s.startswith("-D")]
                options.extend([f"CMAKE_HOME_DIRECTORY={source}", "CMAKE_GENERATOR=Ninja"])
                cache = "\n".join(s.replace("=", ":STRING=", 1) for s in options)
                (obj / "build.ninja").touch()
                (obj / "CMakeCache.txt").write_text(cache)
                self.assertEqual(configuration_command(*args), ["cmake", "--build", str(obj), "--target", "build.ninja"])
                (obj / "CMakeCache.txt").write_text(cache.replace("OBJCXX_COMPILER:STRING=clang++", "OBJCXX_COMPILER:STRING=old"))
                self.assertIn("--fresh", configuration_command(*args))

    def test_platinum_incremental_resources(self):
        with patch.object(sys, "path", [str(ROOT / "gen4/platinum/assets"), str(ROOT / "gen4/common/compiler"), *sys.path]):
            import cartridge
        assets = self.root / "generated/platinum"
        header = assets / "generated/abilities.h"
        work = self.root / "work"
        def publish(key):
            for name in ("trainer_ai.bin", "generated/abilities.h", "res/prebuilt/dwc/utility.bin",
                         "cartridge/platinum-source-cartridge.nds", "cartridge/platinum-source-cartridge.json"):
                path = work / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"original")
            with patch.object(cartridge, "trainer_ai_data"), patch.object(cartridge, "package"):
                cartridge.publish(self.root, work, assets, key)
        publish("one")
        os.utime(header, (1000000000, 1000000000))
        stamp = header.stat().st_mtime_ns
        self.assertTrue(cartridge.current(assets, "one"))
        self.assertFalse(cartridge.current(assets, "two"))
        publish("two")
        self.assertEqual(header.stat().st_mtime_ns, stamp)
        header.unlink()
        self.assertFalse(cartridge.current(assets, "two"))
        publish("two")
        self.assertTrue(cartridge.current(assets, "two"))
        header.write_bytes(b"modified")
        self.assertFalse(cartridge.current(assets, "two"))

    def test_platinum_uses_libntr_for_wireless_and_resource_types(self):
        root = ROOT / "gen4/platinum"
        plan = json.loads(gzip.decompress((root / "assets/data.json.gz").read_bytes()))
        commands = [row[0] for layer in plan["layers"] for row in layer]
        word_bank, = (cmd for cmd in commands if cmd[0] == "clang")
        self.assertIn("@upstream/libntr/include", word_bank)
        self.assertFalse(any("NitroSDK-" in arg for cmd in commands for arg in cmd))
        for name in ("libraries.json", "sources.json"):
            self.assertNotRegex((root / "overlays" / name).read_text(), r"subprojects/|sdk/(?:Nitro|libvct)")
        self.assertEqual(sum(len(files) for files in
                             json.loads((root / "overlays/libraries.json").read_text())["arm7"].values()), 62)

    def test_platinum_sparse_heartgold_expansion_is_automatic(self):
        origin = Path(self.pin["url"])
        for name in ("src/wifi_setup/shared.c", "files/cartridge.txt"):
            file = origin / name
            file.parent.mkdir(parents=True)
            file.write_text(name)
        self.git(origin, "add", ".")
        self.git(origin, "commit", "-m", "Shared and game-only sources")
        self.git(origin, "config", "uploadpack.allowFilter", "true")
        pin = dict(self.pin, revision=dependencies.git(origin, "rev-parse", "HEAD"))
        self.lock.write_text(json.dumps({"repositories": {"upstream/pokeheartgold": pin},
                                         "toolchains": {"windows": {}}, "platinum_subprojects": {}}))
        dependencies.setup("platinum", windows=True)
        shared = self.root / "upstream/pokeheartgold"
        self.assertTrue((shared / "src/wifi_setup/shared.c").exists())
        self.assertFalse((shared / "files").exists())
        dependencies.setup("heartgold", windows=True)
        self.assertTrue((shared / "files/cartridge.txt").exists())

    def test_windows_allocator_abi(self):
        import shutil
        if not shutil.which("clang") or not (ROOT / "upstream/libntr/include/nitro.h").is_file():
            self.skipTest("Requires LLVM and libntr")
        # MSVC uses 32-bit long even when the callback tag is a 64-bit pointer.
        source = """
#include <auth/dwc_auth.h>
#include <base/dwc_memfunc.h>
_Static_assert(sizeof(uintptr_t) == 8, "pointer size");
_Static_assert(sizeof(DWCAuthParam) == 80, "64-bit authentication arguments");
DWCAuthAlloc alloc = DWC_Alloc;
DWCAuthFree release = DWC_Free;
"""
        subprocess.run(["clang", "--target=x86_64-pc-windows-msvc", "-ffreestanding", "-Werror",
                        "-DSDK_BUILD_WIN64", "-DSDK_DATA_ONLY", "-I", ROOT / "gen4/platinum/sdk",
                        "-I", ROOT / "upstream/libntr/include", "-x", "c", "-c", "-", "-o", "auth.obj"],
                       cwd=self.root, input=source, text=True, check=True)
        for cmake in ("common/compiler/native_sources.cmake", "heartgold/CMakeLists.txt", "platinum/CMakeLists.txt"):
            self.assertNotIn("-mno-ms-bitfields", (ROOT / "gen4" / cmake).read_text())

    def test_windows_overlay_section_boundaries(self):
        import shutil
        if not all(shutil.which(tool) for tool in ("clang", "llvm-ar", "lld-link")):
            self.skipTest("Requires LLVM with LLD")
        def run(*args):
            subprocess.run(args, cwd=self.root, check=True)
        overlays = ROOT / "gen4/common/overlays"
        (self.root / "member.c").write_text("""
int initialized = 4, zero;
const int value = 2;
int callback(void) { return initialized + zero + value; }
__attribute__((used, section(".ntrinit"))) static void (*const init)(void) = 0;
""")
        cc = ["clang", "--target=x86_64-pc-windows-msvc", "-ffreestanding", "-O1", "-c"]
        run(*cc, "member.c", "-o", "member.obj")
        run("llvm-ar", "rcs", "source.lib", "member.obj")
        (self.root / "manifest").write_text("main\tgame.exe\n5\tlinked\tsource.lib\n7\tlinked\n")
        (self.root / "counts").write_text('{"5": 1}')
        run(sys.executable, "-B", overlays / "native_overlay_link.py", "--task", "pe",
            "--manifest", "manifest", "--output", ".", "--initializers", "counts")
        (self.root / "bounds.c").write_text('#include "windows/overlay_registry.h"\n'
            '__declspec(dllexport) const OverlayBounds *bounds(void) {return overlays;}\n')
        run(*cc, "-I", overlays, "-I.", "bounds.c", "-o", "bounds.obj")
        run("lld-link", "/dll", "/nodefaultlib", "/noentry", "/opt:noicf", "/wholearchive:5-0.lib",
            "bounds.obj", "/out:bounds.dll", "/map:bounds.map")
        layout = (self.root / "bounds.map").read_text()
        for kind in "bdirt":
            entries = re.findall(r" (\d+):[0-9a-f]+\s+[0-9a-f]+H \." + kind + r"\$(\d{3}[AMZ])", layout, re.I)
            self.assertEqual([tag for _, tag in entries], ["005A", "005M", "005Z", "007A", "007Z"])
            self.assertEqual(len({section for section, _ in entries}), 1)

    def test_windows_nitrogfx_has_no_variable_length_stack_arrays(self):
        import shutil
        source = ROOT / "upstream/pokeplatinum/tools/nitrogfx/gfx.c"
        if not source.is_file() or not shutil.which("clang"):
            self.skipTest("Requires Clang and the Platinum checkout")
        recipes = ROOT / "gen4/platinum/assets"
        with patch.object(sys, "path", [str(recipes), *sys.path]):
            from tools import windows_source
        # The league banner's cell layout overflowed the Windows stack. Check
        # the actual adapted C even on hosts with a larger stack limit.
        adapted = windows_source(source, self.root / "gfx.c")
        headers = ["-include", recipes / "windows.h.in"] if os.name == "nt" else ["-D_GNU_SOURCE"]
        subprocess.run(["clang", "-std=gnu17", "-Werror=vla", "-fsyntax-only", *headers,
                        "-I", source.parent, adapted], check=True)

    def test_platinum_windows_recipe_paths_and_newlines(self):
        icons = self.root / "make_pl_poke_icon.py"
        icons.write_text("from pathlib import PureWindowsPath\n"
                         "subprocess.run(['nitroarc', '--index', '--file', PureWindowsPath('res/pokemon/icons.narc')])\n")
        lighting = self.root / "lighting.py"
        lighting.write_text("import sys\n"
                            "with open(sys.argv[1], 'w') as output:\n"
                            "    output.write('0,\\r\\nEOF')\n")
        output = self.root / "lighting_set"
        # Exercise Windows text-mode writes even when this suite runs on macOS.
        native_open = open
        def windows_open(path, mode="r", **kwargs):
            if mode == "w":
                kwargs.setdefault("newline", "\r\n")
            return native_open(path, mode, **kwargs)

        with patch.object(sys, "path", [str(ROOT / "gen4/platinum/assets"), *sys.path]), patch.object(sys, "argv"):
            from resources import python_jobs
            with patch("subprocess.run") as run, patch("builtins.open", windows_open):
                python_jobs([[[str(icons)]], [[str(lighting), str(output)]]])
        run.assert_called_once_with(["nitroarc", "--index", "--file", "res/pokemon/icons.narc"], check=True)
        self.assertEqual(output.read_bytes(), b"0,\r\nEOF")

    def test_nitro_members_rebuild_from_individual_inputs(self):
        with patch.object(sys, "path", [str(ROOT / "gen4/platinum/assets"), *sys.path]):
            from archives import assemble, split
            for kind in (b"NARC", b"SDAT"):
                files = [b"one", b"two", b"", b"abcd", b"last!"]
                binary = assemble(files, kind)
                self.assertEqual(list(split(binary)), files)
                self.assertEqual(assemble(list(split(binary)), kind), binary)

    def test_inventory_counts_new_files_and_embedded_source(self):
        self.git(self.root, "init", "-b", "main")
        shader = self.root / "fixture.comp"
        shader.write_text("void main() {}\n")
        self.git(self.root, "add", shader.name)
        catalogue = self.root / "changes.json.gz"
        records = [{"old": "before", "new": "first\nsecond\n"},
                   {"output_sha256": "hash", "edits": [[1, 1, "single line"]]},
                   {"original": "input", "adapted": "replacement"}]
        catalogue.write_bytes(gzip.compress(json.dumps(records).encode()))
        with patch.object(project, "ROOT", self.root):
            self.assertEqual(set(project.maintained_files()), {shader, catalogue, self.lock})
            self.assertEqual(project.embedded_lines(records), 4)
            fingerprint = source_fingerprint()
            shader.write_text("void edit() {}\n")
            self.assertNotEqual(source_fingerprint(), fingerprint)
            with patch("builtins.print") as output:
                self.assertEqual(project.show_metrics(), 1)
            self.assertRegex(str(output.call_args_list), r"Source lines\s+5 ")

    def test_game_builds_use_local_projects_and_only_original_sources_and_sdk(self):
        lock = json.loads((ROOT / "gen4/build/sources.lock.json").read_text())
        repositories = lock["repositories"]
        self.assertEqual(set(repositories), {
            "upstream/pokeheartgold", "upstream/pokeplatinum", "upstream/libntr",
        })
        self.assertEqual(repositories["upstream/libntr"]["branch"], "main")
        for game in ("heartgold", "platinum"):
            project = ROOT / "gen4" / lock["games"][game]["implementation"] / "CMakeLists.txt"
            self.assertTrue(project.is_file() and not project.is_symlink(), project)
        self.assertTrue((ROOT / "gen4/common/guest32/lower.cpp").is_file())

    def test_subsystem_layout(self):
        source = ROOT / "gen4"
        def entries(directory):
            return {p.name for p in directory.iterdir()
                    if not p.name.startswith(".") and p.name != "__pycache__"}

        self.assertEqual(entries(source), {"build", "common", "heartgold", "platinum", "tests", "training"})
        shared = {"compiler", "guest32", "cartridge", "overlays", "graphics",
                  "audio", "wireless", "firmware", "runtime"}
        self.assertEqual(entries(source / "common"), shared)
        for owner, subsystems in (("common", shared), ("heartgold", {"assets", "overlays", "wireless"}),
                                  ("platinum", {"assets", "overlays", "wireless"})):
            root = source / owner
            self.assertFalse(entries(root) & {"hardware_drivers", "cmake", "adaptations", "configurations"})
            for subsystem in subsystems:
                directory = root / subsystem
                self.assertTrue(directory.is_dir() and not directory.is_symlink(), directory)
                self.assertTrue(any(p.is_file() and not p.is_symlink() and p.suffix in
                                    {".c", ".cpp", ".cmake", ".py", ".mm"}
                                    for p in directory.rglob("*")), directory)

    def test_setup_reuses_checkout_and_preserves_guidance(self):
        guidance = self.root / "AGENTS.md"
        guidance.write_text("user guidance\n")
        dependencies.setup(windows=False)
        identity = (self.checkout / ".git").stat().st_ino
        dependencies.setup(windows=False)
        self.assertEqual((self.checkout / ".git").stat().st_ino, identity)
        self.assertEqual(guidance.read_text(), "user guidance\n")
        self.assertFalse((self.root / "platinum-decomp").exists())

    def test_heartgold_skips_platinum_and_platinum_fetches_only_the_pin(self):
        origin = Path(self.pin["url"])
        self.git(origin, "commit", "--allow-empty", "-m", "Pinned revision")
        self.pin["revision"] = dependencies.git(origin, "rev-parse", "HEAD")
        self.write_lock()
        self.git(origin, "commit", "--allow-empty", "-m", "Newer upstream revision")
        dependencies.setup("heartgold", windows=False)
        self.assertFalse(self.checkout.exists())
        dependencies.setup("platinum", windows=False)
        self.assertEqual(dependencies.git(self.checkout, "rev-parse", "HEAD"), self.pin["revision"])
        self.assertEqual(dependencies.git(self.checkout, "rev-list", "--all", "--count"), "1")

    def test_dirty_checkout_is_preserved(self):
        dependencies.setup(windows=False)
        source = self.checkout / "source.c"
        source.write_text("int uncommitted;\n")
        with self.assertRaisesRegex(ValueError, "local work preserved"):
            dependencies.setup(windows=False)
        self.assertEqual(source.read_text(), "int uncommitted;\n")

    def test_other_revision_is_preserved(self):
        dependencies.setup(windows=False)
        (self.checkout / "source.c").write_text("int second;\n")
        self.git(self.checkout, "-c", "user.name=Workspace Test", "-c",
                 "user.email=workspace@example.invalid", "commit", "-am", "Fixture update")
        head = dependencies.git(self.checkout, "rev-parse", "HEAD")
        with self.assertRaisesRegex(ValueError, "local work preserved"):
            dependencies.setup(windows=False)
        self.assertEqual(dependencies.git(self.checkout, "rev-parse", "HEAD"), head)

    def test_updated_pins_advance_clean_managed_checkouts(self):
        for branch in (None, "main"):
            with self.subTest(branch=branch):
                self.name = "upstream/" + ("sdk" if branch else "game")
                self.checkout = self.root / self.name
                if branch:
                    self.pin["branch"] = branch
                self.write_lock()
                dependencies.setup(windows=False)
                origin = Path(self.pin["url"])
                (origin / "source.c").write_text(f"int updated_{branch or 'detached'};\n")
                self.git(origin, "commit", "-am", "New pin")
                self.pin["revision"] = dependencies.git(origin, "rev-parse", "HEAD")
                self.write_lock()
                dependencies.setup(windows=False)
                self.assertEqual(dependencies.git(self.checkout, "rev-parse", "HEAD"), self.pin["revision"])
                self.assertEqual(dependencies.git(self.checkout, "status", "--porcelain"), "")
                self.assertEqual(dependencies.git(self.checkout, "branch", "--show-current"), branch or "")

    def test_updated_pin_preserves_dirty_checkout(self):
        dependencies.setup(windows=False)
        previous = self.pin["revision"]
        source = self.checkout / "source.c"
        source.write_text("int local_work;\n")
        origin = Path(self.pin["url"])
        self.git(origin, "commit", "--allow-empty", "-m", "New pin")
        self.pin["revision"] = dependencies.git(origin, "rev-parse", "HEAD")
        self.write_lock()
        with self.assertRaisesRegex(ValueError, "local work preserved"):
            dependencies.setup(windows=False)
        self.assertEqual(dependencies.git(self.checkout, "rev-parse", "HEAD"), previous)
        self.assertEqual(source.read_text(), "int local_work;\n")

    def test_yyjson_preparation_preserves_unchanged_output_times(self):
        self.git(self.root, "init", "-b", "main")
        source = self.root / "upstream/windows/yyjson"
        (source / "src").mkdir(parents=True)
        (source / "src/yyjson.c").write_text("original c\n")
        (source / "src/yyjson.h").write_text("original h\n")
        patches = self.root / "upstream/pokeplatinum/subprojects/packagefiles/yyjson_patch"
        patches.mkdir(parents=True)
        for name, file, before, after in (
                ("fix-trailing-comma-errpos", "yyjson.c", "original c", "first"),
                ("feat-value-spans", "yyjson.h", "original h", "beginning of value-span"),
                ("arm-f64_pow10_table-unused", "yyjson.c", "first", "patched c")):
            (patches / (name + ".patch")).write_text(
                f"diff --git a/src/{file} b/src/{file}\n--- a/src/{file}\n+++ b/src/{file}\n"
                f"@@ -1 +1 @@\n-{before}\n+{after}\n")
        output = self.root / "build/inputs"
        (output / "include").mkdir(parents=True)
        with patch.object(project, "ROOT", self.root):
            project.prepare_yyjson(source, output)
            files = [output / "src/yyjson.c", output / "src/yyjson.h", output / "include/yyjson.h"]
            times = [file.stat().st_mtime_ns for file in files]
            project.prepare_yyjson(source, output)
            self.assertEqual([file.stat().st_mtime_ns for file in files], times)
            files[-1].unlink()
            project.prepare_yyjson(source, output)
            self.assertEqual(files[-1].read_bytes(), files[1].read_bytes())

    def test_owned_sdk_uses_main_and_preserves_local_changes(self):
        self.name = "upstream/libntr"
        self.checkout = self.root / self.name
        self.pin["branch"] = "main"
        self.write_lock()
        dependencies.setup(windows=False)
        self.assertEqual(dependencies.git(self.checkout, "branch", "--show-current"), "main")
        self.assertEqual(dependencies.git(self.checkout, "rev-parse", "HEAD"), self.pin["revision"])
        source = self.checkout / "source.c"
        source.write_text("int user_work;\n")
        dependencies.setup(windows=False)
        self.assertEqual(source.read_text(), "int user_work;\n")

    def test_sdk_commits_survive_setup(self):
        self.name = "upstream/libntr"
        self.checkout = self.root / self.name
        self.pin["branch"] = "main"
        self.write_lock()
        dependencies.setup(windows=False)
        (self.checkout / "source.c").write_text("int further_sdk_work;\n")
        self.git(self.checkout, "-c", "user.name=Workspace Test", "-c",
                 "user.email=workspace@example.invalid", "commit", "-am", "Make a local SDK fix")
        head = dependencies.git(self.checkout, "rev-parse", "HEAD")
        dependencies.setup(windows=False)
        self.assertEqual(dependencies.git(self.checkout, "rev-parse", "HEAD"), head)
        self.assertEqual(dependencies.git(self.checkout, "branch", "--show-current"), "main")

    def test_unavailable_revision_leaves_no_partial_checkout(self):
        revision = self.pin["revision"]
        self.pin["revision"] = "a" * 40
        self.write_lock()
        with self.assertRaisesRegex(ValueError, "unavailable"):
            dependencies.setup(windows=False)
        self.assertFalse(self.checkout.exists())
        self.pin["revision"] = revision
        self.write_lock()
        dependencies.setup(windows=False)
        self.assertEqual(dependencies.git(self.checkout, "rev-parse", "HEAD"), revision)


SAVE = "source-cartridge.nds.sav"
FIRMWARE = "firmware.bin"


class ProfileTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="profile-test-", dir=self.build)
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve()
        self.profile = self.project / "profile" / self.game
        self.previous = self.project / "games/.data" / self.game
        self.previous.mkdir(parents=True)
        self.env = {key: value for key, value in os.environ.items()
                    if key not in ("GEN4_RUNTIME_DIR", self.prefix + "_SAVE", self.prefix + "_FIRMWARE")}
        self.env["GEN4_PROJECT_DIR"] = str(self.project)

    def resolve(self, **overrides):
        result = subprocess.run([self.probe, "--check-profile"], check=True, capture_output=True,
                                text=True, cwd=self.project, env=self.env | overrides)
        return tuple(map(Path, result.stdout.splitlines()))

    def test_game_icon_includes_standard_and_retina_sizes(self):
        icon = Path(self.build) / "desktop/Game.icns"
        iconset = self.project / "Game.iconset"
        subprocess.run(["/usr/bin/iconutil", "-c", "iconset", icon, "-o", iconset], check=True)
        for points in (16, 32, 128, 256, 512):
            for suffix, pixels in (("", points), ("@2x", 2 * points)):
                image = iconset / f"icon_{points}x{points}{suffix}.png"
                self.assertEqual(unpack_from(">II", image.read_bytes(), 16), (pixels, pixels))
        self.assertTrue(icon.read_bytes() in Path(self.probe).read_bytes(), "Missing embedded Dock icon")

    def test_command_and_desktop_select_the_same_cartridge_and_profile(self):
        # A disposable checkout tests the full launch selection without touching a real save.
        import desktop
        output = self.project / "build/macos-arm64" / self.game / "release"
        executable = output / "bin" / self.game
        cartridge = output / ("generated/cartridge/platinum-source-cartridge.nds" if self.game == "platinum"
                              else "obj/cartridge/heartgold-source-cartridge.nds")
        executable.parent.mkdir(parents=True)
        cartridge.parent.mkdir(parents=True)
        cartridge.write_bytes(b"test cartridge")
        executable.write_bytes(Path(self.probe).read_bytes())
        executable.chmod(0o755)
        (self.project / "gen4").mkdir()
        (self.project / "run_cmd").touch()
        (output / "obj").mkdir(exist_ok=True)
        (output / "obj/native-overlays").symlink_to(Path(self.build) / "native-overlays")
        icon = output / "obj/desktop/Game.icns"
        icon.parent.mkdir(parents=True)
        icon.write_bytes((Path(self.build) / "desktop/Game.icns").read_bytes())
        title = desktop.TITLES[self.game]
        games = self.project / "games"
        env = self.env.copy()
        env.pop(self.prefix + "_CARTRIDGE", None)
        env.pop("GEN4_PROJECT_DIR", None)
        with patch.object(desktop, "ROOT", self.project):
            desktop.install_macos(games, title, self.game, output, cartridge)
        contents = games / (title + ".app") / "Contents"
        info = plistlib.loads((contents / "Info.plist").read_bytes())
        self.assertEqual((contents / "Resources" / info["CFBundleIconFile"]).read_bytes(), icon.read_bytes())
        launcher = contents / "MacOS" / info["CFBundleExecutable"]
        self.assertFalse(launcher.samefile(executable))
        subprocess.run(["/usr/bin/codesign", "--verify", contents.parent], check=True)
        self.assertTrue((contents / "Resources" / cartridge.name).samefile(cartridge))
        signed = launcher.stat().st_ino
        desktop.install_macos(games, title, self.game, output, cartridge)
        self.assertEqual(launcher.stat().st_ino, signed)
        text = subprocess.check_output([launcher, "--check-profile"], cwd="/", env=env, text=True)
        self.assertEqual(tuple(map(Path, text.splitlines())), (self.profile / SAVE, self.profile / FIRMWARE))

        # Change only the fixture's build, then check the first and subsequent launches.
        subprocess.run(["/usr/bin/codesign", "-f", "-s", "-", "-i", "test.relinked", executable], check=True)
        with patch.object(desktop, "ROOT", self.project), patch.dict(os.environ, env, clear=True), \
                patch.object(sys, "argv", ["run_cmd", self.game]), patch.object(subprocess, "call", return_value=0) as launch, \
                patch.object(desktop, "install_macos", wraps=desktop.install_macos) as install:
            for _ in range(2):
                self.assertEqual(desktop.main(), 0)
                self.assertEqual(launch.call_args.args[0], [str(launcher)])
                self.assertEqual(launch.call_args.kwargs["env"][self.prefix + "_CARTRIDGE"], str(cartridge))
            install.assert_called_once()
        subprocess.run(["/usr/bin/codesign", "--verify", contents.parent], check=True)

    def test_git_add_keeps_player_data_private(self):
        save, firmware = self.resolve()
        firmware.write_bytes(b"local firmware")
        (self.profile / "settings").write_text("player preference")
        (self.project / ".gitignore").write_bytes((ROOT / ".gitignore").read_bytes())
        source = self.project / "game.c"
        DependencyTests.git(self.project, "init", "-b", "main")
        for version, change in enumerate((b"first save", b"later progress"), 1):
            save.write_bytes(change)
            source.write_text(f"int revision = {version};")
            DependencyTests.git(self.project, "add", ".")
            self.assertEqual(dependencies.git(self.project, "ls-files").splitlines(),
                             [".gitignore", "game.c"])
            self.assertEqual(save.read_bytes(), change)

    def test_fresh_checkouts_get_separate_paths(self):
        if self.game == "heartgold":
            # Files left by a standalone port must never seed this checkout.
            import desktop
            retired = self.project / f"{self.game}-silicon" / "local-runtime"
            retired.mkdir(parents=True)
            for name in (SAVE, FIRMWARE, "source-cartridge.nds"):
                (retired / name).write_bytes(b"unrelated game")
            with patch.object(desktop, "ROOT", self.project):
                self.assertNotIn(retired, desktop.runtime_directories(self.game))
        save, firmware = self.resolve()
        self.assertEqual((save, firmware), (self.profile / SAVE, self.profile / FIRMWARE))
        self.assertTrue(self.profile.is_dir())
        self.assertFalse(save.exists())
        self.assertFalse(firmware.exists())
        other = "platinum" if self.game == "heartgold" else "heartgold"
        self.assertFalse((self.project / "profile" / other).exists())

    def test_existing_progress_survives_and_reset_cannot_restore_old_progress(self):
        (self.previous / SAVE).write_bytes(b"old progress")
        (self.previous / FIRMWARE).write_bytes(b"local firmware")
        self.profile.mkdir(parents=True)
        (self.profile / SAVE).write_bytes(b"my progress")
        save, firmware = self.resolve()
        self.assertEqual(save.read_bytes(), b"my progress")
        self.assertEqual(firmware.read_bytes(), b"local firmware")
        save.unlink()
        self.assertEqual(self.resolve(), (save, firmware))
        self.assertFalse(save.exists())
        self.assertEqual((self.previous / SAVE).read_bytes(), b"old progress")

    def test_reset_stays_reset_after_the_layout_upgrade(self):
        (self.profile / ".initialized").mkdir(parents=True)
        (self.previous / SAVE).write_bytes(b"retired")
        save, _ = self.resolve()
        self.assertFalse(save.exists())
        self.assertTrue((self.profile / "initialized").is_dir())
        self.assertFalse((self.profile / ".initialized").exists())

    def test_legacy_save_is_copied_and_explicit_paths_take_precedence(self):
        (self.previous / SAVE).write_bytes(b"old progress")
        save, _ = self.resolve()
        self.assertEqual(save.read_bytes(), (self.previous / SAVE).read_bytes())
        custom = self.project / "custom profile"
        alternate_save = custom / "explicit save.sav"
        self.assertEqual(self.resolve(GEN4_RUNTIME_DIR=str(custom),
                                      **{self.prefix + "_SAVE": str(alternate_save)}),
                         (alternate_save, custom / FIRMWARE))
        self.assertTrue(custom.is_dir())
        self.assertEqual(save.read_bytes(), b"old progress")


def workspace_checks():
    unittest.main(defaultTest="DependencyTests", argv=sys.argv[:1], buffer=True)


def profile_checks():
    ProfileTests.probe, ProfileTests.game, ProfileTests.build = sys.argv[2:]
    ProfileTests.prefix = ProfileTests.game.upper()
    unittest.main(defaultTest="ProfileTests", argv=sys.argv[:1])


def archive():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("probe", choices=("unicode", "beacons", "cards"))
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(sys.argv[2:])
    if not args.directory.is_dir():
        print(f"Optional event archive is absent at {args.directory}")
        return 77
    expected = []
    if args.probe in ("unicode", "cards"):
        expected += [f"{event}-2010.pcd" for event in CARDS]
    if args.probe in ("beacons", "cards"):
        expected += [f"beacons/{frame}" for frame in FRAMES]
    if args.probe == "cards":
        expected.append("arceus-tru-2009-hgss.pcd")
        expected += [f"beacons-{event}/{frame}" for event in CARDS for frame in FRAMES]
    missing = [name for name in expected if not (args.directory / name).is_file()]
    if missing:
        print(f"Incomplete event archive at {args.directory}: " + ", ".join(missing), file=sys.stderr)
        return 1
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("an archive check command is required")
    result = subprocess.run(command, env=dict(os.environ, HG_TEST_DISTRIBUTIONS=str(args.directory)))
    # Only the archive preflight may emit the CTest skip code.
    return 1 if result.returncode else 0


def port_independence(game, *builds):
    """Detect cross-port inputs, tools or include paths in the actual Ninja graph."""
    other = 'heartgold' if game == 'platinum' else 'platinum'
    for build in builds:
        graph = Path(build) / 'build.ninja'
        data = graph.read_bytes().replace(b'\\', b'/')
        if f'/gen4/{other}/'.encode() in data:
            raise ValueError(f'{graph} includes gen4/{other}/ in the {game} build')


def windows_checks(game, key, output):
    from desktop import execute_windows, windows_path

    suites = {
        'host_tests': ['test_host', 'test_windows_process', 'test_windows_backup', 'test_windows_overlay',
                       'test_guest32_overlay', 'test_vulkan_raster', 'test_vulkan_g2', 'test_windows_desktop',
                       'test_windows_soc_transport', 'test_windows_firmware', 'test_heartgold_cartridge',
                       'test_platinum_cartridge'],
        'original_source_test': ['test_original_charcode' if game == 'platinum' else 'test_original_string'],
        'guest32_test': ['test_guest32'],
        'sdk_tests': ['test_sdk_crc', 'test_qsort'],
        'game_tests': ['test_g3_raster_rules'],
    }
    if game == 'platinum':
        suites['game_tests'].append('test_platinum_native_soc')
    tests = suites[key]
    revision = source_fingerprint()
    started = time.monotonic()
    logs = output / 'logs'
    logs.mkdir(parents=True, exist_ok=True)

    def run_check(test):
        case_started = time.monotonic()
        binary = test
        arguments = []
        if test in ('test_sdk_crc', 'test_qsort'):
            binary = 'test_math'
            arguments = ['crc' if test == 'test_sdk_crc' else 'qsort']
        elif test.endswith('_cartridge'):
            binary = 'test_windows_' + test.split('_')[1]
            arguments = ['cartridge', windows_path(output / 'generated')]
        elif test in ('test_guest32_overlay', 'test_windows_overlay'):
            binary = 'test_overlays'
            arguments = ['guest'] if test == 'test_guest32_overlay' else [
                'native', windows_path(output / 'bin/overlay_image.dll'),
                windows_path(output / 'bin/overlay_unsupported.dll')]
        elif test == 'test_windows_firmware':
            arguments = [windows_path(output / 'generated')]
        elif test.startswith('test_windows_') or test == 'test_vulkan_g2':
            binary = 'test_windows_' + ('platinum' if game == 'platinum' else 'heartgold')
            arguments = [test.removeprefix('test_').removeprefix('windows_')]
            if test == 'test_windows_backup':
                arguments.append(windows_path(output / 'generated'))
        executable = output / 'bin' / (binary + '.exe')
        if not executable.is_file():
            return Check(test, 0, 'failed', f'Missing {executable}. Compile this test stage first.')
        log = logs / (test + '-run.log')
        try:
            rc = execute_windows(executable, arguments, log=log, quiet=True, timeout=60)
            detail = (log.read_text() or f'{executable.name} exited with code {rc}') if rc else ''
        except subprocess.TimeoutExpired as error:
            output_text = (error.output or b'').decode(errors='replace')
            detail = output_text + '\nTimed out after 60 seconds.'
            log.write_text(detail)
            rc = 1
        except OSError as error:
            detail = f'Could not run {executable}: {error}'
            log.write_text(detail)
            rc = 1
        return Check(test, time.monotonic() - case_started, 'failed' if rc else 'passed', detail)

    # Each probe owns a process, a log and its own temporary files.
    with ThreadPoolExecutor(max_workers=min(4, len(tests))) as pool:
        checks = list(pool.map(run_check, tests))
    if key == 'game_tests':
        start = time.monotonic()
        try:
            port_independence(game, *(output / 'obj' / stage for stage in ('compiler', 'sdk', 'host', 'game')))
            error = ''
        except (OSError, ValueError) as exc:
            error = str(exc)
        checks.append(Check('port_independence', time.monotonic() - start, 'failed' if error else 'passed', error))
    title = {'heartgold': 'HeartGold', 'platinum': 'Platinum', 'soulsilver': 'SoulSilver'}[game]
    elapsed = time.monotonic() - started
    suite = f'{title} {key.replace("_", " ")}'
    failures = sum(check.status == 'failed' for check in checks)
    report = logs / (key + '.xml')
    xml = ET.Element('testsuite', name=suite, source=revision, tests=str(len(checks)),
                     failures=str(failures), time=f'{elapsed:.3f}')
    for check in checks:
        item = ET.SubElement(xml, 'testcase', name=check.name, time=f'{check.seconds:.3f}')
        if check.status == 'failed':
            ET.SubElement(item, 'failure', message=check.name).text = check.output
    ET.ElementTree(xml).write(report, encoding='utf-8', xml_declaration=True)
    summarize(suite, checks, elapsed, logs, report)
    return int(bool(failures))


def ctest(build, title, jobs, match, report_dir):
    revision = source_fingerprint()
    report_dir.mkdir(parents=True, exist_ok=True)
    report = (report_dir / "tests.xml").resolve()
    log = report_dir / "ctest.log"
    report.unlink(missing_ok=True)
    command = ["ctest", "--test-dir", str(build), "--parallel", str(jobs),
               "--no-tests=error", "--output-on-failure", "--output-junit", str(report)]
    if match:
        command += ["--tests-regex", match]
    started = time.monotonic()
    with log.open("w") as output:
        result = subprocess.run(command, stdout=output, stderr=subprocess.STDOUT,
                                env=dict(os.environ, CTEST_PARALLEL_LEVEL=str(jobs)))
    try:
        suite = ET.parse(report)
        suite.getroot().set("source", revision)
        suite.write(report, encoding="utf-8", xml_declaration=True)
        cases = suite.iter("testcase")
    except (OSError, ET.ParseError) as error:
        print(f"{title}  CTest report unavailable ({error})\n{log.read_text().strip()}", file=sys.stderr)
        return 1
    checks = []
    for case in cases:
        if case.find("skipped") is not None:
            outcome = "skipped"
        elif case.get("status") == "run" and case.find("failure") is None and case.find("error") is None:
            outcome = "passed"
        else:
            outcome = "failed"
        detail = case.findtext("system-out") or ""
        area = case.find("properties/property[@name='cmake_labels']")
        checks.append(Check(case.attrib["name"], float(case.get("time", "0")), outcome,
                            detail, area.get("value", "") if area is not None else ""))
    if not checks:
        print(f"{title}  No checks selected by {match or 'CTest'!r}.", file=sys.stderr)
    summarize(title, checks, time.monotonic() - started, log, report)
    return int(result.returncode != 0 or not checks or any(c.status == "failed" for c in checks))


def source_fingerprint():
    """Match reports to source bytes and names, including uncommitted additions."""
    digest = hashlib.sha256()
    for path in project.maintained_files():
        if not path.is_file() or path.is_symlink() or path.suffix == ".md":
            continue
        digest.update(path.relative_to(project.ROOT).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def check_shared_sources():
    """Every native translation unit in common must be compiled for each title."""
    root = ROOT / "gen4/common"
    expected = {p.relative_to(root).as_posix() for p in root.rglob("*")
                if p.suffix in {".c", ".cpp", ".mm", ".S"}}
    failed = False
    for game in ("heartgold", "platinum"):
        found = set()
        for target, stages in (("macos-arm64", [""]), ("windows-x86_64", ["compiler", "host", "sdk", "game"])):
            for stage in stages:
                path = ROOT / "build" / target / game / "release/obj" / stage / "compile_commands.json"
                try:
                    for row in json.loads(path.read_bytes()):
                        _, marker, name = row["file"].replace("\\", "/").rpartition("/gen4/common/")
                        if marker:
                            found.add(name)
                except (OSError, ValueError, KeyError, TypeError) as error:
                    print(f"Cannot verify {path.relative_to(ROOT)} ({error})")
                    failed = True
        missing = expected - found
        print(f"{game}   {len(expected) - len(missing)}/{len(expected)} shared native sources in compile commands")
        if missing:
            print("  Missing " + ", ".join(sorted(missing)))
            failed = True
    return failed


def goal_check():
    """Audit the whole checkout against the original regression names and size goals."""
    failed = project.show_metrics()
    if (ROOT / ".git").exists() and dependencies.git(ROOT, "ls-files", "--", "profile/"):
        print("Player data is staged or tracked under profile/")
        failed = True
    failed |= check_shared_sources()
    revision = source_fingerprint()
    windows = set("""
        port_independence test_g3_raster_rules test_guest32 test_guest32_overlay test_heartgold_cartridge test_host
        test_platinum_cartridge test_qsort test_sdk_crc test_vulkan_g2 test_vulkan_raster
        test_windows_backup test_windows_desktop test_windows_firmware test_windows_overlay
        test_windows_process test_windows_soc_transport
    """.split())
    required = {
        ("windows-x86_64", "heartgold"): windows | {"test_original_string"},
        ("windows-x86_64", "platinum"): windows | {"test_original_charcode", "test_platinum_native_soc"},
        ("macos-arm64", "heartgold"): set("""
        asset_scheduling audio_event_timing backward_decompression coordinated_native
        distribution_station encounters_g encounters_s guest32_bridge guest32_call_results
        guest32_ds guest32_image guest32_original_callbacks guest32_regression
        local_plaza_casesignal native_access native_backup native_cartridge_storage native_desktop
        native_g2_metal_equivalence native_g3_commands_metal native_g3_dictionary native_g3_math
        native_g3_raster_rules native_g3_tiled_resolve native_game_startup native_host native_http
        native_metal_native_scale native_metal_presentation native_mixer native_network
        native_nvram_compact native_overlay_bindings native_qsort native_raytraced_lighting
        native_rom_fs native_trainer_input native_transition_timing native_unicode_text
        native_vblank_loading native_wireless nitrosystem_heap os_init overlay_disk_format
        port_independence profile_lifecycle radio_distributions rc4_native real_metal_raster resource_abi
        sdk_interfaces sound_data sound_storage source_cartridge svc_crc16 virtual_radio wifi_mac
        wm_guest32_services
        """.split()),
        ("macos-arm64", "platinum"): set("""
        guest32_charcode guest32_overlay_registration native_backup native_cartridge_storage
        native_g2_metal_equivalence native_g3_commands_metal native_host native_mixer
        native_overlay_lifecycle native_qsort native_rom_fs overlay_disk_format platinum_arm7_wm_ack
        platinum_character_sprite platinum_charcode platinum_game_heap platinum_host_socket platinum_source_cartridge
        platinum_native_soc platinum_native_startup platinum_nitrosystem_heap platinum_wfc_archive
        platinum_wfc_auth platinum_wfc_download platinum_wfc_http platinum_wfc_state
        platinum_wfc_wds platinum_wm_data_sharing port_independence profile_lifecycle real_metal_raster sdk_crc
        sdk_interfaces workspace_layout
        """.split()),
    }
    for (target, game), expected in required.items():
        logs = ROOT / "build" / target / game / "release/logs"
        reports = ["tests/tests"] if target.startswith("macos") else [
            "original_source_test", "guest32_test", "sdk_tests", "host_tests", "game_tests"]
        passed, errors = set(), []
        for name in reports:
            path = logs / (name + ".xml")
            try:
                suite = ET.parse(path)
                if suite.getroot().get("source") != revision:
                    errors.append(f"stale {name}")
                for case in suite.iter("testcase"):
                    if case.get("status", "run") != "run" or any(
                            case.find(tag) is not None for tag in ("failure", "skipped", "error")):
                        errors.append(case.get("name") or "unnamed case")
                    else:
                        passed.add(case.get("name"))
            except (OSError, ET.ParseError) as exc:
                errors.append(str(exc))
        missing = expected - passed
        if missing:
            errors.append(f"{len(missing)} missing regressions ({', '.join(sorted(missing)[:3])})")
        print(f"{game}/{target}   {', '.join(errors) if errors else f'{len(passed)} passed'}")
        failed |= bool(errors)
    print("Goal incomplete" if failed else "Inventory and regression checks passed")
    return failed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--goal", action="store_true", help="Check repository size and the full release test reports")
    parser.add_argument("--game", choices=("heartgold", "platinum", "all"), default="all")
    parser.add_argument("--configuration", choices=("release", "debug", "relwithdebinfo"),
                        default="release")
    parser.add_argument("--jobs", type=int, default=int(os.environ.get("CTEST_PARALLEL_LEVEL")
                                                       or min(8, os.cpu_count() or 1)))
    parser.add_argument("--match", help="Run checks whose names match this regular expression")
    parser.add_argument("--build-dir", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--report-dir", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.goal:
        return goal_check()
    if args.jobs < 0:
        parser.error("--jobs cannot be negative")
    if args.build_dir:
        build = args.build_dir.resolve()
        output = Path(os.environ.get("GEN4_OUTPUT_ROOT", build))
        return ctest(build, TITLES[args.game], args.jobs, args.match,
                     args.report_dir or output / "logs/tests")
    if sys.platform != "darwin" or os.uname().machine != "arm64":
        parser.error("On Windows use build.cmd --tests")
    dependencies.setup(args.game)
    selected = ("heartgold", "platinum") if args.game == "all" else (args.game,)
    result = 0
    for game in selected:
        output = ROOT / "build/macos-arm64" / game / args.configuration
        build = output / "obj"
        if not (build / "CMakeCache.txt").exists():
            print(f"{TITLES[game]} has no {args.configuration} build. "
                  f"Run ./build.sh --tests --game {game} --configuration {args.configuration}.",
                  file=sys.stderr)
            result = 1
            continue
        env = dict(os.environ, GEN4_OUTPUT_ROOT=str(output))
        log = output / "logs/test-build.log"
        jobs = ["--parallel", str(args.jobs)] if args.jobs else ["--parallel"]
        with log.open("w") as stream:
            compile_result = subprocess.run(
                ["cmake", "--build", str(build), "--target", "gen4_checks", *jobs],
                env=env, stdout=stream, stderr=subprocess.STDOUT,
            )
        if compile_result.returncode:
            print(f"{TITLES[game]} check build failed. Log  {log}", file=sys.stderr)
            lines = log.read_text().splitlines()
            first = next((i for i, line in enumerate(lines)
                          if any(marker in line for marker in ("error:", "CMake Error", "Undefined symbols"))),
                         max(0, len(lines) - 30))
            print("\n".join(lines[first:first + 30]), file=sys.stderr)
            result = 1
            continue
        result |= ctest(build, TITLES[game], args.jobs, args.match, output / "logs/tests")
    return result


if __name__ == "__main__":
    commands = {"--archive": archive, "--ds": ds_checks,
                "--profile": profile_checks, "--workspace": workspace_checks,
                "--port-graph": lambda: port_independence(*sys.argv[2:])}
    sys.exit(commands.get(sys.argv[1] if len(sys.argv) > 1 else "", main)())
