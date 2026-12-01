# Python Environment / Dependency Audit

**Date:** 2026-12-01  
**Scope (owned):** `requirements*.txt`, `pyproject.toml`, `setup.py`, `dofus-network/requirements*.txt`, `tools/check_deps.py` (new), `recon/python_env_issues.md` (new)  
**Not modified:** core agent logic, runtime modules, tests, build scripts outside owned scope.

## Summary

- `python3 -m py_compile` passed for key tools checked: `check_autopilot.py`, `check_planner.py`, `check_planner2.py`, `tools/*.py`, `dofus-network/tools/*.py`, `tools/shipped_deps.py`, `tools/payload_audit.py`.
- `python tools/shipped_deps.py` reports **PASS**: runtime tier `numpy, requests`; AI tier `jax, joblib, onnxruntime, safetensors, scikit-learn, scipy, tokenizers, torch, transformers`; no missing/leaked deps.
- No `pyproject.toml` or `setup.py` exists at repo root (packaging metadata gap).
- Requirements files are mostly coherent but have cross-distro and consistency risks documented below.
- Many Python package directories are missing `__init__.py`; some are importable packages (`sim`, `net`, `dofus-network/tools`) and should be fixed by owners of those paths.
- `sys.path` mutation hacks are widespread (30+ occurrences) across core/tool modules; they make execution context-sensitive and fragile across distros/install layouts.
- Text-file `open()` calls without explicit `encoding=` exist in core code; this is a cross-distro/locale hazard (Windows default encodings differ).

## Environment Snapshot

```
Python 3.14.10 (linux)
numpy 2.5.5 (/usr/lib/python3.14/site-packages)
requests 2.34.2 (/usr/lib/python3.14/site-packages)
```

## Owned Files Audited

| File | Status | Notes |
|------|--------|-------|
| `requirements.txt` | OK | Runtime tier, minimal (`numpy`, `requests`). Owned/rewritten by `tools/shipped_deps.py --write`; header documents rationale. |
| `requirements-gate.txt` | OK with risks | Hand-maintained gate tier; includes `-r requirements.txt`, `jax[cpu]`, `scipy`, `onnx`, `onnxruntime`, `scikit-learn`, `joblib`, `psutil`, `pyyaml`, `tokenizers`, `pytest`, `pygitguardian`. |
| `requirements-ai.txt` | OK | Opt-in AI tier; matches `shipped_deps.py` AI tier. Contains dev/test deps `jax`, `scipy` as documented. |
| `dofus-network/requirements.txt` | Fixed (pin drift) | Had stale `numpy==2.5.4` while env/root reality is 2.5.5; updated to `numpy==2.5.5`. File is flagged by `tools/payload_audit.py` as contradictory/forbidden in payload (repo file may still exist, but should not be shipped). |
| `pyproject.toml` | Missing | No packaging/metadata/build-system declaration. Affects editable installs, tooling discovery, and reproducible env creation. |
| `setup.py` | Missing | No legacy setuptools entrypoint. Not required if pyproject is added, but absence means no standard install path. |
| `tools/check_deps.py` | Added | Lightweight dependency/env checker for requirements and import smoke checks. |

## Requirements Findings

### 1. Stale/conflicting pin in `dofus-network/requirements.txt` (fixed)
- **Evidence:** `dofus-network/requirements.txt` pinned `numpy==2.5.4`; installed environment has `numpy==2.5.5`; root `requirements.txt` leaves `numpy` unpinned. `tools/payload_audit.py` marks `dofus-network/requirements.txt` as forbidden in payload because it is a contradictory second requirements file.
- **Risk:** Installing the subdir requirements can downgrade/force-resolve a different numpy than the runtime tier expects; confusion over authoritative requirements file.
- **Action:** Updated pin to `numpy==2.5.5` to match observed runtime. Recommend consolidating on root `requirements.txt` / `requirements-ai.txt` / `requirements-gate.txt` as authoritative.

### 2. Multiple requirements tiers are intentional but easy to misuse
- **Evidence:** `requirements.txt` (runtime, setup.exe), `requirements-ai.txt` (opt-in, install-python-ai.bat), `requirements-gate.txt` (CI/gate), `dofus-network/requirements.txt` (local NetworkHealth note). `install-python-ai.bat` installs runtime then AI tier.
- **Risk:** Developers may install wrong file for their use case; distro CI may accidentally pull torch/CUDA via AI tier.
- **Recommendation:** Keep `requirements-gate.txt` for CI; document canonical commands in README/CONTRIBUTING. Avoid adding new deps outside `tools/shipped_deps.py` ownership model without updating it.

### 3. `requirements-gate.txt` contains `pygitguardian`
- **Evidence:** `requirements-gate.txt` line includes `pygitguardian`.
- **Risk:** Extra external dependency in gate env; can cause install/auth/network friction on clean Linux CI or restricted distros. Not obviously needed for offline gate checks.
- **Recommendation:** Confirm necessity; if only used for secret scanning in specific workflows, isolate to a dedicated security job/dependency group.

### 4. `jax[cpu]` vs `jax` split
- **Evidence:** `requirements-gate.txt` uses `jax[cpu]`; `requirements-ai.txt` uses `jax`.
- **Risk:** On Linux, plain `jax` may resolve to GPU-oriented wheels depending on resolver/platform; CPU-only CI should keep `jax[cpu]`. Conversely dev machines may want GPU.
- **Recommendation:** Keep split intentional; document it explicitly. Consider `jax[cpu]` marker guidance in pyproject optional dependencies when added.

### 5. No `pyproject.toml` / `setup.py`
- **Evidence:** `glob` found none; repo uses requirements files and ad-hoc scripts.
- **Risk:** No standard `pip install -e .`, no dependency metadata, no tool config centralization, harder reproducible distro packaging.
- **Recommendation:** Add minimal `pyproject.toml` (build-system + project metadata + optional dependency groups mirroring runtime/gate/ai). Defer until owners confirm package name/layout because `dofus-network/` has hyphen and is not a normal Python package name.

## Missing `__init__.py` / Package Layout

`git ls-files` shows package dirs with `__init__.py` under `dofus-network/advisor`, `agent`, `ai`, `combat`, `data`, `generated`, `knowledge`, `navigation`, `networkhealth`, `planning`, `storage`, `research`, etc. The following dirs contain Python files but lack `__init__.py` (sample):

| Directory | Contains `.py` | Import evidence | Risk |
|-----------|----------------|-----------------|------|
| `dofus-network/sim` | yes | imported as `from sim.*` in agent/tools/sim | High - package import relies on sys.path / implicit namespace behavior |
| `dofus-network/net` | yes | imported as `from net.orchestrator` in agent/run_brain/combat | High - same |
| `dofus-network/tools` | yes | imported as `from tools.*` in agent/tools tests | High - same; collides conceptually with root `tools/` |
| `dofus-network` | top-level dir | hyphenated name; not importable as `dofus-network` package | Medium - layout ambiguity |
| `tools` (root) | yes | mostly scripts; some imported? | Low/Medium - script dir, but missing init affects package-style execution |
| `scripts` | yes | script dir | Low |
| `agent`, `auth`, `capture`, `combat_shadow` (root) | yes | likely scripts/standalone | Medium - clarify intended package boundaries |

**Constraint:** I did not add missing `__init__.py` outside owned files. Owners should add `__init__.py` where package imports are intended, or move to explicit script entry points.

## `sys.path` Hacks (report only; core logic not modified)

Found 30+ `sys.path` insert/ manipulation occurrences. Examples:

- `dofus-network/advisor/cli.py:28-29` inserts project root.
- `dofus-network/advisor/repository.py:34`, `spells.py:26`, `test_combinatorial_optimizer.py:19-20`.
- `dofus-network/agent/serve.py:48-49`, `tool_dataset.py:41-42`, many tests.
- `dofus-network/agent/regression.py` contains multiple sys.path-sensitive checks and dynamic imports.

**Risk:** Behavior depends on CWD and invocation style (`python file.py` vs `python -m pkg.mod`). Breaks on distro packaging, editable installs, and isolated test runners. Also makes static analysis/tooling unreliable.

**Recommendation:** Standardize on package execution (`python -m ...`) from a defined project root, add proper packaging (`pyproject.toml`), and remove per-file sys.path bootstrapping over time.

## Encoding / Text I/O (report only)

Grep scan found text `open()` calls without explicit `encoding=` (noise filtered; needs manual review). Representative candidates from scan:

- `check_autopilot.py:2`, `check_planner.py:2`, `check_planner2.py:2` - `open(fp, 'r')` without encoding.
- Various core files use `open(..., "a+")`/text modes; some are binary/URL/file-descriptor cases and were false positives.

**Risk:** On Windows/non-UTF-8 locales, default encoding can cause `UnicodeDecodeError` or mojibake. Linux is usually UTF-8 but not guaranteed.

**Recommendation:** Use `encoding="utf-8"` for project text files; `encoding="utf-8", errors="replace"` only at boundaries where data is untrusted. Add a lint rule/check.

## Pathlib / OS Path Usage (report only)

`os.path.*` usage count: 58 occurrences (repo-wide grep). Mix of `os.path` and `pathlib.Path` exists. Not inherently broken, but inconsistent path handling increases cross-platform bugs (separators, cwd assumptions, symlinks).

**Recommendation:** Prefer `pathlib.Path` in new code; normalize path boundaries in IO layers. Avoid string concatenation for paths.

## Distro / Packaging Risks

- **Python 3.14 target reality:** files/comments mention 3.11-3.14/3.15 constraints; gate uses `setup-python` in CI. Wheels for heavy deps (torch/jax/scipy/onnxruntime) vary by Python version and distro.
- **Torch CPU/CUDA wheel selection:** `requirements-ai.txt` lists `torch`; Linux may pull large CUDA wheels unless index/extra is controlled.
- **Binary/embedded runtime assumptions:** installer/bat scripts assume Windows layout (`runtimes\python\python.exe`), while gate runs on Linux. Keep requirements platform-aware.
- **No lockfile:** unpinned runtime deps (`numpy`, `requests`) can drift across distros/time; gate/ai are partly pinned by transitive behavior.

## Commands Run (evidence)

```bash
python3 --version
python3 -m py_compile check_autopilot.py check_planner.py check_planner2.py
find tools -name '*.py' -not -path '*__pycache__*' | sort | while read f; do python3 -m py_compile "$f" || echo FAIL:$f; done
find dofus-network/tools -name '*.py' -not -path '*__pycache__*' | sort | while read f; do python3 -m py_compile "$f" || echo FAIL:$f; done
python3 tools/shipped_deps.py
python3 -m py_compile tools/shipped_deps.py tools/payload_audit.py
python3 -c "import numpy, requests; print(numpy.__version__, requests.__version__)"
```

Observed: py_compile checks passed (no FAIL lines), `shipped_deps` PASS, numpy 2.5.5, requests 2.34.2.

## Recommended Next Actions (owner follow-up)

1. Add minimal `pyproject.toml` with optional-dependency groups: `runtime`, `gate`, `ai`; confirm canonical package/module layout first.
2. Decide authoritative requirements source; deprecate or clearly label `dofus-network/requirements.txt`.
3. Add missing `__init__.py` for importable packages (`dofus-network/sim`, `dofus-network/net`, `dofus-network/tools`) after confirming intended import roots.
4. Replace `sys.path.insert` bootstraps with package-aware entry points / `PYTHONPATH`-free execution.
5. Add encoding lint/check for text `open()` calls.
6. Evaluate removing `pygitguardian` from default gate deps or isolating it.
7. Add a CI smoke job that runs `python tools/check_deps.py --requirements requirements-gate.txt --smoke` on Linux.
