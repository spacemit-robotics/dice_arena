# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
"""The printed booth URL must work from a visitor's browser."""

import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
from spacemit_dice_arena import address  # noqa: E402


def link(name, ip, kind=None, state="UP"):
    return {
        "ifname": name,
        "operstate": state,
        "link_type": "ether",
        "linkinfo": {"info_kind": kind},
        "addr_info": [{"local": ip, "scope": "global"}],
    }


class BoothAddressTests(unittest.TestCase):
    def urls(self, links, ssh=""):
        with patch.dict(os.environ, SSH_CONNECTION=ssh):
            with patch.object(address.subprocess, "check_output", return_value=json.dumps(links)):
                return address.web_urls("0.0.0.0", 8181)

    def test_ssh_over_tailscale_only_advertises_wifi(self):
        links = [link("wlan0", "10.0.0.2"), link("tailscale0", "100.92.0.3", "tun", "UNKNOWN")]
        urls = self.urls(links, "100.92.0.1 3210 100.92.0.3 22")
        self.assertEqual(urls, ["http://10.0.0.2:8181/"])

    def test_ethernet_without_wifi(self):
        self.assertEqual(self.urls([link("eth0", "172.31.0.2")]), ["http://172.31.0.2:8181/"])

    def test_ssh_server_address_must_still_be_assigned(self):
        links = [link("eth0", "192.168.1.2"), link("wlan0", "10.0.0.2"), link("eth1", "10.0.0.2")]
        self.assertEqual(self.urls(links, "10.0.0.1 3210 10.0.0.2 22"), ["http://10.0.0.2:8181/"])
        self.assertEqual(
            self.urls(links, "10.0.0.1 3210 10.0.0.9 22"),
            ["http://192.168.1.2:8181/", "http://10.0.0.2:8181/"],
        )

    def test_no_unusable_or_virtual_interface_urls(self):
        links = [
            link("tailscale0", "10.0.0.1"),
            link("eth1", "100.64.0.1"),
            link("eth2", "100.127.255.254"),
            link("eth3", "192.168.0.2", state="DOWN"),
            link("eth4", "0.0.0.0"),
            link("eth5", "203.0.113.1"),
            link("lo", "127.0.0.1"),
            link("eth0", "169.254.1.2"),
            link("docker0", "172.17.0.1", "bridge"),
            link("wg0", "10.0.0.3", "wireguard"),
        ]
        self.assertEqual(self.urls(links), [])
        with patch.object(address.subprocess, "check_output", side_effect=FileNotFoundError):
            self.assertEqual(address.web_urls("", 8080), [])

    def test_explicit_listener_never_advertises_other_interfaces(self):
        links = [link("wlan0", "10.0.0.2"), link("docker0", "172.17.0.2", "bridge")]
        with patch.object(address.subprocess, "check_output", return_value=json.dumps(links)):
            self.assertEqual(address.web_urls("10.0.0.2", 8080), ["http://10.0.0.2:8080/"])
            self.assertEqual(address.web_urls("172.17.0.2", 8080), [])
            self.assertEqual(address.web_urls("10.0.0.99", 8080), [])

    def test_explicit_tailscale_and_local_listeners(self):
        with patch.object(address.subprocess, "check_output") as probe:
            for host in ("100.92.0.3", "127.0.0.1", "localhost", "127.0.1.1", "169.254.0.1", "::1"):
                self.assertEqual(address.web_urls(host, 8080), [])
            probe.assert_not_called()
