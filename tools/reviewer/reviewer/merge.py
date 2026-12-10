"""Apply proposed fixes one at a time, highest confidence first, keeping only safe ones."""

import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from reviewer.finding import Finding, Outcome

PYTEST = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
# An edit that keeps a file's size within the same second leaves a stale .pyc that Python
# still trusts, so a test run after a fix would import the old code. Write no bytecode.
NO_PYC = {"PYTHONDONTWRITEBYTECODE": "1"}


@dataclass
class Fix:
    finding: Finding
    patch: str  # unified diff with the reproducing test and the fix
    test: str  # pytest node id of the reproducing test, e.g. tests/test_x.py::test_y


def git(repo, *args, stdin=None):
    return subprocess.run(["git", "-C", repo, *args], input=stdin, text=True,
                          capture_output=True)


def passing_tests(repo, test_cmd=PYTEST) -> set[str]:
    """Run the suite and return the ids of the tests that passed."""
    fd, xml = tempfile.mkstemp(suffix=".xml")
    os.close(fd)
    try:
        subprocess.run([*test_cmd, f"--junitxml={xml}"], cwd=repo, capture_output=True,
                       env={**os.environ, **NO_PYC})
        if os.path.getsize(xml) == 0:
            return set()
        return {
            f"{tc.get('classname')}::{tc.get('name')}"
            for tc in ET.parse(xml).iter("testcase")
            if not any(c.tag in ("failure", "error", "skipped") for c in tc)
        }
    finally:
        os.remove(xml)


def merge_fixes(repo, fixes: list[Fix], cap: int, test_cmd=PYTEST) -> list[dict]:
    """Commit each fix whose reproducing test passes and that breaks no passing test.

    Returns one record per fix for the audit log. Never rewrites history: kept
    fixes are new commits on the current branch, rejected ones are reverted.
    """
    results = []
    baseline = passing_tests(repo, test_cmd)
    for fix in sorted(fixes, key=lambda x: x.finding.confidence, reverse=True):
        rec = {"finding": fix.finding.to_dict(), "test": fix.test, "kept": False, "commit": None}
        results.append(rec)
        if fix.finding.outcome != Outcome.CONFIRMED:
            rec["reason"] = "not confirmed"
            continue
        if sum(r["kept"] for r in results) >= cap:
            rec["reason"] = "cap reached"
            continue
        applied = git(repo, "apply", "--index", stdin=fix.patch)
        if applied.returncode:
            rec["reason"] = f"patch does not apply: {applied.stderr.strip()}"
            continue
        repro = subprocess.run([*test_cmd, fix.test], cwd=repo, capture_output=True,
                               env={**os.environ, **NO_PYC})
        now = passing_tests(repo, test_cmd)
        broken = sorted(baseline - now)
        if repro.returncode or broken:
            git(repo, "apply", "-R", "--index", stdin=fix.patch)
            rec["reason"] = f"breaks {broken}" if broken else "reproducing test fails"
            continue
        loc = fix.finding.location
        msg = f"Fix {fix.finding.category} in {loc.file}:{loc.start_line}-{loc.end_line}\n\n{fix.finding.explanation}"
        committed = git(repo, "commit", "-q", "-m", msg)
        if committed.returncode:  # e.g. no git identity on the runner
            git(repo, "apply", "-R", "--index", stdin=fix.patch)
            rec["reason"] = f"commit failed: {committed.stderr.strip()}"
            continue
        rec.update(kept=True, reason="kept", commit=git(repo, "rev-parse", "HEAD").stdout.strip())
        baseline = now
    return results
