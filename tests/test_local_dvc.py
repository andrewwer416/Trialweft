"""Real Git registry tests with pointer bytes produced by DVC 3.67.1."""

import argparse
import os
import subprocess

import pytest

from trialweft import Project, dvc


SINGLE = b"""outs:
- md5: 317cea28a02172901a8da2711511b0eb
  size: 9
  hash: md5
  path: single.csv
"""
TREE = b"""outs:
- md5: 11fafbe89e9c7f53bb3170408fdab519.dir
  size: 59
  nfiles: 4
  hash: md5
  path: spectra
"""


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), "-c", "user.name=Test",
                                    "-c", "user.email=test@example.invalid", *args],
                                   env={"PATH": os.environ["PATH"], "GIT_CONFIG_NOSYSTEM": "1",
                                        "GIT_CONFIG_GLOBAL": "/dev/null"}).decode().strip()


@pytest.fixture
def registry(tmp_path):
    root = tmp_path / "registry"
    data = root / "data"
    tree = data / "spectra"
    (tree / "train").mkdir(parents=True)
    (tree / "train/a.csv").write_bytes(b"wavelength,intensity\r\n420,22\r\n")
    (tree / "β test.csv").write_bytes(b"wavelength,intensity\n527,31\n")
    (tree / "empty").touch()
    (tree / "mask.bin").write_bytes(b"\0")
    (data / "single.csv").write_bytes(b"example\r\n")
    (data / "single.csv.dvc").write_bytes(SINGLE)
    (data / "spectra.dvc").write_bytes(TREE)
    git(root, "init", "--quiet")
    git(root, "add", "data/single.csv.dvc", "data/spectra.dvc")
    git(root, "commit", "-qm", "Registry v1")
    return Project.init(tmp_path / "study"), root, git(root, "rev-parse", "HEAD")


@pytest.mark.parametrize("target", ["single.csv", "spectra"])
def test_round_trip_real_dvc_formats_offline(registry, tmp_path, target):
    project, root, rev = registry
    pointer = f"data/{target}.dvc"
    original = (root / pointer).read_bytes()
    options = dict(alias="lab", rev=rev, pointer=pointer)
    result = dvc.check(project, root, **options)
    assert result["verified"] and not project.datasets.list()
    saved = dvc.attach(project, "spectra", root, **options)
    assert dvc.attach(project, "spectra", root, **options) == saved
    assert saved["metadata"]["dvc"]["registry_commit"] == rev
    assert saved["metadata"]["dvc"]["path"] == f"data/{target}"
    assert str(root) not in str(saved)
    assert (root / pointer).read_bytes() == original
    offline = root.rename(tmp_path / "registry-offline")
    dest = tmp_path / "copy"
    dvc.recover(project, saved["id"], dest)
    assert (dest / pointer).read_bytes() == original
    for path in dest.rglob("*"):
        if path.is_file():
            assert path.read_bytes() == (offline / path.relative_to(dest)).read_bytes()
    with pytest.raises(ValueError):
        dvc.recover(project, saved["id"], dest)


@pytest.mark.parametrize("failure", ["dirty", "abbrev", "older", "tamper", "size", "extra", "nested",
                                     "symlink", "external", "symlink-pointer", "alias"])
def test_failed_checks_do_not_publish_dataset(registry, tmp_path, failure):
    project, root, rev = registry
    pointer = "data/spectra.dvc"
    file = root / "data/spectra/mask.bin"
    alias = "lab"
    if failure == "dirty":
        (root / pointer).write_bytes(TREE.replace(b"size: 59", b"size: 60"))
    elif failure == "abbrev":
        rev = rev[:10]
    elif failure == "older":
        git(root, "commit", "-qm", "New head", "--allow-empty")
    elif failure == "tamper":
        file.write_bytes(b"1")
    elif failure == "size":
        file.write_bytes(b"12")
    elif failure == "extra":
        (file.parent / "added").touch()
    elif failure == "nested":
        root = root / "data"
        pointer = "spectra.dvc"
    elif failure == "symlink":
        file.rename(tmp_path / "outside")
        file.symlink_to(tmp_path / "outside")
    elif failure == "external":
        pointer = "../registry/data/spectra.dvc"
    elif failure == "symlink-pointer":
        (root / pointer).rename(tmp_path / "outside")
        (root / pointer).symlink_to(tmp_path / "outside")
    elif failure == "alias":
        alias = "https://user@example.invalid"
    with pytest.raises(ValueError):
        dvc.attach(project, "test", root, alias=alias, rev=rev, pointer=pointer)
    assert not project.datasets.list()


@pytest.mark.parametrize("replacement", [
    TREE + TREE, TREE.replace(b"hash: md5", b"hash: sha256"),
    TREE.replace(b"path: spectra", b"path: ../spectra"),
    TREE.replace(b"md5: ", b"md5: !!python/object:"),
    TREE.replace(b"  nfiles: 4\n", b""),
    TREE + b"cmd: touch bad\n", TREE.replace(b"outs:", b"outs: &alias"),
])
def test_unsupported_committed_pointer_is_rejected(registry, replacement):
    project, root, _ = registry
    pointer = "data/spectra.dvc"
    (root / pointer).write_bytes(replacement)
    git(root, "commit", "-qam", "Alter pointer")
    with pytest.raises(ValueError):
        dvc.attach(project, "test", root, alias="lab", rev=git(root, "rev-parse", "HEAD"), pointer=pointer)
    assert not project.datasets.list()


def test_reject_corruption_or_missing_dvc_metadata(registry, tmp_path):
    project, root, rev = registry
    version = dvc.attach(project, "data", root, alias="lab", rev=rev, pointer="data/spectra.dvc")
    file = version["files"][0]
    blob = project.root / "datasets/objects" / file["sha256"]
    blob.write_bytes(b"bad")
    dest = tmp_path / "copy"
    with pytest.raises(ValueError):
        dvc.recover(project, version["id"], dest)
    assert not dest.exists()
    plain = project.datasets.save("plain", root / "data/single.csv")
    with pytest.raises(ValueError):
        dvc.recover(project, plain["id"], dest)
    assert not dest.exists()


def test_cli_hooks(registry, tmp_path):
    project, root, rev = registry
    cli = argparse.ArgumentParser()
    dvc.register(cli.add_subparsers(dest="command"))
    options = ["--registry", str(root), "--rev", rev, "--alias", "lab", "--pointer", "data/spectra.dvc"]
    assert dvc.execute(cli.parse_args(["dvc", "check", *options]), project)["verified"]
    result = dvc.execute(cli.parse_args(["dvc", "attach", "trial", *options]), project)
    dest = tmp_path / "copy"
    receipt = dvc.execute(cli.parse_args(["dvc", "recover", result["id"], str(dest)]), project)
    assert receipt["verified"] and (dest / "data/spectra.dvc").read_bytes() == TREE
