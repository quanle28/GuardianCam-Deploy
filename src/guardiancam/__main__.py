import argparse
from datetime import UTC, datetime, time
from pathlib import Path

from src.guardiancam.analysis import REASONS, VideoOptions, analyze_video
from src.guardiancam.store import open_store


def seed_events():
    store = open_store()
    now = datetime.now(UTC)
    for kind, zone in (("fall", "Phòng khách"), ("intrusion", "Cửa sau")):
        store.add_event(
            event_id=f"sample-{kind}", kind=kind, detected_at=now, zone=zone, reason=REASONS[kind], source="sample"
        )
    print("Đã tạo hai cảnh báo dữ liệu mẫu.")


def analyze(args):
    if args.mode == "intrusion" and (args.recorded_at is None or args.enrolled is None):
        raise ValueError("Luồng nghi xâm nhập cần --recorded-at và --enrolled.")

    print(f"Đang phân tích MP4: {args.video.name}", flush=True)
    event = analyze_video(
        args.video,
        open_store(),
        VideoOptions(
            mode=args.mode,
            models=args.models,
            zone=args.zone,
            recorded_at=args.recorded_at,
            enrolled=args.enrolled,
            guard_start=args.guard_start,
            guard_end=args.guard_end,
            face_threshold=args.face_threshold,
        ),
    )
    if event:
        print(f"Đã tạo cảnh báo {event['id']} tại giây {event['video_seconds']:.2f}.")
    else:
        print("Kết thúc video. Chưa có tình huống đạt điều kiện cảnh báo.")


def main():
    parser = argparse.ArgumentParser(description="GuardianCam Home — demo MP4 cục bộ")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("seed", help="Tạo hai sự kiện mẫu để thử giao diện")
    scan = commands.add_parser("analyze", help="Chạy mô hình cục bộ từ một video MP4")
    scan.add_argument("video", type=Path)
    scan.add_argument("--mode", choices=("fall", "intrusion"), required=True)
    scan.add_argument("--models", type=Path, default=Path("data/models"))
    scan.add_argument("--zone")
    scan.add_argument("--recorded-at", type=datetime.fromisoformat)
    scan.add_argument("--enrolled", type=Path)
    scan.add_argument("--guard-start", type=time.fromisoformat, default=time(22))
    scan.add_argument("--guard-end", type=time.fromisoformat, default=time(5))
    scan.add_argument("--face-threshold", type=float, default=0.363)
    args = parser.parse_args()
    try:
        if args.command == "seed":
            seed_events()
        else:
            if not 0 < args.face_threshold < 1:
                raise ValueError("Ngưỡng so khớp phải nằm trong khoảng 0 đến 1.")
            if args.guard_start.tzinfo or args.guard_end.tzinfo:
                raise ValueError("Giờ giám sát dùng HH:MM theo giờ địa phương.")
            analyze(args)
    except (ValueError, OSError, ImportError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
