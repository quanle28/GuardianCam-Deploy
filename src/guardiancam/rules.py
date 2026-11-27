from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import time
from typing import Literal


@dataclass(frozen=True)
class BodyPose:
    hip_y: float
    torso_length: float
    horizontal: float
    shoulder_y: float | None = None
    ankle_y: float | None = None


@dataclass
class FallCandidate:
    since: float
    evidence: Literal["hip", "shoulders", "box"]
    observations: int = 0


class FallRule:
    """Confirm a descent followed by a sustained low or horizontal posture."""

    def __init__(self):
        self.upright = deque()
        self.candidate = None
        self.last_seen = None
        self.fall_active = False
        self.upright_since = None

    def observe(self, seconds: float, pose: BodyPose | None, box: Sequence[float] | None = None) -> bool:
        gap = seconds - self.last_seen if self.last_seen is not None else 0
        missing = pose is None and box is None
        if missing or gap > 0.5:
            self.upright.clear()
            self.upright_since = None
        if self.candidate is not None:
            interrupted = (missing or gap > 0.5) if self.candidate.evidence == "hip" else gap > 0.35
            if interrupted:
                self.candidate = None
        if missing:
            return False
        self.last_seen = seconds

        upright = self.is_upright(pose, box)
        if self.fall_active:
            if not upright:
                self.upright_since = None
            else:
                if self.upright_since is None:
                    self.upright_since = seconds
                if seconds - self.upright_since >= 0.5:
                    self.fall_active = False
                    self.upright_since = None
                    self.upright.append((seconds, pose, box))
            return False

        while self.upright and seconds - self.upright[0][0] > 1.8:
            self.upright.popleft()
        if upright:
            self.upright.append((seconds, pose, box))
        horizontal = pose is not None and pose.horizontal >= 0.82
        wide_box = box is not None and box[2] - box[0] >= 1.25 * (box[3] - box[1])
        if (not horizontal and not wide_box) or self.legs_support_torso(pose):
            self.candidate = None
            return False
        if self.candidate is None:
            evidence = self.descent(seconds, pose if horizontal else None, box if wide_box else None)
            if evidence is None:
                return False
            self.candidate = FallCandidate(seconds, evidence)
        self.candidate.observations += 1
        if seconds - self.candidate.since < 0.25 or (
            self.candidate.evidence != "hip" and self.candidate.observations < 3
        ):
            return False

        self.fall_active = True
        self.upright.clear()
        self.candidate = None
        return True

    @staticmethod
    def is_upright(pose: BodyPose | None, box: Sequence[float] | None) -> bool:
        if pose is None or pose.horizontal >= 0.50:
            return False
        if box is not None and box[2] - box[0] >= box[3] - box[1]:
            return False
        return pose.ankle_y is None or pose.ankle_y - pose.hip_y >= 0.75 * pose.torso_length

    def legs_support_torso(self, pose: BodyPose | None) -> bool:
        if pose is None or pose.ankle_y is None:
            return False
        standing_scale = max((prior.torso_length for _, prior, _ in self.upright), default=pose.torso_length)
        return pose.ankle_y - pose.hip_y >= 1.15 * standing_scale

    def descent(self, seconds, pose, box) -> Literal["hip", "shoulders", "box"] | None:
        if pose is not None:
            if any(
                seconds - earlier <= 1.25 and pose.hip_y - prior.hip_y >= 0.45 * prior.torso_length
                for earlier, prior, _ in self.upright
            ):
                return "hip"
            if pose.shoulder_y is not None and any(
                seconds - earlier <= 0.8
                and prior.shoulder_y is not None
                and pose.shoulder_y - prior.shoulder_y >= 0.65 * prior.torso_length
                for earlier, prior, _ in self.upright
            ):
                return "shoulders"
        if box is not None:
            height = box[3] - box[1]
            prior_box = next((bounds for _, _, bounds in reversed(self.upright) if bounds is not None), None)
            if prior_box is not None:
                prior_height = prior_box[3] - prior_box[1]
                if height <= 0.60 * prior_height and box[1] - prior_box[1] >= 0.34 * prior_height:
                    return "box"
        return None


def within_guard_hours(current: time, start: time, end: time) -> bool:
    if start < end:
        return start <= current < end
    return start != end and (current >= start or current < end)


class IntrusionRule:
    def __init__(self, start: time, end: time):
        if start == end:
            raise ValueError("Hai mốc giờ giám sát phải khác nhau.")
        self.start = start
        self.end = end
        self.since = None
        self.last_seen = None

    def observe(self, seconds: float, local_time: time | None, unmatched: bool) -> bool:
        during_guard_hours = local_time is None or within_guard_hours(local_time, self.start, self.end)
        if not unmatched or not during_guard_hours:
            self.since = None
            self.last_seen = None
            return False
        if self.last_seen is None or seconds - self.last_seen > 0.5:
            self.since = seconds
        self.last_seen = seconds
        return seconds - self.since >= 0.5
