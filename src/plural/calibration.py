"""How often a judge grades like a person: its calibration.

A person grades a sample of a judge's Trials in ``plural trial review``, with
the judge's own checks. Each check then agrees when both gave the same answer,
or, on a scale, answers within one level of each other. A judge is
**calibrated** once enough person-graded Trials agree on every check: by
default 80% of at least 20. Only Trials the judge's current revision graded
count, so a reworded judge calibrates afresh.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from pydantic import Field

from plural.common import FrozenModel

if TYPE_CHECKING:
    from plural.verifiers import Check, JudgeVerifier

CALIBRATION_TRIALS = 20
"""How many person-graded Trials a judge needs, by default, to be calibrated."""
CALIBRATION_AGREEMENT = 0.8
"""The share of them that must agree, by default."""


class CalibrationBar(FrozenModel):
    """What a judge must reach to be calibrated, set per judge as ``calibration``."""

    trials: int = Field(default=CALIBRATION_TRIALS, ge=1)
    """Person-graded Trials it needs."""
    agreement: float = Field(default=CALIBRATION_AGREEMENT, gt=0, le=1)
    """The share of them on which it must agree with the person on every check."""


class CheckAgreement(FrozenModel):
    """How often the judge and the person agreed on one check."""

    check: str
    agreed: int
    of: int
    low: float | None = None
    """The Wilson 95% interval's low end: the agreement is likely at least this."""
    high: float | None = None
    kappa: float | None = None
    """Cohen's kappa on the exact answers: agreement beyond chance. Only --json shows it."""

    @property
    def text(self) -> str:
        """``18 of 20, likely 70–97%``."""
        if not self.of or self.low is None or self.high is None:
            return f"{self.agreed} of {self.of}"
        return f"{self.agreed} of {self.of}, likely {self.low:.0%}–{self.high:.0%}".replace(
            "%–", "–"
        )


class Disagreement(FrozenModel):
    """One check on one Trial where the judge and the person differed."""

    trial_id: str
    check: str
    judge: float | None
    person: float | None


class Calibration(FrozenModel):
    """A judge revision's agreement with people, per check and over Trials."""

    verifier: str
    content_hash: str
    """The judge revision whose results were compared."""
    trials: int
    """Person-graded Trials this revision judged."""
    agreed: int
    """Of those, the Trials where it agreed on every check both graded."""
    calibrated: bool
    bar: CalibrationBar = Field(default_factory=CalibrationBar)
    checks: tuple[CheckAgreement, ...] = ()
    disagreements: tuple[Disagreement, ...] = ()
    earlier: int = 0
    """Person-graded Trials an earlier revision of this judge graded; they don't count."""

    @property
    def status(self) -> str:
        """``calibrated`` or ``uncalibrated``."""
        return "calibrated" if self.calibrated else "uncalibrated"


class GradedTrial(FrozenModel):
    """One Trial both the judge and a person graded."""

    trial_id: str
    judge_digest: str
    judge: Mapping[str, float | None]
    person: Mapping[str, float | None]


def wilson_interval(agreed: int, of: int, z: float = 1.96) -> tuple[float, float] | None:
    """The Wilson score interval for ``agreed`` of ``of``, 95% by default.

    Returns:
        ``(low, high)``, or ``None`` with nothing to go on.

    Examples:
        >>> low, high = wilson_interval(18, 20)
        >>> f"{low:.2f}–{high:.2f}"
        '0.70–0.97'
    """
    if of <= 0:
        return None
    share = agreed / of
    centre = share + z * z / (2 * of)
    spread = z * math.sqrt(share * (1 - share) / of + z * z / (4 * of * of))
    scale = 1 + z * z / of
    return max(0.0, (centre - spread) / scale), min(1.0, (centre + spread) / scale)


def agrees(check: Check, judge: float | None, person: float | None) -> bool | None:
    """Whether the judge and the person agree on one check.

    Returns:
        ``None`` when neither gave a value; ``False`` when only one did. A
        scale agrees within one level, anything else only on the same answer.

    Examples:
        >>> from plural.verifiers import Check
        >>> tone = Check(name="tone", scale=(1, 5))
        >>> agrees(tone, 4, 5), agrees(tone, 2, 4), agrees(tone, None, 3)
        (True, False, False)
    """
    if judge is None and person is None:
        return None
    if judge is None or person is None:
        return False
    if check.kind == "scale":
        return abs(float(judge) - float(person)) <= 1
    return float(judge) == float(person)


def cohen_kappa(pairs: Sequence[tuple[Any, Any]]) -> float | None:
    """Cohen's kappa for two graders' answers: agreement beyond chance.

    Returns:
        Kappa, or ``None`` with no pairs or when chance alone agrees fully.

    Examples:
        >>> cohen_kappa([(1, 1), (0, 0), (1, 0), (1, 1)])
        0.5
    """
    if not pairs:
        return None
    total = len(pairs)
    observed = sum(1 for first, second in pairs if first == second) / total
    labels = {item for pair in pairs for item in pair}
    expected = sum(
        (sum(1 for first, _ in pairs if first == label) / total)
        * (sum(1 for _, second in pairs if second == label) / total)
        for label in labels
    )
    if expected >= 1:
        return None
    return round((observed - expected) / (1 - expected), 4)


def calibrate(verifier: JudgeVerifier, graded: Sequence[GradedTrial]) -> Calibration:
    """Compare a judge's answers with a person's on the Trials both graded.

    Returns:
        The judge's calibration: per check, over Trials, and each disagreement.
    """
    digest = verifier.content_hash
    current = [item for item in graded if item.judge_digest == digest]
    bar = verifier.calibration or CalibrationBar()
    checks: list[CheckAgreement] = []
    disagreements: list[Disagreement] = []
    differed: set[str] = set()
    compared: set[str] = set()
    for check in verifier.checks:
        verdicts: list[bool] = []
        pairs: list[tuple[Any, Any]] = []
        for item in current:
            judge, person = item.judge.get(check.name), item.person.get(check.name)
            verdict = agrees(check, judge, person)
            if verdict is None:
                continue
            compared.add(item.trial_id)
            verdicts.append(verdict)
            if judge is not None and person is not None:
                pairs.append((float(judge), float(person)))
            if not verdict:
                differed.add(item.trial_id)
                disagreements.append(
                    Disagreement(
                        trial_id=item.trial_id, check=check.name, judge=judge, person=person
                    )
                )
        interval = wilson_interval(sum(verdicts), len(verdicts))
        checks.append(
            CheckAgreement(
                check=check.name,
                agreed=sum(verdicts),
                of=len(verdicts),
                low=round(interval[0], 4) if interval else None,
                high=round(interval[1], 4) if interval else None,
                kappa=cohen_kappa(pairs),
            )
        )
    trials = len(compared)
    agreed = trials - len(differed)
    return Calibration(
        verifier=verifier.name,
        content_hash=digest,
        trials=trials,
        agreed=agreed,
        calibrated=trials >= bar.trials and agreed >= bar.agreement * trials,
        bar=bar,
        checks=tuple(checks),
        disagreements=tuple(disagreements),
        earlier=len({item.trial_id for item in graded} - {item.trial_id for item in current}),
    )


__all__ = [
    "CALIBRATION_AGREEMENT",
    "CALIBRATION_TRIALS",
    "Calibration",
    "CalibrationBar",
    "CheckAgreement",
    "Disagreement",
    "GradedTrial",
    "agrees",
    "calibrate",
    "cohen_kappa",
    "wilson_interval",
]
