"""Local service ownership, startup failures, and configuration boundaries."""
import importlib.util
import json
from pathlib import Path
import subprocess
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('launcher', ROOT / 'tools/run_local_plaza.py')
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class PlazaLauncher(unittest.TestCase):
    def test_qr2_readiness_requires_an_existing_udp_binding(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
            listener.bind(('127.0.0.1', 0))
            port = listener.getsockname()[1]
            self.assertTrue(launcher.qr2_bound(port))
        self.assertFalse(launcher.qr2_bound(port))

    def test_reuses_existing_service_without_owning_or_stopping_it(self):
        owned = []
        with patch.object(launcher.subprocess, 'Popen') as spawn:
            launcher.ensure_service('existing', ['unused'], lambda: True, owned)
            launcher.stop_owned(owned)
        spawn.assert_not_called()
        self.assertEqual(owned, [])

    def test_started_service_becomes_ready_and_is_reaped(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ready = root / 'ready'
            script = 'import pathlib,time;pathlib.Path(' + repr(str(ready)) + ').touch();time.sleep(30)'
            owned = []
            with patch.object(launcher, 'ROOT', root):
                try:
                    launcher.ensure_service('fixture', [sys.executable, '-c', script], ready.exists, owned)
                    self.assertEqual(len(owned), 1)
                    self.assertIsNone(owned[0].poll())
                finally:
                    launcher.stop_owned(owned)
            self.assertIsNotNone(owned[0].returncode)

    def test_failed_startup_stays_owned_and_reports_log(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(launcher, 'ROOT', Path(directory)):
            owned = []
            try:
                with self.assertRaisesRegex(RuntimeError, 'plaza-failed.log'):
                    launcher.ensure_service('failed', [sys.executable, '-c', 'raise SystemExit(7)'], lambda: False, owned)
            finally:
                launcher.stop_owned(owned)
            self.assertEqual(owned[0].returncode, 7)

    def test_auth_configuration_honors_override_and_rejects_other_origins(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / 'auth.json'
            environment = {'HEARTGOLD_LOCAL_AUTH_CONFIG': str(config)}
            config.write_text(json.dumps({'beginUrl': 'http://localhost:7777/api/plaza/attempts',
                                         'statusBaseUrl': 'http://localhost:7777/api/plaza/attempts/'}))
            self.assertEqual(launcher.auth_origin(environment), 'http://localhost:7777')
            for url in ('https://example.com/status', 'http://localhost:8888/status', 'http://user:secret@localhost:7777/status'):
                config.write_text(json.dumps({'beginUrl': 'http://localhost:7777/api/plaza/attempts', 'statusBaseUrl': url}))
                with self.assertRaises(RuntimeError):
                    launcher.auth_origin(environment)


if __name__ == '__main__':
    unittest.main()
