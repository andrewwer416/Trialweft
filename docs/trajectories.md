# Keep parallel research trajectories separate

A project can investigate dogs and cats simultaneously. Give each line of work its own question, inputs, study, run records, code directory and output directory. They can start from the same immutable model and dataset versions. Changing a file in a directory both processes read can change both experiments, even when their research records live on different branches.

## What each layer tracks

| Layer | What it records | What can still be shared |
| --- | --- | --- |
| Trialweft project | Dataset versions, plans, attempts and decisions under one `.trialweft` directory. Revising a study creates a new plan linked to the old one. | Multiple studies can refer to identical inputs. Code is captured as a best-effort Git identity and dirty flag at run start. Uncommitted edits are outside that identity. |
| Git code branch | A movable pointer to a code commit. An ordinary checkout has one active file tree. | Switching a branch in that checkout changes the files that running jobs may read. Two Git worktrees can still share refs and object storage. |
| XScientist research branch | In XScientist 0.1.5, `ResearchRepository.fork(name, from_ref=..., switch=True)` creates a research branch and switches the active research checkout by default. `switch=False` creates the branch without switching. | Switching reuses that directory. Research history and application code can have separate repositories. A research fork does not copy a separate code checkout, interpreter, model cache, database or results directory. |
| ResearchFlow project map | Operator-chosen trajectory IDs and optional parent IDs group related research under a goal. Parentage describes your scientific organization. | The map creates no directories and implies no Git merge. The native profile validates separate research worktree roots within the selected profile. Different entries can still point to the same code repository or storage. |
| Knowledge graph | Source aliases, retained evidence and typed relationships at a snapshot. | A link or common ancestor establishes a connection only. A combined graph exposes all selected sources to its readers. |

In a disposable XScientist check, two branches forked from the same checkpoint. Pending research changes blocked a switch. After checkpointing, the cats record appeared on the cats branch and the dogs record on the dogs branch. The same research directory changed contents on each switch. The existing snapshot import adapter checks the requested branch, expected head and checkpoint state. Those safeguards do not isolate running training jobs.

## Inspect an old checkout

Use Linux with Git and `prlimit` from util-linux. The commands were tested with Git 2.34.1 and 2.51.2. For native XScientist operations, use a Git version with the capabilities in the [prerequisites](../README.md). Work on an authorized, stable local checkout. The inventory trusts its Git metadata, including linked worktree paths. Review that metadata before using someone else's repository. A data-only folder can still contribute observations to legacy collection.

```bash
trialweft trajectory history /work/old-detector
```

- `heads` maps current local branch names to full commit IDs. `commits` includes the commit ID, its parent IDs and all local branches from which it is reachable today. A merge preserves both parents. The importer has no reliable way to identify which branch someone used at training time from ancestry alone.
- A detached HEAD outside the branch tips contributes its own history. Tags, remote-only refs, stashes, deleted branches and reflog history are outside the inventory unless their commits are reachable through the selected tips.
- `dirty` describes the current working files and index as seen by Git. Ignored files and submodule working changes are excluded. A null result means unknown, including when custom filters make the status probe unsafe. A clean state today does not prove that an earlier training run used clean code.
- Check `issues` before matching old results to commits. Missing Git metadata, unreadable history, unsupported branch names and unavailable tooling can return an empty history with an explanation. The traversal is bounded to 2,000 commits and 128 local branches. A truncated or shallow graph can lack earlier parents. A repository with more than 128 branches requires a narrower local input. Partial clones and grafted histories require separate review.
- A metric recorded on a branch named `dogs` may correspond to a commit that has since merged into `cats`. Leave the historical assignment unresolved until another source, such as the original launch record, identifies the code and data used.

## Prepare two independent code directories

Select the exact full lowercase commit for each branch from the inventory. Use a new directory for each line of work outside the source checkout. The example assumes both destination parents already exist and the variables contain the selected full IDs.

```bash
trialweft trajectory isolate /work/old-detector "$DOG_COMMIT" /work/dog-code
trialweft trajectory isolate /work/old-detector "$CAT_COMMIT" /work/cat-code
trialweft init /work/dog-research --name "Dog detector"
trialweft init /work/cat-research --name "Cat detector"
git -C /work/dog-code rev-parse HEAD
git -C /work/cat-code rev-parse HEAD
```

Each copy is a private independent Git repository. It starts on its own local branch named `trajectory` at the requested commit. It has one commit of history, no inherited remotes, no source hard links, no borrowed Git objects and no source hooks. With ancestors the copy is marked shallow. The original repository remains the authority for ancestry. Editing and committing the dog code leaves the cat files, cat branch tip and original checkout untouched. To transfer a selected change later, review it explicitly in a full development repository and create a new pinned copy from the resulting commit.

The copy uses verified Git object bytes and executable bits. It ignores dirty edits, local-only files, smudge filters, line-ending conversions and generated dependencies. A supplied commit must be present locally. Symlinks, submodules, standard Git LFS pointer files, embedded `.trialweft` directories, unsafe paths, more than 10,000 tree entries or more than 128 MiB of file bytes stop the copy. Additional time and metadata size bounds apply. An error leaves the destination unpublished. Inspect old code for credentials and dependencies before use. Treat this as a code copy, never an execution sandbox or a way to clone an XScientist evidence repository.

Point the runner at the corresponding code directory. For example, pass `code_dir=Path("/work/dog-code")` to the dog project's `experiments.run(...)` and launch the actual dog job from that directory. The SDK records the supplied checkout identity. It cannot prove which code a subprocess loaded. Commit intentional edits before collecting evidence. The manual CLI observation records the project checkout at entry time, so use the SDK when your code and notebook roots differ.

Set independent output and checkpoint paths, working directories, scratch space and writable caches. Explicitly pin shared data or weights and mount them read-only where possible. A shared mutable database or symlink elsewhere, process-wide environment, import path or hard-coded absolute output path can couple otherwise independent jobs. Use separate environments or containers when dependency isolation matters.

## Group the research

To group two existing native trajectories, put their distinct registered IDs under the same key in the operator's `researchflow.projects.json`. For example, a project can have two sibling trajectories and no parent.

```json
{
  "schema_version": "researchflow.projects.v1",
  "projects": {
    "animal-detector": {
      "title": "Animal detector",
      "goals": ["Measure per-species performance under the same evaluation protocol"],
      "trajectories": {
        "dog-study": {"title": "Dog detection"},
        "cat-study": {"title": "Cat detection"}
      }
    }
  }
}
```

For concurrent native work, map those IDs to independent research roots and independent code directories in the [native profile](profiles.md). The `trialweft init` directories above are local notebooks. They do not initialize native XScientist repositories. Simpler notebook-only projects need neither a native profile nor a project map. Add the two local notebook paths to the [knowledge catalog](knowledge.md) under separate aliases. Preserve both questions and the evidence behind any later consolidation.
