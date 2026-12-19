---
name: handoff-manager
description: "명시적으로 호출했을 때 대상 프로젝트의 검증된 상태를 인수인계 문서로 작성·점검한다. Core 연결은 필요하지 않으며 프로젝트 없는 채팅 분석은 대상이 아니다."
---

# Handoff Manager

- 목적: 검증된 프로젝트 상태를 다음 세션에 전달한다.
- 읽는 시점: 사용자가 이 스킬을 명시적으로 호출했을 때.
- 책임: 프로젝트는 현재 상태와 정책을, 이 스킬은 작성·점검 절차를 소유한다.
- 상태: PC 공통 스킬. 대상 프로젝트가 필요하고 Core 연결은 선택이다.
- 관련 권위: 현재 사용자 요청과 대상 프로젝트에 이미 적용되는 정책.

## 실행 문맥

사용자의 명시적 스킬 호출에만 실행한다. 일반 인수인계 요청이나 스킬 수정·점검은 실행 호출이 아니다. 대상 프로젝트 root를 현재 문맥에서 확인하고 불명확하면 대상만 묻는다. 프로젝트 없는 채팅에서는 프로젝트를 임의 생성하지 않는다.

대상에 이미 존재하는 진입·정책·현재 상태를 읽는다. Core가 없어도 아래 절차를 실행할 수 있다. Core·extension·AGENTS.md·PROJECT_RULES.md의 설치나 생성을 전제하지 않는다.

- **점검**은 읽기 전용이다. 작성·갱신 요청이 명확하지 않으면 점검까지만 한다. 파일·백업·캐시를 만들거나 Git에 쓰지 않는다. 상태 파일이 없으면 누락 경로와 영향을 보고한다. 읽을 수 없는 파일은 미확인으로 보고하고 덮어쓰지 않는다.
- **작성·갱신**은 명시적으로 요청된 범위에서만 진행한다. 점검 뒤 수정까지 요청했으면 확인된 결함을 그 범위에서 고친다.

Prepare a concise, evidence-backed handoff that lets the next session resume without relying on chat memory.

## Workflow

1. Read controlling instructions completely.
   - Read project entrypoints, applicable global/project rules, document-maintenance rules, and the existing handoff.
   - Read stage or tool instructions only when they control the active work.
2. Select one state source.
   - Use the user-designated path, then the project's declared state path, then `SESSION_HANDOFF.md` if neither is specified. A missing declared file does not change the destination. A separately requested output does not move the project's state source.
   - Treat any `NEXT_SESSION_TASK.md` as a derived execution view, not a second state source.
3. Gather current evidence.
   - Record the current goal and scope, source inputs, implementation state, completed work, interruption point, first unstarted action, blockers, risks, decisions, and relevant artifacts.
4. Verify claims before writing.
   - Confirm referenced files exist and identify the actual latest usable version from content and timestamps, not filenames alone.
   - Compare counts, durations, statuses, and verification levels with primary outputs or reports.
   - Inspect validation surfaces far enough to confirm they support the claimed review action. Do not call a page playback-capable if it only shows metadata.
   - Distinguish generated, parsed, structure-validated, tool-validated, app-validated, and user-approved states.
   - Claim portable resumption only if the receiving environment can recover the required file versions. Verify publication before claiming a version is available remotely. If availability is unverified, record the local dependency and what must be checked before resuming. Preserve existing files when a candidate copy is known to be older.
   - Treat automatic audit success as a limited check, not content or user approval.
   - Scan linked guides and reports for stale or superseded instructions and label them accordingly.
5. Keep only resumable unresolved state.
   - Retain the current unresolved cause, required decision, restart condition, and confirmed counterevidence that changes the next choice. Exclude temporary failure counts, verbose attempt sequences, a failure ledger, and expired stop state. Distinguish user decisions from Agent interpretations; an interpretation does not create a new user prohibition.
6. Separate and deduplicate.
   - Keep project-specific facts, paths, run IDs, decisions, blockers, and next actions in the handoff.
   - Link to general operating rules instead of copying them. Keep a short task-specific warning only when it prevents an immediate repeated mistake.
   - Mark historical artifacts whose instructions are no longer active.
7. For a review, report findings and their evidence in the current response and stop before step 8.
   - For a requested write, compare the draft with the existing file. Skip writing and backups if there is no change.
   - Before changing an existing file, follow the project's backup policy. If no policy exists, back up the original under `temp/backups/YYYY-MM-DD/original_filename.bak_YYYY-MM-DD_HHMM` within the workspace. Use an unused suffix if the name is taken. Confirm the required backup matches the original before editing. If preservation fails or the destination changed since inspection, pause that write and recheck it.
8. Write the handoff with concise sections.
   - Include purpose and read order, current goal, key terms, source inputs, resume checkpoint, implementation/completed work, verification state, active blockers/risks, important artifacts, and next actions. Include a start prompt in the document only when the user or project requests it.
   - Give every important artifact a complete project-relative path and a status such as active, historical, superseded, or pending verification.
   - If a derived next-task document is kept, state its role, when to read it, and retention/expiry condition within its first 10 lines. Do not duplicate current state there.
9. Verify after writing.
   - Re-read every changed file and check for NUL bytes and expected sections.
   - Check referenced paths, document size limits, single-source consistency, and conflicts with linked instructions.
   - Using only the project entry instructions, policy, and handoff, reconstruct the goal and scope, completed work and verification evidence, approvals and exclusions, blockers and restart conditions, and the first action and its success criterion. In review mode, report missing answers. In write mode, correct them within the approved scope and recheck.
   - Run available project document checks and diff checks. Record any unresolved validation issue as an active blocker; do not report a clean handoff when checks fail.
10. Report the result.
   - List changed files, verification performed, remaining gaps, backup path or backup-policy reason, dedupe decisions, and unapplied instruction proposals.
   - At the end of the final response, provide a short next-session start prompt in a copyable code block.

## Safety Rules

- Apply existing user or project authorization for local stage/commit to this handoff task without requiring a new commit request. Honor explicit user prohibition or deferral, exclude unrelated changes, and do not treat this skill alone as new Git authorization.
- Require separate authorization for push, publication, opening pull requests, and other external writes.
- Preserve existing authorization and exclusions in the handoff and next-session prompt; do not invent a no-Git instruction or present an Agent interpretation as a user prohibition.
- Keep deliverables at the destination allowed by the owning project or the user; do not copy them outside the project to avoid uncommitted changes.
- Do not delete or overwrite project-specific context without clear authorization.
- Do not trust external Agent output as final truth; label it as an Agent result or verification target.
