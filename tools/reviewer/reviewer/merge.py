"""Apply proposed fixes one at a time, highest confidence first, keeping only safe ones.

Untrusted code (the PR's tests, the model's test and fix) never runs in the caller's
checkout. Each fix is checked and tested in fresh scratch worktrees of HEAD, each test run
in the sandbox (sandbox.py), and only a fix that passes everything is applied to the
checkout and committed. So a test cannot tamper with files that a later check or commit
relies on, and a rejected fix never touches the checkout.
"""

import contextlib
import os
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import PurePosixPath

from reviewer import sandbox
from reviewer.finding import Finding, Outcome
from reviewer.sandbox import NO_PYC, PYTEST  # noqa: F401  (verify and the evals import them here)

MAX_PRODUCTION_CHANGED_LINES = 40
MAX_REPRO_TEST_CHANGED_LINES = 100
DENY_NAMES = {"LICENSE", "LICENSE.txt", "LICENSE.md", "setup.py", "setup.cfg",
              "pyproject.toml", "poetry.lock", "Pipfile.lock", "package-lock.json",
              "pnpm-lock.yaml", "yarn.lock", "conftest.py"}
REGULAR = {"100644", "100755"}  # git modes of ordinary files; 120000 is a symlink
# Git on the host must never run a command that a repository's files configure.
SAFE_GIT = ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]


def _denied(path: str) -> bool:
    p = PurePosixPath(path)
    return (path.startswith(".github/") or path in DENY_NAMES or
            p.name in DENY_NAMES or p.name.startswith(".git") or
            p.name.endswith((".lock", ".lockfile")))


def _repro_test(path: str) -> bool:
    return path.startswith("tests/test_reviewer_") and path.endswith(".py")


@dataclass
class Fix:
    finding: Finding
    patch: str  # unified diff with the reproducing test and the fix
    test: str  # pytest node id of the reproducing test, e.g. tests/test_x.py::test_y


def git(repo, *args, stdin=None):
    return subprocess.run(["git", *SAFE_GIT, "-C", str(repo), *args], input=stdin, text=True,
                          capture_output=True)


def run_untrusted(repo, command, *, junit=None):
    """Run tests in repo inside the sandbox; junit, if given, is a path inside repo."""
    args = [*command]
    if junit:
        args.append("--junitxml=" + os.path.relpath(junit, repo))
    return sandbox.run(repo, args)


@contextlib.contextmanager
def scratch(repo, patch=None):
    """A throwaway worktree of the checkout's HEAD, with patch applied and staged."""
    with tempfile.TemporaryDirectory(dir=os.environ.get("REVIEWER_WORKDIR")) as tmp:
        wt = os.path.join(tmp, "wt")
        added = git(repo, "worktree", "add", "-q", "--detach", wt, "HEAD")
        if added.returncode:
            raise RuntimeError(f"git worktree add failed: {added.stderr.strip()}")
        try:
            if patch is not None:
                applied = git(wt, "apply", "--index", stdin=patch)
                if applied.returncode:
                    raise RuntimeError(f"patch does not apply: {applied.stderr.strip()}")
            yield wt
        finally:
            git(repo, "worktree", "remove", "--force", wt)


def junit_run(repo, command) -> tuple[int, set[str] | None]:
    """Run tests in repo; return the exit code and the ids of the tests that passed
    (None if the run timed out)."""
    fd, xml = tempfile.mkstemp(suffix=".xml", dir=repo)
    os.close(fd)
    try:
        result = run_untrusted(repo, command, junit=xml)
        if result.returncode == sandbox.SANDBOX_UNAVAILABLE:
            raise RuntimeError(result.stderr.strip())
        if result.returncode == sandbox.TIMED_OUT:
            return result.returncode, None
        try:
            text = open(xml, encoding="utf-8", errors="replace").read()
            # untrusted code can write this file; pytest never emits a DTD, so entity tricks
            # (XXE, billion laughs) are refused before parsing
            cases = [] if "<!DOCTYPE" in text or "<!ENTITY" in text else \
                list(ET.fromstring(text).iter("testcase")) if text.strip() else []
        except (OSError, ET.ParseError):  # no tests collected, or the file was tampered with
            cases = []
        return result.returncode, {f"{tc.get('classname')}::{tc.get('name')}" for tc in cases
                                   if not any(c.tag in ("failure", "error", "skipped")
                                              for c in tc)}
    finally:
        if os.path.exists(xml):
            os.remove(xml)


def passing_tests(repo, test_cmd=PYTEST, ignore=()) -> set[str] | None:
    """Run the suite and return the ids of the tests that passed; None if it timed out."""
    return junit_run(repo, [*test_cmd, *(f"--ignore={p}" for p in ignore)])[1]


def check_patch(wt, allowed_paths: set[str] | None) -> str | None:
    """Why the patch staged in wt may not be committed, or None if it may."""
    fields = git(wt, "diff", "--cached", "--raw", "--no-renames", "-z").stdout.split("\0")
    changed, kinds = [], []
    for meta, path in zip(fields[0::2], fields[1::2]):
        old, new, *_ = meta.lstrip(":").split()
        changed.append(path)
        # no symlinks, submodules, mode changes or deletions; new files only for the test
        if new not in REGULAR or old not in (new, "000000") or (old == "000000"
                                                                and not _repro_test(path)):
            kinds.append(path)
    invalid = sorted(path for path in changed
                     if (allowed_paths is not None and path not in allowed_paths
                         and not _repro_test(path)) or _denied(path))
    if invalid:
        return f"patch changes forbidden paths: {invalid}"
    if kinds:
        return f"patch adds, deletes or changes the kind of files: {sorted(kinds)}"
    production_lines = repro_test_lines = 0
    binary = []
    for row in git(wt, "diff", "--cached", "--numstat", "-z").stdout.split("\0"):
        if not row:
            continue
        added, deleted, path = row.split("\t", 2)
        if added == "-":
            binary.append(path)
        elif _repro_test(path):
            repro_test_lines += int(added) + int(deleted)
        else:
            production_lines += int(added) + int(deleted)
    if binary:
        return f"patch has binary changes: {sorted(binary)}"
    if production_lines > MAX_PRODUCTION_CHANGED_LINES:
        return (f"patch changes {production_lines} production lines; "
                f"maximum is {MAX_PRODUCTION_CHANGED_LINES}")
    if repro_test_lines > MAX_REPRO_TEST_CHANGED_LINES:
        return (f"patch changes {repro_test_lines} reproduction-test lines; "
                f"maximum is {MAX_REPRO_TEST_CHANGED_LINES}")
    return None


def _check_and_test(repo, fix: Fix, baseline, test_cmd, allowed_paths) -> tuple[str | None, set | None]:
    """Why fix must be rejected (or None), and the passing tests with it applied."""
    with scratch(repo) as wt:
        applied = git(wt, "apply", "--index", stdin=fix.patch)
        if applied.returncode:
            return f"patch does not apply: {applied.stderr.strip()}", None
        problem = check_patch(wt, allowed_paths)
        if problem:
            return problem, None
        repro_rc, repro_passed = junit_run(wt, [*test_cmd, fix.test])
    # a fresh tree: whatever the reproducing test did to its files is gone, and its code
    # does not run in the regression run that decides "breaks nothing"
    test_file = fix.test.split("::")[0]
    with scratch(repo, fix.patch) as wt:
        now = passing_tests(wt, test_cmd, ignore=[test_file] if _repro_test(test_file) else [])
    if now is None:
        return "test suite timed out", None
    broken = sorted(baseline - now)
    if broken:
        return f"breaks {broken}", None
    if repro_passed is None:
        return "reproducing test timed out", None
    if repro_rc:
        return "reproducing test fails", None
    # the kept test joins the baseline, so a later fix may not break it either
    return None, now | repro_passed


def merge_fixes(repo, fixes: list[Fix], cap: int, test_cmd=PYTEST,
                allowed_paths: set[str] | None = None) -> list[dict]:
    """Commit each fix whose reproducing test passes and that breaks no passing test.

    Returns one record per fix for the audit log. Never rewrites history: kept
    fixes are new commits on the current branch; rejected ones never touch it.
    """
    results = []
    with scratch(repo) as wt:
        baseline = passing_tests(wt, test_cmd)
    for fix in sorted(fixes, key=lambda x: x.finding.confidence, reverse=True):
        rec = {"finding": fix.finding.to_dict(), "test": fix.test, "kept": False, "commit": None}
        results.append(rec)
        if fix.finding.outcome != Outcome.CONFIRMED:
            rec["reason"] = "not confirmed"
            continue
        if sum(r["kept"] for r in results) >= cap:
            rec["reason"] = "cap reached"
            continue
        if baseline is None:
            rec["reason"] = "test suite timed out before any fix"
            continue
        problem, now = _check_and_test(repo, fix, baseline, test_cmd, allowed_paths)
        if problem:
            rec["reason"] = problem
            continue
        applied = git(repo, "apply", "--index", stdin=fix.patch)
        if applied.returncode:
            rec["reason"] = f"patch does not apply to the checkout: {applied.stderr.strip()}"
            continue
        loc = fix.finding.location
        msg = f"Fix {fix.finding.category} in {loc.file}:{loc.start_line}-{loc.end_line}\n\n{fix.finding.explanation}"
        committed = git(repo, "commit", "-q", "--no-verify", "-m", msg)
        if committed.returncode:  # e.g. no git identity on the runner
            git(repo, "apply", "-R", "--index", stdin=fix.patch)
            rec["reason"] = f"commit failed: {committed.stderr.strip()}"
            continue
        rec.update(kept=True, reason="kept", commit=git(repo, "rev-parse", "HEAD").stdout.strip())
        baseline = now
    return results
