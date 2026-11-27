import asyncio
import errno
import hashlib
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime
from datetime import time as local_time
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints, model_validator
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from src.guardiancam.analysis import MODELS, VideoOptions, warm_pose_model
from src.guardiancam.playback import ScanCancelledError, VideoPlayback
from src.guardiancam.rules import within_guard_hours
from src.guardiancam.store import EventNotFoundError, ReviewConflictError, Store, open_store
from src.guardiancam.vision import enrollment_photos

COOKIE = "guardiancam_session"
SESSION_SECONDS = 8 * 60 * 60
WEB = Path(__file__).with_name("web")
ACCOUNT_NAMES = {"owner": "Chủ hộ", "caregiver": "Trần Đức Mạnh"}
LOCAL_HOUR_PATTERN = r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$"
CameraLabel = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=70)]
CameraMode = Literal["fall", "intrusion"]
logger = logging.getLogger(__name__)


class Login(BaseModel):
    username: Literal["owner", "caregiver"]
    password: str = Field(min_length=1, max_length=256)


class Resolution(BaseModel):
    outcome: Literal["confirmed_fall", "checked", "false_alarm"]


class PlaybackPosition(BaseModel):
    seconds: float = Field(ge=0, allow_inf_nan=False)


class MonitorPosition(PlaybackPosition):
    played_through: float = Field(default=0, ge=0, allow_inf_nan=False)
    retry: bool = False


class CameraConfig(BaseModel):
    name: CameraLabel
    zone_name: CameraLabel
    guard_start: str = Field(pattern=LOCAL_HOUR_PATTERN)
    guard_end: str = Field(pattern=LOCAL_HOUR_PATTERN)

    @model_validator(mode="after")
    def validate_schedule(self):
        if self.guard_start == self.guard_end:
            raise ValueError("Giờ bắt đầu và kết thúc giám sát phải khác nhau.")
        return self


def password_hash(password: str, salt: bytes):
    return hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1)


def windows_connection_reset(context):
    error = context.get("exception")
    if not isinstance(error, ConnectionResetError) or getattr(error, "winerror", None) != 10054:
        return False
    trace = error.__traceback__
    while trace is not None:
        frame = trace.tb_frame
        if (
            frame.f_code.co_name == "_call_connection_lost"
            and frame.f_globals.get("__name__") == "asyncio.proactor_events"
        ):
            return True
        trace = trace.tb_next
    return False


@asynccontextmanager
async def handle_windows_disconnects():
    if os.name != "nt":
        yield
        return
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()

    def handle_exception(active_loop, context):
        if windows_connection_reset(context):
            logger.debug("Kết nối đã được đóng phía máy khách trong khi dọn kết nối Windows.")
        elif previous is None:
            active_loop.default_exception_handler(context)
        else:
            previous(active_loop, context)

    loop.set_exception_handler(handle_exception)
    try:
        yield
    finally:
        loop.set_exception_handler(previous)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.store = open_store()
    app.state.salt = secrets.token_bytes(16)
    app.state.accounts = {}
    app.state.sessions = {}
    app.state.video_job = None
    app.state.video_task = None
    app.state.monitor_jobs = {}
    app.state.pose_warmup = None
    for role in ACCOUNT_NAMES:
        password = os.getenv(f"GUARDIANCAM_{role.upper()}_PASSWORD", "")
        if len(password) < 10:
            raise RuntimeError(f"Đặt GUARDIANCAM_{role.upper()}_PASSWORD dài ít nhất 10 ký tự.")
        app.state.accounts[role] = password_hash(password, app.state.salt)
    async with handle_windows_disconnects():
        try:
            yield
        finally:
            tasks = []
            for job, task in app.state.monitor_jobs.values():
                job.cancel()
                tasks.append(task)
            if app.state.video_job is not None:
                app.state.video_job.cancel()
            tasks.extend(task for task in (app.state.video_task, app.state.pose_warmup) if task is not None)
            await asyncio.gather(*tasks)


app = FastAPI(title="GuardianCam Home MVP 1", lifespan=lifespan, docs_url=None, redoc_url=None)
app.mount("/assets", StaticFiles(directory=WEB), name="assets")


async def current_user(request: Request):
    key = request.cookies.get(COOKIE)
    session = request.app.state.sessions.get(key)
    if not session or session[1] <= time.monotonic():
        request.app.state.sessions.pop(key, None)
        raise HTTPException(401, "Phiên đã hết hạn. Hãy đăng nhập lại.")
    return session[0]


async def owner_user(role: str = Depends(current_user)):
    if role != "owner":
        raise HTTPException(403, "Chỉ chủ hộ được cấu hình camera và gửi video.")
    return role


def account(role: str):
    return {"role": role, "name": ACCOUNT_NAMES[role]}


@app.get("/", include_in_schema=False)
def dashboard():
    return FileResponse(WEB / "index.html")


@app.get("/api/health")
def health():
    return {"status": "ok", "input": "mp4"}


@app.get("/api/camera")
async def get_camera(request: Request, response: Response, _role: str = Depends(owner_user)):
    response.headers["Cache-Control"] = "no-store"
    state = request.app.state
    if state.pose_warmup is None:
        state.pose_warmup = asyncio.create_task(prepare_pose_model())
    return await run_in_threadpool(state.store.get_camera)


@app.put("/api/camera")
def update_camera(body: CameraConfig, request: Request, _role: str = Depends(owner_user)):
    return request.app.state.store.save_camera(**body.model_dump())


def camera_video_path(store: Store, mode: CameraMode):
    return store.path.with_name(f"{store.path.name}-videos") / f"{mode}.mp4"


def camera_feed_payload(store: Store, config: dict, role: str):
    mode = config["mode"]
    schedule = {"guard_window": f"{config['guard_start']}–{config['guard_end']}"} if mode == "intrusion" else {}
    try:
        version = camera_video_path(store, mode).stat().st_mtime_ns
    except FileNotFoundError:
        video_url = None
        monitor_url = None
    else:
        video_url = f"/api/cameras/{mode}/video?v={version}"
        monitor_url = f"/api/cameras/{mode}/monitor?v={version}"
    if role != "owner":
        config = {key: config[key] for key in ("mode", "name", "zone_name")}
    return {**config, **schedule, "video_url": video_url, "monitor_url": monitor_url}


@app.get("/api/cameras")
def camera_feeds(request: Request, response: Response, role: str = Depends(current_user)):
    response.headers["Cache-Control"] = "no-store"
    store = request.app.state.store
    return [camera_feed_payload(store, config, role) for config in store.list_camera_feeds()]


@app.put("/api/cameras/{mode}")
def update_camera_feed(mode: CameraMode, body: CameraConfig, request: Request, role: str = Depends(owner_user)):
    store = request.app.state.store
    config = store.save_camera_feed(mode, **body.model_dump())
    return camera_feed_payload(store, config, role)


@app.get("/api/cameras/{mode}/video")
def camera_video(mode: CameraMode, request: Request, v: int | None = None, _role: str = Depends(current_user)):
    video = camera_video_path(request.app.state.store, mode)
    try:
        info = video.stat()
    except FileNotFoundError as exc:
        raise HTTPException(404, "Camera này chưa có video MP4.") from exc
    if v is not None and v != info.st_mtime_ns:
        raise HTTPException(409, "Video đã thay đổi. Hãy tải lại trang để phát video mới.")
    return FileResponse(
        video,
        stat_result=info,
        media_type="video/mp4",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


def require_mp4(request: Request):
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "video/mp4":
        raise HTTPException(415, "Hãy chọn tệp video MP4.")


async def receive_mp4(request: Request, video: Path):
    has_content = False
    try:
        with video.open("wb") as output:
            async for chunk in request.stream():
                if chunk:
                    await run_in_threadpool(output.write, chunk)
                    has_content = True
    except ClientDisconnect as exc:
        raise HTTPException(400, "Đã ngắt kết nối khi gửi video.") from exc
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise HTTPException(507, "Ổ đĩa của thiết bị không đủ dung lượng để lưu video.") from exc
        raise
    if not has_content:
        raise HTTPException(422, "Tệp video trống.")


@app.put("/api/cameras/{mode}/video")
async def save_camera_video(mode: CameraMode, request: Request, role: str = Depends(owner_user)):
    require_mp4(request)
    store = request.app.state.store
    video = camera_video_path(store, mode)
    video.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="upload-", dir=video.parent) as directory:
        incoming = Path(directory) / "input.mp4"
        await receive_mp4(request, incoming)
        try:
            await run_in_threadpool(incoming.replace, video)
        except PermissionError as exc:
            raise HTTPException(409, "Hub đang sử dụng video này. Hãy thử lưu lại sau.") from exc
    config = await run_in_threadpool(store.get_camera_feed, mode)
    return camera_feed_payload(store, config, role)


@app.get("/api/camera/analysis")
async def get_video_job(request: Request, response: Response, _role: str = Depends(owner_user)):
    response.headers["Cache-Control"] = "no-store"
    job = request.app.state.video_job
    return await run_in_threadpool(job.snapshot) if job else None


@app.post("/api/camera/analysis/{job_id}/playback")
async def advance_video(job_id: str, body: PlaybackPosition, request: Request, _role: str = Depends(owner_user)):
    job = request.app.state.video_job
    if job is None or job.id != job_id:
        raise HTTPException(404, "Lượt phát này đã kết thúc trên hub.")
    return await run_in_threadpool(job.advance, body.seconds)


async def prepare_pose_model():
    if (MODELS / "yolov8n-pose.pt").is_file():
        try:
            await run_in_threadpool(warm_pose_model)
        except Exception:
            logger.debug("Chưa thể làm nóng mô hình tư thế", exc_info=True)


def snapshot_camera_video(source: Path, version: int, video: Path):
    try:
        if source.stat().st_mtime_ns == version:
            copyfile(source, video)
            if source.stat().st_mtime_ns == version:
                return
    except FileNotFoundError:
        pass
    raise ValueError("Video camera đã thay đổi. Hãy tải lại trang.")


async def process_video(job, directory, video, options, *, camera_source=None):
    try:
        with directory:
            if camera_source is not None:
                source, version = camera_source
                await run_in_threadpool(snapshot_camera_video, source, version, video)
            await run_in_threadpool(job.scan, video, options)
    except ScanCancelledError:
        job.finish("cancelled")
    except ValueError as exc:
        job.finish("failed", str(exc))
    except Exception:
        logger.exception("Phân tích MP4 thất bại")
        job.finish("failed", "Hub không thể phân tích video. Kiểm tra tệp MP4 và mô hình đã cài.")
    else:
        job.finish("completed")


@app.post("/api/cameras/{mode}/monitor")
async def monitor_camera(
    mode: CameraMode, v: int, body: MonitorPosition, request: Request, _role: str = Depends(current_user)
):
    state = request.app.state
    camera = await run_in_threadpool(state.store.get_camera_feed, mode)
    source = camera_video_path(state.store, mode)
    try:
        version = source.stat().st_mtime_ns
    except FileNotFoundError as exc:
        raise HTTPException(404, "Camera này chưa có video MP4.") from exc
    if v != version:
        raise HTTPException(409, "Video camera đã thay đổi. Hãy tải lại trang để dùng video mới.")

    start = local_time.fromisoformat(camera["guard_start"])
    end = local_time.fromisoformat(camera["guard_end"])
    guard_hours = (start, end) if mode == "intrusion" else None
    schedule = {"guard_window": f"{start:%H:%M}–{end:%H:%M}"} if guard_hours else {}
    if guard_hours and not within_guard_hours(datetime.now().astimezone().time(), *guard_hours):
        return {
            "status": "outside_hours",
            **schedule,
            "events": [],
            "overlay_frames": [],
        }
    # Keep one set of events per video and detector revision across viewers and restarts.
    job_id = f"monitor-{mode}-{v}-r2"
    if mode == "intrusion":
        job_id += f"-{start:%H%M}-{end:%H%M}"
    current = state.monitor_jobs.get(mode)
    if current:
        job, task = current
        retry = job.status == "cancelled" or (job.status == "failed" and body.retry)
        if job.id == job_id and not (retry and task.done()):
            snapshot = await run_in_threadpool(job.advance, body.seconds, body.played_through)
            return {**snapshot, **schedule}
        if not task.done():
            job.cancel()
            return {"status": "waiting", "events": [], "overlay_frames": [], **schedule}

    enrolled = Path(os.getenv("GUARDIANCAM_ENROLLED_DIR", "data/enrolled")) if mode == "intrusion" else None
    options = VideoOptions(
        mode=mode,
        camera_name=camera["name"],
        zone=camera["zone_name"],
        recorded_at=datetime.now().astimezone(),
        enrolled=enrolled,
        guard_start=start,
        guard_end=end,
        use_recorded_hours=False,
    )
    job = VideoPlayback(state.store, job_id, guard_hours=guard_hours)
    directory = TemporaryDirectory(prefix="guardiancam-monitor-", dir=state.store.path.parent)
    job.finish("processing")
    task = asyncio.create_task(
        process_video(job, directory, Path(directory.name) / "input.mp4", options, camera_source=(source, version))
    )
    state.monitor_jobs[mode] = (job, task)
    snapshot = await run_in_threadpool(job.advance, body.seconds, body.played_through)
    return {**snapshot, **schedule}


@app.post("/api/camera/analysis", status_code=202)
async def submit_video(
    request: Request,
    mode: CameraMode,
    recorded_at: datetime | None = None,
    _role: str = Depends(owner_user),
):
    return await start_video_analysis(request, mode, recorded_at)


@app.post("/api/cameras/{mode}/analysis", status_code=202)
async def submit_camera_video(
    request: Request,
    mode: CameraMode,
    recorded_at: datetime | None = None,
    saved_video: bool = False,
    _role: str = Depends(owner_user),
):
    store = request.app.state.store
    camera = await run_in_threadpool(store.get_camera_feed, mode)
    source = camera_video_path(store, mode) if saved_video else None
    return await start_video_analysis(request, mode, recorded_at, camera=camera, source=source)


async def start_video_analysis(
    request: Request, mode: CameraMode, recorded_at: datetime | None, *, camera=None, source=None
):
    if source is None:
        require_mp4(request)
    elif not source.is_file():
        raise HTTPException(404, "Camera này chưa có video MP4.")
    if mode == "intrusion" and recorded_at is None:
        raise HTTPException(422, "Hãy nhập thời điểm quay để đối chiếu giờ giám sát.")
    if recorded_at is not None and recorded_at.utcoffset() is None:
        raise HTTPException(422, "Thời điểm quay cần có thông tin múi giờ.")

    enrolled = None
    if mode == "intrusion":
        enrolled = Path(os.getenv("GUARDIANCAM_ENROLLED_DIR", "data/enrolled"))
        try:
            await run_in_threadpool(enrollment_photos, enrolled)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

    state = request.app.state
    previous = state.video_job
    if previous and previous.status in {"uploading", "processing"}:
        raise HTTPException(409, "Hub đang xử lý video khác. Hãy chờ lượt đó kết thúc.")

    job = VideoPlayback(state.store)
    directory = TemporaryDirectory(prefix="guardiancam-upload-", dir=state.store.path.parent)
    video = Path(directory.name) / "input.mp4"
    state.video_job = job
    try:
        if camera is None:
            camera = await run_in_threadpool(state.store.get_camera)
        if source is None:
            await receive_mp4(request, video)
        else:
            await run_in_threadpool(copyfile, source, video)
        if state.pose_warmup is None:
            state.pose_warmup = asyncio.create_task(prepare_pose_model())
        await asyncio.shield(state.pose_warmup)
    except BaseException:
        state.video_job = previous
        directory.cleanup()
        raise

    options = VideoOptions(
        mode=mode,
        camera_name=camera["name"],
        zone=camera["zone_name"],
        recorded_at=recorded_at,
        enrolled=enrolled,
        guard_start=local_time.fromisoformat(camera["guard_start"]),
        guard_end=local_time.fromisoformat(camera["guard_end"]),
    )
    job.finish("processing")
    state.video_task = asyncio.create_task(process_video(job, directory, video, options))
    return job.snapshot()


@app.post("/api/session")
async def login(body: Login, request: Request, response: Response):
    state = request.app.state
    digest = await run_in_threadpool(password_hash, body.password, state.salt)
    if not secrets.compare_digest(digest, state.accounts[body.username]):
        raise HTTPException(401, "Tài khoản hoặc mật khẩu chưa đúng.")
    now = time.monotonic()
    for key, (_, deadline) in list(state.sessions.items()):
        if deadline <= now or key == request.cookies.get(COOKIE):
            state.sessions.pop(key, None)
    key = secrets.token_urlsafe(32)
    state.sessions[key] = (body.username, now + SESSION_SECONDS)
    response.set_cookie(
        COOKIE, key, max_age=SESSION_SECONDS, httponly=True, samesite="strict", secure=request.url.scheme == "https"
    )
    response.headers["Cache-Control"] = "no-store"
    return account(body.username)


@app.get("/api/session")
def get_session(response: Response, role: str = Depends(current_user)):
    response.headers["Cache-Control"] = "no-store"
    return account(role)


@app.delete("/api/session", status_code=204)
async def logout(request: Request):
    request.app.state.sessions.pop(request.cookies.get(COOKIE), None)
    response = Response(status_code=204)
    response.delete_cookie(COOKIE)
    return response


@app.get("/api/events")
def events(request: Request, response: Response, _role: str = Depends(current_user)):
    response.headers["Cache-Control"] = "no-store"
    return request.app.state.store.list_events()


@app.get("/api/events/{event_id}")
def event(event_id: str, request: Request, response: Response, _role: str = Depends(current_user)):
    response.headers["Cache-Control"] = "no-store"
    try:
        return request.app.state.store.get_event(event_id)
    except EventNotFoundError as exc:
        raise HTTPException(404, "Không tìm thấy cảnh báo.") from exc


def update_event(request, event_id, role, outcome=None):
    try:
        return request.app.state.store.review(event_id, role, outcome)
    except EventNotFoundError as exc:
        raise HTTPException(404, "Không tìm thấy cảnh báo.") from exc
    except ReviewConflictError as exc:
        raise HTTPException(409, "Trạng thái đã thay đổi. Hãy kiểm tra kết quả mới nhất.") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@app.post("/api/events/{event_id}/acknowledge")
def acknowledge(event_id: str, request: Request, role: str = Depends(current_user)):
    return update_event(request, event_id, role)


@app.post("/api/events/{event_id}/resolve")
def resolve(event_id: str, body: Resolution, request: Request, role: str = Depends(current_user)):
    return update_event(request, event_id, role, body.outcome)
