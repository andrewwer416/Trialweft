"""Offline multi-project snapshots, independent digest verification and restoration."""

import argparse
import os

import pytest

from researchflow.hashing import canonical, read_json, sha
from trialweft import Project, archive
from trialweft.handoff import verify as verify_handoff


@pytest.fixture
def catalog(tmp_path):
    payload = tmp_path / "measurements"
    payload.write_bytes(b"abc" * 400000)
    projects = {}
    for alias in ("alpha", "beta"):
        project = Project.init(tmp_path / alias)
        project.datasets.save("shared", payload)
        (project.path / "personal.txt").write_text("private")
        (project.root / "local.log").write_text("private")
        projects[alias] = {"path": alias}
    path = tmp_path / "catalog.json"
    path.write_bytes(canonical({"schema_version": "trialweft.catalog.v1", "projects": projects}))
    return path


def test_consolidates_once_and_restores_independent_projects(catalog, tmp_path):
    directory = tmp_path / "archive"
    first = archive.create(catalog, directory)
    assert first["files"] == 8 and first["objects"] == 5
    assert first["saved_bytes"] > 1200000
    assert first["logical_bytes"] == first["stored_bytes"] + first["saved_bytes"]
    assert first == archive.verify(directory, first["sha256"])
    assert first == archive.create(catalog, tmp_path / "other", only=["beta", "alpha"])
    assert not any(str(tmp_path).encode() in p.read_bytes() for p in directory.rglob("*") if p.is_file())
    for alias, digest in first["projects"].items():
        original = Project(tmp_path / alias)
        receipt = verify_handoff(original, digest)
        original.path.rename(tmp_path / f"{alias}-offline")
        dest = tmp_path / f"{alias}-copy"
        result = archive.restore(directory, first["sha256"], alias, dest)
        assert verify_handoff(Project(dest), result["sha256"]) == receipt
        assert not (dest / "personal.txt").exists()
        assert not (dest / ".trialweft/local.log").exists()
        next((dest / ".trialweft/datasets/objects").iterdir()).write_bytes(b"changed restored copy")
        assert archive.verify(directory, first["sha256"]) == first


def test_reject_mixed_catalog_unless_scoped_and_skip_unselected_source(catalog, tmp_path):
    config = read_json(catalog.read_bytes())
    config["links"] = []
    config["projects"] = {"native": {"type": "native", "path": "absent"},
                          "docs": {"type": "documents", "path": "absent"}, **config["projects"]}
    catalog.write_bytes(canonical(config))
    directory = tmp_path / "archive"
    for aliases in (None, ["absent"], ["docs"], ["alpha", "native"]):
        with pytest.raises(ValueError):
            archive.create(catalog, directory, only=aliases)
        assert not directory.exists()
    result = archive.create(catalog, directory, only=["alpha"])
    assert set(result["projects"]) == {"alpha"}


@pytest.mark.parametrize("damage", ["wrong_digest", "manifest", "missing", "different",
                                    "unexpected", "symlink", "hardlink", "extra"])
def test_verification_blocks_restore_on_tampering(catalog, tmp_path, damage):
    directory, dest = tmp_path / "archive", tmp_path / "restore"
    digest = archive.create(catalog, directory)["sha256"]
    blob = next((directory / "objects").iterdir())
    if damage == "wrong_digest":
        digest = "0" * 64
    elif damage == "manifest":
        (directory / "manifest.json").write_text("{}")
    elif damage == "missing":
        blob.unlink()
    elif damage == "different":
        blob.write_bytes(b"x" * blob.stat().st_size)
    elif damage == "unexpected":
        (directory / "objects" / ("a" * 64)).touch()
    elif damage == "symlink":
        target = blob.rename(tmp_path / "external")
        blob.symlink_to(target)
    elif damage == "hardlink":
        os.link(blob, tmp_path / "alias")
    elif damage == "extra":
        (directory / "unexpected").touch()
    with pytest.raises(ValueError):
        archive.verify(directory, digest)
    with pytest.raises(ValueError):
        archive.restore(directory, digest, "alpha", dest)
    assert not dest.exists()


def test_unsafe_inventory_even_with_matching_digest(catalog, tmp_path):
    directory = tmp_path / "archive"
    archive.create(catalog, directory)
    path = directory / "manifest.json"
    manifest = read_json(path.read_bytes())
    alpha = manifest["projects"]["alpha"]
    alpha["files"][0]["path"] = "../../outside"
    alpha["sha256"] = sha(canonical({"schema_version": "trialweft.handoff.v1", "files": alpha["files"]}))
    path.write_bytes(canonical(manifest))
    with pytest.raises(ValueError, match="record path"):
        archive.restore(directory, sha(path.read_bytes()), "alpha", tmp_path / "new")
    assert not (tmp_path / "outside").exists()
    assert not (tmp_path / "new").exists()


def test_no_overwrites_or_linked_destinations(catalog, tmp_path):
    directory = tmp_path / "archive"
    digest = archive.create(catalog, directory)["sha256"]
    link = tmp_path / "link"
    link.symlink_to(tmp_path)
    for target in (tmp_path / "alpha", directory, link / "new"):
        with pytest.raises(ValueError):
            archive.create(catalog, target)
        with pytest.raises(ValueError):
            archive.restore(directory, digest, "alpha", target)
    with pytest.raises(ValueError):
        archive.create(catalog, tmp_path / "alpha" / "new")
    with pytest.raises(ValueError):
        archive.restore(directory, digest, "alpha", directory / "new")


def test_check_sources_again_before_publication(catalog, tmp_path, monkeypatch):
    directory = tmp_path / "archive"
    original = archive.verify

    def change(*args):
        receipt = original(*args)
        project = Project(tmp_path / "alpha")
        project.datasets.save("late", tmp_path / "measurements")
        return receipt

    monkeypatch.setattr(archive, "verify", change)
    with pytest.raises(ValueError, match="changed"):
        archive.create(catalog, directory)
    assert not directory.exists()


def test_reject_corrupted_source_and_unfinished_runs(catalog, tmp_path):
    project = Project(tmp_path / "alpha")
    version = project.datasets.list()[0]["id"]
    plan = project.experiments.plan("Does it work?", inputs={"data": version}, metric="score")
    dest = tmp_path / "archive"
    with project.experiments.run(plan["id"], "baseline", seed=1, code_dir=tmp_path) as run:
        with pytest.raises(ValueError, match="unfinished"):
            archive.create(catalog, dest)
        run.log_metric("score", 1)
    assert not dest.exists()
    next((project.root / "datasets/objects").iterdir()).write_bytes(b"damaged")
    with pytest.raises(ValueError):
        archive.create(catalog, dest)
    assert not dest.exists()


def test_cli(catalog, tmp_path):
    parser = argparse.ArgumentParser()
    archive.register(parser.add_subparsers(dest="command"))
    directory = str(tmp_path / "archive")
    receipt = archive.execute(parser.parse_args(["archive", "create", str(catalog), directory,
                                                "--only", "beta", "--only", "alpha"]))
    assert receipt == archive.execute(parser.parse_args(["archive", "verify", directory, receipt["sha256"]]))
    assert archive.execute(parser.parse_args(["archive", "restore", directory, receipt["sha256"],
                                              "beta", str(tmp_path / "copy")]))["alias"] == "beta"
