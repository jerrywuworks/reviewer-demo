"""Render review results for GitHub without coupling the core to GitHub's API."""

from reviewer.finding import Finding, Outcome


def summary(findings: list[Finding], merges: list[dict], push_error: str | None = None) -> str:
    kept = [f for f in findings if f.outcome != Outcome.REFUTED]
    confirmed = sum(f.outcome == Outcome.CONFIRMED for f in kept)
    fixes = sum(bool(m.get("kept")) for m in merges)
    pushed = 0 if push_error else fixes
    lines = [f"### Agentic review", "", f"{len(kept)} finding(s) posted; {confirmed} confirmed; {pushed} fix commit(s) pushed.", ""]
    if push_error:
        lines += [f"{fixes} fix commit(s) not pushed: {push_error}", ""]
    if not kept:
        lines.append("No actionable findings.")
    return "\n".join(lines)


def inline_comments(findings: list[Finding]) -> list[dict]:
    """Return GitHub review-comment payloads for non-refuted findings."""
    comments = []
    for f in findings:
        if f.outcome == Outcome.REFUTED:
            continue
        body = (f"**{f.category}** (confidence {f.confidence:.0%}, "
                f"{f.outcome.value})\n\n{f.explanation}")
        if f.fix_commit_url:
            body += f"\n\nFixed in {f.fix_commit_url}"
        comments.append({
            "path": f.location.file,
            "line": f.location.end_line,
            "side": "RIGHT",
            "body": body,
        })
    return comments
