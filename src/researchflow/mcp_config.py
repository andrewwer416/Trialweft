"""Operator-owned project and profile configuration for the stdio service."""

from dataclasses import dataclass, replace
from pathlib import Path
import re

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from typing import Annotated, Literal

from .adapters.mlflow import TrackingConfig
from .git import git
from .hashing import read_file, read_json, safe_relative

ProjectId = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")]
WriteTool = Literal["research_branch", "research_plan", "research_bind_run", "research_sync",
                    "research_record_finding", "research_record_disposition", "research_checkpoint", "research_conclude"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class PromotionRecipe(StrictModel):
    inputs: str
    context: str
    bundle: str
    project_config: str | None = None


class Layout(StrictModel):
    research_repo: str
    store: str
    tracking_config: str | None = None
    code_repo: str | None = None
    receipts: str | None = None
    promotions: dict[ProjectId, PromotionRecipe] = Field(default_factory=dict, max_length=16)


class Profile(StrictModel):
    projects: list[ProjectId] = Field(min_length=1, max_length=32)
    writes: dict[ProjectId, list[WriteTool]] = Field(default_factory=dict, max_length=32)


class Config(StrictModel):
    schema_version: Literal["researchflow.mcp-config.v1"]
    workspace_root: str
    projects: dict[ProjectId, Layout] = Field(min_length=1, max_length=32)
    profiles: dict[ProjectId, Profile] = Field(min_length=1, max_length=16)


@dataclass(frozen=True)
class Project:
    project_id: str
    root: Path
    layout: Layout
    writes: frozenset[str]
    worktrees: tuple[Path, ...] = ()
    tracking_bytes: bytes | None = None

    def path(self, name: str | None) -> Path:
        if name is None:
            raise ValueError("The operator has not configured this capability")
        target = self.root / safe_relative(name)
        if target.resolve() != target:
            raise ValueError("Configured paths must stay in the workspace without symlinks")
        return target

    def worktree(self) -> Path:
        return self.path(self.layout.research_repo)

    def operator_path(self, name: str | None) -> Path:
        target = self.path(name)
        if any(target.is_relative_to(worktree) for worktree in self.worktrees):
            raise ValueError("MCP operator files, stores and receipts must be outside every configured worktree")
        return target


def load_projects(file: Path, profile_name: str) -> dict[str, Project]:
    config = Config.model_validate(read_json(read_file(file)))
    root = Path(config.workspace_root)
    if not root.is_absolute() or root.resolve() != root or not root.is_dir():
        raise ValueError("Use an existing absolute workspace root without symlinks")
    profile = config.profiles.get(profile_name)
    if (profile is None or len(set(profile.projects)) != len(profile.projects)
            or not set(profile.projects) <= config.projects.keys() or not profile.writes.keys() <= set(profile.projects)):
        raise ValueError("The selected MCP profile has invalid project permissions")
    if profile_name == "read-only" and profile.writes:
        raise ValueError("The default MCP profile cannot grant write permissions")
    definitions = {key: Project(key, root, layout, frozenset(profile.writes.get(key, ())))
                   for key, layout in config.projects.items()}
    worktrees = tuple(path for project in definitions.values()
                      for path in (project.worktree(), project.path(project.layout.code_repo)
                                   if project.layout.code_repo else None) if path is not None)
    for worktree in set(worktrees):
        if (not worktree.is_dir()
                or git(worktree, "rev-parse", "--is-inside-work-tree") != "true"
                or git(worktree, "rev-parse", "--show-toplevel") != str(worktree)):
            raise ValueError("MCP code and research paths must be exact Git worktree roots")
    if any(file.resolve().is_relative_to(worktree) for worktree in worktrees):
        raise ValueError("Keep the MCP profile configuration outside every configured worktree")
    result = {}
    for project_id in profile.projects:
        project = replace(definitions[project_id], worktrees=worktrees)
        layout = project.layout
        research = project.worktree()
        project.operator_path(layout.store)
        for field in (layout.receipts, layout.tracking_config):
            if field is not None:
                project.operator_path(field)
        if project.writes and layout.receipts is None:
            raise ValueError("Write profiles require a durable receipt directory")
        for recipe in layout.promotions.values():
            if layout.code_repo is None or layout.tracking_config is None:
                raise ValueError("Promotion recipes require configured code and MLflow tracking")
            for value in (recipe.inputs, recipe.context, recipe.bundle, recipe.project_config):
                if value is not None:
                    project.operator_path(value)
        if any(research.is_relative_to(prior.worktree()) or prior.worktree().is_relative_to(research)
               for prior in result.values()):
            raise ValueError("MCP projects require separate native worktrees")
        if layout.tracking_config is not None:
            tracking = read_file(project.operator_path(layout.tracking_config))
            TrackingConfig.from_bytes(tracking)
            project = replace(project, tracking_bytes=tracking)
        result[project_id] = project
    return result


OBJECT_PATTERN = r"^rso-[0-9a-f]{16}$"
COMMIT_PATTERN = r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$"
DIGEST_PATTERN = r"^[0-9a-f]{64}$"
RUN_PATTERN = r"^[0-9a-f]{32}$"
BRANCH_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,79}$"
ObjectId = Annotated[str, StringConstraints(pattern=OBJECT_PATTERN)]
CommitId = Annotated[str, StringConstraints(pattern=COMMIT_PATTERN)]
DigestId = Annotated[str, StringConstraints(pattern=DIGEST_PATTERN)]
RunId = Annotated[str, StringConstraints(pattern=RUN_PATTERN)]
BranchName = Annotated[str, StringConstraints(pattern=BRANCH_PATTERN)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1200)]
RequestId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")]


def valid_branch(name: str) -> bool:
    return bool(re.fullmatch(BRANCH_PATTERN, name) and ".." not in name and not name.endswith(".")
                and all(part and not part.startswith(".") and not part.endswith(".lock") for part in name.split("/")))
