"""reviewer CLI: review the diff between two refs of a local checkout, verify each finding with a
test, commit fixes for confirmed ones, and print the findings that were not refuted as JSON."""

import argparse
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

from reviewer.audit import write_audit
from reviewer.calibrate import calibrate
from reviewer.find import PROVIDER_NAMES, chat_with, find
from reviewer.finding import Outcome
from reviewer.merge import merge_fixes
from reviewer.verify import verify_and_fix


def main(argv=None, chat=None) -> int:
    p = argparse.ArgumentParser(prog="reviewer", description=__doc__)
    p.add_argument("--repo", default=".", help="path to the git checkout (default: .)")
    p.add_argument("--base", required=True, help="base ref, e.g. origin/main")
    p.add_argument("--head", default="HEAD", help="head ref (default: HEAD)")
    p.add_argument("--model", help="model for both roles, unless a role sets its own")
    p.add_argument("--reviewer-model", help="model that reviews the diff (Find)")
    p.add_argument("--coder-model", help="model that writes tests and fixes (Verify, Fix)")
    p.add_argument("--provider", choices=PROVIDER_NAMES, default="anthropic",
                   help="model API (default: anthropic; groq for the cheap open-model comparison)")
    p.add_argument("--out", help="write JSON here instead of stdout")
    p.add_argument("--audit", help="write the run's audit log (JSON) here")
    p.add_argument("--no-fix", action="store_true", help="verify only, commit no fixes")
    p.add_argument("--cap", type=int, default=3, help="most fix commits per run (default: 3)")
    args = p.parse_args(argv)
    reviewer_model = args.reviewer_model or args.model
    coder_model = args.coder_model or args.model
    if not (reviewer_model and coder_model):
        p.error("give --model, or both --reviewer-model and --coder-model")
    chat = chat or chat_with(args.provider)

    def git(*a):
        return subprocess.run(["git", "-C", args.repo, *a],
                              capture_output=True, text=True, check=True).stdout

    started = datetime.now(timezone.utc).isoformat()
    # resolve now: fix commits move a branch --head, and the audit must name the reviewed commit
    base_sha = git("rev-parse", args.base).strip()
    head_sha = git("rev-parse", args.head).strip()
    diff = git("diff", f"{args.base}...{args.head}")
    findings = find(diff, reviewer_model, chat=chat)
    fixes, errors = [], {}
    def verify_one(i_f):
        i, f = i_f
        estimate = f.confidence
        try:
            return i, verify_and_fix(f, diff, args.repo, args.base, args.head, coder_model,
                                     chat=chat, fix=not args.no_fix)
        except Exception as e:
            loc = f.location
            print(f"verify: {loc.file}:{loc.start_line} failed ({e!r}); outcome unknown",
                  file=sys.stderr)
            f.outcome, f.confidence = Outcome.UNKNOWN, calibrate(estimate, Outcome.UNKNOWN)
            return i, e

    with ThreadPoolExecutor(max_workers=max(1, min(8, len(findings)))) as pool:
        futures = [pool.submit(verify_one, pair) for pair in enumerate(findings)]
        for future in as_completed(futures):
            i, result = future.result()
            if isinstance(result, Exception):
                errors[i] = repr(result)
            elif result:
                fixes.append(result)
    # fixes are committed on the checkout's current branch, which should be --head
    merges = merge_fixes(args.repo, fixes, args.cap) if fixes else []
    if args.audit:
        write_audit(args.audit, {
            "provider": args.provider,
            "reviewer_model": reviewer_model,
            "coder_model": coder_model,
            "base": base_sha,
            "head": head_sha,
            "started": started,
            "finished": datetime.now(timezone.utc).isoformat(),
        }, findings, merges, errors)
    kept = [f.to_dict() for f in findings if f.outcome != Outcome.REFUTED]
    out = json.dumps(kept, indent=2)
    if args.out:
        with open(args.out, "w") as fh:
            fh.write(out + "\n")
    else:
        print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
