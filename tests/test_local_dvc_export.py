"""Export Trialweft versions to DVC 3 without a Git checkout or a DVC client."""

import hashlib
import json

import pytest

from trialweft import Project, dvc
from trialweft.cli import main


# Bytes reproduced with DVC 3.67.1 applied directly to the tree below.
POINTER = b"""outs:
- md5: 11fafbe89e9c7f53bb3170408fdab519.dir
  size: 59
  nfiles: 4
  hash: md5
  path: spectra
"""


def test_export_cli_dvc_tree_offline(tmp_path, capsys, monkeypatch):
    project = Project.init(tmp_path / "study")
    source = tmp_path / "original"
    (source / "train").mkdir(parents=True)
    (source / "train/a.csv").write_bytes(b"wavelength,intensity\r\n420,22\r\n")
    (source / "β test.csv").write_bytes(b"wavelength,intensity\n527,31\n")
    (source / "empty").touch()
    (source / "mask.bin").write_bytes(b"\0")
    version = project.datasets.save("observations", source)
    original = source.rename(tmp_path / "unmounted")
    dest = tmp_path / "export"
    monkeypatch.setenv("PATH", "")
    assert main(["--project", str(project.path), "dvc", "export", version["id"], str(dest),
                 "--name", "spectra"]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["id"] == version["id"] and receipt["verified"]
    assert receipt["size"] == 59 and receipt["nfiles"] == 4
    assert receipt["pointer"] == "data/spectra.dvc" and receipt["path"] == "data/spectra"
    assert receipt["pointer_sha256"] == hashlib.sha256(POINTER).hexdigest()
    assert (dest / receipt["pointer"]).read_bytes() == POINTER
    assert (dest / "data/.gitignore").read_bytes() == b"/spectra\n"
    for item in version["files"]:
        assert (dest / receipt["path"] / item["path"]).read_bytes() == (original / item["path"]).read_bytes()
    assert not (dest / ".git").exists() and not (dest / ".dvc").exists()
    assert project.datasets.get(version["id"]) == version


def test_exports_are_pinned_and_never_overwrite(tmp_path):
    project = Project.init(tmp_path / "study")
    file = tmp_path / "parameters.yaml"
    file.write_bytes(b"lr: 0.1\n")
    first = project.datasets.save("settings", file)
    file.write_bytes(b"lr: 0.2\n")
    next_version = project.datasets.save("settings", file, parents=[first["id"]])
    dest = tmp_path / "bundle"
    prev = dvc.export(project, first["id"], dest)
    assert prev["nfiles"] == 1 and prev["md5"].endswith(".dir")
    with pytest.raises(ValueError):
        dvc.export(project, next_version["id"], dest)
    current = dvc.export(project, next_version["id"], tmp_path / "current")
    assert prev["md5"] != current["md5"]
    assert (dest / "data/settings/parameters.yaml").read_bytes() == b"lr: 0.1\n"


def test_export_rejects_invalid_inputs_and_corruption(tmp_path):
    project = Project.init(tmp_path / "study")
    file = tmp_path / "labels.csv"
    file.write_bytes(b"index,class\n0,cloud\n")
    version = project.datasets.save("true", file)
    key = version["id"]
    dest = tmp_path / "bundle"
    linked = tmp_path / "link"
    linked.symlink_to(tmp_path)
    for name in ("", ".", "../bad", "/outside", "x/y", "a\nb", "a*", "True", "x.dvc", "dvc.yaml"):
        with pytest.raises(ValueError):
            dvc.export(project, key, dest, name=name)
    for path in (project.root / "copies", linked / "bundle", tmp_path / "absent/bundle"):
        with pytest.raises(ValueError):
            dvc.export(project, key, path)
    with pytest.raises(ValueError):
        dvc.export(project, key[:12], dest)
    assert not dest.exists()
    receipt = dvc.export(project, key, tmp_path / "safe")
    assert receipt["path"] == f"data/dataset-{key[:12]}"
    obj = project.root / "datasets/objects" / version["files"][0]["sha256"]
    obj.write_bytes(b"index,class\n1,cloud\n")
    with pytest.raises(ValueError, match="SHA-256"):
        dvc.export(project, key, dest)
    assert not dest.exists()
