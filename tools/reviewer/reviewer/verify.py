"""Verify and Propose-fix: reproduce one finding with a pytest test, then try a small fix."""

import json
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

from reviewer.calibrate import calibrate
from reviewer.find import claude_chat
from reviewer.finding import Finding, Outcome
from reviewer.merge import NO_PYC, PYTEST, Fix, git

FIX_THRESHOLD = 0.7  # calibrated confidence needed before we try a fix
MAX_ATTEMPTS = 3  # fix attempts per finding
TIMEOUT = 300  # seconds per test run
SECRET_WORDS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")
TAIL = 4000  # chars of test output shown to the model

VERIFY_PROMPT = """You check one code review finding by writing a pytest test that
reproduces it. The test file runs from the repository root on the PR's head commit.
Write a test that FAILS if the finding is real and PASSES if it is not. Give every
assert a message, e.g. assert div(6, 3) == 2, "div multiplies instead of dividing".

Answer with one JSON object:
{"testable": true, "test": "<contents of one pytest file>",
 "expected": "<text the failure output contains if the finding is real: your assert message, or the exception name such as ZeroDivisionError>"}
Answer {"testable": false} when no meaningful test is possible (design concerns, for example)."""

FIX_PROMPT = """You fix one confirmed code review finding in {file} with the smallest
change that makes the reproducing test pass. Do not change unrelated behavior.
Answer with one JSON object: {{"content": "<the full new contents of {file}>"}}"""


def run_test(cwd, path, test_cmd=PYTEST) -> tuple[int, str]:
    """Run one test file in a networkless, credential-free sandbox."""
    env = {k: v for k, v in os.environ.items() if not any(w in k.upper() for w in SECRET_WORDS)}
    env.update(NO_PYC, HOME="/tmp/reviewer-home", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSCOPE="1",
               SSH_AUTH_SOCK="", AWS_SHARED_CREDENTIALS_FILE="/dev/null")
    if not shutil.which("bwrap"):
        return -1, "sandbox unavailable: bubblewrap (bwrap) is required"
    sandbox = [
        "bwrap",
        "--die-with-parent",
        "--unshare-user",
        "--unshare-net",
        "--new-session",
        "--ro-bind", "/", "/",
        "--tmpfs", "/tmp",
        "--bind", str(cwd), "/tmp/work",
        "--tmpfs", "/root",
        "--proc", "/proc",
        "--dev", "/dev",
        "--chdir", "/tmp/work",
    ]
    try:
        r = subprocess.run(sandbox + [*test_cmd, path], cwd=cwd, env=env, capture_output=True,
                           text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        return -1, f"timed out after {TIMEOUT}s"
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
                   max_attempts=MAX_ATTEMPTS, test_cmd=PYTEST) -> Fix | None:
    """Set finding.outcome and its calibrated confidence; return a Fix if one was found.

    Works in a throwaway worktree of `head`, so the caller's checkout is untouched.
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
                                       threshold, max_attempts, test_cmd)
            finally:
                git(repo, "worktree", "remove", "--force", base_wt)
        finally:
            git(repo, "worktree", "remove", "--force", wt)


def _verify_and_fix(finding, diff, wt, base_wt, model, chat, fix, check_base,
                    threshold, max_attempts, test_cmd):
    file = finding.location.file
    src = (wt / file).resolve()
    if not (src.is_relative_to(wt.resolve()) and src.is_file()):  # model-chosen path: stay inside
        return _settle(finding, Outcome.UNKNOWN)
    source = src.read_text()
    context = f"Finding:\n{finding.to_json()}\n\nDiff:\n{diff}\n\n{file} at head:\n{source}"

    _, reply = ask(chat, model, [{"role": "system", "content": VERIFY_PROMPT},
                                 {"role": "user", "content": context}])
    test, expected = reply.get("test"), reply.get("expected")
    if not (reply.get("testable") and isinstance(test, str) and isinstance(expected, str)
            and expected.strip()):
        return _settle(finding, Outcome.UNKNOWN)
    test_path = f"tests/test_reviewer_{uuid.uuid4().hex[:8]}.py"  # unique across runs
    (wt / "tests").mkdir(exist_ok=True)
    (wt / test_path).write_text(test)
    rc, out = run_test(wt, test_path, test_cmd)
    # ponytail: "fails for the stated reason" = exit code 1 and the expected text in the output;
    # the base-branch run for claimed regressions comes later.
    if rc == 0:
        return _settle(finding, Outcome.REFUTED)
    if rc != 1 or expected not in out:
        return _settle(finding, Outcome.UNKNOWN)  # broken test, or it fails for another reason
    if check_base:
        base_test = base_wt / test_path
        base_test.parent.mkdir(parents=True, exist_ok=True)
        base_test.write_text(test)
        base_rc, base_out = run_test(base_wt, test_path, test_cmd)
        if base_rc != 0:
            return _settle(finding, Outcome.UNKNOWN)
    _settle(finding, Outcome.CONFIRMED)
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
            rc, out = run_test(wt, test_path, test_cmd)
            if rc == 0:
                git(wt, "add", "--", test_path, file)
                return Fix(finding, git(wt, "diff", "--cached").stdout, test_path)
            feedback = f"The test still fails:\n{out[-TAIL:]}"
        else:
            feedback = 'Your reply had no "content" string.'
        msgs += [{"role": "assistant", "content": raw},
                 {"role": "user", "content": f"{feedback}\nTry again."}]
    return None


def _settle(finding, outcome):
    finding.outcome = outcome
    finding.confidence = calibrate(finding.confidence, outcome)
    return None
