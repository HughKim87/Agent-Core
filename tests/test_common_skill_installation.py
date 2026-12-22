"""Isolated package deployment and failure tests, never real personal-skill roots."""

from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import shutil
import tempfile
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "skills/install-common-skills/current/scripts/manage_common_skills.py"
INVENTORY = TOOL.with_name("inspect_skill_inventory.py")
API = runpy.run_path(str(TOOL))
plan = API["make_plan"]
apply = API["apply_plan"]
NAME = "review-chat-session"


class ExtensionSkillInstallationTest(unittest.TestCase):
    provider = "extension-fixture"

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="extension-skills-test-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.personal = self.base / "personal"

    def git(self, owner, *args):
        return subprocess.check_output(
            ["git", "-C", str(owner), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
             "-c", "core.autocrlf=false", *args],
            stderr=subprocess.PIPE,
        )

    def commit(self, owner):
        self.git(owner, "add", ".")
        self.git(owner, "commit", "--no-gpg-sign", "--allow-empty", "-m", "test fixture")

    def project(self, label, *, managed=("demo",), native=()):
        owner = self.base / label
        owner.mkdir()
        self.git(owner, "init", "--template=")
        contract = {"contract_version": 2, "consumer_role": "host", "core_path": "linked-core",
                    "protected_paths": []}
        (owner / "PROJECT_RULES.md").write_text(
            "# Fixture\n<!-- agent-core-consumer:v1 -->\n```json\n" + json.dumps(contract)
            + "\n```\n<!-- /agent-core-consumer:v1 -->\n", encoding="utf-8")
        extension = owner / "extension"
        target = owner / ".agents/skills"
        specs = {}
        for name in (*managed, *native):
            entry = f"skills/{name}/current/SKILL.md"
            source = extension / entry
            source.parent.mkdir(parents=True)
            source.write_bytes(f'---\nname: {name}\ndescription: "Fixture"\n---\n{label}\n'.encode())
            specs[name] = {"scope": "project", "version": "1.0.0", "files": {"SKILL.md": entry},
                           "agent_files": {"codex": {}, "claude": {}}}
            if name in native:
                specs[name]["native_agents"] = ["codex"]
                installed = target / name / "SKILL.md"
                installed.parent.mkdir(parents=True)
                installed.write_bytes(source.read_bytes())
        (extension / "skills/INSTALLATION.json").write_text(
            json.dumps({"format_version": 2, "provider": self.provider, "skills": specs}), encoding="utf-8")
        self.commit(owner)
        return extension, target

    def observe(self, *extensions, plugin=None, consumers=()):
        args = ["--core-root", str(ROOT), "--target-root", str(self.personal), "--agent", "codex"]
        for root in extensions:
            args += ["--extension-root", str(root)]
        for root in consumers:
            args += ["--consumer-root", str(root)]
        if plugin is not None:
            args += ["--codex-plugins-stdin"]
        return self.cli(INVENTORY, args, plugin)

    def cli(self, tool, args, payload=None, *, isolated=False):
        flags = ["-I", "-B"] if isolated else ["-B"]
        result = subprocess.run([sys.executable, *flags, str(tool), *args], input=payload,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertTrue(result.stdout, result.stderr.decode("utf-8", errors="replace"))
        return result.returncode, json.loads(result.stdout)

    def plan(self, extension, target, *names, personal=(), agent="codex"):
        return plan(extension, target, agent, list(names) or None, provider=self.provider,
                    personal_roots=personal)[0]

    def apply(self, extension, target, expected, *names, personal=(), agent="codex"):
        return apply(extension, target, agent, expected["plan_id"], list(names) or None,
                     provider=self.provider, personal_roots=personal)

    def test_same_provider_inventory_and_independent_updates(self):
        a, target_a = self.project("a", managed=("demo", "other"))
        b, target_b = self.project("b")
        start = self.plan(a, target_a, "demo")
        with self.assertRaisesRegex(ValueError, "stale plan"):
            self.apply(b, target_b, start, "demo")
        self.assertFalse(target_b.exists())
        self.apply(a, target_a, start, "demo")
        self.assertFalse((target_a / "other").exists())
        self.apply(b, target_b, self.plan(b, target_b, "demo"), "demo")
        for roots in ((a, b), (b, a)):
            code, found = self.observe(*roots)
            self.assertEqual(code, 0)
            rows = {row["owner_root"]: row for row in found["skills"] if row["name"] == "demo"}
            self.assertEqual(set(rows), {str(a.parent), str(b.parent)})
            self.assertTrue(all(row["registration"] == "managed_receipt_match" for row in rows.values()))
        b_before = (target_b / "demo/SKILL.md").read_bytes()
        manifest = a / "skills/INSTALLATION.json"
        specs = json.loads(manifest.read_text())
        specs["skills"]["demo"]["version"] = "1.1.0"
        manifest.write_text(json.dumps(specs))
        first = self.apply(a, target_a, self.plan(a, target_a, "demo"), "demo")
        self.assertEqual(first["results"][0]["result"], "updated")
        self.assertEqual((target_b / "demo/SKILL.md").read_bytes(), b_before)
        a_receipt = (target_a / "demo/.agent-core-install.json").read_bytes()
        manifest_b = b / "skills/INSTALLATION.json"
        specs_b = json.loads(manifest_b.read_text())
        specs_b["skills"]["demo"]["version"] = "1.2.0"
        manifest_b.write_text(json.dumps(specs_b))
        second = self.apply(b, target_b, self.plan(b, target_b, "demo"), "demo")
        self.assertEqual(second["results"][0]["result"], "updated")
        self.assertEqual((target_a / "demo/.agent-core-install.json").read_bytes(), a_receipt)

    def test_plan_binds_manifest_revision_target_and_runtime(self):
        ext, target = self.project("owner")
        old = self.plan(ext, target)
        manifest = ext / "skills/INSTALLATION.json"
        manifest.write_bytes(manifest.read_bytes() + b"\n")
        with self.assertRaisesRegex(ValueError, "stale plan"):
            self.apply(ext, target, old)
        revised = self.plan(ext, target)
        self.commit(ext.parent)
        with self.assertRaisesRegex(ValueError, "stale plan"):
            self.apply(ext, target, revised)
        with self.assertRaisesRegex(ValueError, "owning project's"):
            self.plan(ext, target, agent="claude")
        valid = self.plan(ext, target)
        with self.assertRaisesRegex(ValueError, "stale plan"):
            self.apply(ext, ext.parent / ".claude/skills", valid, agent="claude")
        with self.assertRaisesRegex(ValueError, "owning project's"):
            self.plan(ext, self.personal)
        self.assertFalse(target.exists())
        self.assertFalse(self.personal.exists())

    def test_late_personal_copy_blocks_reviewed_plan_before_any_writes(self):
        ext, target = self.project("owner", managed=("demo", "other"))
        initial = self.plan(ext, target, "demo", "other", personal=(self.personal,))
        manual = self.personal / "demo/SKILL.md"
        manual.parent.mkdir(parents=True)
        manual.write_bytes(b"manual")
        code, found = self.observe(ext)
        self.assertEqual(code, 1)
        self.assertTrue(any(row["name"] == "demo" and row.get("conflict") for row in found["skills"]))
        with self.assertRaisesRegex(ValueError, "stale plan"):
            self.apply(ext, target, initial, "demo", "other", personal=(self.personal,))
        fresh = self.plan(ext, target, "demo", "other", personal=(self.personal,))
        blocked = self.apply(ext, target, fresh, "demo", "other", personal=(self.personal,))
        self.assertEqual(blocked["results"], [{"name": "demo", "result": "conflict"},
                                               {"name": "other", "result": "not_applied"}])
        self.assertFalse(target.exists())
        only_other = self.plan(ext, target, "other", personal=(self.personal,))
        self.apply(ext, target, only_other, "other", personal=(self.personal,))
        self.assertFalse((target / "demo").exists())
        self.assertEqual(manual.read_bytes(), b"manual")

    def test_native_observation_and_noop_application(self):
        ext, target = self.project("owner", managed=(), native=("demo",))
        entry = target / "demo/SKILL.md"
        code, found = self.observe(ext, consumers=(ext.parent,))
        self.assertEqual(code, 0)
        row = next(row for row in found["skills"] if row["name"] == "demo")
        self.assertEqual((row["registration"], row["runtime_selection"]), ("git_direct", "unobserved"))
        fresh = self.plan(ext, target)
        with patch.object(os, "open", side_effect=AssertionError("no lock for native-only apply")):
            self.assertEqual(self.apply(ext, target, fresh)["results"][0]["result"], "native")
        original = entry.read_bytes()
        self.git(ext.parent, "update-index", "--assume-unchanged", str(entry))
        entry.write_bytes(original + b"changed\n")
        self.assertEqual(self.git(ext.parent, "status", "--porcelain"), b"")
        _, found = self.observe(ext)
        self.assertEqual(next(row for row in found["skills"] if row["name"] == "demo")["registration"],
                         "local_difference")
        entry.write_bytes(original)
        self.git(ext.parent, "update-index", "--no-assume-unchanged", str(entry))
        (entry.parent / "local.txt").write_bytes(b"preserve")
        code, found = self.observe(ext)
        self.assertEqual(code, 1)
        self.assertEqual(next(row for row in found["skills"] if row["name"] == "demo")["registration"],
                         "local_difference")
        self.git(ext.parent, "rm", "--cached", str(entry))
        self.git(ext.parent, "commit", "--no-gpg-sign", "-m", "remove registration from index")
        _, found = self.observe(ext)
        self.assertEqual(next(row for row in found["skills"] if row["name"] == "demo")["registration"],
                         "unclassified")

    def test_multiple_managed_rows_reapply_without_writes(self):
        ext, target = self.project("owner", managed=("demo", "other"))
        installed = self.apply(ext, target, self.plan(ext, target))
        self.assertEqual([row["result"] for row in installed["results"]], ["installed", "installed"])
        with patch.object(os, "open", side_effect=AssertionError("no lock for current apply")):
            self.assertEqual([row["result"] for row in self.apply(ext, target, installed["state"])["results"]],
                             ["current", "current"])

    def test_second_row_is_stopped_if_manifest_changes_after_first_install(self):
        ext, target = self.project("owner", managed=("demo", "other"))
        initial = self.plan(ext, target)
        manifest = ext / "skills/INSTALLATION.json"
        deploy = API["deploy"]

        def late_manifest_change(destination, row, payload):
            result = deploy(destination, row, payload)
            manifest.write_bytes(manifest.read_bytes() + b"\n")
            return result

        with patch.dict(apply.__globals__, {"deploy": late_manifest_change}):
            with self.assertRaisesRegex(ValueError, "source or owner inputs changed") as error:
                self.apply(ext, target, initial)
        self.assertEqual(error.exception.results, [{"name": "demo", "result": "installed", "old_package_removed": False}])
        self.assertTrue((target / "demo/.agent-core-install.json").exists())
        self.assertFalse((target / "other").exists())
        self.assertFalse((target / ".agent-core-install.lock").exists())

    def test_reserved_names_and_portable_aliases(self):
        ext, target = self.project("owner", managed=(NAME,))
        plan_with_conflict = self.plan(ext, target)
        self.assertEqual(plan_with_conflict["skills"][0]["action"], "conflict")
        self.assertTrue(self.apply(ext, target, plan_with_conflict)["blocked"])
        self.assertFalse(target.exists())
        manifest = ext / "skills/INSTALLATION.json"
        specs = json.loads(manifest.read_text())
        files = specs["skills"][NAME]["files"]
        files["skill.md"] = files["SKILL.md"]
        manifest.write_text(json.dumps(specs))
        with self.assertRaisesRegex(ValueError, "colliding package destinations"):
            self.plan(ext, target)

    def test_target_cannot_be_in_a_nested_git_worktree(self):
        ext, target = self.project("owner")
        target.parent.mkdir()
        self.git(target.parent, "init", "--template=")
        with self.assertRaisesRegex(ValueError, "another Git worktree"):
            self.plan(ext, target)
        self.assertFalse(target.exists())

    def test_inventory_checks_protected_paths_before_opening_extension_catalog(self):
        ext, target = self.project("owner")
        policy = ext.parent / "PROJECT_RULES.md"
        policy.write_text(policy.read_text().replace('"protected_paths": []', '"protected_paths": ["extension/skills"]'),
                          encoding="utf-8")
        (ext / "skills/INSTALLATION.json").write_text("unreadable JSON")
        code, finding = self.observe(ext)
        self.assertEqual(code, 2)
        self.assertIn("overlaps Core or a protected path", finding["error"])
        self.assertFalse(target.exists())

    def test_protected_extension_siblings_do_not_block_skill_management(self):
        ext, target = self.project("owner")
        policy = ext.parent / "PROJECT_RULES.md"
        policy.write_text(policy.read_text().replace('"protected_paths": []', '"protected_paths": ["extension/inputs"]'),
                          encoding="utf-8")
        protected = ext / "inputs/marker.txt"
        protected.parent.mkdir()
        protected.write_bytes(b"preserve")
        self.commit(ext.parent)
        self.assertEqual(self.observe(ext)[0], 0)
        self.assertEqual(self.apply(ext, target, self.plan(ext, target))["results"][0]["result"], "installed")
        self.assertEqual(protected.read_bytes(), b"preserve")

    def test_git_crlf_checkout_is_clean_without_discarding_payload_bytes(self):
        ext, target = self.project("owner", managed=(), native=("demo",))
        owner = ext.parent
        (owner / ".gitattributes").write_bytes(b"*.md text eol=crlf\n")
        self.commit(owner)
        paths = ("extension/skills/demo/current/SKILL.md", ".agents/skills/demo/SKILL.md")
        for rel in paths:
            (owner / rel).unlink()
        self.git(owner, "checkout", "--", *paths)
        self.assertTrue(all(b"\r\n" in (owner / rel).read_bytes() for rel in paths))
        planned = self.plan(ext, target)
        self.assertFalse(planned["source_modified"])
        self.assertEqual(planned["skills"][0]["action"], "native")

    def test_catalog_and_plugin_snapshot_observe_without_installation(self):
        ext, target = self.project("owner")
        code, listing = self.cli(TOOL, ["--extension-root", str(ext), "--extension-provider", self.provider,
                                        "--agent", "codex", "--catalog", "--skill=demo"], isolated=True)
        self.assertEqual(code, 0)
        self.assertEqual(listing["skills"][0]["command"], "$demo")
        plugin = json.dumps({"installed": [{"pluginId": "fixture@test", "installed": True, "enabled": True}]}).encode()
        code, found = self.observe(ext, plugin=plugin)
        self.assertEqual(code, 0)
        self.assertEqual(found["plugins"]["providers"][0]["origin"], "unclassified")
        self.assertTrue(all(row["runtime_selection"] == "unobserved" for row in found["skills"]))
        self.assertFalse(target.exists())


class CommonSkillInstallationTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="common-skills-test-")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.core = self.base / "core source"
        shutil.copytree(ROOT / "skills", self.core / "skills")
        self.target = self.base / "personal skills"
        # Deployment failure fixtures intentionally isolate one synthetic package.
        self.catalog(lambda data: data["skills"].update({
            name: {"scope": "project"}
            for name, spec in data["skills"].items()
            if name != NAME and spec["scope"] == "common"
        }))
        self.catalog(lambda data: data["skills"][NAME].update(version="1.0.0"))

    def catalog(self, mutate):
        path = self.core / "skills/INSTALLATION.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        mutate(data)
        path.write_bytes(API["encoded"](data))

    def install(self, agent="codex"):
        value, _ = plan(self.core, self.target, agent)
        return apply(self.core, self.target, agent, value["plan_id"])

    def bytes_at(self, root):
        return {path.relative_to(root).as_posix(): path.read_bytes()
                for path in root.rglob("*") if path.is_file()}

    def test_catalog_classification_and_standalone_packages(self):
        from test_skills import entries
        data = json.loads((ROOT / "skills/INSTALLATION.json").read_text(encoding="utf-8"))
        public = {row[0] for row in entries(ROOT)}
        self.assertEqual(set(data["skills"]), public)
        common = {
            NAME,
            "delegate-to-claude",
            "delegate-to-codex",
            "four-agent-cross-validation",
            "handoff-manager",
            "research-manager",
            "review-asset-tracking",
            "setup-agent-core-project",
            "design-work-steps",
            "plan-next-session",
            "follow-conversation-context",
            "respond-to-frustration",
            "video-script-writing",
            "global-instructions-editor",
        }
        self.assertEqual({name for name, spec in data["skills"].items() if spec["scope"] == "common"}, common)
        for name in public - common:
            self.assertEqual(data["skills"][name], {"scope": "project"})
        self.catalog(lambda fixture: fixture.update(data))
        from test_skills import LINK, frontmatter, openai_fields
        for agent in ("codex", "claude"):
            target = self.base / agent
            before = self.bytes_at(self.core)
            value, _ = plan(self.core, target, agent)
            self.assertFalse(target.exists())
            self.assertEqual({row["name"] for row in value["skills"]}, common)
            result = apply(self.core, target, agent, value["plan_id"])
            self.assertFalse(result["blocked"])
            for name in common:
                installed = target / name
                fields, _ = frontmatter((installed / "SKILL.md").read_text(encoding="utf-8"))
                self.assertEqual(fields["name"], name)
                self.assertEqual((installed / "agents/openai.yaml").exists(), agent == "codex")
                if name in {"delegate-to-claude", "delegate-to-codex", "handoff-manager", "setup-agent-core-project", "global-instructions-editor"}:
                    if agent == "claude":
                        self.assertTrue(fields["disable-model-invocation"])
                    else:
                        metadata = openai_fields((installed / "agents/openai.yaml").read_text(encoding="utf-8"))
                        self.assertFalse(metadata["policy"]["allow_implicit_invocation"])
                else:
                    if agent == "claude":
                        self.assertFalse(fields.get("disable-model-invocation", False))
                    else:
                        metadata = openai_fields((installed / "agents/openai.yaml").read_text(encoding="utf-8"))
                        self.assertTrue(metadata["policy"]["allow_implicit_invocation"])
                if name == "research-manager":
                    self.assertEqual(
                        (installed / "references/procedure.md").read_bytes(),
                        (ROOT / "skills/research-manager/current/SKILL.md").read_bytes(),
                    )
                if name == "review-asset-tracking":
                    helper = Path("scripts/inspect_git_paths.py")
                    self.assertEqual(
                        (installed / helper).read_bytes(),
                        (ROOT / "skills" / name / "current" / helper).read_bytes(),
                    )
                if name == "delegate-to-claude":
                    for helper in (Path("scripts/invoke_claude.cmd"), Path("scripts/invoke_claude.ps1")):
                        self.assertEqual(
                            (installed / helper).read_bytes(),
                            (ROOT / "skills" / name / "current" / helper).read_bytes(),
                        )
                for document in installed.rglob("*.md"):
                    for link in LINK.findall(document.read_text(encoding="utf-8")):
                        self.assertFalse(link.startswith(("http:", "https:")))
                        resolved = (document.parent / link).resolve()
                        resolved.relative_to(installed.resolve())
                        self.assertTrue(resolved.is_file())
            self.assertEqual(before, self.bytes_at(self.core))
            unchanged = self.bytes_at(target)
            self.assertTrue(all(row["action"] == "current" for row in plan(self.core, target, agent)[0]["skills"]))
            apply(self.core, target, agent, plan(self.core, target, agent)[0]["plan_id"])
            self.assertEqual(unchanged, self.bytes_at(target))
        shutil.rmtree(self.core)
        for agent in ("codex", "claude"):
            for name in common:
                self.assertTrue((self.base / agent / name / "SKILL.md").is_file())

    def test_each_agent_requires_entrypoint_and_unique_destinations(self):
        data = json.loads((ROOT / "skills/INSTALLATION.json").read_text(encoding="utf-8"))
        for fault in ("missing", "duplicate", "invalid-map"):
            with self.subTest(fault=fault):
                self.catalog(lambda fixture: fixture.update(json.loads(json.dumps(data))))
                if fault == "missing":
                    self.catalog(lambda fixture: fixture["skills"]["handoff-manager"]["agent_files"]["claude"].pop("SKILL.md"))
                elif fault == "duplicate":
                    self.catalog(lambda fixture: fixture["skills"]["handoff-manager"]["agent_files"]["claude"].update({
                        "references/procedure.md": "skills/handoff-manager/current/SKILL.md"}))
                else:
                    self.catalog(lambda fixture: fixture["skills"]["handoff-manager"]["agent_files"].update(claude=[]))
                # An invalid other-agent map also blocks a selected-agent plan.
                with self.assertRaises(ValueError):
                    plan(self.core, self.target, "codex")
                self.assertFalse(self.target.exists())

    def test_authored_entrypoints_and_invocation_metadata(self):
        from test_skills import frontmatter, openai_fields
        for name in (NAME, "install-common-skills", "review-asset-tracking"):
            fields, body = frontmatter((ROOT / f"skills/{name}/current/SKILL.md").read_text(encoding="utf-8"))
            self.assertEqual(set(fields), {"name", "description"})
            self.assertEqual(fields["name"], name)
            self.assertIsInstance(fields["description"], str)
            self.assertTrue(1 <= len(fields["description"]) <= 1024)
            self.assertNotIn("[TODO:", body)
            metadata = openai_fields((ROOT / f"skills/{name}/codex/agents/openai.yaml").read_text(encoding="utf-8"))
            self.assertTrue(metadata["policy"]["allow_implicit_invocation"])
            self.assertIn(f"${name}", metadata["interface"]["default_prompt"])

    def test_repeated_install_is_noop(self):
        self.install()
        before = self.bytes_at(self.target)
        stamps = {str(path): path.stat().st_mtime_ns for path in self.target.rglob("*") if path.is_file()}
        result = self.install()
        self.assertEqual(result["results"], [{"name": NAME, "result": "current"}])
        self.assertEqual(before, self.bytes_at(self.target))
        self.assertEqual(stamps, {str(path): path.stat().st_mtime_ns for path in self.target.rglob("*") if path.is_file()})

    def test_update_removes_stale_managed_files_and_keeps_unrelated_skills(self):
        self.catalog(lambda data: data["skills"][NAME].update(version="0.9.0"))
        old = self.core / f"skills/{NAME}/current/obsolete.txt"
        old.write_bytes(b"old managed content")
        self.catalog(lambda data: data["skills"][NAME]["files"].update({"obsolete.txt": f"skills/{NAME}/current/obsolete.txt"}))
        self.install()
        unrelated = self.target / "handoff-manager"
        unrelated.mkdir()
        (unrelated / "SKILL.md").write_bytes(b"user customized project skill")
        self.catalog(lambda data: data["skills"][NAME].update(version="1.0.0"))
        self.catalog(lambda data: data["skills"][NAME]["files"].pop("obsolete.txt"))
        result = self.install()
        self.assertEqual(result["results"][0]["result"], "updated")
        self.assertTrue(result["results"][0]["old_package_removed"])
        self.assertFalse((self.target / NAME / "obsolete.txt").exists())
        self.assertEqual((unrelated / "SKILL.md").read_bytes(), b"user customized project skill")
        self.assertEqual(sorted(path.name for path in self.target.iterdir()), ["handoff-manager", NAME])

    def test_newer_is_preserved_and_downgrade_not_applied(self):
        self.catalog(lambda data: data["skills"][NAME].update(version="9.0.0"))
        self.install()
        before = self.bytes_at(self.target)
        self.catalog(lambda data: data["skills"][NAME].update(version="1.0.0"))
        result = self.install()
        self.assertEqual(result["results"][0]["result"], "newer")
        self.assertEqual(before, self.bytes_at(self.target))

    def test_user_changes_foreign_receipts_and_extras_are_preserved(self):
        for case in ("edit", "extra", "empty-dir", "foreign", "no-receipt", "same-version-drift"):
            with self.subTest(case=case):
                self.target = self.base / case
                self.install()
                folder = self.target / NAME
                if case == "edit":
                    (folder / "SKILL.md").write_bytes(b"user change")
                elif case == "extra":
                    (folder / "user.txt").write_bytes(b"unique")
                elif case == "empty-dir":
                    (folder / "personal").mkdir()
                elif case == "foreign":
                    receipt = json.loads((folder / API["RECEIPT"]).read_text(encoding="utf-8"))
                    receipt["provider"] = "other"
                    (folder / API["RECEIPT"]).write_bytes(API["encoded"](receipt))
                elif case == "no-receipt":
                    (folder / API["RECEIPT"]).unlink()
                else:
                    source = self.core / f"skills/{NAME}/current/SKILL.md"
                    source.write_bytes(source.read_bytes() + b"\nchanged without version bump\n")
                before = self.bytes_at(self.target)
                result = self.install()
                self.assertTrue(result["blocked"])
                self.assertEqual(result["results"][0]["result"], "conflict")
                self.assertEqual(before, self.bytes_at(self.target))

    def test_unclassified_internal_and_project_entries_are_not_installed(self):
        self.catalog(lambda data: data["skills"].update({"private-helper": {"scope": "internal"}}))
        value, _ = plan(self.core, self.target, "codex")
        self.assertEqual([row["name"] for row in value["skills"]], [NAME])
        self.catalog(lambda data: data["skills"]["private-helper"].pop("scope"))
        with self.assertRaises(ValueError):
            plan(self.core, self.target, "codex")
        self.assertFalse(self.target.exists())

    def test_bad_paths_and_versions_fail_without_writes(self):
        original = (self.core / "skills/INSTALLATION.json").read_bytes()
        for key, value in (("version", "1.0"), ("version", "01.0.0"),
                           ("files", {"SKILL.md": "../outside"}),
                           ("files", {"../escape": f"skills/{NAME}/current/SKILL.md", "SKILL.md": f"skills/{NAME}/current/SKILL.md"}),
                           ("files", {"SKILL.md": "skills/session-close/current/SKILL.md"})):
            with self.subTest(value=value):
                (self.core / "skills/INSTALLATION.json").write_bytes(original)
                self.catalog(lambda data: data["skills"][NAME].update({key: value}))
                with self.assertRaises(ValueError):
                    plan(self.core, self.target, "codex")
                self.assertFalse(self.target.exists())
        with self.assertRaises(ValueError):
            plan(self.core, self.core / "personal", "codex")

    def test_plan_change_and_busy_lock_do_not_modify_installed_files(self):
        value, _ = plan(self.core, self.target, "codex")
        self.catalog(lambda data: data["skills"][NAME].update(version="1.1.0"))
        with self.assertRaisesRegex(ValueError, "stale plan"):
            apply(self.core, self.target, "codex", value["plan_id"])
        self.assertFalse(self.target.exists())
        self.install()
        value, _ = plan(self.core, self.target, "codex")
        lock = self.target / ".agent-core-install.lock"
        lock.write_bytes(b"other invocation")
        before = self.bytes_at(self.target)
        with self.assertRaises(FileExistsError):
            apply(self.core, self.target, "codex", value["plan_id"])
        self.assertEqual(before, self.bytes_at(self.target))

    def test_installation_failure_restores_previous_package(self):
        self.install()
        before = self.bytes_at(self.target)
        self.catalog(lambda data: data["skills"][NAME].update(version="1.1.0"))
        value, _ = plan(self.core, self.target, "codex")
        rename = Path.rename
        def fail_stage(path, destination):
            if path.name.startswith(".agent-core-") and not path.name.endswith("-previous"):
                raise OSError("injected new package activation failure")
            return rename(path, destination)
        with patch.object(Path, "rename", fail_stage):
            with self.assertRaisesRegex(OSError, "activation failure"):
                apply(self.core, self.target, "codex", value["plan_id"])
        self.assertEqual(before, self.bytes_at(self.target))
        self.assertEqual([path.name for path in self.target.iterdir()], [NAME])

    def test_post_activation_failure_restores_previous_verified_package(self):
        self.install()
        before = self.bytes_at(self.target)
        self.catalog(lambda data: data["skills"][NAME].update(version="1.1.0"))
        value, _ = plan(self.core, self.target, "codex")
        namespace = apply.__globals__
        original = namespace["package_snapshot"]
        injected = False
        def fail_once(path, expected):
            nonlocal injected
            if path == self.target / NAME and json.loads((path / API["RECEIPT"]).read_text(encoding="utf-8"))["version"] == "1.1.0" and not injected:
                injected = True
                raise OSError("injected post-activation verification failure")
            return original(path, expected)
        with patch.dict(namespace, {"package_snapshot": fail_once}):
            with self.assertRaises(API["DeploymentFailure"]) as caught:
                apply(self.core, self.target, "codex", value["plan_id"])
        self.assertEqual(caught.exception.recovery["rollback_result"], "restored")
        self.assertEqual(before, self.bytes_at(self.target))

    def test_partial_write_and_old_cleanup_errors_report_recovery_and_block_retry(self):
        for case in ("partial-write", "old-cleanup"):
            with self.subTest(case=case):
                self.target = self.base / case
                self.install()
                old_content = (self.target / NAME / "SKILL.md").read_bytes()
                self.catalog(lambda data: data["skills"][NAME].update(version="1.1.0" if case == "partial-write" else "1.2.0"))
                value, _ = plan(self.core, self.target, "codex")
                if case == "partial-write":
                    write = Path.write_bytes
                    def fail_write(path, data):
                        if path.name == "SKILL.md" and path.parent.name.startswith(".agent-core-"):
                            write(path, data[:10])
                            raise OSError("injected disk full")
                        return write(path, data)
                    context = patch.object(Path, "write_bytes", fail_write)
                else:
                    remove = shutil.rmtree
                    def fail_cleanup(path, *args, **kwargs):
                        if Path(path).name.endswith("-previous"):
                            raise OSError("injected old cleanup failure")
                        return remove(path, *args, **kwargs)
                    context = patch.object(shutil, "rmtree", fail_cleanup)
                with context:
                    with self.assertRaises(API["DeploymentFailure"]) as caught:
                        apply(self.core, self.target, "codex", value["plan_id"])
                recovery = caught.exception.recovery
                self.assertTrue(Path(recovery["recovery_path"]).is_file())
                if case == "partial-write":
                    self.assertEqual((self.target / NAME / "SKILL.md").read_bytes(), old_content)
                    self.assertTrue(Path(recovery["stage_path"]).exists())
                else:
                    self.assertEqual(recovery["active_state"], "new_verified")
                    self.assertTrue(Path(recovery["previous_path"]).exists())
                next_plan, _ = plan(self.core, self.target, "codex")
                self.assertEqual(next_plan["skills"][0]["action"], "conflict")
                self.assertIn("recovery_path", next_plan["skills"][0])

    def test_cli_plan_apply_and_errors(self):
        command = [sys.executable, "-B", str(TOOL), "--core-root", str(self.core),
                   "--target-root", str(self.target), "--agent", "claude"]
        planned = subprocess.run(command, capture_output=True, check=True, encoding="utf-8")
        value = json.loads(planned.stdout)
        self.assertFalse(self.target.exists())
        applied = subprocess.run(command + ["--apply", "--plan-id", value["plan_id"]],
                                 capture_output=True, check=True, encoding="utf-8")
        self.assertEqual(json.loads(applied.stdout)["results"][0]["result"], "installed")
        stale = subprocess.run(command + ["--apply", "--plan-id", value["plan_id"]],
                               capture_output=True, encoding="utf-8")
        self.assertEqual(stale.returncode, 2)
        self.assertEqual(json.loads(stale.stdout)["status"], "error")

    @unittest.skipUnless(os.name == "nt", "Windows reparse point fixture")
    def test_windows_junction_is_rejected(self):
        outside = self.base / "outside junction target"
        outside.mkdir()
        sentinel = outside / "user.txt"
        sentinel.write_bytes(b"preserve")
        created = subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(self.target), str(outside)],
                                 capture_output=True)
        if created.returncode:
            self.skipTest("OS did not allow creation of junction fixture")
        with self.assertRaises(ValueError):
            plan(self.core, self.target, "codex")
        self.assertEqual(sentinel.read_bytes(), b"preserve")

    def test_linked_paths_are_rejected_without_touching_target(self):
        outside = self.base / "outside"
        outside.mkdir()
        try:
            self.target.symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("OS did not allow creation of this symlink fixture")
        with self.assertRaises(ValueError):
            plan(self.core, self.target, "codex")
        self.assertEqual(list(outside.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
