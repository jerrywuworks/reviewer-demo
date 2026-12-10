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

- `.github/workflows/reviewer.yml` runs on PRs opened or marked ready for review.
  Draft PRs are skipped.
- `tools/reviewer/` is a copy of the reviewer package from the course repo
  (`final-project/reviewer/`, branch `fp-show-refuted`). It isn't part of this project's test suite.
- Reproducing tests run in a bubblewrap sandbox with no network and no secrets.
- Claude Opus 5.5 reviews the diff and Claude Sonnet 5.5 writes the tests and fixes. The repo
  variables `REVIEWER_MODEL` and `CODER_MODEL` change either one.

## Setup

```
gh secret set ANTHROPIC_API_KEY -R jerrywuworks/reviewer-demo
```

To re-run a review, convert the PR to a draft and mark it ready again.
