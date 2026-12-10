# Agentic reviewer demo

A tiny Python project (`pager.py`) for demonstrating the agentic code reviewer from
our COMS W4995 final project. The reviewer reads each PR, tries to reproduce every
finding with a test, and pushes fix commits only for findings a test confirms.

## The two demo PRs

| Branch | What it changes | Expected review |
|---|---|---|
| `planted-bugs` | Adds `page_items`, rewrites `page_count`, adds two flags to `label` | One confirmed bug (page 1 skips the first page) with a fix commit pushed; one refuted finding (the ceiling division is correct) dropped; one design concern (two boolean flags) posted as unknown, with lower confidence |
| `clean-change` | Adds a correct `page_items` with input checks and tests | Nothing pushed |

Model output varies, so a run can differ from the table. Every run's evidence is in
the `agentic-review-audit` artifact on the Action run.

## How it runs

- `.github/workflows/reviewer.yml` runs on PRs opened or marked ready for review.
  Draft PRs are skipped.
- `tools/reviewer/` is a copy of the reviewer package from the course repo
  (`final-project/reviewer/`, commit `124058f`). It isn't part of this project's test suite.
- Reproducing tests run in a bubblewrap sandbox with no network and no secrets.
- The model is `openai/gpt-oss-120b` on Groq. Set the repo variable `REVIEWER_MODEL` to change it.

## Setup

```
gh secret set GROQ_API_KEY -R jerrywuworks/reviewer-demo
```

To re-run a review, convert the PR to a draft and mark it ready again.
