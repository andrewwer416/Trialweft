"""Offline worker for Trialweft-generated sites. Only Trialweft may submit jobs.

MDX and JSX are executable code. The queue is private to the two containers,
never a dropbox for uploaded sites or third-party projects.
"""

import io
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import tempfile
import time
import zipfile

ENGINE = Path("/engine")
QUEUE = Path("/render")
MIB = 1024 * 1024
MAX_FILES = 4096
BUILD_TIMEOUT = 180
JOB = re.compile(r"([0-9a-f]{32})\.(request|working|pending|error|result)")
SOURCE = re.compile(
    r"base\.txt|mndsite\.yaml|pages/index\.mdx|pages/(?:[a-z0-9-]+/)*[a-z0-9-]+\.md|components/Programs\.jsx"
)
ERROR = b"MndSite render failed."


def unpack(data, root):
    """Write a bounded, flat list of regular UTF-8 files into an empty directory."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if (len(archive.filelist) > MAX_FILES or
                sum(item.file_size for item in archive.filelist) > 16 * MIB):
            raise ValueError
        for item in archive.filelist:
            name = item.orig_filename
            if (len(name) > 512 or not SOURCE.fullmatch(name)
                    or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
                    or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                raise ValueError
            raw = archive.read(item)
            if b"\0" in raw:
                raise ValueError
            raw.decode("utf-8")
            path = root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            with path.open("xb") as out:
                out.write(raw)

    base = (root / "base.txt").read_text("ascii")
    if len(base) > 256 or not re.fullmatch(r"(?:/[A-Za-z0-9_-][A-Za-z0-9_.-]*)*", base):
        raise ValueError
    config = json.loads((root / "mndsite.yaml").read_text("utf-8"))
    if (config.get("content") != "./pages" or config.get("components") != "./components"
            or config.get("output") != "./dist" or "assets" in config
            or config.get("search") is not False or not (root / "pages/index.mdx").is_file()):
        raise ValueError
    return base


def build(root, base):
    # Give the compiler a fresh home and no inherited credentials. Bound Next's
    # worker pool even on hosts reporting hundreds of CPUs to the container.
    env = {
        "PATH": os.environ["PATH"], "HOME": str(root), "BASE_PATH": base,
        "NEXT_TELEMETRY_DISABLED": "1", "CIRCLE_NODE_TOTAL": "3",
        "RAYON_NUM_THREADS": "2", "CI": "1",
    }
    with subprocess.Popen(
        ["node", str(ENGINE / "scripts/cli.js"), "build"], cwd=root,
        env=env, start_new_session=True, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ) as child:
        try:
            if child.wait(timeout=BUILD_TIMEOUT):
                raise ValueError
        except subprocess.TimeoutExpired:
            os.killpg(child.pid, signal.SIGKILL)
            raise


def package(dist):
    index = dist / "index.html"
    if dist.is_symlink() or not index.is_file() or not index.lstat().st_size:
        raise ValueError
    size = 0
    result = io.BytesIO()
    with zipfile.ZipFile(result, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(ENGINE / "LICENSE", "MndSite-LICENSE.txt")
        size += archive.filelist[0].file_size
        for file in dist.rglob("*"):
            metadata = file.lstat()
            if stat.S_ISDIR(metadata.st_mode):
                continue
            name = file.relative_to(dist).as_posix()
            size += metadata.st_size
            if (not stat.S_ISREG(metadata.st_mode) or size > 48 * MIB or len(archive.filelist) >= MAX_FILES
                    or name == "MndSite-LICENSE.txt" or len(name) > 512
                    or not re.fullmatch(r"[A-Za-z0-9_.\[\]/-]+", name)):
                raise ValueError
            archive.write(file, name)
    if result.tell() > 16 * MIB:
        raise ValueError
    return result.getvalue()


def process(request):
    claimed = request.with_suffix(".working")
    try:
        request.replace(claimed)
    except FileNotFoundError:
        return  # Cancelled by the client or already claimed.
    stage = "request validation"
    try:
        try:
            fd = os.open(claimed, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ValueError
                data = stream.read(8 * MIB + 1)
                if len(data) > 8 * MIB:
                    raise ValueError
        finally:
            claimed.unlink(missing_ok=True)
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            base = unpack(data, root)
            stage = "site compilation"
            build(root, base)
            stage = "archive generation"
            payload = package(root / "dist")
            suffix = ".result"
    except Exception as exc:
        # Never expose the source, filesystem paths or compiler diagnostics.
        reason = "timed out" if isinstance(exc, subprocess.TimeoutExpired) else "failed"
        print(f"MndSite {stage} {reason}.", flush=True)
        payload, suffix = ERROR, ".error"

    pending = request.with_suffix(".pending")
    try:
        with pending.open("xb") as stream:
            stream.write(payload)
        pending.replace(request.with_suffix(suffix))
    finally:
        pending.unlink(missing_ok=True)


def poll():
    for file in QUEUE.iterdir():
        match = JOB.fullmatch(file.name)
        if not match:
            continue
        try:
            if file.lstat().st_mtime < time.time() - 3600:
                file.unlink()
            elif match[2] == "request":
                process(file)
        except FileNotFoundError:
            # A client can time out and remove a queue entry at any time.
            continue
        except OSError:
            print("Cannot update the render queue. Check volume permissions and available space.", flush=True)


if __name__ == "__main__":
    os.umask(0o077)
    while True:
        poll()
        time.sleep(0.5)
