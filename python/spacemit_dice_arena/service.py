# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Manage the booth and the optional standalone game for the current site."""

from contextlib import contextmanager
import fcntl
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import select
import signal
import socket
import struct
import subprocess
import sys
import time
from .address import web_urls

STARTUP_PROBE_SECONDS = 0.5


def booth_address(directory):
    # Linux abstract sockets leave no stale file. Use the site's identity even for long
    # paths or symlinked sites. This channel is separate from the public HTTP listener.
    info = directory.stat()
    return f"\0dice-arena-booth-{os.geteuid()}-{info.st_dev}-{info.st_ino}"


def booth_peer(connection):
    credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    pid, uid, _ = struct.unpack("iII", credentials)
    if uid != os.geteuid() or pid <= 0:
        raise PermissionError("请使用启动工作台的账户执行关闭命令。")
    return pid


@contextmanager
def _booth_channel(directory):
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as client:
        client.settimeout(5)
        try:
            client.connect(booth_address(directory))
        except (FileNotFoundError, ConnectionRefusedError):
            yield None
            return
        yield client


def stop_booth(context, *, as_json=False):
    """Ask the booth to stop itself. Never signal a process found by port or PID file."""
    directory = context.local("dice_arena/service")
    with _booth_channel(directory) as client:
        if client is None:
            try:
                with (directory / "control.lock").open("rb") as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except FileNotFoundError:
                pass
            except BlockingIOError as exc:
                raise RuntimeError(
                    "服务正在切换或工作台版本过旧。请稍后重试，旧版请在空闲后用 Ctrl+C 关闭。"
                ) from exc
            _report_booth(directory, None, as_json)
            return
        descriptor = os.pidfd_open(booth_peer(client))
        try:
            client.sendall(b"stop")
            reply = client.recv(1024)
            if reply != b"ok":
                raise RuntimeError(reply.decode() or "工作台未确认关闭，请检查服务状态。")
            poll = select.poll()
            poll.register(descriptor, select.POLLIN)
            if not poll.poll(20_000):
                raise RuntimeError("工作台仍在清理资源，请稍后检查。")
        finally:
            os.close(descriptor)
    _report_booth(directory, None, as_json, changed=True)


def _booth_status(directory):
    # A web shutdown can close the listener while a status request is queued.
    # Reconnect once to distinguish a completed exit from a live but broken service.
    try:
        return _query_booth(directory)
    except (BrokenPipeError, ConnectionResetError):
        return _query_booth(directory)


def _query_booth(directory):
    # Only the site owner can query this socket. A reply means that the HTTP server
    # has bound its actual port and entered its request loop.
    with _booth_channel(directory) as client:
        if client is None:
            return None
        pid = booth_peer(client)
        client.sendall(b"status")
        reply = client.recv(1024)
        if not reply:
            raise RuntimeError("工作台运行的是旧版本。请在空闲时执行 stop，再执行 start。")
        host, port = json.loads(reply)
        return {"pid": pid, "host": host, "port": port}


def _report_booth(directory, info, as_json, *, changed=False):
    urls = web_urls(info["host"], info["port"]) if info else []
    log = directory / "booth.log"
    if as_json:
        status = dict(running=bool(info), ready=bool(info), urls=urls, log=str(log))
        if info:
            status.update(pid=info["pid"], port=info["port"])
        print(json.dumps(status, ensure_ascii=False))
    elif info:
        print("工作台已在后台启动。" if changed else "工作台已在运行。")
        if urls:
            for url in urls:
                print(f"访问地址：{url}")
        else:
            print(f"端口 {info['port']} 暂无可用的局域网地址，请检查网络和监听设置。")
    else:
        print("工作台已关闭。" if changed else "当前现场未运行工作台。")


def _start_booth(context, args, directory):
    log = directory / "booth.log"
    process = _launch(context, args, log, "booth")
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"工作台启动失败，请检查端口 {args.port} 和日志 {log}")
        info = _booth_status(directory)
        if info:
            return _report_booth(directory, info, args.json, changed=info["pid"] == process.pid)
        time.sleep(0.1)
    raise RuntimeError(f"工作台启动超时，请用 status 核对状态并查看日志 {log}")


def manage_booth(context, args):
    directory = context.local("dice_arena/service")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    # The child owns control.lock for its lifetime. Guard the gap before it takes
    # that lock so a concurrent stop cannot report success while start is launching.
    with (directory / "booth-launch.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("工作台正在启动或关闭，请稍后再试。") from exc
        if args.operation == "stop":
            return stop_booth(context, as_json=args.json)
        info = _booth_status(directory)
        if info is None and args.operation == "start":
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            if _running(_read_json(directory / "process.json"), boot):
                raise RuntimeError("独立游戏正在运行，请在空闲后先执行 stop --game-only。")
            return _start_booth(context, args, directory)
        return _report_booth(directory, info, args.json)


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
        print("游戏启动中。用 bash scripts/dice_arena_service.sh status --game-only 查看状态。")
        print("网页长时间未就绪时，请查看下方日志。")
    else:
        print("游戏进程正在运行，网页尚未就绪。")
    print(f"网页端口：{record['port']}")
    print(f"日志：{log}")


def _launch(context, args, log, operation):
    if not 1 <= args.port <= 65535:
        raise ValueError("后台服务端口须在 1–65535 之间。")
    command = [
        sys.executable,
        "-u",
        "-m",
        "spacemit_dice_arena.operator",
        "--prefix",
        str(context.prefix),
        "--site",
        str(context.site),
        operation,
        "--host",
        args.host,
        "--port",
        str(args.port),
    ]
    if operation == "run":
        command.append("--managed")
    environment = context.environment()
    settings = _read_json(log.parent / "config.json")
    if settings.get("pipewire_runtime_dir"):
        environment.setdefault("PIPEWIRE_RUNTIME_DIR", settings["pipewire_runtime_dir"])
    libraries = str(context.prefix / context.layout["libdir"])
    if environment.get("LD_LIBRARY_PATH"):
        libraries += os.pathsep + environment["LD_LIBRARY_PATH"]
    environment["LD_LIBRARY_PATH"] = libraries
    with log.open("ab") as output:
        return subprocess.Popen(
            command,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )


def _start(context, args, path, log, boot):
    process = _launch(context, args, log, "run")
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
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("展台正在运行或服务正在切换，请稍后再试。") from exc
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
