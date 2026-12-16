"""Operator-authored project goals and scientific organization, independent of Git ancestry."""

import os
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from .hashing import read_file, read_json
from .mcp_config import ProjectId, StrictModel, Text

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class Trajectory(StrictModel):
    title: Title
    parent: ProjectId | None = None


class ResearchProject(StrictModel):
    title: Title
    goals: list[Text] = Field(min_length=1, max_length=12)
    goal_source: Text | None = None
    trajectories: dict[ProjectId, Trajectory] = Field(min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_tree(self):
        for key in self.trajectories:
            seen = set()
            while key is not None:
                if key not in self.trajectories or key in seen:
                    raise ValueError("Each parent must belong to the project and cycles are prohibited.")
                seen.add(key)
                key = self.trajectories[key].parent
        return self


class ProjectMap(StrictModel):
    schema_version: Literal["researchflow.projects.v1"]
    projects: dict[ProjectId, ResearchProject] = Field(max_length=128)

    @model_validator(mode="after")
    def validate_ids(self):
        used = set(self.projects)
        for project in self.projects.values():
            if used.intersection(project.trajectories):
                raise ValueError("Use distinct project and trajectory IDs across the workspace.")
            used.update(project.trajectories)
        return self

    @classmethod
    def load(cls, workspace: Path) -> "ProjectMap":
        path = workspace / "researchflow.projects.json"
        try:
            info = path.lstat()
        except FileNotFoundError:
            return cls(schema_version="researchflow.projects.v1", projects={})
        if path.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError("Use an operator-owned project map without shared write permissions.")
        return cls.model_validate(read_json(read_file(path)))
