"""Search retrospective evidence without introducing validated runs or decisions."""

from researchflow.hashing import canonical, read_file, read_json, sha
from .legacy import RECORD, MAX_JSON


def extend(project, dataset, version, ref, add, edge):
    if dataset["metadata"].get("legacy_schema") != RECORD:
        return
    manifest = project.datasets.get(version)
    item, = manifest["files"]
    raw = read_file(project.root / "datasets/objects" / item["sha256"], limit=MAX_JSON)
    if sha(raw) != item["sha256"]:
        raise ValueError("Historical records changed during indexing")
    data = read_json(raw)
    if (data["schema_version"] != RECORD or item["path"] != "history.json"
            or data["review_sha256"] != dataset["metadata"]["review_sha256"]):
        raise ValueError("Unexpected historical data version")
    status = "historical_unverified"
    revisions, citations = {}, {}
    recovered = {}
    for f in data["files"]:
        source = f'{f["source"]} / {f["path"]}'
        origin = source + " / collection " + f["collection"]
        issues = f["issues"] + data["history_issues"].get(f["source"], [])
        info = "Historical reference. " + " · ".join(issues)
        if "role" in f:
            info += " · Reviewed role " + f["role"]
        if f["reviewer_note"]:
            info += " Reviewer note — " + f["reviewer_note"]
        file_id = add("legacy_source", sha(canonical([version, f["id"]])), source, info, origin, f["digest"], status)
        edge(file_id, "recorded_from", ref)
        recovered[f["id"]] = file_id
        if f.get("input_version"):
            edge(file_id, "preserved_as", ref.split(":dataset:", 1)[0] + ":dataset:" + f["input_version"])
        for command in f.get("documented_commands", []):
            cid = add("legacy_command", sha(canonical([version, f["id"], command])),
                      "Documented command · " + command["locator"], command["text"],
                      source + " / " + command["locator"], f["digest"], status)
            edge(cid, "documented_in", file_id)
        for row in f["observations"]:
            title = f'{row["metric"]} = {row["value"]} · {row["run"] or "unknown run"}'
            description = ["Trajectory " + data["trajectory"]] + [f'{k} {row[k]}' for k in ("step", "seed", "commit", "branch", "reported_time", "script_sha256") if row.get(k) not in ("", None)]
            if "notebook" in row:
                nb = row["notebook"]
                description.append("Stored notebook output. Execution count " + str(nb["execution_count"] or "unknown")
                                   + ". Saved source SHA-256 " + (nb["saved_source_sha256"] or "unknown")
                                   + ". Hidden state or later edits may affect attribution.")
            if "interpretation" in f:
                spec = f["interpretation"]
                description.append("Reviewer-defined metric. Units " + spec["units"] + ". Basis " + spec["basis"]
                                   + ". Self-reported reviewer " + (spec.get("reviewer") or "unspecified"))
            if row["command"]:
                description.append("Reported command " + row["command"])
            description.extend(row["issues"])
            citation = f'{source} / {row["locator"]} / SHA-256 {f["digest"]}'
            key = add("legacy_observation", sha(canonical([version, row["id"]])), title,
                      "Unverified historical measurement. " + " · ".join(description), citation, row["id"], status)
            edge(key, "reported_in", file_id)
            for assessment in row.get("assessments", []):
                origin = assessment["origin"]
                location = origin["source"] + " / " + origin["path"]
                revision = origin.get("commit", "working copy")
                if origin.get("local_origin"):
                    revision = origin["local_origin"] + " · " + revision
                hypothesis = add("code_hypothesis", sha(canonical([version, row["id"], assessment])),
                    assessment["position"] + " · " + location,
                    "Unverified reviewer hypothesis. " + assessment["note"] + " · " + revision +
                    " · " + " · ".join(assessment["basis"]), location + " / collection " + assessment["collection"],
                    assessment["digest"], status)
                edge(hypothesis, "assesses_code_for", key)
            if "annotation" in row:
                info = row["annotation"]
                annotation = add("legacy_annotation", sha(canonical([version, row["id"], info])),
                                 "Reviewer context · " + title, info["note"], citation, "", status)
                edge(annotation, "annotates", key)
                if info["reference"]:
                    proof = info["reference"]
                    fid = proof["id"]
                    if fid not in citations:
                        path = proof["source"] + " / " + proof["path"]
                        citations[fid] = add("legacy_reference", sha(canonical([version, fid])), path,
                                             "Reviewer-supplied reference. Check the original bytes.",
                                             path + " / collection " + proof["collection"], proof["digest"], status)
                    edge(annotation, "cites", citations[fid])
            if row["reachable_from"]:
                commit = row["commit"].lower()
                if commit not in revisions:
                    revisions[commit] = add("code_revision", sha(canonical([version, commit])), commit,
                        "Commit reported by a legacy result. Execution is unverified. Reachable from " +
                        ", ".join(a + "/" + b for a, refs in row["reachable_from"].items() for b in refs),
                        "Review " + data["review_sha256"], "", status)
                edge(key, "reports_revision", revisions[commit])
    for f in data["files"]:
        for link in f.get("references", []):
            edge(recovered[f["id"]], "reviewer_link", recovered[link["target"]])
