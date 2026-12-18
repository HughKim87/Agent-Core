"""Explicit common-skill deployment helper; no network, Core writes or implicit roots.

Plan by default. Apply requires the exact plan ID and an authorized target root.
Receipts track local ownership, not authenticity or filesystem isolation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile

RECEIPT = ".agent-core-install.json"
PROVIDER = "agent-core"
NAME = re.compile(r"[a-z][a-z0-9-]{0,63}\Z")
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z")
EXTENSION_PROVIDER = re.compile(r"extension-[a-z][a-z0-9-]{0,52}\Z")
RUNTIME_ROOT = Path(__file__).resolve().parents[4]
AGENT_DIR = {"codex": ".agents", "claude": ".claude"}
MANIFEST = "skills/INSTALLATION.json"


class DeploymentFailure(OSError):
    def __init__(self, cause, recovery):
        super().__init__(str(cause))
        self.recovery = recovery


class PlanChanged(ValueError):
    def __init__(self, message, results):
        super().__init__(message)
        self.results = results


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def decode_json(data):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result
    return json.loads(data.decode("utf-8"), object_pairs_hook=unique)


def read_json(path):
    return decode_json(path.read_bytes())


def relative(value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise ValueError("invalid relative path")
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts) or PurePosixPath(value).is_absolute():
        raise ValueError("unsafe relative path")
    return value


def plain(path):
    """Reject links/reparse points in existing ancestors, including Windows junctions."""
    path = Path(os.path.abspath(path))
    for candidate in (path, *path.parents):
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError("symlink/reparse path is not supported")
    return path


def overlaps(first, second):
    return first == second or first in second.parents or second in first.parents


def git(root, *args):
    result = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(root), *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )
    if result.returncode:
        raise ValueError(f"could not verify Git state at {root}: {args[0]}")
    return result.stdout


def git_root(path):
    return plain(Path(os.fsdecode(git(path, "rev-parse", "--show-toplevel").strip())))


def git_revision(root):
    if git_root(root) != root:
        raise ValueError("expected the owning Git worktree root")
    return git(root, "rev-parse", "--verify", "HEAD^{commit}").decode("ascii").strip()


def git_file_hashes(root, revision, paths):
    tracked = git(root, "ls-tree", "-r", "-z", revision, "--", *paths)
    eol = git(root, "ls-files", "--eol", "-z", "--", *paths)
    translated = {
        os.fsdecode(filename)
        for entry in eol.split(b"\0") if entry
        for details, filename in [entry.split(b"\t", 1)]
        if details.split()[:2] == [b"i/lf", b"w/crlf"]
    }
    files = {}
    for item in tracked.split(b"\0"):
        if not item:
            continue
        identity, filename = item.split(b"\t", 1)
        mode, kind, blob = identity.split()
        name = os.fsdecode(filename)
        if kind != b"blob" or mode not in {b"100644", b"100755"}:
            files[name] = ()
            continue
        data = git(root, "cat-file", "blob", blob.decode("ascii"))
        files[name] = (digest(data), digest(data.replace(b"\n", b"\r\n"))) if name in translated else (digest(data),)
    return files


def matches_git(observed, tracked):
    return observed.keys() == tracked.keys() and all(value in tracked[name] for name, value in observed.items())


def project_contract(project):
    policy = plain(project / "PROJECT_RULES.md").read_text(encoding="utf-8-sig")
    contract = re.findall(
        r"<!-- agent-core-consumer:v1 -->\s*```json\s*(.*?)\s*```\s*<!-- /agent-core-consumer:v1 -->",
        policy, re.DOTALL,
    )
    if len(contract) != 1:
        raise ValueError("expected the owning project's consumer contract")
    data = decode_json(contract[0].encode("utf-8"))
    if not isinstance(data, dict) or data.get("consumer_role") not in {"host", "maintainer"}:
        raise ValueError("invalid owning project contract")
    return data


def project_boundaries(project, *paths):
    data = project_contract(project)
    blocked = [project / relative(data.get("core_path")), RUNTIME_ROOT]
    protected = data.get("protected_paths")
    if not isinstance(protected, list):
        raise ValueError("missing protected_paths in owning project contract")
    blocked.extend(project / relative(path) for path in protected)
    if any(overlaps(path, boundary) for path in paths for boundary in blocked):
        raise ValueError("project input or target overlaps Core or a protected path")


def project_target(extension, agent):
    extension = Path(os.path.abspath(extension))
    owner = plain(extension.parent)
    if extension.name != "extension" or owner == plain(Path.home()):
        raise ValueError("expected a project-owned extension root")
    git_revision(owner)
    target = owner / AGENT_DIR[agent] / "skills"
    project_boundaries(owner, extension / "skills", target)
    target = plain(target)
    if git_root(plain(extension)) != owner:
        raise ValueError("extension source belongs to another Git worktree")
    nearest = next(path for path in (target, *target.parents) if path.is_dir())
    if git_root(nearest) != owner:
        raise ValueError("extension target belongs to another Git worktree")
    return target


def read_manifest(root, provider):
    raw = plain(root / MANIFEST).read_bytes()
    data = decode_json(raw)
    if (not isinstance(data, dict) or set(data) != {"format_version", "provider", "skills"}
            or type(data["format_version"]) is not int or data["format_version"] != (1 if provider == PROVIDER else 2)
            or data["provider"] != provider or not isinstance(data["skills"], dict)):
        raise ValueError("invalid installation catalog")
    return data["skills"], digest(raw)


def common_names(root):
    specs, manifest = read_manifest(root, PROVIDER)
    if any(not NAME.fullmatch(name) or not isinstance(spec, dict)
           or spec.get("scope") not in {"common", "project", "internal"}
           for name, spec in specs.items()):
        raise ValueError("invalid Core installation scope")
    return {name for name, spec in specs.items() if spec.get("scope") == "common"}, manifest


def header_values(text, key):
    lines = text.splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        raise ValueError("missing skill front matter")
    return [line.split(":", 1)[1].strip() for line in lines[1:lines.index("---", 1)]
            if line.startswith(key + ":")]


def portable_destination(path):
    parts = path.casefold().split("/")
    if any(part.rstrip(" .") != part or
           re.fullmatch(r"(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\..*)?", part)
           or any(character in '<>"|?*' or ord(character) < 32 for character in part)
           for part in parts):
        raise ValueError("unsafe portable package path")
    return "/".join(parts)


def version(value):
    if not isinstance(value, str) or VERSION.fullmatch(value) is None:
        raise ValueError("expected stable MAJOR.MINOR.PATCH version")
    return tuple(int(item) for item in value.split("."))


def files_at(root):
    plain(root)
    if not root.is_dir():
        raise ValueError("expected package directory")
    files = {}
    directories = set()
    for parent, dirs, names in os.walk(root, followlinks=False):
        for name in dirs + names:
            path = plain(Path(parent) / name)
            info = path.lstat()
            rel = path.relative_to(root).as_posix()
            if stat.S_ISREG(info.st_mode):
                files[rel] = path
            elif stat.S_ISDIR(info.st_mode):
                directories.add(rel)
            else:
                raise ValueError("non-regular package entry")
    return files, directories


def hashes(payload):
    return {key: digest(value) for key, value in sorted(payload.items())}


def package_snapshot(root, expected):
    files, directories = files_at(root)
    allowed_dirs = {parent.as_posix() for key in expected for parent in PurePosixPath(key).parents
                    if parent.as_posix() != "."}
    if set(files) != set(expected) or directories != allowed_dirs:
        raise ValueError("unmanaged, missing or extra package entries")
    actual = {key: digest(path.read_bytes()) for key, path in sorted(files.items())}
    if actual != expected:
        raise ValueError("managed files were modified")
    return digest(encoded(actual))


def read_packages(core, agent, *, provider=PROVIDER, selected=None):
    core = plain(core)
    extension = provider != PROVIDER
    if extension and not EXTENSION_PROVIDER.fullmatch(provider):
        raise ValueError("expected extension-<name> provider")
    specs, manifest = read_manifest(core, provider)
    packages = {}
    for name, spec in specs.items():
        if NAME.fullmatch(name) is None or not isinstance(spec, dict):
            raise ValueError("invalid skill declaration")
        scope = spec.get("scope")
        if scope not in {"common", "project", "internal"}:
            raise ValueError("missing or invalid installation scope")
        if extension and scope == "common":
            raise ValueError("only Core can declare common packages")
        project_package = extension and scope == "project" and "version" in spec
        if scope != "common" and not project_package:
            if set(spec) != {"scope"}:
                raise ValueError("entry must not contain install payload")
            continue
        native_agents = spec.get("native_agents", [])
        fields = set(spec) - ({"native_agents"} if project_package else set())
        if fields != {"scope", "version", "files", "agent_files"}:
            raise ValueError("invalid package entry")
        if (not isinstance(native_agents, list) or any(item not in AGENT_DIR for item in native_agents)
                or len(native_agents) != len(set(native_agents))):
            raise ValueError("invalid native_agents")
        version(spec["version"])
        if (not isinstance(spec["files"], dict)
                or not isinstance(spec["agent_files"], dict)
                or set(spec["agent_files"]) != {"codex", "claude"}):
            raise ValueError("missing common package entrypoint or agent map")
        for native in spec["agent_files"].values():
            if not isinstance(native, dict) or set(native) & set(spec["files"]):
                raise ValueError("duplicate package destinations")
            if "SKILL.md" not in (set(spec["files"]) | set(native)):
                raise ValueError("missing common package entrypoint")
        if selected is not None and name not in selected:
            continue
        extra = spec["agent_files"][agent]
        payload = {}
        portable_names = set()
        portable_parents = {}
        for destination, source in {**spec["files"], **extra}.items():
            relative(destination)
            relative(source)
            if destination == RECEIPT or not source.startswith(f"skills/{name}/"):
                raise ValueError("foreign source owner or reserved destination")
            if extension:
                normalized = portable_destination(destination)
                if normalized == RECEIPT or normalized in portable_names:
                    raise ValueError("colliding package destinations")
                portable_names.add(normalized)
                for parent in PurePosixPath(destination).parents:
                    spelling = parent.as_posix()
                    if portable_parents.setdefault(spelling.casefold(), spelling) != spelling:
                        raise ValueError("colliding package directories")
                portable_destination(source)
            path = plain(core / source)
            path.relative_to(core)
            if not path.is_file():
                raise ValueError("missing package file")
            payload[destination] = path.read_bytes()
        # Explicit map only: never recursively ship source trees or a whole Core.
        for key in payload:
            if any(parent.as_posix() in payload for parent in PurePosixPath(key).parents):
                raise ValueError("file/directory collision")
        if extension:
            for key in portable_names:
                if any(parent.as_posix() in portable_names for parent in PurePosixPath(key).parents):
                    raise ValueError("portable file/directory collision")
            names = header_values(payload["SKILL.md"].decode("utf-8-sig"), "name")
            if names not in ([name], [json.dumps(name)]):
                raise ValueError(f"unexpected project skill name: {name}")
        receipt = {"format_version": 1, "provider": provider, "name": name, "agent": agent,
                   "version": spec["version"], "files": hashes(payload)}
        payload[RECEIPT] = encoded(receipt)
        packages[name] = (spec["version"], payload)
    return specs, packages, manifest


def load_packages(core, agent):
    return read_packages(core, agent)[1]


def inspect_package(path, name, agent, desired_version, payload, *, provider=PROVIDER):
    result = {"name": name, "target": str(path), "desired_version": desired_version,
              "payload_hash": digest(encoded(hashes(payload)))}
    try:
        recovery = path.parent / f".agent-core-{name}.recovery.json"
        if recovery.exists() or recovery.is_symlink():
            return {**result, "action": "conflict", "reason": "previous deployment needs recovery",
                    "recovery_path": str(recovery)}
        plain(path)
        if not path.exists():
            return {**result, "action": "install", "snapshot": None}
        receipt = read_json(plain(path / RECEIPT))
        if (set(receipt) != {"format_version", "provider", "name", "agent", "version", "files"}
                or type(receipt["format_version"]) is not int or receipt["format_version"] != 1
                or receipt["provider"] != provider or receipt["name"] != name or receipt["agent"] != agent
                or not isinstance(receipt["files"], dict) or "SKILL.md" not in receipt["files"]):
            raise ValueError("foreign or invalid receipt")
        for key, value in receipt["files"].items():
            relative(key)
            if key == RECEIPT or not isinstance(value, str) or re.fullmatch(r"[a-f0-9]{64}", value) is None:
                raise ValueError("invalid receipt file map")
        expected = {**receipt["files"], RECEIPT: digest((path / RECEIPT).read_bytes())}
        snapshot = package_snapshot(path, expected)
        installed = version(receipt["version"])
        desired = version(desired_version)
        action = "update" if installed < desired else "newer" if installed > desired else "current"
        if action == "current" and expected != hashes(payload):
            raise ValueError("same version has different content")
        return {**result, "action": action, "installed_version": receipt["version"], "snapshot": snapshot}
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        return {**result, "action": "conflict", "reason": str(exc)}


def project_clashes(target, reserved):
    clashes = set()
    if not target.exists():
        return clashes
    for path in target.iterdir():
        if path.name.startswith("."):
            continue
        if path.name.casefold() in reserved:
            clashes.add(path.name.casefold())
            continue
        try:
            entry = plain(path / "SKILL.md")
            if entry.is_file():
                names = header_values(entry.read_text(encoding="utf-8-sig"), "name")
                clashes.update(name.strip('"').strip("'").casefold() for name in names
                                if name.strip('"').strip("'").casefold() in reserved)
        except (OSError, ValueError):
            # An unreadable local registration cannot be adopted as a managed package.
            continue
    return clashes


def native_registration(owner, path, name):
    row = {"name": name, "target": str(path), "registration": "missing"}
    try:
        entry = plain(path / "SKILL.md")
        if not entry.is_file():
            return row
        revision = git_revision(owner)
        relative_root = path.relative_to(owner).as_posix()
        tracked_files = git_file_hashes(owner, revision, [relative_root])
        files, _ = files_at(path)
        observed = {key: digest(file.read_bytes()) for key, file in sorted(files.items())}
        names = header_values(entry.read_text(encoding="utf-8-sig"), "name")
        dirty = git(owner, "status", "--porcelain=v1", "--untracked-files=all",
                    "--ignored=matching", "--", relative_root)
        if f"{relative_root}/SKILL.md" not in tracked_files:
            registration = "unclassified"
        else:
            expected = {filename.removeprefix(relative_root + "/"): value for filename, value in tracked_files.items()}
            registration = ("git_direct" if not dirty and names in ([name], [json.dumps(name)])
                            and matches_git(observed, expected) else "local_difference")
        return {**row, "registration": registration, "revision": revision,
                "tracked_files": sorted(tracked_files), "files": observed}
    except (OSError, ValueError) as exc:
        return {**row, "registration": "conflict", "reason": str(exc)}


def catalog(root, agent, skills=None, *, provider=PROVIDER):
    if provider != PROVIDER:
        project_target(root, agent)
    root = plain(root)
    specs, packages, _ = read_packages(root, agent, provider=provider, selected=skills)
    public = {name for name, spec in specs.items() if spec["scope"] != "internal"}
    selected = public if skills is None else set(skills)
    if selected - public:
        raise ValueError("select public skill names only")
    rows = []
    for name in sorted(selected):
        spec = specs[name]
        base = f"skills/{name}"
        procedure = f"{base}/current/SKILL.md"
        if not plain(root / procedure).is_file():
            raise ValueError(f"missing procedure for {name}")
        if name in packages:
            destinations = {**spec["files"], **spec["agent_files"][agent]}
            entry = destinations["SKILL.md"]
            payload = packages[name][1]
            native = payload["SKILL.md"].decode("utf-8-sig")
            policy = payload.get("agents/openai.yaml", b"").decode("utf-8-sig")
        else:
            entry = f"{base}/{agent}/SKILL.md.in"
            native = plain(root / entry).read_text(encoding="utf-8-sig")
            metadata = plain(root / base / "codex/agents/openai.yaml")
            policy = metadata.read_text(encoding="utf-8-sig") if agent == "codex" and metadata.is_file() else ""
        descriptions = header_values(native, "description")
        if header_values(native, "name") not in ([name], [json.dumps(name)]) or len(descriptions) != 1:
            raise ValueError(f"invalid entry for {name}")
        description = json.loads(descriptions[0]) if descriptions[0].startswith('"') else descriptions[0]
        if not isinstance(description, str) or not description.strip():
            raise ValueError(f"invalid description for {name}")
        flags = (re.findall(r"^\s*allow_implicit_invocation:\s*(true|false)\s*$", policy, re.M)
                 if agent == "codex" else header_values(native, "disable-model-invocation"))
        if flags not in ([], ["true"], ["false"]):
            raise ValueError(f"invalid invocation policy for {name}")
        implicit = (flags == ["true"] if flags else None) if agent == "codex" else flags != ["true"]
        rows.append(dict(name=name, scope=spec["scope"], version=spec.get("version"),
                         command=("$" if agent == "codex" else "/") + name,
                         implicit_allowed=implicit, description=description, procedure=procedure, entry=entry))
    return dict(provider=provider, agent=agent, skills=rows)


def make_plan(core, target, agent, skills=None, *, provider=PROVIDER, personal_roots=()):
    extension = provider != PROVIDER
    if extension and project_target(core, agent) != Path(os.path.abspath(target)):
        raise ValueError("extension target must be the owning project's native skills directory")
    core, target = plain(core), plain(target)
    if overlaps(core, target) or overlaps(RUNTIME_ROOT, target) or target == Path(target.anchor):
        raise ValueError("target must be a separate personal skill root")
    if personal_roots and not extension:
        raise ValueError("personal lookup roots are for Extension plans only")
    if skills is not None and not extension:
        if (target.name.casefold() == "skills" and target.parent.name.casefold() in {".agents", ".claude", ".codex"}
                and ((target.parent.parent / "PROJECT_RULES.md").is_file() or
                     (target.parent.parent / ".git").exists())):
            raise ValueError("selected common packages require a personal target")
    specs, packages, manifest = read_packages(core, agent, provider=provider, selected=skills)
    if skills is not None and (not skills or set(skills) - packages.keys()):
        raise ValueError("select registered packages only")
    value = {"core_root": str(core), "target_root": str(target), "agent": agent}
    rows = []
    if extension or skills is not None:
        owner = core.parent if extension else core
        revision = git_revision(owner)
        source_hashes = {(core / MANIFEST).relative_to(owner).as_posix(): manifest}
        for name, (_, payload) in packages.items():
            spec = specs[name]
            paths = {**spec["files"], **spec["agent_files"][agent]}
            source_hashes.update({(core / source).relative_to(owner).as_posix(): digest(payload[destination])
                                  for destination, source in paths.items()})
        source_inputs = sorted(source_hashes)
        dirty_source = git(owner, "status", "--porcelain=v1", "--untracked-files=all",
                           "--ignored=matching", "--", *source_inputs)
        value.update(plan_format=2, owner_root=str(owner), source_root=str(core), provider=provider,
                     source_revision=revision, manifest_sha256=manifest,
                     source_modified=bool(dirty_source) or not matches_git(
                         source_hashes, git_file_hashes(owner, revision, source_inputs)),
                     selected=sorted(packages))
    if extension:
        value["extension_root"] = value.pop("core_root")
        reserved, reservation_manifest = common_names(RUNTIME_ROOT)
        roots = sorted({plain(path) for path in personal_roots})
        project_boundaries(owner, *roots)
        if any(overlaps(path, target) or overlaps(path, core) or overlaps(path, owner) for path in roots):
            raise ValueError("personal lookup overlaps project")
        value.update(reserved_names=sorted(reserved), reservation_manifest_sha256=reservation_manifest,
                     personal_roots=[str(path) for path in roots],
                     personal_search="observed" if roots else "unobserved")
        reserved_conflicts = project_clashes(target, reserved) | (reserved & specs.keys())
    for name, (ver, payload) in sorted(packages.items()):
        if extension and agent in specs[name].get("native_agents", []):
            row = native_registration(owner, target / name, name)
            row.update(desired_version=ver, action="native" if row["registration"] == "git_direct" else "conflict")
            if row["action"] == "conflict":
                row.setdefault("reason", "project-native registration needs owner review")
        else:
            row = inspect_package(target / name, name, agent, ver, payload, provider=provider)
        if extension:
            copies = [str(path / name) for path in roots if (path / name).exists() or (path / name).is_symlink()]
            if name in reserved or copies:
                row.update(action="conflict", reason="reserved common name" if name in reserved else "personal skill name collision")
            if copies:
                row["personal_copies"] = copies
        if "plan_format" in value:
            row["payload_files"] = hashes(payload)
        rows.append(row)
    if extension:
        value["reserved_conflicts"] = sorted(reserved_conflicts)
    value["skills"] = rows
    return {**value, "plan_id": digest(encoded(value))}, packages


def remove_exact(root, path, expected):
    """Delete only an invocation-created direct child with revalidated contents."""
    root, path = plain(root), plain(path)
    if path.parent != root or path == root:
        raise ValueError("cleanup escaped target root")
    package_snapshot(path, expected)
    shutil.rmtree(path)


def deploy(target, row, payload):
    name = row["name"]
    dest = target / name
    expected_new = hashes(payload)
    stage = Path(tempfile.mkdtemp(prefix=f".agent-core-{name}-", dir=target))
    old = None
    phase = "prepare"
    previous_expected = None
    try:
        for key, content in payload.items():
            path = stage / key
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        package_snapshot(stage, expected_new)
        if row["action"] == "update":
            old_files, _ = files_at(dest)
            expected_old = {key: digest(path.read_bytes()) for key, path in old_files.items()}
            previous_expected = expected_old
            if digest(encoded(expected_old)) != row["snapshot"]:
                raise ValueError("installed package changed before replacement")
            package_snapshot(dest, expected_old)
            old = stage.with_name(stage.name + "-previous")
            if old.exists():
                raise ValueError("recovery path already exists")
            dest.rename(old)
        elif dest.exists():
            raise ValueError("destination appeared before installation")
        phase = "activate"
        stage.rename(dest)
        package_snapshot(dest, expected_new)
        phase = "cleanup"
        if old is not None:
            remove_exact(target, old, expected_old)
        return {"name": name, "result": "installed" if old is None else "updated",
                "old_package_removed": old is not None}
    except BaseException as cause:
        recovery = {"name": name, "phase": phase, "active_path": str(dest),
                    "stage_path": str(stage), "previous_path": str(old) if old else None,
                    "active_state": "unverified", "rollback_result": "not_attempted",
                    "cleanup_result": "not_attempted"}
        try:
            if old is not None and old.exists() and phase != "cleanup":
                if dest.exists():
                    # Restore only if the new directory still contains exactly our own payload.
                    # Concurrent user changes remain in place with an explicit recovery record.
                    package_snapshot(dest, expected_new)
                    if stage.exists():
                        raise ValueError("stage path occupied during rollback")
                    dest.rename(stage)
                old.rename(dest)
                package_snapshot(dest, previous_expected)
                recovery.update(active_state="previous_verified", rollback_result="restored")
            elif phase == "cleanup":
                package_snapshot(dest, expected_new)
                recovery["active_state"] = "new_verified"
            elif row["action"] == "install" and not dest.exists():
                recovery["active_state"] = "absent"
            elif phase == "prepare" and previous_expected is None and row["action"] == "update":
                recovery["active_state"] = "previous_untouched"
        except (OSError, ValueError) as exc:
            recovery["rollback_result"] = f"blocked: {exc}"
        try:
            if stage.exists():
                # Preserve corrupt/partial files rather than guessing they are safe to remove.
                remove_exact(target, stage, expected_new)
            recovery["cleanup_result"] = "stage_absent"
        except (OSError, ValueError) as exc:
            recovery["cleanup_result"] = f"retained: {exc}"
        residual = stage.exists() or (old is not None and old.exists()) or recovery["active_state"] == "unverified"
        if residual:
            marker = target / f".agent-core-{name}.recovery.json"
            recovery["recovery_path"] = str(marker)
            try:
                with marker.open("xb") as stream:
                    stream.write(encoded(recovery))
            except OSError as exc:
                recovery["record_error"] = str(exc)
        raise DeploymentFailure(cause, recovery) from cause


def apply_plan(core, target, agent, plan_id, skills=None, *, provider=PROVIDER, personal_roots=()):
    bound = provider != PROVIDER or skills is not None

    def replan(completed=None):
        # Keep the positional entry point for the existing format-1 caller.
        if not bound:
            return make_plan(core, target, agent)
        try:
            return make_plan(core, target, agent, skills, provider=provider, personal_roots=personal_roots)
        except (OSError, ValueError, TypeError) as exc:
            if completed:
                raise PlanChanged(str(exc), completed) from exc
            raise

    def result(rows, state):
        return {"results": rows, "state": state,
                "blocked": any(row["action"] == "conflict" for row in state["skills"])}

    def static_state(plan):
        return {key: value for key, value in plan.items() if key not in {"skills", "plan_id"}}

    initial, _ = replan()
    if initial["plan_id"] != plan_id:
        raise ValueError("stale plan; inspect a new plan before applying")
    if provider != PROVIDER and any(row.get("reason") in {"reserved common name", "personal skill name collision"}
                                   for row in initial["skills"]):
        rows = [{"name": row["name"], "result": "conflict" if row["action"] == "conflict" else "not_applied"}
                for row in initial["skills"]]
        return result(rows, initial)
    if bound and not any(row["action"] in {"install", "update"} for row in initial["skills"]):
        return result([{"name": row["name"], "result": row["action"]} for row in initial["skills"]], initial)
    target = plain(target)
    target.mkdir(parents=True, exist_ok=True)
    lock = target / ".agent-core-install.lock"
    descriptor = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        plan, packages = replan()
        if plan["plan_id"] != plan_id:
            raise ValueError("plan changed while acquiring installation lock")
        results = []
        expected = {row["name"]: row for row in plan["skills"]}
        for row in plan["skills"]:
            if row["action"] in {"install", "update"}:
                current, _ = replan(results)
                if bound and static_state(current) != static_state(plan):
                    raise PlanChanged("source or owner inputs changed before deployment", results)
                fresh = next((item for item in current["skills"] if item["name"] == row["name"]), None)
                if fresh != row or (bound and {item["name"]: item for item in current["skills"]} != expected):
                    raise PlanChanged("package inputs changed before deployment", results if bound else None)
                payload = packages[row["name"]][1]
                try:
                    results.append(deploy(target, row, payload))
                except DeploymentFailure as exc:
                    if bound:
                        exc.recovery["previous_results"] = results
                    raise
                if bound:
                    expected[row["name"]] = {**row, "action": "current", "installed_version": row["desired_version"],
                                             "snapshot": digest(encoded(hashes(payload)))}
            else:
                results.append({"name": row["name"], "result": row["action"]})
        final, _ = replan(results)
        if not bound and any(row["action"] in {"install", "update"} for row in final["skills"]):
            raise ValueError("installation did not reach the expected package state")
        if bound and (static_state(final) != static_state(plan)
                      or {row["name"]: row for row in final["skills"]} != expected):
            raise PlanChanged("source or destination changed during deployment", results)
        return result(results, final)
    finally:
        owned = os.fstat(descriptor)
        os.close(descriptor)
        try:
            current = lock.lstat()
            if (current.st_dev, current.st_ino) != (owned.st_dev, owned.st_ino):
                raise ValueError("installation lock was replaced; preserving current lock")
            lock.unlink()
        except FileNotFoundError:
            pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--core-root", type=Path)
    source.add_argument("--extension-root", type=Path)
    parser.add_argument("--extension-provider")
    parser.add_argument("--target-root", type=Path)
    parser.add_argument("--personal-root", type=Path, action="append", default=[])
    parser.add_argument("--agent", required=True, choices=("codex", "claude"))
    parser.add_argument("--skill", action="append", metavar="NAME")
    parser.add_argument("--catalog", action="store_true")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--plan-id")
    args = parser.parse_args()
    root = args.extension_root or args.core_root
    provider = args.extension_provider or PROVIDER
    if args.extension_root is not None and not EXTENSION_PROVIDER.fullmatch(provider):
        parser.error("--extension-root requires --extension-provider extension-<name>")
    if args.extension_root is None and (args.extension_provider is not None or args.personal_root):
        parser.error("Extension options require --extension-root")
    if args.catalog and (args.apply or args.plan_id or args.target_root is not None or args.personal_root):
        parser.error("--catalog cannot be combined with deployment options")
    if not args.catalog and args.target_root is None:
        parser.error("--target-root is required for planning or applying")
    if not all(path.is_absolute() for path in [root, args.target_root, *args.personal_root] if path is not None):
        parser.error("root paths must be absolute")
    try:
        if args.catalog:
            sys.stdout.buffer.write(encoded(catalog(root, args.agent, args.skill, provider=provider)))
            return 0
        if args.apply:
            if not args.plan_id:
                parser.error("--apply requires --plan-id from a reviewed plan")
            result = apply_plan(root, args.target_root, args.agent, args.plan_id, args.skill,
                                provider=provider, personal_roots=args.personal_root)
            status = 1 if result["blocked"] else 0
        else:
            result, _ = make_plan(root, args.target_root, args.agent, args.skill,
                                  provider=provider, personal_roots=args.personal_root)
            status = 0
        print(encoded(result).decode("utf-8"), end="")
        return status
    except (OSError, UnicodeError, ValueError, TypeError) as exc:
        result = {"status": "error", "error": str(exc)}
        if isinstance(exc, DeploymentFailure):
            result["recovery"] = exc.recovery
        if isinstance(exc, PlanChanged) and exc.results is not None:
            result["results"] = exc.results
        print(encoded(result).decode("utf-8"), end="")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
