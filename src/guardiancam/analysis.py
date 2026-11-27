from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Literal
from uuid import uuid4

from src.guardiancam.rules import FallRule, IntrusionRule
from src.guardiancam.store import Store
from src.guardiancam.vision import (
    FaceMatch,
    FaceObservation,
    FrameOverlay,
    PersonOverlay,
    Vision,
    body_pose,
    box_overlap,
    mp4_frames,
)

REASONS = {
    "fall": "Người hạ nhanh rồi duy trì tư thế thấp hoặc gần ngang. Cần thành viên kiểm tra.",
    "intrusion": "Khuôn mặt chưa khớp với ảnh đăng ký trong khung giờ giám sát.",
}
MODELS = Path("data/models")
POSE_LOCK = Lock()


@dataclass(frozen=True)
class VideoOptions:
    mode: Literal["fall", "intrusion"]
    models: Path = MODELS
    zone: str | None = None
    camera_name: str | None = None
    recorded_at: datetime | None = None
    enrolled: Path | None = None
    guard_start: time = time(22)
    guard_end: time = time(5)
    face_threshold: float = 0.363
    use_recorded_hours: bool = True


@dataclass(frozen=True)
class VideoDetection:
    kind: Literal["fall", "intrusion"]
    seconds: float
    detected_at: datetime
    zone: str
    camera_name: str | None

    def save(self, store: Store, event_id: str):
        return store.add_event(
            event_id=event_id,
            kind=self.kind,
            detected_at=self.detected_at,
            zone=self.zone,
            reason=REASONS[self.kind],
            source="mp4",
            video_seconds=round(self.seconds, 2),
            camera_name=self.camera_name,
        )


@lru_cache(maxsize=1)
def pose_model(models: Path):
    return Vision(models)


def detect_person(frame, models: Path, previous_box=None):
    with POSE_LOCK:
        return pose_model(models).person(frame, previous_box)


def detect_people(frame, models: Path):
    with POSE_LOCK:
        return pose_model(models).person_boxes(frame)


@dataclass
class DoorVisitor:
    face: FaceObservation
    rule: IntrusionRule
    last_seen: float
    alerted: bool = False


class DoorVisitors:
    def __init__(self, start: time, end: time, match: Callable):
        self.start = start
        self.end = end
        self.match = match
        self.visitors: list[DoorVisitor] = []

    def observe(self, seconds: float, clock: time | None, faces: list[FaceObservation]) -> int:
        self.visitors = [visitor for visitor in self.visitors if seconds - visitor.last_seen <= 2.0]
        available = set(range(len(self.visitors)))
        alerts = 0
        for face in faces:
            scores = []
            for index in available:
                visitor = self.visitors[index]
                score = self.match(face.descriptor, visitor.face.descriptor)
                overlap = box_overlap(face.overlay.box, visitor.face.overlay.box)
                nearby = seconds - visitor.last_seen <= 0.4 and overlap >= 0.45
                if score >= 0.363 or (nearby and score >= 0.20):
                    scores.append((score, overlap, index))
            if scores:
                _, _, index = max(scores)
                available.remove(index)
                visitor = self.visitors[index]
                visitor.face = face
                visitor.last_seen = seconds
            else:
                visitor = DoorVisitor(face, IntrusionRule(self.start, self.end), seconds)
                self.visitors.append(visitor)
            if not visitor.alerted and visitor.rule.observe(seconds, clock, face.overlay.matched is False):
                visitor.alerted = True
                alerts += 1
        for index in available:
            self.visitors[index].rule.observe(seconds, clock, False)
        return alerts


def warm_pose_model():
    import numpy as np

    detect_person(np.zeros((480, 640, 3), dtype=np.uint8), MODELS.resolve())


def scan_video(video: Path, options: VideoOptions, *, observe_frame: Callable[[FrameOverlay], None] | None = None):
    if not video.is_file() or video.suffix.lower() != ".mp4":
        raise ValueError("Hãy chỉ định một tệp MP4 trên máy.")

    start = options.recorded_at or datetime.now().astimezone()
    if start.utcoffset() is None:
        raise ValueError("Thời điểm quay cần chứa múi giờ, ví dụ 2026-11-20T02:00:00+07:00.")

    fall = options.mode == "fall"
    if not fall and (options.recorded_at is None or options.enrolled is None):
        raise ValueError("Luồng nghi xâm nhập cần thời điểm quay và thư mục ảnh đã đăng ký.")

    rule = FallRule() if fall else None
    faces = None if fall else FaceMatch(options.models, options.enrolled, options.face_threshold)
    visitors = DoorVisitors(options.guard_start, options.guard_end, faces.similarity) if faces is not None else None
    person_overlay = PersonOverlay() if fall and observe_frame is not None else None
    models = options.models.resolve()
    zone = options.zone or ("Phòng khách" if fall else "Cửa sau")
    previous_box = None
    previous_time = -1.0
    with closing(mp4_frames(video)) as frames:
        for seconds, frame in frames:
            detected_at = start + timedelta(seconds=seconds)
            if fall:
                nearby = previous_box if seconds - previous_time <= 0.35 else None
                person = detect_person(frame, models, nearby)
                box = person[0] if person else None
                if box is not None:
                    previous_box, previous_time = box, seconds
                pose = body_pose(person[1]) if person else None
                if observe_frame is not None:
                    observe_frame(person_overlay.observe(seconds, frame, person, pose))
                alerts = int(rule.observe(seconds, pose, box))
            else:
                visible = faces.observations(seconds, frame, detect_people(frame, models))
                if observe_frame is not None:
                    observe_frame(visible[0].overlay if visible else FrameOverlay(seconds, None))
                clock_time = detected_at.time() if options.use_recorded_hours else None
                alerts = visitors.observe(seconds, clock_time, visible)
            for _ in range(alerts):
                yield VideoDetection(options.mode, seconds, detected_at, zone, options.camera_name)


def analyze_video(video: Path, store: Store, options: VideoOptions):
    with closing(scan_video(video, options)) as detections:
        detection = next(detections, None)
        return detection.save(store, str(uuid4())) if detection else None
