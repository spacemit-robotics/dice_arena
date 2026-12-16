# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
"""C++ business gates and actual C++ Mock execution through the Python bridge."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT.parents[2]
# The installed Mock configuration; tests replace its @...@ paths.
MOCK = ROOT / "config/mock.install.json.in"
sys.path.insert(0, str(ROOT / "python"))
sys.path.insert(0, str(SDK / "components/control/manipulation/bindings/python"))
from cup_shake.policy import CupPolicy  # noqa: E402 - source-tree test paths
from cup_shake import CupApplication  # noqa: E402 - source-tree test paths
from cup_shake.planners import make_planner  # noqa: E402 - source-tree test paths
from spacemit_manipulation import DeviceCommandError  # noqa: E402 - source-tree test paths


class ApplicationLayoutTests(unittest.TestCase):
    def test_one_application_package_and_component_example(self):
        self.assertFalse((ROOT.parent / "cup_shake").exists())
        self.assertFalse((ROOT.parent / "manipulation_point_demo").exists())
        package = ET.parse(ROOT / "package.xml").getroot()
        self.assertEqual(package.findtext("name"), "dice_arena")
        self.assertEqual([item.text for item in package.findall("depend")], ["manipulation"])
        dependencies = [item.text for item in package.findall("system_depend")]
        self.assertEqual(len(dependencies), len(set(dependencies)))
        self.assertTrue(
            {
                "python3-numpy",
                "python3-opencv",
                "python3-scipy",
                "python3-spacemit-ort",
                "spacemit-onnxruntime",
            }
            <= set(dependencies)
        )
        self.assertTrue(
            (
                SDK / "components/control/manipulation/examples/point_sequence/point_sequence.yaml"
            ).is_file()
        )
        for resource in ("algorithms", "calibration", "game", "python/cup_shake"):
            self.assertTrue((ROOT / resource).is_dir(), resource)


class SiteConfigurationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="dice site configuration ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.prefix = self.root / "install"
        self.source = self.root / "algorithms"
        self.destination = self.root / "cup_application.json"
        self.marker = self.prefix / "bin/validated"
        (self.prefix / "bin").mkdir(parents=True)
        (self.prefix / ".spacemit-manipulation.json").write_text(
            json.dumps(dict(bindir="bin", libdir="lib")), encoding="utf-8"
        )
        self.validator = self.prefix / "bin/manipulation-device"
        self.validator.write_text(
            "#!/usr/bin/env python3\nfrom pathlib import Path\n"
            "Path(__file__).with_name('validated').touch()\nprint('valid')\n",
            encoding="utf-8",
        )
        self.validator.chmod(0o755)
        package = self.source / "cup_grasp_demo/flow"
        package.mkdir(parents=True)
        (package.parent / "__init__.py").touch()
        (package / "__init__.py").touch()
        (package / "green_pipeline.py").write_text(
            "import json\nfrom pathlib import Path\n"
            "def load_config(path):\n    return json.loads(Path(path).read_text())\n"
            "def validate(config):\n    return config['green_cup']\n",
            encoding="utf-8",
        )
        (self.root / "green_cup.json").write_text(
            json.dumps(
                dict(green_cup=dict(open_targets_0_100=[0] * 6, grip_targets_0_100=[10] * 6))
            ),
            encoding="utf-8",
        )
        (self.root / "device.yaml").write_text("mock fixture\n", encoding="utf-8")

    def configure(self):
        return subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools/configure_site.py"),
                str(self.prefix),
                str(self.root / "device.yaml"),
                str(self.source),
                str(self.root / "green_cup.json"),
                str(self.root / "runtime"),
                str(self.destination),
            ],
            capture_output=True,
            text=True,
            timeout=10,
            env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
        )

    def assert_existing_kept(self, result):
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("existing file kept", result.stderr)
        self.assertIn(str(self.destination), result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_new_configuration_keeps_relative_paths_and_no_hand_copy(self):
        result = self.configure()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.marker.is_file())
        config = json.loads(self.destination.read_text())
        self.assertEqual(config["schema_version"], 3)
        for key in ("executable", "device_plan", "policy_library", "state_file"):
            self.assertFalse(Path(config[key]).is_absolute())
        self.assertEqual(config["planner"]["config"], "green_cup.json")
        # Hand poses are read from green_cup.json when the application connects, never copied.
        for key in ("open_positions", "grip_positions", "duration_s", "gestures"):
            self.assertNotIn(key, config)

    def test_existing_configuration_preserved_before_loading_dependencies(self):
        original = b'{"grip_confirmation": "operator", "site_parameter": 42}\n'
        self.destination.write_bytes(original)
        self.destination.chmod(0o600)
        before = self.destination.stat()
        (self.prefix / ".spacemit-manipulation.json").unlink()
        self.assert_existing_kept(self.configure())
        self.assertEqual(self.destination.read_bytes(), original)
        self.assertEqual(self.destination.stat().st_mtime_ns, before.st_mtime_ns)
        self.assertEqual(self.destination.stat().st_mode, before.st_mode)
        self.assertFalse(self.marker.exists())

    def test_existing_symlink_preserves_link_and_target(self):
        target = self.root / "operator.json"
        target.write_bytes(b"operator configuration\n")
        self.destination.symlink_to(target.name)
        self.assert_existing_kept(self.configure())
        self.assertEqual(os.readlink(self.destination), target.name)
        self.assertEqual(target.read_bytes(), b"operator configuration\n")
        self.assertFalse(self.marker.exists())

    def test_dangling_symlink_does_not_create_target(self):
        target = self.root / "missing.json"
        self.destination.symlink_to(target.name)
        self.assert_existing_kept(self.configure())
        self.assertEqual(os.readlink(self.destination), target.name)
        self.assertFalse(target.exists())
        self.assertFalse(self.marker.exists())

    def test_existing_directory_is_rejected_cleanly(self):
        self.destination.mkdir()
        self.assert_existing_kept(self.configure())
        self.assertTrue(self.destination.is_dir())
        self.assertFalse(self.marker.exists())

    def test_file_created_during_validation_is_not_overwritten(self):
        self.validator.write_text(
            "#!/usr/bin/env python3\nfrom pathlib import Path\n"
            f"Path({str(self.destination)!r}).write_text('created concurrently')\n",
            encoding="utf-8",
        )
        self.assert_existing_kept(self.configure())
        self.assertEqual(self.destination.read_text(), "created concurrently")


class RoundPreparationTests(unittest.TestCase):
    def setUp(self):
        from cup_shake.green_cup import GreenCupPlanner

        directory = tempfile.TemporaryDirectory(prefix="dice-arm-check-")
        self.addCleanup(directory.cleanup)
        config = Path(directory.name) / "app.json"
        config.write_text(
            json.dumps(
                dict(
                    schema_version=3,
                    executable="unused",
                    device_plan="app.json",
                    policy_library=os.environ["CUP_TASK_LIBRARY"],
                    planner=dict(type="green_cup"),
                    speed_scale=0.1,
                )
            )
        )
        self.app = CupApplication(config, require_round_preparation=True)
        self.addCleanup(self.app.close)
        self.app.policy = CupPolicy(os.environ["CUP_TASK_LIBRARY"])
        self.app.planner = Mock(controller_limits=GreenCupPlanner.controller_limits)
        self.device = self.app.client = Mock()
        limits = [dict(joint=joint) for joint in range(1, 8)]
        self.ready = dict(
            enabled=True,
            moving=False,
            fault=False,
            latched=False,
            position_mode=True,
            controller_limits=limits,
        )
        self.device.state.return_value = dict(self.ready, position_mode=False)
        self.device.diagnose.return_value = self.ready

    def test_handoff_before_fresh_limits_without_motion(self):
        before = self.app.command("grasp_cup")
        self.assertEqual(before["status"], "failed")
        self.assertEqual(self.device.mock_calls, [])
        self.assertEqual(self.app.command("prepare_round")["status"], "completed")
        self.assertEqual(
            [entry[0] for entry in self.device.mock_calls],
            ["state", "select_arm_position_control", "diagnose"],
        )
        self.assertEqual(self.app.policy.state, "needs_home")

    def home_fixture(self):
        self.assertEqual(self.app.command("prepare_round")["status"], "completed")
        self.app.planner.home = [0.0] * 7
        self.app.hand = dict(open=[1.0] * 6, duration_s=0.5)
        motion = dict(kind="point", target=self.app.planner.home, speed_scale=0.05)
        self.app.planner.gesture.return_value = motion
        self.app.planner.motions.return_value = [motion]
        self.device.state.return_value = dict(
            self.ready,
            joints_rad=[0.0] * 7,
            effector_positions=[1.0] * 6,
            effector_fault=False,
            effector_command_active=False,
            effector_moving=False,
        )

    def test_game_home_waits_for_motion_to_end_and_does_not_replay(self):
        self.home_fixture()
        ready = self.device.state.return_value
        self.device.state.side_effect = [ready, dict(ready, moving=True), ready]
        result = self.app.command("ensure_home")
        self.assertEqual(result["status"], "completed", result)
        self.assertTrue(result["at_home"])
        self.device.move_arm.assert_called_once()

    def test_game_home_rejects_final_pose_outside_tolerance(self):
        self.home_fixture()
        self.device.state.return_value["joints_rad"][0] = 0.2
        result = self.app.command("reset_home", timeout_seconds=0.15)
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(self.app.policy.state, "fault")
        self.device.move_arm.assert_called_once()

    def test_game_settle_rejects_unconfirmed_return_before_vision(self):
        self.home_fixture()
        for name in ("home", "approach", "grip", "lift", "shake"):
            if name == "lift":
                self.app.policy.confirm_grip()
            self.app.policy.step(name, 0)
            self.app.policy.step(name, 1)
        self.device.state.return_value["moving"] = True
        result = self.app.command("settle_dice", timeout_seconds=0.15)
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(self.app.policy.state, "fault")
        self.assertEqual(self.device.move_arm.call_count, 2)

    def test_missing_live_limit_blocks_grasp_and_home_even_after_a_success(self):
        self.assertEqual(self.app.command("prepare_round")["status"], "completed")
        self.device.reset_mock()
        self.device.state.return_value = self.ready  # An old complete reading cannot be reused.
        self.device.diagnose.return_value = dict(self.ready, controller_limits=[])
        result = self.app.command("prepare_round")
        self.assertEqual(result["status"], "failed")
        self.assertIn("七轴关节限位", result["reason"])
        for command in ("grasp_cup", "reset_home", "ensure_home"):
            self.assertEqual(self.app.command(command)["status"], "failed")
        self.assertEqual([entry[0] for entry in self.device.mock_calls], ["state", "diagnose"])

    def test_moving_arm_is_refused_before_handoff(self):
        self.device.state.return_value = dict(self.ready, moving=True, position_mode=False)
        self.assertEqual(self.app.command("prepare_round")["status"], "failed")
        self.device.select_arm_position_control.assert_not_called()
        self.device.diagnose.assert_not_called()

    def test_transient_feedback_only_repeats_reads(self):
        self.device.state.side_effect = [
            DeviceCommandError("incomplete or stale arm feedback"),
            dict(self.ready, position_mode=False),
        ]
        self.device.diagnose.side_effect = [
            DeviceCommandError("incomplete or stale arm feedback"),
            self.ready,
        ]
        self.assertEqual(self.app.command("prepare_round")["status"], "completed")
        self.assertEqual(
            [entry[0] for entry in self.device.mock_calls],
            ["state", "state", "select_arm_position_control", "diagnose", "diagnose"],
        )

    def test_persistent_stale_feedback_blocks_motion_without_locking_idle_task(self):
        self.app.config["state_file"] = "task_state.json"
        self.device.state.side_effect = DeviceCommandError("incomplete or stale arm feedback")
        result = self.app.command("prepare_round")
        self.assertEqual((result["status"], result["state"]), ("failed", "needs_home"))
        self.assertIsNone(self.app.recorded_state())
        self.assertEqual(self.app.command("grasp_cup")["status"], "failed")
        self.assertEqual([entry[0] for entry in self.device.mock_calls], ["state"] * 3)
        self.device.state.side_effect = None
        self.device.state.return_value = self.ready
        self.assertEqual(self.app.command("prepare_round")["status"], "completed")

    def test_latched_device_requires_confirmed_recovery(self):
        self.device.state.side_effect = DeviceCommandError(
            "incomplete or stale arm feedback", latched=True
        )
        self.assertEqual(self.app.command("prepare_round")["state"], "fault")
        self.assertEqual(self.app.command("prepare_round")["status"], "failed")
        self.device.state.assert_called_once()

    def test_can_switch_keeps_device_latch_but_allows_a_plain_timeout_to_retry(self):
        self.app.config["state_file"] = "task_state.json"
        self.device.select_arm_position_control.side_effect = [
            DeviceCommandError("timeout", latched=False),
            DeviceCommandError("controller stopped responding", latched=True),
        ]
        result = self.app.command("prepare_round")
        self.assertEqual((result["status"], result["state"]), ("failed", "needs_home"))
        self.assertIn("CAN", result["reason"])
        self.assertIsNone(self.app.recorded_state())
        result = self.app.command("prepare_round")
        self.assertEqual((result["status"], result["state"]), ("failed", "fault"))
        self.assertEqual(self.app.recorded_state()["state"], "fault")
        self.assertEqual(self.app.command("prepare_round")["state"], "fault")
        self.assertEqual(self.device.select_arm_position_control.call_count, 2)
        self.device.diagnose.assert_not_called()

    def test_no_retry_on_other_failure_or_cancellation(self):
        self.device.state.side_effect = DeviceCommandError("device disconnected")
        self.assertEqual(self.app.command("prepare_round")["status"], "failed")
        self.device.state.assert_called_once()
        self.device.reset_mock()
        self.device.state.side_effect = DeviceCommandError("incomplete or stale arm feedback")
        result = self.app.command("prepare_round", is_cancelled=lambda: self.device.state.called)
        self.assertEqual(result["status"], "failed")
        self.device.state.assert_called_once()
        self.device.select_arm_position_control.assert_not_called()

    def test_locked_task_preserves_original_record_on_retry_and_exit(self):
        self.app.config["state_file"] = "task_state.json"
        self.app.policy.step("failure", 2)
        for state, reason in (
            ("held", "interrupted"),
            ("fault", "task state fault needs the operator; " * 5 + "CAN"),
        ):
            record = dict(state=state, phase="shake", reason=reason, time_unix_s=123)
            self.app.state_file.write_text(json.dumps(record))
            for command in ("prepare_round", "prepare_round", "reset_home", "ensure_home"):
                result = self.app.command(command)
                self.assertEqual((result["status"], result["state"]), ("failed", "fault"))
                self.assertNotIn("cup_shake.sh reset", result["reason"])
                self.assertNotIn("needs the operator", result["reason"])
                self.assertEqual(self.app.recorded_state(), record)
        self.assertEqual(self.device.mock_calls, [])

    def interrupted_task(self):
        self.app.config["state_file"] = "task_state.json"
        self.app.policy.step("failure", 2)
        self.app._hand_open = True
        self.app._round_prepared = True
        self.app.hand = {"open": [1.0] * 6}
        self.app._record("original failure")
        self.ready.update(
            effector_feedback="none",
            effector_fault=False,
            effector_command_active=False,
            effector_moving=False,
        )
        client = Mock()
        client.state.return_value = client.diagnose.return_value = self.ready
        return client

    def test_confirmed_recovery_replaces_task_after_live_checks_without_moving(self):
        client = self.interrupted_task()
        with patch("cup_shake.runtime.DeviceClient", return_value=client):
            result = self.app.command("recover_round")
        self.assertEqual(result["status"], "completed", result)
        self.device.close.assert_called_once()
        self.assertEqual([entry[0] for entry in client.mock_calls], ["state", "diagnose"])
        self.assertEqual(self.app.policy.state, "needs_home")
        self.assertIsNone(self.app.recorded_state())
        self.assertIsNone(self.app._hand_open)
        self.assertFalse(self.app._round_prepared)
        self.assertFalse(self.app._moved)
        for command in ("ensure_home", "grasp_cup", "reset_home"):
            self.assertEqual(self.app.command(command)["status"], "failed")
        self.assertEqual([entry[0] for entry in client.mock_calls], ["state", "diagnose"])
        self.assertEqual(self.app.command("recover_round")["status"], "failed")
        self.assertEqual(self.app.command("prepare_round")["status"], "completed")
        self.assertTrue(self.app._round_prepared)

    def test_failed_recovery_preserves_original_record_and_allows_another_attempt(self):
        client = self.interrupted_task()
        original = self.app.recorded_state()
        with patch("cup_shake.runtime.DeviceClient", side_effect=RuntimeError("unavailable")):
            self.assertEqual(self.app.command("recover_round")["status"], "failed")
        for change in (
            dict(moving=True),
            dict(fault=True),
            dict(latched=True),
            dict(enabled=False),
            dict(effector_holding=True),
            dict(effector_moving=True),
            dict(effector_fault=True),
            dict(effector_feedback="position", effector_positions=[0.5] * 6),
            dict(controller_limits=[]),
        ):
            with self.subTest(change=change):
                new_client = Mock()
                new_client.state.return_value = self.ready
                new_client.diagnose.return_value = dict(self.ready, **change)
                with patch("cup_shake.runtime.DeviceClient", return_value=new_client):
                    self.assertEqual(self.app.command("recover_round")["status"], "failed")
                self.assertFalse(self.app._round_prepared)
                self.assertEqual(self.app.command("grasp_cup")["status"], "failed")
                self.assertEqual(self.app.command("ensure_home")["status"], "failed")
                self.assertEqual(self.app.recorded_state(), original)
                self.assertEqual(self.app.policy.state, "fault")
        with patch("cup_shake.runtime.DeviceClient", return_value=client):
            self.assertEqual(self.app.command("recover_round")["status"], "completed")

    def test_cancelled_recovery_does_not_reset(self):
        client = self.interrupted_task()
        original = self.app.recorded_state()
        with patch("cup_shake.runtime.DeviceClient", return_value=client):
            result = self.app.command("recover_round", is_cancelled=lambda: client.diagnose.called)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.app.recorded_state(), original)
        self.assertFalse(self.app._round_prepared)

    def test_recovery_does_not_erase_a_newer_interruption(self):
        client = self.interrupted_task()
        newer = dict(state="held", phase="lift", reason="new interruption", time_unix_s=456)

        def diagnose(**kwargs):
            self.app.state_file.write_text(json.dumps(newer))
            return self.ready

        client.diagnose.side_effect = diagnose
        with patch("cup_shake.runtime.DeviceClient", return_value=client):
            self.assertEqual(self.app.command("recover_round")["status"], "failed")
        self.assertEqual(self.app.recorded_state(), newer)
        self.assertEqual(self.app.policy.state, "fault")
        self.assertFalse(self.app._round_prepared)


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.policy = CupPolicy(os.environ["CUP_TASK_LIBRARY"])
        self.addCleanup(self.policy.close)

    def complete(self, phase):
        self.policy.step(phase, 0)
        self.policy.step(phase, 1)

    def test_order_grip_gate_and_no_unsafe_home_open(self):
        with self.assertRaises(RuntimeError):
            self.complete("lift")
        for name in ("home", "approach", "grip"):
            self.complete(name)
        with self.assertRaises(RuntimeError):
            self.complete("lift")
        with self.assertRaises(RuntimeError):
            self.complete("home")
        self.policy.confirm_grip()
        self.complete("lift")
        with self.assertRaises(RuntimeError):
            self.complete("open")
        for name in ("shake", "lower", "open", "return_home"):
            self.complete(name)
        self.assertEqual(self.policy.state, "ready")

    def test_abandoned_phase_keeps_the_state(self):
        self.complete("home")
        self.policy.step("approach", 0)
        self.policy.abandon("approach")
        self.assertEqual((self.policy.state, self.policy.active), ("ready", ""))
        self.complete("approach")  # The same phase may begin again.
        with self.assertRaises(RuntimeError):
            self.policy.abandon("grip")  # Only the active phase can be abandoned.

    def test_fault_never_recovers_implicitly(self):
        self.policy.step("failure", 2)
        self.assertEqual(self.policy.state, "fault")
        for name in ("home", "approach", "grip", "return_home", "gesture"):
            with self.assertRaises(RuntimeError):
                self.complete(name)

    def test_older_configuration_and_misplaced_hand_poses_are_refused(self):
        from cup_shake.runtime import CupApplication

        with tempfile.TemporaryDirectory(prefix="dice schema ") as temporary:
            config = json.loads(MOCK.read_text(encoding="utf-8"))
            path = Path(temporary) / "cup_application.json"
            for change, message in (
                (dict(schema_version=2), "schema_version 3"),
                # A green cup planner reads its hand poses from green_cup.json.
                (dict(planner=dict(type="green_cup")), "remove duration_s, gestures"),
            ):
                path.write_text(json.dumps(dict(config, **change)), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, message):
                    CupApplication(path)
            fixture = {k: v for k, v in config.items() if k != "grip_positions"}
            path.write_text(json.dumps(fixture), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "fixture planner needs"):
                CupApplication(path)

    def test_visual_paths_resolve_from_application_configuration(self):
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary) / "site"
            config = dict(
                type="green_cup",
                source_root="../assets",
                config="../assets/config.json",
                session_directory="runtime/sessions",
            )
            with patch("cup_shake.green_cup.GreenCupPlanner") as planner:
                make_planner(config, lambda: None, "agx_nero_revo2", base)
                actual = planner.call_args.args[0]
                self.assertEqual(Path(actual["source_root"]), Path(temporary) / "assets")
                self.assertEqual(Path(actual["config"]), Path(temporary) / "assets/config.json")
                self.assertEqual(Path(actual["session_directory"]), base / "runtime/sessions")

    @unittest.skipUnless(os.environ.get("MANIPULATION_DEVICE"), "device executable not supplied")
    def test_mock_full_application_and_cancel_latch(self):
        with tempfile.TemporaryDirectory(prefix="cup-application-") as temporary:
            config = json.loads(MOCK.read_text())
            state_file = Path(temporary) / "runtime/task_state.json"
            config.update(
                executable=os.environ["MANIPULATION_DEVICE"],
                device_plan=str(SDK / "components/control/manipulation/examples/mock_device.yaml"),
                policy_library=os.environ["CUP_TASK_LIBRARY"],
                state_file=str(state_file),
            )
            filename = Path(temporary) / "app.json"
            filename.write_text(json.dumps(config))
            open_loop = Path(temporary) / "open_loop.yaml"
            open_loop.write_text(
                (SDK / "components/control/manipulation/examples/mock_device.yaml")
                .read_text()
                .replace("    effector:\n", "    effector:\n        feedback: none\n")
            )
            loop_config = dict(config, device_plan=str(open_loop))
            (Path(temporary) / "loop.json").write_text(json.dumps(loop_config))
            app = CupApplication(Path(temporary) / "loop.json", allow_motion=True)
            # Open-loop hand: the cycle completes on unverified hand moves, grip stays unverified.
            try:
                # An unmeasured hand is opened before the first grasp, even at HOME.
                self.assertFalse(app.command("query_pose")["at_home"])
                events = []
                self.assertEqual(
                    app.command("grasp_cup", on_event=events.append)["status"], "completed"
                )
                self.assertIn("home", [event.get("phase") for event in events])
                for command in ("shake_dice", "settle_dice"):
                    self.assertEqual(app.command(command)["status"], "completed")
                for command in ("grasp_cup", "shake_dice", "settle_dice"):
                    result = app.command(command)
                    self.assertEqual(result["status"], "completed", result)
                    self.assertFalse(result["physical_grip_verified"])
                self.assertTrue(app.command("query_pose")["at_home"])
            finally:
                app.close()
            app = CupApplication(filename, allow_motion=True)
            try:
                for command in ("grasp_cup", "shake_dice", "settle_dice"):
                    result = app.command(command)
                    self.assertEqual(result["status"], "completed", result)
                self.assertTrue(app.command("query_pose")["at_home"])
                self.assertEqual(app.command("gesture:win")["status"], "completed")
                self.assertTrue(app.command("query_pose")["at_home"])
                for command in ("reset_home", "ensure_home"):  # The original home action moves.
                    result = app.command(command)
                    self.assertEqual(
                        (result["status"], result["at_home"]), ("completed", True), result
                    )
                # Cancelled before anything moved: nothing to inspect, the task stays idle.
                result = app.command("grasp_cup", is_cancelled=lambda: True)
                self.assertEqual((result["status"], app.policy.state), ("failed", "ready"))
                self.assertFalse(state_file.exists())
                # Cancelled once the arm moves: the task latches and the state is recorded.
                calls = iter([False] * 6 + [True] * 1000)
                result = app.command("grasp_cup", is_cancelled=lambda: next(calls))
                self.assertEqual((result["status"], app.policy.state), ("failed", "fault"))
                self.assertEqual(app.command("grasp_cup")["status"], "failed")
                self.assertEqual(
                    app.command("reset_home")["status"], "failed"
                )  # Never after a fault.
            finally:
                app.close()
            # The record outlives the process until the operator resets it.
            self.assertEqual(json.loads(state_file.read_text())["state"], "fault")
            app = CupApplication(filename, allow_motion=True)
            try:
                result = app.command("reset_home")
                self.assertEqual(result["status"], "failed")
                self.assertIn("bash scripts/cup_shake.sh reset", result["reason"])
            finally:
                app.close()
            self.assertEqual(CupApplication(filename).reset()["state"], "fault")
            self.assertFalse(state_file.exists())
            app = CupApplication(filename, allow_motion=True)
            try:
                self.assertEqual(app.command("reset_home")["status"], "completed")
            finally:
                app.close()


if __name__ == "__main__":
    unittest.main()
