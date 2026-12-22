---
name: delegate-to-claude
description: "Delegate one bounded task to the locally installed Claude Code CLI in headless mode and return structured results for Codex to verify. Use when the user explicitly asks Claude, Claude Code, or Anthropic to perform a single-pass cross-check, code review, challenge, local project investigation, requirements verification, or authorized implementation as an external worker."
---

# Delegate to Claude

Call `scripts/invoke_claude.cmd` once for the bounded task. Treat Claude as an
external worker, not as a native Codex sub-agent.

## Windows CLI connection

Use the native Claude Code executable with an existing Claude.ai subscription login.
Do not configure an API key. On a connection-only request run this local check:

```powershell
& "<skill-dir>\scripts\invoke_claude.cmd" -CheckCli
```

This reports the executable and file version without launching Claude. It prefers
the user's native installation and then looks for claude.exe on PATH. It does
not prove a login, an available allowance or a successful model response.
For a login question, use `claude auth status --json` and report only the login state and provider.
Use the dedicated wrapper once. Do not send a test prompt for a setup question.

## Local preview

Use `-DryRun` only to inspect the planned arguments, limits and working directory.
It neither discovers Claude nor checks credentials, contacts a provider, or consumes
the one-call allowance. It does not verify billing or authentication. Network
approval below applies only to a real delegation. Keep the same one-pass limits.

## Subscription authentication

Use Claude Code CLI authentication directly. No browser billing check is required.
Existing usage credits can incur extra charges after the included allowance.
Never change account settings or purchase credits.

- Never set or use `ANTHROPIC_API_KEY` for this skill.
- The wrapper accepts only `claude.ai` plan authentication with the first-party
  provider. It rejects API/Console authentication and API-key environments.
- Do not pass `--max-budget-usd`. A positive budget is a spending ceiling, not a
  zero-cost guarantee.
- When included plan/Agent SDK usage is exhausted, let the call fail or wait for
  reset. Never enable Usage credits, buy credits, switch to API billing, or
  retry with a paid provider.

## Choose a Mode

- `crosscheck`: default for a simple second opinion. Give Claude all necessary
  text in a task file. It uses Opus with high effort, receives no project tools,
  and is limited to one Claude response.
- `review`: inspect a specific file set or diff without editing.
- `challenge`: find counterexamples, hidden assumptions, and failure modes.
- `research`: investigate a bounded part of the local project without editing.
- `verify`: inspect requirements, tests, and claimed results without editing.
- `implement`: edit project files. Use only when the user authorized changes.

Do not use `review`, `research`, or `verify` when `crosscheck` can answer from
the supplied text.

Use Opus with high effort for `crosscheck` unless the user explicitly selects
another model or effort. Do not treat model strength as permission for another
Claude call.

## Run One Delegation

Resolve the exact project root and read its applicable instructions. Then run:

```powershell
& "<skill-dir>\scripts\invoke_claude.cmd" `
  -Mode crosscheck `
  -TaskFile "<absolute-path-to-UTF8-task-file>" `
  -ExpectedTaskSha256 "<SHA-256 of the exact file bytes>" `
  -ProjectPath "<project-root>"
```

Write the original question, candidate result, and exact verification question as UTF-8 without a BOM. Get the SHA-256 with `Get-FileHash -Algorithm SHA256 -LiteralPath`. For multiline or quoted input use the file option so the CMD launcher receives only the path and expected hash. Use `-DryRun` with the same arguments to compare `task_sha256` and `task_length` before the network call. The wrapper rejects a mismatch before authentication. Legacy `-Task` accepts a short single-line argument.

For implementation, pass `-Mode implement`. When parallel editing is useful
and the target is a Git repository, also pass a unique `-WorktreeName`.

Parse the JSON result, verify its claims with Codex, and report Claude's
contribution separately from Codex's conclusion.
Report the models listed in `models_used`; label `requested_model` as the request.
If `models_used` is empty, report that the execution model is unverified.

## Network Approval

Claude authentication does not grant Codex network permission. `claude -p`
contacts Anthropic and may send supplied project context, so the Codex sandbox
requires an external-network approval.

- Invoke the dedicated CMD wrapper with `require_escalated` immediately. Do not
  run it in the restricted sandbox first.
- Resolve the exact wrapper relative to the installed SKILL.md. Check that
  it belongs to this skill and use only the scope of the current delegation.
  Never request broad or persistent command permissions.
- If approval is refused, stop the delegation and report the blocker.

## Hard Stop Rules

- Make at most one Claude call per user request by default. In the four-agent-cross-validation workflow, make only its prescribed calls covered by explicit approval or valid delegation, using a separate one-response crosscheck for each stage. For those stages, share earlier answers only as the approved workflow inputs. Keep the remaining hard stops.
- After receiving Claude's result, return to Codex for adjudication. Only
  transfer an earlier answer as an approved input to a separate stage of
  four-agent-cross-validation. Keep each invocation in a fresh session.
- Direct each cross-validation assessment at the other models' answers. The
  reviewer can state how those assessments affected its conclusion. In other
  delegations, never ask Claude to re-check, improve, or critique its own answer.
- Never retry automatically after a timeout, budget stop, invalid JSON,
  authentication failure, nonzero exit, or incomplete result.
- Treat a duplicate-request suppression error as final. Use `-AllowRetry` only
  when the user explicitly requests another Claude call, or for the one
  scoped approval replay after a confirmed sandbox denial before Claude replied.
- Do not raise `MaxTurns`, `TimeoutSeconds`, or `Effort` merely
  because Claude was inconclusive. Report the uncertainty instead.
- Do not loop until consensus, quota exhaustion, or session exhaustion.

## Editing and Security

- Default to `crosscheck` or another read-only mode.
- Do not infer permission to edit from a request to review or verify.
- Do not let Codex and Claude edit the same files concurrently.
- Do not send unrelated context or hidden reasoning.
- Do not direct Claude to read `.env`, credential, token, private-key, or secret
  files under any circumstances.
- Do not add `Bash`, bypass-permission flags, session continuation, or automatic
  fallback models. Run tests and commands with Codex under normal approvals.
- Do not ask Claude to commit, push, publish, deploy, delete data, or change
  external systems unless the user separately authorizes that action.

## Failure Handling

- If Claude Code is missing or logged out, report the exact condition and stop.
- If the exact-wrapper approval is denied or the approved call fails, stop.
- If Claude and Codex disagree, adjudicate with tests, primary sources, or
  reproducible evidence rather than another model call.
