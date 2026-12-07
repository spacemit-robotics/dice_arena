# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Check the game service's lifecycle decisions without launching hardware."""

from contextlib import ExitStack
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from spacemit_dice_arena import service  # noqa: E402 - source-tree test path


class ServiceTests(unittest.TestCase):
    def test_active_round_prevents_shutdown_signal(self):
        record = {"pid": 123}
        for active in (None, {"id": "round"}):
            with self.subTest(active=active), ExitStack() as patches:
                events = []
                patches.enter_context(patch.object(service.os, "pidfd_open", return_value=5))
                patches.enter_context(patch.object(service.os, "close"))
                patches.enter_context(patch.object(service, "_running", return_value=True))

                def health(*_args, **_kwargs):
                    events.append("health")
                    return {"active_round": active}

                patches.enter_context(patch.object(service, "_health", side_effect=health))
                patches.enter_context(
                    patch.object(
                        service.signal,
                        "pidfd_send_signal",
                        side_effect=lambda *_: events.append("term"),
                    )
                )
                poll = Mock()
                poll.poll.return_value = [(5, 1)]
                patches.enter_context(patch.object(service.select, "poll", return_value=poll))
                if active:
                    with self.assertRaisesRegex(RuntimeError, "游戏仍在进行"):
                        service._stop(record, "boot", Path("game.log"))
                    self.assertEqual(events, ["health"])
                else:
                    service._stop(record, "boot", Path("game.log"))
                    self.assertEqual(events, ["health", "term"])

    def test_early_exit_reports_failure_and_log(self):
        with TemporaryDirectory() as temporary, ExitStack() as patches:
            root = Path(temporary)
            path, log = root / "process.json", root / "game.log"
            context = SimpleNamespace(
                prefix=root, site=root, layout={"libdir": "lib"}, environment=dict
            )
            args = SimpleNamespace(host="127.0.0.1", port=8080, operation="start", json=False)
            process = Mock(pid=123)
            process.wait.return_value = 2
            patches.enter_context(patch.object(service.subprocess, "Popen", return_value=process))
            patches.enter_context(patch.object(service, "_process_stamp", return_value="123"))
            with self.assertRaisesRegex(RuntimeError, r"退出码 2.*game\.log"):
                service._start(context, args, path, log, "boot")
            self.assertFalse(path.exists())


if __name__ == "__main__":
    unittest.main()
