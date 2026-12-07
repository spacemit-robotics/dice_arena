#!/usr/bin/env bash
# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
app="$(dirname -- "$(realpath -- "${BASH_SOURCE[0]}")")"
exec "${MANIPULATION_PYTHON:-python3}" "$app/tools/run_installed.py" \
    spacemit_dice_arena.operator "$0" "$@"
