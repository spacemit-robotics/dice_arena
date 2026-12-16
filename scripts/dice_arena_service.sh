#!/usr/bin/env bash
# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
# Manage the Dice Arena workbench and standalone game service.
set -euo pipefail
script_dir="$(dirname -- "$(realpath -- "${BASH_SOURCE[0]}")")"
exec "${MANIPULATION_PYTHON:-python3}" "$script_dir/../tools/run_installed.py" \
    spacemit_dice_arena.operator "$0" "$@"
