# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Exercise the installed game's registry and robot provider with the Mock cup application; no
hardware."""

import argparse
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event
from check_runtime import check as check_runtime


def check_round_preparation(manifest):
    from core.state_machine import GameRound

    first_check = Event()
    finish_check = Event()
    grasp_started = Event()
    finish_grasp = Event()
    commands = []

    def robot(action, *_args):
        commands.append(action["command"])
        if action["command"] == "grasp_cup":
            grasp_started.set()
            assert finish_grasp.wait(3)
        elif action["command"] == "prepare_round" and not first_check.is_set():
            first_check.set()
            assert finish_check.wait(3)
            return dict(status="failed", reason="incomplete live joint limits")
        return dict(status="completed")

    round_ = GameRound(game_id="dice", manifest=manifest, robot_fn=robot)
    try:
        round_.start()
        round_.submit_intent("confirm")
        round_.submit_intent("start_shake")
        assert first_check.wait(3)
        assert round_.snapshot()["state"] == "arm_check" and not grasp_started.is_set()
        finish_check.set()
        with round_.condition:
            assert round_.condition.wait_for(lambda: round_.state == "arm_check_failed", timeout=3)
        assert commands == ["prepare_round"]
        round_.submit_intent("retry")
        assert grasp_started.wait(3)
        assert commands == ["prepare_round", "prepare_round", "grasp_cup"]
        assert round_.snapshot()["state"] == "game_start"
        assert "on_expire" not in manifest["state_machine"]["states"]["game_start"]
        finish_grasp.set()
        with round_.condition:
            assert round_.condition.wait_for(lambda: round_.state == "shake_countdown", timeout=3)
    finally:
        finish_check.set()
        finish_grasp.set()
        round_.cancel()


def check_locked_round(manifest):
    from core.board_input import resolve_intent
    from core.state_machine import GameRound, IntentRejectedError

    for failure in ("prepare_round", "grasp_cup"):
        commands = []
        checks = []
        retried = Event()

        def robot(action, *_args):
            command = action["command"]
            commands.append(command)
            if command == "recover_round":
                checks.append(command)
                if len(checks) == 1:
                    return dict(status="failed", state="fault", reason="arm moving")
            if command == failure and not checks:
                return dict(status="failed", state="fault", reason="operator required")
            if command == "grasp_cup" and checks:
                retried.set()
            return dict(status="completed")

        round_ = GameRound(game_id="dice", manifest=manifest, robot_fn=robot)
        try:
            round_.start()
            round_.submit_intent("confirm")
            round_.submit_intent("start_shake")
            with round_.condition:
                assert round_.condition.wait_for(lambda: round_.state == "arm_locked", timeout=3)
            assert resolve_intent("dice", "arm_locked", "down") is None
            try:
                round_.submit_intent("retry")
            except IntentRejectedError:
                pass
            else:
                raise AssertionError("locked task allowed a retry")
            expected = ["prepare_round"]
            if failure == "grasp_cup":
                expected.append("grasp_cup")
            assert commands == expected, commands
            round_.submit_intent("confirm_empty")
            with round_.condition:
                assert round_.condition.wait_for(lambda: round_.state == "arm_locked", timeout=3)
            assert commands == expected + ["recover_round"]
            if failure == "prepare_round":
                round_.submit_intent(resolve_intent("dice", "arm_locked", "back"))
                assert round_.status == "exited" and not retried.is_set()
            else:
                round_.submit_intent("confirm_empty")
                with round_.condition:
                    assert round_.condition.wait_for(lambda: round_.state == "ready", timeout=3)
                assert commands == expected + ["recover_round", "recover_round"]
                round_.submit_intent("start_shake")
                assert retried.wait(3)
                assert commands == expected + [
                    "recover_round",
                    "recover_round",
                    "prepare_round",
                    "grasp_cup",
                ]
        finally:
            round_.cancel()


def check_round_failures(manifest):
    from core.board_input import resolve_intent
    from core.state_machine import GameRound

    def wait_for(name):
        with round_.condition:
            assert round_.condition.wait_for(lambda: round_.state == name, timeout=3), (
                name,
                round_.state,
                commands,
            )

    for failure in (dict(status="failed"), dict(status="completed", at_home=False)):
        commands = []

        def robot(action, *_args):
            commands.append(action["command"])
            return failure if len(commands) == 1 else dict(status="completed", at_home=True)

        machine = dict(manifest["state_machine"], initial="rehome")
        round_ = GameRound(
            game_id="dice", manifest=dict(manifest, state_machine=machine), robot_fn=robot
        )
        try:
            round_.start()
            wait_for("rehome_failed")
            assert commands == ["ensure_home"]
            round_.submit_intent(resolve_intent("dice", "rehome_failed", "down"))
            wait_for("ready")
            assert commands == ["ensure_home", "ensure_home"]
        finally:
            round_.cancel()

    states = manifest["state_machine"]["states"]
    for name in ("analysis_failed", "arm_failed"):
        assert all(action["action"] != "robot" for action in states[name]["on_enter"])
    commands = []
    machine = dict(manifest["state_machine"], initial="analysis")
    round_ = GameRound(
        game_id="dice",
        manifest=dict(manifest, state_machine=machine),
        robot_fn=robot,
        adjudicate_fn=lambda *_args: dict(diagnosed=True),
    )
    try:
        round_.start()
        wait_for("analysis_failed")
        round_.submit_intent("retry")
        wait_for("analysis_failed")
        round_.submit_intent("new_round")
        wait_for("ready")
        assert not commands
    finally:
        round_.cancel()


def check_dice_results(manifest):
    """Use simulated detector boxes and the installed game's grouping and scoring rules."""
    from components.vision_yolov8_objdetect.provider import (
        _has_incomplete_expected_counts,
        normalize_observation,
    )
    from components.vision_yolov8_objdetect.rules import (
        diagnose_detection_failure,
        evaluate_rule,
        finalize_outcome,
        project_result,
    )
    from games.dice.result import project_participant_result

    profile = manifest["vision_profile"]
    count = profile["vision"]["expected_count"]
    assert count == 3
    rule = {**profile["rule"], "expected_count": count}

    def observe(left, right):
        boxes = [
            {"class_id": face - 1, "bbox": [x, 10, x + 8, 18]}
            for offset, faces in ((10, left), (110, right))
            for x, face in zip(range(offset, offset + 100, 15), faces)
        ]
        return normalize_observation(profile, {"width": 200, "detections": boxes})

    for left, right in ((2, 3), (3, 4), (2, 4), (5, 5)):
        observation = observe([1] * left, [6] * right)
        assert _has_incomplete_expected_counts(profile, [observation])
        diagnosis = diagnose_detection_failure(profile, observation)
        assert diagnosis["reason_code"] == "INCOMPLETE_OBJECTS" and diagnosis["retry"]

    results = []
    for left, right, expected in (
        ([6, 6, 6], [1, 1, 1], "PLAYER"),
        ([1, 2, 3], [4, 5, 6], "AGENT"),
        ([1, 3, 5], [2, 3, 4], "TIE"),
    ):
        observation = observe(left, right)
        assert not _has_incomplete_expected_counts(profile, [observation])
        decision = finalize_outcome(yolo_outcome=evaluate_rule(rule, [observation]))
        result = project_participant_result(
            project_result(profile, decision, observation), manifest["participants"]
        )
        assert result["winner_role"] == expected
        assert (result["player_score"], result["agent_score"]) == (sum(left), sum(right))
        results.append(result)
    return results


def check_repeated_rounds(manifest, provider, count, results):
    """One live game session, real Mock commands, fixture results and a short countdown."""
    from core.state_machine import GameRound

    if provider.app.client.metadata["driver"] != "mock_device":
        raise RuntimeError("repeat test requires the Mock device")
    manifest = copy.deepcopy(manifest)
    states = manifest["state_machine"]["states"]
    states["shake_countdown"].update(duration=0.03, tick_seconds=0.01)
    commands = []
    feedback_done = Event()

    def robot(action, on_event, is_cancelled, _log):
        command = action["command"]
        commands.append(command)
        kwargs = dict(
            on_event=on_event,
            is_cancelled=is_cancelled,
            timeout_seconds=action.get("timeout_seconds"),
        )
        if command == "feedback":
            return provider.feedback(action["kind"], **kwargs)
        return getattr(provider, command)(**kwargs)

    def observe(event):
        if event.get("route") == "robot.feedback.completed":
            feedback_done.set()

    def adjudicate(*_args):
        return dict(result)

    round_ = GameRound(
        game_id="dice",
        manifest=manifest,
        robot_fn=robot,
        adjudicate_fn=adjudicate,
        event_sink=observe,
    )
    try:
        round_.start()
        round_.submit_intent("confirm")
        for index in range(count):
            commands.clear()
            feedback_done.clear()
            result = results[index % len(results)]
            round_.submit_intent("start_shake")
            assert feedback_done.wait(30), (index, round_.snapshot())
            round_.submit_intent("new_round")
            with round_.condition:
                assert round_.condition.wait_for(lambda: round_.state == "ready", timeout=10), (
                    index,
                    round_.snapshot(),
                )
            assert commands == [
                "prepare_round",
                "grasp_cup",
                "shake_dice",
                "settle_dice",
                "feedback",
                "ensure_home",
            ], (index, commands)
            assert provider.app.at_home() and provider.app.policy.state == "ready"
    finally:
        round_.cancel()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game")
    parser.add_argument("application_config")
    parser.add_argument("--rounds", type=int, default=0, help="Additional consecutive Mock rounds")
    args = parser.parse_args()
    application = json.loads(Path(args.application_config).read_text())
    if application["planner"]["type"] != "fixture" or args.rounds < 0:
        parser.error("use a Mock fixture configuration and a non-negative round count")
    game = Path(args.game).resolve()
    check_runtime(game)
    os.environ["SPACEMIT_CUP_APPLICATION"] = str(Path(args.application_config).resolve())
    sys.path.insert(0, str(game / "backend"))
    from core.arena_config import with_global_defaults
    from core.components import build_registry
    from core.robot import RobotProvider
    from core.state_schema import StateMachineError, validate_state_machine

    config = json.loads((game / "backend/config.json").read_text())
    assert config["providers"]["robot_arm"] == "robot_arm_spacemit"
    assert "robot_home_patrol" not in config and "asr" not in config["providers"]
    assert (
        not (game / "backend/components/robot_arm_nero").exists()
        and not (game / "backend/games/rps").exists()
    )
    # The game service starts the voice providers referenced by the game.
    referenced = subprocess.run(
        [
            sys.executable,
            str(game / "backend/componentctl.py"),
            "--game",
            "dice",
            "referenced",
            "tts",
        ],
        cwd=game,
        capture_output=True,
        text=True,
        check=True,
    )
    assert referenced.stdout.split()[0] == "tts_moss_nano", referenced.stdout
    # The manifest validator refuses what the game would not run as written: a robot timeout the
    # provider rejects, and transition actions other than plain speech.
    manifest = json.loads((game / "backend/games/dice/manifest.json").read_text())
    results = check_dice_results(with_global_defaults(manifest, config))
    machine = manifest["state_machine"]
    validate_state_machine(machine, "dice")
    check_round_preparation(manifest)
    check_locked_round(manifest)
    check_round_failures(manifest)
    for state, field, value in (
        ("game_start", "on_enter", dict(action="robot", command="grasp_cup", timeout_seconds=181)),
        ("rules", "repeat", dict(action="robot", command="reset_home")),
        ("rules", "repeat", {"action": "speech", "text": "规则", "await": True}),
    ):
        changed = copy.deepcopy(machine)
        if field == "on_enter":
            changed["states"][state]["on_enter"][0] = value
        else:
            changed["states"][state]["on_intent"][field]["actions"] = [value]
        try:
            validate_state_machine(changed, "dice")
        except StateMachineError:
            continue
        raise AssertionError(f"invalid state machine accepted: {value}")
    registry = build_registry(log=False)
    provider = registry.require("robot_arm_spacemit", expected_type="robot")
    assert isinstance(provider, RobotProvider)
    assert provider.home_on_boot is False
    assert provider.app.client is None
    events = []
    kwargs = dict(on_event=events.append, is_cancelled=lambda: False)
    try:
        provider.ensure_started()  # Game entry: connects in the background, without motion.
        assert provider._lock.acquire(timeout=30)
        provider._lock.release()
        assert provider.app.client is not None and not events
        if args.rounds:
            check_repeated_rounds(manifest, provider, args.rounds, results)
        assert provider.prepare_round(**kwargs)["status"] == "completed"
        assert provider.reset_home(**kwargs)["at_home"]
        for name in ("grasp_cup", "shake_dice", "settle_dice"):
            result = getattr(provider, name)(**kwargs)
            assert result["status"] == "completed", result
        assert provider.feedback("win", **kwargs)["status"] == "completed"
        assert provider.ensure_home(**kwargs)["at_home"]
        provider.app.policy.step("failure", 2)
        assert provider.grasp_cup(**kwargs)["status"] == "failed"
        assert provider.app.policy.state == "fault"
        before = len(events)
        assert provider.recover_round(**kwargs)["status"] == "completed"
        assert provider.app.policy.state == "needs_home" and len(events) == before
        for name in ("grasp_cup", "shake_dice", "settle_dice"):
            result = getattr(provider, name)(**kwargs)
            assert result["status"] == "completed", result
    finally:
        provider.shutdown()
    print(
        json.dumps(
            dict(
                provider_contract="passed",
                mock_cycle="passed",
                dice_count_and_scoring="passed",
                repeated_mock_rounds=args.rounds,
                round_preparation="passed",
                fault_latch="passed",
                web_recovery="passed",
                events=len(events),
            )
        )
    )


if __name__ == "__main__":
    main()
