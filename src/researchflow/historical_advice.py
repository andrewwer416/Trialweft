"""Optional local, review-before-use suggestions. Never write to research history."""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from . import narrative_model
from .hashing import canonical, read_file, read_json, sha
from .hub_catalog import Catalog
from .narratives import _active, _inputs, _targets, _template


def suggest(context):
    # Strip free-form tags, names, claims, failure details and previous drafts.
    rows = [{k: row[k] for k in ("attempt", "evidence", "status", "metrics", "complete", "plan")}
            for row in context["observations"]]
    safe = {**context, "observations": [dict(row, run_name="", failure_reason="") for row in rows]}
    prompt = {"plans": context["plans"], "observations": rows, "outcome": context["outcome"],
              "recorded_observations": _template(safe)["observations"]}
    attempts = []
    result = {"input_sha256": sha(canonical(prompt)), "calls": attempts}
    for _ in range(2):
        call = {"at": datetime.now(timezone.utc).isoformat()}
        attempts.append(call)
        try:
            draft, meta = narrative_model.generate(prompt, local_only=True)
            call.update(meta, status="ok")
            return dict(result, suggestion=draft["next_steps"])
        except narrative_model.NarrativeError:
            call["status"] = "provider_or_validation_failure"
    return dict(result, pending=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("--retry", type=Path, help="Prior JSON suggestions. Retry pending scopes only.")
    args = parser.parse_args()
    inventory = read_json(read_file(args.inventory, limit=32 << 20))
    catalog = Catalog(args.workspace, args.workspace / ".phase0/site")
    entries, groups, _ = catalog._directory()
    prior = read_json(read_file(args.retry)) if args.retry else {}
    results = {}
    for key in groups[inventory["project"]].trajectories:
        path, exact = catalog._native_ref(entries[key], inventory["trajectories"][key]["ref"])
        ref = exact["commit"]
        attempts = _active(path, ref, "experiment_attempt")
        results[key] = {}
        for pid in _active(path, ref, "research_plan"):
            if not any(pid in _targets(row) for row in attempts.values()):
                continue
            old = prior.get(key, {}).get(pid, {})
            if old.get("ref") == ref and old.get("suggestion"):
                results[key][pid] = old
                continue
            try:
                context, _ = _inputs(entries[key].project, ref, [pid], [])
                row = suggest(context)
            except (OSError, KeyError, ValueError):
                row = {"blocked": True, "calls": []}
            results[key][pid] = dict(row, ref=ref, calls=old.get("calls", []) + row["calls"])
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
