# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Cup application commands: `inspect` only reads, `cycle` and `home` drive the device, `reset`
forgets a recorded task state without opening it."""

import argparse
import getpass
import json
import logging
import os
from pathlib import Path
import signal
import sys
import time
import traceback
from spacemit_manipulation.workbench import save_new
from .runtime import CupApplication


class PreviewNotice(logging.Handler):
    def emit(self, record):
        missing_launcher = any(
            isinstance(arg, FileNotFoundError) and arg.filename == "gst-launch-1.0"
            for arg in record.args
        )
        detail = "（缺少 GStreamer 工具 gst-launch-1.0）" if missing_launcher else ""
        print(f"视频预览暂不可用{detail}，抓杯流程可以继续。", flush=True)


def with_log(args):
    args.log.parent.mkdir(parents=True, exist_ok=True)
    preview = logging.getLogger("cup_grasp_demo.flow.green_rtsp")
    notice = PreviewNotice(level=logging.WARNING)
    descriptor = os.open(args.log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8", buffering=1) as log:
        # Redirect inherited diagnostics from the device and camera subprocesses as well.
        stderr_fd = sys.stderr.fileno()
        saved = os.dup(stderr_fd)
        try:
            sys.stderr.flush()
            os.dup2(log.fileno(), stderr_fd)
            print(f"\n[{time.strftime('%F %T')}] {args.command}", file=log)
            logging.basicConfig(stream=log, level=logging.WARNING)
            preview.addHandler(notice)
            return execute(args)
        except (OSError, RuntimeError, ValueError) as error:
            traceback.print_exc()
            print(f"操作失败：{error}", flush=True)
            return 1
        finally:
            preview.removeHandler(notice)
            sys.stderr.flush()
            os.dup2(saved, stderr_fd)
            os.close(saved)
            print(f"详细日志：{args.log}", flush=True)


def execute(args):
    operator = args.operator or getpass.getuser()
    interrupted = [False]
    signal.signal(signal.SIGINT, lambda *_args: interrupted.__setitem__(0, True))
    signal.signal(signal.SIGTERM, lambda *_args: interrupted.__setitem__(0, True))
    human = args.log is not None

    def report(value):
        print(
            json.dumps(value, ensure_ascii=False),
            file=sys.stderr if human else sys.stdout,
            flush=True,
        )

    def result_ok(result, operation):
        report(result)
        if result["status"] == "completed":
            return True
        if human:
            print(f"{operation}失败：{result.get('reason', '见详细日志')}", flush=True)
            if result.get("state") == "fault":
                print(
                    "任务已锁定。请检查机械臂、灵巧手和杯子，"
                    "处理后运行 bash scripts/cup_shake.sh reset。",
                    flush=True,
                )
        return False

    def event(value):
        report(value)
        if human and value.get("warning"):
            print(f"提示：{value['warning']}", flush=True)
        if value.get("phase") == "await_grip_confirmation" and operator:
            answer = input("保持安全距离检查持杯状态；确认抓稳输入 CONFIRM，其他输入终止：")
            if answer != "CONFIRM":
                interrupted[0] = True
                return
            output = Path(value["acknowledgement"])
            output.parent.mkdir(parents=True, exist_ok=True)
            save_new(
                output,
                dict(token=value["token"], operator=operator, checked_epoch_s=time.time()),
            )

    if args.command == "reset":  # After the operator inspected the arm, hand and cup.
        record = CupApplication(args.config, allow_motion=False).reset()
        report(dict(status="reset", removed=record) if record else dict(status="nothing recorded"))
        return 0
    started = time.monotonic()
    if human:
        print("正在准备抓杯…" if args.command == "cycle" else "正在返回 HOME…", flush=True)
    app = CupApplication(args.config, allow_motion=args.command != "inspect")
    try:
        app.connect(vision=args.command != "home")
        if args.command == "inspect":
            print(json.dumps(app.client.state()))
            return 0
        if args.command == "home":
            result = app.command("reset_home", on_event=event, is_cancelled=lambda: interrupted[0])
            if not result_ok(result, "返回 HOME"):
                return 1
            if human:
                print("已返回 HOME。" if result.get("at_home") else "动作结束，HOME 位置未确认。")
            return 0
        grip_commanded = False
        for command, label in (
            ("grasp_cup", "抓杯"),
            ("shake_dice", "摇骰子"),
            ("settle_dice", "放杯并返回 HOME"),
        ):
            if human:
                print(f"正在{label}…", flush=True)
            result = app.command(command, on_event=event, is_cancelled=lambda: interrupted[0])
            if not result_ok(result, label):
                return 1
            grip_commanded |= result.get("grip_evidence") == "grip_commanded"
        if human:
            print(f"本轮流程完成，用时 {time.monotonic() - started:.1f} 秒。")
            if grip_commanded:
                print("实际持杯状态未由设备确认。")
        return 0
    finally:
        app.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config")
    parser.add_argument("command", choices=["inspect", "cycle", "home", "reset"])
    parser.add_argument(
        "--operator", help="name recorded with each grip confirmation (default: the login user)"
    )
    parser.add_argument("--log", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    return with_log(args) if args.log is not None else execute(args)


if __name__ == "__main__":
    raise SystemExit(main())
