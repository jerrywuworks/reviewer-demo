"""Audit log: one JSON file per run, so every comment and commit traces to its evidence."""

import json

from reviewer.finding import Finding


def write_audit(path, run: dict, findings: list[Finding], merges: list[dict] = (),
                errors: dict[int, str] | None = None) -> None:
    """run: model, refs, timings and the like. findings: all of them, refuted included.
    errors: finding index -> what went wrong verifying it, stored as that finding's "error".
    A finding the critic (--critic) judged carries its verdict as "critic"."""
    errors = errors or {}
    entries = [{**f.to_dict(), **({"error": errors[i]} if i in errors else {}),
                **({"critic": f.critic} if getattr(f, "critic", None) else {})}
               for i, f in enumerate(findings)]
    with open(path, "w") as fh:
        json.dump({"run": run, "findings": entries, "merges": list(merges)}, fh, indent=2)
        fh.write("\n")
