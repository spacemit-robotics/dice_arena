# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Exhibit interlocks and request permissions without a robot or a camera."""

from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler
import json
import socket
import sys
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "python")]
from spacemit_dice_arena import booth, service  # noqa: E402


def valid():
    return dict(handoff_ready=True, applied=True, table_ready=True, result={"quality_passed": True})


class BoothTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.site = Path(tmp.name)
        self.ctx = SimpleNamespace(site=self.site, local=lambda p: self.site / p)
        self.booth = booth.Booth(self.ctx, Mock(active=None))

    def test_stop_requires_web_handoff_and_idle_devices(self):
        game = self.booth.process = Mock()
        game.poll.return_value = None
        with self.assertRaisesRegex(ValueError, "停止接待"):
            self.booth.request_stop()
        game.terminate.assert_not_called()
        game.poll.return_value = 0
        self.booth.check = booth.Inspection("tab", "job", float("inf"), self.site)
        with self.assertRaisesRegex(ValueError, "检查"):
            self.booth.request_stop()
        self.booth.check.deadline = 0
        self.booth.service.active = {}
        with self.assertRaisesRegex(ValueError, "标定"):
            self.booth.request_stop()
        self.booth.service.active = None
        with patch.object(booth, "occupied", return_value=[{"pid": 123}]):
            with self.assertRaisesRegex(ValueError, "使用"):
                self.booth.request_stop()
        self.assertFalse(self.booth.stopping)
        self.booth.service.close.assert_not_called()

    def test_stop_does_not_queue_behind_a_web_operation(self):
        with ThreadPoolExecutor(max_workers=1) as pool, self.booth.lock:
            with self.assertRaisesRegex(ValueError, "稍后重试"):
                pool.submit(self.booth.request_stop).result(timeout=2)
        self.assertFalse(self.booth.stopping)

    def test_stop_distinguishes_legacy_booth_from_an_absent_one(self):
        with booth.lock_file(self.booth.runtime / "control.lock"):
            with self.assertRaisesRegex(RuntimeError, "旧版"):
                service.stop_booth(self.ctx)
        with patch("builtins.print") as message:
            service.stop_booth(self.ctx)
            message.assert_called_once_with("当前现场未运行工作台。")

    def test_local_stop_channel_refuses_busy_then_shuts_down_idle_server(self):
        self.booth.runtime.mkdir(parents=True)
        with booth.BoothServer((booth.LOOPBACK, 0), booth.Handler) as server:
            with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as control:
                control.bind(service.booth_address(self.booth.runtime))
                control.listen()
                control.setblocking(False)
                server.control, server.booth = control, self.booth
                thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
                thread.start()
                try:
                    self.booth.service.active = {"action": "home"}
                    info = service._booth_status(self.booth.runtime)
                    self.assertEqual((info["host"], info["port"]), server.server_address)
                    with self.assertRaisesRegex(RuntimeError, "归位"):
                        service.manage_booth(
                            self.ctx, SimpleNamespace(operation="stop", json=False)
                        )
                    self.assertTrue(thread.is_alive())
                    self.booth.service.active = None
                    # Here both endpoints share a PID. Wait for the server thread instead.
                    with patch.object(booth, "occupied", return_value=[]), patch.object(
                        service, "select"
                    ) as poller:
                        service.stop_booth(self.ctx)
                        poller.poll.return_value.poll.assert_called_once()
                    thread.join(2)
                    self.assertFalse(thread.is_alive())
                finally:
                    server.shutdown()

    def test_check_is_fail_closed_and_not_cached_by_the_gateway(self):
        for key, value in (
            ("active", True),
            ("busy", [{}]),
            ("recovery_required", True),
            ("table_ready", False),
            ("applied", False),
            ("result", None),
            ("result", {"quality_passed": False}),
            ("handoff_ready", False),
        ):
            self.assertTrue(booth.block_reason({**valid(), key: value}), key)
        self.assertFalse(booth.block_reason(valid()))
        self.assertTrue(booth.block_reason({}))

    def test_custom_task_path_prevents_calibration_or_game(self):
        config = self.site / "cup_application.json"
        config.write_text(json.dumps({"state_file": "old-task.json"}))
        (self.site / "old-task.json").write_text("{}")
        self.assertTrue(self.booth.interrupted())
        with self.assertRaisesRegex(ValueError, "抓杯"):
            self.booth.open_game()
        self.booth.service.snapshot.assert_not_called()

    def test_role_and_internal_api_boundary(self):
        self.assertFalse(booth.allowed_game_post("/api/internal/handoff", {}))
        self.assertFalse(booth.allowed_game_post("/api/audio/output", {}))
        self.assertFalse(booth.allowed_game_post("/api/game/rounds", {}))
        self.assertTrue(booth.allowed_game_post("/api/session/actions", {"action": "enter"}))
        self.assertFalse(self.booth.player(""))
        self.assertFalse(self.booth.player("wrong"))

    def test_handoff_does_not_kill_a_busy_or_unresponsive_child(self):
        proc = self.booth.process = Mock()
        proc.poll.return_value = None
        for result in ({"ok": False}, {"ok": True}, {}):
            with patch.object(self.booth, "internal", return_value=result):
                with self.assertRaises(ValueError):
                    self.booth.stop_game()
            proc.terminate.assert_not_called()
        with patch.object(self.booth, "internal", return_value={"ok": True, "draining": True}):
            self.booth.stop_game()
        proc.terminate.assert_called_once()
        proc.wait.assert_called_once()
        self.assertIsNone(self.booth.process)

    def test_interrupted_task_allows_inspection_but_no_motion(self):
        handler = booth.Handler.__new__(booth.Handler)
        handler.server = SimpleNamespace(booth=self.booth, service=self.booth.service)
        (self.site / "runtime").mkdir()
        (self.site / "runtime/task_state.json").write_text("{}")
        handler.start_job({"action": "inspect"}, "tab", {})
        self.booth.service.start.assert_called_once()
        for action in ("home", "restore", "auto"):
            with self.assertRaisesRegex(ValueError, "抓杯"):
                handler.start_job({"action": action}, "tab", {})
        self.booth.service.start.assert_called_once()

    def test_no_launch_if_proof_expired_during_setup(self):
        self.booth.service.snapshot.side_effect = [valid(), {**valid(), "handoff_ready": False}]
        with patch.object(self.booth, "prepare_config"), self.assertRaisesRegex(ValueError, "归位"):
            self.booth.open_game()
        self.booth.service.invalidate_inspection.assert_not_called()

    def test_no_duplicate_launch_and_no_stale_ready_state(self):
        self.booth.service.snapshot.return_value = {**valid(), "handoff_ready": False}
        with self.assertRaises(ValueError):
            self.booth.open_game()
        self.booth.process = Mock()
        self.booth.process.poll.return_value = None
        with self.assertRaises(ValueError):
            self.booth.open_game()


class FakeGame(BaseHTTPRequestHandler):
    """Local child API. No game components, worker processes or devices."""

    def log_message(self, *args):
        pass

    def reply(self, status, data, mime="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.headers.get_all("Authorization") != ["Bearer " + self.server.token]:
            return self.reply(404, {})
        if self.path == "/api/internal/ready":
            self.reply(200, {"ok": True, "service_pid": self.server.pid})
        elif self.path in ("/", "/?start=dice"):
            self.reply(200, b"<html><head></head><body>game</body></html>", "text/html")
        elif self.path == "/api/session/stream":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            self.wfile.write(b"event: snapshot\ndata: {}\n\n")
            self.wfile.flush()
            self.server.release_stream.wait(8)
        elif self.path == "/api/session":
            self.reply(
                200,
                {
                    "round": self.headers.get("X-Dice-Round"),
                    "session": self.headers.get("X-Dice-Session"),
                },
            )
        else:
            self.reply(404, {})

    def do_POST(self):  # noqa: N802
        if self.headers.get_all("Authorization") != ["Bearer " + self.server.token]:
            return self.reply(404, {})
        if "Cookie" in self.headers or "X-Booth-Confirmed" in self.headers:
            return self.reply(400, {"error": "gateway credentials forwarded to child"})
        if self.path == "/api/internal/handoff":
            if self.server.busy:
                return self.reply(409, {"ok": False, "reason": "arm_busy"})
            return self.reply(200, {"ok": True, "draining": True})
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.actions.append((self.path, data))
        self.reply(200, {"accepted": data.get("action")})


class BoothHttpTests(unittest.TestCase):
    def listen(self, handler, port=0):
        service = booth.calibration.Server((booth.LOOPBACK, port), handler)
        worker = threading.Thread(target=service.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(service.server_close)
        self.addCleanup(service.shutdown)
        return service

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        site = Path(tmp.name)
        context = SimpleNamespace(
            site=site,
            prefix=site,
            local=lambda p: site / p,
            layout={"libdir": "lib"},
            environment=dict,
        )
        self.gateway = self.listen(booth.Handler)
        self.gateway.service = Mock(active=None)
        self.gateway.service.snapshot.side_effect = lambda *_: dict(valid(), active=False)
        self.gateway.service.session.return_value = ("tab", {"csrf": "csrf", "engineer_until": 0})
        app = self.gateway.booth = booth.Booth(context, self.gateway.service)
        app.runtime.mkdir(parents=True)
        self.process = Mock(pid=1024)
        self.process.poll.return_value = None
        for item in (
            patch.object(app, "prepare_config"),
            patch.object(booth.subprocess, "Popen", side_effect=self.launch),
        ):
            item.start()
            self.addCleanup(item.stop)

    def launch(self, args, env, **kwargs):
        self.assertEqual(args[args.index("--host") + 1], booth.LOOPBACK)
        self.child = self.listen(FakeGame, int(args[args.index("--port") + 1]))
        self.child.pid = self.process.pid
        self.child.token = env["DICE_EXHIBITION_TOKEN"]
        self.child.actions = []
        self.child.busy = True
        return self.process

    def request(self, path, cookie="", data=None, status=200, **extra):
        host, port = self.gateway.server_address
        headers = {
            "Origin": f"http://{host}:{port}",
            "Cookie": cookie,
            "Content-Type": "application/json",
            **extra,
        }
        conn = HTTPConnection(host, port, timeout=4)
        try:
            body = None if data is None else json.dumps(data)
            conn.request("GET" if body is None else "POST", path, body, headers)
            response = conn.getresponse()
            payload = response.read()
            self.assertEqual(response.status, status, (path, payload[:160]))
            if response.getheader("Content-Type", "").startswith("application/json"):
                payload = json.loads(payload)
            return response.getheader("Set-Cookie", "").split(";")[0], payload
        finally:
            conn.close()

    def test_web_shutdown_requires_same_origin_and_current_confirmation(self):
        path = "/booth/shutdown"
        data = {"token": self.request("/booth/state")[1]["shutdown_token"], "confirmed": True}
        self.request(path, status=404)
        self.request(path, data=data, status=403, Origin="http://other.test")
        self.request(path, data={"confirmed": True}, status=403)
        self.request(path, data={**data, "token": "stale"}, status=403)
        self.request(path, data={**data, "confirmed": 1}, status=409)
        self.assertFalse(self.gateway.booth.stopping)

    def test_web_shutdown_rechecks_device_and_game_after_opening_confirmation(self):
        data = {"token": self.request("/booth/state")[1]["shutdown_token"], "confirmed": True}
        self.gateway.service.active = {"action": "home"}
        self.request("/booth/shutdown", data=data, status=409)
        self.gateway.service.active = None
        self.gateway.booth.process = self.process
        self.assertNotIn("shutdown_token", self.request("/booth/state")[1])
        self.request("/booth/shutdown", data=data, status=409)
        self.assertFalse(self.gateway.booth.stopping)
        self.process.terminate.assert_not_called()
        self.gateway.service.close.assert_not_called()

    def test_accepted_stop_blocks_new_jobs_without_clearing_recovery(self):
        record = self.gateway.booth.context.local("runtime/task_state.json")
        record.parent.mkdir()
        record.write_text("{}")
        data = {"token": self.request("/booth/state")[1]["shutdown_token"], "confirmed": True}
        stopped = threading.Event()
        with patch.object(self.gateway, "shutdown", side_effect=stopped.set):
            with patch.object(booth, "occupied", return_value=[]):
                self.assertEqual(self.request("/booth/shutdown", data=data)[1], {"stopping": True})
                self.assertTrue(stopped.wait(2))
                self.request("/booth/shutdown", data=data, status=409)
        for path in ("/booth/start", "/api/start"):
            _, error = self.request(path, data={"action": "home"}, status=503)
            self.assertEqual(error["code"], "BOOTH_STOPPING")
        self.gateway.service.start.assert_not_called()
        self.assertEqual(record.read_text(), "{}")

    def test_homepage_links_open_calibration_without_login_or_starting_jobs(self):
        for path in ("/", "/booth/", "/?start=dice", "/?mode=unknown"):
            _, page = self.request(path)
            self.assertNotIn(b"PIN", page)
            self.assertNotIn(b'type="password"', page)
            for label in ("归位", "标定", "开始游戏", "停止服务"):
                self.assertIn(label.encode(), page)
            for mode in ("home", "auto"):
                self.assertIn(f'href="/?mode={mode}"'.encode(), page)
            for mode in ("restore", "first"):
                self.assertNotIn(f'href="/?mode={mode}"'.encode(), page)
        for mode in ("home", "auto", "restore", "first"):
            _, workflow = self.request("/?mode=" + mode)
            self.assertIn(f'data-mode="{mode}"'.encode(), workflow)
            self.assertIn(b"/booth/nav.js", workflow)
            self.assertIn(b'id="start-action"', workflow)
        self.gateway.service.start.assert_not_called()
        self.gateway.booth.prepare_config.assert_not_called()
        for path in ("login", "lock", "open", "resume"):
            self.request("/booth/" + path, data={"confirmed": True}, status=404)

    def test_direct_calibration_still_requires_origin_session_and_control_tab(self):
        cookie, info = self.request("/api/status")
        self.assertTrue(cookie.startswith("calib_session="))
        self.assertFalse(info["engineer_unlocked"])
        body = {"action": "inspect", "prepared": True}
        headers = {"X-CSRF-Token": info["csrf"], "X-Control-Tab": "A" * 16}
        for invalid in (
            {"Origin": "http://bad.invalid"},
            {"X-CSRF-Token": ""},
            {"X-Control-Tab": ""},
        ):
            self.request("/api/start", cookie, body, 403, **(headers | invalid))
        self.gateway.service.start.assert_not_called()
        self.gateway.service.start.return_value = {"id": "job"}
        self.request("/api/start", cookie, body, **headers)
        self.gateway.service.start.assert_called_once_with(
            "inspect", body, "tab:" + "A" * 16, self.gateway.service.session.return_value[1]
        )

    def test_audio_has_no_login_and_recovery_still_requires_confirmation(self):
        with patch("spacemit_dice_arena.booth_audio.state", return_value={"volume": 35}):
            self.assertEqual(self.request("/booth/audio")[1]["volume"], 35)
        with patch("spacemit_dice_arena.booth_audio.update", return_value={}) as update:
            self.request(
                "/booth/audio", data={"volume": 40}, status=403, Origin="http://bad.invalid"
            )
            self.request("/booth/audio", data={"volume": 40})
            update.assert_called_once_with({"volume": 40})
        with patch.object(self.gateway.booth, "recover") as recover:
            self.request("/booth/recover", data={}, status=409)
            recover.assert_not_called()
            self.request("/booth/recover", data={"confirmed": True})
            recover.assert_called_once_with()

    def test_busy_gateway_does_not_delay_owned_job_heartbeat_or_cancel(self):
        cookie, info = self.request("/api/status")
        headers = {"X-CSRF-Token": info["csrf"], "X-Control-Tab": "A" * 16}
        service = self.gateway.service
        service.active = {"owner": "tab:" + "A" * 16}
        # A slow response to another browser can outlast the calibration heartbeat.
        with self.gateway.booth.lock:
            for action in ("heartbeat", "cancel"):
                path = "/api/" + action
                callback = getattr(service, action)
                self.request(path, cookie, {}, 403, **(headers | {"X-CSRF-Token": ""}))
                callback.assert_not_called()
                self.request(path, cookie, {}, **headers)
                callback.assert_called_once_with(service.active["owner"])
        with patch.object(self.gateway.booth, "stopping", True):
            self.request("/api/heartbeat", cookie, {}, 503, **headers)
        with patch.object(self.gateway.booth, "process", self.process):
            self.request("/api/cancel", cookie, {}, 403, **headers)
        service.heartbeat.assert_called_once()
        service.cancel.assert_called_once()

    def test_slow_audio_requests_do_not_delay_calibration_heartbeats(self):
        cookie, info = self.request("/api/status")
        headers = {"X-CSRF-Token": info["csrf"], "X-Control-Tab": "A" * 16}
        entered = threading.Event()
        release = threading.Event()

        def slow_audio(*args):
            entered.set()
            return {"released": release.wait(timeout=3)}

        with ThreadPoolExecutor(max_workers=1) as worker:
            for method, data in (("state", None), ("update", {"volume": 40})):
                entered.clear()
                release.clear()
                with patch("spacemit_dice_arena.booth_audio." + method, side_effect=slow_audio):
                    audio = worker.submit(self.request, "/booth/audio", data=data)
                    try:
                        self.assertTrue(entered.wait(timeout=2))
                        self.request("/api/heartbeat", cookie, {}, **headers)
                        self.gateway.service.heartbeat.assert_called_with("tab:" + "A" * 16)
                    finally:
                        release.set()
                    self.assertTrue(audio.result(timeout=2)[1]["released"])

    def recovery_fixture(self):
        site = self.gateway.booth.context.site
        record = site / "runtime/task_state.json"
        record.parent.mkdir()
        record.write_text('{"state":"fault"}')
        self.gateway.service.snapshot.side_effect = None
        self.gateway.service.snapshot.return_value = dict(
            active=False, busy=False, recovery_required=False
        )
        application = Mock()
        app = application.return_value
        app.path.return_value = (site / "device.yaml").resolve()
        app.command.return_value = {"status": "completed"}
        stub = patch.dict(sys.modules, cup_shake=SimpleNamespace(CupApplication=application))
        stub.start()
        self.addCleanup(stub.stop)
        return app, record

    def test_recovery_connection_failure_returns_an_error_and_keeps_the_record(self):
        app, record = self.recovery_fixture()
        app.connect.side_effect = RuntimeError("C++ device runtime did not become ready")
        _, result = self.request("/booth/recover", data={"confirmed": True}, status=409)
        self.assertIn("连接", result["error"])
        self.assertNotIn("C++", result["error"])
        app.connect.assert_called_once_with(vision=False)
        app.command.assert_not_called()
        app.close.assert_called_once()
        self.assertEqual(json.loads(record.read_text()), {"state": "fault"})
        self.gateway.service.invalidate_inspection.assert_called_once()
        app.connect.side_effect = None
        self.request("/booth/recover", data={"confirmed": True})
        app.command.assert_called_once_with("recover_round", timeout_seconds=30)

    def test_calibration_and_game_check_must_target_the_same_device(self):
        site = self.gateway.booth.context.site
        selected = site / "nero.yaml"
        selected.touch()
        (site / "device.yaml").symlink_to(selected)
        other = site / "second.yaml"
        other.touch()
        cookie, info = self.request("/api/status")
        headers = {"X-CSRF-Token": info["csrf"], "X-Control-Tab": "A" * 16}
        self.gateway.service.start.return_value = {"id": "fresh"}
        with patch.dict(booth.os.environ, MANIPULATION_DEVICE=str(other)):
            _, result = self.request("/booth/start", data={}, status=409)
            self.assertIn("设备", result["error"])
            self.request("/api/start", cookie, {"action": "inspect"}, 400, **headers)
        self.gateway.service.start.assert_not_called()
        with patch.dict(booth.os.environ, MANIPULATION_DEVICE=str(selected)):
            self.quick_check()

    def test_recovery_refuses_a_cup_plan_for_another_device(self):
        app, record = self.recovery_fixture()
        app.path.return_value = self.gateway.booth.context.site / "other.yaml"
        _, result = self.request("/booth/recover", data={"confirmed": True}, status=409)
        self.assertIn("设备", result["error"])
        self.assertTrue(record.is_file())
        app.connect.assert_not_called()
        app.command.assert_not_called()
        app.close.assert_called_once()

    def test_switching_devices_invalidates_a_game_check(self):
        site = self.gateway.booth.context.site
        selected = site / "device.yaml"
        selected.symlink_to(site / "first.yaml")
        check = self.quick_check()
        self.finish_check()
        selected.unlink()
        selected.symlink_to(site / "second.yaml")
        _, result = self.request("/booth/check", data=check, status=409)
        self.assertIn("设备", result["error"])
        self.gateway.booth.prepare_config.assert_not_called()
        self.assertIsNone(self.gateway.booth.process)

    def start_game(self):
        check = self.quick_check()
        self.finish_check()
        return self.request("/booth/check", data=check)[0]

    def quick_check(self):
        service = self.gateway.service
        self.snap = {**valid(), "active": False, "handoff_ready": False}
        service.snapshot.side_effect = lambda *_: self.snap
        service.start.return_value = {"id": "fresh"}
        cookie, result = self.request("/booth/start", data={})
        self.assertFalse(cookie)
        token = result["check"]
        service.start.assert_called_once_with("inspect", {"prepared": True}, token, {})
        self.snap.update(
            active=True,
            owns_job=True,
            inspection_connected=False,
            job={"id": "fresh", "action": "inspect", "status": "running"},
        )
        return {"check": token}

    def finish_check(self):
        self.snap.update(
            active=False,
            inspection_ready=True,
            handoff_ready=True,
            job={
                "id": "fresh",
                "action": "inspect",
                "status": "completed",
                "stop": {"confirmed": True},
            },
        )

    def test_public_start_checks_once_and_only_grants_play(self):
        self.assertIn("开始游戏".encode(), self.request("/")[1])
        self.request("/booth/start", data={}, status=403, Origin="http://bad.invalid")
        self.gateway.service.start.assert_not_called()
        check = self.quick_check()
        service = self.gateway.service
        self.request("/booth/check", data={"check": "forged"}, status=403)
        self.request("/booth/start", data={}, status=409)
        self.assertTrue(self.request("/booth/check", data=check)[1]["checking"])
        service.command.assert_not_called()
        self.snap["inspection_connected"] = True
        for _ in range(2):
            self.assertTrue(self.request("/booth/check", data=check)[1]["checking"])
        service.command.assert_called_once_with(check["check"], "finish")
        self.finish_check()
        cookie, result = self.request("/booth/check", data=check)
        self.assertTrue(result["game"])
        self.assertTrue(cookie)
        self.assertIn(b"<body>game", self.request("/?start=dice", cookie)[1])
        self.assertTrue(self.request("/booth/state", cookie)[1]["player"])
        self.request("/booth/check", data=check, status=403)
        self.request("/booth/stop", cookie, {}, 409)
        self.request("/booth/recover", cookie, {"confirmed": True}, 409)
        self.assertFalse(self.child.actions)
        service.start.assert_called_once()

    def test_failed_stale_or_off_home_check_cannot_launch(self):
        for overrides in (
            {"handoff_ready": False},
            {"inspection_ready": False},
            {"recovery_required": True},
            {"busy": ["camera"]},
            {"table_ready": False},
            {"applied": False},
            {"job": {"id": "old"}},
            {"job": {"id": "fresh", "action": "inspect", "status": "failed"}},
        ):
            self.gateway.service.start.reset_mock()
            check = self.quick_check()
            self.finish_check()
            self.snap.update(overrides)
            self.request("/booth/check", data=check, status=409)
            self.request("/booth/check", data=check, status=403)
            self.gateway.booth.prepare_config.assert_not_called()

    def test_inspection_timeout_only_cancels_current_check(self):
        check = self.quick_check()
        with patch.object(booth.time, "monotonic", return_value=10**12):
            self.request("/booth/check", data=check, status=409)
        self.assertEqual(self.gateway.service.cancel.call_args.args[0], check["check"])
        self.gateway.booth.prepare_config.assert_not_called()

    def test_interrupted_task_or_missing_calibration_cannot_be_bypassed(self):
        service = self.gateway.service
        with patch.object(self.gateway.booth, "interrupted", return_value=True):
            self.request("/booth/start", data={}, status=409)
        for key in ("applied", "table_ready", "result"):
            service.snapshot.side_effect = lambda *_: {**valid(), key: None}
            self.request("/booth/start", data={}, status=409)
        service.start.assert_not_called()
        self.gateway.booth.prepare_config.assert_not_called()

    def test_snapshot_is_forwarded_before_stream_ends_and_does_not_block_polling(self):
        player = self.start_game()
        self.child.release_stream = threading.Event()
        conn = HTTPConnection(*self.gateway.server_address, timeout=3)
        try:
            conn.request("GET", "/api/session/stream", headers={"Cookie": player})
            response = conn.getresponse()
            self.assertEqual(response.getheader("Content-Type"), "text/event-stream")
            self.assertEqual(response.readline(), b"event: snapshot\n")
            self.assertEqual(response.readline(), b"data: {}\n")
            self.assertEqual(response.readline(), b"\n")
            _, poll = self.request("/api/session", player, **{"X-Dice-Round": "r2"})
            self.assertEqual(poll["round"], "r2")
            self.assertFalse(self.child.actions)
        finally:
            self.child.release_stream.set()
            conn.close()

    def test_game_control_stays_with_player_and_calibration_cannot_interrupt(self):
        player = self.start_game()
        self.assertTrue(player.startswith(booth.COOKIE + "="))
        self.gateway.booth.prepare_config.assert_called_once()
        self.gateway.service.invalidate_inspection.assert_called_once()
        self.request("/api/session", status=403)
        self.request("/booth/resume", data={}, status=404)
        self.request("/booth/start", data={}, status=409)
        self.request("/api/start", player, {"action": "home"}, 403)
        self.assertNotIn(b'id="start-action"', self.request("/?mode=home")[1])
        self.assertNotIn(b'id="start-action"', self.request("/?mode=auto", player)[1])
        self.request("/api/internal/handoff", player, {}, 404)
        self.request("/api/internal/ready", player, status=404)
        self.request("/api/audio/output", player, {"volume": 91}, 403)
        self.request("/api/session/actions", player, {"action": "board"}, 403)
        self.request("/booth/stop", player, {"confirmed": True}, 403, Origin="http://bad.invalid")
        self.assertFalse(self.child.actions)
        _, page = self.request("/", player)
        self.assertIn(b"<body>game", page)
        self.assertEqual(page.count(b"/booth/nav.js"), 1)
        _, result = self.request(
            "/api/session/actions", player, {"action": "enter"}, Authorization="Bearer guest"
        )
        self.assertEqual(result, {"accepted": "enter"})
        _, presence = self.request(
            "/api/session",
            player,
            Authorization="Bearer guest",
            **{"X-Dice-Round": "r", "X-Dice-Session": "s"},
        )
        self.assertEqual(presence, {"round": "r", "session": "s"})
        self.assertEqual(self.child.actions, [("/api/session/actions", {"action": "enter"})])

    def test_recovery_requires_fresh_confirmation_without_password(self):
        player = self.start_game()
        command = {"action": "intent", "intent": "confirm_empty"}
        self.request("/api/session/actions", player, command, 403)
        self.assertFalse(self.child.actions)
        self.request("/api/session/actions", player, command, **{"X-Booth-Confirmed": "1"})
        self.assertEqual(self.child.actions, [("/api/session/actions", command)])

    def test_busy_handoff_keeps_game_then_idle_handoff_restores_calibration(self):
        confirmed = {"confirmed": True}
        player = self.start_game()
        self.request("/booth/stop", player, confirmed, 409)
        self.process.terminate.assert_not_called()
        self.assertTrue(self.request("/booth/state", player)[1]["ready"])
        self.child.busy = False
        self.request("/booth/stop", player, confirmed)
        self.process.terminate.assert_called_once()
        self.process.wait.assert_called_once()
        state = self.request("/booth/state", player)[1]
        self.assertFalse(state["game"] or state["player"])
        self.assertEqual(self.request("/api/status")[1]["csrf"], "csrf")
        self.gateway.service.start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
