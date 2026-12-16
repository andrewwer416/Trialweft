"""Dependency-free dataset acceptance cases."""

import os
from concurrent.futures import ThreadPoolExecutor

import pytest

from researchflow import datasets
from researchflow.datasets import Datasets
from researchflow.hashing import canonical, sha


@pytest.fixture
def store(tmp_path):
    root = tmp_path / ".project"
    root.mkdir()
    return Datasets(root)


def test_tree_history_and_independent_restore(store, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    spectra = source / "raw measurements"
    spectra.mkdir()
    data = b"abc" * 900000
    (spectra / "a.dat").write_bytes(data)
    (source / "obsolete").write_bytes(b"")
    (source / "labels").write_text("old")
    first = store.save("observations", source, metadata={"units": "nm"})
    original = first["id"]
    assert original == sha(canonical({k: v for k, v in first.items() if k != "id"}))
    assert first == store.save("observations", source, metadata={"units": "nm"})
    assert store.list()[0]["size"] == len(data) + 3
    (source / "obsolete").unlink()
    (source / "labels").write_text("new")
    (source / "split").write_text("train")
    second = store.save("observations", source, message="Correct labels", parents=(original,),
                        metadata={"units": "nm", "calibration": 2})
    assert second["parents"] == [original]
    assert store.diff(original, second["id"]) == {
        "left": original, "right": second["id"], "added": ["split"], "removed": ["obsolete"],
        "changed": ["labels"], "metadata_changed": True,
    }
    assert store.verify(second["id"])["file_count"] == 3
    assert len(list((tmp_path / ".project/datasets/objects").iterdir())) == 5
    (spectra / "a.dat").unlink()
    dest = tmp_path / "recovered"
    report = store.restore(original, dest)
    assert report["verified"] and report["size"] == len(data) + 3
    assert (dest / "raw measurements/a.dat").read_bytes() == data
    assert (dest / "obsolete").read_bytes() == b""
    assert (dest / "labels").read_text() == "old"
    (dest / "labels").write_text("modified")
    assert store.verify(original)["verified"]
    with pytest.raises(ValueError):
        store.restore(second["id"], dest)
    assert (dest / "labels").read_text() == "modified"
    assert (source / "labels").read_text() == "new"


def test_concurrent_identical_saves_and_derivation(store, tmp_path):
    file = tmp_path / "input.csv"
    file.write_text("one")
    with ThreadPoolExecutor(max_workers=4) as pool:
        saves = list(pool.map(lambda _: store.save("raw", file), range(12)))
    assert len({record["id"] for record in saves}) == 1
    revision = saves[0]["id"]
    assert store.list("absent") == []
    assert len(store.list("raw")) == 1
    assert store.get(revision)["files"] == [{"path": "input.csv", "sha256": sha(b"one"), "size": 3}]
    child = store.save("derived", file, parents=(revision,), metadata={"transformation": "identity"})
    assert store.get(child["id"])["parents"] == [revision]
    for bad_parents in (("a" * 64,), ("../file",), (revision, revision)):
        with pytest.raises(ValueError):
            store.save("derived", file, parents=bad_parents)
    assert len(store.list()) == 2


@pytest.mark.parametrize("change", ["tamper", "delete", "symlink", "manifest"])
def test_corruption_blocks_publication_and_restore(store, tmp_path, change):
    file = tmp_path / "data"
    file.write_text("truth")
    revision = store.save("raw", file)["id"]
    home = tmp_path / ".project/datasets"
    blob = home / "objects" / sha(b"truth")
    if change == "tamper":
        blob.write_text("false")
    elif change == "manifest":
        (home / "versions" / revision).write_text("{}")
    else:
        blob.unlink()
        if change == "symlink":
            blob.symlink_to(file)
    with pytest.raises(ValueError):
        store.verify(revision)
    dest = tmp_path / "recovered"
    with pytest.raises(ValueError):
        store.restore(revision, dest)
    assert not dest.exists()
    if change != "delete":
        with pytest.raises(ValueError):
            store.save("raw", file)
    assert file.read_text() == "truth"


def test_source_inventory_must_be_stable(store, tmp_path, monkeypatch):
    source = tmp_path / "input"
    source.mkdir()
    (source / "labels").write_text("before")
    transfer = datasets._transfer

    def change(*args, **kwargs):
        result = transfer(*args, **kwargs)
        (source / "labels").write_text("after")
        return result

    monkeypatch.setattr(datasets, "_transfer", change)
    with pytest.raises(ValueError, match="changed"):
        store.save("raw", source)
    assert store.list() == []


def test_reject_special_files_and_overlap(store, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    project = tmp_path / ".project"
    hidden = project / "config.json"
    hidden.write_text("sensitive")
    proxy = tmp_path / "proxy"
    proxy.symlink_to(project)
    for path in (source, tmp_path, project, hidden, proxy / "config.json"):
        with pytest.raises(ValueError):
            store.save("raw", path)
    (source / "proxy").symlink_to(hidden)
    with pytest.raises(ValueError):
        store.save("raw", source)
    (source / "proxy").unlink()
    os.mkfifo(source / "fifo")
    with pytest.raises(ValueError):
        store.save("raw", source)
    assert store.list() == []
    file = tmp_path / "regular"
    file.write_text("sample")
    revision = store.save("raw", file)["id"]
    for path in (project / "copy", proxy / "copy", tmp_path):
        with pytest.raises(ValueError):
            store.restore(revision, path)
    assert not (project / "copy").exists()


def test_untrusted_manifest_cannot_escape_restore(store, tmp_path):
    file = tmp_path / "data"
    file.write_text("example")
    record = store.save("raw", file)
    record.pop("id")
    record["files"][0]["path"] = "../escaped"
    forged = canonical(record)
    (tmp_path / ".project/datasets/versions" / sha(forged)).write_bytes(forged)
    with pytest.raises(ValueError):
        store.restore(sha(forged), tmp_path / "new")
    assert not (tmp_path / "escaped").exists()


def test_annotations_are_immutable_and_validated_before_upload(store, tmp_path):
    data = tmp_path / "data"
    data.write_bytes(b"log")
    for kwargs in ({"metadata": {"bad": float("nan")}}, {"metadata": []},
                   {"message": 5}, {"parents": ""}):
        with pytest.raises(ValueError):
            store.save("sample", data, **kwargs)
    assert not (tmp_path / ".project/datasets").exists()
    info = {"labels": [1]}
    record = store.save("sample", data, metadata=info)
    info["labels"][0] = True
    assert record == store.get(record["id"])
    revision = store.save("sample", data, parents=(record["id"],), metadata=info)
    assert store.diff(record["id"], revision["id"])["metadata_changed"]


def test_relative_sibling_path_and_restore_race(store, tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.write_bytes(b"sample")
    project = tmp_path / "analysis"
    project.mkdir()
    monkeypatch.chdir(project)
    record = store.save("sample", "../data")
    destination = project / "restored"
    publish = datasets._rename_new

    def concurrent_destination(source, dest):
        dest.mkdir()
        publish(source, dest)

    monkeypatch.setattr(datasets, "_rename_new", concurrent_destination)
    with pytest.raises(ValueError):
        store.restore(record["id"], destination)
    assert destination.is_dir() and not list(destination.iterdir())
