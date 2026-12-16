# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Shared-session fallback and exhibition handoff, with no device or model startup."""

from contextlib import ExitStack
from http.client import HTTPConnection
import importlib.util
import json
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

BACKEND = Path(__file__).resolve().parents[1] / "game/backend"
spec = importlib.util.spec_from_file_location("arena_session_server", BACKEND / "server.py")
server = importlib.util.module_from_spec(spec)
with patch.object(sys, "path", [str(BACKEND), *sys.path]):
    spec.loader.exec_module(server)


class SessionTest(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.round = SimpleNamespace(
            id="round-1",
            game_id="dice",
            status="running",
            state="shaking",
            speech_active=False,
            snapshot=lambda: {},
            cancel=Mock(),
        )
        self.session = server.SharedSession(
            config=lambda: {"input_board_enable": True, "standby": {"boot_standby": False}},
            games=lambda: ["dice"],
            create_round=lambda *_: self.round,
            clock=lambda: self.now,
            auto_start=False,
        )
        self.addCleanup(self.session.close)
        self.session.connected()
        snap = self.session.submit({"action": "enter"})
        self.session.disconnected()
        self.headers = {"X-Dice-Session": snap["session_id"], "X-Dice-Round": snap["round_id"]}
        self.handler = Mock(path="/api/session", headers=self.headers)
        self.handler._is_board_local_client.return_value = False
        self.patches = ExitStack()
        self.addCleanup(self.patches.close)
        self.patches.enter_context(patch.object(server, "_SESSION", self.session))

    def test_controller_poll_extends_only_the_disconnect_grace(self):
        for self.now in (30, 60, 90, 120):
            server.Handler.do_GET(self.handler)
            self.session.tick()
            self.round.cancel.assert_not_called()
        self.now = 164.9
        self.session.tick()
        self.round.cancel.assert_not_called()
        self.now = 165
        self.session.tick()
        self.round.cancel.assert_called_once()

    def test_plain_and_stale_reads_do_not_keep_round_alive(self):
        self.now = 44
        for headers in (
            {},
            {**self.headers, "X-Dice-Session": "old"},
            {**self.headers, "X-Dice-Round": "old"},
        ):
            self.handler.headers = headers
            server.Handler.do_GET(self.handler)
        self.now = 45
        self.session.tick()
        self.round.cancel.assert_called_once()

    def test_late_poll_cannot_resurrect_an_expired_round(self):
        self.now = 46
        server.Handler.do_GET(self.handler)
        self.session.tick()
        self.round.cancel.assert_called_once()

    def test_lost_stream_during_handshake_does_not_leak_presence(self):
        self.handler.end_headers.side_effect = BrokenPipeError()
        server.Handler.stream_session(self.handler, self.session)
        self.now = 45
        self.session.tick()
        self.round.cancel.assert_called_once()

    def test_lost_first_round_snapshot_does_not_leak_presence(self):
        self.handler.send_sse_snapshot.side_effect = BrokenPipeError()
        self.round.shared = True
        self.round.snapshot = lambda: {"revision": 1, "event_sequence": 1}
        with patch.object(server, "rounds", {self.round.id: self.round}):
            server.Handler.stream_round_events(self.handler, self.round)
            self.assertNotIn(self.round.id, server._sse_connections)
        self.now = 45
        self.session.tick()
        self.round.cancel.assert_called_once()

    def test_progress_reads_do_not_count_as_player_input(self):
        self.round.state = "rehome_failed"
        self.session.connected()
        for self.now in (30, 60, 90, 120):
            server.Handler.do_GET(self.handler)
            self.session.tick()
        self.round.cancel.assert_called_once()


class RoundHomeTests(unittest.TestCase):
    def setUp(self):
        patches = ExitStack()
        self.addCleanup(patches.close)
        patches.enter_context(patch.dict(os.environ, DICE_EXHIBITION_TOKEN="test-token"))
        patches.enter_context(patch.object(server, "rounds", {}))
        patches.enter_context(patch.object(server, "_home_threads", set()))
        patches.enter_context(patch.object(server, "_arm_reset_generation", 0))
        patches.enter_context(patch.object(server, "_booth_arm", server._BoothArmQueue()))
        patches.enter_context(patch.object(server, "_draining", False))
        patches.enter_context(patch.object(server, "ASR_BRIDGE"))
        patches.enter_context(patch.object(server, "VISION_STREAM"))
        patches.enter_context(patch.object(server, "_game_provider_id", return_value="mock"))
        components = patches.enter_context(patch.object(server, "COMPONENTS"))
        self.arm = components.require.return_value
        self.arm.ensure_home.return_value = {"status": "completed", "at_home": True}

    def finish(self, *, timeout=False, command=None):
        game = server.create_round("dice", shared=True)
        self.assertEqual(game.state, "rules")
        if command:
            game._robot_fn({"command": command}, Mock(), lambda: False, Mock())
            getattr(self.arm, command).assert_called_once()
        if timeout:
            game.cancel()
        else:
            game.submit_intent("back")
        self.assertNotEqual(game.status, "running")
        self.wait_for_homes()

    def wait_for_homes(self):
        for thread in list(server._home_threads):
            thread.join(timeout=2)
            self.assertFalse(thread.is_alive())

    def wait_for_state(self, game, state):
        with game.condition:
            self.assertTrue(game.condition.wait_for(lambda: game.state == state, timeout=3))

    def test_exit_after_confirming_empty_does_not_start_another_motion(self):
        self.arm.prepare_round.return_value = {"status": "completed"}
        self.arm.grasp_cup.return_value = {"status": "failed", "state": "fault"}
        self.arm.recover_round.return_value = {"status": "completed"}
        for exit_type in ("locked", "back", "timeout", "play_again"):
            with self.subTest(exit_type=exit_type):
                game = server.create_round("dice", shared=True)
                game.submit_intent("confirm")
                game.submit_intent("start_shake")
                self.wait_for_state(game, "arm_locked")
                if exit_type != "locked":
                    game.submit_intent("confirm_empty")
                    self.wait_for_state(game, "ready")
                self.arm.reset_mock()
                if exit_type == "back":
                    game.submit_intent("back")
                    game.submit_intent("back")
                else:
                    if exit_type == "play_again":
                        self.arm.grasp_cup.return_value = {"status": "failed"}
                        game.submit_intent("start_shake")
                        self.wait_for_state(game, "arm_failed")
                        self.arm.prepare_round.assert_called_once()
                        self.arm.grasp_cup.assert_called_once()
                    game.cancel()
                self.wait_for_homes()
                self.assertEqual(self.arm.ensure_home.call_count, int(exit_type == "play_again"))
                self.arm.reset_home.assert_not_called()

    def test_quick_rules_reentry_cannot_discard_prior_gesture_home(self):
        game = server.create_round("dice", shared=True)
        game._robot_fn({"command": "feedback"}, Mock(), lambda: False, Mock())
        game.cancel()
        self.finish()
        self.arm.ensure_home.assert_called_once()

    def test_exit_while_gesture_is_running_homes_after_it_finishes(self):
        started, finish = threading.Event(), threading.Event()

        def feedback(*args, **kwargs):
            started.set()
            finish.wait(timeout=3)
            return {"status": "completed"}

        self.arm.feedback.side_effect = feedback
        game = server.create_round("dice", shared=True)
        worker = threading.Thread(
            target=game._robot_fn,
            args=({"command": "feedback"}, Mock(), game.is_cancelled, Mock()),
        )
        worker.start()
        try:
            self.assertTrue(started.wait(timeout=2))
            game.cancel()
            self.arm.ensure_home.assert_not_called()
        finally:
            finish.set()
            worker.join(timeout=2)
            self.wait_for_homes()
        self.arm.ensure_home.assert_called_once()

    def test_next_arm_check_waits_for_previous_home_but_rules_remain_usable(self):
        homing, release, checked = threading.Event(), threading.Event(), threading.Event()

        def home(**_):
            homing.set()
            release.wait(timeout=5)
            return {"status": "completed", "at_home": True}

        def check(**_):
            checked.set()
            return {"status": "failed"}

        self.arm.ensure_home.side_effect = home
        self.arm.prepare_round.side_effect = check
        first = server.create_round("dice", shared=True)
        first._robot_fn({"command": "feedback"}, Mock(), lambda: False, Mock())
        first.cancel()
        self.assertTrue(homing.wait(timeout=2))
        second = server.create_round("dice", shared=True)
        try:
            second.submit_intent("confirm")
            second.submit_intent("start_shake")
            self.wait_for_state(second, "arm_check")
            self.assertFalse(checked.wait(timeout=0.1))
            release.set()
            self.assertTrue(checked.wait(timeout=2))
        finally:
            release.set()
            second.cancel()
            self.wait_for_homes()
        self.arm.ensure_home.assert_called_once()

    def test_booth_rules_exit_and_timeout_do_not_move_the_arm(self):
        self.finish()
        self.finish(timeout=True)
        self.arm.ensure_started.assert_called()
        self.arm.ensure_home.assert_not_called()
        self.arm.reset_home.assert_not_called()

    def test_booth_home_after_motion_applies_only_to_that_round(self):
        self.finish(command="grasp_cup", timeout=True)
        self.arm.ensure_home.assert_called_once()
        self.finish(command="prepare_round")
        self.arm.ensure_home.assert_called_once()

    def test_normal_mode_keeps_rules_exit_home(self):
        with patch.dict(os.environ, DICE_EXHIBITION_TOKEN=""):
            self.finish()
        self.arm.ensure_home.assert_called_once()


class HandoffTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.worker = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.worker.join(timeout=2)

    def setUp(self):
        patches = ExitStack()
        self.addCleanup(patches.close)
        patches.enter_context(patch.dict(os.environ, DICE_EXHIBITION_TOKEN="test-token"))
        patches.enter_context(patch.object(server, "rounds", {}))
        patches.enter_context(patch.object(server, "jobs", {}))
        patches.enter_context(patch.object(server, "_draining", False, create=True))
        patches.enter_context(patch.object(server, "COMPONENTS", Mock()))

    def post(self, path="/api/internal/handoff", token="test-token"):
        http = HTTPConnection(*self.httpd.server_address, timeout=2)
        try:
            http.request("POST", path, headers={"Authorization": f"Bearer {token}"})
            response = http.getresponse()
            body = response.read()
            return response.status, json.loads(body) if response.status != 404 else {}
        finally:
            http.close()

    def test_portal_launch_skips_duplicate_boot_motion_only_in_booth_mode(self):
        with patch.object(server, "_enabled_game_manifests", return_value=[]) as manifests:
            server._home_arm_on_boot()
            manifests.assert_not_called()
            with patch.dict(os.environ, DICE_EXHIBITION_TOKEN=""):
                server._home_arm_on_boot()
            manifests.assert_called_once()

    def test_readiness_does_not_probe_models_or_let_clients_bypass_the_portal(self):
        for path, token, code in (
            ("/api/internal/ready", "wrong", 404),
            ("/api/session", "wrong", 404),
            ("/api/internal/ready", "test-token", 200),
        ):
            conn = HTTPConnection(*self.httpd.server_address, timeout=2)
            try:
                conn.request("GET", path, headers={"Authorization": f"Bearer {token}"})
                response = conn.getresponse()
                self.assertEqual(response.status, code)
                self.assertEqual(json.load(response)["ok"], code == 200)
            finally:
                conn.close()
        self.assertEqual(self.post("/api/session/actions", token="wrong")[0], 404)
        server.COMPONENTS.all.assert_not_called()

    def test_handoff_is_opt_in_and_authenticated(self):
        self.assertEqual(self.post(token="wrong")[0], 404)
        with patch.dict(os.environ, DICE_EXHIBITION_TOKEN=""):
            self.assertEqual(self.post()[0], 404)
        with patch.object(server, "ip_address", return_value=SimpleNamespace(is_loopback=False)):
            self.assertEqual(self.post()[0], 404)
        self.assertFalse(server._draining)

    def test_booth_proxy_can_only_downgrade_a_loopback_peer_to_remote(self):
        handler = Mock(client_address=("127.0.0.1", 1234), headers={"X-Booth-Remote": "1"})
        handler.connection.getsockname.return_value = ("127.0.0.1", 5678)
        local = server.Handler._is_board_local_client
        self.assertFalse(local(handler))
        with patch.dict(os.environ, DICE_EXHIBITION_TOKEN=""):
            self.assertTrue(local(handler))
        handler.headers = {"X-Booth-Remote": "0"}
        self.assertTrue(local(handler))
        handler.client_address = ("192.0.2.23", 1234)
        self.assertFalse(local(handler))

    def test_busy_or_pending_jobs_reject_without_closing_admission(self):
        server.rounds["r"] = SimpleNamespace(status="running")
        self.assertEqual(self.post(), (409, {"ok": False, "reason": "round_active"}))
        server.rounds["r"].status = "exited"
        for status in ("queued", "running"):
            server.jobs["j"] = SimpleNamespace(status=status)
            self.assertEqual(self.post(), (409, {"ok": False, "reason": "job_active"}))
        self.assertFalse(server._draining)
        server.COMPONENTS.require.assert_not_called()

    def test_handoff_is_idempotent_and_blocks_even_queued_starts(self):
        for _ in range(2):
            self.assertEqual(self.post(), (200, {"ok": True, "draining": True}))
        with patch.object(server, "require_game", side_effect=AssertionError("unexpected start")):
            for start in (server.create_round, server.create_adjudication_job):
                with self.assertRaises(server.DiceArenaError) as rejected:
                    start("dice")
                self.assertEqual(rejected.exception.status, 409)
            self.assertEqual(self.post("/api/game/rounds")[0], 409)
            self.assertEqual(self.post("/api/session/actions")[0], 409)
            with patch.object(server, "_SESSION", Mock(enabled=True)) as session:
                server._board_dispatch("confirm")
                session.submit.assert_not_called()
        server.COMPONENTS.require.assert_not_called()

    def test_running_provider_call_blocks_handoff_after_round_exit(self):
        with patch.object(server, "_game_provider_id", return_value="fake"):
            provider = server.COMPONENTS.require.return_value
            provider.grasp_cup.side_effect = lambda **_: self.post()
            result = server._round_robot_fn("dice")({"command": "grasp_cup"}, None, None, None)
            self.assertEqual(result, (409, {"ok": False, "reason": "arm_busy"}))
        self.assertEqual(self.post()[0], 200)

    def test_admission_cannot_close_while_a_round_is_being_created(self):
        observed = []

        def load(*_):
            observed.append(self.post())
            raise server.InvalidRequestError("simulated unavailable manifest")

        with patch.object(server, "require_game", side_effect=load):
            with self.assertRaises(server.InvalidRequestError):
                server.create_round("dice")
        self.assertEqual(observed, [(409, {"ok": False, "reason": "round_active"})])
        self.assertEqual(self.post()[0], 200)

    def test_cancelled_job_still_has_to_release_its_worker(self):
        thread = Mock()
        thread.is_alive.return_value = True
        server.jobs["j"] = SimpleNamespace(status="error", thread=thread)
        self.assertEqual(self.post(), (409, {"ok": False, "reason": "job_active"}))
        thread.is_alive.return_value = False
        self.assertEqual(self.post()[0], 200)

    def test_pending_and_inflight_post_round_home_block_handoff(self):
        server.rounds["r"] = SimpleNamespace(status="exited")
        finished = threading.Event()
        release = threading.Event()
        observed = []

        def home(**kwargs):
            release.wait(timeout=2)
            observed.append(self.post())
            finished.set()
            return {"status": "completed"}

        with patch.object(server, "_game_provider_id", return_value="fake"):
            server.COMPONENTS.require.return_value.ensure_home.side_effect = home
            server._watch_round_arm_reset("r", "dice", server._arm_reset_generation)
            try:
                observed.append(self.post())
            finally:
                release.set()
            self.assertTrue(finished.wait(timeout=3))
            self.assertEqual(observed, [(409, {"ok": False, "reason": "arm_busy"})] * 2)


if __name__ == "__main__":
    unittest.main()
