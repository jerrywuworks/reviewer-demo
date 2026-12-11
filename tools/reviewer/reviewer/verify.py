"""Verify and Propose-fix: reproduce one finding with a pytest test, then try a small fix."""

import json
import os
import sys
import tempfile
import uuid
from pathlib import Path

from reviewer import sandbox
from reviewer.calibrate import calibrate
from reviewer.find import claude_chat
from reviewer.finding import Finding, Outcome
from reviewer.merge import PYTEST, Fix, git

FIX_THRESHOLD = 0.7  # calibrated confidence needed before we try a fix
MAX_ATTEMPTS = 3  # fix attempts per finding
REPAIRS = 1  # times Verify may rewrite a test that failed for a reason other than the finding
TAIL = 4000  # chars of test output shown to the model

VERIFY_PROMPT = """You check one code review finding by writing a pytest test that
reproduces it. The test file runs from the repository root on the PR's head commit.
Write a test that FAILS if the finding is real and PASSES if it is not. Give every
assert a message, e.g. assert div(6, 3) == 2, "div multiplies instead of dividing".

A finding is real only if the code breaks something it promises: its docstring, its
name, the repository's tests, or the way the diff itself uses it. Call the code only with
inputs it is documented to accept. Answer {"testable": false} when the finding is about
inputs outside that contract, about behavior the old code happened to have but never
promised, or about a preference: a test for such a finding fails without showing a defect.

Answer with one JSON object:
{"testable": true, "test": "<contents of one pytest file>",
 "expected": "<text the failure output contains if the finding is real: your assert message, or the exception name such as ZeroDivisionError>"}
Answer {"testable": false} when no meaningful test is possible (design concerns, for example)."""

FIX_PROMPT = """You fix one confirmed code review finding in {file} with the smallest
change that makes the reproducing test pass. Do not change unrelated behavior.
Answer with one JSON object: {{"content": "<the full new contents of {file}>"}}"""

REPAIR_PROMPT = """Your test did not show the finding: {why}. Its output:
{out}

If the test itself is broken (a wrong import, name or call), answer again with a corrected
test in the same JSON form. Do not weaken it into a test that fails for some other reason.
If you now think the finding is not a real defect, answer {{"testable": false}}."""


CRITIC_PROMPT = """You are a skeptical maintainer of this repository. A reviewer claims a
defect, and wrote a pytest test that fails on the PR's head commit. A failing test proves
only that the behavior differs from what the test expects, not that the behavior is wrong.

Decide whether the test checks behavior the code PROMISES, called with inputs it is
documented to accept. The promise comes from the code's docstring, its name, the
repository's existing tests, or the way the diff itself uses it. It is NOT a defect if
the test passes an input the code never promised to accept (for example a generator to a
function documented to take a list), relies on behavior the old code happened to have but
never promised, or checks a preference or a stricter rule than the code promises. When the
contract is silent, judge by what a reasonable caller of a function with that name and
signature would expect, and keep real crashes, wrong results and broken promises as defects.

Answer with one JSON object and nothing else:
{"verdict": "defect", "reason": "<one sentence: the promise the test shows is broken>"}
or
{"verdict": "outside_contract", "reason": "<one sentence: why the test asks for something never promised>"}"""
CRITIC_VERDICTS = ("defect", "outside_contract")
REPO_TESTS = 20_000  # chars of the repository's own tests shown to the critic


def run_test(cwd, path, test_cmd=PYTEST, timeout=None) -> tuple[int, str]:
    """Run one test file in the sandbox (sandbox.py): no network, secrets or Git writes."""
    r = sandbox.run(cwd, [*test_cmd, path], timeout=timeout)
    return r.returncode, r.stdout + r.stderr


def ask(chat, model, messages) -> tuple[str, dict]:
    reply = chat(model, messages)
    try:
        d = json.loads(reply)
    except ValueError:
        d = None
    return reply, d if isinstance(d, dict) else {}


def verify_and_fix(finding: Finding, diff: str, repo, base: str, head=None, model=None,
                   chat=claude_chat, fix=True, threshold=FIX_THRESHOLD,
                   max_attempts=MAX_ATTEMPTS, test_cmd=PYTEST, repairs=REPAIRS,
                   critic=False, prompt=VERIFY_PROMPT) -> Fix | None:
    """Set finding.outcome and its calibrated confidence; return a Fix if one was found.

    prompt: Verify's system prompt (default VERIFY_PROMPT; the evals swap it in for tuning).

    Works in a throwaway worktree of `head`, so the caller's checkout is untouched.
    critic: after a confirmation, ask a skeptical-maintainer call whether the test checks
    promised behavior; if not, the finding becomes unknown and is not fixed. The verdict is
    left on finding.critic for the audit log.
    """
    # Backwards-compatible form: (finding, diff, repo, head, model, ...).
    legacy_call = model is None
    if legacy_call:
        model, head, base = head, base, base
    # REVIEWER_WORKDIR can point at a writable directory outside the sandbox's
    # private /tmp. Keep the default portable for CI and test environments.
    workdir = os.environ.get("REVIEWER_WORKDIR")
    with tempfile.TemporaryDirectory(dir=workdir) as tmp:
        wt = os.path.join(tmp, "wt")
        base_wt = os.path.join(tmp, "base")
        added = git(repo, "worktree", "add", "-q", "--detach", wt, head)
        if added.returncode:
            raise RuntimeError(f"git worktree add failed: {added.stderr.strip()}")
        try:
            base_added = git(repo, "worktree", "add", "-q", "--detach", base_wt, base)
            if base_added.returncode:
                raise RuntimeError(f"base worktree add failed: {base_added.stderr.strip()}")
            try:
                # Only findings explicitly marked as regressions need a base run.
                # Ordinary findings may describe newly added APIs or bugs that
                # already existed on the base branch; a failing base test must
                # not turn an otherwise valid HEAD reproduction into unknown.
                return _verify_and_fix(finding, diff, Path(wt), Path(base_wt), model, chat, fix,
                                       not legacy_call and getattr(finding, "regression", False),
                                       threshold, max_attempts, test_cmd, repairs, critic, prompt)
            finally:
                git(repo, "worktree", "remove", "--force", base_wt)
        finally:
            git(repo, "worktree", "remove", "--force", wt)


def _inside(wt: Path, rel: str) -> Path | None:
    """wt/rel, if no part of it is a symlink and it stays inside wt."""
    path = Path(os.path.normpath(wt.resolve() / rel))
    return path if path.is_relative_to(wt.resolve()) and path.resolve() == path else None


def _verify_and_fix(finding, diff, wt, base_wt, model, chat, fix, check_base,
                    threshold, max_attempts, test_cmd, repairs=REPAIRS, critic=False,
                    prompt=VERIFY_PROMPT):
    file = finding.location.file
    src = _inside(wt, file)  # a model-chosen path in a tree the PR controls
    tests = _inside(wt, "tests")
    if not (src and src.is_file() and tests and not tests.is_file()):
        return _settle(finding, Outcome.UNKNOWN)
    source = src.read_text()
    context = f"Finding:\n{finding.to_json()}\n\nDiff:\n{diff}\n\n{file} at head:\n{source}"

    msgs = [{"role": "system", "content": prompt}, {"role": "user", "content": context}]
    test_path = f"tests/test_reviewer_{uuid.uuid4().hex[:8]}.py"  # unique across runs
    tests.mkdir(exist_ok=True)
    for repair in range(repairs + 1):
        raw, reply = ask(chat, model, msgs)
        test, expected = reply.get("test"), reply.get("expected")
        if not (reply.get("testable") and isinstance(test, str) and isinstance(expected, str)
                and expected.strip()):
            return _settle(finding, Outcome.UNKNOWN)
        (wt / test_path).write_text(test)
        rc, out = run_test(wt, test_path, test_cmd)
        # "fails for the stated reason" = exit code 1 and the expected text in the output
        if rc == 0:  # never repaired: a passing test is the answer
            return _settle(finding, Outcome.REFUTED)
        if rc == 1 and expected in out:
            break
        why = ("it failed without the expected text " + json.dumps(expected) if rc == 1
               else f"pytest exited with code {rc} (an error, not a failing assert)")
        msgs += [{"role": "assistant", "content": raw},
                 {"role": "user", "content": REPAIR_PROMPT.format(why=why, out=out[-TAIL:])}]
    else:
        return _settle(finding, Outcome.UNKNOWN)  # broken test, or it fails for another reason
    if check_base:
        base_test = base_wt / test_path
        base_test.parent.mkdir(parents=True, exist_ok=True)
        base_test.write_text(test)
        base_rc, base_out = run_test(base_wt, test_path, test_cmd)
        if base_rc != 0:
            return _settle(finding, Outcome.UNKNOWN)
    estimate = finding.confidence
    _settle(finding, Outcome.CONFIRMED)
    if critic:
        verdict = criticize(chat, model, context, wt, test_path, test, out)
        finding.critic = verdict
        loc = finding.location
        print(f"critic: {loc.file}:{loc.start_line} {verdict['verdict']}: {verdict['reason']}",
              file=sys.stderr)
        if verdict["verdict"] == "outside_contract":
            finding.confidence = estimate  # undo the confirmed lift before calibrating
            return _settle(finding, Outcome.UNKNOWN)
    if not fix or finding.confidence < threshold:
        return None

    msgs = [{"role": "system", "content": FIX_PROMPT.format(file=file)},
            {"role": "user", "content": f"{context}\n\nReproducing test {test_path}:\n{test}"
                                        f"\n\nIts output:\n{out[-TAIL:]}"}]
    for _ in range(max_attempts):
        raw, reply = ask(chat, model, msgs)
        content = reply.get("content")
        if isinstance(content, str):
            src.write_text(content)
            (wt / test_path).write_text(test)  # the test may have rewritten itself last run
            rc, out = run_test(wt, test_path, test_cmd)
            if rc == 0:
                if src.read_text() != content or (wt / test_path).read_text() != test:
                    return None  # the run rewrote the fix or the test: never commit that
                git(wt, "add", "--", test_path, file)
                return Fix(finding, git(wt, "diff", "--cached").stdout, test_path)
            feedback = f"The test still fails:\n{out[-TAIL:]}"
        else:
            feedback = 'Your reply had no "content" string.'
        msgs += [{"role": "assistant", "content": raw},
                 {"role": "user", "content": f"{feedback}\nTry again."}]
    return None


def criticize(chat, model, context, wt, test_path, test, out) -> dict:
    """The critic's verdict: {"verdict": "defect" | "outside_contract" | "unparsed", "reason"}.

    Fails open: an unparseable or off-format reply is "unparsed", which keeps CONFIRMED,
    so a confused critic can never silently drop a real bug.
    """
    msgs = [{"role": "system", "content": CRITIC_PROMPT},
            {"role": "user", "content": f"{context}\n\n{repo_tests(wt, test_path)}"
                                        f"Reproducing test {test_path}:\n{test}"
                                        f"\n\nIts failure output:\n{out[-TAIL:]}"}]
    try:
        raw, reply = ask(chat, model, msgs)
    except Exception as e:  # an API error is not a verdict either
        raw, reply = repr(e), {}
    verdict, reason = reply.get("verdict"), reply.get("reason")
    if verdict in CRITIC_VERDICTS and isinstance(reason, str):
        return {"verdict": verdict, "reason": reason}
    print(f"critic: unparseable reply, keeping confirmed: {raw[:200]!r}", file=sys.stderr)
    return {"verdict": "unparsed", "reason": raw[:500]}


def repo_tests(wt: Path, skip: str) -> str:
    """The repository's own test files at head (not ours), as evidence of the contract."""
    parts, used = [], 0
    for path in sorted((wt / "tests").glob("**/*.py")):
        rel = path.relative_to(wt).as_posix()
        if rel == skip or not _inside(wt, rel) or not path.is_file():  # PR-controlled tree
            continue
        try:
            text = path.read_text()
        except (OSError, UnicodeDecodeError):
            continue
        if used + len(text) > REPO_TESTS:
            break
        parts.append(f"{rel}:\n{text}\n")
        used += len(text)
    return "Repository tests at head:\n" + "\n".join(parts) + "\n" if parts else ""


def _settle(finding, outcome):
    finding.outcome = outcome
    finding.confidence = calibrate(finding.confidence, outcome)
    return None
