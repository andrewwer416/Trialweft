"""Tiny offline retrieval example. All documents and outcomes are synthetic."""

from pathlib import Path
from tempfile import TemporaryDirectory

from researchflow.hashing import canonical, read_json

from .project import Project


def demo(path: Path) -> dict:
    """Compute measured recall from a pinned toy ranking, then keep the baseline."""
    path.mkdir(mode=0o700, parents=True, exist_ok=False)
    project = Project.init(path, name="Evidence retrieval")
    # Each case is a fixed query scenario, with relevant document IDs and ranked results.
    cases = [
        {"seed": 11, "required": ["a", "b"], "baseline": ["a", "b", "x"], "candidate": ["a", "b", "x"]},
        {"seed": 22, "required": ["b", "c"], "baseline": ["c", "b", "x"], "candidate": ["b", "x", "c"]},
        {"seed": 33, "required": ["c", "d"], "baseline": ["c", "x", "a"], "candidate": ["d", "x", "c"]},
        {"seed": 44, "required": ["d", "e"], "baseline": ["e", "d", "x"], "candidate": ["d", "e", "x"]},
    ]
    with TemporaryDirectory() as tmp:
        source = Path(tmp) / "rankings.json"
        source.write_bytes(canonical(cases[:3]))
        first = project.datasets.save("rankings", source, message="Initial three queries")
        source.write_bytes(canonical(cases))
        final = project.datasets.save("rankings", source, parents=(first["id"],),
                                      message="Add a fourth query", metadata={"split": "development"})
        restored = Path(tmp) / "restored"
        project.datasets.restore(final["id"], restored)
        rows = read_json((restored / source.name).read_bytes())
    plan = project.experiments.plan(
        "Does a larger retrieval pool improve the final ranking?",
        inputs={"development": final["id"]}, metric="recall_at_2",
        seeds=[row["seed"] for row in rows], settings={"unit": "query", "k": 2, "synthetic": True},
    )
    for row in rows:
        for arm in ("baseline", "candidate"):
            with project.experiments.run(plan["id"], arm, seed=row["seed"], code_dir=path) as run:
                relevant = set(row["required"])
                run.log_metric("pool_coverage", int(relevant.issubset(row[arm])))
                run.log_metric("recall_at_2", int(relevant.issubset(row[arm][:2])))
    decision = project.decisions.record(
        plan["id"], disposition="retain",
        rationale="The candidate found both documents for all four queries, but returned both in the top two "
                  "for only two queries. The baseline succeeded on three.",
        follow_up="Inspect the two queries where a distractor displaced a relevant document.",
    )
    return {**project.status(), "path": str(path.resolve()), "plan_id": plan["id"],
            "decision_id": decision["id"], "disposition": decision["disposition"],
            "dataset_diff": project.datasets.diff(first["id"], final["id"])}
