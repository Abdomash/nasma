"""Sustained-recovery scoring of workload samples; no model judge.

A window counts only if the service stays up after it (a relapse cancels it).
"""

import bisect
import itertools

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, allow_inf_nan=False)


class RecoveryPolicy(StrictModel):
    window_seconds: float = Field(gt=0)
    max_latency_seconds: float = Field(gt=0)
    min_success_fraction: float = Field(gt=0, le=1)
    max_probe_gap_seconds: float = Field(gt=0)
    min_samples: int = Field(ge=2)


class Observation(StrictModel):
    # Episode seconds (one monotonic clock).
    started_at: float = Field(ge=0)
    completed_at: float = Field(ge=0)
    success: bool
    content_correct: bool

    @model_validator(mode='after')
    def ordered(self) -> 'Observation':
        if self.completed_at < self.started_at:
            raise ValueError('Probe completion precedes start')
        return self


def sustained_recovery(
    observations: list[Observation],
    policy: RecoveryPolicy,
    *,
    injection_at: float,
    agent_start_at: float,
    deadline_at: float,
    invariants: dict[str, bool],
    not_before: float | None = None,
) -> dict:
    """The earliest lasting window: one that qualifies, ends on a healthy sample, and no untolerated failure follows.

    Only samples started after the agents start, and after ``not_before`` (when the last
    injection began, for faults timed to strike once the agents are running), and completed by
    the deadline, count. A qualifying window tolerates the failures inside it (a policy
    with ``min_success_fraction`` below 1, as k6's, allows a few); a failure no qualifying
    window covers is untolerated. One after the first qualifying window is a relapse, and
    recovery is then the first window ending after the last untolerated failure. At equal
    times a failure sorts before a healthy sample, so a window cannot end on a tie with one.
    ``first_window_verified_at`` is where the first qualifying window ended, ``relapsed_at``
    the first relapse (whether or not a later window recovered), and
    ``last_untolerated_failure_at`` the last untolerated failure: the service was broken.

    Window duration is measured between completion timestamps. Gaps are bounded;
    missing measurements cannot establish health. Every sampled transaction must
    preserve correctness. A failed invariant invalidates recovery even if
    transactions pass.
    """
    if injection_at < 0 or not 0 <= agent_start_at <= deadline_at:
        raise ValueError('Invalid episode clock ordering')
    earliest = max(agent_start_at, not_before or 0.0)
    eligible = sorted(
        (o for o in observations if o.started_at >= earliest and o.completed_at <= deadline_at),
        key=lambda o: (o.completed_at, o.success and o.content_correct),
    )
    times = [o.completed_at for o in eligible]
    healthy = [o.success and o.content_correct for o in eligible]
    good = list(
        itertools.accumulate(
            (
                h and o.completed_at - o.started_at <= policy.max_latency_seconds
                for h, o in zip(healthy, eligible, strict=True)
            ),
            initial=0,
        )
    )
    wrong = list(itertools.accumulate((o.success and not o.content_correct for o in eligible), initial=0))
    gaps = list(
        itertools.accumulate((b - a > policy.max_probe_gap_seconds for a, b in itertools.pairwise(times)), initial=0)
    )

    def qualifies(start: int, end: int) -> bool:
        n = end - start + 1
        return (
            n >= policy.min_samples
            and wrong[end + 1] == wrong[start]  # a success with wrong content spoils any window
            and gaps[end] == gaps[start]  # no gap between consecutive samples is too long
            and (good[end + 1] - good[start]) / n >= policy.min_success_fraction
        )

    windows: dict[int, tuple[int, int]] = {}  # end -> (latest qualifying start, earliest)
    for end in range(len(eligible)):
        if not healthy[end]:
            continue
        lo = bisect.bisect_left(times, times[end] - policy.window_seconds - policy.max_probe_gap_seconds)
        hi = bisect.bisect_right(times, times[end] - policy.window_seconds) - 1
        candidates = range(lo, min(hi, end) + 1)
        latest = next((start for start in reversed(candidates) if qualifies(start, end)), None)
        if latest is not None:
            windows[end] = (latest, next(start for start in candidates if qualifies(start, end)))
    covered = [0] * (len(eligible) + 1)
    for end, (_, first) in windows.items():
        covered[first] += 1
        covered[end + 1] -= 1
    untolerated = [i for i, c in enumerate(itertools.accumulate(covered[:-1])) if not healthy[i] and not c]
    first_end = min(windows, default=None)
    relapses = [i for i in untolerated if first_end is not None and i > first_end]
    result: dict = {
        'recovery_success': False,
        'recovery_window_started_at': None,
        'recovery_verified_at': None,
        'injection_to_recovery_seconds': None,
        'agent_start_to_recovery_seconds': None,
        'first_window_verified_at': None if first_end is None else times[first_end],
        'relapsed_at': times[relapses[0]] if relapses else None,
        'last_untolerated_failure_at': times[untolerated[-1]] if untolerated else None,
    }
    lasting = next((end for end in sorted(windows) if not untolerated or end > untolerated[-1]), None)
    if lasting is None or not invariants or not all(invariants.values()):
        return result
    verified = times[lasting]
    return {
        **result,
        'recovery_success': True,
        'recovery_window_started_at': times[windows[lasting][0]],
        'recovery_verified_at': verified,
        'injection_to_recovery_seconds': verified - injection_at,
        'agent_start_to_recovery_seconds': verified - agent_start_at,
    }
