# Review queue

Generating PRs is cheap; review is the bottleneck. Every app receives a weekly
template-sync PR, dependabot adds more, and if each one waits for the same full
review, the queue grows faster than it drains. The review queue sorts PRs by
risk and lets GitHub merge the low-risk class once the required checks pass.

| Class | Examples | Who merges |
|---|---|---|
| Automatic | dependabot pip updates of any size, GitHub Actions patch/minor; a template-sync PR without any conflict | GitHub auto-merge, after the required checks pass |
| Closed | in an app, a dependabot PR that changes only template-owned files | the Auto-merge workflow; the update comes with the template sync |
| Light review | template-sync PR with resolved app-owned conflicts; `app.yaml`, presets, skills, docs | one reviewer, scoped to the diff |
| Full review | `src/workflow/`, `.github/`, `k8s/`, `docker/`, Dockerfiles (`.github/CODEOWNERS`) | the code owner, plus one workflow run on example data |

## What is automated

- `.github/workflows/auto-merge.yml` handles dependabot PRs:
  - **In an app**, a PR whose files are all template-owned (not in
    `sync.app_owned` of `app.yaml`; `requirements.txt` and `.github/` are
    template-owned) is closed with a comment linking the template's PR for the
    same update. The update reaches the app with the template sync; merging it
    in the app would make that sync conflict. An app's own dependencies go in a
    file it owns, so their updates stay in the app.
  - **pip** updates of any size, major ones too, are set to auto-merge
    (squash). A major update means code changes are needed only when the
    required checks fail; then the PR waits for a person.
  - **GitHub Actions** updates are grouped into patch/minor (auto-merge) and
    major (a person reviews, since a new major can change inputs or runtimes
    the checks do not cover).
- `.github/dependabot.yml` raises a `>=` lower bound only when the new version
  no longer satisfies it (`increase-if-necessary`), and ignores versions
  Streamlit does not allow (see *Blocked updates* below).
- `.github/workflows/template-sync.yml` sets a sync PR without any conflict to
  auto-merge with a **merge commit** (never squash, or the next sync conflicts
  on the same lines). A sync that resolved app-owned conflicts is left for a
  review. `sync.auto_merge: false` in `app.yaml` turns this off for an app.
- Both workflows enable auto-merge only when the default branch has **required status
  checks**. Without them GitHub would merge before any test ran, so they log a
  notice and leave the PR alone.
- `.github/CODEOWNERS` requests the owner's review on full-review paths.

## Blocked updates

Some updates cannot be installed until something else moves. They are listed
here, each with what blocks it, and checked again whenever that blocker is
updated (a Streamlit update, a Python update).

**Capped by Streamlit.** Streamlit 1.68.0 requires these packages below the
version given; `.github/dependabot.yml` ignores everything from there on, so no
PR that can never install is opened. `tests/test_dependabot_caps.py` reads the
pinned Streamlit's own requirements: when a Streamlit update raises, adds or
drops a cap, the test fails until the ignore list follows (for a package an app
holds back, only a cap that falls below the app's own bound, so that its ignore
entry no longer covers it, fails). An app that holds a
package back for its own reasons names it in `ci.dependabot_holds` of
`app.yaml`; its entry may then start lower than Streamlit's cap, and it is not
flagged when Streamlit drops the cap. The test does not read this table: update it by hand together with the ignore list.

| Package | Pinned | Blocked from | Blocked by |
|---|---|---|---|
| altair | 6.4.0 | 7 | streamlit 1.68.0 |
| anyio | 4.16.0 | 5 | streamlit 1.68.0 |
| click | 8.5.1 | 9 | streamlit 1.68.0 |
| itsdangerous | 2.2.0 | 3 | streamlit 1.68.0 |
| numpy | 2.4.6 | 3 | streamlit 1.68.0 |
| pandas | 2.2.3 | 4 | streamlit 1.68.0 |
| pillow | 12.3.0 | 14 | streamlit 1.68.0 |
| protobuf | 7.37.0 | 8 | streamlit 1.68.0 |
| pyarrow | 26.0.1 | 27 | streamlit 1.68.0 |
| pydeck | 0.9.3 | 1 | streamlit 1.68.0 |
| python-multipart | 0.0.37 | 1 | streamlit 1.68.0 |
| requests | 2.34.2 | 3 | streamlit 1.68.0 |
| starlette | 1.11.2 | 2 | streamlit 1.68.0 |
| typing-extensions | 4.16.0 | 5 | streamlit 1.68.0 |
| uvicorn | 0.58.0 | 1 | streamlit 1.68.0 |
| watchdog | 6.0.0 | 8 | streamlit 1.68.0 |
| websockets | 17.4 | 18 | streamlit 1.68.0 |

**Blocked by something else.** Checked again when the blocker named here
moves.

| Package | Pinned | Blocked from | Blocked by |
|---|---|---|---|
| contourpy (on Python 3.11) | 1.3.1 | 1.4.0 | contourpy 1.4.0 needs Python 3.12; apps that keep 3.11 in `.python-version` get the 1.3.1 line (`; python_version < "3.12"`). Drop that line once no app is on 3.11. |

**Python.** Dependabot does not update Python itself. The app's Python is the
minor version in `.python-version` (app-owned; the template has 3.12), which
CI, the Docker images and the desktop apps read. Every Tuesday
`python-release.yml` tries the newer stable Pythons with uv, newest first, and
opens one `python-release` PR moving `.python-version` to the newest one the
app's requirements install on from wheels. The run's summary and the PR list
the newer versions that do not install yet and the package that blocks each.
An app that has to stay on its Python (one of its pins has no wheel for a
newer one) sets `ci.python_release: false` in app.yaml and says why in its
`.python-version` commit.

## One-time setup per repository

Admin rights are needed. One command per repository sets the merge options
(auto-merge, merge commits and squash allowed, merged branches deleted) and a
ruleset on the default branch: changes only through PRs, the listed checks
required, no force-push or deletion; repository admins can bypass.

```bash
.github/scripts/setup-review-queue.sh OWNER/REPO "CHECK" ["CHECK" ...]
```

Name only **fast checks that pass on the default branch today**. A required
check that is red, or never reported for a PR, blocks every merge. The Docker
image builds and desktop installers take up to an hour and are better left
optional. Check names are the ones shown on a PR (a job named `build` in two
workflows must pass in both).

Then add the `TEMPLATE_SYNC_TOKEN` secret to each app (contents, pull-requests,
issues and workflows write). Without it the sync cannot push template changes
to `.github/workflows/`, and its PR triggers no checks, so auto-merge would
wait forever.

## Keeping it drained

- Close or rebase stale PRs once, then keep the open count low (under 10) and
  triage weekly.
- An open sync PR is updated to the latest template by each run, unless
  someone pushed to it by hand; then the run comments and leaves it alone.
- Optional for the template: a merge queue re-tests each PR on top of the
  previous one, so two green PRs cannot combine into a red `main`. It needs
  every required workflow to also run `on: merge_group`.
