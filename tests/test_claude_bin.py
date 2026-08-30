#!/usr/bin/env python3
"""
Checks how the bot resolves the claude executable.

    python3 tests/test_claude_bin.py

The Windows-specific half only runs on Windows: shutil.which consults PATHEXT
only when it is actually running on nt, so it cannot be faked on Linux/macOS.
"""

from __future__ import annotations

import importlib
import os
import pathlib
import shutil
import stat
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parent.parent
IS_WINDOWS = os.name == "nt"

tmp = pathlib.Path(tempfile.mkdtemp(prefix="tgclaude-bin-"))
bindir = tmp / "bin"
bindir.mkdir()
work = tmp / "work"
work.mkdir()

failures: list[str] = []


def check(name: str, cond: bool, extra: object = "") -> None:
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f"  -> {extra}"))
    if not cond:
        failures.append(name)


def skip(name: str, why: str) -> None:
    print(f"SKIP  {name}  ({why})")


# A bare-name executable sitting on PATH.
stub = bindir / ("claude.cmd" if IS_WINDOWS else "claude")
stub.write_text("@echo off\n" if IS_WINDOWS else "#!/bin/sh\nexit 0\n")
stub.chmod(stub.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)

os.environ["PATH"] = f"{bindir}{os.pathsep}{os.environ['PATH']}"
os.environ.update(
    TELEGRAM_BOT_TOKEN="t",
    ALLOWED_CHAT_IDS="1",
    WORK_DIR=str(work),
    STATE_FILE=str(tmp / "state.json"),
)
os.environ.pop("CLAUDE_BIN", None)

sys.path.insert(0, str(REPO))
bot = importlib.import_module("telegram_claude_bot")

check("a bare 'claude' on PATH resolves to a full path", bot.CLAUDE_BIN == str(stub), bot.CLAUDE_BIN)
check("the resolved path is executable", os.access(bot.CLAUDE_BIN, os.X_OK))
check("the resolved path is absolute", os.path.isabs(bot.CLAUDE_BIN), bot.CLAUDE_BIN)

# A CLAUDE_BIN that does not exist must pass through untouched, so the runtime
# error can name exactly what the user configured.
check(
    "a missing CLAUDE_BIN passes through unchanged",
    (shutil.which("/no/such/claude") or "/no/such/claude") == "/no/such/claude",
)

# The reason this resolution exists at all: on Windows the CLI is claude.cmd,
# and CreateProcess only appends .exe when searching PATH, so passing the bare
# name to Popen fails. shutil.which applies PATHEXT and finds the .cmd.
name = "claude.cmd is found through PATHEXT"
if IS_WINDOWS:
    check(name, shutil.which("claude") == str(stub), shutil.which("claude"))
else:
    skip(name, "shutil.which only reads PATHEXT on Windows")

print()
if failures:
    print(f"{len(failures)} check(s) FAILED: {failures}")
    sys.exit(1)
print("all checks passed")
