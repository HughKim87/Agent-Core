"""Verify the Windows Claude launcher offline through its public CMD entry."""

import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


LAUNCHER = (
    Path(__file__).resolve().parents[1]
    / "skills/delegate-to-claude/current/scripts/invoke_claude.cmd"
)


@unittest.skipUnless(os.name == "nt", "Windows CMD launcher")
class ClaudeTaskFileTest(unittest.TestCase):
    def preview(self, *args, mode="crosscheck"):
        return subprocess.run(
            [str(LAUNCHER), "-Mode", mode, "-DryRun", *args],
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
        preview = json.loads(result.stdout)
        self.assertEqual(preview["task_length"], len("short legacy input"))
        self.assertEqual(preview["tools"], "")
        self.assertEqual(preview["max_turns"], 1)
        self.assertIn("--max-turns 1", preview["claude_arguments"])
        self.assertIn("--tools=", preview["claude_arguments"])
        self.assertIn("--output-format json", preview["claude_arguments"])
        self.assertNotIn("--allowedTools", preview["claude_arguments"])
        result = self.preview("-TaskFile", "fixture.txt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"both -TaskFile and -ExpectedTaskSha256", result.stderr)

    def test_public_web_only_permissions_and_limits(self):
        for model in ("claude-opus-5-6", "claude-sonnet-5-6"):
            with self.subTest(model=model):
                result = self.preview("-Task", "fixture", "-Model", model, mode="public-web-research")
                self.assertEqual(result.returncode, 0, result.stderr)
                preview = json.loads(result.stdout)
                self.assertFalse(preview["request_sent"])
                self.assertFalse(preview["allow_retry"])
                self.assertEqual(preview["tools"], "WebSearch,WebFetch")
                self.assertIsNone(preview["max_turns"])
                self.assertNotIn("--max-turns", preview["claude_arguments"])
                self.assertEqual(preview["timeout_seconds"], 300)
                args = shlex.split(preview["claude_arguments"])
                for flag in ("-p", "--safe-mode", "--restricted", "--strict-mcp-config",
                             "--no-session-persistence", "--verbose", "--system-prompt"):
                    self.assertEqual(args.count(flag), 1, flag)
                for flag, value in {
                    "--model": model, "--permission-mode": "dontAsk",
                    "--output-format": "stream-json", "--setting-sources": "",
                    "--tools": "WebSearch,WebFetch", "--allowedTools": "WebSearch,WebFetch",
                }.items():
                    self.assertEqual(args.count(flag), 1, flag)
                    self.assertEqual(args[args.index(flag) + 1], value, flag)
                self.assertFalse({"--resume", "--continue", "--mcp-config", "--fallback-model"} & set(args))

    def test_public_web_opt_in_limit_and_crosscheck_hard_limit(self):
        result = self.preview("-Task", "fixture", "-Model", "claude-opus-5-6",
                              "-MaxTurns", "6", mode="public-web-research")
        self.assertEqual(result.returncode, 0, result.stderr)
        preview = json.loads(result.stdout)
        self.assertEqual(preview["max_turns"], 6)
        self.assertIn("--max-turns 6", preview["claude_arguments"])
        blocked = self.preview("-Task", "fixture", "-MaxTurns", "2")
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn(b"MaxTurns exceeds", blocked.stderr)

    def test_public_web_rejects_unapproved_model_replay_and_extra_time(self):
        model = ("-Model", "claude-opus-5-6")
        for args, message in [
            ((), b"explicit cross-validation model"),
            (("-Model", "opus"), b"explicit cross-validation model"),
            ((*model, "-AllowRetry"), b"forbids replay"),
            ((*model, "-TimeoutSeconds", "301"), b"TimeoutSeconds exceeds"),
        ]:
            with self.subTest(args=args):
                result = self.preview("-Task", "fixture", *args, mode="public-web-research")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)

    def test_public_web_cli_version_and_exit_diagnostics(self):
        harness = r"""
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    (Resolve-Path invoke_claude.ps1).Path, [ref]$null, [ref]$null)
$helpers = $ast.FindAll({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
    $node.Name -in @('Assert-PublicWebClaudeVersion', 'Read-ClaudeExitResultSubtype')
}, $false)
foreach ($helper in $helpers) { . ([scriptblock]::Create($helper.Extent.Text)) }
$inputData = ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd())
foreach ($version in $inputData.versions) {
    try {
        Assert-PublicWebClaudeVersion $version
        Write-Output 'accepted'
    } catch {
        Write-Output $_.Exception.Message
    }
}
foreach ($record in $inputData.records) {
    $subtype = Read-ClaudeExitResultSubtype $record.output $record.stream
    if ($subtype) { Write-Output $subtype } else { Write-Output 'no subtype' }
}
"""
        result = json.dumps({"type": "result", "subtype": "error_during_execution",
                             "errors": ["details to keep out of the exception"]})
        stream = '\n'.join(['{"type":"assistant","subtype":"error_internal"}', result])
        inputs = {
            "versions": ["2.1.347.0", "", "2.1.354", "2.1.358.0"],
            "records": [
                {"output": result, "stream": False},
                {"output": stream, "stream": True},
                {"output": '{"type":"result","subtype":"error_private text"}', "stream": True},
            ],
        }
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", harness],
            input=json.dumps(inputs).encode(), capture_output=True, cwd=LAUNCHER.parent, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        old, unknown, *rest = proc.stdout.decode().splitlines()
        for blocked in (old, unknown):
            self.assertIn("requires Claude Code 2.1.354 or newer", blocked)
            self.assertIn("No request was sent", blocked)
        self.assertEqual(rest, ["accepted", "accepted", "error_during_execution",
                                "error_during_execution", "no subtype"])

    def test_public_web_requires_matching_tool_results_and_effective_model(self):
        # Parse the wrapper without executing its authentication or process startup code.
        harness = r"""
$ErrorActionPreference = 'Stop'
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    (Resolve-Path invoke_claude.ps1).Path, [ref]$null, [ref]$null)
$starts = $ast.FindAll({
    param($node)
    $node -is [System.Management.Automation.Language.InvokeMemberExpressionAst] -and
    $node.Member.Value -eq 'Start'
}, $true)
if ($starts.Count -ne 1) { throw 'Expected one CLI process start site' }
for ($node = $starts[0]; $node; $node = $node.Parent) {
    if ($node -is [System.Management.Automation.Language.LoopStatementAst]) { throw 'CLI retry loop' }
}
$helpers = $ast.FindAll({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
    $node.Name -in @('Test-PublicWebUrl', 'Read-PublicWebResult')
}, $false)
foreach ($helper in $helpers) { . ([scriptblock]::Create($helper.Extent.Text)) }
foreach ($fixture in (ConvertFrom-Json -InputObject ([Console]::In.ReadToEnd()))) {
    try {
        Read-PublicWebResult $fixture.stream $fixture.model | ConvertTo-Json -Compress -Depth 12
    } catch {
        @{error = $_.Exception.Message} | ConvertTo-Json -Compress
    }
}
"""
        model, other = "claude-opus-5-6", "claude-sonnet-5-6"
        url = "https://example.org/report"
        session_id = "fixture-session"
        init = {"type": "system", "subtype": "init", "tools": ["WebSearch", "WebFetch"], "mcp_servers": [],
                "session_id": session_id}

        def call(tool, key, **inputs):
            block = {"type": "tool_use", "name": tool, "id": key, "input": inputs}
            return {"type": "assistant", "session_id": session_id, "message": {"model": model, "content": [block]}}

        def reply(key, content, error=False):
            block = {"type": "tool_result", "tool_use_id": key, "content": content, "is_error": error}
            return {"type": "user", "session_id": session_id, "message": {"content": [block]}}

        usage = {"provider": "firstParty", "outputTokens": 15}
        result = {"type": "result", "session_id": session_id, "modelUsage": {model: usage},
                  "result": '{"status":"completed"}'}
        search = [call("WebSearch", "a", query="reports"), reply("a", url)]
        fetch = [call("WebFetch", "b", url=url), reply("b", "public report text")]
        valid = [init, *search, *fetch, result]
        alias = dict(result, modelUsage={"alias": dict(usage, canonicalModel=model)})
        haiku = "claude-haiku-5-5"
        with_haiku = dict(result, modelUsage={model: usage, haiku: usage})
        cases = {"ok": valid, "canonical": [*valid[:-1], alias],
                 "internal Haiku accounting": [*valid[:-1], with_haiku]}
        errors = {}
        for name, events in {
            "no search": fetch,
            "no fetch": search,
            "no search hits": [search[0], reply("a", "none"), *fetch],
            "failed search": [search[0], reply("a", url, True), *fetch],
            "failed fetch": [*search, fetch[0], reply("b", "denied", True)],
            "unflagged denial": [*search, fetch[0], reply("b", "denied")],
            "array denial": [*search, fetch[0], reply("b", [{"type": "text", "text": "denied"}])],
            "zero status": [*search, fetch[0], dict(reply("b", "Access denied"), tool_use_result={"code": 0})],
            "private fetch": [*search, call("WebFetch", "b", url="http://127.0.0.1/"), fetch[1]],
            "redirect": [*search, fetch[0], dict(fetch[1], tool_use_result={"code": 302})],
            "wrong id": [*search, fetch[0], reply("c", "text")],
        }.items():
            cases[name] = [init, *events, result]
            errors[name] = "WebSearch and WebFetch"
        for name, events in {
            "forbidden tool": [*valid[:-1], call("Read", "c"), result],
            "extra permission": [dict(init, tools=[*init["tools"], "Bash"]), *valid[1:]],
            "connector": [dict(init, mcp_servers=["fixture"]), *valid[1:]],
        }.items():
            cases[name] = events
            errors[name] = "Unexpected tool"
        cases["different session"] = [*valid[:-1], dict(result, session_id="other-session")]
        cases["no init"] = valid[1:]
        errors["different session"] = errors["no init"] = "one initialized session"
        wrong_assistant = dict(search[0], message=dict(search[0]["message"], model=other))
        cases["assistant model mismatch"] = [init, wrong_assistant, search[1], *fetch, result]
        errors["assistant model mismatch"] = "model could not be verified"
        haiku_assistant = dict(search[0], message=dict(search[0]["message"], model=haiku))
        cases["Haiku assistant despite requested usage"] = [
            init, haiku_assistant, search[1], *fetch, with_haiku,
        ]
        errors["Haiku assistant despite requested usage"] = "model could not be verified"
        cases["no assistant events"] = [init, with_haiku]
        errors["no assistant events"] = "model could not be verified"
        for name, models in {
            "absent": {}, "wrong": {other: usage}, "multiple": {model: usage, other: usage},
            "Haiku only": {haiku: usage},
            "third-party Haiku": {model: usage, haiku: dict(usage, provider="gateway")},
            "contradiction": {model: dict(usage, canonicalModel=other)},
            "wrong provider": {model: dict(usage, provider="other")},
            "no output": {model: dict(usage, outputTokens=0)},
        }.items():
            cases[name] = [*valid[:-1], dict(result, modelUsage=models)]
            errors[name] = "model could not be verified"

        sonnet_case = "Sonnet with internal Haiku accounting"
        cases[sonnet_case] = [
            dict(event, message=dict(event["message"], model=other)) if event["type"] == "assistant"
            else dict(event, modelUsage={other: usage, haiku: usage}) if event["type"] == "result"
            else event
            for event in cases["internal Haiku accounting"]
        ]
        fixtures = [{"model": other if name == sonnet_case else model,
                     "stream": "\n".join(map(json.dumps, events))}
                    for name, events in cases.items()]
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", harness],
            input=json.dumps(fixtures).encode(), capture_output=True, cwd=LAUNCHER.parent, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        rows = proc.stdout.splitlines()
        self.assertEqual(len(rows), len(cases), proc.stderr)
        for name, row in zip(cases, rows):
            with self.subTest(name=name):
                parsed = json.loads(row)
                if name in errors:
                    self.assertIn(errors[name], parsed["error"])
                else:
                    self.assertEqual(parsed["Result"], cases[name][-1])
                    self.assertEqual(parsed["VerifiedModel"], other if name == sonnet_case else model)
                    search_hit, opened = parsed["Evidence"]
                    self.assertEqual(search_hit["query"], "reports")
                    self.assertEqual(search_hit["result_urls"], [url])
                    self.assertEqual(opened["url"], url)
