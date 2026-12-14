"""Behavioral checks with an isolated DOM/desktop stub; never touches real Mail."""
from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ClaudeAppTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Optional Node runtime is needed for companion JavaScript tests.')
    def test_companion_runtime(self):
        result = subprocess.run([shutil.which('node'), str(ROOT/'tests/claude_app_runtime.cjs'), str(ROOT/'assets/claude-app.html')], capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stdout+result.stderr)
