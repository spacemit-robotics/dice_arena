#!/usr/bin/env bash
# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
# Calibration web page, default http://127.0.0.1:8091 (--host 0.0.0.0 for the LAN).
# See scripts/calibrate.sh.
set -euo pipefail
script_dir="$(dirname -- "$(realpath -- "${BASH_SOURCE[0]}")")"
source "$script_dir/../tools/calibration_env.sh"
exec "${PYTHON:-python3}" -m calibration.web.server "$@"
