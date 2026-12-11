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
from reviewer.find import PROVIDER_NAMES, chat_with, find_voted
from reviewer.finding import Outcome
from reviewer.merge import merge_fixes
from reviewer.verify import REPAIRS, VERIFY_PROMPT, verify_and_fix

MAX_FINDINGS = 10  # findings verified per run, highest confidence first; the rest are not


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
    p.add_argument("--max-findings", type=int, default=MAX_FINDINGS,
                   help=f"findings verified per run, highest confidence first (default: {MAX_FINDINGS})")
    p.add_argument("--no-find-files", action="store_true",
                   help="ablation: Find sees only the diff, not the changed files")
    p.add_argument("--find-passes", type=int, default=1,
                   help="independent Find passes; findings in a strict majority are kept (default: 1)")
    p.add_argument("--verify-repairs", type=int, default=REPAIRS,
                   help=f"times Verify may rewrite a broken test (default: {REPAIRS}; 0 = ablation)")
    p.add_argument("--critic", action="store_true",
                   help="after a confirmation, a skeptical-maintainer call may demote it to "
                        "unknown if the test asks for behavior the code never promised")
    p.add_argument("--verify-prompt-file",
                   help="read Verify's system prompt from this file (default: the built-in one)")
    args = p.parse_args(argv)
    verify_prompt = VERIFY_PROMPT
    if args.verify_prompt_file:
        with open(args.verify_prompt_file) as fh:
            verify_prompt = fh.read()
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
    allowed_paths = set(git("diff", "--name-only", f"{args.base}...{args.head}").splitlines())
    files = None if args.no_find_files else changed_files(args.repo, head_sha, allowed_paths)
    findings, clusters = find_voted(diff, reviewer_model, args.find_passes, chat=chat, files=files)
    if clusters is not None:
        print(f"find: {args.find_passes} passes, {len(clusters)} clusters, "
              f"{sum(not c['kept'] for c in clusters)} dropped by the vote", file=sys.stderr)
    # cost and time grow with every finding verified: verify only the most confident ones
    ranked = sorted(range(len(findings)), key=lambda i: findings[i].confidence, reverse=True)
    to_verify = sorted(ranked[:max(0, args.max_findings)])
    unverified = [findings[i] for i in ranked[max(0, args.max_findings):]]
    for f in unverified:
        f.confidence = calibrate(f.confidence, Outcome.UNKNOWN)
    if unverified:
        print(f"verify: {len(unverified)} findings over --max-findings left unverified",
              file=sys.stderr)
    fixes, errors = [], {}
    def verify_one(i_f):
        i, f = i_f
        estimate = f.confidence
        try:
            fix_allowed = (not args.no_fix and f.location.file in allowed_paths)
            if not fix_allowed and not args.no_fix:
                print(f"verify: {f.location.file} is outside the PR diff; reporting only",
                      file=sys.stderr)
            return i, verify_and_fix(f, diff, args.repo, args.base, args.head, coder_model,
                                     chat=chat, fix=fix_allowed, repairs=args.verify_repairs,
                                     critic=args.critic, prompt=verify_prompt)
        except Exception as e:
            loc = f.location
            print(f"verify: {loc.file}:{loc.start_line} failed ({e!r}); outcome unknown",
                  file=sys.stderr)
            f.outcome, f.confidence = Outcome.UNKNOWN, calibrate(estimate, Outcome.UNKNOWN)
            return i, e

    with ThreadPoolExecutor(max_workers=max(1, min(8, len(to_verify)))) as pool:
        futures = [pool.submit(verify_one, (i, findings[i])) for i in to_verify]
        for future in as_completed(futures):
            i, result = future.result()
            if isinstance(result, Exception):
                errors[i] = repr(result)
            elif result:
                fixes.append(result)
    # fixes are committed on the checkout's current branch, which should be --head
    merges = merge_fixes(args.repo, fixes, args.cap, allowed_paths=allowed_paths) if fixes else []
    if args.audit:
        write_audit(args.audit, {
            "provider": args.provider,
            "reviewer_model": reviewer_model,
            "coder_model": coder_model,
            "base": base_sha,
            "head": head_sha,
            "started": started,
            "finished": datetime.now(timezone.utc).isoformat(),
            **({"find_passes": args.find_passes, "find_clusters": clusters}
               if clusters is not None else {}),
        }, findings, merges, errors)
    kept = [f.to_dict() for f in findings if f.outcome != Outcome.REFUTED]
    out = json.dumps(kept, indent=2)
    if args.out:
        with open(args.out, "w") as fh:
            fh.write(out + "\n")
    else:
        print(out)
    return 0


def changed_files(repo, head: str, paths) -> dict[str, str]:
    """Each changed path that still exists at head, with its text there."""
    out = {}
    for path in sorted(paths):
        r = subprocess.run(["git", "-C", repo, "show", f"{head}:{path}"], capture_output=True)
        if r.returncode == 0:
            try:
                out[path] = r.stdout.decode()
            except UnicodeDecodeError:  # binary file
                pass
    return out


if __name__ == "__main__":
    sys.exit(main())
