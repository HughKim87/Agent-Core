[CmdletBinding(DefaultParameterSetName="Run")]
param(
    [Parameter(Mandatory = $true, ParameterSetName="Run")]
    [ValidateSet("crosscheck", "review", "challenge", "research", "verify")]
    [string]$Mode,

    [Parameter(ParameterSetName="Run")]
    [ValidateNotNullOrEmpty()]
    [string]$Task,

    [Parameter(ParameterSetName="Run")]
    [ValidateNotNullOrEmpty()]
    [string]$ProjectPath = (Get-Location).Path,

    [Parameter(ParameterSetName="Run")]
    [ValidatePattern("^[A-Za-z0-9._-]+$")]
    [string]$Model = "auto",

    [Parameter(ParameterSetName="Run")]
    [ValidateSet("auto", "low", "medium", "high", "xhigh", "max")]
    [string]$Effort = "auto",

    [Parameter(ParameterSetName="Run")]
    [ValidateRange(0, 900)]
    [int]$TimeoutSeconds = 0,

    [Parameter(ParameterSetName="Run")]
    [switch]$AllowRetry,

    [Parameter(ParameterSetName="Run")]
    [switch]$DryRun,

    [Parameter(ParameterSetName="Run")]
    [ValidateNotNullOrEmpty()]
    [string]$TaskFile,

    [Parameter(ParameterSetName="Run")]
    [ValidatePattern('\A[0-9A-Fa-f]{64}\z')]
    [string]$ExpectedTaskSha256,

    [Parameter(Mandatory = $true, ParameterSetName="Check")]
    [switch]$CheckCli
)

$ErrorActionPreference = "Stop"

function Resolve-CodexExecutable {
    $native = Join-Path $env:APPDATA "npm\node_modules\@openai\codex\node_modules\@openai\codex-win32-x64\vendor\x86_64-pc-windows-msvc\bin\codex.exe"
    if (Test-Path -LiteralPath $native -PathType Leaf) {
        return Get-Item -LiteralPath $native
    }
    $candidate = Get-Command -Name 'codex.exe' -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $candidate) { throw "Native Codex CLI (codex.exe) not found in the user installation or PATH." }
    return Get-Item -LiteralPath $candidate.Source
}

if ($PSCmdlet.ParameterSetName -eq "Check") {
    $exe = Resolve-CodexExecutable
    # codex.exe has no file version; the npm package records it.
    $package = Join-Path $env:APPDATA "npm\node_modules\@openai\codex\package.json"
    $version = if ($exe.FullName.StartsWith((Split-Path $package), [System.StringComparison]::OrdinalIgnoreCase) -and (Test-Path -LiteralPath $package)) {
        (Get-Content -LiteralPath $package -Raw | ConvertFrom-Json).version
    } else { $exe.VersionInfo.ProductVersion }
    [ordered]@{
        status = "cli_found"
        executable = $exe.FullName
        product = "Codex CLI"
        version = $version
        authentication = "not_checked"
        billing = "not_checked"
        request_sent = $false
    } | ConvertTo-Json
    exit 0
}

$modeConfiguration = @{
    crosscheck = @{
        Sandbox = "none"
        DefaultTimeoutSeconds = 180
        HardMaxTimeoutSeconds = 300
        DefaultEffort = "high"
        MaxTaskCharacters = 60000
        Instruction = "Perform one independent cross-check using only the supplied task text. Do not inspect project files. Give one verdict and stop; do not revise your own answer."
    }
    review = @{
        Sandbox = "read-only"
        DefaultTimeoutSeconds = 180
        HardMaxTimeoutSeconds = 300
        DefaultEffort = "medium"
        MaxTaskCharacters = 100000
        Instruction = "Review only the requested project scope. Do not edit files. Report concrete findings supported by file evidence, then stop."
    }
    challenge = @{
        Sandbox = "read-only"
        DefaultTimeoutSeconds = 120
        HardMaxTimeoutSeconds = 240
        DefaultEffort = "medium"
        MaxTaskCharacters = 100000
        Instruction = "Challenge the supplied conclusion once. Do not edit files. Find counterexamples, hidden assumptions, regressions, and safer alternatives, then stop."
    }
    research = @{
        Sandbox = "read-only"
        DefaultTimeoutSeconds = 300
        HardMaxTimeoutSeconds = 600
        DefaultEffort = "medium"
        MaxTaskCharacters = 100000
        Instruction = "Investigate only the bounded local project scope. Do not edit files or use external web tools. Distinguish evidence from inference, then stop."
    }
    verify = @{
        Sandbox = "read-only"
        DefaultTimeoutSeconds = 180
        HardMaxTimeoutSeconds = 300
        DefaultEffort = "medium"
        MaxTaskCharacters = 100000
        Instruction = "Verify the stated requirements, implementation, and test coverage by inspection. Do not edit files. Use shell commands only to read files. Identify exact checks Claude should run, then stop."
    }
}

$selectedConfiguration = $modeConfiguration[$Mode]

$hasInlineTask = $PSBoundParameters.ContainsKey("Task")
$hasTaskFile = $PSBoundParameters.ContainsKey("TaskFile")
$hasExpectedHash = $PSBoundParameters.ContainsKey("ExpectedTaskSha256")
if ($hasInlineTask -eq $hasTaskFile -or $hasTaskFile -ne $hasExpectedHash) {
    throw "Supply either -Task or both -TaskFile and -ExpectedTaskSha256."
}

$taskSha256 = $null
if ($hasTaskFile) {
    $taskItem = Get-Item -LiteralPath $TaskFile
    if ($taskItem -isnot [System.IO.FileInfo]) {
        throw "TaskFile must be a filesystem file."
    }
    if ($taskItem.Length -gt (4 * [int]$selectedConfiguration.MaxTaskCharacters)) {
        throw "TaskFile is too large for $Mode mode."
    }
    $taskBytes = [System.IO.File]::ReadAllBytes($taskItem.FullName)
    $sha256 = [System.Security.Cryptography.SHA256]::Create()
    try {
        $taskSha256 = [System.BitConverter]::ToString($sha256.ComputeHash($taskBytes)).Replace("-", "")
    } finally {
        $sha256.Dispose()
    }
    if ($taskSha256 -ne $ExpectedTaskSha256) {
        throw "TaskFile SHA-256 does not match ExpectedTaskSha256. No request was sent."
    }
    $Task = [System.Text.UTF8Encoding]::new($false, $true).GetString($taskBytes)
    if ([string]::IsNullOrWhiteSpace($Task) -or $Task.StartsWith([string][char]0xFEFF, [System.StringComparison]::Ordinal)) {
        throw "TaskFile must contain non-blank UTF-8 text without a BOM."
    }
}

if ($Task.Length -gt [int]$selectedConfiguration.MaxTaskCharacters) {
    throw "Task is too large for $Mode mode. Limit: $($selectedConfiguration.MaxTaskCharacters) characters."
}

$resolvedProjectPath = (Resolve-Path -LiteralPath $ProjectPath).Path
if (-not (Test-Path -LiteralPath $resolvedProjectPath -PathType Container)) {
    throw "ProjectPath is not a directory: $resolvedProjectPath"
}

$effectiveTimeoutSeconds = if ($TimeoutSeconds -gt 0) {
    $TimeoutSeconds
} else {
    [int]$selectedConfiguration.DefaultTimeoutSeconds
}
if ($effectiveTimeoutSeconds -gt [int]$selectedConfiguration.HardMaxTimeoutSeconds) {
    throw "TimeoutSeconds exceeds the hard limit for $Mode mode: $($selectedConfiguration.HardMaxTimeoutSeconds)."
}

$effectiveEffort = if ($Effort -eq "auto") {
    [string]$selectedConfiguration.DefaultEffort
} else {
    $Effort
}

$effectiveModel = if ($Model -eq "auto" -and $Mode -eq "crosscheck") {
    "gpt-6.3-astra"
} else {
    $Model
}

# Equivalent of the Claude launcher's safe mode: no project instructions,
# skills, hooks, plugins or web tools. Codex has no option to skip the global AGENTS.md. prefer_mxc is the Windows sandbox that can
# read project files; the default one denied reads in CLI 0.179.0.
$arguments = @(
    "exec",
    "-c", "model_reasoning_effort=$effectiveEffort",
    "-c", "approval_policy=never",
    "-c", "project_doc_max_bytes=0",
    "-c", "skills.include_instructions=false",
    "-c", "web_search=disabled",
    "--ignore-user-config",
    "--ignore-rules",
    "--ephemeral",
    "--no-subagents",
    "--skip-git-repo-check",
    "--enable", "prefer_mxc",
    "--disable", "apps",
    "--disable", "plugins",
    "--disable", "hooks",
    "--disable", "browser_use",
    "--disable", "in_app_browser",
    "--disable", "computer_use",
    "--disable", "image_generation"
)

if ($effectiveModel -ne "auto") {
    $arguments += @("-m", $effectiveModel)
}

if ($selectedConfiguration.Sandbox -eq "none") {
    $arguments += @("-s", "read-only", "--disable", "shell_tool", "--disable", "unified_exec", "--disable", "view_image")
} else {
    # Read-only access confined to the project root, with common secret files denied.
    $arguments += @(
        "-c", "default_permissions='limited'",
        "-c", "permissions.limited.filesystem={':workspace_roots'={'.'='read','**/.env*'='deny','**/*.pem'='deny','**/*.key'='deny'}}"
    )
}

$arguments += "-"

$reportedRoot = if ($Mode -eq 'crosscheck') { 'No project access' } else { $resolvedProjectPath }
$prompt = @"
You are an external Codex worker delegated by Claude.

Mode: $Mode
Project root: $reportedRoot

Mode instruction:
$($selectedConfiguration.Instruction)

Task:
$Task

Operating rules:
- Perform one bounded pass and stop.
- Work only inside the supplied project.
- Except in crosscheck mode, look for applicable PROJECT_RULES.md, AGENTS.md, and CLAUDE.md files before acting and follow their project instructions.
- Do not read or modify .env files, credentials, tokens, private keys, or secret stores.
- Preserve unrelated user changes.
- Do not expose hidden chain-of-thought.
- Keep the summary under 200 words and return at most 10 findings.
- Return exactly one JSON object with no Markdown fence and these fields:
  status: completed, blocked, or failed
  summary: string
  findings: array of objects with severity, message, file, and line
  files_changed: array of strings
  verification: array of strings
  risks: array of strings
- Use an empty string and line 0 when a finding has no file location.
- If evidence is insufficient, return blocked or state uncertainty. Do not continue searching indefinitely.
"@


$utf8NoBom = [System.Text.UTF8Encoding]::new($false)
$promptBytes = $utf8NoBom.GetBytes($prompt)

if ($DryRun) {
    $sha256 = [System.Security.Cryptography.SHA256]::Create()
    try {
        $promptSha256 = [System.BitConverter]::ToString($sha256.ComputeHash($promptBytes)).Replace("-", "")
    } finally {
        $sha256.Dispose()
    }
    [ordered]@{
        status = "dry_run"
        codex_command = "codex"
        project_path = $resolvedProjectPath
        mode = $Mode
        model = if ($effectiveModel -eq "auto") { "codex-configured-default" } else { $effectiveModel }
        effort = $effectiveEffort
        sandbox = [string]$selectedConfiguration.Sandbox
        timeout_seconds = $effectiveTimeoutSeconds
        billing_mode = "not checked (dry run)"
        task_length = $Task.Length
        task_input = if ($hasTaskFile) { "file" } else { "inline" }
        task_sha256 = $taskSha256
        prompt_sha256 = $promptSha256
        request_sent = $false
        allow_retry = [bool]$AllowRetry
        codex_arguments = $arguments -join " "
    } | ConvertTo-Json -Depth 5
    exit 0
}

$codexCommand = Resolve-CodexExecutable
foreach ($key in @("CODEX_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL")) {
    if (Test-Path -LiteralPath "Env:$key") {
        throw "External API or provider configuration detected ($key). Use a ChatGPT subscription session."
    }
}

$ErrorActionPreference = "Continue"
$authText = (& $codexCommand.FullName login status 2>&1 | Out-String).Trim()
$authExit = $LASTEXITCODE
$ErrorActionPreference = "Stop"
if ($authExit -ne 0) {
    throw "Codex is not logged in. Run 'codex login' first."
}
if ($authText -notmatch "Logged in using ChatGPT") {
    throw "Codex is not using ChatGPT plan authentication. Delegation refuses API billing."
}
if (-not $AllowRetry) {
    $guardRoot = Join-Path ([System.IO.Path]::GetTempPath()) "claude-delegate-to-codex-guards"
    if (-not (Test-Path -LiteralPath $guardRoot)) {
        New-Item -ItemType Directory -Path $guardRoot | Out-Null
    }

    $guardMaterial = "$Mode`n$effectiveModel`n$resolvedProjectPath`n$Task"
    $sha256 = [System.Security.Cryptography.SHA256]::Create()
    try {
        $guardBytes = [System.Text.Encoding]::UTF8.GetBytes($guardMaterial)
        $guardHash = ([System.BitConverter]::ToString($sha256.ComputeHash($guardBytes))).Replace("-", "").ToLowerInvariant()
    } finally {
        $sha256.Dispose()
    }

    $guardPath = Join-Path $guardRoot "$guardHash.guard"
    if (Test-Path -LiteralPath $guardPath) {
        $guardAge = [DateTime]::UtcNow - (Get-Item -LiteralPath $guardPath).LastWriteTimeUtc
        if ($guardAge -lt [TimeSpan]::FromMinutes(10)) {
            throw "Duplicate Codex request suppressed for 10 minutes. Do not retry automatically."
        }
        Remove-Item -LiteralPath $guardPath -Force
    }

    try {
        $guardStream = [System.IO.File]::Open(
            $guardPath,
            [System.IO.FileMode]::CreateNew,
            [System.IO.FileAccess]::Write,
            [System.IO.FileShare]::None
        )
        $guardStream.Dispose()
    } catch [System.IO.IOException] {
        throw "Duplicate Codex request suppressed. Another identical request is already active."
    }
}

$codexProcess = $null
try {
    $processArguments = $arguments -join " "
    $processStartInfo = New-Object System.Diagnostics.ProcessStartInfo
    $processStartInfo.FileName = $codexCommand.FullName
    $processStartInfo.Arguments = $processArguments
    $processStartInfo.WorkingDirectory = $resolvedProjectPath
    $processStartInfo.UseShellExecute = $false
    # The user's global Git config is outside the readable root, and Git fails when it is denied.
    # Skipping it also drops its safe.directory entries, so trust only this project.
    $processStartInfo.EnvironmentVariables["GIT_CONFIG_GLOBAL"] = "NUL"
    $gitRoot = $resolvedProjectPath.Replace("\", "/").TrimEnd("/")
    $processStartInfo.EnvironmentVariables["GIT_CONFIG_COUNT"] = "2"
    $processStartInfo.EnvironmentVariables["GIT_CONFIG_KEY_0"] = "safe.directory"
    $processStartInfo.EnvironmentVariables["GIT_CONFIG_VALUE_0"] = $gitRoot
    $processStartInfo.EnvironmentVariables["GIT_CONFIG_KEY_1"] = "safe.directory"
    $processStartInfo.EnvironmentVariables["GIT_CONFIG_VALUE_1"] = "$gitRoot/*"
    $processStartInfo.CreateNoWindow = $true
    $processStartInfo.RedirectStandardInput = $true
    $processStartInfo.RedirectStandardOutput = $true
    $processStartInfo.RedirectStandardError = $true

    if ($processStartInfo.PSObject.Properties.Name -contains "StandardInputEncoding") {
        $processStartInfo.StandardInputEncoding = $utf8NoBom
    }
    if ($processStartInfo.PSObject.Properties.Name -contains "StandardOutputEncoding") {
        $processStartInfo.StandardOutputEncoding = $utf8NoBom
    }
    if ($processStartInfo.PSObject.Properties.Name -contains "StandardErrorEncoding") {
        $processStartInfo.StandardErrorEncoding = $utf8NoBom
    }

    $codexProcess = New-Object System.Diagnostics.Process
    $codexProcess.StartInfo = $processStartInfo
    if (-not $codexProcess.Start()) {
        throw "Codex process could not be started."
    }

    $stdoutTask = $codexProcess.StandardOutput.ReadToEndAsync()
    $stderrTask = $codexProcess.StandardError.ReadToEndAsync()
    $codexProcess.StandardInput.BaseStream.Write($promptBytes, 0, $promptBytes.Length)
    $codexProcess.StandardInput.Close()

    $completed = $codexProcess.WaitForExit($effectiveTimeoutSeconds * 1000)
    if (-not $completed) {
        try {
            Stop-Process -Id $codexProcess.Id -Force -ErrorAction SilentlyContinue
            $codexProcess.WaitForExit(5000) | Out-Null
        } catch {
            # Preserve the original timeout as the user-facing failure.
        }
        throw "Codex exceeded the hard timeout of $effectiveTimeoutSeconds seconds. Do not retry automatically."
    }

    $codexProcess.WaitForExit()
    $stdoutText = $stdoutTask.Result
    $stderrText = $stderrTask.Result
    $codexExitCode = $codexProcess.ExitCode

    if ($codexExitCode -ne 0) {
        if ($stderrText.Length -gt 4000) {
            $stderrText = $stderrText.Substring(0, 4000)
        }
        throw "Codex exited with code ${codexExitCode}: $stderrText"
    }

    try {
        $workerResult = $stdoutText | ConvertFrom-Json
    } catch {
        throw "Codex returned a non-JSON result payload. Do not retry automatically."
    }
    if ($null -eq $workerResult) {
        throw "Codex did not return a result payload. Do not retry automatically."
    }

    $requiredProperties = @(
        "status",
        "summary",
        "findings",
        "files_changed",
        "verification",
        "risks"
    )
    foreach ($propertyName in $requiredProperties) {
        if ($null -eq $workerResult.PSObject.Properties[$propertyName]) {
            throw "Codex result is missing required property '$propertyName'. Do not retry automatically."
        }
    }

    if ($workerResult.status -isnot [string] -or $workerResult.status -cnotin @("completed", "blocked", "failed")) {
        throw "Invalid Codex worker status. Do not retry automatically."
    }
    # Codex prints the session model in its run header, before the prompt and the worker's answer.
    $modelMatch = [regex]::Match($stderrText, '(?m)^model: (\S+)')
    $modelsUsed = @(if ($modelMatch.Success) { $modelMatch.Groups[1].Value })
    $sessionId = [regex]::Match($stderrText, '(?m)^session id: (\S+)').Groups[1].Value
    $tokensUsed = [regex]::Match($stderrText, '(?m)^tokens used\r?\n([\d,]+)', 'RightToLeft').Groups[1].Value
    [ordered]@{
        status = $workerResult.status
        mode = $Mode
        requested_model = $effectiveModel
        models_used = $modelsUsed
        limits = [ordered]@{
            timeout_seconds = $effectiveTimeoutSeconds
            effort = $effectiveEffort
            billing_mode = "chatgpt plan; usage credits not checked"
        }
        usage = [ordered]@{
            session_id = $sessionId
            tokens_used = $tokensUsed
        }
        result = $workerResult
    } | ConvertTo-Json -Depth 12
} finally {
    if ($codexProcess) {
        $codexProcess.Dispose()
    }
}
