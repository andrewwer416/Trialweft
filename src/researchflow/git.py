"""Local Git reads and controlled operations for fixture repositories."""

import os
import subprocess
from pathlib import Path
from tempfile import TemporaryFile


LOCAL_OBJECT_ENV = {
    "GIT_ALLOW_PROTOCOL": "",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_LITERAL_PATHSPECS": "1",
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_NO_REPLACE_OBJECTS": "1",
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_TERMINAL_PROMPT": "0",
}


def local_objects(repo: Path, *args: str, limit: int, input_bytes: bytes = b"") -> bytes:
    """Read bounded local Git objects with transport and replacement disabled."""
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(LOCAL_OBJECT_ENV)
    with TemporaryFile() as output:
        try:
            result = subprocess.run(["prlimit", f"--fsize={limit + 1}", "--", "git", "-C", str(repo), *args],
                                    env=env, input=input_bytes, stdout=output, stderr=subprocess.DEVNULL,
                                    timeout=15, check=False)
        except subprocess.TimeoutExpired:
            raise ValueError("Local Git object read exceeded its time bound") from None
        output.seek(0)
        data = output.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Local Git object read exceeded its byte bound")
    if result.returncode:
        raise ValueError("The requested Git objects are unavailable in the configured local repository")
    return data


def git(repo: Path, *args: str) -> str:
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    # Never let surrounding Git environment select a different repository.
    for key in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR"):
        env.pop(key, None)
    result = subprocess.run(["git", "-C", str(repo), *args], env=env, text=True,
                            capture_output=True, timeout=15, check=False)
    if result.returncode:
        raise ValueError(f"Local Git {args[0]} failed ({result.returncode})")
    return result.stdout.strip()
