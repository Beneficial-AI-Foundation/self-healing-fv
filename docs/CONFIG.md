# Target config reference (`targets/<name>.toml`)

Every key a target config can hold: its type, its default, which code reads it, and what goes wrong if it is wrong. One file per target repo (DESIGN.md §3.5). To add a repo, start with [ONBOARDING.md](ONBOARDING.md); the shipped configs in [`targets/`](../targets/) are worked examples, with comments on why each value is what it is.

Conventions:
- **Paths** in `[protected]`, `[[copies]]`, `source_roots` and `[bump]` are relative to the **Lake project** (the directory with `lakefile.*` and `lean-toolchain`), not to the repo root, unless the key says otherwise. A path ending in `/` covers everything under it.
- **Required** means a run stops with a Python `KeyError` (or the gate with `gate-unavailable`) if it is missing; nothing checks the file up front except `shfv doctor`'s layout check (section 11).
- **Who reads it:** *gate* = `gates/` (the trusted core); *pipeline* = `shfv repair`; *live* = `shfv live-select` (`pr-repair.yml`, `live.yml`); *comment* = `shfv comment`; *bump* = `shfv bump` and `toolchain-bump.yml`.
- **The gate reads only `name`, `[lean]` and `[protected]`** (`gates/snapshot.py`, `GATE_CONFIG_SECTIONS`). Their hash is part of every snapshot, so changing them invalidates cached snapshots; the other sections do not.
- The config can say what to build and what to protect. It cannot loosen what the gate accepts (AGENTS.md).

The target's **name** (lowercase, `[a-z0-9-]`) is the file's stem (`targets/spqr.toml` is `spqr`). The same name must be a key in [`mining/repos.json`](../mining/repos.json), which live runs and the weekly update read to compute a change's cause (section 10).

## 1. Top level

| Key | Type | Default | Read by | What it is |
|---|---|---|---|---|
| `name` | string | required | gate (recorded in snapshots) | The target's name. Use the file's stem. |
| `github` | string `owner/name` | required | pipeline, live, bump, `doctor` | The target repo. Report links point there; live runs read its PRs and checks; `--repo` defaults to `~/baif/<name>`. Wrong: links to the wrong repo, and live selection reads another repo's checks. |

## 2. `[lean]`: what to build and what to audit

| Key | Type | Default | Read by | What it is; what breaks if wrong |
|---|---|---|---|---|
| `build_targets` | list of Lake targets | required | gate (G3 clean build), pipeline, bump | What `lake build` builds. Use the repo's own CI targets (usually Lake's `defaultTargets`). Too few: a broken module outside them goes unnoticed. |
| `root_modules` | list of module names | required | gate, pipeline, `doctor` | The audited modules are these plus every project module they import. Every statement and definition in them is frozen (G1). A root with no source file makes the gate refuse the tree (unless the snapshot allows absent roots, which is never the reference). Too few: statements outside the import closure are not frozen. |
| `source_roots` | list of directory prefixes | required | gate (snapshot cache key; audit), `doctor` | Directories whose `.lean` files are audited and hashed, e.g. `["Spqr/", "SrcTranslated/"]`. Must cover every directory in the roots' import closure, or a change there does not invalidate a cached snapshot. |
| `lean_num_threads` | int | 8 | gate, pipeline, bump | `LEAN_NUM_THREADS` for builds. Lower it to keep a laptop usable. |
| `check_modules` | list of module names | `[]` | gate, `doctor` | The repo's own checks that no root module imports and that fail whenever a proof is `sorry` (curve25519-dalek's `ForHumans.AxiomCheck`). Rules and risks: [CLI.md section 7, "Check modules"](CLI.md#check-modules); DESIGN.md §4.5. Unlisted: every live run ends in `gate-unavailable`. Listed wrongly: the gate refuses the tree, or (worse) tolerates a real check's failures while stubs remain. |
| `ci_fails_on_warnings` | bool | `false` | pipeline (live runs), bump, report | Set it when the repo's CI fails on warnings (`lake build --wfail`, or a check of the build log; a `declaration uses 'sorry'` warning is never counted). A live run then treats a proof that gives a new warning as broken and repairs it, the bump's build counts warnings as a failure, and the report lists the warnings no proof edit can fix (DESIGN.md §3.6). The gate does not read it. Unset where CI fails on warnings: the bot reports "all repaired" while the repo's CI fails. |
| `src_dirs` | table `library = "dir"` | `{}` | gate, pipeline | Where a Lake library's modules live, when its `srcDir` is not the project root (`{ Libsignal = "rust" }`). Usually not needed: the gate asks Lake (`lake env`, `LEAN_SRC_PATH`). Set it only if `doctor` says a root module has no file. |
| `repo_lean_root` | string | `""` (repo root) | pipeline, bump, report, comment | The Lake project's directory inside the repo (curve25519-dalek: `curve25519-dalek/lean`). The apply command in the PR comment gets `--directory=<it>`. Must equal `lean_root` in `mining/repos.json`. |
| `workspace_project` | string | `""` | gate | The Lake project's directory inside a gate workspace. Live runs and bumps put the whole repo in the workspace, so set it equal to `repo_lean_root`. Missing: "no root module has a source file in <workspace>". (SymCrypt's replays differ: their workspace holds the repo next to an Aeneas checkout.) |
| `build_timeout_minutes` | int | 90 | gate, pipeline | Per `lake build`. A slow repo on a small runner may need more. |
| `kernel_timeout_minutes` | int | 30 | gate (G5) | Per kernel re-check of a module. |
| `stmtcanon_timeout_minutes` | int | 30 | gate (G1) | Per statement-fingerprint run. |
| `stmtcanon_jobs` | int | 2 | gate | Modules fingerprinted at once when one name is declared in several modules. Changes time, not results. |

## 3. `[protected]`: files the bot may never edit (G0)

All three are lists of paths (files, or directories ending in `/`). The gate rejects any candidate that touches them, and the report sorts escalations by them.

| Key | Default | What belongs there |
|---|---|---|
| `extracted` | required (may be `[]`, e.g. a library with no Rust) | Aeneas output: `Funs.lean`, `Types.lean`, and anything else the extraction writes (`translation.json`, an umbrella module). The pipeline also uses it to tell the extraction's own `sorry` from the PR's. |
| `trusted_models` | `[]` | Hand-written models the proofs assume: `FunsExternal.lean`, `TypesExternal.lean`, axioms about Rust dependencies. A change to them is a trust change and goes to the audit. |
| `build_config` | `[]` | `lakefile.*`, `lean-toolchain`, `lake-manifest.json`, the Aeneas config and pin files, extraction scripts and patches, `.github/`, and repo-local copies of upstream code (section 4). |

Too little protected: the bot could edit extracted code or a model to make a proof go through (the gate's G1 still freezes statements and definitions in the audited modules, but not a file outside them). Too much: a proof file listed here can never be repaired.

## 4. `[[copies]]`: repo-local copies of upstream code (report only)

Optional, any number. The gate never reads it. When an escalated declaration sits in a protected file under `path`, the report names it as a copy, links the upstream file at the new pin, and, when upstream changed the failing call in one place, quotes that change. It stays an escalation: the bot never edits a protected file (decided 2026-12-07).

| Key | Type | What it is |
|---|---|---|
| `path` | string | The copy, a file or a directory ending in `/`. Also list it under `[protected] build_config`. |
| `upstream` | string | What it copies, in words ("Mathlib's header linter"). |
| `package` | string | The Lake package whose pin gives the upstream version (`mathlib`). |
| `url` | string | The upstream file, with `{rev}` replaced by that package's pin. |
| `note` | string, optional | The local changes to re-apply after re-copying. |

## 5. `[agent]`

| Key | Type | Default | What it is |
|---|---|---|---|
| `adapter` | `"claude-code"` or `"codex"` | `"claude-code"` | Which agent CLI repairs proofs (`shfv/agents/`). Keyless access (WIF) exists for `claude-code` only. `--agent` overrides. |
| `model` | string | required | The model id passed to the adapter (`claude-opus-5-5`). Give it a `[prices]` entry, or its cost is "unknown" and no dollar cap applies. `--model` overrides. |
| `tool_profile` | `"lsp"` or `"minimal"` | `"lsp"` | `lsp` gives the agent the Lean LSP MCP tools; an adapter that cannot meet the profile refuses to start. |

## 6. `[budget]` and `[budget.<adapter>]`

Caps are prototype guesses, the same in every shipped config. Cost is API-equivalent, from token counts at `[prices]`.

| Key | Type | Default | What it is |
|---|---|---|---|
| `per_theorem_usd` | number | none (the run's remainder) | Dollar cap per theorem, enforced inside a session by adapters that can (Claude Code). |
| `per_theorem_minutes` | number | required | Wall-clock cap per theorem; the process group is killed at the deadline. |
| `per_theorem_turns` | int | none | Turn cap per session. Claude Code counts model API calls, Codex agent messages. |
| `per_run_usd` | number | required when the model is priced | Dollar cap per run, checked between attempts. `--per-run-usd` and the workflows' `per_run_usd` input override it when set; the replay, live and PR-repair workflows leave it empty by default, so CI uses this value. The weekly bump passes its own (30). |
| `per_run_minutes` | number | required | One deadline for the whole run, from the start of preparation. |
| `attempts_per_theorem` | int | 2 | A second attempt starts fresh and is told why the first failed. |

`[budget.<adapter>]` (e.g. `[budget.codex]`) overrides these for one adapter; `false` turns a cap off. An adapter that cannot enforce a cap that is on (Codex: the turn cap, and a per-theorem dollar cap for a priced model) refuses to start unless `--allow-unenforced-caps`. The shipped configs set `per_theorem_turns = false` and `per_theorem_usd = false` under `[budget.codex]`.

None of these is a hard limit across runs. With keyless access, the Claude Console workspace's spend limit is ([ACTIONS.md](ACTIONS.md), "Keyless model access").

## 7. `[prices."<model>"]`

USD per million tokens, one table per model id. All five rates are needed, or the cost is "unknown": `input`, `output`, `cache_read`, `cache_write_5m`, `cache_write_1h`. `upper_bound = true` says the rates bound the true price from above (a model priced per request by prompt length, at its long-prompt rates); its cost is reported as "at most". Read by the pipeline only (`shfv/costs.py`). The source of the shipped prices is in `targets/dalek-lean-verify.toml`.

## 8. `[repair]` and `[replay]`

| Key | Type | Default | What it is |
|---|---|---|---|
| `[repair] sweep` | bool | `true` | Run the no-model sweep (fixed edits for "no goals", heartbeat timeouts, unsolved goals) before the agent. |
| `[replay] generated_base` | string | – | Generated cases only (SymCrypt): the base tree under the work directory. |

## 9. `[live]`: the PR bot and the silent live runs

Needed for `pr-repair.yml` (a repo's own PRs) and `live.yml` (silent runs from this repo).

| Key | Type | Default | Read by | What it is; what breaks if wrong |
|---|---|---|---|---|
| `enabled` | bool | `false` | `live.yml` only | Whether `live.yml`'s PR selection looks at this target. **`pr-repair.yml` ignores it**: a repo that calls the bot is in. |
| `lean_check` | string | required | live | The **check-run name** of the repo's Lean build on a commit (the job's `name:`, e.g. `Build Lean Project`), not the workflow's name. A PR is repaired only if this check failed or timed out on its head. Wrong: every PR is skipped with "no \"…\" check on this head". |
| `extraction_check` | string | none | live | The check-run name of the repo's extraction check (`Check Aeneas Extraction`). If set, a PR is repaired only if it passed on the head, so the extracted code matches the Rust. Unset: no such guard; set it whenever the repo has one. |
| `runner` | string | `"ubuntu-latest"` | `live.yml` only | Runner label for silent live runs. `pr-repair.yml` uses its caller's `runner` input instead. The larger runner `self-healing-fv` no longer serves this repo (ACTIONS.md, "Aeneas updates"). |
| `comment_header` | string | `"self-healing-fv"` | comment | Which sticky comment gets the Repair section. The default is the bot's own comment. Set it to the repo's own `marocchino/sticky-pull-request-comment` header (SPQR: `sorry-delta`) to share that comment. |

## 10. `[bump]`: the weekly Aeneas update

Only targets with a `[bump]` section are bumped (`toolchain-bump.yml`, `shfv bump`; DESIGN.md §9.7). Commands run in the Lake project, after the pin is written and `lake update aeneas` ran. They run the target's own code on a runner with model access, so only list commands from the target repo itself.

| Key | Type | Default | Read by | What it is |
|---|---|---|---|---|
| `aeneas_pin` | path | `"lakefile.toml"` | bump | Where the Aeneas **release tag** is pinned: a `lakefile.toml` with one `[[require]] name = "aeneas"` and a `rev`, or a file holding only the tag (dalek's `AENEAS_VERSION.txt`). A pin by commit or in a `lakefile.lean` is not supported. |
| `release_config` | path | none | bump | A YAML file whose release checks (commit, Charon commit, Lean version, Rust nightly, per-platform SHA-256) the bump rewrites from the release (libsignal-verify's `rust/aeneas-config.yml`). |
| `install` | list of commands | `[]` | bump | Install the new Aeneas and Charon (`["npm ci", "npm run aeneas-install"]`). |
| `extract` | list of commands | `[]` | bump | Re-extract (`["npm run aeneas-extract"]`). A failure here ends the run as `extraction-failed`. |
| `dependencies` | list of tables | `[]` | bump | Lake requires that must move with the new Lean before the build. `{package = "VCVio", lean_tag = true}`: an outside library, moved to its tag named after the new Lean (`v4.36.0`) if it exists. `{package = "EllipticCurve", target = "elliptic-curve"}`: a BAIF library with its own target config and `library = true`, bumped and repaired first. Anything else: `dependency-behind` (the PR body names what to move). |
| `library` | bool | `false` | bump, `toolchain-bump.yml` | This target is a library with no Aeneas (elliptic-curve): it is bumped only inside the run of a target that requires it, by moving `lean-toolchain` and Mathlib. |
| `runner` | string | `"ubuntu-latest"` | `toolchain-bump.yml` | Runner label for this target's bump. |
| `repair` | bool | `true` | `toolchain-bump.yml` | `false` stops the target after its build (`--no-repair`); its libraries are still repaired. |
| `repo` | `owner/name` | `github` | bump, `toolchain-bump.yml` | Bump another copy than `github` (none does now). |

## 11. Checking a config

```
uv run shfv doctor --config targets/<name>.toml --repo <clone>
```

It checks the tools (elan, lake, uv, the agent CLI, the Lean LSP MCP server for the `lsp` profile, git), the clone, and the **layout**: every tracked `.lean` file in the Lake project is sorted into audited, extracted, trusted model, build config, check module, unclassified or ignored. A ✗ means the gate would refuse the tree (a root module with no file, one top-level name in two source directories, a check module with no file or imported by a root); a ⚠ is a heuristic (an unclassified file the roots import, an audited `*External.lean` or `Funs.lean`, an audited file with an `axiom`, an unlisted file that inspects axioms). CLI.md section 7 has the full list.

It also checks the config itself: a `mining/repos.json` entry under the target's name whose `lean_root` equals `repo_lean_root` (✗ otherwise), `[live] lean_check` (✗ if `enabled`, else ⚠), a `[live]` or `[bump]` runner that no longer serves this repo (⚠), and a target config for each `[bump]` dependency with `target` (✗). It does not check the check names against the repo's CI, the `[bump]` commands, or `[prices]`. Check those by hand (ONBOARDING.md, sections 1 and 2), and run the live path once with `--no-agent` (ONBOARDING.md section 3).
