# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Dice Arena game commands. The game, its models and the video server are installed with the
SDK."""

import argparse
import getpass
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
from urllib.parse import quote
from urllib.request import urlopen
from spacemit_manipulation.operator_support import Context, argument_parser, run
from spacemit_dice_arena.service import manage, manage_booth, stop_booth

VIDEO_PORTS = (8554, 8889)  # RTSP from the dice recognition, WebRTC to the browser (mediamtx.yml).
COMPONENT_ACTIONS = (
    "list",
    "health",
    "start",
    "stop",
    "selected",
    "start-selected",
    "stop-selected",
    "referenced",
)


def port_in_use(port):
    with socket.socket() as probe:
        probe.settimeout(0.2)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def tts_port(game):
    """The local MOSS-TTS daemon's port, from its component configuration."""
    config = json.loads(
        (game / "backend/components/tts_moss_nano/config.json").read_text(encoding="utf-8")
    )
    return int(config.get("runtime", {}).get("port", 18082))


def own_tts_daemon(runtime, game, port):
    """The TTS daemon a previous serve left running; the next serve reuses it."""
    try:
        pid = int((runtime / f"moss-tts-{port}.pid").read_text().strip())
        return str(game) in Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace")
    except (OSError, ValueError):
        return False


def game_environment(context, runtime, config):
    """The environment of the game and its components: runtime files (TTS daemon pid and log) and
    the operator's game configuration stay in the site, out of the installation."""
    environment = context.environment()
    environment.update(
        SPACEMIT_CUP_APPLICATION=str(context.local("cup_application.json")),
        DICE_RUNTIME_DIR=str(runtime),
    )
    if config.is_file():  # Otherwise the components read the installed default.
        environment["DICE_ARENA_CONFIG"] = str(config)
    return environment


def component(context, args):
    """The component tool on the site configuration, as serve runs the components."""
    game = context.data("dice_arena") / "game"
    runtime = context.local("dice_arena")
    runtime.mkdir(parents=True, exist_ok=True)
    arguments = [args.action, *([args.provider] if args.provider else []), "--game", args.game]
    return subprocess.run(
        [sys.executable, str(game / "backend/componentctl.py"), *arguments],
        cwd=game,
        env=game_environment(context, runtime, runtime / "config.json"),
        check=False,
    ).returncode


def serve(context, args):
    if args.managed and os.getsid(0) != os.getpid():
        raise RuntimeError(
            "start the detached game with `bash scripts/dice_arena_service.sh start --game-only`"
        )
    game = context.data("dice_arena") / "game"
    application = context.local("cup_application.json")
    if not application.is_file():
        raise FileNotFoundError(
            f"{application} not found; generate it with `bash scripts/cup_shake.sh configure`"
        )
    if not (game / "vision/yolov8_objdetect/bin/yolov8_camera").is_file():
        raise FileNotFoundError(
            "dice recognition (yolov8_camera) is not built; build dice_arena with mm on the K3"
        )
    if not (context.data("dice_arena") / "mediamtx/mediamtx").is_file():
        raise FileNotFoundError(
            "MediaMTX runtime resource is missing; prepare the files in runtime_assets.json"
        )
    runtime = context.local("dice_arena")
    runtime.mkdir(parents=True, exist_ok=True)
    busy = [port for port in (*VIDEO_PORTS, args.port) if port_in_use(port)]
    if busy:
        raise RuntimeError(f"ports {busy} are in use: stop the other game or video service first")
    speech = tts_port(game)
    if port_in_use(speech) and not own_tts_daemon(runtime, game, speech):
        raise RuntimeError(
            f"port {speech} is held by another MOSS-TTS daemon (another installation); stop it "
            "first"
        )
    # The operator's game configuration lives in the site, created from the installed default once,
    # so reinstalling keeps it (the game reloads it on change).
    config = runtime / "config.json"
    if not config.exists():
        shutil.copyfile(game / "backend/config.json", config)
    print(f"game configuration: {config}", flush=True)
    environment = game_environment(context, runtime, config)
    mediamtx = context.data("dice_arena") / "mediamtx"
    control = [sys.executable, str(game / "backend/componentctl.py"), "--game", "dice"]
    if args.managed:
        # Before the backend exists, interrupt the detached session like a terminal Ctrl+C.
        signal.signal(signal.SIGTERM, lambda *_: os.killpg(os.getpgrp(), signal.SIGINT))
    video = None
    providers = []
    try:
        with (runtime / "mediamtx.log").open("ab") as log:
            video = subprocess.Popen(
                [str(mediamtx / "mediamtx"), str(mediamtx / "mediamtx.yml")],
                cwd=runtime,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        # The voice before the game: every TTS provider the game references is started (the local
        # MOSS-TTS daemon loads its models, then stays running for the next serve); remote-only
        # ones have nothing to start. One that fails leaves a warning.
        referenced = subprocess.run(
            control + ["referenced", "tts"],
            cwd=game,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        providers = referenced.stdout.split()
        for provider in providers:
            if subprocess.run(
                control + ["start", provider], cwd=game, env=environment, check=False
            ).returncode:
                print(
                    f"warning: TTS provider {provider} is unavailable", file=sys.stderr, flush=True
                )
        server = subprocess.Popen(
            [
                sys.executable,
                str(game / "backend/server.py"),
                "--host",
                args.host,
                "--port",
                str(args.port),
            ],
            cwd=game,
            env=environment,
        )
        # Ctrl+C reaches the game server directly (same process group); a stop request is forwarded.
        signal.signal(signal.SIGTERM, lambda *_: server.send_signal(signal.SIGTERM))
        while True:
            try:
                return server.wait()
            except KeyboardInterrupt:
                continue
    finally:
        if video is not None:
            video.terminate()
            try:
                video.wait(timeout=5)
            except subprocess.TimeoutExpired:
                video.kill()
                video.wait()
        if args.managed and "tts_moss_nano" in providers:
            subprocess.run(
                control + ["stop", "tts_moss_nano"], cwd=game, env=environment, check=False
            )


def main():
    parser = argument_parser(__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    foreground = commands.add_parser("run", help="run the game in the foreground")
    foreground.add_argument("--managed", action="store_true", help=argparse.SUPPRESS)
    background = commands.add_parser("start", help="后台启动工作台并显示访问网址")
    stop = commands.add_parser("stop", help="关闭空闲工作台")
    status = commands.add_parser("status", help="查看工作台状态和访问网址")
    portal = commands.add_parser("booth", help="前台运行工作台，统一设备检查、归位、标定和游戏")
    commands.add_parser("booth-stop", help="关闭当前现场的空闲工作台，接待中请先从网页停止接待")
    for command in (foreground, background, portal):
        command.add_argument("--host", default="0.0.0.0", help="listen address (default: all)")
        command.add_argument("--port", type=int, default=8080)
    for command in (background, stop, status):
        command.add_argument("--json", action="store_true", help="输出 JSON 状态")
        command.add_argument("--game-only", action="store_true", help="仅管理独立游戏服务")
    for name in ("health", "events"):
        command = commands.add_parser(name)
        command.add_argument("--url", default="http://127.0.0.1:8080")
        if name == "events":
            command.add_argument("round_id")
    ack = commands.add_parser(
        "ack-grip", help="publish only the current operation human grip declaration"
    )
    ack.add_argument("token")
    ack.add_argument("output")
    ack.add_argument(
        "--operator",
        default=getpass.getuser(),
        help="name recorded with the grip confirmation (default: the login user)",
    )
    commands.add_parser(
        "check", help="exercise the game's robot provider with the Mock cup application"
    )
    component_command = commands.add_parser(
        "component", help="list, check, start or stop the game components with the site settings"
    )
    component_command.add_argument("action", choices=COMPONENT_ACTIONS)
    component_command.add_argument(
        "provider", nargs="?", help="component id, or slot for *selected"
    )
    component_command.add_argument("--game", default="dice")
    args = parser.parse_args()
    context = Context(args)
    if args.operation in ("start", "stop", "status"):
        return manage(context, args) if args.game_only else manage_booth(context, args)
    if args.operation == "booth-stop":
        return stop_booth(context)
    if args.operation == "booth":
        root = context.data("dice_arena")
        sys.path.insert(0, str(root))
        os.environ.update(
            MANIPULATION_SITE=str(context.site),
            MANIPULATION_PREFIX=str(context.prefix),
            PYTHONNOUSERSITE="1",
            OPENBLAS_NUM_THREADS="1",
        )
        os.environ["PYTHONPATH"] = os.pathsep.join([str(root), context.environment()["PYTHONPATH"]])
        from spacemit_dice_arena import booth

        return booth.run(context, args)
    if args.operation == "run":
        return serve(context, args)
    if args.operation == "component":
        return component(context, args)
    if args.operation in ("health", "events"):
        suffix = (
            "/api/health"
            if args.operation == "health"
            else ("/api/game/rounds/" + quote(args.round_id, safe="") + "/stream")
        )
        with urlopen(args.url.rstrip("/") + suffix, timeout=30) as response:
            if args.operation == "health":
                print(json.dumps(json.load(response), ensure_ascii=False, indent=2))
            else:
                for line in response:
                    print(line.decode("utf-8"), end="", flush=True)
    elif args.operation == "ack-grip":
        context.module(
            "spacemit_manipulation.workbench",
            "ack-grip",
            args.token,
            args.output,
            "--operator",
            args.operator,
        )
    else:
        context.script(
            context.data("dice_arena") / "tests/check_game.py",
            context.data("dice_arena") / "game",
            context.data("dice_arena") / "config/mock.json",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(run(main))
