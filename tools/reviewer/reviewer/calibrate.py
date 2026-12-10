"""Move a finding's confidence with its verification outcome."""

from reviewer.finding import Outcome

# ponytail: hand-set knobs; fit them (or swap in isotonic regression) on the AACR dev split.
CONFIRMED_LIFT = 0.5  # confirmed: close this share of the gap to 1
UNKNOWN_DISCOUNT = 0.7  # unknown: scale the model's estimate down


def calibrate(estimate: float, outcome: Outcome) -> float:
    if outcome == Outcome.CONFIRMED:
        return estimate + (1 - estimate) * CONFIRMED_LIFT
    if outcome == Outcome.UNKNOWN:
        return estimate * UNKNOWN_DISCOUNT
    return 0.0  # refuted
