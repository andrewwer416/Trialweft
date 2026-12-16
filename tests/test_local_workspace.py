"""The browser can add independent projects, never replace an existing one."""

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import stat
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

import pytest

from trialweft import Project
from trialweft.demo import demo
from trialweft.handoff import handoff, verify
from trialweft.workspace import Workspace


@pytest.fixture
def space(tmp_path):
    return Workspace(tmp_path / "projects")


def packed(project, *, prefix="", extra=(), compression=ZIP_DEFLATED):
    data = BytesIO()
    with ZipFile(data, "w", compression=compression) as archive:
        for path in project.path.rglob("*"):
            archive.write(path, prefix + str(path.relative_to(project.path)))
        for name, value in extra:
            archive.writestr(name, value)
    return data


def test_create_same_title_concurrently_survives_restart(space, tmp_path):
    title = "../an ordinary display name"
    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = list(pool.map(space.create, [title] * 6))
    assert len(set(ids)) == 6
    reopened = Workspace(space.root)
    assert reopened.list() == [(i, title) for i in sorted(ids)]
    for identity in ids:
        assert reopened.get(identity).path == space.root / identity
    assert not (tmp_path / "an ordinary display name").exists()


@pytest.mark.parametrize("name", [None, "   ", "bad\nname", "x" * 101])
def test_invalid_name_leaves_nothing(space, name):
    with pytest.raises(ValueError):
        space.create(name)
    assert not list(space.root.iterdir())


def test_paths_links_and_invalid_projects(space, tmp_path):
    foreign = Project.init(tmp_path / "elsewhere")
    (space.root / ("b" * 32)).symlink_to(foreign.path)
    (space.root / ("c" * 32)).mkdir()
    title = space.create("Good")
    for identity in ("../elsewhere", str(foreign.path), "b" * 32, "d" * 32):
        with pytest.raises(KeyError):
            space.get(identity)
    assert space.list() == [(title, "Good")]
    alias = tmp_path / "alias"
    alias.symlink_to(space.root)
    with pytest.raises(ValueError):
        Workspace(alias / "child")


@pytest.mark.parametrize(("prefix", "compression"), [("", ZIP_STORED), ("One study/", ZIP_DEFLATED)])
def test_zip_handoff_preserves_verified_study_only(space, tmp_path, prefix, compression):
    demo(tmp_path / "source")
    source = Project(tmp_path / "source")
    receipt = handoff(source, tmp_path / "copy")
    (source.path / ".env").write_text("private")
    (source.root / "debug").write_text("irrelevant")
    (source.root / "decisions/.lock").write_text("")
    data = packed(source, prefix=prefix, compression=compression)
    identity = space.import_zip(data, receipt["sha256"])
    result = space.get(identity)
    assert verify(result, receipt["sha256"]) == receipt
    assert result.decisions.queue() == source.decisions.queue()
    assert not (result.path / ".env").exists()
    assert not (result.root / "debug").exists()
    assert not (result.root / "decisions/.lock").exists()
    second = space.import_zip(data)
    assert second != identity and len(space.list()) == 2


def test_mounted_project_import_checks_digest_before_publication(space, tmp_path):
    source = Project.init(tmp_path / "mounted")
    receipt = handoff(source, tmp_path / "check")
    for expected in ("", "0" * 64):
        with pytest.raises(ValueError):
            space.import_project(source, expected)
        assert not list(space.root.iterdir())
    copied = space.get(space.import_project(source, receipt["sha256"]))
    source.path.rename(tmp_path / "offline")
    assert verify(copied, receipt["sha256"]) == receipt


@pytest.mark.parametrize("name", ["../outside", "/absolute", "dir//file", "dir/./file",
                                   "a\\b", "C:/data", "other/.trialweft/.gitignore",
                                   ".trialweft/Project.json", ".trialweft/decisions/bad"])
def test_invalid_zip_member_discards_entire_upload(space, tmp_path, name):
    source = Project.init(tmp_path / "outside")
    with pytest.raises(ValueError):
        space.import_zip(packed(source, extra=[(name, b"bad")]))
    assert not list(space.root.iterdir())


def test_bad_archive_nonregular_members_and_tampering(space, tmp_path):
    source = Project.init(tmp_path / "old")
    data = tmp_path / "data"
    data.write_text("evidence")
    source.datasets.save("results", data)
    link = ZipInfo("alias")
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with pytest.raises(ValueError):
        space.import_zip(packed(source, extra=[(link, b"target")]))
    with pytest.raises(ValueError):
        space.import_zip(BytesIO(b"not a ZIP"))
    with pytest.raises(ValueError, match="inventory"):
        space.import_zip(packed(source), expected="0" * 64)
    next((source.root / "datasets/objects").iterdir()).write_bytes(b"tampered")
    with pytest.raises(ValueError):
        space.import_zip(packed(source))
    assert not list(space.root.iterdir())


@pytest.mark.parametrize("cap", ["MAX_UPLOAD", "_MAX_EXPANDED", "_MAX_ENTRIES"])
def test_zip_upload_limits(space, tmp_path, monkeypatch, cap):
    source = Project.init(tmp_path / "source")
    monkeypatch.setattr("trialweft.workspace." + cap, 1)
    with pytest.raises(ValueError):
        space.import_zip(packed(source))
    assert not list(space.root.iterdir())


def test_render_failure_does_not_publish(space, tmp_path, monkeypatch):
    source = Project.init(tmp_path / "study")

    def cannot_render(project):
        assert project.path.parent.parent == space.root
        assert not space.list()
        raise KeyError("bad record")

    monkeypatch.setattr("trialweft.report.render", cannot_render)
    with pytest.raises(ValueError, match="cannot be displayed"):
        space.import_zip(packed(source))
    assert not list(space.root.iterdir())
