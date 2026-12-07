# Copyright (C) 2026 SpacemiT (Hangzhou) Technology Co. Ltd.
# SPDX-License-Identifier: Apache-2.0
"""Run the installed application modules from a checkout or a relocated SDK."""

import json
import os
from pathlib import Path
import runpy
import sys


def installation(app):
    manifest = ".spacemit-manipulation.json"
    if prefix := os.environ.get("MANIPULATION_PREFIX"):
        return Path(prefix).expanduser().resolve()
    for parent in app.parents:
        if (parent / manifest).is_file():
            return parent
    if prefix := os.environ.get("PREFIX"):
        return Path(prefix).expanduser().resolve()
    return app.parents[2] / "output/staging"


def main():
    module, script, *arguments = sys.argv[1:]
    prefix = installation(Path(__file__).resolve().parents[1])
    layout = json.loads((prefix / ".spacemit-manipulation.json").read_text())
    modules = Path(layout["pythondir"])
    if modules.is_absolute() or not (prefix / modules).resolve().is_relative_to(prefix):
        raise ValueError("invalid installation Python directory")
    sys.path.insert(0, str(prefix / modules))
    sys.argv = [Path(script).name, "--prefix", str(prefix), *arguments]
    sys.dont_write_bytecode = True
    runpy.run_module(module, run_name="__main__")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        raise SystemExit(str(error)) from error
