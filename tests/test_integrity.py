"""무결성 검사의 결함 탐지 검증.

각 검사가 실제로 결함을 잡는지 주입 fixture로 확인한다. 정상 상태에서 오류 0으로
통과하는 것만으로는 검사가 동작한다고 말할 수 없다.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from core_check import run_all  # noqa: E402
import core_check.integrity as integrity_module  # noqa: E402
from core_check.integrity import (  # noqa: E402
    host_core_cleanliness,
    host_core_git_fingerprint,
    run_consumer,
)
from core_check.primitives import (  # noqa: E402
    CheckError,
    UnsafePathError,
    fingerprint,
    resolve_inside,
)

DOC_HEADERS = """- 목적: 결함 주입용 표본.
- 읽는 시점: 검사 확인 시.
- 책임: 테스트.
- 상태: 표본.
- 관련 권위: 없음.
"""

ROUTER_BODY = """# 라우터 표본

{headers}
## 4. 규칙 라우팅

<!-- core-rule-routes:v1 -->
| 행동 | 읽을 소유자 |
|---|---|
| 표본 행동 | [표본 규칙](rules/sample.md) |
<!-- /core-rule-routes:v1 -->

## 5. 끝
"""

STATE_BODY = """# 상태 표본

{headers}
## 현재 단계

- 단계: 표본

## 직전 게이트

- 결과: `pass`

## 승인 상태

- 읽기 전용

## 차단

- 없음

## 알려진 위험

- 없음

## 첫 다음 행동

1. `CURRENT.md`의 현재 단계 절을 파싱한다.
"""

RULE_BODY = """# 표본 규칙

{headers}
본문.
"""

DOCUMENT_ROLES_BODY = """# 문서 역할 표본

{headers}
<!-- core-document-roles:v2 -->
```json
{{
  "core_policy": "ROUTER.md",
  "consumer_policy": "PROJECT_RULES.md"
}}
```
"""

COMPATIBILITY_BODY = """# 호환성 표본

{headers}
<!-- core-compatibility:v1 -->
```json
{{
  "core_version": "0.2.0",
  "contract_version": 2,
  "python_min": "3.10",
  "required_dependencies": [],
  "optional_dependencies": [],
  "optional_capabilities": {{}}
}}
```
"""

CONSUMER_POLICY_BODY = """# 소비 정책 표본

{headers}
<!-- agent-core-consumer:v1 -->
```json
{{
  "contract_version": 2,
  "consumer_role": "maintainer",
  "core_path": "core",
  "state": "CURRENT.md",
  "entry_pointers": {{
    "codex": "AGENTS.md",
    "claude": "CLAUDE.md"
  }},
  "rule_roots": ["rules"],
  "protected_paths": ["private"]
}}
```
<!-- /agent-core-consumer:v1 -->

<!-- core-rule-routes:v1 -->
| 행동 | 읽을 소유자 |
|---|---|
| 소비 행동 | [소비 규칙](rules/project.md) |
<!-- /core-rule-routes:v1 -->
"""


def layers_body(layers: dict[str, list[str]]) -> str:
    payload = json.dumps(layers, ensure_ascii=False, indent=2)
    return f"""# 계층 배정 표본

{DOC_HEADERS}
<!-- core-module-layers:v1 -->
```json
{payload}
```
"""


def write_layers(root: Path, layers: dict[str, list[str]]) -> None:
    (root / "docs" / "ARCHITECTURE.md").write_text(layers_body(layers), encoding="utf-8")


def declare_optional_shared_data(
    root: Path, *, partial: bool = False, installed: bool = False
) -> None:
    capability = {
        "shared_data": {
            "version": 1,
            "entry_module": "experimental.shared_data",
            "commands": ["info", "invoke"],
            "request_schema": "experimental/shared_data/schemas/request.json",
            "result_schema": "experimental/shared_data/schemas/result.json",
            "schemas": ["experimental/shared_data/schemas/common.json"],
        }
    }
    compatibility = root / "docs" / "COMPATIBILITY.md"
    compatibility.write_text(
        compatibility.read_text(encoding="utf-8").replace(
            '"optional_capabilities": {}',
            '"optional_capabilities": ' + json.dumps(capability, ensure_ascii=False),
        ),
        encoding="utf-8",
    )
    if partial and installed:
        raise ValueError("partial과 installed는 함께 사용할 수 없다")
    if partial or installed:
        from core_check.declarations import module_layers

        module = root / "experimental" / "shared_data"
        module.mkdir(parents=True)
        (module / "__main__.py").write_text("\n", encoding="utf-8")
        layers = module_layers(root)
        layers["L7"].append("experimental/shared_data/__main__.py")
        write_layers(root, layers)
    if installed:
        schemas = root / "experimental" / "shared_data" / "schemas"
        schemas.mkdir()
        for name in ("request.json", "result.json", "common.json"):
            (schemas / name).write_text("{}\n", encoding="utf-8")


def build_clean(root: Path) -> None:
    (root / "rules").mkdir(parents=True)
    (root / ".gitattributes").write_bytes(b"* text=auto eol=lf\n")
    (root / "docs").mkdir(parents=True)
    (root / "src" / "core_check").mkdir(parents=True)
    (root / "ROUTER.md").write_text(ROUTER_BODY.format(headers=DOC_HEADERS), encoding="utf-8")
    (root / "docs" / "OWNERSHIP.md").write_text(
        DOCUMENT_ROLES_BODY.format(headers=DOC_HEADERS), encoding="utf-8"
    )
    (root / "docs" / "COMPATIBILITY.md").write_text(
        COMPATIBILITY_BODY.format(headers=DOC_HEADERS), encoding="utf-8"
    )
    (root / "rules" / "sample.md").write_text(RULE_BODY.format(headers=DOC_HEADERS), encoding="utf-8")
    (root / "src" / "core_check" / "primitives.py").write_text("VALUE = 1\n", encoding="utf-8")
    (root / "src" / "core_check" / "integrity.py").write_text(
        "from .primitives import VALUE\n", encoding="utf-8"
    )
    write_layers(
        root,
        {
            "L5": ["src/core_check/integrity.py"],
            "L6": ["src/core_check/primitives.py"],
            "L7": [],
        },
    )
    (root / "data.json").write_text('{"a": 1}\n', encoding="utf-8")
    (root / "tests").mkdir()
    (root / "tests" / "test_case.py").write_text(
        "import json, unittest\nfrom pathlib import Path\n"
        "class Fixture(unittest.TestCase):\n"
        " def test_data(self): self.assertEqual(json.loads((Path(__file__).resolve().parents[1] / 'data.json').read_text()), {'a': 1})\n",
        encoding="utf-8",
    )



def build_consumer(base: Path) -> tuple[Path, Path]:
    consumer = base / "consumer"
    core = consumer / "core"
    consumer.mkdir(parents=True)
    build_clean(core)
    (consumer / "rules").mkdir()
    (consumer / "rules" / "project.md").write_text(
        RULE_BODY.format(headers=DOC_HEADERS), encoding="utf-8"
    )
    (consumer / "PROJECT_RULES.md").write_text(
        CONSUMER_POLICY_BODY.format(headers=DOC_HEADERS), encoding="utf-8"
    )
    (consumer / "CURRENT.md").write_text(
        STATE_BODY.format(headers=DOC_HEADERS), encoding="utf-8"
    )
    (consumer / "AGENTS.md").write_text(
        "# Agent Entry\n\n[Core](core/ROUTER.md)\n[Policy](PROJECT_RULES.md)\n[State](CURRENT.md)\n",
        encoding="utf-8",
    )
    (consumer / "CLAUDE.md").write_text(
        "# Claude Entry\n\n@core/ROUTER.md\n@PROJECT_RULES.md\n@CURRENT.md\n",
        encoding="utf-8",
    )
    (consumer / ".gitmodules").write_text(
        '[submodule "core"]\n\tpath = core\n\turl = https://example.invalid/core.git\n',
        encoding="utf-8",
    )
    return core, consumer


def set_consumer_role(consumer: Path, role: str) -> None:
    policy = consumer / "PROJECT_RULES.md"
    policy.write_text(
        re.sub(
            r'("consumer_role"\s*:\s*)"[^"]+"',
            lambda match: f'{match.group(1)}"{role}"',
            policy.read_text(encoding="utf-8"),
            count=1,
        ),
        encoding="utf-8",
    )


def refresh_raw_worktree_from_index(root: Path) -> None:
    staged = subprocess.run(
        ["git", "ls-files", "--stage", "-z"],
        cwd=root,
        capture_output=True,
        check=True,
    ).stdout
    for record in (value for value in staged.split(b"\0") if value):
        header, separator, raw_relative = record.partition(b"\t")
        fields = header.split()
        if not separator or len(fields) != 3 or fields[0] not in {b"100644", b"100755"}:
            continue
        blob = subprocess.run(
            ["git", "cat-file", "blob", fields[1].decode("ascii")],
            cwd=root,
            capture_output=True,
            check=True,
        ).stdout
        root.joinpath(*raw_relative.decode("utf-8").split("/")).write_bytes(blob)
    subprocess.run(
        ["git", "add", "-A"],
        cwd=root,
        capture_output=True,
        check=True,
    )


def initialize_clean_git(root: Path) -> None:
    commands = (
        ["git", "init", "--quiet"],
        ["git", "config", "core.autocrlf", "false"],
        ["git", "add", "-A"],
        [
            "git",
            "-c",
            "user.name=Core Test",
            "-c",
            "user.email=core-test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--quiet",
            "-m",
            "fixture",
        ],
    )
    for command in commands:
        subprocess.run(command, cwd=root, capture_output=True, check=True)
    refresh_raw_worktree_from_index(root)


def initialize_host_consumer_gitlink(core: Path, consumer: Path) -> None:
    initialize_clean_git(core)
    initialize_clean_git(consumer)


def add_nested_gitlink(core: Path, base: Path) -> Path:
    source = base / "nested-source"
    source.mkdir()
    (source / ".gitignore").write_bytes(b"cache/\n")
    (source / "nested.txt").write_bytes(b"nested\n")
    initialize_clean_git(source)
    subprocess.run(
        [
            "git",
            "-c",
            "core.autocrlf=false",
            "-c",
            "protocol.file.allow=always",
            "submodule",
            "add",
            "--quiet",
            str(source),
            "nested",
        ],
        cwd=core,
        capture_output=True,
        check=True,
    )
    nested = core / "nested"
    subprocess.run(
        ["git", "config", "core.autocrlf", "false"],
        cwd=nested,
        capture_output=True,
        check=True,
    )
    refresh_raw_worktree_from_index(nested)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Core Test",
            "-c",
            "user.email=core-test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "--quiet",
            "-am",
            "nested fixture",
        ],
        cwd=core,
        capture_output=True,
        check=True,
    )
    return nested


def findings_for(root: Path, check: str, *, include_optional: bool = False) -> list[str]:
    return [f.message for f in run_all(root, include_optional=include_optional).findings if f.check == check]


class BaselineTest(unittest.TestCase):
    def test_clean_tree_passes_with_zero_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_clean(root)
            report = run_all(root)
            self.assertTrue(report.ok, [f.as_dict() for f in report.findings])
            self.assertEqual(report.findings, [])

    def test_optional_absence_is_not_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_clean(root)
            report = run_all(root)
            self.assertIn("optional-checks", report.skipped)
            self.assertTrue(report.ok)

    def test_declared_optional_capability_may_be_completely_absent(self) -> None:
        from core_check.declarations import declared_compatibility

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_clean(root)
            declare_optional_shared_data(root)
            declared = declared_compatibility(root)
            self.assertIn("shared_data", declared["optional_capabilities"])

    def test_only_links_inside_a_completely_absent_capability_are_optional(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_clean(root)
            declare_optional_shared_data(root)
            (root / "links.md").write_text(
                "[optional](experimental/shared_data/manual.md)\n"
                "[required](experimental/shared_data_notes/manual.md)\n", encoding="utf8")
            self.assertEqual(findings_for(root, "markdown-links"),
                             ["깨진 링크: experimental/shared_data_notes/manual.md"])
            # With the runtime installed its linked manual is required as well.
            declare_optional_shared_data(root, installed=True)
            self.assertEqual(findings_for(root, "markdown-links"),
                             ["깨진 링크: experimental/shared_data_notes/manual.md"])
            self.assertEqual(len(findings_for(root, "markdown-links", include_optional=True)), 2)

    def test_regular_file_at_an_optional_module_directory_is_partial(self) -> None:
        from core_check.declarations import declared_compatibility, optional_capability_installation_state

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_clean(root)
            declare_optional_shared_data(root)
            (root / "experimental").mkdir(exist_ok=True)
            (root / "experimental/shared_data").write_text("unexpected file", encoding="utf8")
            capability = declared_compatibility(root)["optional_capabilities"]["shared_data"]
            with self.assertRaisesRegex(CheckError, "부분 설치"):
                optional_capability_installation_state(root, "shared_data", capability)

    def test_optional_schema_paths_remain_lexically_inside_core(self) -> None:
        from core_check.declarations import declared_compatibility

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_clean(root)
            declare_optional_shared_data(root)
            compatibility = root / "docs" / "COMPATIBILITY.md"
            original = compatibility.read_text(encoding="utf-8")
            for path in ("../request.json", "/request.json", r"\request.json", "C:request.json"):
                with self.subTest(path=path):
                    compatibility.write_text(
                        original.replace('"experimental/shared_data/schemas/request.json"', json.dumps(path)),
                        encoding="utf-8",
                    )
                    with self.assertRaisesRegex(CheckError, "shared_data.request_schema"):
                        declared_compatibility(root)


class FaultInjectionTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = temporary.name
        self.root = Path(self.tmp)
        build_clean(self.root)

    def test_detects_broken_link(self) -> None:
        (self.root / "rules" / "sample.md").write_text(
            RULE_BODY.format(headers=DOC_HEADERS) + "\n[없는 문서](missing.md)\n", encoding="utf-8"
        )
        self.assertTrue(findings_for(self.root, "markdown-links"))

    def test_distinguishes_unsupported_uri_from_missing_file(self) -> None:
        (self.root / "rules" / "sample.md").write_text(
            RULE_BODY.format(headers=DOC_HEADERS)
            + "\n[app](example+tool://thread/id)\n[missing](missing.md)\n"
              "[web](https://example.invalid/reference)\n[local](../ROUTER.md#anchor)\n",
            encoding="utf-8",
        )
        findings = [f for f in run_all(self.root).findings if f.check == "markdown-links"]
        self.assertEqual(
            [(f.severity, f.message) for f in findings],
            [("error", "지원하지 않는 링크 형식: example+tool://thread/id"),
             ("error", "깨진 링크: missing.md")],
        )

    def test_detects_invalid_json(self) -> None:
        (self.root / "data.json").write_text("{not json", encoding="utf-8")
        self.assertTrue(findings_for(self.root, "json-parse"))

    def test_detects_python_syntax_error(self) -> None:
        (self.root / "src" / "core_check" / "broken.py").write_text("def (:\n", encoding="utf-8")
        self.assertTrue(findings_for(self.root, "python-ast"))

    def test_detects_trailing_whitespace(self) -> None:
        (self.root / "data.json").write_text('{"a": 1} \n', encoding="utf-8")
        self.assertTrue(findings_for(self.root, "text-encoding"))

    def test_accepts_lf_and_crlf_line_endings(self) -> None:
        (self.root / "lf.json").write_bytes(b'{\n  "a": 1\n}\n')
        (self.root / "crlf.json").write_bytes(b'{\r\n  "a": 1\r\n}\r\n')
        self.assertEqual(findings_for(self.root, "text-encoding"), [])

    def test_detects_trailing_whitespace_before_crlf(self) -> None:
        (self.root / "data.json").write_bytes(b'{"a": 1} \r\n')
        self.assertTrue(findings_for(self.root, "text-encoding"))

    def test_detects_nul_byte(self) -> None:
        (self.root / "data.json").write_bytes(b'{"a": 1}\x00\n')
        self.assertTrue(findings_for(self.root, "text-encoding"))

    def test_missing_rule_header_literals_are_review_diagnostics(self) -> None:
        (self.root / "rules" / "sample.md").write_text("# 헤더 없음\n\n본문만 있다.\n" * 40, encoding="utf-8")
        findings = list(integrity_module.check_document_headers(self.root))
        self.assertTrue(findings)
        self.assertTrue(all(f.severity == "warning" for f in findings))

    def test_detects_missing_headers_on_short_root_document(self) -> None:
        (self.root / "README.md").write_text("# 짧은 개요\n", encoding="utf-8")
        findings = list(integrity_module.check_document_headers(self.root))
        self.assertTrue(findings)
        self.assertTrue(all(f.severity == "warning" for f in findings))

    def test_clean_core_documents_have_required_headers(self) -> None:
        self.assertEqual(findings_for(self.root, "document-headers"), [])

    def test_detects_unrouted_rule(self) -> None:
        (self.root / "rules" / "orphan.md").write_text(
            RULE_BODY.format(headers=DOC_HEADERS), encoding="utf-8"
        )
        self.assertTrue(findings_for(self.root, "rule-routes"))

    def test_detects_duplicate_route(self) -> None:
        body = ROUTER_BODY.format(headers=DOC_HEADERS).replace(
            "| 표본 행동 | [표본 규칙](rules/sample.md) |",
            "| 표본 행동 | [표본 규칙](rules/sample.md) |\n| 중복 | [표본 규칙](rules/sample.md) |",
        )
        (self.root / "ROUTER.md").write_text(body, encoding="utf-8")
        self.assertTrue(findings_for(self.root, "rule-routes"))

    def test_detects_rule_cross_routing(self) -> None:
        (self.root / "rules" / "other.md").write_text(
            RULE_BODY.format(headers=DOC_HEADERS), encoding="utf-8"
        )
        (self.root / "rules" / "sample.md").write_text(
            RULE_BODY.format(headers=DOC_HEADERS) + "\n[다른 규칙](other.md)\n", encoding="utf-8"
        )
        self.assertTrue(findings_for(self.root, "rule-cross-routing"))

    def test_detects_l6_importing_internal_module(self) -> None:
        (self.root / "src" / "core_check" / "primitives.py").write_text(
            "from .integrity import VALUE\n", encoding="utf-8"
        )
        messages = findings_for(self.root, "layer-boundaries")
        self.assertTrue(any("L6" in m for m in messages), messages)

    def test_detects_l5_importing_experimental(self) -> None:
        (self.root / "src" / "core_check" / "runtime.py").write_text("VALUE = 2\n", encoding="utf-8")
        write_layers(
            self.root,
            {
                "L5": ["src/core_check/integrity.py"],
                "L6": ["src/core_check/primitives.py"],
                "L7": ["src/core_check/runtime.py"],
            },
        )
        (self.root / "src" / "core_check" / "integrity.py").write_text(
            "from .runtime import VALUE\n", encoding="utf-8"
        )
        messages = findings_for(self.root, "layer-boundaries")
        self.assertTrue(any("L7" in m for m in messages), messages)

    def test_allows_completely_absent_experimental_l7_group(self) -> None:
        write_layers(
            self.root,
            {
                "L5": ["src/core_check/integrity.py"],
                "L6": ["src/core_check/primitives.py"],
                "L7": [
                    "experimental/shared_data/__init__.py",
                    "experimental/shared_data/__main__.py",
                ],
            },
        )
        self.assertEqual(findings_for(self.root, "layer-boundaries", include_optional=True), [])

    def test_detects_partial_experimental_l7_group(self) -> None:
        module = self.root / "experimental" / "shared_data"
        module.mkdir(parents=True)
        (module / "__init__.py").write_text("\n", encoding="utf-8")
        write_layers(
            self.root,
            {
                "L5": ["src/core_check/integrity.py"],
                "L6": ["src/core_check/primitives.py"],
                "L7": [
                    "experimental/shared_data/__init__.py",
                    "experimental/shared_data/__main__.py",
                ],
            },
        )
        messages = findings_for(self.root, "layer-boundaries", include_optional=True)
        self.assertTrue(any("배정 대상 파일이 없다" in message for message in messages), messages)

    def test_detects_import_cycle(self) -> None:
        pkg = self.root / "src" / "core_check"
        (pkg / "alpha.py").write_text("from .beta import X\n", encoding="utf-8")
        (pkg / "beta.py").write_text("from .alpha import Y\n", encoding="utf-8")
        messages = findings_for(self.root, "layer-boundaries")
        self.assertTrue(any("순환" in m for m in messages), messages)

    def test_detects_unassigned_module(self) -> None:
        (self.root / "src" / "core_check" / "unassigned.py").write_text("VALUE = 3\n", encoding="utf-8")
        messages = findings_for(self.root, "layer-boundaries")
        self.assertTrue(any("배정 수가 0" in m for m in messages), messages)

    def test_detects_duplicate_module_assignment(self) -> None:
        write_layers(
            self.root,
            {
                "L5": ["src/core_check/integrity.py"],
                "L6": ["src/core_check/primitives.py", "src/core_check/integrity.py"],
                "L7": [],
            },
        )
        messages = findings_for(self.root, "layer-boundaries")
        self.assertTrue(any("배정 수가 2" in m for m in messages), messages)

    def test_detects_hardcoded_document_name(self) -> None:
        (self.root / "src" / "core_check" / "integrity.py").write_text(
            'from .primitives import VALUE\nTARGET = "ROUTER.md"\n', encoding="utf-8"
        )
        self.assertTrue(findings_for(self.root, "no-hardcoded-doc-names"))

    def test_detects_duplicate_core_role_declaration(self) -> None:
        (self.root / "SECOND.md").write_text(
            DOCUMENT_ROLES_BODY.format(headers=DOC_HEADERS), encoding="utf-8"
        )
        self.assertTrue(findings_for(self.root, "declaration-contracts"))

    def test_human_headings_do_not_define_policy_role(self) -> None:
        router = (self.root / "ROUTER.md").read_text(encoding="utf-8").replace(
            "## 4. 규칙 라우팅", "## 행동 소유자"
        )
        (self.root / "ROUTER.md").write_text(router, encoding="utf-8")
        self.assertEqual(findings_for(self.root, "declaration-contracts"), [])
        self.assertEqual(findings_for(self.root, "rule-routes"), [])

    def test_detects_reference_to_temporary_material(self) -> None:
        (self.root / "tmp").mkdir()
        (self.root / "tmp" / "note.md").write_text("메모\n", encoding="utf-8")
        (self.root / "rules" / "sample.md").write_text(
            RULE_BODY.format(headers=DOC_HEADERS) + "\n[한시 자료](tmp/note.md)\n", encoding="utf-8"
        )
        self.assertTrue(findings_for(self.root, "temporary-canonical-links"))


class PrimitivesTest(unittest.TestCase):
    def test_resolve_inside_rejects_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(UnsafePathError):
                resolve_inside(Path(tmp), "../outside")

    def test_resolve_inside_accepts_child(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(resolve_inside(root, "a/b").parent.name, "a")

    def test_fingerprint_is_deterministic(self) -> None:
        self.assertEqual(fingerprint("같은 입력"), fingerprint("같은 입력"))
        self.assertNotEqual(fingerprint("가"), fingerprint("나"))


class RealRepositoryTest(unittest.TestCase):
    def test_repository_passes_with_zero_errors(self) -> None:
        report = run_all(ROOT)
        self.assertTrue(report.ok, [f.as_dict() for f in report.findings])


if __name__ == "__main__":
    unittest.main()


class KernelImportBoundaryTest(unittest.TestCase):
    """Required Kernel invariants remain here when L7 is absent."""

    def test_core_check_does_not_import_experimental_runtime(self) -> None:
        for path in sorted((ROOT / "src" / "core_check").glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            imported: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module)
            self.assertFalse(
                any(name == "experimental" or name.startswith("experimental.") for name in imported),
                path.name,
            )

    def _fixture(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        build_clean(root)
        return root

    def _with_l7(self, root):
        package = root / "experimental/shared_data"
        package.mkdir(parents=True)
        for rel in ("experimental/__init__.py", "experimental/shared_data/__init__.py",
                    "experimental/shared_data/runtime.py", "src/core_check/runtime_boundary.py"):
            (root / rel).write_text("VALUE = 1\n", encoding="utf-8")
        write_layers(root, {
            "L5": ["src/core_check/integrity.py", "src/core_check/runtime_boundary.py"],
            "L6": ["src/core_check/primitives.py"],
            "L7": ["experimental/__init__.py", "experimental/shared_data/__init__.py",
                   "experimental/shared_data/runtime.py"],
        })

    def test_absolute_relative_and_aliased_l6_dependencies(self):
        root = self._fixture()
        for code in ("from .integrity import VALUE", "from core_check.integrity import VALUE",
                     "import core_check.integrity as other", "from core_check import integrity"):
            with self.subTest(code=code):
                (root / "src/core_check/primitives.py").write_text(code + "\n", encoding="utf-8")
                self.assertTrue(any("L6" in message for message in findings_for(root, "layer-boundaries")))

    def test_actual_l7_imports_are_rejected_even_when_optional_package_is_absent(self):
        root = self._fixture()
        for installed in (False, True):
            if installed:
                self._with_l7(root)
            for code in ("from experimental.shared_data.runtime import VALUE",
                         "import experimental.shared_data.runtime as other",
                         "from experimental.shared_data import runtime"):
                with self.subTest(installed=installed, code=code):
                    (root / "src/core_check/integrity.py").write_text(code + "\n", encoding="utf-8")
                    self.assertTrue(any("L5가 L7" in m for m in findings_for(root, "layer-boundaries")))

    def test_l7_boundary_api_near_miss_and_disallowed_l5(self):
        root = self._fixture()
        self._with_l7(root)
        runtime = root / "experimental/shared_data/runtime.py"
        for code in ("from core_check.runtime_boundary import VALUE", "from core_check import runtime_boundary",
                     "from core_check.primitives import VALUE", "import json"):
            with self.subTest(code=code):
                runtime.write_text(code + "\n", encoding="utf-8")
                self.assertEqual(findings_for(root, "layer-boundaries", include_optional=True), [])
        for code in ("from core_check.integrity import VALUE", "import core_check.integrity",
                     "from core_check import integrity"):
            with self.subTest(code=code):
                runtime.write_text(code + "\n", encoding="utf-8")
                self.assertTrue(any("L7이 허용되지 않은 L5" in m for m in findings_for(
                    root, "layer-boundaries", include_optional=True)))

    def test_cycles_include_l7_and_mixed_import_spellings(self):
        root = self._fixture()
        self._with_l7(root)
        (root / "experimental/shared_data/__init__.py").write_text("from .runtime import VALUE\n", encoding="utf-8")
        (root / "experimental/shared_data/runtime.py").write_text("import experimental.shared_data\n", encoding="utf-8")
        self.assertTrue(any("순환" in m for m in findings_for(root, "layer-boundaries", include_optional=True)))


class DerivedArtifactTest(unittest.TestCase):
    """파생 artifact 관리의 결정론과 drift 탐지."""

    def setUp(self) -> None:
        from core_check import derived

        self.derived = derived
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = temporary.name
        self.root = Path(self.tmp)
        build_clean(self.root)
        if "upper" not in derived.GENERATORS:
            derived.generator("upper")(str.upper)
        (self.root / "source.md").write_text("abc\n", encoding="utf-8")
        (self.root / "derived-artifacts.json").write_text(
            '{"artifacts": [{"source": "source.md", "target": "out.txt", "generator": "upper"}]}\n',
            encoding="utf-8",
        )

    def _write_artifact(self) -> None:
        entry = self.derived.load_declaration(self.root)[0]
        (self.root / "out.txt").write_text(
            self.derived.regenerate(self.root, entry), encoding="utf-8"
        )

    def test_absent_declaration_is_not_a_failure(self) -> None:
        (self.root / "derived-artifacts.json").unlink()
        self.assertEqual(findings_for(self.root, "derived-artifacts"), [])

    def test_regeneration_is_deterministic(self) -> None:
        entry = self.derived.load_declaration(self.root)[0]
        first = self.derived.regenerate(self.root, entry)
        second = self.derived.regenerate(self.root, entry)
        self.assertEqual(first, second)

    def test_regenerated_artifact_passes(self) -> None:
        self._write_artifact()
        self.assertEqual(findings_for(self.root, "derived-artifacts"), [])

    def test_detects_missing_artifact(self) -> None:
        self.assertTrue(findings_for(self.root, "derived-artifacts"))

    def test_detects_manual_edit_of_artifact(self) -> None:
        self._write_artifact()
        (self.root / "out.txt").write_text("직접 고쳤다\n", encoding="utf-8")
        self.assertTrue(findings_for(self.root, "derived-artifacts"))

    def test_detects_source_change_without_regeneration(self) -> None:
        self._write_artifact()
        (self.root / "source.md").write_text("xyz\n", encoding="utf-8")
        self.assertTrue(findings_for(self.root, "derived-artifacts"))

    def test_detects_duplicate_target(self) -> None:
        (self.root / "derived-artifacts.json").write_text(
            '{"artifacts": ['
            '{"source": "source.md", "target": "out.txt", "generator": "upper"},'
            '{"source": "source.md", "target": "out.txt", "generator": "upper"}]}\n',
            encoding="utf-8",
        )
        self._write_artifact()
        messages = findings_for(self.root, "derived-artifacts")
        self.assertTrue(any("정본이 둘 이상" in m for m in messages), messages)

    def test_detects_unknown_generator(self) -> None:
        (self.root / "derived-artifacts.json").write_text(
            '{"artifacts": [{"source": "source.md", "target": "out.txt", "generator": "없음"}]}\n',
            encoding="utf-8",
        )
        self.assertTrue(findings_for(self.root, "derived-artifacts"))

    def test_rejects_target_outside_root(self) -> None:
        with self.assertRaises(UnsafePathError):
            resolve_inside(self.root, "../escape.txt")

    def test_malformed_declarations_are_contract_findings_and_preserve_artifacts(self):
        self._write_artifact()
        baseline = [(self.root / name).read_bytes() for name in ("source.md", "out.txt")]
        valid = {"source": "source.md", "target": "out.txt", "generator": "upper"}
        malformed = [[], None, 1, {"artifacts": None}, {"artifacts": [None]}, {"artifacts": [[]]},
                     {"artifacts": [{}]}]
        for field in valid:
            for value in (None, [], 1, ""):
                malformed.append({"artifacts": [{**valid, field: value}]})
        malformed.append({"artifacts": [{**valid, "target": "../outside.txt"}]})
        malformed.append({"artifacts": [{**valid, "source": "../outside.txt"}]})
        for data in malformed:
            with self.subTest(data=data):
                (self.root / "derived-artifacts.json").write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaises(CheckError):
                    self.derived.load_declaration(self.root)
                self.assertTrue(findings_for(self.root, "derived-artifacts"))
                self.assertEqual([(self.root / name).read_bytes() for name in ("source.md", "out.txt")], baseline)

    def test_derived_non_utf8_input_is_reported(self):
        (self.root / "derived-artifacts.json").write_bytes(b"\xff")
        self.assertTrue(findings_for(self.root, "derived-artifacts"))



class ContextTest(unittest.TestCase):
    """Core·consumer scope 선택의 결정론과 예산 강제."""

    def setUp(self) -> None:
        from core_check import context

        self.context = context
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = temporary.name
        self.core, self.consumer = build_consumer(Path(self.tmp))

    def test_required_is_core_policy_consumer_policy_and_state(self) -> None:
        package = self.context.build(self.core, self.consumer)
        self.assertEqual(len(package.required), 3)
        self.assertEqual(
            [ref.identifier for ref in package.required],
            ["core:ROUTER.md", "consumer:PROJECT_RULES.md", "consumer:CURRENT.md"],
        )

    def test_unmatched_rule_is_excluded_with_reason(self) -> None:
        package = self.context.build(self.core, self.consumer)
        self.assertIn("core:rules/sample.md", package.excluded)
        self.assertIn("consumer:rules/project.md", package.excluded)

    def test_matched_rule_is_included(self) -> None:
        package = self.context.build(self.core, self.consumer, ["core:rules/sample.md"])
        self.assertEqual([ref.identifier for ref in package.optional], ["core:rules/sample.md"])
        self.assertNotIn("core:rules/sample.md", package.excluded)

    def test_same_input_gives_same_digest(self) -> None:
        first = self.context.build(self.core, self.consumer, ["consumer:rules/project.md"])
        second = self.context.build(self.core, self.consumer, ["consumer:rules/project.md"])
        self.assertEqual(first.digest, second.digest)

    def test_duplicate_selection_is_idempotent(self) -> None:
        single = self.context.build(self.core, self.consumer, ["consumer:rules/project.md"])
        duplicate = self.context.build(
            self.core,
            self.consumer,
            ["consumer:rules/project.md", "consumer:rules/project.md"],
        )
        self.assertEqual(single.optional, duplicate.optional)
        self.assertEqual(single.chars, duplicate.chars)
        self.assertEqual(single.digest, duplicate.digest)

    def test_different_selection_gives_different_digest(self) -> None:
        first = self.context.build(self.core, self.consumer)
        second = self.context.build(self.core, self.consumer, ["core:rules/sample.md"])
        self.assertNotEqual(first.digest, second.digest)

    def test_unrouted_owner_is_rejected(self) -> None:
        from core_check.primitives import CheckError

        with self.assertRaises(CheckError):
            self.context.build(self.core, self.consumer, ["core:rules/does-not-exist.md"])

    def test_budget_overflow_fails_instead_of_truncating(self) -> None:
        with self.assertRaises(self.context.ContextBudgetError):
            self.context.build(self.core, self.consumer, budget=10)

    def test_forbidden_failure_document_is_not_in_default_selection(self) -> None:
        failures = self.core / "failures"
        failures.mkdir()
        (failures / "case.md").write_text(RULE_BODY.format(headers=DOC_HEADERS), encoding="utf-8")
        package = self.context.build(self.core, self.consumer)
        self.assertEqual(
            package.excluded["core:failures/case.md"],
            "별도 실패 사건 문서는 Core gate가 거부하며 시작 문맥에 포함하지 않는다",
        )

    def test_budget_rejects_non_positive_or_non_integer(self) -> None:
        for value in (0, -1, True, 1.5, "20000"):
            with self.subTest(value=value), self.assertRaises(self.context.ContextBudgetError):
                self.context.build(self.core, self.consumer, budget=value)

    def test_startup_context_is_within_budget(self) -> None:
        package = self.context.build(self.core, self.consumer)
        self.assertLessEqual(package.chars, self.context.STARTUP_BUDGET_CHARS)
        self.assertEqual(len(package.required), 3)


class ConsumerBoundaryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.core, self.consumer = build_consumer(Path(self.tmp.name))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_protected_declarations_preserve_relative_safety_without_metadata(self) -> None:
        from core_check.declarations import consumer_contract
        policy = self.consumer / "PROJECT_RULES.md"
        original = policy.read_text(encoding="utf-8")
        cases = [("missing-private/deeper", True), ("../outside-protected", False),
                 (str(Path(self.tmp.name) / "absolute-protected"), False)]
        if os.name == "nt":
            other_drive = "Z:" if self.consumer.drive.upper() != "Z:" else "Y:"
            cases += [(other_drive + "outside-protected", False),
                      ("\\outside-protected", False), (self.consumer.drive + "private", True)]
        original_stat, original_lstat = os.stat, os.lstat
        for value, accepted in cases:
            with self.subTest(path=value):
                policy.write_text(original.replace('["private"]', json.dumps([value])), encoding="utf-8")
                forbidden = self.consumer / value
                touched = []
                def guard(fn):
                    def wrapped(path, *args, **kwargs):
                        if isinstance(path, (str, bytes, os.PathLike)):
                            candidate = Path(os.fsdecode(path))
                            if candidate == forbidden or forbidden in candidate.parents:
                                touched.append(candidate)
                                raise AssertionError("protected metadata queried")
                        return fn(path, *args, **kwargs)
                    return wrapped
                with patch("os.stat", guard(original_stat)), patch("os.lstat", guard(original_lstat)):
                    if accepted:
                        consumer_contract(self.core, self.consumer)
                    else:
                        with self.assertRaises(CheckError):
                            consumer_contract(self.core, self.consumer)
                self.assertEqual(touched, [])

    def test_gitmodules_alias_preserves_existing_digest_input_identity(self) -> None:
        from core_check.declarations import consumer_contract, consumer_contract_files
        from core_check.gate import consumer_tree_digest
        alias = self.consumer / ".gitmodules"
        target = self.consumer / "module-declaration.txt"
        target.write_bytes(alias.read_bytes())
        original = Path.lstat
        def lstat(path, *args, **kwargs):
            if path == alias:
                return SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0)
            return original(path, *args, **kwargs)
        # Fixed fixture IDs from the existing Git implementation, independent of the new collector.
        expected = hashlib.sha256()
        for relative in sorted(["PROJECT_RULES.md", "CURRENT.md", "AGENTS.md", "CLAUDE.md",
                                "rules/project.md", ".gitmodules"]):
            expected.update(relative.encode("utf-8"))
            expected.update((self.consumer / relative).read_bytes())
        with patch.object(Path, "lstat", lstat), patch("os.readlink", return_value=str(target)):
            contract = consumer_contract(self.core, self.consumer)
            files = consumer_contract_files(self.core, self.consumer, contract)
            self.assertIn(alias, files)
            self.assertNotIn(target, files)
            self.assertEqual(consumer_tree_digest(self.core, self.consumer), expected.hexdigest())

    def test_rule_root_overlap_rejected_before_collection(self) -> None:
        from core_check.declarations import consumer_contract
        policy = self.consumer / "PROJECT_RULES.md"
        original = policy.read_text(encoding="utf-8")
        for value in ("core", "core/rules", "."):
            with self.subTest(root=value):
                policy.write_text(original.replace('["rules"]', json.dumps([value])), encoding="utf-8")
                with patch.object(Path, "iterdir", side_effect=AssertionError("must not collect")):
                    with self.assertRaises(CheckError):
                        consumer_contract(self.core, self.consumer)

    def test_recursive_rule_route_matches_collection_and_context(self) -> None:
        from core_check.context import build
        nested = self.consumer / "rules/nested"
        nested.mkdir()
        rule = nested / "child.md"
        rule.write_text(RULE_BODY.format(headers=DOC_HEADERS), encoding="utf-8")
        report = run_consumer(self.core, self.consumer)
        self.assertTrue(any(f.check == "consumer-rule-routes" and f.path == "rules/nested/child.md"
                            for f in report.findings))
        policy = self.consumer / "PROJECT_RULES.md"
        policy.write_text(policy.read_text(encoding="utf-8").replace(
            "<!-- /core-rule-routes:v1 -->",
            "| nested | [child](rules/nested/child.md) |\n<!-- /core-rule-routes:v1 -->"), encoding="utf-8")
        report = run_consumer(self.core, self.consumer)
        self.assertTrue(report.ok, report.findings)
        first = build(self.core, self.consumer, ["consumer:rules/nested/child.md"])
        second = build(self.core, self.consumer, ["consumer:rules/nested/child.md"])
        self.assertEqual(first.digest, second.digest)
        self.assertEqual(first.optional[0].path, "rules/nested/child.md")

    def test_virtual_links_reject_before_forbidden_metadata_enumeration_and_read(self) -> None:
        from core_check.context import build
        from core_check.gate import consumer_tree_digest
        alias = self.consumer / "rules/project.md"
        original_lstat = Path.lstat
        original_read = Path.read_bytes
        original_iterdir = Path.iterdir
        for target in (self.consumer / "private/secret.md", self.core / "forbidden.md",
                       Path(self.tmp.name) / "outside.md"):
            for action in (lambda: run_consumer(self.core, self.consumer),
                           lambda: consumer_tree_digest(self.core, self.consumer),
                           lambda: build(self.core, self.consumer, ["consumer:rules/project.md"])):
                with self.subTest(target=target, action=action):
                    touched = []
                    def lstat(path, *args, **kwargs):
                        if path == alias:
                            return SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0)
                        if path == target or target.parent == path:
                            touched.append(("metadata", path))
                        return original_lstat(path, *args, **kwargs)
                    def read(path):
                        if path == alias or path == target:
                            touched.append(("read", path))
                        return original_read(path)
                    def iterdir(path):
                        if path == target or path == target.parent:
                            touched.append(("enumerate", path))
                        return original_iterdir(path)
                    with patch.object(Path, "lstat", lstat), patch("os.readlink", return_value=str(target)), \
                         patch.object(Path, "read_bytes", read), patch.object(Path, "iterdir", iterdir):
                        if action.__code__.co_names[0] == "run_consumer":
                            self.assertFalse(action().ok)
                        else:
                            with self.assertRaises(CheckError):
                                action()
                    self.assertEqual(touched, [])

    def test_directory_link_rejected_before_descent(self) -> None:
        from core_check.gate import consumer_tree_digest
        alias = self.consumer / "rules/linked"
        alias.mkdir()
        original = Path.lstat
        target = self.consumer / "private"
        def lstat(path, *args, **kwargs):
            if path == alias:
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
            if path == target:
                self.fail("protected target metadata queried")
            return original(path, *args, **kwargs)
        with patch.object(Path, "lstat", lstat), patch("os.readlink", return_value=str(target)):
            with self.assertRaises(CheckError):
                consumer_tree_digest(self.core, self.consumer)

    def test_internal_file_alias_preserves_lexical_id_and_digest(self) -> None:
        from core_check.context import build
        from core_check.gate import consumer_tree_digest
        alias = self.consumer / "rules/project.md"
        target = self.consumer / "allowed.md"
        target.write_bytes(alias.read_bytes())
        original = Path.lstat
        def lstat(path, *args, **kwargs):
            if path == alias:
                return SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0)
            return original(path, *args, **kwargs)
        with patch.object(Path, "lstat", lstat), patch("os.readlink", return_value=str(target)):
            self.assertTrue(run_consumer(self.core, self.consumer).ok)
            package = build(self.core, self.consumer, ["consumer:rules/project.md"])
            self.assertEqual(package.optional[0].path, "rules/project.md")
            self.assertEqual(consumer_tree_digest(self.core, self.consumer),
                             consumer_tree_digest(self.core, self.consumer))

    def test_recheck_detects_retarget_and_read_failure(self) -> None:
        from core_check.declarations import consumer_contract, consumer_read_bytes
        contract = consumer_contract(self.core, self.consumer)
        alias = self.consumer / "rules/project.md"
        original = Path.lstat
        def lstat(path, *args, **kwargs):
            if path == alias:
                return SimpleNamespace(st_mode=stat.S_IFLNK, st_file_attributes=0)
            return original(path, *args, **kwargs)
        with patch.object(Path, "lstat", lstat), patch("os.readlink", return_value=str(self.consumer / "private/secret.md")), \
             patch.object(Path, "read_bytes", side_effect=AssertionError("must not read")):
            with self.assertRaises(CheckError):
                consumer_read_bytes(self.core, self.consumer, contract, alias)
        with patch.object(Path, "read_bytes", side_effect=OSError("sensitive detail")):
            with self.assertRaises(CheckError) as result:
                consumer_read_bytes(self.core, self.consumer, contract, alias)
            self.assertNotIn("sensitive detail", str(result.exception))

    @unittest.skipUnless(os.name == "nt", "Windows junction fixture")
    def test_actual_junction_boundary_and_internal_directory(self) -> None:
        from core_check.gate import consumer_tree_digest
        from core_check.context import build
        alias = self.consumer / "rules/linked"
        allowed = self.consumer / "allowed"
        allowed.mkdir()
        (allowed / "child.md").write_text(RULE_BODY.format(headers=DOC_HEADERS), encoding="utf-8")
        protected = self.consumer / "private"
        protected.mkdir()
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        original_lstat = Path.lstat
        original_iterdir = Path.iterdir
        original_read = Path.read_bytes
        for target in (allowed, protected, outside, self.core):
            completed = subprocess.run(["cmd", "/c", "mklink", "/J", str(alias), str(target)],
                                       capture_output=True, check=False)
            if completed.returncode:
                self.skipTest("Windows junction creation unavailable")
            try:
                if target == allowed:
                    policy = self.consumer / "PROJECT_RULES.md"
                    policy.write_text(policy.read_text(encoding="utf-8").replace(
                        "<!-- /core-rule-routes:v1 -->",
                        "| linked | [child](rules/linked/child.md) |\n<!-- /core-rule-routes:v1 -->"), encoding="utf-8")
                    self.assertTrue(run_consumer(self.core, self.consumer).ok)
                    package = build(self.core, self.consumer, ["consumer:rules/linked/child.md"])
                    self.assertEqual(package.optional[0].path, "rules/linked/child.md")
                    self.assertTrue(consumer_tree_digest(self.core, self.consumer))
                else:
                    touched = []
                    def lstat(path, *args, **kwargs):
                        if path == target:
                            touched.append("metadata")
                        return original_lstat(path, *args, **kwargs)
                    def iterdir(path):
                        if path == target or path == alias:
                            touched.append("enumerate")
                        return original_iterdir(path)
                    def read(path):
                        if target in path.parents:
                            touched.append("read")
                        return original_read(path)
                    # Core declaration reads are legitimate; collection itself must never descend.
                    from core_check.declarations import consumer_contract, consumer_contract_files
                    contract = consumer_contract(self.core, self.consumer)
                    with patch.object(Path, "lstat", lstat), patch.object(Path, "iterdir", iterdir), \
                         patch.object(Path, "read_bytes", read):
                        with self.assertRaises(CheckError):
                            consumer_contract_files(self.core, self.consumer, contract)
                    self.assertEqual(touched, [])
            finally:
                os.rmdir(alias)  # Remove this verified disposable junction entry only.

    def test_crlf_context_retains_universal_newline_fingerprint(self) -> None:
        from core_check.context import build
        from core_check.gate import consumer_tree_digest
        relatives = ("PROJECT_RULES.md", "CURRENT.md", "AGENTS.md", "CLAUDE.md", "rules/project.md")
        for relative in relatives:
            path = self.consumer / relative
            path.write_bytes(path.read_text(encoding="utf-8").encode("utf-8"))
            self.assertNotIn(b"\r", path.read_bytes())
        before = build(self.core, self.consumer, ["consumer:rules/project.md"])
        before_bytes = consumer_tree_digest(self.core, self.consumer)
        for relative in relatives:
            path = self.consumer / relative
            path.write_bytes(path.read_text(encoding="utf-8").replace("\n", "\r\n").encode("utf-8"))
            unpaired = path.read_bytes().replace(b"\r\n", b"")
            self.assertNotIn(b"\r", unpaired)
            self.assertNotIn(b"\n", unpaired)
        after = build(self.core, self.consumer, ["consumer:rules/project.md"])
        self.assertEqual(before.digest, after.digest)
        self.assertEqual(before.chars, after.chars)
        self.assertNotEqual(before_bytes, consumer_tree_digest(self.core, self.consumer))

    def test_actual_file_link_boundary(self) -> None:
        from core_check.gate import consumer_tree_digest
        alias = self.consumer / "rules/alias.md"
        try:
            alias.symlink_to(self.consumer / "rules/project.md")
        except OSError as exc:
            self.skipTest(f"OS symlink unavailable: {exc.winerror if hasattr(exc, 'winerror') else exc.errno}")
        self.assertTrue(consumer_tree_digest(self.core, self.consumer))
        alias.unlink()
        alias.symlink_to(self.consumer / "private/secret.md")
        with self.assertRaises(CheckError):
            consumer_tree_digest(self.core, self.consumer)


class ConsumerContractTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = temporary.name
        self.core, self.consumer = build_consumer(Path(self.tmp))

    def _require_capabilities(self, capabilities: object) -> None:
        policy = self.consumer / "PROJECT_RULES.md"
        policy.write_text(
            policy.read_text(encoding="utf-8").replace(
                '"protected_paths": ["private"]',
                '"required_core_capabilities": '
                + json.dumps(capabilities, ensure_ascii=False)
                + ',\n  "protected_paths": ["private"]',
            ),
            encoding="utf-8",
        )

    def test_clean_consumer_contract_passes(self) -> None:
        report = run_consumer(self.core, self.consumer)
        self.assertTrue(report.ok, [finding.as_dict() for finding in report.findings])

    def test_consumer_contract_rejects_duplicate_protected_paths_in_both_orders(self) -> None:
        from core_check.declarations import consumer_contract

        policy = self.consumer / "PROJECT_RULES.md"
        original = policy.read_text(encoding="utf-8")
        for first, second in ((["private"], []), ([], ["private"])):
            with self.subTest(first=first, second=second):
                duplicate = f'"protected_paths": {json.dumps(first)}, "protected_paths": {json.dumps(second)}'
                policy.write_text(original.replace('"protected_paths": ["private"]', duplicate), encoding="utf-8")
                with self.assertRaisesRegex(CheckError, r"중복.*protected_paths"):
                    consumer_contract(self.core, self.consumer)

    def test_consumer_contract_rejects_duplicate_keys_in_nested_objects(self) -> None:
        from core_check.declarations import consumer_contract

        policy = self.consumer / "PROJECT_RULES.md"
        original = policy.read_text(encoding="utf-8")
        duplicate = original.replace('"codex": "AGENTS.md"', '"codex": "AGENTS.md", "codex": "AGENTS.md"')
        policy.write_text(duplicate, encoding="utf-8")
        with self.assertRaisesRegex(CheckError, r"중복.*codex"):
            consumer_contract(self.core, self.consumer)

    def test_consumer_contract_allows_matching_keys_in_separate_objects(self) -> None:
        from core_check.declarations import consumer_contract

        self._require_capabilities({"codex": 1})
        contract = consumer_contract(self.core, self.consumer)
        self.assertEqual(contract["entry_pointers"]["codex"], "AGENTS.md")
        self.assertEqual(contract["required_core_capabilities"], {"codex": 1})

    def test_consumer_unsupported_uri_is_still_an_error(self) -> None:
        with (self.consumer / "CURRENT.md").open("a", encoding="utf-8") as stream:
            stream.write("\n[app](example+tool://thread/id)\n")
        report = run_consumer(self.core, self.consumer)
        findings = [f for f in report.findings if f.check == "consumer-markdown-links"]
        self.assertFalse(report.ok)
        self.assertEqual(
            [(f.path, f.severity, f.message) for f in findings],
            [("CURRENT.md", "error", "지원하지 않는 링크 형식: example+tool://thread/id")],
        )

    def test_host_without_git_fails_closed(self) -> None:
        set_consumer_role(self.consumer, "host")
        with patch("core_check.integrity.subprocess.run", side_effect=OSError("git unavailable")):
            report = run_consumer(self.core, self.consumer)
        finding = [f for f in report.findings if f.check == "consumer-core-read-only"][0]
        self.assertIn("Git 상태를 실행할 수 없다", finding.message)

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_host_assume_unchanged_flag_fails_closed(self) -> None:
        set_consumer_role(self.consumer, "host")
        initialize_clean_git(self.core)
        subprocess.run(
            ["git", "update-index", "--assume-unchanged", "data.json"],
            cwd=self.core,
            capture_output=True,
            check=True,
        )
        (self.core / "data.json").write_text('{"hidden": true}\n', encoding="utf-8")
        findings = run_consumer(self.core, self.consumer).findings
        finding = [f for f in findings if f.check == "consumer-core-read-only"][0]
        self.assertIn("index 우회 flag", finding.message)

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_host_stat_cache_cannot_hide_same_size_blob_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "f.txt"
            target.write_bytes(b"aaaa")
            stamp = 946_684_800_000_000_000
            os.utime(target, ns=(stamp, stamp))
            commands = (
                ["git", "init", "--quiet"],
                ["git", "config", "core.autocrlf", "false"],
                ["git", "config", "core.trustctime", "false"],
                ["git", "config", "core.checkStat", "minimal"],
                ["git", "add", "-A"],
                [
                    "git",
                    "-c",
                    "user.name=Core Test",
                    "-c",
                    "user.email=core-test@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "--quiet",
                    "-m",
                    "fixture",
                ],
            )
            for command in commands:
                subprocess.run(command, cwd=root, capture_output=True, check=True)
            target.write_bytes(b"bbbb")
            os.utime(target, ns=(stamp, stamp))
            clean, detail = host_core_cleanliness(root)
            self.assertFalse(clean)
            self.assertIn("tracked blob 내용이 HEAD와 다르다: f.txt", detail)

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_host_rejects_clean_status_checkout_with_different_raw_eol_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            source = base / "source"
            checkout = base / "checkout"
            source.mkdir()
            (source / "f.txt").write_bytes(b"a\nb\n")
            initialize_clean_git(source)
            subprocess.run(
                [
                    "git",
                    "-c",
                    "core.autocrlf=true",
                    "clone",
                    "--quiet",
                    str(source),
                    str(checkout),
                ],
                cwd=base,
                capture_output=True,
                check=True,
            )
            subprocess.run(
                ["git", "config", "core.autocrlf", "true"],
                cwd=checkout,
                capture_output=True,
                check=True,
            )
            self.assertEqual((checkout / "f.txt").read_bytes(), b"a\r\nb\r\n")
            status = subprocess.run(
                ["git", "status", "--porcelain"],
                cwd=checkout,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            )
            self.assertEqual(status.stdout, "")
            clean, detail = host_core_cleanliness(checkout)
            self.assertFalse(clean)
            self.assertIn("tracked blob 내용이 HEAD와 다르다: f.txt", detail)

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_host_batches_content_attribute_lookup_for_regular_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_bytes(b"a\n")
            (root / "b.txt").write_bytes(b"b\n")
            initialize_clean_git(root)
            with patch.object(
                integrity_module,
                "_run_host_git",
                wraps=integrity_module._run_host_git,
            ) as run_git:
                clean, detail = host_core_cleanliness(root)
            self.assertTrue(clean, detail)
            attribute_calls = [
                call
                for call in run_git.call_args_list
                if len(call.args) > 1 and call.args[1] == "check-attr"
            ]
            self.assertEqual(len(attribute_calls), 1)

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_host_rejects_external_clean_filter_before_hashing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "core"
            root.mkdir()
            (root / ".gitattributes").write_bytes(b"f.txt filter=evil\n")
            (root / "f.txt").write_bytes(b"safe\n")
            marker = base / "filter-ran.txt"
            filter_script = base / "filter.py"
            filter_script.write_text(
                "from pathlib import Path\n"
                "import sys\n"
                "data = sys.stdin.buffer.read()\n"
                "Path(sys.argv[1]).write_text('ran', encoding='utf-8')\n"
                "sys.stdout.buffer.write(data)\n",
                encoding="utf-8",
            )
            initialize_clean_git(root)
            filter_command = f'"{sys.executable}" "{filter_script}" "{marker}"'
            subprocess.run(
                ["git", "config", "filter.evil.clean", filter_command],
                cwd=root,
                capture_output=True,
                check=True,
            )
            subprocess.run(
                ["git", "config", "filter.evil.required", "true"],
                cwd=root,
                capture_output=True,
                check=True,
            )
            clean, detail = host_core_cleanliness(root)
            self.assertFalse(clean)
            self.assertIn("content 변환 가능성", detail)
            self.assertFalse(marker.exists(), "unsafe clean filter가 hash 전에 실행됐다")

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_host_rejects_ident_content_transformation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".gitattributes").write_text("f.txt ident\n", encoding="utf-8")
            (root / "f.txt").write_text("$Id$\n", encoding="utf-8")
            initialize_clean_git(root)
            clean, detail = host_core_cleanliness(root)
            self.assertFalse(clean)
            self.assertIn("ident=set", detail)

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_host_extra_empty_directory_fails_closed(self) -> None:
        set_consumer_role(self.consumer, "host")
        initialize_clean_git(self.core)
        (self.core / "empty-cache").mkdir()
        findings = run_consumer(self.core, self.consumer).findings
        finding = [f for f in findings if f.check == "consumer-core-read-only"][0]
        self.assertIn("Git이 소유하지 않는 directory", finding.message)

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_host_git_environment_cannot_redirect_cleanliness_check(self) -> None:
        set_consumer_role(self.consumer, "host")
        initialize_clean_git(self.core)
        mirror = Path(self.tmp) / "clean-mirror"
        build_clean(mirror)
        initialize_clean_git(mirror)
        (self.core / "data.json").write_text('{"dirty": true}\n', encoding="utf-8")
        # Give the checker real Git overrides without changing the test runner's environment.
        env = dict(os.environ, GIT_DIR=str(mirror / ".git"), GIT_WORK_TREE=str(mirror),
                   PYTHONPATH=str(ROOT / "src"))
        probe = (
            "import json, sys\n"
            "from pathlib import Path\n"
            "from core_check.integrity import run_consumer\n"
            "report = run_consumer(Path(sys.argv[1]), Path(sys.argv[2]))\n"
            "print(json.dumps(report.as_dict()))\n"
        )
        result = subprocess.run(
            [sys.executable, "-B", "-c", probe, str(self.core), str(self.consumer)],
            env=env, capture_output=True, text=True, check=True,
        )
        findings = json.loads(result.stdout)["findings"]
        messages = [f["message"] for f in findings if f["check"] == "consumer-core-read-only"]
        self.assertTrue(any("data.json" in message for message in messages), messages)

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_host_core_must_be_its_own_git_toplevel(self) -> None:
        set_consumer_role(self.consumer, "host")
        initialize_clean_git(self.consumer)
        findings = run_consumer(self.core, self.consumer).findings
        finding = [f for f in findings if f.check == "consumer-core-read-only"][0]
        self.assertIn("Git top-level이 core_root와 다르다", finding.message)

    def test_contract_version_mismatch_is_detected(self) -> None:
        policy = self.consumer / "PROJECT_RULES.md"
        policy.write_text(
            policy.read_text(encoding="utf-8").replace('"contract_version": 2', '"contract_version": 99'),
            encoding="utf-8",
        )
        self.assertFalse(run_consumer(self.core, self.consumer).ok)

    def test_invalid_contract_reports_only_executed_check(self) -> None:
        policy = self.consumer / "PROJECT_RULES.md"
        policy.write_text(
            policy.read_text(encoding="utf-8").replace(
                '"consumer_role": "maintainer"', '"consumer_role": "invalid"'
            ),
            encoding="utf-8",
        )
        report = run_consumer(self.core, self.consumer)
        self.assertEqual(report.ran, ["consumer-contract"])
        self.assertEqual(
            set(report.skipped),
            {
                "consumer-core-read-only",
                "consumer-capabilities",
                "consumer-entry",
                "consumer-state",
                "consumer-rule-routes",
                "consumer-document-headers",
                "consumer-markdown-links",
                "consumer-submodule",
            },
        )
        self.assertTrue(all("실행하지 않았다" in reason for reason in report.skipped.values()))

    def test_missing_required_capability_key_keeps_existing_host_compatible(self) -> None:
        self.assertTrue(run_consumer(self.core, self.consumer).ok)

    def test_installed_required_capability_passes(self) -> None:
        declare_optional_shared_data(self.core, installed=True)
        self._require_capabilities({"shared_data": 1})
        report = run_consumer(self.core, self.consumer)
        self.assertTrue(report.ok, [finding.as_dict() for finding in report.findings])

    def test_absent_required_capability_fails(self) -> None:
        declare_optional_shared_data(self.core)
        self._require_capabilities({"shared_data": 1})
        findings = run_consumer(self.core, self.consumer).findings
        self.assertTrue(
            any(finding.check == "consumer-capabilities" for finding in findings),
            [finding.as_dict() for finding in findings],
        )

    def test_required_capability_version_must_be_positive(self) -> None:
        self._require_capabilities({"shared_data": 0})
        findings = run_consumer(self.core, self.consumer).findings
        self.assertTrue(any(finding.check == "consumer-contract" for finding in findings))

    def test_required_capability_version_must_be_available(self) -> None:
        declare_optional_shared_data(self.core, installed=True)
        self._require_capabilities({"shared_data": 2})
        findings = run_consumer(self.core, self.consumer).findings
        self.assertTrue(
            any(
                finding.check == "consumer-capabilities" and "요구 버전" in finding.message
                for finding in findings
            ),
            [finding.as_dict() for finding in findings],
        )

    def test_entry_order_mismatch_is_detected(self) -> None:
        (self.consumer / "AGENTS.md").write_text(
            "# Entry\n\n[Policy](PROJECT_RULES.md)\n[Core](core/ROUTER.md)\n[State](CURRENT.md)\n",
            encoding="utf-8",
        )
        findings = run_consumer(self.core, self.consumer).findings
        self.assertTrue(any(finding.check == "consumer-entry" for finding in findings))

    def test_entry_references_are_specific_to_each_agent(self) -> None:
        codex, claude = self.consumer / "AGENTS.md", self.consumer / "CLAUDE.md"
        markdown, imports = codex.read_text("utf8"), claude.read_text("utf8")
        for a, b, invalid in ((markdown, imports, set()), (imports, imports, {codex.name}),
                              (markdown, markdown, {claude.name}),
                              (markdown + "@CURRENT.md\n", imports, {codex.name}),
                              (markdown.replace("CURRENT.md)", "CURRENT.md#other)"), imports, {codex.name})):
            with self.subTest(invalid=invalid):
                codex.write_text(a, encoding="utf8")
                claude.write_text(b, encoding="utf8")
                findings = run_consumer(self.core, self.consumer).findings
                self.assertEqual({f.path for f in findings if f.check == "consumer-entry"}, invalid)

    def test_spaces_in_entry_paths_and_document_links(self) -> None:
        original = self.consumer / "CURRENT.md"
        state = original.rename(self.consumer / "Current Notes.md")
        policy = self.consumer / "PROJECT_RULES.md"
        policy.write_text(policy.read_text("utf8").replace("CURRENT.md", state.name), encoding="utf8")
        claude = self.consumer / "CLAUDE.md"
        claude.write_text(claude.read_text("utf8").replace("CURRENT.md", state.name), encoding="utf8")
        codex = self.consumer / "AGENTS.md"
        template = codex.read_text("utf8")
        for destination in ("Current%20Notes.md", "<Current Notes.md>"):
            with self.subTest(destination=destination):
                codex.write_text(template.replace("CURRENT.md", destination), encoding="utf8")
                self.assertTrue(run_consumer(self.core, self.consumer).ok)
        with state.open("a", encoding="utf8") as output:
            output.write("\n[one](Missing%20File.md) and [two](<Missing File.md>)\n")
        errors = [f for f in run_consumer(self.core, self.consumer).findings
                  if f.check == "consumer-markdown-links"]
        self.assertEqual([f.path for f in errors], [state.name, state.name])

    def test_protected_path_is_not_read(self) -> None:
        private = self.consumer / "private"
        private.mkdir()
        (private / "secret.txt").write_text("do-not-read\n", encoding="utf-8")
        report = run_consumer(self.core, self.consumer)
        self.assertTrue(report.ok, [finding.as_dict() for finding in report.findings])

    def test_protected_path_cannot_overlap_rule_root(self) -> None:
        policy = self.consumer / "PROJECT_RULES.md"
        policy.write_text(
            policy.read_text(encoding="utf-8").replace(
                '"protected_paths": ["private"]',
                '"protected_paths": ["rules/private"]',
            ),
            encoding="utf-8",
        )
        findings = run_consumer(self.core, self.consumer).findings
        self.assertTrue(any(finding.check == "consumer-contract" for finding in findings))


class FailureAbsorptionTest(unittest.TestCase):
    """실패 예방책은 규칙·테스트만 소유하고 사건 문서는 남기지 않는다."""

    def test_failure_event_documents_are_not_kept(self) -> None:
        cases = sorted((ROOT / "failures").glob("*.md"))
        self.assertEqual(cases, [], [path.name for path in cases])


@unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 commit snapshot fixture를 건너뛴다")
class CommitSnapshotTest(unittest.TestCase):
    """작업 트리 통과가 완료 commit snapshot 통과를 대신하지 못한다."""

    def test_clean_clone_exposes_worktree_only_route_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "repo"
            clone = base / "clone"
            root.mkdir()
            build_clean(root)

            def git(*args: str, cwd: Path = root) -> None:
                subprocess.run(
                    [shutil.which("git") or "git", *args],
                    cwd=cwd,
                    check=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )

            git("init", "--quiet")
            git("config", "user.name", "Core Snapshot Test")
            git("config", "user.email", "core-snapshot@example.invalid")
            git("add", ".")
            git("commit", "--quiet", "-m", "baseline")

            router = (root / "ROUTER.md").read_text(encoding="utf-8").replace(
                "<!-- /core-rule-routes:v1 -->",
                "| 작업 트리 전용 | [늦게 추가된 규칙](rules/late.md) |\n<!-- /core-rule-routes:v1 -->",
            )
            (root / "ROUTER.md").write_text(router, encoding="utf-8")
            (root / "rules" / "late.md").write_text(
                RULE_BODY.format(headers=DOC_HEADERS), encoding="utf-8"
            )
            self.assertTrue(run_all(root).ok)

            git("add", "ROUTER.md")
            git("commit", "--quiet", "-m", "broken candidate")
            git("clone", "--quiet", str(root), str(clone), cwd=base)

            report = run_all(clone)
            self.assertFalse(report.ok)
            self.assertTrue(
                any(f.check in {"markdown-links", "rule-routes"} for f in report.findings),
                [f.as_dict() for f in report.findings],
            )


class PublicInterfaceTest(unittest.TestCase):
    """공개 인터페이스의 정상·오류·경계 동작."""

    def setUp(self) -> None:
        from core_check import cli

        self.cli = cli
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = temporary.name
        self.core, self.consumer = build_consumer(Path(self.tmp))

    def _run(self, *argv: str) -> tuple[int, dict]:
        import contextlib
        import io

        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = self.cli.main(list(argv))
        return code, json.loads(buffer.getvalue())

    def test_verify_returns_zero_on_clean_tree(self) -> None:
        code, payload = self._run("--core-root", str(self.core), "verify")
        self.assertEqual(code, self.cli.EXIT_OK)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["contract_version"], 2)
        self.assertEqual(payload["scope"], "core")

    def test_deprecated_root_alias_still_verifies_core(self) -> None:
        code, payload = self._run("--root", str(self.core), "verify")
        self.assertEqual(code, self.cli.EXIT_OK)
        self.assertTrue(payload["ok"])

    def test_verify_returns_one_on_findings(self) -> None:
        (self.core / "data.json").write_text("{broken", encoding="utf-8")
        code, payload = self._run("--core-root", str(self.core), "verify")
        self.assertEqual(code, self.cli.EXIT_FINDINGS)
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["findings"])

    def test_missing_root_returns_two(self) -> None:
        code, payload = self._run("--core-root", str(self.core / "nope"), "verify")
        self.assertEqual(code, self.cli.EXIT_UNUSABLE)
        self.assertIn("error", payload)

    def test_state_diagnostics_reach_public_verify_without_changing_result_fields(self) -> None:
        state = self.consumer / "CURRENT.md"
        valid = state.read_text(encoding="utf-8")
        code, payload = self._run(
            "--core-root", str(self.core), "--consumer-root", str(self.consumer), "verify"
        )
        self.assertEqual(code, self.cli.EXIT_OK, payload)
        invalid = valid.replace("## 직전 게이트", "## 직전 게이트\n\n- 추가 판정: `not_run`")
        state.write_bytes(invalid.encode("utf-8"))
        code, payload = self._run(
            "--core-root", str(self.core), "--consumer-root", str(self.consumer), "verify"
        )
        self.assertEqual(code, self.cli.EXIT_OK, payload)
        findings = [f for f in payload["findings"] if f["check"] == "consumer-state"]
        self.assertEqual(len(findings), 1)
        self.assertEqual(set(findings[0]), {"check", "path", "message", "severity"})
        self.assertEqual(findings[0]["path"], "CURRENT.md")
        self.assertIn("판정 2개", findings[0]["message"])
        self.assertIn("행)", findings[0]["message"])
        self.assertIn("현재 결과", findings[0]["message"])

    def test_context_command_reports_selection(self) -> None:
        code, payload = self._run(
            "--core-root",
            str(self.core),
            "--consumer-root",
            str(self.consumer),
            "context",
            "--rule",
            "core:rules/sample.md",
        )
        self.assertEqual(code, self.cli.EXIT_OK)
        self.assertIn({"scope": "core", "path": "rules/sample.md"}, payload["optional"])
        self.assertEqual(len(payload["required"]), 3)

    def test_renamed_pointer_is_rejected_even_when_declaration_matches(self) -> None:
        args = ("--core-root", str(self.core), "--consumer-root", str(self.consumer))
        policy = self.consumer / "PROJECT_RULES.md"
        original = policy.read_text(encoding="utf-8")
        for agent, filename in (("codex", "AGENTS.md"), ("claude", "CLAUDE.md")):
            with self.subTest(agent=agent):
                pointer = self.consumer / filename
                alternate = self.consumer / f"{agent}-start.md"
                pointer.rename(alternate)
                policy.write_text(original.replace(f'"{filename}"', f'"{alternate.name}"'), encoding="utf-8")
                code, payload = self._run(*args, "verify")
                alternate.rename(pointer)
                policy.write_text(original, encoding="utf-8")
                self.assertEqual(code, self.cli.EXIT_UNUSABLE, payload)
                self.assertIn(f"entry_pointers.{agent}", payload["error"])
                self.assertIn(filename, payload["error"])

    def test_context_rejects_empty_declared_state(self) -> None:
        args = ("--core-root", str(self.core), "--consumer-root", str(self.consumer))
        for content in ("", " \n\t"):
            with self.subTest(content=content):
                (self.consumer / "CURRENT.md").write_text(content, encoding="utf-8")
                code, payload = self._run(*args, "context")
                self.assertEqual(code, self.cli.EXIT_UNUSABLE, payload)
                self.assertIn("CURRENT.md", payload["error"])
                self.assertIn("비어", payload["error"])

    def test_entry_files_require_active_references(self) -> None:
        args = ("--core-root", str(self.core), "--consumer-root", str(self.consumer), "verify")
        for name in ("AGENTS.md", "CLAUDE.md"):
            pointer = self.consumer / name
            body = pointer.read_text(encoding="utf-8")
            for example in (f"<!--\n{body}\n-->", f"```text\n{body}\n```"):
                with self.subTest(pointer=name, prefix=example[:4]):
                    pointer.write_text(example, encoding="utf-8")
                    code, report = self._run(*args)
                    self.assertEqual(code, self.cli.EXIT_FINDINGS, report)
                    self.assertTrue(any(f["check"] == "consumer-entry" and f["path"] == name
                                        for f in report["findings"]))
                    pointer.write_text(body + "\n" + example + "\n<!-- [old](obsolete.md) -->", encoding="utf-8")
                    code, report = self._run(*args)
                    self.assertEqual(code, self.cli.EXIT_OK, report)
            pointer.write_text(body, encoding="utf-8")

    def test_only_visible_route_owner_cells_select_rules(self) -> None:
        args = ("--core-root", str(self.core), "--consumer-root", str(self.consumer))
        for scope, policy, rule in (("core", self.core / "ROUTER.md", "rules/sample.md"),
                                    ("consumer", self.consumer / "PROJECT_RULES.md", "rules/project.md")):
            original = policy.read_text(encoding="utf-8")
            row = next(line for line in original.splitlines() if f"({rule})" in line)
            for replacement in (f"<!--\n{row}\n-->", f"```markdown\n{row}\n```", f"\n{row}",
                                f"See [reference]({rule}).", f"| [trigger]({rule}) | disabled |",
                                f"| example | `[rule]({rule})` |"):
                with self.subTest(scope=scope, replacement=replacement):
                    policy.write_text(original.replace(row, replacement), encoding="utf-8")
                    code, payload = self._run(*args, "context", "--rule", f"{scope}:{rule}")
                    self.assertEqual(code, self.cli.EXIT_UNUSABLE, payload)
                    self.assertIn(f"{scope}:{rule}", payload["error"])
            start = original.index("<!-- core-rule-routes:v1 -->")
            end = original.index("<!-- /core-rule-routes:v1 -->") + len("<!-- /core-rule-routes:v1 -->")
            example = original[start:end]
            policy.write_text(original + "\n```markdown\n" + example + "\n```\n", encoding="utf-8")
            code, payload = self._run(*args, "context", "--rule", f"{scope}:{rule}")
            self.assertEqual(code, self.cli.EXIT_OK, payload)
            self.assertEqual(payload["optional"], [{"scope": scope, "path": rule}])
            policy.write_text(original, encoding="utf-8")

    def test_context_rejects_unrouted_rule_with_structured_error(self) -> None:
        code, payload = self._run(
            "--core-root",
            str(self.core),
            "--consumer-root",
            str(self.consumer),
            "context",
            "--rule",
            "core:rules/nope.md",
        )
        self.assertEqual(code, self.cli.EXIT_UNUSABLE)
        self.assertEqual(payload["kind"], "CheckError")

    def test_context_explicit_budget_preserves_fingerprint_and_rejects_overflow(self) -> None:
        args = ("--core-root", str(self.core), "--consumer-root", str(self.consumer),
                "context", "--rule", "core:rules/sample.md")
        code, default = self._run(*args)
        self.assertEqual(code, self.cli.EXIT_OK)
        code, exact = self._run(*args, "--budget", str(default["chars"]))
        self.assertEqual(code, self.cli.EXIT_OK)
        self.assertIsNone(default["budget"])
        self.assertEqual(exact["budget"], default["chars"])
        self.assertEqual({k: v for k, v in default.items() if k != "budget"},
                         {k: v for k, v in exact.items() if k != "budget"})
        for budget in (default["chars"] - 1, 0, -1):
            code, rejected = self._run(*args, "--budget", str(budget))
            self.assertEqual(code, self.cli.EXIT_UNUSABLE)
            self.assertEqual(rejected["kind"], "ContextBudgetError")
            self.assertNotIn("unexpected", rejected)

    def test_context_real_core_rule_composition(self) -> None:
        # Copy the released Core text into a temporary packaging fixture.
        actual_core = self.consumer / "actual-core"
        shutil.copytree(ROOT, actual_core,
                        ignore=shutil.ignore_patterns(".git", "experimental", "__pycache__", "*.pyc"))
        policy = self.consumer / "PROJECT_RULES.md"
        policy.write_text(policy.read_text(encoding="utf-8").replace(
            '"core_path": "core"', '"core_path": "actual-core"'), encoding="utf-8")
        rules = ["work-contract", "rule-governance", "document-work", "staged-work-design"]
        args = ["--core-root", str(actual_core), "--consumer-root", str(self.consumer), "context"]
        for rule in rules:
            args.extend(["--rule", f"core:rules/{rule}.md"])
        code, package = self._run(*args, "--budget", "1000000")
        self.assertEqual(code, self.cli.EXIT_OK, package)
        self.assertEqual(len(package["optional"]), len(rules))
        code, exact = self._run(*args, "--budget", str(package["chars"]))
        self.assertEqual(code, self.cli.EXIT_OK)
        self.assertEqual(exact["budget"], package["chars"])
        self.assertEqual({k: v for k, v in package.items() if k != "budget"},
                         {k: v for k, v in exact.items() if k != "budget"})
        code, rejected = self._run(*args, "--budget", str(package["chars"] - 1))
        self.assertEqual(code, self.cli.EXIT_UNUSABLE)
        self.assertEqual(rejected["kind"], "ContextBudgetError")

    def test_context_requires_consumer_root(self) -> None:
        code, payload = self._run("--core-root", str(self.core), "context")
        self.assertEqual(code, self.cli.EXIT_UNUSABLE)
        self.assertEqual(payload["kind"], "CheckError")

    def test_verify_can_include_consumer_contract(self) -> None:
        code, payload = self._run(
            "--core-root", str(self.core), "--consumer-root", str(self.consumer), "verify"
        )
        self.assertEqual(code, self.cli.EXIT_OK)
        self.assertEqual(payload["scope"], "core+consumer")

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_host_verify_diagnoses_dirty_core_but_context_rejects_use(self) -> None:
        set_consumer_role(self.consumer, "host")
        initialize_host_consumer_gitlink(self.core, self.consumer)
        (self.core / "data.json").write_text('{"changed": true}\n', encoding="utf-8")
        code, payload = self._run(
            "--core-root", str(self.core), "--consumer-root", str(self.consumer), "verify"
        )
        self.assertEqual(code, self.cli.EXIT_FINDINGS)
        self.assertTrue(
            any(finding["check"] == "consumer-core-read-only" for finding in payload["findings"])
        )

        code, payload = self._run(
            "--core-root", str(self.core), "--consumer-root", str(self.consumer), "context"
        )
        self.assertEqual(code, self.cli.EXIT_UNUSABLE)
        self.assertIn("Host Core 읽기 전용 사전 검사 실패", payload["error"])

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_host_verify_checks_core_after_unexpected_error(self) -> None:
        set_consumer_role(self.consumer, "host")
        initialize_host_consumer_gitlink(self.core, self.consumer)

        def mutate_then_fail(root: Path):
            (root / "unexpected-cache").mkdir()
            raise RuntimeError("simulated failure")

        with patch.object(self.cli, "run_all", side_effect=mutate_then_fail):
            code, payload = self._run(
                "--core-root", str(self.core), "--consumer-root", str(self.consumer), "verify"
            )
        self.assertEqual(code, self.cli.EXIT_UNUSABLE)
        self.assertEqual(payload["kind"], "CheckError")
        self.assertIn("Core tree 또는 HEAD/index 상태가 실행 중 변경", payload["error"])

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host 진단 fixture를 건너뛴다")
    def test_host_verify_diagnoses_unlinked_core_head_as_finding(self) -> None:
        set_consumer_role(self.consumer, "host")
        initialize_host_consumer_gitlink(self.core, self.consumer)
        subprocess.run(
            [
                "git",
                "-c", "user.name=Core Test",
                "-c", "user.email=core-test@example.invalid",
                "-c", "commit.gpgsign=false",
                "commit", "--quiet", "--allow-empty", "-m", "unlinked",
            ],
            cwd=self.core,
            capture_output=True,
            check=True,
        )
        code, payload = self._run(
            "--core-root", str(self.core), "--consumer-root", str(self.consumer), "verify"
        )
        self.assertEqual(code, self.cli.EXIT_FINDINGS, payload)
        self.assertTrue(
            any(finding["check"] == "consumer-submodule" for finding in payload["findings"])
        )

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host 진단 fixture를 건너뛴다")
    def test_host_verifies_git_quoted_path_in_named_submodule_section(self) -> None:
        relative = "libs/C# Tools"
        moved = self.consumer / relative
        moved.parent.mkdir()
        self.core.rename(moved)
        for name, old, new in [
            ("PROJECT_RULES.md", '"core_path": "core"', f'"core_path": "{relative}"'),
            ("AGENTS.md", "core/ROUTER.md", "libs/C%23%20Tools/ROUTER.md"),
            ("CLAUDE.md", "@core/ROUTER.md", f"@{relative}/ROUTER.md"),
        ]:
            path = self.consumer / name
            path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")
        set_consumer_role(self.consumer, "host")
        subprocess.run(["git", "config", "--file", ".gitmodules", "submodule.core.path", relative],
                       cwd=self.consumer, check=True)
        initialize_host_consumer_gitlink(moved, self.consumer)
        args = ["--core-root", str(moved), "--consumer-root", str(self.consumer)]
        code, payload = self._run(*args, "gate")
        self.assertEqual(code, self.cli.EXIT_OK, payload)

        modules = self.consumer / ".gitmodules"
        modules.write_text(modules.read_text(encoding="utf-8").replace('[submodule "core"]', '[other]'),
                           encoding="utf-8")
        code, payload = self._run(*args, "verify")
        self.assertEqual(code, self.cli.EXIT_FINDINGS, payload)
        self.assertTrue(any(item["check"] == "consumer-submodule" and item["path"] == ".gitmodules"
                            for item in payload["findings"]), payload)

    def test_static_maintainer_checks_submodule_when_git_is_unavailable(self) -> None:
        args = ["--core-root", str(self.core), "--consumer-root", str(self.consumer), "verify"]
        modules = self.consumer / ".gitmodules"
        with patch("core_check.integrity._run_host_git", side_effect=FileNotFoundError("git")):
            code, payload = self._run(*args)
            self.assertEqual(code, self.cli.EXIT_OK, payload)
            for value in ("elsewhere", r'"\u0063ore"'):
                with self.subTest(value=value):
                    modules.write_text(f'[submodule "core"]\npath = {value}\n', encoding="utf-8")
                    code, payload = self._run(*args)
                    self.assertEqual(code, self.cli.EXIT_FINDINGS, payload)
                    self.assertTrue(any(item["check"] == "consumer-submodule" for item in payload["findings"]))

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host 진단 fixture를 건너뛴다")
    def test_host_verify_diagnoses_malformed_gitmodules_as_finding(self) -> None:
        set_consumer_role(self.consumer, "host")
        initialize_host_consumer_gitlink(self.core, self.consumer)
        (self.consumer / ".gitmodules").write_bytes(b"\xff\xfe\x00")
        code, payload = self._run(
            "--core-root", str(self.core), "--consumer-root", str(self.consumer), "verify"
        )
        self.assertEqual(code, self.cli.EXIT_FINDINGS, payload)
        self.assertTrue(
            any(
                finding["check"] == "consumer-submodule"
                and "UTF-8" in finding["message"]
                for finding in payload["findings"]
            )
        )

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host 진단 fixture를 건너뛴다")
    def test_host_verify_version_read_is_inside_observation_boundary(self) -> None:
        set_consumer_role(self.consumer, "host")
        initialize_host_consumer_gitlink(self.core, self.consumer)
        original = self.cli._version

        def mutate_during_version(root: Path) -> int:
            version = original(root)
            (root / "version-read-cache").mkdir()
            return version

        with patch.object(self.cli, "_version", side_effect=mutate_during_version):
            code, payload = self._run(
                "--core-root", str(self.core), "--consumer-root", str(self.consumer), "verify"
            )
        self.assertEqual(code, self.cli.EXIT_UNUSABLE)
        self.assertEqual(payload["kind"], "CheckError")
        self.assertIn("실행 중 변경", payload["error"])

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host CLI 역할 fixture를 건너뛴다")
    def test_host_cli_rejects_role_flip_during_contract_parse(self) -> None:
        set_consumer_role(self.consumer, "host")
        initialize_host_consumer_gitlink(self.core, self.consumer)
        original = self.cli.consumer_contract

        def flip_before_parse(*args: object, **kwargs: object):
            set_consumer_role(self.consumer, "maintainer")
            return original(*args, **kwargs)

        with patch.object(
            self.cli,
            "consumer_contract",
            side_effect=flip_before_parse,
        ):
            code, payload = self._run(
                "--core-root", str(self.core),
                "--consumer-root", str(self.consumer),
                "verify",
            )
        self.assertEqual(code, self.cli.EXIT_UNUSABLE)
        self.assertIn("소비 계약 해석 중", payload["error"])

    @unittest.skipUnless(shutil.which("git"), "Git이 없어 관찰 실패 fixture를 건너뛴다")
    def test_host_context_rejects_role_flip_during_observation(self) -> None:
        from core_check import gate

        set_consumer_role(self.consumer, "host")
        initialize_host_consumer_gitlink(self.core, self.consumer)
        original = gate._policy_file_digest
        reads = 0

        def flip_after_first_digest(path: Path) -> str:
            nonlocal reads
            digest = original(path)
            reads += 1
            if reads == 1:
                set_consumer_role(self.consumer, "maintainer")
            return digest

        with patch.object(gate, "_policy_file_digest", side_effect=flip_after_first_digest):
            code, payload = self._run(
                "--core-root", str(self.core),
                "--consumer-root", str(self.consumer), "context",
            )
        self.assertEqual(code, self.cli.EXIT_UNUSABLE)
        self.assertIn("관찰 기준선 고정 중 변경", payload["error"])
        self.assertEqual(
            self.cli.consumer_contract(self.core, self.consumer)["consumer_role"],
            "maintainer",
        )

    @unittest.skipUnless(shutil.which("git"), "Git is required for the changing enclosing repository")
    def test_outer_commit_does_not_interrupt_non_git_maintainer_verify(self) -> None:
        from core_check import gate

        # The fixture also covers a path that cannot be a single entry in a Git ceilings list.
        outer = Path(self.tmp) / f"work{os.pathsep}area"
        core, consumer = build_consumer(outer)
        (outer / ".gitignore").write_text("/consumer/\n", encoding="utf-8")
        initialize_clean_git(outer)
        pointer = consumer / "AGENTS.md"
        original_pointer = pointer.read_text(encoding="utf-8")
        observe = gate.host_consumer_gitlink_observation_fingerprint
        for broken in (False, True):
            with self.subTest(broken=broken):
                if broken:
                    pointer.write_text(original_pointer.replace("core/ROUTER.md", "<Missing Core/ROUTER.md>"),
                                       encoding="utf-8")
                committed = False

                def advance_outer_head(*args):
                    nonlocal committed
                    result = observe(*args)
                    if not committed:
                        subprocess.run(
                            ["git", "-c", "user.name=Core Test", "-c", "user.email=core-test@example.invalid",
                             "-c", "commit.gpgsign=false", "commit", "--quiet", "--allow-empty", "-m", "other work"],
                            cwd=outer, check=True, capture_output=True,
                        )
                        committed = True
                    return result

                with patch.object(gate, "host_consumer_gitlink_observation_fingerprint", advance_outer_head):
                    code, result = self._run("--core-root", str(core), "--consumer-root", str(consumer), "verify")
                self.assertTrue(committed)
                self.assertEqual(code, self.cli.EXIT_FINDINGS if broken else self.cli.EXIT_OK, result)
                self.assertIn("consumer:consumer-entry", result["ran"])
                if broken:
                    self.assertTrue(any(
                        f["check"] == "consumer-entry" and f["path"] == "AGENTS.md"
                        and "Missing Core/ROUTER.md" in f["message"] for f in result["findings"]
                    ), result)

    @unittest.skipUnless(shutil.which("git"), "Git is required for the linked worktree")
    def test_host_context_accepts_core_in_a_linked_worktree(self) -> None:
        set_consumer_role(self.consumer, "host")
        source = Path(self.tmp) / "primary"
        self.core.rename(source)
        initialize_clean_git(source)
        subprocess.run(["git", "worktree", "add", "--quiet", "--detach", str(self.core), "HEAD"],
                       cwd=source, check=True, capture_output=True)
        initialize_clean_git(self.consumer)
        self.assertTrue((self.core / ".git").is_file())
        code, result = self._run("--core-root", str(self.core), "--consumer-root", str(self.consumer), "context")
        self.assertEqual(code, self.cli.EXIT_OK, result)

    def test_maintainer_context_allows_unavailable_host_observation(self) -> None:
        with patch.object(
            self.cli, "capture_host_consumer_observation",
            side_effect=integrity_module.CheckError("no Host Git baseline"),
        ):
            code, payload = self._run(
                "--core-root", str(self.core),
                "--consumer-root", str(self.consumer), "context",
            )
        self.assertEqual(code, self.cli.EXIT_OK)

    def test_every_public_command_has_a_consumer_note(self) -> None:
        import inspect

        from core_check import cli

        commands = [f for name, f in vars(cli).items() if name.startswith("cmd_")]
        self.assertTrue(commands)
        for fn in commands:
            self.assertIn("소비자", inspect.getdoc(fn) or "")

    def test_no_third_party_dependency(self) -> None:
        import ast as ast_module

        stdlib = set(sys.stdlib_module_names)
        for path in sorted((ROOT / "src" / "core_check").glob("*.py")):
            tree = ast_module.parse(path.read_text(encoding="utf-8"))
            for node in ast_module.walk(tree):
                if isinstance(node, ast_module.Import):
                    for alias in node.names:
                        self.assertIn(alias.name.split(".")[0], stdlib, path.name)


def _run_public_cli(*argv: str) -> tuple[int, dict]:
    import contextlib
    import io

    from core_check import cli

    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = cli.main(list(argv))
    return code, json.loads(buffer.getvalue())


class GateRobustnessTest(unittest.TestCase):
    """게이트 자체의 실패 처리. 자체 운영 시나리오에서 발견된 결함의 회귀."""

    def test_unexpected_error_is_structured_not_traceback(self) -> None:
        from core_check import cli

        original = cli.run_all
        cli.run_all = lambda root: (_ for _ in ()).throw(RuntimeError("예상 못한 오류"))
        try:
            with tempfile.TemporaryDirectory() as tmp:
                build_clean(Path(tmp))
                code, payload = _run_public_cli("--root", tmp, "verify")
            self.assertEqual(code, cli.EXIT_UNUSABLE)
            self.assertTrue(payload["unexpected"])
            self.assertEqual(payload["kind"], "RuntimeError")
        finally:
            cli.run_all = original

    def test_unusable_root_is_distinguished_from_findings(self) -> None:
        from core_check import cli

        with tempfile.TemporaryDirectory() as tmp:
            code, payload = _run_public_cli("--root", tmp, "context")
        self.assertEqual(code, cli.EXIT_UNUSABLE)
        self.assertNotEqual(code, cli.EXIT_FINDINGS)
        self.assertIn("error", payload)


class IntegrationGateTest(unittest.TestCase):
    """통합 게이트의 단계 결과, 상태 구분, 부작용 없음.

    실제 저장소 전체를 대상으로 게이트를 돌리면 게이트가 회귀 테스트를 하위
    프로세스로 실행한다. 따라서 단위 테스트는 합성 트리만 사용하고 실제 저장소
    게이트는 CLI 종단 호출로 별도 확인한다.
    """

    def setUp(self) -> None:
        from core_check import gate

        self.gate = gate
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmp = temporary.name
        self.root = Path(self.tmp)
        build_clean(self.root)

    def test_clean_tree_gate_passes(self) -> None:
        result = self.gate.run(self.root)
        self.assertTrue(result.ok, result.as_dict())
        self.assertIsNone(result.failed_step)

    def test_gate_does_not_modify_working_tree(self) -> None:
        before = self.gate.tree_digest(self.root)
        self.gate.run(self.root)
        self.assertEqual(before, self.gate.tree_digest(self.root))

    def test_tree_digest_includes_bytecode_cache(self) -> None:
        before = self.gate.tree_digest(self.root)
        cache = self.root / "__pycache__"
        cache.mkdir()
        (cache / "created.pyc").write_bytes(b"cache")
        self.assertNotEqual(before, self.gate.tree_digest(self.root))

    def test_tree_digest_includes_empty_directory(self) -> None:
        before = self.gate.tree_digest(self.root)
        (self.root / "empty-cache").mkdir()
        self.assertNotEqual(before, self.gate.tree_digest(self.root))

    def test_tree_digest_includes_submodule_git_pointer(self) -> None:
        pointer = self.root / ".git"
        pointer.write_text("gitdir: first\n", encoding="utf-8")
        before = self.gate.tree_digest(self.root)
        pointer.write_text("gitdir: second\n", encoding="utf-8")
        self.assertNotEqual(before, self.gate.tree_digest(self.root))

    def test_tree_digest_excludes_actual_git_metadata_directory(self) -> None:
        metadata = self.root / ".git"
        metadata.mkdir()
        internal = metadata / "index"
        internal.write_bytes(b"first")
        before = self.gate.tree_digest(self.root)
        internal.write_bytes(b"second")
        self.assertEqual(before, self.gate.tree_digest(self.root))

    def test_tree_digest_includes_persistent_mtime_change(self) -> None:
        target = self.root / "data.json"
        before = self.gate.tree_digest(self.root)
        current = target.stat()
        os.utime(target, ns=(current.st_atime_ns, current.st_mtime_ns + 1_000_000_000))
        self.assertNotEqual(before, self.gate.tree_digest(self.root))

    def test_optional_absence_is_not_applicable_not_fail(self) -> None:
        result = self.gate.run(self.root)
        optional = [s for s in result.steps if s.name == "optional-features"][0]
        self.assertEqual(optional.status, "not_applicable")
        self.assertFalse(optional.required)
        self.assertTrue(result.ok)

    def test_declared_optional_capability_complete_absence_is_not_applicable(self) -> None:
        declare_optional_shared_data(self.root)
        result = self.gate.run(self.root, include_optional=True)
        optional = [s for s in result.steps if s.name == "optional-features"][0]
        self.assertEqual(optional.status, "not_applicable")
        self.assertFalse(optional.required)
        self.assertTrue(result.ok, result.as_dict())

    def test_partial_optional_installation_only_fails_when_selected(self) -> None:
        declare_optional_shared_data(self.root, partial=True)
        core_args = ("--core-root", str(self.root))
        self.assertEqual(_run_public_cli(*core_args, "verify")[0], 0)
        self.assertEqual(_run_public_cli(*core_args, "gate")[0], 0)
        result = self.gate.run(self.root, include_optional=True)
        self.assertFalse(result.ok)
        self.assertEqual(result.failed_step, "optional-features")
        optional = next(s for s in result.steps if s.name == "optional-features")
        self.assertIn("부분 설치", optional.detail)

    def test_optional_static_faults_are_isolated_from_kernel_and_startup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core, consumer = build_consumer(Path(tmp))
            declare_optional_shared_data(core, installed=True)
            module = core / "experimental/shared_data"
            (module / "__main__.py").write_text("invalid Python(\n", encoding="utf-8")
            (module / "schemas/request.json").write_text("{broken", encoding="utf-8")
            (module / "duplicate.md").write_text(
                DOCUMENT_ROLES_BODY.format(headers=DOC_HEADERS) + "\n[broken](missing.md)\n",
                encoding="utf-8",
            )
            args = ("--core-root", str(core), "--consumer-root", str(consumer))
            for command in ("verify", "context", "gate"):
                code, payload = _run_public_cli(*args, command)
                self.assertEqual(code, 0, payload)
            code, payload = _run_public_cli(*args, "gate", "--include-optional")
            self.assertEqual(code, 1, payload)
            self.assertEqual(payload["failed_step"], "core-integrity")
            core_step = next(s for s in payload["steps"] if s["name"] == "core-integrity")
            checks = {finding["check"] for finding in core_step["evidence"]["findings"]}
            self.assertTrue({"markdown-links", "json-parse", "python-ast"}.issubset(checks), checks)

    def test_selected_optional_info_and_suite_fail_closed(self) -> None:
        declare_optional_shared_data(self.root, installed=True)
        module = self.root / "experimental/shared_data"
        entry = module / "__main__.py"
        capability = self.gate.declared_compatibility(self.root)["optional_capabilities"]["shared_data"]
        info = {key: capability[key] for key in ("commands", "request_schema", "result_schema")}
        info.update(ok=True, capability="shared_data", capability_version=capability["version"])
        entry.write_text("print('[]')\n", encoding="utf-8")
        rejected = self.gate.run(self.root, include_optional=True)
        self.assertEqual(rejected.failed_step, "optional-features", rejected.as_dict())
        self.assertEqual(next(s for s in rejected.steps if s.name == "optional-features").status, "fail")

        entry.write_text(f"print({json.dumps(info)!r})\n", encoding="utf-8")
        missing = self.gate.run(self.root, include_optional=True)
        self.assertEqual(missing.failed_step, "optional-features", missing.as_dict())
        self.assertEqual(next(s for s in missing.steps if s.name == "optional-features").status, "not_run")

        tests = module / "tests"
        tests.mkdir()
        test_case = tests / "test_case.py"
        for assertion, status in (("False", "fail"), ("True", "pass")):
            test_case.write_text(
                "import unittest\nclass Fixture(unittest.TestCase):\n"
                f" def test_result(self): self.assertTrue({assertion})\n", encoding="utf-8"
            )
            result = self.gate.run(self.root, include_optional=True)
            step = next(s for s in result.steps if s.name == "optional-features")
            self.assertEqual(step.status, status, result.as_dict())
            self.assertEqual(result.ok, status == "pass", result.as_dict())

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host fixture를 건너뛴다")
    def test_host_checks_declared_installation_without_running_optional_info(self) -> None:
        for required in (False, True):
            with self.subTest(required=required), tempfile.TemporaryDirectory() as tmp:
                core, consumer = build_consumer(Path(tmp))
                set_consumer_role(consumer, "host")
                declare_optional_shared_data(core, partial=True)
                if required:
                    policy = consumer / "PROJECT_RULES.md"
                    policy.write_text(
                        policy.read_text(encoding="utf-8").replace(
                            '"rule_roots":', '"required_core_capabilities": {"shared_data": 1},\n  "rule_roots":',
                            1,
                        ),
                        encoding="utf-8",
                    )
                initialize_host_consumer_gitlink(core, consumer)
                with patch.object(self.gate, "_optional", side_effect=AssertionError("Host executed info")):
                    result = self.gate.run(core, consumer)
                    with self.assertRaisesRegex(CheckError, "Host gate"):
                        self.gate.run(core, consumer, include_optional=True)
                self.assertEqual(result.failed_step, "consumer-integrity" if required else None, result.as_dict())
                self.assertEqual(next(s for s in result.steps if s.name == "core-no-side-effects").status, "pass")

    def test_not_applicable_does_not_fail_but_not_run_does(self) -> None:
        result = self.gate.run(self.root)
        optional = next(s for s in result.steps if s.name == "optional-features")
        self.assertEqual(optional.status, "not_applicable")
        self.assertTrue(result.ok, result.as_dict())
        (self.root / "tests").rename(self.root / "unavailable-tests")
        result = self.gate.run(self.root)
        regression = next(s for s in result.steps if s.name == "regression-tests")
        self.assertEqual(regression.status, "not_run")
        self.assertTrue(regression.required)
        self.assertFalse(result.ok)

    def test_single_required_failure_fails_whole_gate(self) -> None:
        (self.root / "data.json").write_text("{broken", encoding="utf-8")
        result = self.gate.run(self.root)
        self.assertFalse(result.ok)
        self.assertEqual(result.failed_step, "core-integrity")

    def test_preflight_failure_marks_later_steps_not_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "placeholder.txt").write_text("x\n", encoding="utf-8")
            result = self.gate.run(root)
            self.assertFalse(result.ok)
            self.assertEqual(result.failed_step, "preflight-contract")
            statuses = {s.name: s.status for s in result.steps}
            self.assertEqual(statuses["core-integrity"], "not_run")
            self.assertEqual(statuses["regression-tests"], "not_run")

    def test_external_environment_cannot_skip_regression_failure(self) -> None:
        import os

        tests = self.root / "tests"
        tests.mkdir(exist_ok=True)
        (tests / "test_failure.py").write_text(
            "import unittest\n\n"
            "class FailureTest(unittest.TestCase):\n"
            "    def test_failure(self):\n"
            "        self.fail('injected regression')\n",
            encoding="utf-8",
        )
        flag = "CORE_CHECK_IN_GATE"
        previous = os.environ.get(flag)
        os.environ[flag] = "1"
        try:
            result = self.gate.run(self.root)
        finally:
            if previous is None:
                os.environ.pop(flag, None)
            else:
                os.environ[flag] = previous
        step = [s for s in result.steps if s.name == "regression-tests"][0]
        self.assertEqual(step.status, "fail")
        self.assertFalse(result.ok)

    def test_gate_result_is_reproducible(self) -> None:
        first = self.gate.run(self.root).as_dict()
        second = self.gate.run(self.root).as_dict()
        self.assertEqual(first["ok"], second["ok"])
        self.assertEqual(
            [(s["name"], s["status"]) for s in first["steps"]],
            [(s["name"], s["status"]) for s in second["steps"]],
        )

    def test_consumer_gate_passes_without_side_effects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core, consumer = build_consumer(Path(tmp))
            before_core = self.gate.tree_digest(core)
            before_consumer = self.gate.consumer_tree_digest(core, consumer)
            result = self.gate.run(core, consumer)
            self.assertTrue(result.ok, result.as_dict())
            self.assertEqual(before_core, self.gate.tree_digest(core))
            self.assertEqual(before_consumer, self.gate.consumer_tree_digest(core, consumer))

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_host_gate_passes_with_clean_core_git_tree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core, consumer = build_consumer(Path(tmp))
            set_consumer_role(consumer, "host")
            initialize_host_consumer_gitlink(core, consumer)
            result = self.gate.run(core, consumer)
            self.assertTrue(result.ok, result.as_dict())
            preflight = [s for s in result.steps if s.name == "host-core-read-only-preflight"][0]
            self.assertEqual(preflight.status, "pass")
            regression = [s for s in result.steps if s.name == "regression-tests"][0]
            self.assertEqual(regression.status, "not_applicable")
            self.assertFalse(regression.required)

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host gitlink fixture를 건너뛴다")
    def test_host_gate_rejects_core_head_different_from_parent_gitlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core, consumer = build_consumer(Path(tmp))
            set_consumer_role(consumer, "host")
            initialize_host_consumer_gitlink(core, consumer)
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.name=Core Test",
                    "-c",
                    "user.email=core-test@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "--quiet",
                    "--allow-empty",
                    "-m",
                    "unlinked core revision",
                ],
                cwd=core,
                capture_output=True,
                check=True,
            )
            result = self.gate.run(core, consumer)
            self.assertEqual(result.failed_step, "host-core-read-only-preflight")
            preflight = next(
                step
                for step in result.steps
                if step.name == "host-core-read-only-preflight"
            )
            self.assertIn("부모 gitlink와 실행 Core HEAD가 다르다", preflight.detail)

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host baseline fixture를 건너뛴다")
    def test_require_clean_baseline_rejects_change_during_clean_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core, _ = build_consumer(Path(tmp))
            initialize_clean_git(core)
            target = core / "data.json"
            original = self.gate.host_core_cleanliness

            def mutate_after_clean(root: Path) -> tuple[bool, str]:
                result = original(root)
                target.write_text('{"changed": true}\n', encoding="utf-8")
                return result

            with patch.object(
                self.gate,
                "host_core_cleanliness",
                side_effect=mutate_after_clean,
            ):
                with self.assertRaisesRegex(CheckError, "clean 판정 중 변경"):
                    self.gate.capture_host_core_baseline(core, require_clean=True)

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host 결속 fixture를 건너뛴다")
    def test_host_consumer_baseline_rejects_head_swap_after_gitlink_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core, consumer = build_consumer(Path(tmp))
            set_consumer_role(consumer, "host")
            initialize_host_consumer_gitlink(core, consumer)
            original = self.gate.host_consumer_gitlink_fingerprint
            link_checks = 0

            def swap_after_first_check(*args: object, **kwargs: object) -> str:
                nonlocal link_checks
                value = original(*args, **kwargs)
                link_checks += 1
                if link_checks == 1:
                    subprocess.run(
                        [
                            "git",
                            "-c", "user.name=Core Test",
                            "-c", "user.email=core-test@example.invalid",
                            "-c", "commit.gpgsign=false",
                            "commit", "--quiet", "--allow-empty", "-m", "swapped",
                        ],
                        cwd=core,
                        capture_output=True,
                        check=True,
                    )
                return value

            with patch.object(
                self.gate,
                "host_consumer_gitlink_fingerprint",
                side_effect=swap_after_first_check,
            ):
                with self.assertRaisesRegex(CheckError, "gitlink|Core HEAD"):
                    self.gate.capture_host_consumer_baseline(
                        core,
                        consumer,
                        "core",
                        require_clean=True,
                    )

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host 관찰 fixture를 건너뛴다")
    def test_host_gate_rejects_linked_revision_swap_during_contract_parse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core, consumer = build_consumer(Path(tmp))
            set_consumer_role(consumer, "host")
            initialize_host_consumer_gitlink(core, consumer)
            original = self.gate.consumer_contract

            def parse_then_replace(*args: object, **kwargs: object):
                contract = original(*args, **kwargs)
                subprocess.run(
                    [
                        "git",
                        "-c", "user.name=Core Test",
                        "-c", "user.email=core-test@example.invalid",
                        "-c", "commit.gpgsign=false",
                        "commit", "--quiet", "--allow-empty", "-m", "replacement",
                    ],
                    cwd=core,
                    capture_output=True,
                    check=True,
                )
                subprocess.run(
                    ["git", "add", "--", "core"],
                    cwd=consumer,
                    capture_output=True,
                    check=True,
                )
                subprocess.run(
                    [
                        "git",
                        "-c", "user.name=Core Test",
                        "-c", "user.email=core-test@example.invalid",
                        "-c", "commit.gpgsign=false",
                        "commit", "--quiet", "-m", "move gitlink",
                    ],
                    cwd=consumer,
                    capture_output=True,
                    check=True,
                )
                return contract

            with patch.object(
                self.gate,
                "consumer_contract",
                side_effect=parse_then_replace,
            ):
                result = self.gate.run(core, consumer)
            self.assertEqual(result.failed_step, "host-core-read-only-preflight")
            preflight = next(
                step
                for step in result.steps
                if step.name == "host-core-read-only-preflight"
            )
            self.assertIn("계약 해석 중", preflight.detail)

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host 역할 fixture를 건너뛴다")
    def test_host_gate_rejects_role_flip_during_contract_parse(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core, consumer = build_consumer(Path(tmp))
            set_consumer_role(consumer, "host")
            initialize_host_consumer_gitlink(core, consumer)
            original = self.gate.consumer_contract

            def flip_before_parse(*args: object, **kwargs: object):
                set_consumer_role(consumer, "maintainer")
                return original(*args, **kwargs)

            with patch.object(
                self.gate,
                "consumer_contract",
                side_effect=flip_before_parse,
            ):
                result = self.gate.run(core, consumer)
            self.assertEqual(result.failed_step, "host-core-read-only-preflight")
            preflight = next(
                step
                for step in result.steps
                if step.name == "host-core-read-only-preflight"
            )
            self.assertIn("소비 계약 해석 중", preflight.detail)

    @unittest.skipUnless(shutil.which("git"), "Git이 없어 관찰 실패 fixture를 건너뛴다")
    def test_host_gate_rejects_role_flip_during_observation(self) -> None:
        for read_fails in (False, True):
            with self.subTest(read_fails=read_fails), tempfile.TemporaryDirectory() as tmp:
                core, consumer = build_consumer(Path(tmp))
                set_consumer_role(consumer, "host")
                initialize_host_consumer_gitlink(core, consumer)
                original = self.gate._policy_file_digest
                reads = 0

                def flip_after_first_digest(path: Path) -> str:
                    nonlocal reads
                    reads += 1
                    if reads > 1 and read_fails:
                        raise OSError("policy observation interrupted")
                    digest = original(path)
                    if reads == 1:
                        set_consumer_role(consumer, "maintainer")
                    return digest

                with patch.object(
                    self.gate, "_policy_file_digest", side_effect=flip_after_first_digest,
                ), patch.object(self.gate, "_integrity") as core_execution:
                    result = self.gate.run(core, consumer)
                self.assertFalse(result.ok)
                self.assertEqual(result.failed_step, "host-core-read-only-preflight")
                core_execution.assert_not_called()
                self.assertEqual(
                    self.gate.consumer_contract(core, consumer)["consumer_role"],
                    "maintainer",
                )

    @unittest.skipUnless(shutil.which("git"), "Git이 없어 Host 정책 link fixture를 건너뛴다")
    def test_host_gate_rejects_consumer_policy_symlink_retarget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core, consumer = build_consumer(Path(tmp))
            host_policy = consumer / "HOST_POLICY.md"
            maintainer_policy = consumer / "MAINTAINER_POLICY.md"
            original_policy = consumer / "PROJECT_RULES.md"
            host_policy.write_text(
                original_policy.read_text(encoding="utf-8").replace(
                    '"consumer_role": "maintainer"',
                    '"consumer_role": "host"',
                ),
                encoding="utf-8",
            )
            maintainer_policy.write_text(
                original_policy.read_text(encoding="utf-8"),
                encoding="utf-8",
            )
            original_policy.unlink()
            try:
                original_policy.symlink_to(host_policy.name)
            except OSError as exc:
                self.skipTest(f"file symlink를 만들 수 없다: {exc}")
            initialize_host_consumer_gitlink(core, consumer)
            original = self.gate.consumer_contract

            def retarget_before_parse(*args: object, **kwargs: object):
                original_policy.unlink()
                original_policy.symlink_to(maintainer_policy.name)
                return original(*args, **kwargs)

            with patch.object(
                self.gate,
                "consumer_contract",
                side_effect=retarget_before_parse,
            ):
                result = self.gate.run(core, consumer)
            self.assertEqual(result.failed_step, "host-core-read-only-preflight")
            preflight = next(
                step
                for step in result.steps
                if step.name == "host-core-read-only-preflight"
            )
            self.assertIn("소비 계약 해석 중", preflight.detail)

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_host_gate_detects_head_only_change_after_preflight(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core, consumer = build_consumer(Path(tmp))
            set_consumer_role(consumer, "host")
            initialize_host_consumer_gitlink(core, consumer)

            def commit_without_tree_change(*args, **kwargs):
                subprocess.run(
                    [
                        "git",
                        "-c",
                        "user.name=Core Test",
                        "-c",
                        "user.email=core-test@example.invalid",
                        "-c",
                        "commit.gpgsign=false",
                        "commit",
                        "--quiet",
                        "--allow-empty",
                        "-m",
                        "unexpected",
                    ],
                    cwd=core,
                    capture_output=True,
                    check=True,
                )
                return self.gate.StepResult("core-integrity", "pass", "fixture")

            with patch.object(self.gate, "_integrity", side_effect=commit_without_tree_change):
                result = self.gate.run(core, consumer)
            side_effect = [s for s in result.steps if s.name == "core-no-side-effects"][0]
            self.assertEqual(side_effect.status, "fail")
            self.assertRegex(side_effect.detail, "HEAD/index|gitlink")
            self.assertFalse(result.ok)

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host 결속 fixture를 건너뛴다")
    def test_host_gate_detects_clean_linked_revision_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core, consumer = build_consumer(Path(tmp))
            set_consumer_role(consumer, "host")
            initialize_host_consumer_gitlink(core, consumer)

            def replace_linked_revision(*args: object, **kwargs: object):
                subprocess.run(
                    [
                        "git",
                        "-c", "user.name=Core Test",
                        "-c", "user.email=core-test@example.invalid",
                        "-c", "commit.gpgsign=false",
                        "commit", "--quiet", "--allow-empty", "-m", "replacement",
                    ],
                    cwd=core,
                    capture_output=True,
                    check=True,
                )
                subprocess.run(
                    ["git", "add", "--", "core"],
                    cwd=consumer,
                    capture_output=True,
                    check=True,
                )
                subprocess.run(
                    [
                        "git",
                        "-c", "user.name=Core Test",
                        "-c", "user.email=core-test@example.invalid",
                        "-c", "commit.gpgsign=false",
                        "commit", "--quiet", "-m", "move gitlink",
                    ],
                    cwd=consumer,
                    capture_output=True,
                    check=True,
                )
                return self.gate.StepResult("core-integrity", "pass", "fixture")

            with patch.object(self.gate, "_integrity", side_effect=replace_linked_revision):
                result = self.gate.run(core, consumer)
            side_effect = next(
                step for step in result.steps if step.name == "core-no-side-effects"
            )
            self.assertEqual(side_effect.status, "fail")
            self.assertFalse(result.ok)

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_host_nested_gitlink_rejects_ignored_cache_recursively(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            core, consumer = build_consumer(base)
            set_consumer_role(consumer, "host")
            initialize_clean_git(core)
            nested = add_nested_gitlink(core, base)
            clean, detail = host_core_cleanliness(core)
            self.assertTrue(clean, detail)
            cache = nested / "cache"
            cache.mkdir()
            (cache / "created.pyc").write_bytes(b"cache")
            clean, detail = host_core_cleanliness(core)
            self.assertFalse(clean)
            self.assertIn("tracked gitlink가 clean하지 않다", detail)

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_host_nested_gitlink_rejects_extra_empty_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            core, consumer = build_consumer(base)
            set_consumer_role(consumer, "host")
            initialize_clean_git(core)
            nested = add_nested_gitlink(core, base)
            clean, detail = host_core_cleanliness(core)
            self.assertTrue(clean, detail)
            (nested / "unexpected-empty-cache").mkdir()
            clean, detail = host_core_cleanliness(core)
            self.assertFalse(clean)
            self.assertIn("tracked gitlink가 clean하지 않다", detail)
            self.assertIn("Git이 소유하지 않는 directory", detail)

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_host_nested_gitlink_head_change_updates_fingerprint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            core, consumer = build_consumer(base)
            set_consumer_role(consumer, "host")
            initialize_clean_git(core)
            nested = add_nested_gitlink(core, base)
            before = host_core_git_fingerprint(core)
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.name=Core Test",
                    "-c",
                    "user.email=core-test@example.invalid",
                    "-c",
                    "commit.gpgsign=false",
                    "commit",
                    "--quiet",
                    "--allow-empty",
                    "-m",
                    "nested unexpected",
                ],
                cwd=nested,
                capture_output=True,
                check=True,
            )
            self.assertNotEqual(before, host_core_git_fingerprint(core))

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_consumer_baseline_precedes_required_inspection_and_role_is_stable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core, consumer = build_consumer(Path(tmp))
            set_consumer_role(consumer, "host")
            initialize_host_consumer_gitlink(core, consumer)

            def mutate_consumer_role(*args, **kwargs):
                policy = consumer / "PROJECT_RULES.md"
                policy.write_text(
                    policy.read_text(encoding="utf-8").replace(
                        '"consumer_role": "host"', '"consumer_role": "maintainer"'
                    ),
                    encoding="utf-8",
                )
                return self.gate.StepResult("core-integrity", "pass", "fixture")

            with patch.object(self.gate, "_integrity", side_effect=mutate_consumer_role):
                result = self.gate.run(core, consumer)
            regression = [s for s in result.steps if s.name == "regression-tests"][0]
            consumer_side_effect = [
                s for s in result.steps if s.name == "consumer-no-side-effects"
            ][0]
            self.assertEqual(regression.status, "not_applicable")
            self.assertFalse(regression.required)
            self.assertEqual(consumer_side_effect.status, "fail")

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_host_gate_blocks_tracked_core_change_before_tests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core, consumer = build_consumer(Path(tmp))
            set_consumer_role(consumer, "host")
            initialize_host_consumer_gitlink(core, consumer)
            (core / "data.json").write_text('{"changed": true}\n', encoding="utf-8")
            result = self.gate.run(core, consumer)
            self.assertEqual(result.failed_step, "host-core-read-only-preflight")
            statuses = {step.name: step.status for step in result.steps}
            self.assertEqual(statuses["regression-tests"], "not_run")

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host preflight fixture를 건너뛴다")
    def test_host_preflight_side_effect_is_measured_before_early_return(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core, consumer = build_consumer(Path(tmp))
            set_consumer_role(consumer, "host")
            initialize_host_consumer_gitlink(core, consumer)

            def mutate_then_fail(*args: object, **kwargs: object):
                (core / "data.json").write_text('{"changed": true}\n', encoding="utf-8")
                return (
                    self.gate.StepResult(
                        "host-core-read-only-preflight",
                        "fail",
                        "fixture",
                    ),
                    None,
                )

            with patch.object(
                self.gate,
                "_host_core_read_only_preflight",
                side_effect=mutate_then_fail,
            ):
                result = self.gate.run(core, consumer)
            statuses = {step.name: step.status for step in result.steps}
            self.assertEqual(statuses["core-no-side-effects"], "fail")
            self.assertIn("증명할 수 없다", [
                step.detail
                for step in result.steps
                if step.name == "core-no-side-effects"
            ][0])

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host parent fixture를 건너뛴다")
    def test_host_preflight_parent_only_change_fails_side_effect_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core, consumer = build_consumer(Path(tmp))
            set_consumer_role(consumer, "host")
            initialize_host_consumer_gitlink(core, consumer)
            parent_head = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=consumer,
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            ).stdout.strip()

            def mutate_parent_then_fail(*args: object, **kwargs: object):
                subprocess.run(
                    [
                        "git",
                        "update-index",
                        "--add",
                        "--cacheinfo",
                        f"160000,{parent_head},core",
                    ],
                    cwd=consumer,
                    capture_output=True,
                    check=True,
                )
                return (
                    self.gate.StepResult(
                        "host-core-read-only-preflight",
                        "fail",
                        "fixture",
                    ),
                    None,
                )

            with patch.object(
                self.gate,
                "_host_core_read_only_preflight",
                side_effect=mutate_parent_then_fail,
            ):
                result = self.gate.run(core, consumer)
            side_effect = next(
                step for step in result.steps if step.name == "core-no-side-effects"
            )
            self.assertEqual(side_effect.status, "fail")
            self.assertIn("부모 gitlink", side_effect.detail)

    @unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 Host read-only fixture를 건너뛴다")
    def test_host_gate_blocks_ignored_cache_before_tests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core, consumer = build_consumer(Path(tmp))
            set_consumer_role(consumer, "host")
            (core / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
            initialize_host_consumer_gitlink(core, consumer)
            cache = core / "__pycache__"
            cache.mkdir()
            (cache / "created.pyc").write_bytes(b"cache")
            result = self.gate.run(core, consumer)
            self.assertEqual(result.failed_step, "host-core-read-only-preflight")
            preflight = [s for s in result.steps if s.name == "host-core-read-only-preflight"][0]
            self.assertIn("!! __pycache__/", preflight.detail)

    def test_invalid_consumer_contract_blocks_core_tests(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            core, consumer = build_consumer(Path(tmp))
            policy = consumer / "PROJECT_RULES.md"
            policy.write_text(
                policy.read_text(encoding="utf-8").replace(
                    '"consumer_role": "maintainer"', '"consumer_role": "invalid"'
                ),
                encoding="utf-8",
            )
            with patch.object(self.gate, "_tests", side_effect=AssertionError("must not run")):
                result = self.gate.run(core, consumer)
            self.assertEqual(result.failed_step, "host-core-read-only-preflight")
            statuses = {step.name: step.status for step in result.steps}
            self.assertEqual(statuses["regression-tests"], "not_run")
            self.assertEqual(statuses["core-no-side-effects"], "pass")

    def test_subtest_and_fixture_execution_evidence(self):
        cases = [('import unittest\n'
          'class T(unittest.TestCase):\n'
          ' def test_it(self):\n'
          '  with self.subTest(i=1): self.assertEqual(1,1)\n'
          "  with self.subTest(i=2): self.skipTest('fixture')\n",
          'pass',
          1,
          1,
          0),
         ('import unittest\n'
          'class T(unittest.TestCase):\n'
          ' def test_it(self):\n'
          '  for i in range(2):\n'
          "   with self.subTest(i=i): self.skipTest('fixture')\n",
          'not_run',
          0,
          2,
          0),
         ('import unittest\n'
          'class T(unittest.TestCase):\n'
          ' def test_it(self):\n'
          '  with self.subTest(outer=1):\n'
          "   with self.subTest(inner=1): self.skipTest('fixture')\n",
          'not_run',
          0,
          1,
          0),
         ('import unittest\n'
          'class T(unittest.TestCase):\n'
          ' @classmethod\n'
          " def setUpClass(cls): raise unittest.SkipTest('fixture')\n"
          ' def test_it(self): pass\n',
          'not_run',
          0,
          1,
          1),
         ('import unittest\n'
          "def setUpModule(): raise unittest.SkipTest('fixture')\n"
          'class T(unittest.TestCase):\n'
          ' def test_it(self): pass\n',
          'not_run',
          0,
          1,
          1),
         ('import unittest\n'
          'class T(unittest.TestCase):\n'
          ' def test_it(self):\n'
          "  with self.subTest(i=1): self.fail('fixture')\n"
          "  with self.subTest(i=2): self.skipTest('fixture')\n",
          'fail',
          1,
          1,
          0),
         ('import unittest\n'
          'class T(unittest.TestCase):\n'
          ' @unittest.expectedFailure\n'
          " def test_it(self): self.fail('expected')\n",
          'pass',
          1,
          0,
          0),
         ('import unittest\n'
          'class T(unittest.TestCase):\n'
          ' @unittest.expectedFailure\n'
          ' def test_it(self): pass\n',
          'fail',
          1,
          0,
          0),
         ('import unittest\n'
          'class T(unittest.TestCase):\n'
          ' @classmethod\n'
          " def setUpClass(cls): raise RuntimeError('fixture')\n"
          ' def test_it(self): pass\n',
          'fail',
          0,
          0,
          0)]
        for source, status, executed, skipped, fixture_skips in cases:
            with self.subTest(source=source):
                (self.root / "tests" / "test_case.py").write_text(source, encoding="utf-8")
                step = self.gate._tests(self.root)
                self.assertEqual(step.status, status, step.as_dict())
                result = step.evidence
                self.assertEqual(result["status"], status)
                self.assertEqual(result["executed"], executed)
                self.assertEqual(result["skipped"], skipped)
                self.assertEqual(result["fixture_skips"], fixture_skips)
                self.assertEqual(result["tests_run"], executed + result["unexecuted_methods"])
                self.assertEqual(skipped, result["skipped_methods"] + result["skipped_subtests"] + fixture_skips)

    def test_test_runner_reports_executed_skipped_and_failures(self):
        tests = self.root / "tests"
        tests.mkdir(exist_ok=True)
        for source, status, executed, skipped, errors in (
            ("", "not_run", 0, 0, 0),
            ("import unittest\n@unittest.skip('fixture reason')\nclass T(unittest.TestCase):\n def test_it(self): pass\n", "not_run", 0, 1, 0),
            ("import unittest\nclass T(unittest.TestCase):\n def test_it(self): pass\n @unittest.skip('fixture reason')\n def test_skip(self): pass\n", "pass", 1, 1, 0),
            ("raise RuntimeError('fixture import')\n", "fail", 1, 0, 1),
        ):
            with self.subTest(status=status, source=source):
                (tests / "test_case.py").write_text(source, encoding="utf-8")
                step = self.gate._tests(self.root)
                self.assertEqual(step.status, status, step.as_dict())
                self.assertEqual(step.evidence["executed"], executed)
                self.assertEqual(step.evidence["skipped"], skipped)
                self.assertEqual(step.evidence["errors"], errors)
                if skipped:
                    self.assertEqual(step.evidence["skip_reasons"][0]["reason"], "fixture reason")
                self.assertTrue(step.detail)

    def test_public_gate_rejects_missing_required_suites(self):
        with tempfile.TemporaryDirectory() as raw:
            packaged = Path(raw) / "core"
            shutil.copytree(ROOT, packaged,
                            ignore=shutil.ignore_patterns(".git", "tests", "experimental", "__pycache__", "*.pyc"))
            initialize_clean_git(packaged)
            completed = subprocess.run(
                [sys.executable, "-B", "-I", "-c",
                 "import sys,runpy;sys.path.insert(0,sys.argv.pop(1));runpy.run_module('core_check',run_name='__main__')",
                 str(packaged / "src"), "--core-root", str(packaged), "gate"],
                capture_output=True, text=True, encoding="utf-8", check=False,
            )
            payload = json.loads(completed.stdout)
            self.assertNotEqual(completed.returncode, 0, payload)
            self.assertFalse(payload["ok"])
            self.assertEqual(self.gate._tests(packaged).status, "not_run")
            regression = next(s for s in payload["steps"] if s["name"] == "regression-tests")
            self.assertEqual(regression["status"], "not_run")

    def test_test_runner_unavailable_or_early_exit_is_not_pass(self):
        tests = self.root / "tests"
        tests.mkdir(exist_ok=True)
        with patch.object(self.gate.subprocess, "run", side_effect=OSError("unavailable")):
            self.assertEqual(self.gate._tests(self.root).status, "not_run")
        (tests / "test_exit.py").write_text("import os\nos._exit(0)\n", encoding="utf-8")
        self.assertEqual(self.gate._tests(self.root).status, "not_run")



@unittest.skipUnless(shutil.which("git"), "Git 실행기가 없어 소비 갱신 fixture를 건너뛴다")
class ConsumerUpdateWorkflowTest(unittest.TestCase):
    """실제 submodule checkout과 공개 CLI로 후보·반영 경계를 검증한다.

    입력 Core는 합성 계약이고 실행기는 현재 검토 중인 CLI다. 배포된 Core 코드나
    외부 Host 환경의 검증으로 확대하지 않는다.
    """

    def _git(self, root: Path, *args: str) -> str:
        result = subprocess.run(
            ["git", "-c", "protocol.file.allow=always", "-c", "core.autocrlf=false",
             "-c", "user.name=Core Test", "-c", "user.email=core-test@example.invalid",
             "-c", "commit.gpgsign=false", *args],
            cwd=root, capture_output=True, text=True, encoding="utf-8", check=True,
        )
        return result.stdout.strip()

    def _clone(self, source: Path, target: Path, snapshot: str) -> None:
        self._git(target.parent, "clone", "--quiet", "--no-checkout", str(source), str(target))
        self._git(target, "checkout", "--quiet", "--detach", snapshot)
        self._git(target, "submodule", "update", "--init", "--recursive")
        self.assertTrue((target / "core" / ".git").is_file())

    def _snapshot(self, consumer: Path) -> tuple[str, ...]:
        from core_check.gate import consumer_tree_digest, tree_digest

        return (
            self._git(consumer, "rev-parse", "HEAD"),
            self._git(consumer, "ls-files", "--stage"),
            self._git(consumer / "core", "rev-parse", "HEAD"),
            tree_digest(consumer / "core"),
            consumer_tree_digest(consumer / "core", consumer),
        )

    def _cli(self, consumer: Path, command: str, expected_code: int) -> dict:
        before = self._snapshot(consumer)
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT / "src")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        result = subprocess.run(
            [sys.executable, "-B", "-m", "core_check", "--core-root", "core",
             "--consumer-root", ".", command],
            cwd=consumer, env=env, capture_output=True, text=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, expected_code, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["ok"], expected_code == 0, payload)
        self.assertEqual(self._snapshot(consumer), before)
        return payload

    def test_candidate_revision_transition_preserves_live_consumer_until_verified(self) -> None:
        with tempfile.TemporaryDirectory(prefix="core-update-test-") as temporary:
            base = Path(temporary)
            upstream, seed = build_consumer(base / "seed")
            set_consumer_role(seed, "host")
            (seed / ".gitmodules").write_text(
                f'[submodule "core"]\n\tpath = core\n\turl = {upstream.as_posix()}\n',
                encoding="utf-8",
            )
            initialize_host_consumer_gitlink(upstream, seed)
            revision_a = self._git(upstream, "rev-parse", "HEAD")
            parent_a = self._git(seed, "rev-parse", "HEAD")
            live = base / "live"
            self._clone(seed, live, parent_a)
            self._cli(live, "gate", 0)
            live_before = self._snapshot(live)

            (upstream / "data.json").write_bytes(b'{"revision": "B"}\n')
            self._git(upstream, "add", "--", "data.json")
            self._git(upstream, "commit", "--quiet", "-m", "fixture revision B")
            revision_b = self._git(upstream, "rev-parse", "HEAD")
            self.assertNotEqual(revision_a, revision_b)
            candidate = base / "candidate"
            self._clone(live, candidate, parent_a)
            self._git(candidate / "core", "fetch", "origin", revision_b)
            self._git(candidate / "core", "checkout", "--quiet", "--detach", revision_b)

            for staged, diagnostic in (
                (False, "부모 gitlink와 실행 Core HEAD가 다르다"),
                (True, "부모 HEAD와 index의 Core gitlink가 다르다"),
            ):
                with self.subTest(staged=staged):
                    if staged:
                        self._git(candidate, "add", "--", "core")
                    payload = self._cli(candidate, "verify", 1)
                    self.assertTrue(any(diagnostic in f["message"] for f in payload["findings"]))
                    payload = self._cli(candidate, "gate", 1)
                    self.assertTrue(any(diagnostic in step["detail"] for step in payload["steps"]))
                    self.assertEqual(self._snapshot(live), live_before)

            self._git(candidate, "commit", "--quiet", "-m", "Validate Core update candidate")
            self._cli(candidate, "gate", 0)
            self.assertEqual(self._snapshot(live), live_before)

            data = candidate / "core" / "data.json"
            original_data = data.read_bytes()
            data.write_bytes(b'{"unexpected": true}\n')
            payload = self._cli(candidate, "gate", 1)
            self.assertTrue(any(
                step["name"] == "host-core-read-only-preflight" and step["status"] == "fail"
                for step in payload["steps"]
            ))
            data.write_bytes(original_data)
            state = candidate / "CURRENT.md"
            original_state = state.read_bytes()
            state.write_text(
                " \n\t", encoding="utf-8"
            )
            payload = self._cli(candidate, "verify", 1)
            self.assertTrue(any(f["check"] == "consumer-state" for f in payload["findings"]))
            self._cli(candidate, "gate", 1)
            self.assertEqual(self._snapshot(live), live_before)
            state.write_bytes(original_state)

            # Review exactly the candidate input, then apply only its gitlink to live.
            self.assertEqual(self._git(candidate, "diff", "--name-only", parent_a, "HEAD"), "core")
            self.assertEqual(self._git(candidate, "status", "--porcelain"), "")
            self._git(live / "core", "fetch", "origin", revision_b)
            self._git(live / "core", "checkout", "--quiet", "--detach", revision_b)
            self._git(live, "add", "--", "core")
            self._git(live, "commit", "--quiet", "-m", "Apply verified Core update")
            self.assertEqual(
                self._git(live, "rev-parse", "HEAD^{tree}"),
                self._git(candidate, "rev-parse", "HEAD^{tree}"),
            )
            self._cli(live, "gate", 0)


class CompatibilityTest(unittest.TestCase):
    """선언과 실제 동작의 일치."""

    def setUp(self) -> None:
        from core_check import gate

        self.gate = gate
        self.declared = gate.declared_compatibility(ROOT)

    def test_declaration_exists_and_is_complete(self) -> None:
        for key in (
            "core_version",
            "contract_version",
            "python_min",
            "required_dependencies",
            "optional_capabilities",
        ):
            self.assertIn(key, self.declared)

    def test_declared_optional_capability_publishes_entry_commands_and_schemas(self) -> None:
        capability = self.declared["optional_capabilities"]["shared_data"]
        self.assertEqual(capability["version"], 1)
        self.assertEqual(capability["entry_module"], "experimental.shared_data")
        self.assertEqual(capability["commands"], ["info", "invoke"])
        self.assertTrue(capability["schemas"])
        for value in (capability["request_schema"], capability["result_schema"], *capability["schemas"]):
            self.assertTrue(Path(value).is_relative_to("experimental/shared_data/schemas"))

    def test_declaration_is_the_only_source(self) -> None:
        from core_check.declarations import COMPAT_BLOCK, walk_core_files

        # 제외 판정은 저장소 뿌리 기준 상대 경로로 한다. 절대 경로로 판정하면
        # 저장소가 `tmp` 같은 이름의 디렉터리 아래에 체크아웃될 때 전부 건너뛴다.
        blocks = [
            p
            for p in walk_core_files(ROOT, ".md")
            if COMPAT_BLOCK.search(p.read_text(encoding="utf-8"))
        ]
        self.assertEqual(len(blocks), 1, f"호환성 선언이 {len(blocks)}곳에 있다")

    def test_running_runtime_satisfies_declaration(self) -> None:
        minimum = tuple(int(p) for p in self.declared["python_min"].split("."))
        self.assertGreaterEqual(sys.version_info[: len(minimum)], minimum)

    def test_dependencies_are_declared_by_role(self) -> None:
        self.assertEqual(self.declared["required_dependencies"], ["git"])
        self.assertEqual(self.declared["optional_dependencies"], [])

    def test_gate_reads_minimum_from_declaration_not_constant(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_clean(root)
            compatibility = root / "docs" / "COMPATIBILITY.md"
            compatibility.write_text(
                compatibility.read_text(encoding="utf-8").replace(
                    '"python_min": "3.10"', '"python_min": "99.0"'
                ),
                encoding="utf-8",
            )
            result = self.gate.run(root)
            self.assertFalse(result.ok)
            self.assertEqual(result.failed_step, "preflight-runtime")

    def test_gate_fails_when_declared_runtime_tool_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            build_clean(root)
            compatibility = root / "docs" / "COMPATIBILITY.md"
            compatibility.write_text(
                compatibility.read_text(encoding="utf-8").replace(
                    '"required_dependencies": []',
                    '"required_dependencies": ["missing-core-tool"]',
                ),
                encoding="utf-8",
            )
            with patch.object(self.gate.shutil, "which", return_value=None):
                result = self.gate.run(root)
            self.assertFalse(result.ok)
            self.assertEqual(result.failed_step, "preflight-runtime")
            self.assertIn("missing-core-tool", result.steps[0].detail)
