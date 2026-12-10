"""A review finding: where, what, how sure, and what verification showed."""

import json
from dataclasses import asdict, dataclass
from enum import StrEnum


class Outcome(StrEnum):
    CONFIRMED = "confirmed"  # a reproducing test fails for the stated reason
    REFUTED = "refuted"  # the test passes; the finding is dropped
    UNKNOWN = "unknown"  # no meaningful test possible


@dataclass
class Location:
    file: str
    start_line: int
    end_line: int

    def __post_init__(self):
        if not self.file:
            raise ValueError("location.file is empty")
        if not 1 <= self.start_line <= self.end_line:
            raise ValueError(f"bad line range {self.start_line}-{self.end_line}")


@dataclass
class Finding:
    location: Location
    category: str
    explanation: str
    confidence: float  # probability that a maintainer would accept it as a real issue
    outcome: Outcome = Outcome.UNKNOWN
    test_url: str | None = None
    fix_commit_url: str | None = None

    def __post_init__(self):
        self.outcome = Outcome(self.outcome)  # also rejects unknown strings
        if not 0.0 <= self.confidence <= 1.0:
            raise ValueError(f"confidence {self.confidence} not in [0, 1]")

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Finding":
        return cls(**{**d, "location": Location(**d["location"])})

    def to_json(self) -> str:
        return json.dumps(self.to_dict())

    @classmethod
    def from_json(cls, s: str) -> "Finding":
        return cls.from_dict(json.loads(s))
