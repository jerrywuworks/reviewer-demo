"""Action entry point: run the local reviewer, push its kept fixes, and publish its results."""

import argparse
import json
import os
import subprocess
import traceback

from reviewer.cli import main as review_main
from reviewer.finding import Finding
from reviewer.github import GitHub


def _key(d: dict) -> tuple:
    loc = d["location"]
    return loc["file"], loc["start_line"], loc["end_line"], d["category"], d["explanation"]


def main(argv=None, gh=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--base", required=True)
    p.add_argument("--head", default="HEAD")
    p.add_argument("--model")
    p.add_argument("--reviewer-model")
    p.add_argument("--coder-model")
    p.add_argument("--provider", default="anthropic")
    p.add_argument("--repo", default=".")
    p.add_argument("--audit", default="audit.json")
    args = p.parse_args(argv)
    models = [x for flag, value in (("--model", args.model),
                                    ("--reviewer-model", args.reviewer_model),
                                    ("--coder-model", args.coder_model)) if value
              for x in (flag, value)]
    if gh is None and os.environ.get("GITHUB_REPOSITORY") and os.environ.get("PR_NUMBER"):
        gh = GitHub(os.environ["GITHUB_REPOSITORY"], int(os.environ["PR_NUMBER"]))
    started_at = subprocess.run(["git", "-C", args.repo, "rev-parse", args.head],
                                capture_output=True, text=True).stdout.strip()
    if gh and started_at:
        gh.status("pending", "Review running", started_at)
    try:
        failed = review_main(["--repo", args.repo, "--base", args.base, "--head", args.head,
                              *models, "--provider", args.provider, "--audit", args.audit,
                              "--out", "findings.json"])
    except Exception:
        failed = True
        traceback.print_exc()
    if failed:
        if gh and started_at:  # never leave a crashed run looking like a pass, or pending
            gh.status("failure", "Review failed; see the workflow log", started_at)
        return 1
    findings = [Finding.from_dict(x) for x in json.loads(open("findings.json").read())]
    audit = json.loads(open(args.audit).read())
    merges = audit.get("merges", [])
    reviewed = audit.get("run", {}).get("head") or os.environ.get("GITHUB_SHA", args.head)
    gh = gh or GitHub(os.environ["GITHUB_REPOSITORY"], int(os.environ["PR_NUMBER"]))

    # The CLI committed the kept fixes on top of the reviewed head; publish them.
    push_error, status_sha = None, reviewed
    kept = {_key(m["finding"]): m["commit"] for m in merges if m.get("kept")}
    if kept:
        branch = os.environ.get("PR_HEAD_REF")
        push_error = gh.push(args.repo, branch) if branch else "the PR's head branch is unknown"
        if not push_error:
            status_sha = subprocess.run(["git", "-C", args.repo, "rev-parse", "HEAD"],
                                        capture_output=True, text=True, check=True).stdout.strip()
            server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
            for f in findings:
                sha = kept.get(_key(f.to_dict()))
                if sha:
                    f.fix_commit_url = f"{server}/{gh.repository}/commit/{sha}"

    # the audit holds every finding; refuted ones are named in the summary
    refuted = [Finding.from_dict({k: v for k, v in d.items() if k not in ("error", "critic")})
               for d in audit.get("findings", []) if d.get("outcome") == "refuted"]
    gh.review(findings, merges, commit_id=reviewed, push_error=push_error, refuted=refuted)
    gh.status("success", "Review completed" + ("; fixes not pushed" if push_error else ""),
              status_sha)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
