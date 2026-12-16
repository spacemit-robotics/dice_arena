#!/usr/bin/env bash
# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
# Run cup task commands with the installed manipulation environment.
set -euo pipefail
script_dir="$(dirname -- "$(realpath -- "${BASH_SOURCE[0]}")")"
exec "${MANIPULATION_PYTHON:-python3}" "$script_dir/../tools/run_installed.py" \
    cup_shake.operator "$0" "$@"
