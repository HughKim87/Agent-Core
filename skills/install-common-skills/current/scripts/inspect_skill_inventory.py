"""Read selected skill catalogs, receipts, and project registrations without changing them."""

import argparse
from collections import Counter
import os
from pathlib import Path
import sys

from manage_common_skills import (AGENT_DIR, EXTENSION_PROVIDER, MANIFEST, NAME, PROVIDER, RECEIPT,
                                  common_names, decode_json, encoded, hashes, inspect_package,
                                  native_registration, overlaps, plain, project_boundaries,
                                  project_clashes, project_target, read_json, read_packages)


def installed_names(root):
    if not root.exists():
        return set()
    return {path.name for path in root.iterdir() if NAME.fullmatch(path.name)}


def managed_registration(target, name, agent, version, payload, provider):
    row = inspect_package(target / name, name, agent, version, payload, provider=provider)
    action = row["action"]
    if action == "install":
        row["registration"] = "missing"
    elif action != "conflict":
        row["registration"] = "managed_receipt_match"
    elif row["reason"] in {"unmanaged, missing or extra package entries", "managed files were modified",
                           "same version has different content"}:
        row["registration"] = "local_difference"
    else:
        try:
            receipt = plain(target / name / RECEIPT)
            row["registration"] = "conflict" if receipt.exists() or "recovery_path" in row else "unclassified"
        except (OSError, ValueError):
            row["registration"] = "conflict"
    return row


def inventory(core, extensions, personal, agent, consumers=()):
    core, personal = plain(core), plain(personal)
    if overlaps(core, personal):
        raise ValueError("personal inventory target overlaps Core")
    core_specs, core_packages, _ = read_packages(core, agent)
    reserved, _ = common_names(core)
    core_entries = {name for name, spec in core_specs.items() if spec["scope"] == "project"}
    sites = {}
    for source in sorted({Path(os.path.abspath(path)) for path in extensions}):
        target = project_target(source, agent)
        data = read_json(plain(source / MANIFEST))
        provider = data.get("provider") if isinstance(data, dict) else None
        if not isinstance(provider, str) or not EXTENSION_PROVIDER.fullmatch(provider):
            raise ValueError("expected an Extension catalog")
        specs, packages, _ = read_packages(source, agent, provider=provider)
        sites[source.parent] = (source, target, provider, specs, packages)
    for owner in sorted({plain(path) for path in consumers} - sites.keys()):
        target = owner / AGENT_DIR[agent] / "skills"
        project_boundaries(owner, target)
        sites[owner] = (None, plain(target), None, {}, {})

    locations = []
    rows = []

    def location(owner, source, provider, target):
        identity = dict(owner_root=str(owner), source_root=str(source), provider=provider,
                        agent=agent, target_root=str(target))
        locations.append(identity)
        return identity

    def add(identity, row, scope, **evidence):
        rows.append({**identity, **row, **evidence, "scope": scope, "runtime_selection": "unobserved"})

    shared = location(core, core, PROVIDER, personal)
    personal_names = installed_names(personal)
    for name, (version, payload) in sorted(core_packages.items()):
        add(shared, managed_registration(personal, name, agent, version, payload, PROVIDER), "common")
    unknown = dict(shared, provider=None, owner_root=None, source_root=None)
    for name in sorted(personal_names - core_packages.keys()):
        add(unknown, dict(name=name, target=str(personal / name), registration="unclassified"), None)

    observed_targets = [personal]
    for owner, (source, target, provider, specs, packages) in sorted(sites.items()):
        if any(overlaps(target, other) for other in observed_targets) or overlaps(target, core):
            raise ValueError("overlapping inventory targets")
        observed_targets.append(target)
        native = location(owner, core, PROVIDER, target)
        extension = location(owner, source, provider, target) if source is not None else None
        clashes = project_clashes(target, reserved) | (reserved & specs.keys())
        project_names = installed_names(target)
        for name in sorted(core_entries | set(specs) | project_names):
            declared = specs.get(name)
            if declared and declared["scope"] == "internal":
                if name in project_names:
                    add(dict(native, provider=None, source_root=None),
                        dict(name=name, target=str(target / name), registration="unclassified"), None)
                continue
            if declared is None and name not in core_entries:
                row = native_registration(owner, target / name, name)
                row["registration"] = "unclassified"
                add(dict(native, provider=None, source_root=None), row, None, conflict=name in clashes)
                continue
            identity = extension if declared else native
            version = declared.get("version") if declared else None
            if name in packages and agent not in declared.get("native_agents", []):
                row = managed_registration(target, name, agent, version, packages[name][1], provider)
            else:
                row = native_registration(owner, target / name, name)
                if name in packages and "files" in row:
                    expected = hashes({key: value for key, value in packages[name][1].items() if key != RECEIPT})
                    row["catalog_payload_match"] = row["files"] == expected
            add(identity, row, "project", desired_version=version,
                conflict=name in clashes or (declared is not None and name in personal_names))
    counts = dict(Counter(row["registration"] for row in rows))
    return dict(agent=agent, target_root=str(personal), locations=locations, skills=rows,
                counts=counts, total=len(rows))


def plugin_inventory(data, builtin, external):
    installed = data.get("installed") if isinstance(data, dict) else None
    if not isinstance(installed, list) or builtin & external:
        raise ValueError("expected installed plugin list and disjoint provider identities")
    rows = []
    seen = set()
    for item in installed:
        key = item.get("pluginId") if isinstance(item, dict) else None
        if (not isinstance(key, str) or key.strip() != key or key.count("@") != 1
                or not all(key.split("@")) or key in seen or item.get("installed") is not True
                or type(item.get("enabled")) is not bool):
            raise ValueError("invalid or duplicate installed plugin")
        seen.add(key)
        origin = "builtin" if key in builtin else "external" if key in external else "unclassified"
        rows.append(dict(plugin_id=key, enabled=item["enabled"], origin=origin))
    return dict(source="codex plugin list --json", providers=rows, absent=sorted((builtin | external) - seen))


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--core-root", type=Path, required=True)
    parser.add_argument("--target-root", type=Path, required=True, help="the personal skill root")
    parser.add_argument("--extension-root", type=Path, action="append", default=[])
    parser.add_argument("--consumer-root", type=Path, action="append", default=[])
    parser.add_argument("--agent", choices=tuple(AGENT_DIR), required=True)
    parser.add_argument("--codex-plugins-stdin", action="store_true")
    parser.add_argument("--builtin-plugin", action="append", default=[])
    parser.add_argument("--external-skill-plugin", action="append", default=[])
    args = parser.parse_args()
    if args.codex_plugins_stdin and args.agent != "codex":
        parser.error("Codex plugin snapshots require --agent codex")
    if not args.codex_plugins_stdin and (args.builtin_plugin or args.external_skill_plugin):
        parser.error("plugin classification requires --codex-plugins-stdin")
    if not all(path.is_absolute() for path in (args.core_root, args.target_root,
                                               *args.extension_root, *args.consumer_root)):
        parser.error("root paths must be absolute")
    try:
        result = inventory(args.core_root, args.extension_root, args.target_root, args.agent, args.consumer_root)
        if args.codex_plugins_stdin:
            result["plugins"] = plugin_inventory(decode_json(sys.stdin.buffer.read()),
                                                 set(args.builtin_plugin), set(args.external_skill_plugin))
    except (OSError, ValueError, TypeError) as exc:
        sys.stdout.buffer.write(encoded({"status": "error", "error": str(exc)}))
        return 2
    sys.stdout.buffer.write(encoded(result))
    return int(any(row["registration"] in {"conflict", "local_difference"} or row.get("conflict")
                   for row in result["skills"]))


if __name__ == "__main__":
    raise SystemExit(main())
