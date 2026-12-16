# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
"""The booth speaker panel never touches the host audio session in these tests."""

import json
from pathlib import Path
import struct
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from spacemit_dice_arena import booth_audio  # noqa: E402 - source-tree test path


def node(index, serial, name, label, kind="Audio/Sink"):
    return {
        "type": "PipeWire:Interface:Node",
        "id": index,
        "info": {
            "props": {
                "object.serial": serial,
                "node.name": name,
                "node.description": label,
                "media.class": kind,
            }
        },
    }


class BoothAudioTest(unittest.TestCase):
    def setUp(self):
        self.nodes = [
            node(10, 100, "speaker", "展台音箱"),
            node(11, 101, "usb", "USB 音箱"),
            node(12, 102, "mic", "麦克风", "Audio/Source"),
        ]
        self.selected = "speaker"
        self.volume = 30
        self.muted = False
        self.calls = []
        runner = patch.object(booth_audio.subprocess, "run", side_effect=self.run_audio)
        self.runner = runner.start()
        self.addCleanup(runner.stop)
        sleeper = patch.object(booth_audio.time, "sleep")
        sleeper.start()
        self.addCleanup(sleeper.stop)

    def run_audio(self, args, **opts):
        self.assertFalse(opts.get("shell"))
        self.assertTrue(opts["check"])
        self.assertGreater(opts["timeout"], 0)
        self.assertLessEqual(opts["timeout"], 4)
        self.calls.append(args)
        output = b""
        if args == ["pw-dump"]:
            data = [
                *self.nodes,
                {
                    "props": {"metadata.name": "default"},
                    "metadata": [{"key": "default.audio.sink", "value": {"name": self.selected}}],
                },
            ]
            output = json.dumps(data).encode()
        elif args[:2] == ["wpctl", "get-volume"]:
            output = f"Volume: {self.volume / 100:.2f}".encode()
            if self.muted:
                output += b" [MUTED]"
        elif args[:2] == ["wpctl", "set-default"]:
            self.assertEqual(args[2], "11")
            self.selected = "usb"
        elif args[:2] == ["wpctl", "set-volume"]:
            self.assertEqual(args[2], "10")
            self.volume = int(args[3].rstrip("%"))
        elif args[:2] == ["wpctl", "set-mute"]:
            self.assertEqual(args[2:], ["10", "0"])
            self.muted = False
        elif args[0] == "pw-cat":
            self.pcm = opts["input"]
        else:
            self.fail(f"unexpected command: {args}")
        return subprocess.CompletedProcess(args, 0, stdout=output)

    def test_state_is_read_only_and_omits_microphones(self):
        self.assertEqual(
            booth_audio.state(),
            {
                "available": True,
                "selected": 100,
                "volume": 30,
                "muted": False,
                "outputs": [{"id": 100, "label": "展台音箱"}, {"id": 101, "label": "USB 音箱"}],
            },
        )
        self.assertEqual(self.calls, [["pw-dump"], ["wpctl", "get-volume", "10"]])

    def test_missing_default_can_be_selected_but_is_never_guessed(self):
        self.selected = None
        state = booth_audio.state()
        self.assertEqual(len(state["outputs"]), 2)
        self.assertIsNone(state["selected"])
        self.assertIsNone(state["volume"])
        with self.assertRaisesRegex(ValueError, "选择"):
            booth_audio.update({"test": True})
        self.assertEqual(booth_audio.update({"output_id": 101})["selected"], 101)
        self.assertNotIn("pw-cat", [args[0] for args in self.calls])

    def test_reused_node_id_does_not_select_the_wrong_output(self):
        self.nodes[1] = node(11, 777, "new", "替换音箱")
        with self.assertRaisesRegex(ValueError, "重新选择"):
            booth_audio.update({"output_id": 101})
        self.assertEqual(self.calls, [["pw-dump"]])

    def test_wireplumber_dummy_sink_is_not_a_speaker(self):
        self.nodes = [node(60, 301, "auto_null", "虚拟输出")]
        self.selected = "auto_null"
        result = booth_audio.state()
        self.assertFalse(result["available"])
        self.assertEqual(result["outputs"], [])
        self.assertIsNone(result["selected"])
        with self.assertRaisesRegex(ValueError, "选择"):
            booth_audio.update({"test": True})
        self.assertNotIn("pw-cat", [cmd[0] for cmd in self.calls])

    def test_configured_but_unrouted_sink_is_not_ready_for_playback(self):
        graph = [
            *self.nodes,
            {
                "props": {"metadata.name": "default"},
                "metadata": [
                    {"key": "default.configured.audio.sink", "value": {"name": "speaker"}}
                ],
            },
        ]
        self.runner.side_effect = None
        self.runner.return_value = subprocess.CompletedProcess(
            [], 0, stdout=json.dumps(graph).encode()
        )
        self.assertIsNone(booth_audio.state()["selected"])
        with self.assertRaisesRegex(ValueError, "选择"):
            booth_audio.update({"test": True})
        self.assertTrue(all(call.args[0] == ["pw-dump"] for call in self.runner.call_args_list))

    def test_invalid_requests_have_no_side_effects(self):
        for payload in [
            None,
            {},
            [],
            {"output_id": True},
            {"output_id": "11"},
            {"test": 1},
            {"test": False},
            {"test": True, "volume": 20},
            {"volume": -1},
            {"volume": 101},
            {"volume": True},
            {"volume": "30"},
            {"unexpected": "value"},
        ]:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                booth_audio.update(payload)
        self.runner.assert_not_called()

    def test_explicit_positive_volume_unmutes_only_the_selected_output(self):
        self.muted = True
        with self.assertRaisesRegex(ValueError, "静音"):
            booth_audio.update({"test": True})
        self.assertTrue(self.muted)
        result = booth_audio.update({"volume": 46})
        self.assertEqual(result["volume"], 46)
        self.assertFalse(result["muted"])
        self.assertEqual(result["selected"], 100)
        self.assertEqual(booth_audio.update({"volume": 0})["volume"], 0)
        with self.assertRaisesRegex(ValueError, "音量"):
            booth_audio.update({"test": True})

    def test_test_tone_is_short_quiet_and_does_not_change_settings(self):
        self.assertEqual(booth_audio.update({"test": True})["selected"], 100)
        commands = [cmd for cmd in self.calls if cmd[0] == "pw-cat"]
        self.assertEqual(len(commands), 1)
        args = commands[0]
        self.assertIn("--playback", args)
        self.assertIn("--raw", args)
        self.assertEqual(args[args.index("--format") + 1], "s16")
        self.assertEqual(args[args.index("--channels") + 1], "1")
        rate = int(args[args.index("--rate") + 1])
        samples = [s[0] for s in struct.iter_unpack("<h", self.pcm)]
        self.assertTrue(0.1 < len(samples) / rate < 0.5)
        self.assertTrue(200 < max(map(abs, samples)) < 3000)
        self.assertEqual((samples[0], samples[-1]), (0, 0))
        self.assertFalse(any(cmd[1].startswith("set-") for cmd in self.calls if cmd[0] == "wpctl"))

    def test_unavailable_audio_is_nonfatal_and_updates_report_a_readable_error(self):
        for error in [FileNotFoundError(), subprocess.TimeoutExpired("pw-dump", 2)]:
            self.runner.side_effect = error
            self.assertEqual(
                booth_audio.state(),
                {
                    "available": False,
                    "selected": None,
                    "volume": None,
                    "muted": False,
                    "outputs": [],
                },
            )
            with self.assertRaisesRegex(ValueError, "音频"):
                booth_audio.update({"volume": 50})
        self.runner.side_effect = None
        self.runner.return_value = subprocess.CompletedProcess([], 0, stdout=b"not JSON")
        self.assertFalse(booth_audio.state()["available"])
        with self.assertRaisesRegex(ValueError, "音频"):
            booth_audio.update({"test": True})


if __name__ == "__main__":
    unittest.main()
