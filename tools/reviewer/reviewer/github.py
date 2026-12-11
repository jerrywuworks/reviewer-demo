"""Small GitHub Actions adapter, implemented with the preinstalled ``gh`` CLI."""

import base64
import json
import os
import subprocess
from pathlib import Path

from reviewer.finding import Finding
from reviewer.merge import SAFE_GIT
from reviewer.report import inline_comments, summary


class GitHub:
    def __init__(self, repository: str, pull: int, run=None):
        self.repository, self.pull = repository, pull
        self.run = run or self._run

    def _run(self, args, *, input=None):
        return subprocess.run(["gh", *args], input=input, text=True,
                              capture_output=True, check=True).stdout

    def review(self, findings: list[Finding], merges: list[dict], commit_id: str | None = None,
               push_error: str | None = None, refuted: list[Finding] = ()) -> None:
        """commit_id: the reviewed commit, so inline line numbers stay right after fixes land."""
        payload = {"body": summary(findings, merges, push_error, refuted), "event": "COMMENT",
                   "comments": inline_comments(findings)}
        if commit_id:
            payload["commit_id"] = commit_id
        self.run(["api", f"repos/{self.repository}/pulls/{self.pull}/reviews",
                  "--method", "POST", "--input", "-"], input=json.dumps(payload))

    def status(self, state: str, description: str, sha: str) -> None:
        self.run(["api", f"repos/{self.repository}/statuses/{sha}", "--method", "POST",
                  "-f", f"state={state}", "-f", "context=agentic-review",
                  "-f", f"description={description[:140]}"])

    def push(self, repo: str, branch: str, remote: str = "origin") -> str | None:
        """Push HEAD to the PR branch; return None on success, else why it failed.

        Never forces: if the branch moved since the review started, the push is
        rejected and the fixes stay unpushed. The checkout keeps no credentials
        (persist-credentials: false); GITHUB_TOKEN is handed to this one git process
        through its environment, never its arguments or a config file.
        """
        r = subprocess.run(["git", *SAFE_GIT, "-C", repo, "push", "-q", remote,
                            f"HEAD:refs/heads/{branch}"],
                           capture_output=True, text=True, env=push_env())
        if r.returncode:
            return r.stderr.strip().splitlines()[-1] if r.stderr.strip() else "git push failed"
        return None


def push_env(token: str | None = None) -> dict | None:
    """The environment for git push: GITHUB_TOKEN as an HTTP auth header, set through
    GIT_CONFIG_* variables so it never lands in argv or .git/config. None: no token."""
    token = token if token is not None else os.environ.get("GITHUB_TOKEN")
    if not token:
        return None
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com").rstrip("/")
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {**os.environ, "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": f"http.{server}/.extraheader",
            "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}"}


def write_report(audit_path: str, findings: list[Finding], merges: list[dict]) -> None:
    """Create a compact markdown report, useful as a workflow step output."""
    Path(audit_path).with_suffix(".md").write_text(summary(findings, merges) + "\n")
