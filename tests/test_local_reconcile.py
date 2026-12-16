"""Comparison across independently reviewed batches, including pinned lookups."""
import json
from pathlib import Path
import pytest

from trialweft import legacy
from trialweft.legacy_reconcile import SET, find, reconcile
from researchflow.hashing import canonical, sha


@pytest.fixture
def batches(tmp_path):
    sources = []
    for i, name in enumerate(["desk", "worker", "storage"]):
        path = tmp_path / name
        path.mkdir()
        (path / "output.csv").write_text("run_id,metric,value,step,seed,command\n"
            +f"batch-17,reward,{2 if i==1 else 1},64,7,python {name}.py\n"
            +"batch-17,reward,1,96,7,\n"
            +",reward,1,96,7,\n")
        (path / "shared.csv").write_text("run,accuracy\nitem-20,0.99\n")
        catalog = tmp_path / f"{name}.json"
        legacy.discover(path, name, catalog)
        legacy.collect(catalog, tmp_path / f"{name}-bundle")
        out = tmp_path / f"{name}-review"
        receipt = legacy.review([tmp_path / f"{name}-bundle"], out)
        assert not receipt["observation_issues"].get("conflicting measurements for the same reported labels")
        sources.append({"path": out.name, "sha256":receipt["sha256"]})
    manifest = tmp_path / "reviews.json"
    manifest.write_bytes(canonical({"schema_version":SET, "reviews":sources}))
    return manifest, [tmp_path / v["path"] for v in sources], [v["sha256"] for v in sources]


def test_exact_groups_and_pages(batches,tmp_path):
    manifest, inputs, expected = batches
    target = tmp_path / "joined"
    pin = reconcile([],target,manifest=manifest)
    alt = reconcile(inputs[::-1], tmp_path / "alternative", expected=expected[::-1])
    assert pin["sha256"] == alt["sha256"]
    assert pin["conflict"] == pin["same_bytes"] == 1
    assert pin["observations"] == 12 and pin["anonymous"] == 3 and pin["repeat"] == 2
    page1 = find(target, run="batch-17", expected=pin["sha256"],limit=3)
    page2 = find(target, run="batch-17", expected=pin["sha256"],offset=3)
    assert page1["total_references"] == page2["total_references"] == 6
    rows = page1["results"] + page2["results"]
    assert len({r["observation"] for r in rows}) == 6
    assert {r["value"] for r in rows if r["kind"]=="conflict"} == {1,2}
    assert all(r["differences"]==["command_sha256"] for r in rows if r["kind"]=="conflict")
    assert not any(b"python " in f.read_bytes() for f in target.iterdir())
    digest = sha((tmp_path / "desk/shared.csv").read_bytes())
    copies = find(target, digest=digest, expected=pin["sha256"])
    assert copies["total_references"] == 3
    assert not find(target, run="unknown", expected=pin["sha256"])["results"]
    for path in inputs:
        assert str(path).encode() not in (target / "report.json").read_bytes()
    with (target / "findings.jsonl").open("ab") as stream:
        stream.write((target / "findings.jsonl").read_bytes())
    with pytest.raises(ValueError,match="changed"):
        find(target,run="batch-17",expected=pin["sha256"],limit=1)


def test_bad_pins_and_repeated_reviews(batches,tmp_path):
    manifest, paths, expected = batches
    for pins in [[],expected[:2],expected[::-1],[expected[1]]*3]:
        with pytest.raises(ValueError):
            reconcile(paths,tmp_path / "out",expected=pins)
        assert not (tmp_path / "out").exists()
    with pytest.raises(ValueError):
        reconcile(paths,tmp_path / "out",expected=expected,manifest=manifest)
    with (paths[0] / "review.json").open("ab") as stream:
        stream.write(b" ")
    with pytest.raises(ValueError,match="digest"):
        reconcile([],tmp_path / "out",manifest=manifest)
    assert not (tmp_path / "out").exists()


def test_no_shared_runs_or_files(tmp_path):
    reviews,pins=[],[]
    for i in range(2):
        path=tmp_path / f"root{i}"
        path.mkdir()
        (path / "scores.csv").write_text(f"run,loss\nexp{i},5\n")
        legacy.discover(path, "same",tmp_path / f"selection{i}")
        legacy.collect(tmp_path / f"selection{i}",tmp_path / f"capture{i}")
        reviews.append(tmp_path / f"review{i}")
        pins.append(legacy.review([tmp_path / f"capture{i}"], reviews[-1])["sha256"])
    target=tmp_path / "output"
    result=reconcile(reviews,target,expected=pins)
    assert not result["repeat"] and not result["conflict"] and result["same_bytes"] == 0
    assert find(target,run="exp1",expected=result["sha256"])["total_references"]==0
