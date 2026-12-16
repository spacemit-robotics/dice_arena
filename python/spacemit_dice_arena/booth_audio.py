# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Board speakers for the booth, independent of the game and its speech engine."""

import json
import math
import os
import re
import struct
import subprocess
import threading
import time


_LOCK = threading.Lock()


def _run(*args, pcm=None):
    env = dict(os.environ, LC_ALL="C")
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    try:
        result = subprocess.run(
            list(args), env=env, input=pcm, capture_output=True, timeout=3, check=True
        )
    except (OSError, subprocess.SubprocessError) as exc:
        if pcm is not None:
            raise ValueError("试音失败，请检查音箱连接并重新选择输出。") from exc
        raise ValueError("无法访问板端音频服务，请检查音箱和 PipeWire。") from exc
    return result.stdout.decode("utf-8", errors="replace")


def _outputs():
    try:
        graph = json.loads(_run("pw-dump"))
    except json.JSONDecodeError as exc:
        raise ValueError("无法读取板端音频设备列表。") from exc
    if not isinstance(graph, list):
        raise ValueError("板端音频设备列表无效。")
    outputs, default = {}, None
    for item in graph:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "PipeWire:Interface:Node":
            info = item.get("info")
            props = info.get("props") if isinstance(info, dict) else None
            if not isinstance(props, dict) or props.get("media.class") != "Audio/Sink":
                continue
            serial, name, node = props.get("object.serial"), props.get("node.name"), item.get("id")
            # PipeWire creates a silent stand-in while no playback device is routed.
            if name == "auto_null":
                continue
            # wpctl takes the current graph ID. Expose the object serial to
            # clients so an unplugged speaker's reused ID cannot select a new one.
            if type(serial) is int and type(node) is int and isinstance(name, str) and name:
                outputs[serial] = (node, name, str(props.get("node.description") or name))
        elif (
            isinstance(item.get("props"), dict) and item["props"].get("metadata.name") == "default"
        ):
            metadata = item.get("metadata")
            if not isinstance(metadata, list):
                continue
            for entry in metadata:
                if isinstance(entry, dict) and entry.get("key") == "default.audio.sink":
                    value = entry.get("value")
                    if isinstance(value, dict):
                        default = value.get("name")
    selected = next((key for key, (_, name, _) in outputs.items() if name == default), None)
    return outputs, selected


def _volume(node):
    result = _run("wpctl", "get-volume", str(node))
    match = re.search(r"Volume:\s*(\d+(?:\.\d+)?)", result)
    if not match:
        raise ValueError("无法读取音箱音量。")
    return round(min(1, float(match[1])) * 100), "MUTED" in result


def _state(outputs, selected):
    volume, muted = _volume(outputs[selected][0]) if selected is not None else (None, False)
    return {
        "available": bool(outputs),
        "outputs": [{"id": key, "label": label} for key, (_, _, label) in outputs.items()],
        "selected": selected,
        "volume": volume,
        "muted": muted,
    }


def state():
    """Read the effective default without selecting or playing anything."""
    with _LOCK:
        try:
            return _state(*_outputs())
        except ValueError:
            return _state({}, None)


def _test_tone():
    # 250 ms, 6% peak amplitude, 15 ms fades to avoid a click.
    rate = 24000
    count, fade = rate // 4, int(rate * 0.015)
    pcm = bytearray(count * 2)
    for i in range(count):
        gain = min(i, count - 1 - i, fade) / fade
        sample = round(1966 * gain * math.sin(math.tau * 660 * i / rate))
        struct.pack_into("<h", pcm, 2 * i, sample)
    _run(
        "pw-cat",
        "--playback",
        "--raw",
        "--rate",
        str(rate),
        "--channels",
        "1",
        "--format",
        "s16",
        "-",
        pcm=bytes(pcm),
    )


def update(payload):
    if not isinstance(payload, dict) or len(payload) != 1:
        raise ValueError("请一次设置一项音频选项。")
    key, value = next(iter(payload.items()))
    if key == "output_id":
        if type(value) is not int:
            raise ValueError("请选择有效的音箱。")
    elif key == "volume":
        if type(value) is not int or not 0 <= value <= 100:
            raise ValueError("音量须为 0 到 100 的整数。")
    elif key != "test" or value is not True:
        raise ValueError("无效的音频设置。")

    with _LOCK:
        outputs, selected = _outputs()
        if key == "output_id":
            if value not in outputs:
                raise ValueError("音箱已断开，请重新选择。")
            if selected == value:
                return _state(outputs, selected)
            _run("wpctl", "set-default", str(outputs[value][0]))
            # WirePlumber publishes its effective route asynchronously.
            for _ in range(6):
                outputs, selected = _outputs()
                if selected == value:
                    return _state(outputs, selected)
                time.sleep(0.1)
            raise ValueError("未能切换到所选音箱，请重新选择。")
        if selected is None:
            raise ValueError("请先连接并选择音箱。")
        node = str(outputs[selected][0])
        if key == "volume":
            _run("wpctl", "set-volume", node, f"{value}%")
            if value > 0 and _volume(node)[1]:
                _run("wpctl", "set-mute", node, "0")
        else:
            volume, muted = _volume(node)
            if muted or not volume:
                raise ValueError("当前音箱静音或音量为零，请先调高音量。")
            _test_tone()
        return _state(*_outputs())
