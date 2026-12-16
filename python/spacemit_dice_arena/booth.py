# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Optional single-address exhibit. Opening the portal never starts a robot operation."""

from contextlib import closing
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from http.cookies import SimpleCookie
import json
import os
from pathlib import Path
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, urlsplit

from calibration.web import server as calibration
from calibration.web.common import CODE, CONFIG, HARDWARE, lock_file, occupied, read
from .address import web_urls
from .service import _read_json, _running, booth_address, booth_peer

WEB = Path(__file__).with_name("booth_web")
LOOPBACK = "127.0.0.1"
COOKIE = "dice_booth"
PHRASE = "请确认机械臂已停稳、空手，骰盅已放好，工作区内无人"


def block_reason(status):
    if status.get("active") or status.get("busy") or status.get("recovery_required"):
        return "设备仍被占用或等待检查，请先处理标定工作台上的提示。"
    if not status.get("handoff_ready"):
        return status.get("handoff_reason") or "请先检查设备并确认机械臂已归位。"
    if not (status.get("result") or {}).get("quality_passed") or not status.get("applied"):
        return "请完成标定，确认质量达标并应用结果。"
    if not status.get("table_ready"):
        return "请重新登记桌面。"
    return ""


def allowed_game_post(path, command):
    if path == "/api/session/actions":
        return command.get("action") in (
            "activity",
            "wake",
            "select",
            "navigate",
            "enter",
            "intent",
            "exit",
        )
    return bool(re.fullmatch(r"/api/game/rounds/[a-zA-Z0-9_-]+/speech", path))


@dataclass
class Inspection:
    owner: str
    job_id: str
    deadline: float
    device: Path
    finishing: bool = False


class Booth:
    """Serialize device changes, not event streams. Only one process may use the hardware."""

    def __init__(self, context, service):
        self.context = context
        self.service = service
        self.lock = threading.RLock()
        self.display = self.token = ""
        self.process = None
        self.check = None
        self.stopping = False
        self.shutdown_token = secrets.token_urlsafe(24)
        self.port = None
        self.error = ""
        self.runtime = context.local("dice_arena/service")
        self.settings = context.local("dice_arena/config.json")

    def player(self, key):
        return bool(key and secrets.compare_digest(key, self.display))

    def interrupted(self):
        cfg = read(self.context.local("cup_application.json"), {})
        return any(
            os.path.lexists(self.context.local(p))
            for p in ("runtime/task_state.json", cfg.get("state_file", "runtime/task_state.json"))
        )

    def check_device(self, expected=None):
        """Calibration workers interpret relative overrides from their working directory."""
        selected = self.context.local("device.yaml").resolve()
        override = os.environ.get("MANIPULATION_DEVICE")
        if override and (CODE / override).resolve() != selected:
            raise ValueError("标定与游戏的设备不一致，请检查 MANIPULATION_DEVICE 设置。")
        if expected is not None and expected != selected:
            raise ValueError("当前设备与原设备不符，请核对设备选择并重新检查。")
        return selected

    def recover(self):
        """Use the same checked recovery as the game. Never unlink a task file here."""
        if self.process or not self.interrupted():
            raise ValueError("当前没有待处理的空闲抓杯任务。")
        status = self.service.snapshot()
        if status["active"] or status["busy"] or status["recovery_required"]:
            raise ValueError("请先完成设备检查，确认没有正在运行的作业。")
        from cup_shake import CupApplication

        self.service.invalidate_inspection()
        try:
            config = self.context.local("cup_application.json")
            with closing(CupApplication(config, require_round_preparation=True)) as app:
                self.check_device(app.path("device_plan"))
                app.connect(vision=False)
                result = app.command("recover_round", timeout_seconds=30)
        except (RuntimeError, OSError) as exc:
            raise ValueError("无法恢复抓杯任务，请检查设备连接和使能状态后重试。") from exc
        if result["status"] != "completed":
            raise ValueError(result.get("reason") or "未通过恢复检查，请检查设备。")

    def environment(self):
        ctx = self.context
        env = ctx.environment()
        lib = str(ctx.prefix / ctx.layout["libdir"])
        env["LD_LIBRARY_PATH"] = os.pathsep.join(filter(None, [lib, env.get("LD_LIBRARY_PATH")]))
        return env

    def prepare_config(self):
        ctx = self.context
        root = ctx.data("dice_arena")
        for program in ("game/vision/yolov8_objdetect/bin/yolov8_camera", "mediamtx/mediamtx"):
            path = root / program
            if not path.is_file() or not os.access(path, os.X_OK):
                raise ValueError(f"展台缺少可运行的 {path.name}，请工程师检查安装。")
        config = ctx.local("cup_application.json")
        if not config.exists():
            subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "cup_shake.operator",
                    "--prefix",
                    str(ctx.prefix),
                    "--site",
                    str(ctx.site),
                    "configure",
                ],
                env=self.environment(),
                timeout=45,
                check=True,
            )
        app = read(config)
        planner = app["planner"]
        if (
            app["schema_version"] != 3
            or planner["type"] != "green_cup"
            or ctx.local(planner["config"]).resolve() != ctx.local("green_cup.json").resolve()
            or ctx.local(app["device_plan"]).resolve() != ctx.plan_for("nero").resolve()
            or not app.get("state_file")
        ):
            raise ValueError("抓杯配置与当前设备不符，请工程师核对。")
        for key in ("executable", "policy_library", "device_plan"):
            if not ctx.local(app[key]).is_file():
                raise ValueError("抓杯配置引用的程序或设备文件不存在，请检查安装。")
        settings = read(
            self.settings if self.settings.is_file() else root / "game/backend/config.json"
        )
        if settings.get("input_board_enable") is not True:
            raise ValueError("展会模式需要启用共享会话。")

    def begin_check(self):
        """The game shortcut starts only the inspection worker."""
        if self.process:
            raise ValueError("游戏已在运行，请返回原来的游戏页面。")
        if self.interrupted():
            raise ValueError("上次抓杯中断，请工作人员检查现场并恢复。")
        status = self.service.snapshot()
        if status.get("active") or status.get("busy"):
            raise ValueError("设备正在使用，请等待当前操作结束。")
        if not status.get("applied") or not (status.get("result") or {}).get("quality_passed"):
            raise ValueError("请工作人员检查标定结果，达标并应用后再开始。")
        if not status.get("table_ready"):
            raise ValueError("请工作人员先登记桌面。")
        device = self.check_device()
        owner = secrets.token_urlsafe(32)
        job = self.service.start("inspect", {"prepared": True}, owner, {})
        self.check = Inspection(owner, job["id"], time.monotonic() + 30, device)
        self.error = ""
        return owner

    def poll_check(self, owner):
        """Only the browser that started this job may finish it and claim the game."""
        check = self.check
        if not (
            check
            and isinstance(owner, str)
            and owner.isascii()
            and secrets.compare_digest(owner, check.owner)
        ):
            raise PermissionError("检查已结束或已失效，请重新开始。")
        status = self.service.snapshot(owner)
        job = status.get("job") or {}
        if job.get("id") != check.job_id or job.get("action") != "inspect":
            self.check = None
            raise ValueError("设备检查已变更，请重新开始。")
        if time.monotonic() >= check.deadline:
            self.check = None
            if status.get("active") and status.get("owns_job"):
                self.service.cancel(owner, reason="首页设备检查超时")
            raise ValueError("检查超时，请检查相机和机械臂连接后重试。")
        if status.get("active"):
            if not status.get("owns_job"):
                self.check = None
                raise ValueError("设备正在使用，请稍后重试。")
            try:
                self.service.heartbeat(owner)
                if status.get("inspection_connected") and not check.finishing:
                    self.service.command(owner, "finish")
                    check.finishing = True
            except calibration.ConflictError:
                # A worker can exit between the snapshot and heartbeat. Re-read on
                # the next poll rather than handing off on the earlier snapshot.
                pass
            return None
        self.check = None
        if (
            job.get("status") != "completed"
            or job.get("needs_device_check")
            or not (job.get("stop") or {}).get("confirmed")
            or not status.get("inspection_ready")
        ):
            raise ValueError("设备检查未通过，请检查相机、机械臂连接和使能状态后重试。")
        if reason := block_reason(status):
            raise ValueError(reason)
        return self.open_game(check.device)

    def open_game(self, checked_device=None):
        if self.process:
            raise ValueError("游戏已启动，请勿重复操作。")
        if self.interrupted():
            raise ValueError("上次抓杯任务中断，请先确认现场。")
        reason = block_reason(self.service.snapshot())
        if reason:
            raise ValueError(reason)
        device = self.check_device(checked_device)
        self.prepare_config()
        # Configuration may take time. The original proof may have expired or a device
        # may have been claimed while the first-time configuration was generated.
        reason = block_reason(self.service.snapshot())
        if reason or self.interrupted():
            raise ValueError(reason or "上次抓杯任务中断，请先确认现场。")
        self.check_device(device)
        # Never reuse a pre-game home observation after the operator returns.
        self.check = None
        self.service.invalidate_inspection()
        self.token = secrets.token_hex(32)
        with socket.socket() as sock:
            sock.bind((LOOPBACK, 0))
            self.port = sock.getsockname()[1]
        ctx = self.context
        cmd = [
            sys.executable,
            "-u",
            "-m",
            "spacemit_dice_arena.operator",
            "--prefix",
            str(ctx.prefix),
            "--site",
            str(ctx.site),
            "run",
            "--managed",
            "--host",
            LOOPBACK,
            "--port",
            str(self.port),
        ]
        with (self.runtime / "booth-game.log").open("ab") as log:
            self.process = subprocess.Popen(
                cmd,
                env=dict(self.environment(), DICE_EXHIBITION_TOKEN=self.token),
                start_new_session=True,
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
            )
        self.error = ""
        self.display = secrets.token_urlsafe(32)
        return self.display

    def internal(self, handoff=False):
        conn = HTTPConnection(LOOPBACK, self.port, timeout=4 if handoff else 1)
        try:
            if handoff:
                conn.request(
                    "POST",
                    "/api/internal/handoff",
                    body=b"",
                    headers={"Authorization": "Bearer " + self.token},
                )
            else:
                conn.request(
                    "GET", "/api/internal/ready", headers={"Authorization": "Bearer " + self.token}
                )
            response = conn.getresponse()
            return json.load(response) if response.status == 200 else {}
        finally:
            conn.close()

    def running(self):
        if self.process and self.process.poll() is not None:
            self.error = "游戏进程已退出，请核对模型、视频服务和设备连接后重新检查。"
            self.process = None
            self.display = ""
        return self.process is not None

    def ready(self):
        try:
            health = self.internal()
            return health.get("ok") is True and health.get("service_pid") == self.process.pid
        except (HTTPException, OSError, ValueError):
            return False

    def stop_game(self):
        if not self.running():
            return
        result = self.internal(handoff=True)
        if result.get("ok") is not True or result.get("draining") is not True:
            raise ValueError("请先退出本局，等待归位和后台任务结束，再切换。")
        self.process.terminate()
        self.process.wait(timeout=45)
        self.process = None
        self.display = ""

    def request_stop(self):
        # Serialize with Web actions, including the gap between inspection and game startup.
        # Never queue a stop behind a long-running operation.
        if not self.lock.acquire(blocking=False):
            raise ValueError("工作台正在处理操作，请稍后重试。")
        try:
            if self.stopping:
                raise ValueError("工作台正在关闭。")
            if self.running():
                raise ValueError("请先退出本局，等机械臂停稳后在网页点击「停止接待，返回首页」。")
            if self.check and time.monotonic() < self.check.deadline:
                raise ValueError("正在检查设备，请等待检查结束。")
            if self.service.active is not None or occupied():
                raise ValueError("设备正在使用，请等待检查、归位或标定作业结束后再关闭工作台。")
            self.stopping = True
        finally:
            self.lock.release()


class BoothServer(calibration.Server):
    """Poll the site-local CLI alongside HTTP requests."""

    def service_actions(self):
        if self.booth.stopping:
            return
        try:
            client, _ = self.control.accept()
        except OSError:
            return
        with client:
            client.settimeout(0.5)
            try:
                booth_peer(client)
                command = client.recv(16)
                if command == b"status":
                    client.sendall(json.dumps(self.server_address).encode())
                    return
                if command != b"stop":
                    return
                try:
                    self.booth.request_stop()
                except ValueError as exc:
                    client.sendall(str(exc).encode())
                    return
                # BaseServer.shutdown must run outside the serve_forever thread.
                threading.Thread(target=self.shutdown, daemon=True).start()
                client.sendall(b"ok")
            except OSError:
                # A disconnected or unauthorized client must not stop the HTTP loop.
                return


class Handler(calibration.Handler):
    """Use the calibration session when idle and an exclusive player cookie during play."""

    @property
    def booth(self):
        return self.server.booth

    def key(self):
        cookies = SimpleCookie()
        cookies.load(self.headers.get("Cookie", ""))
        value = cookies[COOKIE].value if COOKIE in cookies else ""
        return value if value.isascii() else ""

    def end_headers(self):
        if hasattr(self, "new_key"):
            self.send_header(
                "Set-Cookie", f"{COOKIE}={self.new_key}; HttpOnly; SameSite=Strict; Path=/"
            )
        super().end_headers()

    def send(self, code, payload, content_type="application/json; charset=utf-8", cookie=None):
        if content_type.startswith("text/html") and self.route == "/":
            payload = self.inject_link(payload)
        super().send(code, payload, content_type, cookie)

    @staticmethod
    def inject_link(data):
        return data.replace(b"<head>", b'<head><script src="/booth/nav.js" defer></script>', 1)

    def dispatch(self):
        try:
            self.connection.settimeout(12)
            host = self.host()
            url = urlsplit(self.path)
            self.route = path = url.path
            if self.command == "POST" and self.headers.get("Origin") != "http://" + host:
                raise PermissionError("请求来源不匹配。")
            if path.startswith("/api/internal/"):
                return self.send(404, {})
            if path == "/booth/shutdown" and self.command == "POST":
                # request_stop takes the lock without waiting behind a device operation.
                return self.shutdown_booth()
            if (
                self.command == "POST"
                and path in ("/api/heartbeat", "/api/cancel")
                and self.server.service.active is not None
                and self.booth.process is None
                and not self.booth.stopping
            ):
                # A slow HTTP transfer can hold the booth lock past the heartbeat deadline.
                # Neither request starts work. Calibration rechecks the session and tab,
                # then verifies the current job owner under its own mutex.
                return super().do_POST()
            if path == "/booth/audio":
                # PipeWire calls have their own lock and can outlast a calibration heartbeat.
                from . import booth_audio

                if self.command == "GET":
                    return self.send(200, booth_audio.state())
                _, data = self.read_body()
                return self.send(200, booth_audio.update(data))
            with self.booth.lock:
                if self.booth.stopping:
                    return self.send(503, {"error": "工作台正在关闭。", "code": "BOOTH_STOPPING"})
                running = self.booth.running()
                play = self.booth.player(self.key())
                if path.startswith("/booth/"):
                    return self.portal(play, running)
                if path == "/":
                    # Only explicit calibration links open the wizard. A stale game
                    # URL must never send the browser into first-time calibration.
                    modes = parse_qs(url.query, keep_blank_values=True).get("mode", [])
                    wizard = len(modes) == 1 and modes[0] in ("home", "auto", "restore", "first")
                    if (running and (not play or wizard)) or (not running and not wizard):
                        return self.asset("index.html")
                if not running:
                    # Delegate session, CSRF, tab ownership and motion checks unchanged.
                    if self.command == "POST":
                        return super().do_POST()
                    return super().do_GET()
                if not play:
                    raise PermissionError("当前页面没有游戏控制权。")
                port, token = self.booth.port, self.booth.token
                if path == "/" and not self.booth.ready():
                    return self.asset("index.html")
                body = None
                if self.command == "POST":
                    body, command = self.read_body()
                    if not allowed_game_post(path, command):
                        raise PermissionError("此操作不向观众开放。")
                    if (
                        command.get("intent") == "confirm_empty"
                        and self.headers.get("X-Booth-Confirmed") != "1"
                    ):
                        raise PermissionError(PHRASE)
            self.forward(port, token, body)
        except PermissionError as exc:
            self.send(403, {"error": str(exc), "code": "BOOTH_DENIED"})
        except (ValueError, KeyError, TypeError) as exc:
            self.send(409, {"error": str(exc), "code": "BOOTH_UNAVAILABLE"})
        except (OSError, HTTPException, subprocess.SubprocessError):
            self.send(
                503, {"error": "服务尚未就绪，请稍后重试或查看展台日志。", "code": "BOOTH_BUSY"}
            )

    def shutdown_booth(self):
        _, data = self.read_body()
        if data.get("confirmed") is not True:
            raise ValueError("请确认停止工作台服务。")
        # A tab left open before a restart must not shut down the new instance.
        if data.get("token") != self.booth.shutdown_token:
            raise PermissionError("工作台已更新，请刷新页面后重试。")
        self.booth.request_stop()
        try:
            self.send(200, {"stopping": True})
        finally:
            # The HTTP handler runs in a worker; finish the reply before ending the loop.
            self.server.shutdown()

    def start_job(self, body, owner, session):
        # A simultaneous stale calibration and cup task needs a read-only inspection
        # before cup recovery. Do not allow the subsequent HOME or sampling action.
        if body.get("action") != "inspect" and self.booth.interrupted():
            raise ValueError("上次抓杯中断，请先在展台处理。")
        if body.get("action") in HARDWARE:
            self.booth.check_device()
        return super().start_job(body, owner, session)

    def do_GET(self):  # noqa: N802
        self.dispatch()

    def do_POST(self):  # noqa: N802
        self.dispatch()

    def read_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        if (
            self.headers.get_content_type() != "application/json"
            or not 0 < length <= 65536
            or self.headers.get("Transfer-Encoding")
        ):
            raise ValueError("请求长度无效。")
        body = self.rfile.read(length)
        command = json.loads(body)
        if not isinstance(command, dict):
            raise ValueError("请求内容无效。")
        return body, command

    def asset(self, name):
        data = (WEB / name).read_bytes()
        mime = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}
        self.send(200, data, mime[Path(name).suffix] + "; charset=utf-8")

    def portal(self, play, running):
        booth = self.booth
        action = self.route.removeprefix("/booth/")
        if self.command == "GET":
            if action in ("", "app.js", "style.css", "nav.js"):
                return self.asset(action or "index.html")
            if action == "state":
                result = dict(player=play, game=running, error=booth.error)
                if running and play:
                    result["ready"] = booth.ready()
                if not running:
                    snap = booth.service.snapshot()
                    result.update(
                        shutdown_token=booth.shutdown_token,
                        interrupted=booth.interrupted(),
                        inspect_first=snap.get("recovery_required", False),
                        applied=snap["applied"],
                        table=snap["table_ready"],
                        active=snap["active"],
                        calibrated=bool((snap.get("result") or {}).get("quality_passed")),
                        home=snap["handoff_ready"],
                    )
                return self.send(200, result)
            return self.send(404, {})
        _, data = self.read_body()
        if action == "start":
            return self.send(200, {"check": booth.begin_check()})
        if action == "check":
            display = booth.poll_check(data.get("check"))
            if not display:
                return self.send(200, {"checking": True})
            self.new_key = display
            return self.send(200, {"game": True})
        if action not in ("stop", "recover"):
            return self.send(404, {})
        if data.get("confirmed") is not True:
            raise ValueError(PHRASE)
        if action == "recover":
            booth.recover()
        else:
            booth.stop_game()
            self.new_key = ""
        self.send(200, {"ok": True})

    def forward(self, port, token, body):
        headers = {
            name: self.headers[name]
            for name in (
                "Host",
                "Origin",
                "Content-Type",
                "Last-Event-ID",
                "X-Dice-Session",
                "X-Dice-Round",
            )
            if name in self.headers
        }
        headers["Authorization"] = "Bearer " + token
        if self.client_address[0] not in (LOOPBACK, self.connection.getsockname()[0]):
            headers["X-Booth-Remote"] = "1"
        upstream = HTTPConnection(LOOPBACK, port, timeout=40)
        try:
            upstream.request(self.command, self.path, body=body, headers=headers)
            response = upstream.getresponse()
            content_type = response.getheader("Content-Type", "")
            if self.route == "/" and content_type.startswith("text/html"):
                data = self.inject_link(response.read())
                self.send_response(response.status)
                self.send_header("Content-Type", content_type)
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self.send_response(response.status)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.end_headers()
            try:
                while chunk := response.read1(65536):
                    self.wfile.write(chunk)
            except (HTTPException, OSError):
                pass  # Stream readers reconnect to a fresh snapshot, never replay an action.
        finally:
            upstream.close()


def run(context, args):
    directory = context.local("dice_arena/service")
    directory.mkdir(mode=0o700, exist_ok=True, parents=True)
    settings = read(directory / "config.json", {})
    if settings.get("pipewire_runtime_dir"):
        os.environ.setdefault("PIPEWIRE_RUNTIME_DIR", settings["pipewire_runtime_dir"])
    address = (args.host, args.port)
    with lock_file(directory / "control.lock"), BoothServer(address, Handler) as server:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        if _running(_read_json(directory / "process.json"), boot):
            raise ValueError("独立游戏服务仍在运行，请先结束对局并停止该服务。")

        def shutdown(signum, frame):
            threading.Thread(target=server.shutdown, daemon=True).start()

        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as control:
            control.bind(booth_address(directory))
            control.setblocking(False)
            server.control = control
            server.service = calibration.Service(CONFIG, context.local("calibration/web"))
            server.booth = Booth(context, server.service)
            signal.signal(signal.SIGTERM, shutdown)
            signal.signal(signal.SIGINT, shutdown)
            try:
                urls = web_urls(*server.server_address)
                control.listen()
                print("展台入口", *urls or [f"监听端口 {server.server_port}"], flush=True)
                server.serve_forever(poll_interval=0.1)
            finally:
                server.service.close()
                if server.booth.running():
                    server.booth.process.terminate()
                    server.booth.process.wait(timeout=45)
