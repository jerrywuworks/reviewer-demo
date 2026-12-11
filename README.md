# Agentic reviewer demo

A tiny Python project (`pager.py`) for demonstrating the agentic code reviewer from
our COMS W4995 final project. The reviewer reads each PR, tries to reproduce every
finding with a test, and pushes fix commits only for findings a test confirms.

## The two demo PRs

| Branch | What it changes | Expected review |
|---|---|---|
| `planted-bugs` | Adds `page_items`, rewrites `page_count`, adds two flags to `label` | One confirmed bug (page 1 skips the first page) with a fix commit pushed; one refuted finding (the ceiling division is correct) dropped; one design concern (two boolean flags) posted as unknown, with lower confidence |
| `clean-change` | Adds a correct `page_items` with input checks and tests | Nothing pushed |
| `nav-helpers` | Adds `visible_pages` (a `skip=[]` default it never mutates) and `pages_needed` (a copy of `page_count`) | The mutable default refuted by a test and listed as dropped in the summary; the duplicate logic posted as an untestable design concern; nothing pushed |

Model output varies, so a run can differ from the table. Every run's evidence is in
the `agentic-review-audit` artifact on the Action run.

## How it runs

- `.github/workflows/reviewer.yml` runs on same-repo PRs opened or marked ready for review.
  Draft PRs are skipped; converting a PR to draft and back reruns the review.
- `tools/reviewer/` is a copy of the reviewer package from the course repo
  (`final-project/reviewer/`, `main` at 36e00fb, 11 December). It isn't part of this project's
  test suite. The workflow installs it from the PR's **base** commit, so a PR cannot change
  the reviewer that reviews it.
- Every test run (the PR's tests, the model's reproducing test, the fix check) happens in a
  bubblewrap sandbox: no network, its own PID namespace, no secret-named variables, and the
  worktree's `.git` read-only. Merge tests each fix in a fresh scratch worktree, never the
  checkout. The checkout keeps no credentials; `git push` gets the token from its environment.
- Find sees the diff and the changed files; at most 10 findings are verified per run; Verify
  may rewrite a broken test once. A fix may change only the PR's own files plus its reproducing
  test, at most 40 production lines, with no new, binary, symlinked or deleted files.
- Claude Opus 5.5 reviews the diff and Claude Sonnet 5.5 writes the tests and fixes. The repo
  variables `REVIEWER_MODEL` and `CODER_MODEL` change either one.

## Setup

```
gh secret set ANTHROPIC_API_KEY -R jerrywuworks/reviewer-demo
```

To re-run a review, convert the PR to a draft and mark it ready again.
