"""Check the Inspector's Finding against the Task's answer key, when it has one."""

from typing import Any

from plural import Episode, VerifierOutput

CHECKS = ("cause_correct", "step_correct", "cause_named")
STEPLESS_CAUSES = ("grader", "task")
"""No Agent step brings these about, so no critical step is scored for them."""


def check(episode: Episode) -> VerifierOutput:
    """Grade whether a Finding was recorded, and each check the answer key allows.

    The answer key (inspector-bench only) holds the cause dimension, the critical
    steps it accepts, and words, any one of which names the cause. The step isn't
    scored when the cause is grader or task. With several
    Findings, the one naming the expected cause is checked, else the first.
    """
    state = episode.state
    expected = episode.expected or {}
    findings: list[dict[str, Any]] = state.get("findings") or []
    finding = next(
        (item for item in findings if item["cause"] == expected.get("cause")),
        findings[0] if findings else None,
    )
    if state.get("mode") == "ask":
        answered = bool(state.get("answer"))
        return VerifierOutput(
            checks={"recorded": answered, **dict.fromkeys(CHECKS)},
            evidence=(f"answered: {state.get('answer')}" if answered else "answered nothing",),
        )
    checks: dict[str, bool | None] = {"recorded": finding is not None}
    checks.update(dict.fromkeys(CHECKS))
    problems: list[str] = []
    if finding is None:
        problems.append("recorded no Finding")
    if "cause" in expected:
        checks["cause_correct"] = finding is not None and finding["cause"] == expected["cause"]
    if "critical_steps" in expected and expected.get("cause") not in STEPLESS_CAUSES:
        checks["step_correct"] = (
            finding is not None and finding["critical_step"] in expected["critical_steps"]
        )
    if expected.get("terms"):
        text = " ".join([finding["summary"], *finding["evidence"]]).lower() if finding else ""
        checks["cause_named"] = any(term.lower() in text for term in expected["terms"])
    for name in CHECKS:
        if checks[name] is False:
            problems.append(f"{name} failed; the answer key holds {expected}")
    evidence = (
        f"recorded {finding['cause']} ({finding['status']}) at step "
        f"{finding['critical_step']}: {finding['summary']}"
        if finding
        else "recorded nothing"
    )
    return VerifierOutput(
        checks=checks,
        evidence=(evidence,),
        feedback="; ".join(problems) or "Every check passed.",
    )
