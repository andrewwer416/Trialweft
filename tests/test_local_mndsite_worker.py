"""The optional renderer's file queue works without Docker or npm in unit tests."""

import importlib.util
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
from unittest.mock import MagicMock
import zipfile

import pytest


@pytest.fixture
def worker(tmp_path):
    script = Path(__file__).parents[1] / "docker/mndsite/mndsite_worker.py"
    spec = importlib.util.spec_from_file_location("worker", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.QUEUE = tmp_path / "queue"
    module.QUEUE.mkdir()
    module.ENGINE = tmp_path / "engine"
    module.ENGINE.mkdir()
    (module.ENGINE / "LICENSE").write_text("MIT License")
    return module


def enqueue(worker, base="/lab/research", **overrides):
    config = dict(content="./pages", components="./components", output="./dist", search=False)
    path = worker.QUEUE / ("0" * 32 + ".request")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("base.txt", base)
        archive.writestr("mndsite.yaml", json.dumps(config | overrides))
        archive.writestr("pages/index.mdx", "# Overview")
        archive.writestr("pages/demo/page.md", "# Hello")
        archive.writestr("components/Programs.jsx", "export default function Programs() {}")
    return path


@pytest.mark.parametrize("base", ["", "/lab/research"])
def test_consume_and_export(worker, base):
    job = enqueue(worker, base)
    workspaces = []

    def build(root, prefix):
        assert not job.exists() and not job.with_suffix(".result").exists()
        assert prefix == base and (root / "pages/demo/page.md").read_text() == "# Hello"
        workspaces.append(root)
        (root / "dist/_next").mkdir(parents=True)
        (root / "dist/index.html").write_text("Rendered")
        (root / "dist/_next/bundle.js").write_text("HTML assets")

    worker.build = build
    worker.poll()
    assert len(workspaces) == 1 and not workspaces[0].exists()
    assert list(worker.QUEUE.iterdir()) == [job.with_suffix(".result")]
    with zipfile.ZipFile(job.with_suffix(".result")) as result:
        assert sorted(result.namelist()) == ["MndSite-LICENSE.txt", "_next/bundle.js", "index.html"]
        assert result.read("MndSite-LICENSE.txt") == b"MIT License"
        assert result.read("index.html") == b"Rendered"


@pytest.mark.parametrize("extra", [
    "pages/../secret.md", "/pages/page.md", "components/other.jsx", ".env", "link", "binary",
    "oversize", "config", "base", "damaged",
])
def test_reject_before_build(worker, extra):
    job = enqueue(worker, base="/../wrong" if extra == "base" else "",
                  output="/render" if extra == "config" else "./dist")
    with zipfile.ZipFile(job, "a", zipfile.ZIP_DEFLATED) as archive:
        if extra == "link":
            entry = zipfile.ZipInfo("pages/link.md")
            entry.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(entry, "/private")
        elif extra == "oversize":
            archive.writestr("pages/big.md", b"a" * (16 * worker.MIB))
        elif extra == "binary":
            archive.writestr("pages/bad.md", b"\xff")
        elif extra not in ("config", "base", "damaged"):
            archive.writestr(extra, "private")
    if extra == "damaged":
        job.write_bytes(b"corrupt")
    worker.build = lambda *_: pytest.fail("invalid archive reached the compiler")
    worker.poll()
    assert list(worker.QUEUE.iterdir()) == [job.with_suffix(".error")]
    assert job.with_suffix(".error").read_bytes() == worker.ERROR


def test_timeout_stops_compiler_group_and_hides_logs(worker, monkeypatch):
    job = enqueue(worker)
    child = MagicMock(pid=1234)
    child.wait.side_effect = subprocess.TimeoutExpired("private", 180)
    launch = MagicMock()
    launch.return_value.__enter__.return_value = child
    kill = MagicMock()
    monkeypatch.setattr(subprocess, "Popen", launch)
    monkeypatch.setattr(os, "killpg", kill)
    monkeypatch.setenv("DEPLOY_TOKEN", "private")
    worker.poll()
    child.wait.assert_called_once_with(timeout=180)
    kill.assert_called_once_with(1234, signal.SIGKILL)
    env = launch.call_args.kwargs["env"]
    assert "DEPLOY_TOKEN" not in env
    assert env["NEXT_TELEMETRY_DISABLED"] == "1"
    assert env["BASE_PATH"] == "/lab/research"
    assert launch.call_args.kwargs["start_new_session"]
    assert job.with_suffix(".error").read_bytes() == b"MndSite render failed."


def test_reject_unsafe_or_large_output(worker, tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    index = dist / "index.html"
    index.symlink_to(worker.ENGINE / "LICENSE")
    with pytest.raises(ValueError):
        worker.package(dist)
    index.unlink()
    with index.open("wb") as file:
        file.truncate(48 * worker.MIB)
    with pytest.raises(ValueError):
        worker.package(dist)


def test_expire_only_old_queue_entries(worker):
    job = enqueue(worker)
    unrelated = worker.QUEUE / "unrelated.request"
    unrelated.touch()
    for file in (job, unrelated):
        os.utime(file, (0, 0))
    recent = job.with_suffix(".result")
    recent.touch()
    worker.poll()
    assert set(worker.QUEUE.iterdir()) == {unrelated, recent}
