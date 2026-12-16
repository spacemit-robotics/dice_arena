# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Fault-injection tests for fresh feedback and separate camera publication."""

import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import numpy as np
import pytest

from calibration.web import runtime
from calibration.web.common import CODE, CONFIG, ROOT, read, write
from calibration.web.runtime import BrowserPreview, LiveCamera, confirm_hold, confirm_stationary


class FakeClock:
    def __init__(self):
        self.value = 0.0

    def monotonic(self):
        self.value += 0.1
        return self.value


def arm_with(q, stamps):
    arm = Mock()
    arm.read_joints.side_effect = [
        {"joints_rad": q(i), "sdk_timestamp": s} for i, s in enumerate(stamps)
    ]
    arm.state.return_value = {
        "moving": False,
        "fault": False,
        "enabled": True,
        "position_mode": True,
    }
    return arm


def test_stopped_requires_fresh_stationary_feedback(monkeypatch):
    monkeypatch.setattr(runtime.time, "monotonic", FakeClock().monotonic)
    arm = arm_with(lambda i: [0.0] * 7, range(20))
    proof = confirm_hold(arm)
    assert proof["confirmed"]
    arm.hold.assert_called_once_with()
    assert proof["stationary_window_s"] >= 0.5


def test_repeated_or_moving_feedback_never_confirms(monkeypatch):
    monkeypatch.setattr(runtime.time, "monotonic", FakeClock().monotonic)
    with pytest.raises(RuntimeError, match="时间戳"):
        confirm_stationary(arm_with(lambda i: [0.0] * 7, [1] * 20))
    with pytest.raises(RuntimeError, match="静止"):
        confirm_stationary(arm_with(lambda i: [i * 0.01] * 7, range(100)), timeout=1.0)


def test_preview_records_each_frame_and_rejects_missing_board(tmp_path):
    (tmp_path / "commands").mkdir()
    write(tmp_path / "commands" / "001.json", {"command": "sample"})
    camera = SimpleNamespace(
        camera_matrix=np.eye(3),
        dist_coeffs=np.zeros(5),
        capture=lambda: np.zeros((20, 30, 3), np.uint8),
    )
    detector = Mock()
    detector.detect.side_effect = ValueError("No markers")
    records = []

    def on_frame(*args):
        records.append(args)
        if len(records) == 2:
            write(tmp_path / "commands" / "002.json", {"command": "finish"})

    view = BrowserPreview(tmp_path)
    assert view.read_command(camera, detector, 0, on_frame=on_frame) == "q"
    assert len(records) == 2
    assert read(tmp_path / "progress.json")["last_accepted"] is False
    assert read(tmp_path / "detection.json")["detected"] is False


def test_camera_publishes_without_motion_loop(tmp_path):
    class Camera:
        camera_matrix, dist_coeffs, info = np.eye(3), np.zeros(5), {"serial": "fake"}

        def capture(self):
            time.sleep(0.01)
            return np.full((20, 30, 3), 50, np.uint8)

        def close(self):
            self.closed = True

    base = Camera()
    camera = LiveCamera(base, tmp_path)
    try:
        assert camera.capture().shape == (20, 30, 3)
        deadline = time.monotonic() + 2
        while not (tmp_path / "frame.json").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert read(tmp_path / "frame.json")["width"] == 30
        assert (tmp_path / "preview.jpg").stat().st_size > 0
    finally:
        camera.close()
    assert base.closed
    assert not camera.thread.is_alive()


# Fake devices exist only in this test subprocess; production has no simulated
# success mode or dependency on these fixtures.
FAKE_DEVICES = """
import sys, time
from pathlib import Path
from types import SimpleNamespace
import numpy as np
from calibration.web.common import write
sys.path.insert(0, str(Path.cwd()/'calibration'))
import sensors
class Camera:
    def __init__(self, *args, **kwargs):
        self.camera_matrix=np.array([[100.,0,32],[0,100.,24],[0,0,1.]])
        self.dist_coeffs=np.zeros(5)
        self.info={'serial':'fake','width':64,'height':48}
        write(Path(sys.argv[1]) / "heartbeat.json", {"monotonic": time.monotonic()})
    def capture(self):
        time.sleep(.03)
        return np.zeros((48,64,3),np.uint8)
    def close(self): pass
class Arm:
    def __init__(self, *args, **kwargs): self.robot=self; self.stamp=0
    def read_joints(self):
        time.sleep(.02)
        self.stamp+=1
        return dict(joints_rad=[0.]*7,joints_deg=[0.]*7,sdk_timestamp=self.stamp)
    def read(self): return np.eye(4)
    def state(self): return dict(moving=False, fault=False, enabled=True, position_mode=True)
    def close(self): pass
import framework
framework.pin = lambda motion: None
framework.close = lambda: None
sensors.RealSenseCamera=Camera
sensors.ArmFeedback=Arm
from calibration.web.worker import main
main()
"""


def make_job(tmp_path, action):
    job = tmp_path / "job"
    (job / "commands").mkdir(parents=True)
    config = read(CONFIG)
    config.update(
        state_file=str(tmp_path / "state.json"),
        output_root=str(tmp_path / "datasets"),
        measurement=None,
        hand_board="calibration/config/board_4x5_21p5mm.json",
    )
    write(job / "config.json", config)
    write(
        job / "request.json",
        {"action": action, "heartbeat_timeout": 1 if action == "inspect" else 10},
    )
    write(job / "heartbeat.json", {"monotonic": time.monotonic()})
    return job, config


def test_real_worker_heartbeat_loss_cleans_up_and_verifies_stop(tmp_path):
    job, _ = make_job(tmp_path, "inspect")
    worker_timeout = 15
    # Let startup finish before the fake camera starts the heartbeat timeout.
    write(job / "heartbeat.json", {"monotonic": time.monotonic() + worker_timeout})
    env = dict(os.environ, PYTHONPATH=str(CODE), OPENBLAS_NUM_THREADS="1")
    result = subprocess.run(
        [sys.executable, "-c", FAKE_DEVICES, str(job)],
        cwd=CODE,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=worker_timeout,
    )
    assert result.returncode == 0, result.stdout.decode()
    assert read(job / "outcome.json")["status"] == "cancelled", result.stdout.decode()
    assert read(job / "stop.json")["confirmed"] is True
    assert (job / "cancel.json").exists()


def test_worker_uses_original_solver_without_hardware(tmp_path):
    from core import pose_matrix, inverse

    job, config = make_job(tmp_path, "solve")
    dataset = tmp_path / "input"
    dataset.mkdir()
    write(
        dataset / "manifest.json",
        {
            "schema": 1,
            "mode": "eye_to_hand",
            "T_flange_tcp": np.eye(4).tolist(),
            "tcp": "flange",
            "board": {},
            "camera": {"serial": "synthetic"},
        },
    )
    rng = np.random.default_rng(4)
    bc = pose_matrix([0.42, -0.18, 0.7, 0.2, -0.3, 0.4])
    fm = pose_matrix([0.02, 0.03, 0.11, -0.4, 0.2, 0.1])
    for i in range(24):
        bf = pose_matrix([*rng.uniform(-0.3, 0.3, 3), *rng.uniform(-0.8, 0.8, 3)])
        write(
            dataset / f"sample_{i:04d}.json",
            {"T_base_flange": bf.tolist(), "T_camera_board": (inverse(bc) @ bf @ fm).tolist()},
        )
    write(Path(config["state_file"]), {"dataset": str(dataset)})
    env = dict(os.environ, PYTHONPATH=str(CODE), OPENBLAS_NUM_THREADS="1")
    result = subprocess.run(
        [sys.executable, "-m", "calibration.web.worker", str(job)],
        cwd=CODE,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=15,
    )
    assert result.returncode == 0, result.stdout.decode()
    assert read(job / "outcome.json")["status"] == "completed", result.stdout.decode()
    state = read(config["state_file"])
    solved = read(state["result"])
    assert solved["quality_passed"] is True
    np.testing.assert_allclose(solved["T_base_camera"], bc, atol=1e-8)
    assert not (job / "preview.jpg").exists()


@pytest.mark.parametrize("action", ["auto", "first"])
@pytest.mark.parametrize(
    "observation", ["missing", "partial", "fixed_table", "correct", "relocated"]
)
def test_board_validation_at_capture_not_startup(tmp_path, monkeypatch, action, observation):
    import home_start

    monkeypatch.setattr(home_start, "move_home", home_start.move_home)
    import sensors
    import calibrate
    import preview
    import auto_collect
    from core import pose_matrix
    from calibration.web.worker import install_adapters

    job = tmp_path / "job"
    job.mkdir()
    calibration = tmp_path / "calibration.json"
    ident = np.eye(4).tolist()
    write(calibration, {"T_base_camera": ident, "T_flange_tcp": ident, "T_tcp_board": ident})
    plan = tmp_path / "plan.json"
    write(plan, {"calibration": str(calibration), "board": {}})
    capture = Mock()
    if observation in ("missing", "partial"):
        capture.side_effect = ValueError(
            "No board" if observation == "missing" else "Incomplete board"
        )
    else:
        observed = np.eye(4)
        if observation == "relocated":
            observed = pose_matrix([0.06, 0, 0, 0, 0, np.deg2rad(20)])
        elif observation == "fixed_table":
            observed[0, 3] = 0.3
        capture.return_value = (
            {
                "T_base_flange": ident,
                "T_camera_board": observed.tolist(),
                "quality": {"corners": 12},
            },
            None,
            None,
        )
    ready, detector = Mock(), Mock()
    for obj, name, value in [
        (sensors, "RealSenseCamera", sensors.RealSenseCamera),
        (sensors, "ArmFeedback", sensors.ArmFeedback),
        (sensors, "CharucoDetector", detector),
        (calibrate, "capture_sample", capture),
        (preview, "CollectionPreview", preview.CollectionPreview),
        (auto_collect, "capture_sample", auto_collect.capture_sample),
        (auto_collect, "AutoCollectionView", auto_collect.AutoCollectionView),
        (auto_collect, "ensure_can_control", ready),
    ]:
        monkeypatch.setattr(obj, name, value)
    pending = Mock()
    install_adapters(job, {"action": action}, {"plan": str(plan)}, on_motion_ready=pending)
    arm, camera = Mock(), Mock()
    ready.side_effect = RuntimeError("control not ready")
    with pytest.raises(RuntimeError, match="control not ready"):
        auto_collect.ensure_can_control(arm)
    pending.assert_not_called()
    ready.side_effect = None
    ready.reset_mock()
    # Initial pose and HOME may be out of view. No camera or detector is needed
    # to enter control mode; the existing controller readiness checks still run.
    auto_collect.ensure_can_control(arm)
    ready.assert_called_once_with(arm)
    if action == "auto":
        arm.select_position_control.assert_called()
    else:
        arm.select_position_control.assert_not_called()
    pending.assert_called_once_with()
    detector.assert_not_called()
    capture.assert_not_called()
    frame_check = Mock()
    for attempt in range(2):
        fixed_board_detected = observation == "fixed_table" and attempt == 1
        if fixed_board_detected:
            sample, image, vis = capture.return_value
            moved_flange = pose_matrix([0.02, 0, 0, 0, 0, 0])
            capture.return_value = (dict(sample, T_base_flange=moved_flange.tolist()), image, vis)
        if observation in ("missing", "partial") or fixed_board_detected:
            message = "没有随末端移动" if fixed_board_detected else "board"
            with pytest.raises(ValueError, match=message):
                auto_collect.capture_sample(arm, camera, detector, frame_check=frame_check)
            assert (
                read(job / "capture_frames" / f"attempt_{attempt:04d}" / "capture.json")["status"]
                == "rejected"
            )
        else:
            assert (
                auto_collect.capture_sample(arm, camera, detector, frame_check=frame_check)
                == capture.return_value
            )
            saved = read(job / "capture_frames" / f"attempt_{attempt:04d}" / "capture.json")
            assert saved["status"] == "capture_validated"
            assert saved["sample"]["frame_archive"].endswith(f"attempt_{attempt:04d}")
        capture.assert_called_with(
            arm,
            camera,
            detector,
            frame_check=frame_check,
            frame_observer=ANY,
            check_discarded=action != "auto",
        )
    if observation == "correct":
        capture.reset_mock()
        missed = sensors.IncompleteBoardError("No ChArUco markers detected")
        capture.side_effect = [missed, capture.return_value]
        if action == "auto":
            auto_collect.capture_sample(arm, camera, detector, frame_check=frame_check)
            assert capture.call_count == 2
            assert read(job / "capture_frames/attempt_0002/capture.json")["status"] == "rejected"
        else:
            with pytest.raises(sensors.IncompleteBoardError):
                calibrate.capture_sample(arm, camera, detector)
            assert capture.call_count == 1
        capture.reset_mock()
        capture.side_effect = missed
        with pytest.raises(sensors.IncompleteBoardError):
            auto_collect.capture_sample(arm, camera, detector, frame_check=frame_check)
        assert capture.call_count == (3 if action == "auto" else 1)
        capture.reset_mock()
        capture.side_effect = RuntimeError("Hand board left the drawn image window")
        with pytest.raises(RuntimeError, match="window"):
            auto_collect.capture_sample(arm, camera, detector, frame_check=frame_check)
        assert capture.call_count == 1
    # Return HOME likewise performs readiness without a board visibility gate.
    auto_collect.ensure_can_control(arm)
    assert ready.call_count == 2
    pending.assert_called_once_with()
    detector.assert_not_called()

    if action == "auto":
        ready.reset_mock()
        arm.select_position_control.side_effect = RuntimeError("CAN handoff not confirmed")
        with pytest.raises(RuntimeError, match="CAN handoff not confirmed"):
            auto_collect.ensure_can_control(arm)
        ready.assert_not_called()


def test_web_auto_returns_home_only_after_successful_solve(tmp_path, monkeypatch):
    from calibration.web.worker import BrowserWorkflow
    from calibration.workflow import Workflow

    job, config = make_job(tmp_path, "auto")
    flow = BrowserWorkflow(job)
    order = []

    def run(self, action):
        order.append(("collect_and_solve", action))
        self.save(result="saved-result.json")

    monkeypatch.setattr(Workflow, "run", run)
    monkeypatch.setattr(
        BrowserWorkflow, "return_to_home", lambda self: order.append(("home", self.state["result"]))
    )
    flow.run("auto")
    assert order == [("collect_and_solve", "auto"), ("home", "saved-result.json")]
    assert "home_required" not in read(config["state_file"])  # no motion readiness in this stub
    for error in (KeyboardInterrupt(), RuntimeError("capture failed")):

        def fail(*args, **kwargs):
            raise error

        monkeypatch.setattr(Workflow, "run", fail)
        order.clear()
        with pytest.raises(type(error)):
            flow.run("auto")
        assert order == []


@pytest.mark.parametrize("feedback", ["home", "elsewhere", "stale"])
def test_home_completion_requires_arrival_and_fresh_stationary_feedback(
    tmp_path, monkeypatch, feedback
):
    import home_start
    import sensors
    from calibration.web import worker

    job, config = make_job(tmp_path, "home")
    flow = worker.BrowserWorkflow(job)
    target = home_start.load_home(ROOT / config["home"])
    move = Mock(return_value=target)
    monkeypatch.setattr(home_start, "return_home", move)
    arm = Mock()
    monkeypatch.setattr(sensors, "ArmFeedback", Mock(return_value=arm))
    proof = {
        "confirmed": True,
        "joints_rad": target if feedback == "home" else [v + 0.1 for v in target],
        "sdk_timestamp": 100,
        "stationary_window_s": 0.6,
    }
    confirm = Mock(return_value=proof)
    if feedback == "stale":
        confirm.side_effect = RuntimeError("stale timestamp")
    monkeypatch.setattr(worker, "confirm_stationary", confirm)
    if feedback == "home":
        flow.return_to_home()
        assert read(config["state_file"])["home_required"] is False
        assert read(job / "home_return.json")["status"] == "completed"
        assert read(job / "home_return.json")["joint_error_deg"] == 0
    else:
        with pytest.raises(RuntimeError):
            flow.return_to_home()
        assert read(config["state_file"])["home_required"] is True
        assert read(job / "home_return.json")["status"] == "running"
    arm.close.assert_called_once()
    move.assert_called_once()


@pytest.mark.parametrize("pending", [True, False])
@pytest.mark.parametrize("offset", [0.0, 0.2, 1.2])
def test_fresh_home_check_clears_pending_only_when_at_home(tmp_path, offset, pending):
    from calibration.web.worker import reconcile_home
    from home_start import load_home

    job, config = make_job(tmp_path, "inspect")
    original = {"home_required": pending, "result": "saved-result.json"}
    write(config["state_file"], original)
    q = load_home(ROOT / config["home"])
    q[0] += np.radians(offset)
    proof = {
        "confirmed": True,
        "observed_at": time.time(),
        "sdk_timestamp": 100,
        "stationary_window_s": 0.6,
        "joints_rad": q,
    }
    evidence = reconcile_home(job, config, proof)
    state = read(config["state_file"])
    assert state["home_required"] == (offset > 0.8)
    assert state["result"] == original["result"]
    assert evidence["at_home"] == (offset <= 0.8)
    assert evidence["joint_error_deg"] == pytest.approx(offset)
    assert not (job / "home_return.json").exists()  # checking is not a completed movement


@pytest.mark.parametrize(
    "change",
    [
        {"observed_at": 0},
        {"sdk_timestamp": None},
        {"confirmed": False},
        {"stationary_window_s": 0.1},
        {"joints_rad": [float("nan")] * 7},
    ],
)
def test_stale_or_unconfirmed_home_never_clears_pending(tmp_path, change):
    from calibration.web.worker import reconcile_home
    from home_start import load_home

    job, config = make_job(tmp_path, "inspect")
    write(config["state_file"], {"home_required": True})
    proof = {
        "confirmed": True,
        "observed_at": time.time(),
        "sdk_timestamp": 100,
        "stationary_window_s": 0.6,
        "joints_rad": load_home(ROOT / config["home"]),
    }
    with pytest.raises(ValueError, match="新鲜静止"):
        reconcile_home(job, config, {**proof, **change})
    assert read(config["state_file"])["home_required"] is True
