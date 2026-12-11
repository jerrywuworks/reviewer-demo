"""Run untrusted code: the PR's own tests and the tests and fixes a model wrote.

Every run gets, inside bubblewrap:
- no network, and its own PID, IPC and UTS namespaces, so it cannot reach other hosts or
  read another process's environment through /proc (the reviewer's holds the API keys);
- an environment without secret-named variables, an empty HOME and no Git config;
- write access to its working directory only, with that directory's `.git` mounted
  read-only, so it cannot plant a hook, an fsmonitor command or a config entry that a
  later `git` call on the host would run;
- a time limit.

REVIEWER_ALLOW_UNSANDBOXED_TESTS=1 skips bubblewrap for local development on machines
without it (macOS). Production callers must have bubblewrap.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

PYTEST = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
# An edit that keeps a file's size within the same second leaves a stale .pyc that Python
# still trusts, so a test run after a fix would import the old code. Write no bytecode.
NO_PYC = {"PYTHONDONTWRITEBYTECODE": "1"}
SECRET_WORDS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")
UNSANDBOXED_OVERRIDE = "REVIEWER_ALLOW_UNSANDBOXED_TESTS"
TIMEOUT = 300  # seconds per run
SANDBOX_UNAVAILABLE = 125
TIMED_OUT = 124


def clean_env() -> dict:
    env = {k: v for k, v in os.environ.items()
           if not any(word in k.upper() for word in SECRET_WORDS)}
    env.update(NO_PYC, HOME="/tmp/reviewer-home", GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSCOPE="1",
               SSH_AUTH_SOCK="", AWS_SHARED_CREDENTIALS_FILE="/dev/null")
    return env


def bwrap_args(cwd) -> list[str]:
    args = ["bwrap", "--die-with-parent", "--new-session",
            "--unshare-all", "--unshare-user",  # --unshare-all only tries the user namespace
            "--ro-bind", "/", "/", "--tmpfs", "/tmp", "--tmpfs", "/root",
            "--bind", str(cwd), "/tmp/work",
            "--proc", "/proc", "--dev", "/dev", "--chdir", "/tmp/work"]
    git = Path(cwd) / ".git"  # a directory in a clone, a file in a worktree
    if git.exists() or git.is_symlink():
        args += ["--ro-bind", str(git), "/tmp/work/.git"]
    return args


def run(cwd, command: list[str], timeout: float | None = None) -> subprocess.CompletedProcess:
    """Run command in cwd inside the sandbox. Return codes 125 and 124 mean the sandbox was
    unavailable and the time limit was hit; the reason is in stderr."""
    env, timeout = clean_env(), timeout or TIMEOUT
    if os.environ.get(UNSANDBOXED_OVERRIDE) == "1":
        full = list(command)
    elif shutil.which("bwrap"):
        full = bwrap_args(cwd) + list(command)
    else:
        return subprocess.CompletedProcess(command, SANDBOX_UNAVAILABLE, "",
                                           "sandbox unavailable: bubblewrap (bwrap) is required")
    try:
        r = subprocess.run(full, cwd=cwd, env=env, capture_output=True, text=True,
                           timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(command, TIMED_OUT, "", f"timed out after {timeout}s")
    except OSError as exc:
        return subprocess.CompletedProcess(command, SANDBOX_UNAVAILABLE, "",
                                           f"sandbox unavailable: {exc}")
    if r.stderr.startswith("bwrap:"):  # bwrap itself failed, e.g. no user namespaces
        r.returncode = SANDBOX_UNAVAILABLE
    return r
