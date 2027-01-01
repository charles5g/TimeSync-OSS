import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class DiagnosticTests(unittest.TestCase):
    def test_unhandled_and_handled_exceptions_leave_only_safe_fields(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            plan = root / "privateuser project.json"
            out = root / "privateuser result.json"
            cases = [
                ("[", 2, "JSONDecodeError", "manual_sync", ["estimate", plan, "--output", out]),
                ("null", 1, "TypeError", "manual_timeline", ["sync", plan, root / "out.xml"]),
            ]
            for payload, code, error, module, args in cases:
                with self.subTest(payload=payload):
                    plan.write_text(payload)
                    diagnostic = root / f"diagnostic-{code}.json"
                    result = subprocess.run(
                        [sys.executable, ROOT / "timesync.py", "--diagnostic", diagnostic,
                         *args],
                        capture_output=True, text=True, check=False,
                    )
                    info = json.loads(diagnostic.read_text())
                    self.assertEqual(result.returncode, code)
                    self.assertEqual(set(info), {"exception", "module", "line"})
                    self.assertEqual(info["exception"], error)
                    self.assertEqual(info["module"], module)
                    self.assertGreater(info["line"], 0)
                    self.assertNotIn("privateuser", result.stderr + diagnostic.read_text())

    @unittest.skipIf(sys.platform == "win32", "CEP launcher uses a macOS shell")
    def test_shell_launch_status(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            restricted = directory / "restricted"
            restricted.touch()
            signalled = directory / "signalled"
            signalled.write_text("#!/bin/bash\nkill -KILL $$\n")
            signalled.chmod(0o755)
            for binary, code in ((directory / "missing", 127), (restricted, 126), (signalled, 137)):
                with self.subTest(code=code):
                    status = directory / str(code)
                    result = subprocess.run(["/bin/bash", ROOT / "packaging/launch_engine.sh", status, binary],
                                            capture_output=True, text=True, check=False)
                    self.assertEqual(result.returncode, code)
                    self.assertEqual(status.read_text().strip(), str(code))
