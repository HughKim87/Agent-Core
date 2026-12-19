"""Verify the Windows Claude launcher offline through its public CMD entry."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


LAUNCHER = (
    Path(__file__).resolve().parents[1]
    / "skills/delegate-to-claude/current/scripts/invoke_claude.cmd"
)


@unittest.skipUnless(os.name == "nt", "Windows CMD launcher")
class ClaudeTaskFileTest(unittest.TestCase):
    def preview(self, *args):
        return subprocess.run(
            [str(LAUNCHER), "-Mode", "crosscheck", "-DryRun", *args],
            capture_output=True,
            timeout=30,
        )

    def test_preserves_long_utf8_task_and_rejects_tampering(self):
        body = '근거 A: "인용문" %PATH% & | < > ! ^\r\n' * 400 + "마지막 줄\n"
        raw = body.encode("utf-8")
        expected = hashlib.sha256(raw).hexdigest()
        self.assertGreater(len(body), 8191)
        with tempfile.TemporaryDirectory() as tmp:
            task = Path(tmp) / "Claude 입력.txt"
            task.write_bytes(raw)
            args = ("-TaskFile", str(task), "-ExpectedTaskSha256", expected)
            result = self.preview(*args)
            self.assertEqual(result.returncode, 0, result.stderr)
            preview = json.loads(result.stdout)
            self.assertEqual(preview["task_input"], "file")
            self.assertEqual(preview["task_length"], len(body))
            self.assertEqual(preview["task_sha256"].lower(), expected)
            self.assertFalse(preview["request_sent"])

            task.write_bytes(raw[:-1] + b" ")
            invalid = self.preview(*args)
            self.assertNotEqual(invalid.returncode, 0)
            self.assertIn(b"does not match ExpectedTaskSha256", invalid.stderr)

            alternate_hash = hashlib.sha256(task.read_bytes()).hexdigest()
            alternate = self.preview("-TaskFile", str(task), "-ExpectedTaskSha256", alternate_hash)
            self.assertEqual(alternate.returncode, 0, alternate.stderr)
            self.assertNotEqual(json.loads(alternate.stdout)["prompt_sha256"], preview["prompt_sha256"])

    def test_keeps_legacy_inline_and_rejects_missing_file_digest(self):
        result = self.preview("-Task", "short legacy input")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["task_length"], len("short legacy input"))
        result = self.preview("-TaskFile", "fixture.txt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"both -TaskFile and -ExpectedTaskSha256", result.stderr)
