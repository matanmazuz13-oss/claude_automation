#!/usr/bin/env python3
"""
Checks the read-only machine observation helpers.

    python3 tests/test_sysmon.py

The point of these is that nothing here may raise or hang: every function has
to return something sendable to a chat even when the underlying tool is
missing, unsupported, or has no display to look at.
"""

from __future__ import annotations

import pathlib
import re
import sys
import time

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import sysmon  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool, extra: object = "") -> None:
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f"  -> {extra}"))
    if not cond:
        failures.append(name)


# --- formatting helpers ------------------------------------------------------

check("human_bytes bytes", sysmon.human_bytes(512) == "512B", sysmon.human_bytes(512))
check("human_bytes KB", sysmon.human_bytes(2048) == "2.0KB", sysmon.human_bytes(2048))
check("human_bytes GB", sysmon.human_bytes(3 * 1024**3) == "3.0GB", sysmon.human_bytes(3 * 1024**3))
check("human_bytes caps at TB", sysmon.human_bytes(5 * 1024**5).endswith("TB"))
check("human_bytes handles zero", sysmon.human_bytes(0) == "0B", sysmon.human_bytes(0))

check("human_duration minutes", sysmon.human_duration(90) == "1m", sysmon.human_duration(90))
check("human_duration hours", sysmon.human_duration(3700) == "1h 1m", sysmon.human_duration(3700))
check("human_duration days", sysmon.human_duration(90000) == "1d 1h 0m", sysmon.human_duration(90000))
check("human_duration clamps negatives", sysmon.human_duration(-5) == "0m", sysmon.human_duration(-5))

# --- _run never raises -------------------------------------------------------

code, out, err = sysmon._run(["definitely-not-a-real-binary-xyz"])
check("_run survives a missing binary", code == 127 and "not found" in err, (code, err))

code, out, err = sysmon._run(["sleep", "5"], timeout=1)
check("_run enforces its timeout", code == 124, (code, err))

start = time.time()
sysmon._run(["sleep", "10"], timeout=1)
check("_run returns promptly on timeout", time.time() - start < 4, time.time() - start)

# --- system_report -----------------------------------------------------------

start = time.time()
report = sysmon.system_report()
elapsed = time.time() - start
check("system_report returns text", isinstance(report, str) and len(report) > 0)
check("system_report is reasonably quick", elapsed < 30, f"{elapsed:.1f}s")
check("system_report names the host", bool(report.splitlines()[0].strip()), report[:80])
check("system_report fits in one message", len(report) < 4000, len(report))
print("      --- system_report ---")
for line in report.splitlines():
    print(f"      {line}")

bad = sysmon.system_report("/no/such/directory")
check("system_report tolerates a bad work_dir", isinstance(bad, str) and len(bad) > 0)

if sysmon.IS_LINUX or sysmon.IS_MAC:
    check("system_report reports memory", "Memory:" in report, report)
    check("system_report reports uptime", "Uptime:" in report, report)
    mem = sysmon._memory()
    check("_memory returns used <= total", mem is not None and 0 <= mem[0] <= mem[1], mem)

# --- process_list ------------------------------------------------------------

procs = sysmon.process_list(limit=8)
check("process_list returns text", isinstance(procs, str) and len(procs) > 0)
check("process_list is bounded by limit", len(procs.splitlines()) <= 9, len(procs.splitlines()))
check("process_list has more than a header", len(procs.splitlines()) > 1, procs)
print("      --- process_list ---")
for line in procs.splitlines()[:5]:
    print(f"      {line}")

if sysmon.IS_LINUX or sysmon.IS_MAC:
    check("process_list rows start with a number", bool(re.match(r"\s*[\d.]+", procs.splitlines()[1])), procs.splitlines()[1])

# --- screenshot --------------------------------------------------------------
# On a headless machine this must fail *cleanly*, with an explanation.

image, error = sysmon.screenshot()
check("screenshot returns a (data, error) pair", (image is None) != (error == ""), (type(image), error[:60]))
if image is None:
    check("a failed screenshot explains itself", len(error) > 30, error)
    check("the explanation is sendable as one message", len(error) < 4000, len(error))
    print(f"      (headless here, as expected) {error.splitlines()[0]}")
else:
    check("a captured screenshot is a PNG", image[:8] == b"\x89PNG\r\n\x1a\n", image[:8])
    check("a captured screenshot is not empty", len(image) > 1000, len(image))
    print(f"      captured {sysmon.human_bytes(len(image))}")

# No temp files may be left behind either way.
leftovers = list(pathlib.Path(__import__("tempfile").gettempdir()).glob("tgclaude-shot-*"))
check("screenshot cleans up its temp file", leftovers == [], leftovers)

print()
if failures:
    print(f"{len(failures)} check(s) FAILED: {failures}")
    sys.exit(1)
print("all checks passed")
