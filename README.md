# self-healing-fv

> **Work in progress.** This is a research prototype from the Beneficial AI Foundation (BAIF). The results so far are preliminary, and the code is not meant for production use.

Self-healing CI for verified Rust (Rust → Charon/Aeneas → Lean).

When Rust code, the Aeneas extractor, or the Lean toolchain changes, Lean proofs about the extracted code break. This project builds a CI bot that:

1. rebuilds the broken state (the existing proofs on the new extracted code);
2. tries cheap fixed edits first (the *sweep*, no model), then has an AI agent repair the remaining broken proofs, within cost and time budgets;
3. accepts a repair only if a model-free gate passes: no theorem statement changed, no new axioms or `sorry`, a clean rebuild, and a kernel re-check. On a live PR "changed" means changed by the bot, against the PR as written; the PR's own spec and trust changes are listed for a reviewer, not judged (docs/DESIGN.md §4.9);
4. otherwise escalates to a human with the evidence, for example when a statement would have to change.

LLMs propose, scripts enforce: the bot never edits a statement and never decides whether a spec change is acceptable.

**Status (2026-12-21):** early prototype. It runs in three ways:

- **On a target repo's own PRs, in shadow mode:** libsignal-verify since 2026-11-03, SparsePostQuantumRatchet-verify (SPQR) since 2026-11-16. The repo calls `pr-repair.yml`. When a PR's Lean build fails after a pin or extraction change, the bot writes a Repair section into one comment on the PR: what it fixed (with a patch to apply), and what needs a human. It never pushes. A PR that does not qualify gets nothing. Off for one PR: the `no-self-heal` label; for a repo: the variable `SELF_HEAL=off`.
- **The weekly Aeneas update** (`toolchain-bump.yml`, Mondays 02:41 UTC, first scheduled run 2026-12-21): for SPQR, libsignal-verify and upstream curve25519-dalek, it bumps the Aeneas pin on a branch, re-extracts, builds, repairs what broke, and comments the results on a tracking issue. It does not open PRs on the targets yet.
- **Replays of historical breaks**, on a laptop or one at a time on GitHub Actions, writing the report the bot would post.

The PR bot and the weekly update are set up to reach the model without a stored key (workload identity federation, docs/ACTIONS.md); manual replays in this repo still use a key secret. Each target repo is described by one config file (`targets/<repo>.toml`: build targets, protected files, agent, model, budgets, prices). Tracked in Linear as SCI-1706 (sub-issues SCI-1714 data, SCI-1715 repair loop, SCI-1717 GitHub Actions).

**Which doc?** Visitors: [docs/OVERVIEW.md](docs/OVERVIEW.md), or the [slide deck](docs/slides/self-healing-ci-2026-11.pdf) (Nov 2026 snapshot). Results so far: [docs/RESULTS.md](docs/RESULTS.md). Adding a repo (people and their agents): [docs/ONBOARDING.md](docs/ONBOARDING.md), with every config key in [docs/CONFIG.md](docs/CONFIG.md). Users: [docs/CLI.md](docs/CLI.md) and, on GitHub Actions, [docs/ACTIONS.md](docs/ACTIONS.md). Contributors: [docs/DESIGN.md](docs/DESIGN.md). Tools and agents reading the output: [docs/REPORT.md](docs/REPORT.md). Coding agents: [AGENTS.md](AGENTS.md).

## Quick start

Needs `elan`, `uv`, `claude` (Claude Code, logged in) and a local clone of the target repo. Full guide: [docs/CLI.md](docs/CLI.md).

```
uv sync
uv run shfv doctor                                       # check the setup
uv run shfv repair --case dalek-lean-verify/e65b46d0     # replay PR 782 end to end
```

The run writes `runs/<case>/<run id>/report.md` (the PR comment) and `report.json` (the run record).

The gate is a separate, model-free tool with no dependency on the rest:

```
uv run gate compare --config targets/dalek-lean-verify.toml --base B.json --broken K.json --candidate C.json --diff D.patch --out V.json
```

Tests, including the planted-violation tests for the gate: `uv run pytest` (builds a small Lean project).

## License

Apache-2.0. `gates/StmtCanon.lean` is adapted from [auto_verify_dalek](https://github.com/Beneficial-AI-Foundation/auto_verify_dalek) (MIT); its header carries the original notice.
