"""Typed arguments for the approved research operations."""

from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from .mcp_config import BranchName, CommitId, DigestId, ObjectId, ProjectId, RequestId, RunId, StrictModel, Text

PageSize = Annotated[int, Field(ge=1, le=20)]
Offset = Annotated[int, Field(ge=0, le=200)]
DiagnosticOffset = Annotated[int, Field(ge=0, le=1_000_000)]
EvidenceSet = Annotated[list[ObjectId], Field(min_length=1, max_length=128)]
Kind = Literal["question", "hypothesis", "research_plan", "experiment_attempt", "evidence", "claim", "review",
               "gate_decision", "context_snapshot", "metric", "reproduction", "source_snapshot"]
Mode = Literal["exact input recovery", "deterministic execution", "statistical replication", "observational repeatability"]


class ProjectArgs(StrictModel):
    project_id: ProjectId


class RefArgs(ProjectArgs):
    ref: CommitId


class ContextArgs(RefArgs):
    limit: PageSize = 8


class SearchArgs(RefArgs):
    kind: Kind
    query: Annotated[str, StringConstraints(max_length=120, strip_whitespace=True)] = ""
    offset: Offset = 0
    limit: PageSize = 10


class SearchProjectsArgs(StrictModel):
    query: Annotated[str, StringConstraints(min_length=1, max_length=240, strip_whitespace=True)]
    checkpoints: dict[ProjectId, CommitId] = Field(default_factory=dict, max_length=32)
    offset: Annotated[int, Field(ge=0, le=1000)] = 0
    limit: PageSize = 10


class RecoverCodeArgs(RefArgs):
    object_id: ObjectId
    file: Annotated[str, StringConstraints(min_length=1, max_length=400)]


class DiffArgs(ProjectArgs):
    before: CommitId
    after: CommitId
    offset: DiagnosticOffset = 0
    limit: PageSize = 20


class MergeArgs(ProjectArgs):
    source_ref: CommitId
    target_ref: CommitId


class ReviewArgs(RefArgs):
    level: Literal["trace", "replay", "verify"] = "trace"
    offset: DiagnosticOffset = 0
    limit: PageSize = 20


class CompareArgs(RefArgs):
    plan_id: ObjectId
    baseline: list[DigestId] = Field(min_length=1, max_length=16)
    candidate: list[DigestId] = Field(min_length=1, max_length=16)


class PromoteArgs(RefArgs):
    recipe_id: ProjectId
    candidate_sha: CommitId
    target: BranchName


class PublishArgs(ProjectArgs):
    manifest_sha256: DigestId


class WriteArgs(ProjectArgs):
    expected_head: CommitId
    expected_branch: BranchName
    request_id: RequestId


class BranchArgs(WriteArgs):
    name: BranchName
    from_ref: CommitId
    switch: bool = True


class ProtocolDraft(StrictModel):
    evaluation_id: DigestId
    metric: Text
    metric_version: Text
    units: Text
    direction: Literal["higher", "lower"]
    aggregation: Literal["mean"] = "mean"
    selection: Literal["last_step", "fixed_step"] = "last_step"
    step: int | None = None
    min_replicates: Annotated[int, Field(ge=1, le=16)] = 3
    design: Literal["paired", "unpaired"] = "paired"
    budget: Text
    reproduction_mode: Mode
    input_type: Literal["immutable_file_manifest", "runtime_simulation", "dvc_dataset"]
    input_identity: DigestId
    baseline_code_sha: CommitId


class PlanArgs(WriteArgs):
    hypothesis_id: ObjectId
    summary: Text
    protocol: ProtocolDraft
    narrative_after_runs: Annotated[int, Field(ge=1, le=128)] | None = None


class BindArgs(WriteArgs):
    run_id: RunId
    plan_id: ObjectId
    hypothesis_id: ObjectId


class SyncArgs(WriteArgs):
    attempt_id: ObjectId


class FindingArgs(WriteArgs):
    statement: Text
    scope: Text
    limitations: list[Text] = Field(default_factory=list, max_length=5)
    evidence_ids: EvidenceSet


class EvidenceDisposition(StrictModel):
    evidence_id: ObjectId
    category: Literal["control", "contrary", "excluded", "contextual"]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class DispositionArgs(WriteArgs):
    claim_id: ObjectId
    plan_id: ObjectId
    observations: list[EvidenceDisposition] = Field(min_length=1, max_length=128)


class CheckpointArgs(WriteArgs):
    summary: Text


class ConcludeArgs(WriteArgs):
    plan_ids: list[ObjectId] = Field(min_length=1, max_length=16)
    generator: Literal["auto", "llm", "template"] = "auto"
    previous_id: ObjectId | None = None
    feedback: Text | None = None


class NarrativesArgs(RefArgs):
    object_id: Annotated[str, StringConstraints(pattern=r"^(?:hist-[0-9a-f]{64}-)?rso-[0-9a-f]{16}$")] | None = None
    native_only: bool = False
    offset: DiagnosticOffset = 0
    limit: Annotated[int, Field(ge=1, le=3)] = 1
