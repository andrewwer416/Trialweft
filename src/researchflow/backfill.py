"""Preview or install retrospective annotations from a pinned historical audit."""

import argparse
import json
from pathlib import Path

from .hashing import canonical, read_file, read_json, sha
from .historical import SCHEMA, KINDS, build, clean, location, save
from .hub_catalog import Catalog
from .narratives import _require


def audit_summary(pages):
    result = {}
    for level in ("trace", "replay", "verify"):
        rows = pages[level]
        first = rows[0]
        _require(first["offset"] == 0 and rows[-1]["next_offset"] is None
                 and all(x["next_offset"] == y["offset"] for x, y in zip(rows, rows[1:])))
        for field in ("blocker", "warning"):
            _require(sum(len(page[field + "s"]) for page in rows) == first[field + "_count"])
        result[level] = {k: first[k] for k in ("blocker_count", "warning_count", "blockers_by_code",
                                               "warnings_by_code", "pending_verification")}
    return result


def process(workspace, inventory, notes, *, apply=False, revise=None, only=None):
    catalog = Catalog(workspace, workspace / ".phase0/site")
    entries, groups, warnings = catalog._directory()
    key = inventory["project"]
    group = groups[key]
    _require(not warnings and set(group.trajectories) == inventory["trajectories"].keys(),
             "Resolve project map or registration drift before processing.")
    _require(inventory["map_sha256"] == sha(read_file(workspace / "researchflow.projects.json")))
    _require(not revise or only, "Select one trajectory for revision.")
    _require(not only or only in group.trajectories)
    results = {}
    for name, member in group.trajectories.items():
        if only and name != only:
            continue
        pin = inventory["trajectories"][name]
        entry = entries[name]
        project = entry.project
        ref = pin["ref"]
        path, _ = catalog._native_ref(entry, ref)
        _, head = catalog._native_ref(entry, None)
        objects = {k: v["sha256"] for kind, rows in pin["objects"].items() if kind in KINDS
                   for k, v in rows.items()}
        editorial = notes.get("trajectories", {}).get(name, {})
        if editorial:
            _require(editorial["ref"] == ref and editorial["plans"].keys() <= pin["objects"]["research_plan"].keys(),
                     "Editorial notes require the exact plan and checkpoint.")
        _require(all(page["ref"] == ref for pages in pin["audits"].values() for page in pages))
        diagnostics = {field: [row for page in pin["audits"]["verify"] for row in page[field]]
                       for field in ("blockers", "warnings")}
        spec = dict(schema=SCHEMA, diagnostics=diagnostics, project=key, trajectory=name, title=clean(member.title),
                    parent=member.parent, root=str(path.relative_to(workspace)), ref=ref,
                    tracking_sha256=pin["tracking_sha256"], objects_sha256=sha(canonical(objects)),
                    audit=audit_summary(pin["audits"]), notes=editorial.get("plans", {}),
                    primary=editorial.get("primary"), condition_tag=notes.get("condition_tag"))
        data = build(project, ref, spec)
        parents = {}
        parent = member.parent
        while parent:
            ancestor = inventory["trajectories"][parent]
            shared = sorted(k for kind in KINDS for k in ancestor["objects"].get(kind, {}) if k in objects)
            identical = sorted(k for kind in KINDS for k, v in ancestor["objects"].get(kind, {}).items()
                               if objects.get(k) == v["sha256"])
            parents[parent] = {"ref": ancestor["ref"], "shared_ids": shared, "identical_objects": identical}
            parent = group.trajectories[parent].parent
        results[name] = dict(source=ref, head_drift=head["commit"] != ref, parent=member.parent,
                             ancestors=parents, audit=spec["audit"], **data)
        if apply:
            directory = location(workspace, key, project, ref)
            digest, status = save(directory, spec, data, revise)
            results[name].update(revision=digest, action=status)
    return dict(project=key, mode="apply" if apply else "preview", trajectories=results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("--notes", type=Path)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--only")
    parser.add_argument("--revise")
    args = parser.parse_args()
    inventory = read_json(read_file(args.inventory, limit=32 << 20))
    notes = read_json(read_file(args.notes)) if args.notes else {}
    result = process(args.workspace.resolve(), inventory, notes, apply=args.apply, revise=args.revise, only=args.only)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
