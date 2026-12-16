"""Receipts, partial recovery, incremental review and separation of historical evidence."""

from copy import deepcopy
import json
import os
import pytest

from researchflow.hashing import canonical, sha
from trialweft import KnowledgeGraph, Project, archive, legacy
from trialweft.legacy_revisit import revisit


def read(path):
    return json.loads(path.read_bytes())


def write(path, data):
    path.write_bytes(canonical(data))
    return sha(path.read_bytes())


@pytest.fixture
def lab(tmp_path):
    root = tmp_path / "old"
    root.mkdir()
    (root / "notes.md").write_text("Private </script><script>bad()</script>")
    (root / "runs.csv").write_text("run,step,reward,command\na,1,5,python old.py\nb,2,8,\n")
    catalog = tmp_path / "sources.json"
    result = legacy.discover(root, "lab", catalog)
    assert result["proposed"] == 2
    doc = read(catalog)
    doc["sources"]["away"] = {"path": "unmounted", "files": ["log.txt"]}
    write(catalog, doc)
    bundle, review = tmp_path / "bundle", tmp_path / "review"
    receipt = legacy.collect(catalog, bundle, only=["lab"])
    pin = legacy.review([bundle], review, expected=[receipt["sha256"]], previews=True)["sha256"]
    choices = read(review / "assignments.json")
    files = read(review / "review.json")["files"]
    note, result = files
    a, b = result["observations"]
    assert "command references a path outside this source selection" in a["issues"]
    choices["files"][1].update(trajectory="north", overrides={b["id"]: "south"},
        annotations={a["id"]: {"support": note["id"], "note": "Possible frost anomaly"}})
    write(tmp_path / "choices", choices)
    return pin, receipt["sha256"]


def test_annotations_scope_and_archive(lab, tmp_path):
    pin, bundle = lab
    review = tmp_path / "review"
    assert b"</script><script>bad()" not in (review / "review.html").read_bytes()
    result = legacy.apply(review, tmp_path / "choices", tmp_path / "out", expected=pin)
    out = tmp_path / "out"
    assert (out / "index.html").is_file()
    graph = KnowledgeGraph.load(out / "library/knowledge.json", expected=result["graph_sha256"])
    assert any(e["relation"] == "same_bytes" for e in graph.edges)
    scoped = graph.scope(["north"])
    hit, = scoped.search("frost", kind="legacy_annotation")["hits"]
    assert hit["status"] == "historical_unverified"
    assert {"cites", "annotates"} <= {e["relation"] for e in scoped.edges if e["source"] == hit["id"]}
    assert not graph.scope(["south"]).search("frost")["hits"]
    assert "Private" not in (out / "library/knowledge.json").read_text()
    snapshot = archive.create(out / "catalog.json", tmp_path / "archive")
    archive.restore(tmp_path / "archive", snapshot["sha256"], "north", tmp_path / "copy")
    project = Project(tmp_path / "copy")
    assert not project.experiments.runs() and not project.decisions.queue()
    project.datasets.restore(result["projects"]["north"]["dataset"], tmp_path / "retrieved")
    f, = read(tmp_path / "retrieved/history.json")["files"]
    r, = f["observations"]
    assert r["run"] == "a" and r["seed"] is None
    assert r["annotation"]["reference"]["collection"] == bundle
    assert r["annotation"]["reference"]["digest"] == sha((tmp_path / "old/notes.md").read_bytes())
    assert f["digest"] == sha((tmp_path / "old/runs.csv").read_bytes())
    with pytest.raises(ValueError):
        legacy.apply(review, tmp_path / "choices", out, expected=pin)


def test_reject_invalid_selections_and_review_changes(lab, tmp_path):
    pin, _ = lab
    review, output = tmp_path / "review", tmp_path / "output"
    decisions = tmp_path / "choices"
    choices = read(decisions)
    for mutation in ("missing", "repeat", "unknown", "traversal", "secret", "support", "case", "unassigned"):
        bad = deepcopy(choices)
        a, b = bad["files"]
        if mutation == "missing":
            bad["files"].pop()
        elif mutation == "repeat":
            bad["files"][0] = b
        elif mutation == "unknown":
            b["overrides"]["unknown"] = "north"
        elif mutation == "traversal":
            b["trajectory"] = "../escape"
        elif mutation == "secret":
            b["note"] = "password=example"
        elif mutation == "case":
            a["trajectory"] = "NORTH"
        elif mutation == "support":
            next(iter(b["annotations"].values()))["support"] = "nonexistent"
        else:
            bad = read(review / "assignments.json")
        write(decisions, bad)
        with pytest.raises(ValueError):
            legacy.apply(review, decisions, output, expected=pin)
        assert not output.exists()
    write(decisions, choices)
    with (review / "review.json").open("ab") as f:
        f.write(b" ")
    with pytest.raises(ValueError, match="digest"):
        legacy.apply(review, decisions, output, expected=pin)


def test_receipts_inventory_and_restore(lab, tmp_path):
    _, pin = lab
    bundle = tmp_path / "bundle"
    source = tmp_path / "old/runs.csv"
    original = source.read_bytes()
    source.write_text("changed later")
    dest = tmp_path / "recovered"
    legacy.restore(bundle, "lab", "runs.csv", dest, expected=pin)
    assert dest.read_bytes() == original
    with pytest.raises(FileExistsError):
        legacy.restore(bundle, "lab", "runs.csv", dest, expected=pin)
    with pytest.raises(ValueError, match="alias"):
        legacy.review([bundle, bundle], tmp_path / "repeat")
    with pytest.raises(ValueError, match="digest"):
        legacy.review([bundle], tmp_path / "bad", expected=["0" * 64])
    (bundle / "objects" / sha(original)).write_bytes(b"wrong")
    with pytest.raises(ValueError, match="digest"):
        legacy.review([bundle], tmp_path / "bad", expected=[pin])
    assert not (tmp_path / "bad").exists()


@pytest.mark.parametrize("error", ["history", "paths", "extra"])
def test_malformed_transfers(lab, tmp_path, error):
    bundle = tmp_path / "bundle"
    doc = read(bundle / "collection.json")
    source = doc["sources"]["lab"]
    if error == "history":
        source["history"]["commits"] = [{"id": "foo"}]
    elif error == "paths":
        source["files"][0]["path"] = "../other.json"
    else:
        (bundle / "objects/extra").touch()
    pin = write(bundle / "collection.json", doc)
    with pytest.raises(ValueError):
        legacy.review([bundle], tmp_path / "output", expected=[pin])


def test_private_files_and_links(tmp_path):
    root, catalog = tmp_path / "raw", tmp_path / "inventory"
    root.mkdir()
    (root / "sample.csv").write_text("password=not-real")
    (root / ".private.csv").touch()
    (root / "journal.db").touch()
    (root / "journal.db-wal").touch()
    (root / "link").symlink_to(tmp_path)
    (root / "a").touch()
    os.link(root / "a", root / "b")
    os.mkfifo(root / "pipe")
    legacy.discover(root, "raw", catalog)
    proposals = read(catalog)
    files = proposals["sources"]["raw"]["files"]
    assert files == ["journal.db", "sample.csv"]
    files.extend(["a", "pipe", "link/inventory", "absent"])
    write(catalog, proposals)
    result = legacy.collect(catalog, tmp_path / "collection")
    assert not result["captured"] and len(result["omitted"]) == 6
    assert not list((tmp_path / "collection/objects").iterdir())
    with pytest.raises(ValueError):
        legacy.collect(catalog, root / "inside")
    files.append(".private.csv")
    write(catalog, proposals)
    with pytest.raises(ValueError):
        legacy.collect(catalog, tmp_path / "other")


@pytest.mark.parametrize("change", ["unrelated", "contradiction", "citation", "removed"])
def test_revisit(lab, tmp_path, change):
    pin, _ = lab
    root, catalog = tmp_path / "old", tmp_path / "sources.json"
    updates = read(catalog)
    files = updates["sources"]["lab"]["files"]
    if change == "citation":
        (root / "notes.md").write_text("New information")
    elif change == "removed":
        files.remove("notes.md")
    else:
        files.append("supplement.log")
        run = "a" if change == "contradiction" else "independent"
        (root / "supplement.log").write_text(f"run={run} step=1 reward=99")
    write(catalog, updates)
    bundle, updated = tmp_path / "bundle2", tmp_path / "review2"
    legacy.collect(catalog, bundle, only=["lab"])
    new = legacy.review([bundle], updated)["sha256"]
    draft = tmp_path / "draft"
    result = revisit(tmp_path / "review", tmp_path / "choices", updated, draft, prior=pin, expected=new)
    proposal = read(draft)
    assert proposal["review_sha256"] == new
    row, = [f for f in proposal["files"] if f["path"] == "runs.csv"]
    if change == "unrelated":
        assert row == read(tmp_path / "choices")["files"][1]
        legacy.apply(updated, draft, tmp_path / "next", expected=new)
    else:
        assert not row["trajectory"] and not row.get("annotations") and not row["overrides"]
        assert {"source": "lab", "path": "runs.csv"} in result["needs_review"]
        assert bool(result["removed"]) == (change == "removed")


def test_excerpt_matches_are_bounded_and_keep_large_integers_exact():
    from trialweft.legacy_view import _display
    row = {"run": "fit-42", "commit": "a" * 40, "seed": 2**63 - 1, "step": 2**60 + 1}
    files = [{"preview": "fit-42", "observations": [row]}]
    notes = ["fit-420", "prefix-fit-42", "fit-42. " + "A" * 40, "a" * 8, "fit-42", "Fit-42"]
    files.extend({"preview": p, "observations": []} for p in notes)
    viewed, = _display({"files": files})["files"][0]["observations"]
    assert viewed["leads"] == [[3, "commit and run"], [5, "run"]]
    assert viewed["seed"] == str(row["seed"]) and viewed["step"] == str(row["step"])
    assert "leads" not in row
    files.extend({"preview": "fit-42", "observations": []} for _ in range(9))
    assert len(_display({"files": files})["files"][0]["observations"][0]["leads"]) == 5
    for f in files:
        del f["preview"]
    assert not _display({"files": files})["files"][0]["observations"][0]["leads"]
