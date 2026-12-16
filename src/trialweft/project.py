"""A private local workspace separate from training data and code."""

import os
from pathlib import Path

from researchflow.datasets import Datasets
from researchflow.decisions import Decisions
from researchflow.experiments import Experiments
from researchflow.hashing import canonical, read_file, read_json

SCHEMA = "trialweft.project.v1"


def _name(value: str) -> str:
    if not isinstance(value, str) or not value.isprintable() or not value.strip() or len(value) > 100:
        raise ValueError("Choose a project name of 1–100 printable characters")
    return value.strip()


class Project:
    """Open a local project created by Project.init()."""

    def __init__(self, path: str | Path = "."):
        self.path = Path(path).resolve()
        self.root = self.path / ".trialweft"
        if self.root.is_symlink() or not self.root.is_dir():
            raise ValueError("No local project here. Run trialweft init or specify --project PATH")
        doc = read_json(read_file(self.root / "project.json", limit=4096))
        if not isinstance(doc, dict) or doc.get("schema_version") != SCHEMA:
            raise ValueError("Unsupported project format")
        self.name = _name(doc["name"])
        self.datasets = Datasets(self.root)
        self.experiments = Experiments(self.root)
        self.decisions = Decisions(self.root)

    @classmethod
    def init(cls, path: str | Path = ".", *, name: str | None = None) -> "Project":
        path = Path(path).resolve()
        title = _name(path.name if name is None else name)
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        root = path / ".trialweft"
        try:
            root.mkdir(mode=0o700)
        except FileExistsError:
            raise ValueError("A .trialweft directory already exists. Open the project without init") from None
        # A project can live inside a user's source checkout. Keep its data private by default.
        (root / ".gitignore").write_text("*\n", encoding="utf-8")
        with (root / "project.json").open("xb") as out:
            out.write(canonical({"schema_version": SCHEMA, "name": title}))
            out.flush()
            os.fsync(out.fileno())
        return cls(path)

    def status(self) -> dict:
        return {"name": self.name, "dataset_versions": len(self.datasets.list()),
                "plans": len(self.experiments.plans()), "runs": len(self.experiments.runs()),
                "decisions": len(self.decisions.list())}
