---
name: delegate-to-claude
description: "Delegate one bounded task to the locally installed Claude Code CLI in headless mode and return structured results for Codex to verify. Use when the user explicitly asks Claude, Claude Code, or Anthropic to perform a single-pass cross-check, code review, challenge, local project investigation, or requirements verification as an external worker."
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

Public web research with Opus 5.6 or Sonnet 5.6 requires Claude Code 2.1.354
or later. The wrapper checks the executable version before authentication.
If it is older, update Claude Code and confirm the executable with `-CheckCli`.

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
- `public-web-research`: only for the approved independent research draft in
  four-agent cross-validation. Pass `-Mode public-web-research`, the explicitly
  assigned Opus 5.6 or Sonnet 5.6 model, and only the approved public question
  and constraints. Use the same task-file/hash and network approval procedure
  as for `crosscheck`. Review of peers still uses `crosscheck`.
- `review`: inspect a specific file set or diff without editing.
- `challenge`: find counterexamples, hidden assumptions, and failure modes.
- `research`: investigate a bounded part of the local project without editing.
- `verify`: inspect requirements, tests, and claimed results without editing.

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

Parse the JSON result, verify its claims with Codex, and report Claude's
contribution separately from Codex's conclusion.
Report the models listed in `models_used`; label `requested_model` as the request.
If `models_used` is empty, report that the execution model is unverified.

Public web research must also return wrapper-verified `web_tool_evidence`
from the CLI event stream for successful search and page retrieval. Check that
the sources cited in the draft match the evidence and support its claims.
`verified_model` identifies the model that answered in public web mode.
`models_used` retains the CLI usage breakdown, which may include internal
Haiku 5.5 usage alongside the answering model.
An answer that merely lists URLs does not pass. The invocation still counts
as the model's one draft call. For public web research the wrapper omits
`--max-turns` unless you explicitly pass a positive `-MaxTurns`. The 300-second
timeout and the same subscription allowance still apply.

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

- Make at most one Claude call per user request by default. In four-agent cross-validation, make only the prescribed approved calls, one fresh invocation per model per stage. Use one-response crosscheck unless the independent draft explicitly needs approved public web research. For assessment, share earlier answers only as the approved workflow inputs. Keep the remaining hard stops.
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

- Every mode is read-only. This skill does not edit files.
- Public web research exposes only WebSearch and WebFetch. It excludes local
  and project file tools, commands, MCP servers, and session continuation.
  Use public pages without signing in. Never pass private inputs, local paths,
  credentials, or peer answers to this mode. Do not replay it on failure.
- The wrapper blocks reads outside the project root and of `.env*`, `*.pem`, and
  `*.key` files. It does not detect secrets stored in other files.
- Do not send unrelated context or hidden reasoning.
- Do not direct Claude to read `.env`, credential, token, private-key, or secret
  files under any circumstances.
- Do not add `Bash`, bypass-permission flags, session continuation, or automatic
  fallback models. Run tests and commands with Codex under normal approvals.
- Do not ask Claude to commit, push, publish, deploy, delete data, or change
  external systems.

## Failure Handling

- If Claude Code is missing or logged out, report the exact condition and stop.
- If the exact-wrapper approval is denied or the approved call fails, stop.
- If Claude and Codex disagree, adjudicate with tests, primary sources, or
  reproducible evidence rather than another model call.
