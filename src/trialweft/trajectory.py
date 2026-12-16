"""Read bounded local Git ancestry and prepare independent, pinned code copies."""

from collections import defaultdict
from hashlib import new as new_hash
from io import BytesIO
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile
import zlib

from researchflow.datasets import _rename_new
from researchflow.git import LOCAL_OBJECT_ENV
from .graph_documents import _CREDENTIAL

_COMMITS = 2000
_BRANCHES = 128
_MIB = 1024 * 1024
_ENTRIES = 10000
_BYTES = 128 * _MIB
_OID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


def _git(repo, *args, limit=2 * _MIB, stdin=b""):
    """No inherited Git directory, config, hooks, credentials or transport."""
    cmd = ["prlimit", f"--fsize={limit + 1}", "--", "git", "-C", str(repo),
           "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
           "-c", "core.untrackedCache=false", "-c", "core.pager=cat",
           "-c", "protocol.allow=never", *args]
    env = {**LOCAL_OBJECT_ENV, "PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C",
           "GIT_ATTR_NOSYSTEM": "1", "GIT_GRAFT_FILE": "/dev/null"}
    with TemporaryFile() as output:
        try:
            result = subprocess.run(cmd, input=stdin, stdout=output, stderr=subprocess.DEVNULL,
                                    env=env, timeout=30, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError("Local Git operation failed. Check Git, Linux prlimit and repository access") from None
        output.seek(0)
        data = output.read(limit + 1)
    if result.returncode or len(data) > limit:
        raise ValueError("Local Git data unavailable or over the read limit")
    return data


def _plain(path):
    path = Path(path).absolute()
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("Use paths without symbolic links")
    return path.resolve()


def _root(path):
    repo = _plain(path)
    marker = repo / ".git"
    if marker.is_symlink() or not (marker.is_dir() or marker.is_file()):
        raise ValueError("No Git worktree root here")
    result = _git(repo, "rev-parse", "--path-format=absolute", "--show-toplevel",
                  "--git-common-dir", "--show-object-format", "--is-shallow-repository")
    parts = result.decode().splitlines()
    if len(parts) != 4 or parts[0] != str(repo) or parts[2] not in ("sha1", "sha256"):
        raise ValueError("Select the exact root of a supported Git worktree")
    common = _plain(parts[1])
    if (common / "info/grafts").exists():
        raise ValueError("Legacy Git grafts require manual ancestry review")
    config = _git(repo, "config", "--name-only", "--list", "-z").lower().split(b"\0")
    if any(k == b"extensions.partialclone" or k.endswith(b".promisor") for k in config):
        raise ValueError("Materialize a full local repository before reading a partial clone")
    return repo, common, parts[2], parts[3] == "true", config


def _heads(repo):
    raw = _git(repo, "for-each-ref", "--sort=refname", f"--count={_BRANCHES + 1}",
               "--format=%(objectname) %(refname:strip=2)", "refs/heads/")
    if len(raw.splitlines()) > _BRANCHES:
        raise ValueError(f"Select a repository with at most {_BRANCHES} local branches")
    heads = {}
    for line in raw.decode().splitlines():
        oid, _, branch = line.partition(" ")
        if not _OID.fullmatch(oid) or not 0 < len(branch) <= 255 or not branch.isprintable() or _CREDENTIAL.search(branch):
            raise ValueError("Review unsupported or sensitive local Git branch names")
        heads[branch] = oid
    # Include detached work but never claim that it belongs to a named branch.
    head = _git(repo, "rev-parse", "--revs-only", "--no-flags", "HEAD").decode().strip()
    if head and not _OID.fullmatch(head):
        raise ValueError("Ambiguous local HEAD")
    return heads, head


def history(root: Path) -> dict:
    """Branches denote current reachability. They are not historical run assignments."""
    issues = []
    result = {"commits": [], "heads": {}, "dirty": None, "issues": issues}
    try:
        repo, _, _, shallow, config = _root(root)
        heads, head = _heads(repo)
        tips = sorted(set(heads.values()) | ({head} if head else set()))
        if not tips:
            issues.append("No local Git commits")
            return result
        if shallow:
            issues.append("Shallow repository. Parent lists at its boundaries are incomplete")
        if not head:
            issues.append("No current HEAD commit")
        elif head not in heads.values():
            issues.append("HEAD is outside the tips of local branches")
        raw = _git(repo, "rev-list", "--topo-order", "--parents", f"--max-count={_COMMITS + 1}",
                   *tips, "--").decode().splitlines()
        if len(raw) > _COMMITS:
            issues.append(f"History truncated at {_COMMITS} commits. Earlier parents may be absent")
        reachable = defaultdict(set)
        for branch, oid in heads.items():
            reachable[oid].add(branch)
        commits = []
        for line in raw[:_COMMITS]:
            oid, *parents = line.split()
            if not all(_OID.fullmatch(value) for value in [oid, *parents]):
                raise ValueError("Git returned an unsupported commit identity")
            names = reachable[oid]
            commits.append({"id": oid, "parents": parents, "branches": sorted(names)})
            for parent in parents:
                reachable[parent].update(names)
        dirty = None
        # Even read-only status can run configured filters or a filesystem monitor.
        if any(k.startswith(b"filter.") for k in config):
            issues.append("Working state unknown because repository filters are configured")
        else:
            try:
                dirty = bool(_git(repo, "status", "--porcelain=v1", "-z", "--no-ahead-behind",
                                  "--untracked-files=normal", "--ignore-submodules=all"))
            except ValueError:
                issues.append("Working state unknown because Git status was unavailable")
        if _heads(repo) != (heads, head):
            raise ValueError("Git tips changed during inventory. Retry after writers stop")
        if dirty:
            issues.append("Uncommitted or untracked changes. The current files may differ from every commit")
        result.update(commits=commits, heads=heads, dirty=dirty)
    except (UnicodeError, OSError):
        issues.append("Git history could not be read from this local path")
    except ValueError as error:
        issues.append(str(error))
    return result


def _tree(repo, commit):
    raw = _git(repo, "ls-tree", "-rtzl", commit, "--", limit=8 * _MIB)
    rows = []
    total = 0
    for item in raw.split(b"\0"):
        if not item:
            continue
        info, _, name = item.partition(b"\t")
        mode, kind, oid, size = info.decode("ascii").split()
        path = name.decode()
        parts = path.split("/")
        if (not _OID.fullmatch(oid) or len(rows) >= _ENTRIES or len(parts) > 64 or len(name) > 2048
                or not path.isprintable() or "\\" in path or ":" in path
                or any(p.casefold() in ("", ".", "..", ".git", ".trialweft") for p in parts)):
            raise ValueError("Unsafe or oversized Git tree")
        if mode == "040000" and kind == "tree":
            pass
        elif mode in ("100644", "100755") and kind == "blob" and size.isdigit():
            total += int(size)
            if total > _BYTES:
                raise ValueError("Pinned source exceeds 128 MiB")
        else:
            raise ValueError("Select regular committed files without symlinks or submodules")
        rows.append((mode, kind, oid, path))
    return rows, total


def _objects(repo, stage, algorithm, objects):
    """Copy only verified objects. Never run checkout filters or write into source storage."""
    batch = "".join(oid + "\n" for oid in objects).encode()
    stream = BytesIO(_git(repo, "cat-file", "--batch", stdin=batch, limit=_BYTES + 16 * _MIB))
    payloads = {}
    for expected, kind in objects.items():
        header = stream.readline().split()
        if len(header) != 3 or header[:2] != [expected.encode(), kind.encode()] or not header[2].isdigit():
            raise ValueError("Missing object or unexpected Git object type")
        data = stream.read(int(header[2]))
        material = kind.encode() + b" " + header[2] + b"\0" + data
        if stream.read(1) != b"\n" or new_hash(algorithm, material, usedforsecurity=False).hexdigest() != expected:
            raise ValueError("Git object verification failed")
        target = stage / ".git/objects" / expected[:2] / expected[2:]
        target.parent.mkdir(exist_ok=True)
        with target.open("xb") as f:
            f.write(zlib.compress(material))
        payloads[expected] = data
    return payloads


def isolate(root: Path, commit: str, destination: Path) -> dict:
    """Create an independent Git repository pinned to a full commit in a new directory."""
    repo, common, algorithm, _, _ = _root(root)
    target = _plain(destination)
    if (target.exists() or not target.parent.is_dir() or target.is_relative_to(repo)
            or target.is_relative_to(common) or ".trialweft" in target.parts or ".git" in target.parts):
        raise ValueError("Choose a new destination under an existing parent outside the source and metadata")
    if (not isinstance(commit, str) or not _OID.fullmatch(commit)
            or len(commit) != new_hash(algorithm, usedforsecurity=False).digest_size * 2):
        raise ValueError("Provide a full lowercase Git commit ID")
    if _git(repo, "cat-file", "-t", commit) != b"commit\n":
        raise ValueError("A commit is required")
    tree = _git(repo, "rev-parse", "--verify", commit + "^{tree}").decode().strip()
    if not _OID.fullmatch(tree):
        raise ValueError("Missing root tree")
    rows, total = _tree(repo, commit)
    objects = {commit: "commit", tree: "tree"}
    objects.update({oid: kind for _, kind, oid, _ in rows})
    with TemporaryDirectory(dir=target.parent) as temp:
        stage = Path(temp)
        _git(stage, "init", "--template=", "--initial-branch=trajectory", "--object-format=" + algorithm)
        payloads = _objects(repo, stage, algorithm, objects)
        for mode, kind, oid, name in rows:
            path = stage / name
            if kind == "tree":
                path.mkdir()
            else:
                data = payloads[oid]
                if data.startswith(b"version https://git-lfs.github.com/spec/"):
                    raise ValueError("Git LFS pointers require separate materialization and review")
                with path.open("xb") as f:
                    f.write(data)
                path.chmod(0o700 if mode == "100755" else 0o600)
        if b"\nparent " in payloads[commit].split(b"\n\n", 1)[0]:
            (stage / ".git/shallow").write_text(commit + "\n", encoding="ascii")
        _git(stage, "update-ref", "HEAD", commit)
        _git(stage, "read-tree", tree)
        if _git(stage, "rev-parse", "--verify", "HEAD").decode().strip() != commit:
            raise ValueError("Could not verify the isolated commit")
        _rename_new(temp, target)
    return {"directory": str(target), "commit": commit, "tree": tree, "branch": "trajectory",
            "files": sum(kind == "blob" for _, kind, _, _ in rows), "bytes": total, "history_depth": 1}


def register(commands):
    parser = commands.add_parser("trajectory", help="Inspect local Git history and isolate pinned code")
    actions = parser.add_subparsers(dest="action", required=True)
    inspect = actions.add_parser("history", help="Inspect commit ancestry and current local branch reachability")
    inspect.add_argument("repo", type=Path)
    copy = actions.add_parser("isolate", help="Prepare an independent, one-commit Git code directory")
    copy.add_argument("repo", type=Path)
    copy.add_argument("commit")
    copy.add_argument("destination", type=Path)


def execute(args):
    if args.action == "history":
        return history(args.repo)
    return isolate(args.repo, args.commit, args.destination)
