---
name: delegate-to-codex
description: "Delegate one bounded task to the locally installed Codex CLI in headless mode and return structured results for Claude to verify. Use when the user explicitly asks Codex, GPT, or OpenAI to perform a single-pass cross-check, code review, challenge, local project investigation, requirements verification, or authorized implementation as an external worker."
---

# Delegate to Codex

Call `scripts/invoke_codex.cmd` once for the bounded task. Treat Codex as an
external worker, not as a native Claude sub-agent.

## Windows CLI connection

Use the native Codex executable with an existing ChatGPT subscription login.
Do not configure an API key. On a connection-only request run this local check:

```powershell
& "<skill-dir>\scripts\invoke_codex.cmd" -CheckCli
```

This reports the executable and package version without launching Codex. It prefers
the user's npm installation and then looks for codex.exe on PATH. It does
not prove a login, an available allowance or a successful model response.
For a login question, use `codex login status` and report only the login state and method.
Use the dedicated wrapper once. Do not send a test prompt for a setup question.

## Local preview

Use `-DryRun` only to inspect the planned arguments, limits and working directory.
It neither discovers Codex nor checks credentials, contacts a provider, or consumes
the one-call allowance. It does not verify billing or authentication. Network
approval below applies only to a real delegation. Keep the same one-pass limits.

## Subscription authentication

Use Codex CLI authentication directly. No browser billing check is required.
Existing usage credits can incur extra charges after the included allowance.
Never change account settings or purchase credits.

- Never set or use `OPENAI_API_KEY` or `CODEX_API_KEY` for this skill.
- The wrapper accepts only ChatGPT plan authentication. It rejects API-key
  authentication and API-key environments.
- When included plan usage is exhausted, let the call fail or wait for
  reset. Never enable Usage credits, buy credits, switch to API billing, or
  retry with a paid provider.

## Choose a Mode

- `crosscheck`: default for a simple second opinion. Give Codex all necessary
  text in a task file. It uses GPT-6.3 Astra with high effort, receives no project tools,
  and is limited to one Codex response.
- `review`: inspect a specific file set or diff without editing.
- `challenge`: find counterexamples, hidden assumptions, and failure modes.
- `research`: investigate a bounded part of the local project without editing.
- `verify`: inspect requirements, tests, and claimed results without editing.
- `implement`: edit project files. Use only when the user authorized changes.

Do not use `review`, `research`, or `verify` when `crosscheck` can answer from
the supplied text.

Use GPT-6.3 Astra with high effort for `crosscheck` unless the user explicitly selects
another model or effort. Do not treat model strength as permission for another
Codex call.

## Run One Delegation

Resolve the exact project root and read its applicable instructions. Then run:

```powershell
& "<skill-dir>\scripts\invoke_codex.cmd" `
  -Mode crosscheck `
  -TaskFile "<absolute-path-to-UTF8-task-file>" `
  -ExpectedTaskSha256 "<SHA-256 of the exact file bytes>" `
  -ProjectPath "<project-root>"
```

Write the original question, candidate result, and exact verification question as UTF-8 without a BOM. Get the SHA-256 with `Get-FileHash -Algorithm SHA256 -LiteralPath`. For multiline or quoted input use the file option so the CMD launcher receives only the path and expected hash. Use `-DryRun` with the same arguments to compare `task_sha256` and `task_length` before the network call. The wrapper rejects a mismatch before authentication. Legacy `-Task` accepts a short single-line argument.

For implementation, pass `-Mode implement`. When parallel editing is useful
and the target is a Git repository, also pass `-Worktree`.

Parse the JSON result, verify its claims with Claude, and report Codex's
contribution separately from Claude's conclusion.
Report the models listed in `models_used`; label `requested_model` as the request.
If `models_used` is empty, report that the execution model is unverified.

## Network Approval

Codex authentication does not grant Claude network permission. `codex exec`
contacts OpenAI and may send supplied project context, so the Claude Code
permission mode can require an approval.

- Invoke the dedicated CMD wrapper through the normal Claude Code permission
  prompt. Do not run it in a restricted sandbox first.
- Resolve the exact wrapper relative to the installed SKILL.md. Check that
  it belongs to this skill and use only the scope of the current delegation.
  Never request broad or persistent command permissions.
- If approval is refused, stop the delegation and report the blocker.

## Hard Stop Rules

- Make at most one Codex call per user request by default. In the four-agent-cross-validation workflow, make only its prescribed calls covered by explicit approval or valid delegation, using a separate one-response crosscheck for each stage. For those stages, share earlier answers only as the approved workflow inputs. Keep the remaining hard stops.
- After receiving Codex's result, return to Claude for adjudication. Only
  transfer an earlier answer as an approved input to a separate stage of
  four-agent-cross-validation. Keep each invocation in a fresh session.
- Direct each cross-validation assessment at the other models' answers. The
  reviewer can state how those assessments affected its conclusion. In other
  delegations, never ask Codex to re-check, improve, or critique its own answer.
- Never retry automatically after a timeout, budget stop, invalid JSON,
  authentication failure, nonzero exit, or incomplete result.
- Treat a duplicate-request suppression error as final. Use `-AllowRetry` only
  when the user explicitly requests another Codex call, or for the one
  scoped approval replay after a confirmed sandbox denial before Codex replied.
- Do not raise `TimeoutSeconds` or `Effort` merely
  because Codex was inconclusive. Report the uncertainty instead.
- Do not loop until consensus, quota exhaustion, or session exhaustion.

## Editing and Security

- Default to `crosscheck` or another read-only mode.
- Do not infer permission to edit from a request to review or verify.
- Do not let Claude and Codex edit the same files concurrently.
- Do not send unrelated context or hidden reasoning.
- Do not direct Codex to read `.env`, credential, token, private-key, or secret
  files under any circumstances.
- Do not add sandbox or approval bypass flags, session continuation, or automatic
  fallback models. Run tests and commands with Claude under normal approvals.
- Do not ask Codex to commit, push, publish, deploy, delete data, or change
  external systems unless the user separately authorizes that action.

## Failure Handling

- If Codex is missing or logged out, report the exact condition and stop.
- If the exact-wrapper approval is denied or the approved call fails, stop.
- If Codex and Claude disagree, adjudicate with tests, primary sources, or
  reproducible evidence rather than another model call.
