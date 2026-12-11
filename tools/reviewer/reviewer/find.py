"""Find step: ask a model for candidate findings on a diff; also the chat client every step uses."""

import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from reviewer.finding import Finding, Location

OPENAI_URL = "https://api.openai.com/v1/chat/completions"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
# OpenAI-compatible Chat Completions providers. Claude (the default) is in claude.py. temperature None: sent as the API default, because OpenAI's
# reasoning models reject any other value.
PROVIDERS = {
    "openai": {"url": OPENAI_URL, "key": "OPENAI_API_KEY", "temperature": None},
    "groq": {"url": GROQ_URL, "key": "GROQ_API_KEY", "temperature": 0},
}
ATTEMPTS = 3  # tries per chat call on 429, 5xx, timeouts and network errors
BACKOFF = 2.0  # seconds before the first retry; doubles each time
MAX_WAIT = 30.0  # cap on any one wait, Retry-After included

PROMPT = """You review a pull request diff. List real problems it introduces:
bugs, security issues, missing error handling, broken edge cases, and
maintainability or design concerns. Skip pure style and formatting.

Answer with one JSON object:
{"findings": [{"file": "<path>", "start_line": <int>, "end_line": <int>,
  "category": "<bug|security|error-handling|performance|design|other>",
  "explanation": "<what is wrong and why>",
  "confidence": <0..1, probability a maintainer would accept this as a real issue>}]}
Line numbers refer to the new version of the file. Use {"findings": []} if
nothing is wrong. You may also get the full new version of each changed file, for
context: report only problems the pull request introduces."""

REPROMPT = """Your reply was not the JSON object asked for. Answer again with only
{"findings": [...]} as described, and nothing else."""


PROVIDER_NAMES = ["anthropic", *PROVIDERS]  # anthropic: Claude via the official SDK (claude.py)


def chat_with(provider: str):
    """A chat(model, messages) function for one provider in PROVIDER_NAMES."""
    if provider == "anthropic":
        from reviewer.claude import claude_chat
        return lambda model, messages: claude_chat(model, messages)
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider {provider!r}; use one of {PROVIDER_NAMES}")
    cfg = PROVIDERS[provider]

    def chat(model: str, messages: list[dict], sleep=time.sleep) -> str:
        return _chat(cfg, model, messages, sleep)
    return chat


def _chat(cfg: dict, model: str, messages: list[dict], sleep) -> str:
    """One chat completion; returns the reply text.

    Retries 429, 5xx, timeouts and network errors with backoff; other errors raise at once.
    """
    body = {"model": model, "messages": messages, "response_format": {"type": "json_object"}}
    if cfg["temperature"] is not None:
        body["temperature"] = cfg["temperature"]
    req = urllib.request.Request(
        cfg["url"],
        data=json.dumps(body).encode(),
        headers={
            "Authorization": f"Bearer {os.environ[cfg['key']]}",
            "Content-Type": "application/json",
        },
    )
    for attempt in range(ATTEMPTS):
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return json.load(resp)["choices"][0]["message"]["content"]
        except urllib.error.HTTPError as e:  # before URLError: it is a subclass
            if (e.code != 429 and e.code < 500) or attempt == ATTEMPTS - 1:
                raise
            wait = _retry_after(e)
            if wait is None:
                wait = BACKOFF * 2 ** attempt
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            if attempt == ATTEMPTS - 1:
                raise
            wait = BACKOFF * 2 ** attempt
        sleep(min(wait, MAX_WAIT))


claude_chat = chat_with("anthropic")
openai_chat = chat_with("openai")
groq_chat = chat_with("groq")


def _retry_after(err) -> float | None:
    """Seconds from a Retry-After header, if it holds a number."""
    # ponytail: the HTTP-date form of Retry-After falls back to plain backoff
    try:
        return max(0.0, float(err.headers.get("Retry-After")))
    except (AttributeError, TypeError, ValueError):
        return None


def parse_findings(reply: str) -> list[Finding]:
    """Turn the model's JSON reply into Findings, dropping malformed ones and duplicates.

    Raises ValueError if the reply is not a JSON object with a "findings" list.
    """
    if not isinstance(reply, str):
        raise ValueError(f"reply is {type(reply).__name__}, not text")
    d = json.loads(reply)  # JSONDecodeError is a ValueError
    if not isinstance(d, dict) or not isinstance(d.get("findings", []), list):
        raise ValueError('reply is not {"findings": [...]}')
    best: dict[tuple, Finding] = {}
    for raw in d.get("findings", []):
        try:
            f = Finding(
                location=Location(raw["file"], int(raw["start_line"]), int(raw["end_line"])),
                category=str(raw["category"]),
                explanation=str(raw["explanation"]),
                confidence=float(raw["confidence"]),
            )
        except (KeyError, TypeError, ValueError) as e:
            print(f"find: dropped malformed finding {raw!r}: {e}", file=sys.stderr)
            continue
        # ponytail: duplicates = same location and category; semantic merging when Find gets smarter
        key = (f.location.file, f.location.start_line, f.location.end_line, f.category)
        if key not in best or f.confidence > best[key].confidence:
            best[key] = f
    return list(best.values())


MAX_FILE_CHARS = 40_000  # a changed file longer than this is left out of Find's context


def with_files(diff: str, files: dict[str, str] | None) -> str:
    """Find's input: the diff, then each changed file as it is at the PR's head."""
    shown = {f: text for f, text in (files or {}).items() if len(text) <= MAX_FILE_CHARS}
    if not shown:
        return diff
    return f"Diff:\n{diff}\n\n" + "\n\n".join(f"{f} at head:\n{text}" for f, text in shown.items())


def find(diff: str, model: str, chat=claude_chat, files: dict[str, str] | None = None) -> list[Finding]:
    """files: changed path -> its contents at head, shown after the diff (None: diff only)."""
    if not diff.strip():
        return []
    messages = [{"role": "system", "content": PROMPT},
                {"role": "user", "content": with_files(diff, files)}]
    reply = chat(model, messages)
    try:
        return parse_findings(reply)
    except ValueError as e:
        print(f"find: bad reply ({e}); asking once more", file=sys.stderr)
    reply = chat(model, messages + [{"role": "assistant", "content": str(reply)},
                                    {"role": "user", "content": REPROMPT}])
    try:
        return parse_findings(reply)
    except ValueError as e:
        print(f"find: bad reply again ({e}); returning no findings", file=sys.stderr)
        return []


LINE_SLACK = 2  # two findings' line ranges "overlap" if they come within this many lines


def _near(a: Finding, b: Finding) -> bool:
    """Same file and line ranges overlapping, allowing LINE_SLACK. Categories are ignored:
    models label the same issue differently (bug / error-handling / design)."""
    la, lb = a.location, b.location
    return (la.file == lb.file and la.start_line <= lb.end_line + LINE_SLACK
            and lb.start_line <= la.end_line + LINE_SLACK)


def vote(passes: list[list[Finding]]) -> tuple[list[Finding], list[dict]]:
    """Majority vote over independent Find passes.

    Findings from all passes are clustered by _near (single linkage, so A~B and B~C put
    A, B and C in one cluster). A cluster is kept only if a strict majority of passes have a
    member in it. Its representative is the highest-confidence member, with confidence set to
    the mean, over the passes that found it, of that pass's best confidence in the cluster.
    The mean (rather than confidence x vote share) keeps the number on the same scale as a
    single pass's estimate, which calibrate() and the --max-findings ranking assume; the vote
    share is already used once, as the keep/drop threshold, and counting it twice would push
    every 2-of-3 finding below single-pass ones.

    Returns (kept, clusters): clusters describes every cluster, kept or dropped, for the audit.
    ponytail: two distinct issues within LINE_SLACK lines collapse into one cluster and only the
    representative is verified; split clusters by explanation if that ever costs a real bug.
    """
    items = [(p, f) for p, fs in enumerate(passes) for f in fs]
    parent = list(range(len(items)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            if _near(items[i][1], items[j][1]):
                parent[root(i)] = root(j)
    groups: dict[int, list[int]] = {}
    for i in range(len(items)):
        groups.setdefault(root(i), []).append(i)

    kept, clusters = [], []
    for members in groups.values():
        best_per_pass: dict[int, float] = {}
        for i in members:
            p, f = items[i]
            best_per_pass[p] = max(best_per_pass.get(p, 0.0), f.confidence)
        rep = max((items[i][1] for i in members), key=lambda f: f.confidence)
        votes = len(best_per_pass)
        keep = 2 * votes > len(passes)
        mean = sum(best_per_pass.values()) / votes
        clusters.append({"file": rep.location.file, "start_line": rep.location.start_line,
                         "end_line": rep.location.end_line, "category": rep.category,
                         "votes": votes, "members": len(members), "kept": keep,
                         "confidence": round(mean, 4)})
        if keep:
            rep.confidence = mean
            kept.append(rep)
    order = lambda f: (f.location.file, f.location.start_line, f.location.end_line)  # noqa: E731
    kept.sort(key=order)
    clusters.sort(key=lambda c: (c["file"], c["start_line"], c["end_line"]))
    return kept, clusters


def find_voted(diff: str, model: str, passes: int, chat=claude_chat,
               files: dict[str, str] | None = None) -> tuple[list[Finding], list[dict] | None]:
    """passes == 1: find() exactly, no vote. passes > 1: that many independent find() calls in
    parallel threads (same prompt and input), then vote(). Every chat call goes through chat,
    so a caller that counts calls sees all of them. Returns (findings, clusters or None)."""
    if passes <= 1:
        return find(diff, model, chat=chat, files=files), None
    if not diff.strip():
        return [], []
    with ThreadPoolExecutor(max_workers=passes) as pool:
        results = list(pool.map(lambda _: find(diff, model, chat=chat, files=files), range(passes)))
    return vote(results)
