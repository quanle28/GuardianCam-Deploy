import math
import os
from dataclasses import dataclass
from pathlib import Path

from src.guardiancam.rules import BodyPose

TORSO_JOINTS = (5, 6, 11, 12)
MIN_JOINT_CONFIDENCE = 0.45


@dataclass(frozen=True, slots=True)
class FrameOverlay:
    seconds: float
    box: tuple[float, float, float, float] | None
    joints: tuple[tuple[float, float] | None, ...] = ()
    landmarks: tuple[tuple[float, float], ...] = ()
    similarity: float | None = None
    matched: bool | None = None


@dataclass(frozen=True, slots=True)
class FaceObservation:
    overlay: FrameOverlay
    descriptor: object


def box_overlap(first, second) -> float:
    left, top = max(first[0], second[0]), max(first[1], second[1])
    right, bottom = min(first[2], second[2]), min(first[3], second[3])
    intersection = max(0, right - left) * max(0, bottom - top)
    if not intersection:
        return 0.0
    first_area = (first[2] - first[0]) * (first[3] - first[1])
    second_area = (second[2] - second[0]) * (second[3] - second[1])
    return intersection / (first_area + second_area - intersection)


def normalize(coordinate, dimension):
    return round(max(0, min(1, float(coordinate) / dimension)), 4)


def frame_overlay(seconds, image_size, person):
    if person is None:
        return FrameOverlay(seconds, None)

    height, width = image_size
    (left, top, right, bottom), keypoints = person

    box = (normalize(left, width), normalize(top, height), normalize(right, width), normalize(bottom, height))
    joints = tuple(
        (normalize(x, width), normalize(y, height)) if confidence >= MIN_JOINT_CONFIDENCE else None
        for x, y, confidence in (keypoints[index] for index in TORSO_JOINTS)
    )
    return FrameOverlay(seconds, box, joints)


class PersonOverlay:
    """Refine oversized display boxes when a fixed camera has a clean view of that area."""

    def __init__(self):
        self.reference = None
        self.reference_person = None

    @staticmethod
    def grayscale(frame):
        import cv2

        height, width = frame.shape[:2]
        scaled_width = min(width, 480)
        reduced = cv2.resize(
            frame, (scaled_width, max(1, round(height * scaled_width / width))), interpolation=cv2.INTER_AREA
        )
        return cv2.GaussianBlur(cv2.cvtColor(reduced, cv2.COLOR_BGR2GRAY), (5, 5), 0)

    def observe(self, seconds, frame, person, pose: BodyPose | None):
        if self.reference is None:
            self.reference = self.grayscale(frame)
            self.reference_person = person[0] if person is not None else None
        if person is not None and pose is not None and pose.horizontal >= 0.82:
            box, keypoints = person
            refined = self.foreground_box(frame, box, keypoints)
            person = (refined or box, keypoints)
        return frame_overlay(seconds, frame.shape[:2], person)

    def foreground_box(self, frame, box, keypoints):
        import cv2
        import numpy as np

        left, top, right, bottom = box
        if right - left <= bottom - top:
            return None

        frame_height, frame_width = frame.shape[:2]
        gray = self.grayscale(frame)
        if gray.shape != self.reference.shape:
            return None
        height, width = gray.shape
        sx, sy = width / frame_width, height / frame_height
        box_width, box_height = (right - left) * sx, (bottom - top) * sy
        padding_x, padding_y = max(3, round(box_width * 0.09)), max(3, round(box_height * 0.13))
        x0, y0 = max(0, math.floor(left * sx) - padding_x), max(0, math.floor(top * sy) - padding_y)
        x1, y1 = min(width, math.ceil(right * sx) + padding_x), min(height, math.ceil(bottom * sy) + padding_y)
        if x1 <= x0 or y1 <= y0:
            return None
        if self.reference_person is not None:
            ref_left, ref_top, ref_right, ref_bottom = self.reference_person
            if x0 < ref_right * sx and x1 > ref_left * sx and y0 < ref_bottom * sy and y1 > ref_top * sy:
                return None

        difference = gray.astype(np.int16) - self.reference
        sample = difference[::4, ::4]
        exposure_shift = np.median(sample)
        if np.percentile(np.abs(sample - exposure_shift), 90) > 12:
            return None
        mask = (np.abs(difference[y0:y1, x0:x1] - exposure_shift) > 14).astype(np.uint8)
        mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        count, _, stats, _ = cv2.connectedComponentsWithStats(mask)
        if count <= 1:
            return None
        x, y, span_x, span_y, area = stats[1 + stats[1:, cv2.CC_STAT_AREA].argmax()]
        raw_area = box_width * box_height
        if span_x < 0.60 * box_width or span_y < 0.50 * box_height or area < 0.14 * raw_area:
            return None
        if span_x * span_y >= 0.90 * raw_area:
            return None

        hip_x = (keypoints[11][0] + keypoints[12][0]) / 2 * sx
        hip_y = (keypoints[11][1] + keypoints[12][1]) / 2 * sy
        x, y = x0 + int(x), y0 + int(y)
        if not (x - padding_x <= hip_x <= x + span_x + padding_x and y - padding_y <= hip_y <= y + span_y + padding_y):
            return None
        return ((x - 2) / sx, (y - 2) / sy, (x + span_x + 2) / sx, (y + span_y + 2) / sy)


def face_frame_overlay(seconds, image_size, crop_origin, detection, similarity, threshold):
    height, width = image_size
    left, top = crop_origin
    x, y, face_width, face_height = map(float, detection[:4])

    def project(x, y):
        return normalize(left + x, width), normalize(top + y, height)

    box = (*project(x, y), *project(x + face_width, y + face_height))
    landmarks = tuple(project(float(detection[i]), float(detection[i + 1])) for i in range(4, 14, 2))
    return FrameOverlay(seconds, box, landmarks=landmarks, similarity=similarity, matched=similarity >= threshold)


def weight_file(directory: Path, name: str):
    path = (directory / name).resolve()
    if not path.is_file() or path.stat().st_size < 1_000:
        raise ValueError(f"Thiếu mô hình cục bộ hợp lệ: {path}")
    return path


class Vision:
    def __init__(self, models: Path):
        model_path = weight_file(models, "yolov8n-pose.pt")
        os.environ.setdefault("YOLO_CONFIG_DIR", str(Path("data/yolo-config").resolve()))
        os.environ.setdefault("YOLO_OFFLINE", "true")
        os.environ.setdefault("YOLO_AUTOINSTALL", "false")
        from ultralytics import YOLO, settings

        if settings.get("sync"):
            settings.update({"sync": False})
        self.model = YOLO(str(model_path), task="pose")

    def predict(self, frame, confidence=0.45):
        return self.model.predict(frame, imgsz=640, conf=confidence, device="cpu", verbose=False)[0]

    def person(self, frame, previous_box=None):
        result = self.predict(frame)
        if len(result.boxes) == 1:
            return result.boxes.xyxy[0].cpu().tolist(), result.keypoints.data[0].cpu().tolist()
        if previous_box is None:
            return None
        return self.person_near(frame, previous_box)

    def person_near(self, frame, previous_box):
        height, width = frame.shape[:2]
        x1, y1, x2, y2 = previous_box
        size = y2 - y1
        left, top = max(0, int(x1 - 0.7 * size)), max(0, int(y1 - 0.3 * size))
        right, bottom = min(width, math.ceil(x2 + 0.7 * size)), min(height, math.ceil(y2 + 0.45 * size))
        if left >= right or top >= bottom:
            return None
        cropped = self.predict(frame[top:bottom, left:right], confidence=0.30)
        candidates = [
            tuple(value + offset for value, offset in zip(box, (left, top, left, top)))
            for box in cropped.boxes.xyxy.cpu().tolist()
        ]
        if not candidates:
            return None
        index = max(range(len(candidates)), key=lambda index: box_overlap(candidates[index], previous_box))
        box = candidates[index]
        if box_overlap(box, previous_box) < 0.25:
            return None
        points = [(x + left, y + top, conf) for x, y, conf in cropped.keypoints.data[index].cpu().tolist()]
        return box, points

    def person_boxes(self, frame):
        return self.predict(frame).boxes.xyxy.cpu().tolist()


def body_pose(keypoints):
    left_shoulder, right_shoulder, left_hip, right_hip = (keypoints[index] for index in TORSO_JOINTS)
    if min(point[2] for point in (left_shoulder, right_shoulder, left_hip, right_hip)) < MIN_JOINT_CONFIDENCE:
        return None

    shoulder_x = (left_shoulder[0] + right_shoulder[0]) / 2
    shoulder_y = (left_shoulder[1] + right_shoulder[1]) / 2
    hip_x = (left_hip[0] + right_hip[0]) / 2
    hip_y = (left_hip[1] + right_hip[1]) / 2
    dx, dy = shoulder_x - hip_x, shoulder_y - hip_y
    length = math.hypot(dx, dy)
    if length < 12:
        return None
    ankle_y = max((y for _, y, confidence in keypoints[15:17] if confidence >= MIN_JOINT_CONFIDENCE), default=None)
    return BodyPose(hip_y, length, abs(dx) / length, shoulder_y, ankle_y)


def mp4_frames(video: Path):
    import cv2

    capture = cv2.VideoCapture(str(video))
    try:
        if not capture.isOpened():
            raise ValueError("Không mở được video MP4.")
        fps = capture.get(cv2.CAP_PROP_FPS)
        if not math.isfinite(fps) or fps < 3:
            raise ValueError("Video cần FPS hợp lệ từ 3 FPS trở lên.")
        last_sample = -math.inf
        previous_timestamp = None
        index = 0
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            seconds = capture.get(cv2.CAP_PROP_POS_MSEC) / 1_000
            if not math.isfinite(seconds) or seconds < 0:
                seconds = index / fps
            if previous_timestamp is not None and seconds <= previous_timestamp:
                seconds = previous_timestamp + 1 / fps
            previous_timestamp = seconds
            index += 1
            if seconds - last_sample >= 0.095:
                last_sample = seconds
                yield seconds, frame
        if index == 0:
            raise ValueError("Video không có khung hình đọc được.")
    finally:
        capture.release()


def enrollment_photos(directory: Path) -> list[Path]:
    directory = directory.resolve()
    try:
        photos = sorted(
            photo
            for photo in directory.iterdir()
            if photo.suffix.lower() in {".jpg", ".jpeg", ".png"} and photo.is_file()
        )
    except (FileNotFoundError, NotADirectoryError):
        photos = []
    except OSError as exc:
        raise ValueError(f"Không mở được thư mục ảnh đăng ký «{directory}». Hãy kiểm tra quyền truy cập.") from exc

    if not photos:
        raise ValueError(
            f"Chưa có ảnh đăng ký trong «{directory}». Hãy đặt vào đó ít nhất một ảnh JPG, JPEG hoặc PNG "
            "có đúng một khuôn mặt rõ rồi phân tích lại."
        )
    return photos


class FaceMatch:
    def __init__(self, models: Path, enrolled: Path, threshold: float):
        photos = enrollment_photos(enrolled)
        import cv2
        import numpy as np

        self.detector = cv2.FaceDetectorYN.create(
            str(weight_file(models, "face_detection_yunet_2023mar.onnx")), "", (320, 320), 0.85
        )
        self.recognizer = cv2.FaceRecognizerSF.create(
            str(weight_file(models, "face_recognition_sface_2021dec.onnx")), ""
        )
        self.enrolled = []
        self.threshold = threshold
        for photo in photos:
            unreadable = f"Không đọc được ảnh đăng ký «{photo.name}». Hãy mở ảnh và lưu lại ở dạng JPG hoặc PNG."
            try:
                data = photo.read_bytes()
                image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR) if data else None
            except (OSError, cv2.error) as exc:
                raise ValueError(unreadable) from exc
            if image is None:
                raise ValueError(unreadable)
            face = self.feature(image)
            if face is None:
                raise ValueError(f"Ảnh đăng ký «{photo.name}» cần có đúng một khuôn mặt đủ rõ.")
            self.enrolled.append(face)

    def _find_face(self, image):
        height, width = image.shape[:2]
        if min(width, height) < 48:
            return None
        self.detector.setInputSize((width, height))
        _, faces = self.detector.detect(image)
        if faces is None or len(faces) != 1 or min(faces[0][2:4]) < 48:
            return None
        return faces[0]

    def _descriptor(self, image, face):
        return self.recognizer.feature(self.recognizer.alignCrop(image, face)).copy()

    def feature(self, image):
        face = self._find_face(image)
        return self._descriptor(image, face) if face is not None else None

    def similarity(self, first, second):
        import cv2

        return self.recognizer.match(first, second, cv2.FaceRecognizerSF_FR_COSINE)

    def compare_frame(self, seconds, frame, box):
        height, width = frame.shape[:2]
        left, top, right, bottom = map(int, box)
        left, top = max(0, left), max(0, top)
        crop = frame[top : min(height, bottom), left : min(width, right)]
        face = self._find_face(crop)
        if face is None:
            return None

        descriptor = self._descriptor(crop, face)
        similarity = max(self.similarity(descriptor, known) for known in self.enrolled)
        if not math.isfinite(similarity):
            return None
        overlay = face_frame_overlay(seconds, (height, width), (left, top), face, similarity, self.threshold)
        return FaceObservation(overlay, descriptor)

    def observations(self, seconds, frame, boxes):
        faces = []
        for box in boxes:
            face = self.compare_frame(seconds, frame, box)
            if face is not None and not any(box_overlap(face.overlay.box, old.overlay.box) > 0.55 for old in faces):
                faces.append(face)
        return faces
