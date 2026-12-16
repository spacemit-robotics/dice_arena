# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Read and configure the board's default PipeWire capture and playback levels."""

import json
import os
import re
import subprocess
import threading
import time

from core.errors import DiceArenaError, InvalidRequestError


_LOCK = threading.Lock()
_DEFAULT_SINK = "@DEFAULT_AUDIO_SINK@"


def _pipewire(*args):
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    env["LC_ALL"] = "C"
    try:
        return subprocess.run(
            args, env=env, check=True, capture_output=True, text=True, timeout=3
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise DiceArenaError(
            "无法访问 K3 的 PipeWire 音频设置", "AUDIO_INPUT_UNAVAILABLE", 503
        ) from exc


def _sources():
    try:
        graph = json.loads(_pipewire("pw-dump"))
    except json.JSONDecodeError as exc:
        raise DiceArenaError("无法读取 K3 的麦克风列表", "AUDIO_INPUT_UNAVAILABLE", 503) from exc
    sources = {}
    default_name = None
    for item in graph:
        if item["type"] == "PipeWire:Interface:Node":
            props = item.get("info", {}).get("props", {})
            name, serial = props.get("node.name"), props.get("object.serial")
            if props.get("media.class") == "Audio/Source" and name and type(serial) is int:
                # PipeWire can reuse node IDs. The object serial identifies the source
                # across requests even if a device is unplugged while the panel is open.
                sources[serial] = (item["id"], name, props.get("node.description") or name)
        elif item.get("props", {}).get("metadata.name") == "default":
            default_name = next(
                (
                    entry["value"]["name"]
                    for entry in item.get("metadata", [])
                    if entry["key"] == "default.audio.source"
                    and isinstance(entry.get("value"), dict)
                ),
                None,
            )
    selected = next(
        (serial for serial, (_, name, _) in sources.items() if name == default_name), None
    )
    return sources, selected


def _volume(node):
    match = re.search(r"Volume:\s*(\d+(?:\.\d+)?)", _pipewire("wpctl", "get-volume", str(node)))
    if not match:
        raise DiceArenaError("无法读取音量", "AUDIO_VOLUME_UNAVAILABLE", 503)
    return min(100, round(float(match[1]) * 100)), "MUTED" in match.string


def _set_volume(node, volume):
    if type(volume) is not int or not 0 <= volume <= 100:
        raise InvalidRequestError("音量须为 0 到 100 的整数")
    _pipewire("wpctl", "set-volume", str(node), f"{volume}%")
    if volume > 0 and _volume(node)[1]:
        _pipewire("wpctl", "set-mute", str(node), "0")


def _state(sources, selected):
    volume, muted = _volume(sources[selected][0]) if selected is not None else (None, False)
    return {
        "sources": [{"id": serial, "label": label} for serial, (_, _, label) in sources.items()],
        "source_id": selected,
        "volume": volume,
        "muted": muted,
    }


def input_state():
    with _LOCK:
        return _state(*_sources())


def update_input(payload):
    serial = payload.get("source_id")
    if set(payload) not in ({"source_id"}, {"source_id", "volume"}) or type(serial) is not int:
        raise InvalidRequestError("请选择有效的麦克风声源")
    with _LOCK:
        sources, selected = _sources()
        if serial not in sources:
            raise DiceArenaError("麦克风已断开，请重新选择", "AUDIO_INPUT_CHANGED", 409)
        node = str(sources[serial][0])
        if "volume" in payload:
            if selected != serial:
                raise DiceArenaError("默认麦克风已切换，请重新选择", "AUDIO_INPUT_CHANGED", 409)
            _set_volume(node, payload["volume"])
            return _state(sources, selected)

        _pipewire("wpctl", "set-default", node)
        # WirePlumber announces the effective default after updating its policy.
        for _ in range(5):
            sources, selected = _sources()
            if selected == serial:
                return _state(sources, selected)
            time.sleep(0.1)
        raise DiceArenaError("未能切换默认麦克风，请重试", "AUDIO_INPUT_UNAVAILABLE", 503)


def output_state():
    with _LOCK:
        volume, muted = _volume(_DEFAULT_SINK)
        return {"volume": volume, "muted": muted}


def update_output(payload):
    if set(payload) != {"volume"}:
        raise InvalidRequestError("请提供扬声器音量")
    with _LOCK:
        _set_volume(_DEFAULT_SINK, payload["volume"])
        volume, muted = _volume(_DEFAULT_SINK)
        return {"volume": volume, "muted": muted}
