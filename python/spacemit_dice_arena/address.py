# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Discover LAN browser URLs for the IPv4 listener without contacting another host."""

from ipaddress import IPv4Address, IPv4Network
import json
import os
import shutil
import subprocess


# RFC 1918 only. Never advertise Tailscale's 100.64.0.0/10, even for an explicit bind.
_LAN = tuple(IPv4Network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def _lan_ip(value):
    try:
        ip = IPv4Address(value)
    except ValueError:
        return False
    return any(ip in network for network in _LAN)


def _addresses():
    # SSH sessions may omit /sbin from PATH. The board already uses iproute2 for CAN.
    command = [shutil.which("ip") or "/sbin/ip", "-j", "-d", "-4", "addr", "show", "up"]
    try:
        links = json.loads(subprocess.check_output(command, stderr=subprocess.DEVNULL, timeout=2))
    except (OSError, subprocess.SubprocessError, ValueError):
        return []

    lan = []
    for link in links:
        if link.get("operstate") == "DOWN" or "NO-CARRIER" in link.get("flags", []):
            continue
        # Exclude container bridges and tunnels, including Tailscale over SSH.
        if link.get("linkinfo", {}).get("info_kind") or link.get("ifname") == "tailscale0":
            continue
        if link.get("link_type") != "ether":
            continue
        for info in link.get("addr_info", []):
            ip = info.get("local")
            if info.get("scope") == "global" and _lan_ip(ip) and ip not in lan:
                lan.append(ip)
    return lan


def web_urls(host, port):
    """Report only the selected listener's addresses, never a wildcard or loopback URL."""
    if host not in ("", "0.0.0.0"):
        hosts = [host] if _lan_ip(host) and host in _addresses() else []
    else:
        hosts = _addresses()
        ssh = os.environ.get("SSH_CONNECTION", "").split()
        if len(ssh) == 4 and ssh[2] in hosts:
            hosts = [ssh[2]]
    return [f"http://{ip}:{port}/" for ip in hosts]
