🔖 [Documentation Home](../README.md) > [Contributing](README.md) > Releasing

# Releasing Zrb

Two jobs that share a version: what a release note says, and how the release reaches PyPI. A pull request carries no changelog entry. The maintainer writes one per release, in the release's own pull request, from the changes merged since the last tag: [Cutting a release](#cutting-a-release) is that procedure. Environment and tests are in the [Maintainer Guide](maintainer-guide.md).

## Table of Contents

- [Cutting a release](#cutting-a-release)
- [Changelog](#changelog)
  - [Writing an entry](#writing-an-entry)
  - [Collapsing (compaction)](#collapsing-compaction)
- [Publishing Zrb](#publishing-zrb)
  - [About `README.pypi.md`](#about-readmepypimd)
- [API Reference](#api-reference)
- [Related](#related)

---

## Cutting a release

A release is one pull request titled `Set X.Y.Z`, and everything a reader of the changelog needs is written there, by the maintainer, at release time:

1. **List what shipped.** Every commit on `main` since the last tag is one merged pull request:

   ```bash
   git fetch origin --tags
   git log --oneline "$(git describe --tags --abbrev=0 origin/main)"..origin/main
   ```

   Read each pull request's description, not just its title: it says what changed for the user, which is what the entry keeps.
2. **Pick the version.** A new setting, tool, command or public name is a minor (`X.Y+1.0`); fixes and changes behind an unchanged surface are a patch (`X.Y.Z+1`). An empty list means no release.
3. **Write the entry** in `docs/changelog/v<major>/X.Y.Z.md`, following [Writing an entry](#writing-an-entry): one bullet per change the reader acts on, not one per pull request. Add its line to `docs/changelog/README.md`, and collapse the minor that just aged out if this opens a new one ([Collapsing](#collapsing-compaction)).
4. **Bump the version** in `pyproject.toml`.
5. **Open `Set X.Y.Z`** with those three files, and say in its description which pull requests it covers. It goes through review and CI like any other change.
6. **Publish once it is merged:** [Publishing Zrb](#publishing-zrb) tags the merge commit with the version and pushes to PyPI and Docker.

---

## Changelog

The changelog lives under `docs/changelog/`:

| Path | Scope |
|------|-------|
| `README.md` | Index page listing every minor version with links. |
| `v2/` | Per-minor-version files for the 2.x line (e.g. `2.38.0.md`, `2.35.0-2.35.3.md`). |
| `v3/` | Per-minor-version files for the 3.x line (e.g. `3.0.0.md`). |
| `v4/` | Per-minor-version files for the 4.x line (e.g. `4.0.0-4.0.1.md`, `4.17.0.md`). |
| `v1.md` | Archive of the 1.x line (and the 1.0.0 rewrite from 0.x). |

### Writing an entry

Each release is a `## <version> (<Month D, YYYY>)` heading followed by one contiguous bullet list — no blank lines between entries:

```markdown
## 2.33.0 (June 6, 2026)

- **Feature: <Title>** (`path/to/module.py`, `test/path/to/test_module.py`): <what
  changed and why, past tense, anchored to concrete symbols>.
- **Fix: <Title>** (`path/to/module.py`): <the wrong behavior, then the new
  behavior>. Name the release that introduced it when fixing a shipped bug, so a
  reader can tell whether their version is affected.
```

- One flat `- **<Category>: <Title>** (`paths`): <prose>` bullet per change. No sub-bullets; a change too big for one bullet is usually two changes.
- Categories are free-form but conventionally `Feature` / `Improvement` / `Fix` / `Reliability` / `Security` / `Refactor` / `Performance` / `Chore` / `Documentation` / `Tests`.
- Past tense, factual, and anchored to something locatable (`module.py`, `ClassName`, an env var, `ADR-NNNN`).
- Say what changed for the user: the new behavior, a changed default, a migration step, a headline number. The mechanism belongs in the ADR or doc the bullet cites, so a bullet that keeps it duplicates a record that will be rewritten while the changelog is not. Aim for under ~120 words.

### Collapsing (compaction)

Each patch release first lands in its own file under its line's directory (`v2/`, `v3/`, `v4/`). Once a minor ages out (a later minor opens), its per-patch files are merged into one range file holding **the whole line under one heading** — `## x.y.0–x.y.z (dates)` — with no per-release headings inside it:

```mermaid
flowchart LR
    A["x.y.0"] --> B["x.y.z — latest revision of x.y"] --> C["x.y+1.0"] --> D["x.y+1.w"] --> E["…"]
```

Worked example (2.31–2.33):

```mermaid
flowchart LR
    V31["v2/2.31.0.md"] --> V32["v2/2.32.0-2.32.2.md"] --> V33["v2/2.33.0-2.33.4.md"]
```

`2.31` had no patches (stays `2.31.0.md`); `2.32` collapsed `2.32.1` into `2.32.2` and its `2.32.0a1`–`b5` pre-releases into `2.32.0`; `2.33`, once it aged out, merged `2.33.1.md`–`2.33.4.md` into `2.33.4` in `2.33.0-2.33.4.md`. **The newest minor stays as separate per-patch files.**

The one entry must not lose the dropped history:

- It is the **cumulative** note for the line — `x.y.0` through `x.y.z`, pre-releases included. Headline features usually land in the minor bump (its stable note often just says "consolidating the pre-release line below"), so a summary that covers only the patches loses the real content.
- Mark it with a one-line italic note under the heading: `_Cumulative summary of the X.Y.0–X.Y.Z line._`
- **Summarize, don't concatenate.** A 24-patch line becomes one release-note-sized entry grouped by theme; drop version-bump noise and test-only churn (one "expanded test coverage" mention suffices). A range heading over the line's bullets, copied unchanged, is a concatenation wearing a heading.
- Keep what a reader acts on: the new behavior, a changed default, a removed import path, a migration step, a headline number — the rule in *Writing an entry* applies here unchanged. The mechanism stays in the module, class, env var or ADR the bullet cites.
- Update `README.md` when renaming a file (e.g. `2.38.0.md` → `2.38.0-2.38.3.md`).

Older range files carry two headings — `## x.y.z` over a summary of its patches, then `## x.y.0` — because that is what this rule asked for until 2026-11-20. Seven files in `v3/` and most of `v2/` are in that shape: they still read correctly, they are not worth rewriting, and a new collapse uses the single heading.

Dropped content stays recoverable from git, but the compacted file should convey what happened without it.

---

## Publishing Zrb

You need a [PyPI](https://pypi.org/) (or [TestPyPI](https://test.pypi.org/)) account and API token. Configure the token once, then publish:

```bash
poetry config pypi-token.pypi <your-api-token>
```

```bash
source ./project.sh
docker login -u stalchmst
zrb publish all
```

### About `README.pypi.md`

`pyproject.toml` points at `README.pypi.md`, not `README.md`. They differ only in `docs/X` link format:

| File | Link format | Purpose |
|------|-------------|---------|
| `README.md` | Relative (`docs/foo.md`) | Single source of truth — works locally, on GitHub, and offline |
| `README.pypi.md` | Absolute, tag-pinned (`https://github.com/state-alchemists/zrb/blob/2.25.3/docs/foo.md`) | Generated artifact — packaged by Poetry, shown on PyPI |

`README.pypi.md` is **gitignored** and generated by `scripts/build_pypi_readme.py`, which reads the version from `pyproject.toml` and rewrites every relative `docs/X` link to a tag-pinned GitHub URL, so `pypi.org/project/zrb/2.25.3/` always shows the docs as of that release. It is generated automatically by:

- `source ./project.sh` — before `poetry install`, so a fresh clone has the file.
- `zrb publish pip` — before `poetry publish --build`, so each release links to its own tag.

If you run `poetry build` / `poetry publish` directly, run `python scripts/build_pypi_readme.py` first or Poetry fails with "readme not found."

> ⚠️ **Tag format.** Release tags are bare `major.minor.patch` (e.g. `2.25.3`, no `v` prefix), and the script generates `/blob/2.25.3/...` accordingly. Keep this if you rewrite the URL template.

---

## API Reference

`./zrb-api-doc.sh [outdir]` renders the public API from docstrings into `dist/api` (gitignored, default outdir), using the annotations `src/zrb/py.typed` exposes to consumers.

It uses `pdoc` rather than `mkdocstrings` because `docs/` is plain markdown with no `mkdocs.yml`, and adopting mkdocs for one reference isn't worth it. The output is not committed: it regenerates from source, so a checked-in copy would only go stale.

Two tests keep the input complete: `test_public_api_docs.py` requires a docstring on every public member of every exported class and a documented parameter for every constructor argument a class adds; `test_public_api_contract.py` pins the surface against `public_api_snapshot.json`.

## Related

- [Agent Workflow](agent-workflow.md): what a change author does, and does not do, about the changelog
- [Maintainer Guide](maintainer-guide.md): the gate a release runs through
- [Changelog index](../changelog/README.md): every released version
- [Upgrading](../operations/upgrading.md): what readers do after a release changes something they use
- [Coding Conventions → Public API](coding-conventions.md#public-api): how a breaking change is announced

---

🔖 [Documentation Home](../README.md) > [Contributing](README.md) > Releasing
