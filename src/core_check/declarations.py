"""Core와 소비 저장소의 기계 판독 선언 해석기.

Core 역할 선언은 Core 안에서, 소비 계약은 소비 저장소의 선언된 정책 파일
한 곳에서만 읽는다. 부모 저장소와 submodule을 한 트리로 재귀 검색하지 않는다.
"""

from __future__ import annotations

from collections.abc import Iterable
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
from urllib.parse import unquote

from .primitives import CheckError, markdown_targets, resolve_inside, visible_markdown_lines

DOCUMENT_ROLES_BLOCK = re.compile(
    r"<!--\s*core-document-roles:v2\s*-->\s*```json\s*(.*?)```", re.S
)
MODULE_LAYERS_BLOCK = re.compile(
    r"<!--\s*core-module-layers:v1\s*-->\s*```json\s*(.*?)```", re.S
)
RULE_ROUTES_BLOCK = re.compile(
    r"<!--\s*core-rule-routes:v1\s*-->(.*?)<!--\s*/core-rule-routes:v1\s*-->", re.S
)
RULE_ROUTES_MARKER = re.compile(r" {0,3}<!--[ \t]*/?core-rule-routes:v1[ \t]*-->[ \t]*")
CONSUMER_CONTRACT_BLOCK = re.compile(
    r"<!--\s*agent-core-consumer:v1\s*-->\s*```json\s*(.*?)```"
    r"\s*<!--\s*/agent-core-consumer:v1\s*-->",
    re.S,
)
COMPAT_BLOCK = re.compile(
    r"<!--\s*core-compatibility:v1\s*-->\s*```json\s*(.*?)```", re.S
)
SKIP_DIRS = {".git", "tmp", "__pycache__", ".obsidian"}
EXPERIMENTAL_ROOT = "experimental"
COMPATIBILITY_FIELDS = frozenset(
    {
        "core_version",
        "contract_version",
        "python_min",
        "required_dependencies",
        "optional_dependencies",
        "optional_capabilities",
    }
)
OPTIONAL_CAPABILITY_FIELDS = frozenset(
    {"version", "entry_module", "commands", "request_schema", "result_schema", "schemas"}
)


def walk_core_files(root: Path, suffix: str, *, include_optional: bool = False) -> Iterable[Path]:
    root = root.resolve()
    paths: list[Path] = []
    for directory, subdirs, files in os.walk(root):
        current = Path(directory)
        excluded = SKIP_DIRS
        if current == root and not include_optional:
            excluded = excluded | {EXPERIMENTAL_ROOT}
        subdirs[:] = [name for name in subdirs if name not in excluded]
        paths.extend(current / name for name in files if (current / name).suffix.lower() == suffix)
    yield from sorted(paths)


def _json_object(
    payload: str, label: str, source: Path, *, reject_duplicate_keys: bool = False
) -> dict[str, object]:
    def unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, value in pairs:
            if key in result:
                raise CheckError(f"{source}의 {label} JSON 키가 중복됐다: {key!r}")
            result[key] = value
        return result

    try:
        value = json.loads(payload, object_pairs_hook=unique_object if reject_duplicate_keys else None)
    except json.JSONDecodeError as exc:
        raise CheckError(f"{source}의 {label} JSON이 잘못됐다: {exc}") from exc
    if not isinstance(value, dict):
        raise CheckError(f"{label} 선언은 객체여야 한다")
    return value


def _single_json_declaration(root: Path, pattern: re.Pattern[str], label: str) -> dict[str, object]:
    matches: list[tuple[Path, str]] = []
    for path in walk_core_files(root, ".md"):
        for match in pattern.finditer(path.read_text(encoding="utf-8")):
            matches.append((path, match.group(1)))
    if len(matches) != 1:
        raise CheckError(f"{label} 선언이 {len(matches)}개다")
    path, payload = matches[0]
    return _json_object(payload, label, path)


def _relative_candidate(value: object, label: str) -> Path:
    if not isinstance(value, str) or not value:
        raise CheckError(f"{label}이 유효한 상대경로가 아니다")
    candidate = Path(value)
    windows = PureWindowsPath(value)
    if candidate.anchor or windows.anchor or ".." in candidate.parts or ".." in windows.parts:
        raise CheckError(f"{label}은 선언된 뿌리 안쪽의 상대경로여야 한다: {value}")
    return candidate


def _relative_path(root: Path, value: object, label: str, *, must_exist: str | None = None) -> Path:
    resolved = resolve_inside(root, _relative_candidate(value, label))
    if must_exist == "file" and not resolved.is_file():
        raise CheckError(f"{label} 파일이 없다: {value}")
    if must_exist == "dir" and not resolved.is_dir():
        raise CheckError(f"{label} 디렉터리가 없다: {value}")
    return resolved


def optional_capability_installation_state(
    core_root: Path, capability_id: str, declaration: dict[str, object]
) -> str:
    """선택 기능의 완전 설치·완전 부재를 구분하고 부분 결손을 거부한다."""
    module = declaration["entry_module"]
    module_root = _relative_path(
        core_root, str(module).replace(".", "/"), f"{capability_id}.entry_module"
    )
    artifacts: list[tuple[Path, str]] = [
        (module_root, "dir"),
        (module_root / "__main__.py", "file"),
    ]
    for field in ("request_schema", "result_schema"):
        artifacts.append(
            (_relative_path(core_root, declaration[field], f"{capability_id}.{field}"), "file")
        )
    for schema in declaration["schemas"]:  # type: ignore[union-attr]
        artifacts.append(
            (_relative_path(core_root, schema, f"{capability_id}.schemas"), "file")
        )

    present = [path.is_dir() if kind == "dir" else path.is_file() for path, kind in artifacts]
    if not any(os.path.lexists(path) for path, _ in artifacts):
        return "absent"
    missing = [
        path.relative_to(core_root).as_posix()
        for (path, _kind), exists in zip(artifacts, present)
        if not exists
    ]
    if missing:
        raise CheckError(f"{capability_id} 선택 기능이 부분 설치 상태다: {missing}")
    return "installed"


def document_roles(core_root: Path) -> dict[str, object]:
    roles = _single_json_declaration(core_root, DOCUMENT_ROLES_BLOCK, "Core 문서 역할")
    _relative_path(core_root, roles.get("core_policy"), "Core 정책", must_exist="file")
    consumer_policy = roles.get("consumer_policy")
    if not isinstance(consumer_policy, str) or not consumer_policy:
        raise CheckError("소비 정책 기본 경로가 유효하지 않다")
    candidate = Path(consumer_policy)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise CheckError("소비 정책 기본 경로는 상대경로여야 한다")
    return roles


def module_layers(core_root: Path) -> dict[str, list[str]]:
    raw = _single_json_declaration(core_root, MODULE_LAYERS_BLOCK, "모듈 계층")
    layers: dict[str, list[str]] = {}
    for layer in ("L5", "L6", "L7"):
        paths = raw.get(layer)
        if not isinstance(paths, list) or not all(isinstance(p, str) and p for p in paths):
            raise CheckError(f"모듈 계층 {layer}는 경로 배열이어야 한다")
        layers[layer] = list(paths)
    return layers


def core_policy_path(core_root: Path) -> Path:
    value = document_roles(core_root).get("core_policy")
    return _relative_path(core_root, value, "Core 정책", must_exist="file")


def consumer_policy_path(core_root: Path, consumer_root: Path) -> Path:
    value = document_roles(core_root).get("consumer_policy")
    return _relative_path(consumer_root, value, "소비 정책", must_exist="file")


def role_path(core_root: Path, role: str) -> Path:
    """v2 내부 호환 helper. Core가 소유하는 역할만 반환한다."""
    if role in {"policy", "core_policy"}:
        return core_policy_path(core_root)
    raise CheckError(f"Core가 소유하지 않는 문서 역할이다: {role}")


def _route_targets(text: str, policy: Path) -> list[str]:
    visible = "\n".join(line for _, line in visible_markdown_lines(
        text, comment_marker=RULE_ROUTES_MARKER, hide_code_spans=True
    ))
    matches = list(RULE_ROUTES_BLOCK.finditer(visible))
    if len(matches) != 1:
        raise CheckError(f"{policy}의 규칙 route 선언이 {len(matches)}개다")
    targets: list[str] = []
    in_table = False
    previous_columns = 0
    for line in matches[0].group(1).splitlines():
        row = line.strip().removeprefix("|").removesuffix("|")
        cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", row)]
        if len(cells) < 2:
            in_table = False
        elif all(re.fullmatch(r":?-+:?", cell) for cell in cells):
            in_table = previous_columns == len(cells)
        elif in_table:
            targets.extend(unquote(target) for target in markdown_targets(cells[1]))
        previous_columns = len(cells)
    return targets


def routed_rule_paths(core_root: Path) -> list[str]:
    policy = core_policy_path(core_root)
    targets = _route_targets(policy.read_text(encoding="utf-8"), policy)
    return [target for target in targets if target.startswith("rules/")]


def consumer_routed_rule_paths(core_root: Path, consumer_root: Path) -> list[str]:
    contract = consumer_contract(core_root, consumer_root)
    roots = tuple(f"{Path(value).as_posix().rstrip('/')}/" for value in contract["rule_roots"])
    policy = consumer_root / document_roles(core_root)["consumer_policy"]
    text = consumer_read_text(core_root, consumer_root, contract, policy)
    targets = _route_targets(text, policy)
    invalid = [target for target in targets if not target.startswith(roots)] if roots else targets
    if invalid:
        raise CheckError(f"소비 route가 선언된 rule_roots 밖을 가리킨다: {invalid}")
    return targets


def consumer_owned_path(
    core_root: Path, consumer_root: Path, contract: dict[str, object], value: str | Path,
    *, kind: str | None = None, canonical: bool = False,
) -> Path:
    """계약 경계를 component마다 확인하고 lexical ID를 유지한다.

    링크 target은 금지 경계의 metadata를 조회하기 전에 판정한다. Windows의
    readlink 가능한 symlink/junction만 해석하며 알 수 없는 reparse는 거부한다.
    이 검사는 적대적인 동시 교체에 대한 atomic open 보장이 아니다.
    """
    root = consumer_root.resolve()
    core = core_root.resolve()
    if not isinstance(value, (str, Path)) or not str(value):
        raise CheckError("소비 파일 경로가 유효하지 않다")
    raw = Path(value)
    if ".." in raw.parts:
        raise CheckError("소비 파일 경로가 유효하지 않다")
    candidate = Path(os.path.abspath(root / raw))
    protected = [root / path for path in contract["protected_paths"]]

    def boundary(path: Path) -> None:
        if root != path and root not in path.parents:
            raise CheckError("소비 파일이 Consumer 밖을 가리킨다")
        if path == core or core in path.parents:
            raise CheckError("소비 파일이 Core 경계를 침범한다")
        if any(path == base or base in path.parents for base in protected):
            raise CheckError("소비 파일이 보호 경계를 침범한다")

    boundary(candidate)
    pending = list(candidate.relative_to(root).parts)
    current = root
    info = root.lstat()
    links = 0
    try:
        while pending:
            current = current / pending.pop(0)
            boundary(current)
            info = current.lstat()
            reparse = bool(getattr(info, "st_file_attributes", 0) & 0x400)
            if stat.S_ISLNK(info.st_mode) or reparse:
                links += 1
                if links > 40:
                    raise CheckError("소비 파일 링크를 해석할 수 없다")
                target = os.readlink(current)
                # Windows readlink returns a substitution path for junctions.
                if target.startswith("\\\\?\\UNC\\"):
                    target = "\\\\" + target[8:]
                elif target.startswith("\\\\?\\"):
                    target = target[4:]
                destination = Path(os.path.abspath(current.parent / target))
                boundary(destination)
                pending = list(destination.relative_to(root).parts) + pending
                current = root
        if kind == "file" and not stat.S_ISREG(info.st_mode):
            raise CheckError("소비 계약 대상이 일반 파일이 아니다")
        if kind == "dir" and not stat.S_ISDIR(info.st_mode):
            raise CheckError("소비 계약 대상이 디렉터리가 아니다")
    except (OSError, ValueError) as exc:
        raise CheckError("소비 파일 경계·존재·유형을 확인할 수 없다") from exc
    return current if canonical else candidate


def consumer_read_bytes(
    core_root: Path, consumer_root: Path, contract: dict[str, object], path: Path,
) -> bytes:
    """수집 때의 판정을 신뢰하지 않고 읽기 직전에 다시 확인한다."""
    path = consumer_owned_path(core_root, consumer_root, contract, path, kind="file")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise CheckError("소비 파일을 읽을 수 없다") from exc


def consumer_read_text(
    core_root: Path, consumer_root: Path, contract: dict[str, object], path: Path,
) -> str:
    """기존 read_text의 UTF-8·universal-newline 의미를 유지한다."""
    text = consumer_read_bytes(core_root, consumer_root, contract, path).decode("utf-8")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def consumer_rule_files(
    core_root: Path, consumer_root: Path, contract: dict[str, object],
) -> list[Path]:
    files: set[Path] = set()

    def visit(path: Path, ancestors: frozenset[Path]) -> None:
        checked = consumer_owned_path(core_root, consumer_root, contract, path, kind="dir")
        actual = consumer_owned_path(core_root, consumer_root, contract, path, kind="dir", canonical=True)
        if actual in ancestors:
            raise CheckError("소비 규칙 디렉터리 링크가 순환한다")
        try:
            children = sorted(checked.iterdir())
            for child in children:
                # Validate before is_dir (which follows links) or enumeration.
                consumer_owned_path(core_root, consumer_root, contract, child)
                if child.is_dir():
                    visit(child, ancestors | {actual})
                elif child.suffix == ".md":
                    files.add(consumer_owned_path(
                        core_root, consumer_root, contract, child, kind="file"
                    ))
        except OSError as exc:
            raise CheckError("소비 규칙 디렉터리를 수집할 수 없다") from exc

    for value in contract["rule_roots"]:
        visit(consumer_root / value, frozenset())
    return sorted(files)


def consumer_contract_files(
    core_root: Path, consumer_root: Path, contract: dict[str, object],
    *, include_gitmodules: bool = True,
) -> list[Path]:
    values = [document_roles(core_root)["consumer_policy"], contract["state"],
              *contract["entry_pointers"].values()]
    files = {consumer_owned_path(core_root, consumer_root, contract, value, kind="file", canonical=True)
             for value in values}
    files.update(consumer_rule_files(core_root, consumer_root, contract))
    gitmodules = consumer_root / ".gitmodules"
    if include_gitmodules:
        # lexists observes only the directory entry, never a link target.
        if any(gitmodules == consumer_root / value or consumer_root / value in gitmodules.parents
               for value in contract["protected_paths"]):
            raise CheckError("소비 계약 파일이 보호 경계를 침범한다")
        if os.path.lexists(gitmodules):
            files.add(consumer_owned_path(
                core_root, consumer_root, contract, gitmodules, kind="file"
            ))
    return sorted(files)


def consumer_contract(core_root: Path, consumer_root: Path) -> dict[str, object]:
    core_root = core_root.resolve()
    consumer_root = consumer_root.resolve()
    policy = consumer_root / document_roles(core_root)["consumer_policy"]
    bootstrap = {"protected_paths": []}
    text = consumer_read_text(core_root, consumer_root, bootstrap, policy)
    matches = list(CONSUMER_CONTRACT_BLOCK.finditer(text))
    if len(matches) != 1:
        raise CheckError(f"소비 계약 선언이 {len(matches)}개다: {policy}")
    contract = _json_object(matches[0].group(1), "소비 계약", policy, reject_duplicate_keys=True)

    version = contract.get("contract_version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise CheckError("contract_version은 양의 정수여야 한다")
    if contract.get("consumer_role") not in {"maintainer", "host"}:
        raise CheckError("consumer_role은 maintainer 또는 host여야 한다")

    declared_core = _relative_path(
        consumer_root, contract.get("core_path"), "core_path", must_exist="dir"
    )
    if declared_core != core_root:
        raise CheckError("실행 Core와 소비 계약의 core_path가 다르다")
    protected = contract.get("protected_paths")
    if not isinstance(protected, list) or not all(isinstance(p, str) and p for p in protected):
        raise CheckError("protected_paths는 상대경로 배열이어야 한다")
    for value in protected:
        candidate = Path(value)
        # Pure lexical containment: never resolve or query a protected target.
        # Windows drive-relative/rooted paths need not be is_absolute().
        if (candidate.is_absolute() or ".." in candidate.parts
                or not (consumer_root / candidate).is_relative_to(consumer_root)):
            raise CheckError("protected_paths는 소비 뿌리 안쪽 상대경로여야 한다")

    def owned_declaration(value: object, label: str, kind: str) -> Path:
        if not isinstance(value, str) or not value or Path(value).is_absolute() or ".." in Path(value).parts:
            raise CheckError(f"{label}은 소비 뿌리 안쪽 상대경로여야 한다")
        return consumer_owned_path(core_root, consumer_root, contract, value, kind=kind)

    state = owned_declaration(contract.get("state"), "state", "file")

    pointers = contract.get("entry_pointers")
    expected_pointers = {"codex": "AGENTS.md", "claude": "CLAUDE.md"}
    if not isinstance(pointers, dict) or pointers.keys() != expected_pointers.keys():
        raise CheckError("entry_pointers는 codex와 claude 경로를 가져야 한다")
    for agent, filename in expected_pointers.items():
        if not isinstance(pointers[agent], str) or Path(pointers[agent]).as_posix() != filename:
            raise CheckError(f"entry_pointers.{agent}는 소비 저장소 루트의 {filename}여야 한다")
    pointer_paths = [
        owned_declaration(value, f"entry_pointers.{agent}", "file")
        for agent, value in pointers.items()
    ]

    rule_roots = contract.get("rule_roots")
    if not isinstance(rule_roots, list) or not all(isinstance(p, str) and p for p in rule_roots):
        raise CheckError("rule_roots는 상대경로 배열이어야 한다")
    rule_root_paths = []
    for value in rule_roots:
        if Path(value).is_absolute() or ".." in Path(value).parts:
            raise CheckError("rule_roots는 소비 뿌리 안쪽 상대경로여야 한다")
        lexical = consumer_root / value
        if lexical == core_root or lexical in core_root.parents or core_root in lexical.parents:
            raise CheckError("rule_roots는 Core와 겹칠 수 없다")
        actual = consumer_owned_path(core_root, consumer_root, contract, value, kind="dir", canonical=True)
        if actual == core_root or actual in core_root.parents or core_root in actual.parents:
            raise CheckError("rule_roots는 Core와 겹칠 수 없다")
        rule_root_paths.append(actual)

    required_capabilities = contract.get("required_core_capabilities", {})
    if not isinstance(required_capabilities, dict):
        raise CheckError("required_core_capabilities는 object여야 한다")
    for capability_id, minimum_version in required_capabilities.items():
        if (
            not isinstance(capability_id, str)
            or re.fullmatch(r"[a-z][a-z0-9_]*", capability_id) is None
        ):
            raise CheckError(f"요구 선택 기능 ID가 lower snake case가 아니다: {capability_id}")
        if (
            isinstance(minimum_version, bool)
            or not isinstance(minimum_version, int)
            or minimum_version < 1
        ):
            raise CheckError(f"required_core_capabilities.{capability_id}는 양의 정수여야 한다")
    contract["required_core_capabilities"] = dict(required_capabilities)

    protected_paths = [consumer_root / value for value in protected]
    contract_surface = [policy, declared_core, state, *pointer_paths, *rule_root_paths]
    for protected_path in protected_paths:
        if any(
            protected_path == owned
            or protected_path in owned.parents
            or owned in protected_path.parents
            for owned in contract_surface
        ):
            raise CheckError(
                "protected_paths는 Core·정책·상태·진입 포인터·rule_roots와 겹칠 수 없다"
            )
    consumer_owned_path(core_root, consumer_root, contract,
                        document_roles(core_root)["consumer_policy"], kind="file")
    return contract


def declared_compatibility(core_root: Path) -> dict[str, object]:
    matches: list[tuple[Path, str]] = []
    docs = core_root / "docs"
    for path in sorted(docs.glob("*.md")) if docs.is_dir() else []:
        for match in COMPAT_BLOCK.finditer(path.read_text(encoding="utf-8")):
            matches.append((path, match.group(1)))
    if len(matches) != 1:
        raise CheckError(f"호환성 선언이 {len(matches)}개다")
    path, payload = matches[0]
    declaration = _json_object(payload, "호환성", path)
    if set(declaration) != COMPATIBILITY_FIELDS:
        raise CheckError(f"호환성 field가 정확하지 않다: {sorted(COMPATIBILITY_FIELDS)}")
    if not isinstance(declaration["core_version"], str) or not re.fullmatch(
        r"\d+\.\d+\.\d+", declaration["core_version"]
    ):
        raise CheckError("core_version은 major.minor.patch 형식이어야 한다")
    version = declaration["contract_version"]
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise CheckError("contract_version은 양의 정수여야 한다")
    minimum = declaration["python_min"]
    if not isinstance(minimum, str) or re.fullmatch(r"\d+\.\d+", minimum) is None:
        raise CheckError("python_min은 major.minor 형식이어야 한다")
    for field in ("required_dependencies", "optional_dependencies"):
        values = declaration[field]
        if not isinstance(values, list) or not all(isinstance(item, str) and item for item in values):
            raise CheckError(f"{field}는 문자열 목록이어야 한다")
        if len(values) != len(set(values)):
            raise CheckError(f"{field}에는 중복을 둘 수 없다")
    capabilities = declaration["optional_capabilities"]
    if not isinstance(capabilities, dict):
        raise CheckError("optional_capabilities는 object여야 한다")
    for capability_id, raw in capabilities.items():
        if not isinstance(capability_id, str) or re.fullmatch(r"[a-z][a-z0-9_]*", capability_id) is None:
            raise CheckError(f"선택 기능 ID가 lower snake case가 아니다: {capability_id}")
        if not isinstance(raw, dict) or set(raw) != OPTIONAL_CAPABILITY_FIELDS:
            raise CheckError(
                f"{capability_id} 선택 기능 field가 정확하지 않다: {sorted(OPTIONAL_CAPABILITY_FIELDS)}"
            )
        capability_version = raw["version"]
        if isinstance(capability_version, bool) or not isinstance(capability_version, int) or capability_version < 1:
            raise CheckError(f"{capability_id}.version은 양의 정수여야 한다")
        module = raw["entry_module"]
        if not isinstance(module, str) or re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*", module) is None:
            raise CheckError(f"{capability_id}.entry_module이 유효하지 않다")
        commands = raw["commands"]
        if (
            not isinstance(commands, list)
            or not commands
            or not all(isinstance(item, str) and item for item in commands)
            or len(commands) != len(set(commands))
        ):
            raise CheckError(f"{capability_id}.commands는 중복 없는 문자열 목록이어야 한다")
        for field in ("request_schema", "result_schema"):
            _relative_candidate(raw[field], f"{capability_id}.{field}")
        schemas = raw["schemas"]
        if (
            not isinstance(schemas, list)
            or not schemas
            or not all(isinstance(item, str) and item for item in schemas)
            or len(schemas) != len(set(schemas))
        ):
            raise CheckError(f"{capability_id}.schemas는 중복 없는 schema 경로 목록이어야 한다")
        for schema in schemas:
            _relative_candidate(schema, f"{capability_id}.schemas")
    return declaration
