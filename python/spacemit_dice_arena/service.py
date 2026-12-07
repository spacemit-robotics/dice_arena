# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Manage a detached Dice Arena server for the current site."""

import fcntl
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys

STARTUP_PROBE_SECONDS = 0.5


def _process_stamp(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except FileNotFoundError:
        return None
    return fields[19] if fields[0] != "Z" else None


def _read_json(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def _running(record, boot):
    return (
        record.get("boot") == boot
        and record.get("start_ticks") is not None
        and _process_stamp(record["pid"]) == record["start_ticks"]
    )


def _health(record, *, stopping=False):
    host = record["host"]
    address = "127.0.0.1" if host in ("", "0.0.0.0") else host
    connection = HTTPConnection(address, record["port"], timeout=3)
    try:
        connection.request("GET", "/api/health")
        response = connection.getresponse()
        if response.status == 200:
            health = json.load(response)
            if health.get("service_pid") == record["pid"] and health.get("ok") is True:
                return health
    except ConnectionRefusedError:
        return None  # Startup has not opened the game port.
    except (OSError, HTTPException, ValueError):
        pass
    finally:
        connection.close()
    if stopping:
        raise RuntimeError("未能确认游戏处于空闲状态，请查看日志后重试。")
    return None


def _report(args, record, log, running, *, health=None, changed=False):
    if args.json:
        status = {"running": running, "ready": health is not None, "log": str(log)}
        if running:
            status.update({key: record[key] for key in ("pid", "host", "port")})
        if health is not None:
            status.update(
                {key: health.get(key) for key in ("active_round", "tts_ready", "yolo_ready")}
            )
        print(json.dumps(status, ensure_ascii=False))
        return
    if not running:
        print("游戏服务已停止。" if changed else "游戏服务未运行。")
        if args.operation == "status" and log.is_file():
            print(f"日志：{log}")
        return
    if health is not None:
        print("游戏服务已在运行，网页可打开。" if args.operation == "start" else "游戏网页已就绪。")
        round_status = "对局进行中" if health.get("active_round") else "当前无对局"
        speech = "语音就绪" if health.get("tts_ready") else "语音未就绪"
        vision = "骰子识别就绪" if health.get("yolo_ready") else "骰子识别未就绪"
        print(f"{round_status} · {speech} · {vision}")
    elif changed:
        print("正在后台启动游戏。请用 bash dice_arena_service.sh status 查看状态。")
        print("网页长时间未就绪时，请查看下方日志。")
    else:
        print("游戏进程正在运行，网页尚未就绪。")
    print(f"网页端口：{record['port']}")
    print(f"日志：{log}")


def _start(context, args, path, log, boot):
    if not 1 <= args.port <= 65535:
        raise ValueError("后台游戏端口须在 1–65535 之间。")
    command = [
        sys.executable,
        "-u",
        "-m",
        "spacemit_dice_arena.operator",
        "--prefix",
        str(context.prefix),
        "--site",
        str(context.site),
        "run",
        "--host",
        args.host,
        "--port",
        str(args.port),
        "--managed",
    ]
    environment = context.environment()
    settings = _read_json(path.parent / "config.json")
    if settings.get("pipewire_runtime_dir"):
        environment.setdefault("PIPEWIRE_RUNTIME_DIR", settings["pipewire_runtime_dir"])
    libraries = str(context.prefix / context.layout["libdir"])
    if environment.get("LD_LIBRARY_PATH"):
        libraries += os.pathsep + environment["LD_LIBRARY_PATH"]
    environment["LD_LIBRARY_PATH"] = libraries
    with log.open("ab") as output:
        process = subprocess.Popen(
            command,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    record = {
        "pid": process.pid,
        "start_ticks": _process_stamp(process.pid),
        "boot": boot,
        "host": args.host,
        "port": args.port,
    }
    try:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(record))
        temporary.replace(path)
    except OSError:
        process.terminate()
        raise
    try:
        exit_code = process.wait(timeout=STARTUP_PROBE_SECONDS)
    except subprocess.TimeoutExpired:
        _report(args, record, log, True, changed=True)
        return
    path.unlink()
    raise RuntimeError(f"游戏启动失败，退出码 {exit_code}。请查看日志：{log}")


def _stop(record, boot, log):
    try:
        descriptor = os.pidfd_open(record["pid"])
    except ProcessLookupError:
        return
    try:
        if not _running(record, boot):
            return
        # The active-round check must finish before SIGTERM can reach the service.
        health = _health(record, stopping=True)
        if health and health.get("active_round") is not None:
            raise RuntimeError("游戏仍在进行。请在本局结束、机械臂停稳后再停止服务。")
        try:
            signal.pidfd_send_signal(descriptor, signal.SIGTERM)
        except ProcessLookupError:
            return
        poll = select.poll()
        poll.register(descriptor, select.POLLIN)
        if not poll.poll(45_000):
            raise RuntimeError(f"游戏服务仍在清理，请查看 {log}")
    finally:
        os.close(descriptor)


def manage(context, args):
    directory = context.local("dice_arena/service")
    path, log = directory / "process.json", directory / "server.log"
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    if args.operation == "status":
        record = _read_json(path)
        running = _running(record, boot)
        _report(args, record, log, running, health=_health(record) if running else None)
        return
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "control.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        record = _read_json(path)
        running = _running(record, boot)
        if args.operation == "start":
            if running:
                _report(args, record, log, True, health=_health(record))
            else:
                _start(context, args, path, log, boot)
            return
        if running:
            _stop(record, boot, log)
        path.unlink(missing_ok=True)
        _report(args, {}, log, False, changed=running)
