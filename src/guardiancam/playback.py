from bisect import bisect_left, bisect_right
from collections import deque
from contextlib import closing
from dataclasses import replace
from datetime import datetime, time
from operator import attrgetter
from pathlib import Path
from threading import Event, Lock
from uuid import uuid4

from src.guardiancam.analysis import VideoDetection, VideoOptions, scan_video
from src.guardiancam.rules import within_guard_hours
from src.guardiancam.store import Store
from src.guardiancam.vision import FrameOverlay

FRAME_TIME = attrgetter("seconds")


class ScanCancelledError(Exception):
    pass


class VideoPlayback:
    """Publish each detection when both the scanner and playback reach its timestamp."""

    def __init__(self, store: Store, job_id: str | None = None, *, guard_hours: tuple[time, time] | None = None):
        self.id = job_id or str(uuid4())
        self.status = "uploading"
        self.error = None
        self.store = store
        self._guard_hours = guard_hours
        self._played_through = -1.0
        self._pending: deque[VideoDetection] = deque()
        self._events = []
        self._overlay_frames: list[FrameOverlay] = []
        self._lock = Lock()
        self._cancelled = Event()

    def cancel(self):
        self._cancelled.set()

    def scan(self, video: Path, options: VideoOptions):
        if self._cancelled.is_set():
            raise ScanCancelledError
        with closing(scan_video(video, options, observe_frame=self.record_frame)) as detections:
            for detection in detections:
                self.stage(detection)

    def record_frame(self, frame: FrameOverlay):
        if self._cancelled.is_set():
            raise ScanCancelledError
        with self._lock:
            self._overlay_frames.append(frame)

    def stage(self, detection: VideoDetection):
        with self._lock:
            self._pending.append(detection)
            self._publish_due()

    def advance(self, seconds: float, played_through: float = 0):
        with self._lock:
            self._played_through = max(self._played_through, seconds, played_through)
            self._publish_due()
            start = bisect_left(self._overlay_frames, seconds - 0.4, key=FRAME_TIME)
            end = bisect_right(self._overlay_frames, seconds + 0.7, key=FRAME_TIME)
            return {**self._snapshot(), "overlay_frames": self._overlay_frames[start:end]}

    def finish(self, status: str, error: str | None = None):
        with self._lock:
            self.status = status
            self.error = error

    def snapshot(self):
        with self._lock:
            return self._snapshot()

    def _publish_due(self):
        while self._pending and self._pending[0].seconds <= self._played_through:
            detection = self._pending[0]
            if self._guard_hours is not None:
                now = datetime.now().astimezone()
                if not within_guard_hours(now.time(), *self._guard_hours):
                    return
                detection = replace(detection, detected_at=now)
            event_id = self.id if not self._events else f"{self.id}-{len(self._events) + 1}"
            event = detection.save(self.store, event_id)
            self._pending.popleft()
            self._events.append({"id": event["id"], "type": event["type"], "video_seconds": event["video_seconds"]})

    def _snapshot(self):
        return {
            "id": self.id,
            "status": self.status,
            "error": self.error,
            "events": list(self._events),
            "pending_count": len(self._pending),
        }
