"""Verify the shared dependency setup with local Git fixtures."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "build"))
import dependencies


class DependencyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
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

    def write_lock(self, development=None):
        self.lock.write_text(json.dumps({
            "schema": 1,
            "repositories": {self.name: self.pin},
            "development": {} if development is None else {self.name: development},
        }))

    @staticmethod
    def git(path, *args):
        subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)

    def test_setup_reuses_checkout_and_preserves_guidance(self):
        guidance = self.root / "AGENTS.md"
        guidance.write_text("user guidance\n")
        dependencies.setup()
        identity = (self.checkout / ".git").stat().st_ino
        dependencies.setup()
        self.assertEqual((self.checkout / ".git").stat().st_ino, identity)
        self.assertEqual(guidance.read_text(), "user guidance\n")
        self.assertFalse((self.root / "platinum-decomp").exists())

    def test_dirty_checkout_is_preserved(self):
        dependencies.setup()
        source = self.checkout / "source.c"
        source.write_text("int uncommitted;\n")
        with self.assertRaisesRegex(ValueError, "local work preserved"):
            dependencies.setup()
        self.assertEqual(source.read_text(), "int uncommitted;\n")

    def test_other_revision_is_preserved(self):
        dependencies.setup()
        (self.checkout / "source.c").write_text("int second;\n")
        self.git(self.checkout, "-c", "user.name=Workspace Test", "-c",
                 "user.email=workspace@example.invalid", "commit", "-am", "Fixture update")
        head = dependencies.git(self.checkout, "rev-parse", "HEAD")
        with self.assertRaisesRegex(ValueError, "local work preserved"):
            dependencies.setup()
        self.assertEqual(dependencies.git(self.checkout, "rev-parse", "HEAD"), head)

    def test_fork_patch_is_verified_and_reused(self):
        self.name = "upstream/libntr"
        self.checkout = self.root / self.name
        fork_patch = self.root / "libntr.patch"
        fork_patch.write_text(
            "diff --git a/platform/windows/os.c b/platform/windows/os.c\n"
            "new file mode 100644\n--- /dev/null\n+++ b/platform/windows/os.c\n"
            "@@ -0,0 +1 @@\n+int platform;\n"
        )
        development = {"branch": "gen4-windows", "patch": fork_patch.name, "sha256": "wrong"}
        self.write_lock(development)
        with self.assertRaisesRegex(ValueError, "checksum differs"):
            dependencies.setup()
        source = self.checkout / "platform/windows/os.c"
        self.assertFalse(source.exists())

        development["sha256"] = hashlib.sha256(fork_patch.read_bytes()).hexdigest()
        self.write_lock(development)
        dependencies.setup()
        self.assertEqual(source.read_text(), "int platform;\n")
        self.assertEqual(dependencies.git(self.checkout, "branch", "--show-current"), "gen4-windows")
        source.write_text("int user_work;\n")
        dependencies.setup()
        self.assertEqual(source.read_text(), "int user_work;\n")


if __name__ == "__main__":
    unittest.main()
