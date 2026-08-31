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

# --- console-window suppression ----------------------------------------------
# The bot has no console (pythonw), so every console child would otherwise open
# a window - which flashes on the desktop and appears in the screenshot itself.

real_is_windows = sysmon.IS_WINDOWS
check("no creationflags off Windows", sysmon._no_window_kwargs() == {}, sysmon._no_window_kwargs())
sysmon.IS_WINDOWS = True
check("CREATE_NO_WINDOW on Windows",
      sysmon._no_window_kwargs() == {"creationflags": 0x08000000}, sysmon._no_window_kwargs())
check("the constant matches the Windows API value", sysmon.CREATE_NO_WINDOW == 0x08000000)

# _run must actually pass it through, or the helper is decoration.
captured: dict = {}
real_run = sysmon.subprocess.run


class _Done:
    returncode = 0
    stdout = ""
    stderr = ""


sysmon.subprocess.run = lambda cmd, **kw: (captured.update(kw), _Done())[1]
sysmon._run(["anything"])
check("_run passes creationflags", captured.get("creationflags") == 0x08000000, captured)
sysmon.subprocess.run = real_run
sysmon.IS_WINDOWS = real_is_windows

# The bot's own claude subprocess needs the flag too, alongside the process
# group that /stop relies on.
bot_src = (REPO / "telegram_claude_bot.py").read_text(encoding="utf-8")
check("the bot suppresses claude's console",
      "sysmon.CREATE_NO_WINDOW" in bot_src and "CREATE_NEW_PROCESS_GROUP" in bot_src)

# --- open_target -------------------------------------------------------------
# Nothing here may reach a shell, and only http/https or a real path may open.

launched: list[str] = []
sysmon.subprocess.Popen = lambda cmd, *a, **k: launched.append(cmd[-1])
sysmon.shutil.which = lambda name: "/usr/bin/" + name

okay, msg = sysmon.open_target("")
check("empty target is refused", not okay and "Usage" in msg, msg)

okay, msg = sysmon.open_target("https://example.com")
check("https opens", okay and launched[-1] == "https://example.com", (okay, launched[-1:]))

okay, msg = sysmon.open_target("github.com")
check("a bare domain gets https", okay and launched[-1] == "https://github.com", launched[-1:])

okay, msg = sysmon.open_target("  example.org  ")
check("surrounding space is trimmed", okay and launched[-1] == "https://example.org", launched[-1:])

okay, msg = sysmon.open_target('"https://quoted.example"')
check("quotes are stripped", okay and launched[-1] == "https://quoted.example", launched[-1:])

before = len(launched)
for bad_target in ("javascript:alert(1)", "file:///etc/passwd", "ftp://x.example"):
    okay, msg = sysmon.open_target(bad_target)
    check(f"{bad_target.split(':')[0]}: is refused", not okay and "Refusing" in msg, msg)
check("refused schemes launch nothing", len(launched) == before, launched[before:])

# A multi-word string is now a plausible application name ("Visual Studio
# Code"), so it is tried as one and refused when nothing by that name exists.
real_which = sysmon.shutil.which
sysmon.shutil.which = lambda name: None
okay, msg = sysmon.open_target("not a real thing at all")
check("nonsense is refused as an app", not okay and "No such application" in msg, msg)
sysmon.shutil.which = real_which

target = SCRATCH_FILE = pathlib.Path(__file__).resolve()
okay, msg = sysmon.open_target(str(target))
check("an existing file opens", okay and launched[-1] == str(target), launched[-1:])
check("the reply names the machine", sysmon.socket.gethostname() in msg, msg)

# A shell metacharacter must travel as literal text, never be interpreted.
before = len(launched)
okay, msg = sysmon.open_target("https://example.com/?x=1;whoami")
check("no shell interpretation", okay and launched[-1].endswith(";whoami"), launched[-1:])

# --- focus and app launching --------------------------------------------------

check("focus_hint strips www and tld", sysmon.focus_hint("https://www.github.com") == "github", sysmon.focus_hint("https://www.github.com"))
check("focus_hint handles a bare host", sysmon.focus_hint("https://open.spotify.com") == "open", sysmon.focus_hint("https://open.spotify.com"))
check("focus_hint uses a file stem", sysmon.focus_hint("/a/b/report.pdf") == "report", sysmon.focus_hint("/a/b/report.pdf"))
check("focus_window is a no-op off Windows", sysmon.focus_window("anything") == "")

check("an app name is accepted", bool(sysmon.APP_NAME_RE.match("spotify")))
check("an app name with spaces is accepted", bool(sysmon.APP_NAME_RE.match("Visual Studio Code")))
for hostile in ("spotify; calc", "a && b", "$(whoami)", "a|b", "'x'", "", "../evil"):
    check(f"rejects app name {hostile!r}", not sysmon.APP_NAME_RE.match(hostile))

launched.clear()
sysmon.shutil.which = lambda name: "/usr/bin/" + name
okay, msg = sysmon.launch_app("gedit")
check("a known app launches", okay and launched[-1] == "gedit", (okay, launched[-1:]))

okay, msg = sysmon.launch_app("bad; name")
check("a hostile app name is refused", not okay and "Not a URL" in msg, msg)

sysmon.shutil.which = lambda name: None
okay, msg = sysmon.launch_app("nosuchapp")
check("a missing app is reported", not okay and "No such application" in msg, msg)

before = len(launched)
okay, msg = sysmon.open_target("spotify")
check("a bare app name routes to launch_app", not okay and "No such application" in msg, msg)
check("a refused app launches nothing", len(launched) == before, launched[before:])

# --- remote control ----------------------------------------------------------

check("ps_quote wraps in single quotes", sysmon.ps_quote("spotify") == "'spotify'")
check("ps_quote doubles an embedded quote", sysmon.ps_quote("it's") == "'it''s'", sysmon.ps_quote("it's"))
check("ps_quote neutralises a command break",
      sysmon.ps_quote("a'; Remove-Item C:\\ -Recurse; '") == "'a''; Remove-Item C:\\ -Recurse; '''",
      sysmon.ps_quote("a'; Remove-Item C:\\ -Recurse; '"))

check("media keys cover playback", {"playpause", "next", "previous"} <= set(sysmon.MEDIA_KEYS))
check("media keys cover volume", {"mute", "volumeup", "volumedown"} <= set(sysmon.MEDIA_KEYS))
check("play/pause uses the right code", sysmon.MEDIA_KEYS["playpause"] == 179)
check("volume up uses the right code", sysmon.MEDIA_KEYS["volumeup"] == 175)

okay, msg = sysmon.press_media("nonsense")
check("an unknown media action is refused", not okay and "Unknown" in msg, msg)

okay, msg = sysmon.close_app("bad; name")
check("a hostile app name cannot be closed", not okay and "Not an application" in msg, msg)

# list_dir must be honest about what it was given.
okay, out = sysmon.list_dir("/definitely/not/here")
check("a missing folder is reported", not okay and "No such folder" in out, out)

okay, out = sysmon.list_dir("relative/path")
check("a relative path is refused", not okay and "full path" in out, out)

okay, out = sysmon.list_dir(str(REPO))
check("a real folder lists", okay and "sysmon.py" in out, out[:200])
check("the listing names the folder", str(REPO) in out)
check("folders are marked", "[DIR]" in out, out[:300])

okay, out = sysmon.list_dir(str(REPO / "sysmon.py"))
check("a file says it is a file", okay and "not a folder" in out, out)

empty = pathlib.Path(__import__("tempfile").mkdtemp())
okay, out = sysmon.list_dir(str(empty))
check("an empty folder says so", okay and "(empty)" in out, out)

# --- staying awake on demand -------------------------------------------------
# The machine's own power settings must never be touched: the block is held by
# a live thread (or child process) and disappears when it does.

check("nothing is held at rest", sysmon.awake_state() is False)

okay, msg = sysmon.keep_awake(False)
check("turning it off when already off is fine", okay and "already" in msg.lower(), msg)

real_popen = sysmon.subprocess.Popen


class _Held:
    def __init__(self): self.killed = False
    def poll(self): return None if not self.killed else 0
    def terminate(self): self.killed = True


held = _Held()
sysmon.subprocess.Popen = lambda *a, **k: held
sysmon.shutil.which = lambda name: "/usr/bin/" + name

okay, msg = sysmon.keep_awake(True)
check("it can be held awake", okay, msg)
check("the state reports as held", sysmon.awake_state() is True)
check("the reply says settings are untouched", "untouched" in msg, msg)

okay, msg = sysmon.keep_awake(True)
check("holding twice is harmless", okay and "Already" in msg, msg)

okay, msg = sysmon.keep_awake(False)
check("it can be released", okay and "back to normal" in msg, msg)
check("the state reports as released", sysmon.awake_state() is False)
check("releasing stopped the holder", held.killed)
check("the reply warns it will go quiet", "stop answering" in msg, msg)

sysmon.shutil.which = lambda name: None
okay, msg = sysmon.keep_awake(True)
check("a missing inhibitor is reported", not okay and "not available" in msg, msg)
check("a failed hold leaves the state clear", sysmon.awake_state() is False)
sysmon.subprocess.Popen = real_popen

# --- sleeping, never shutting down -------------------------------------------

started: list[list[str]] = []
real_popen2 = sysmon.subprocess.Popen
sysmon.subprocess.Popen = lambda cmd, *a, **k: (started.append(cmd), _Held())[1]
real_is_win = sysmon.IS_WINDOWS
real_hibernation = sysmon.hibernation_enabled
sysmon.IS_WINDOWS = True
sysmon.hibernation_enabled = lambda: False

okay, msg = sysmon.sleep_now()
check("sleep is requested", okay, msg)
check("it asks for Suspend, not hibernate", any("'Suspend'" in " ".join(c) for c in started), started)
check("it never shuts down", not any("shutdown" in " ".join(c).lower() for c in started), started)
check("it warns you will lose contact", "cannot answer" in msg, msg)
check("no hibernate note when hibernation is off", "hibernation is enabled" not in msg, msg)

# SetSuspendState only returns when the machine wakes, so waiting on it would
# hang until morning. The stub has no wait(), so getting here proves we did not.
check("sleep does not wait for the machine to wake", okay and not hasattr(_Held(), "wait"))

sysmon.hibernation_enabled = lambda: True
okay, msg = sysmon.sleep_now()
check("a hibernate-enabled machine is flagged", "hibernation is enabled" in msg, msg)
check("the flag explains the Wake-on-LAN cost", "Wake-on-LAN" in msg, msg)
check("the flag gives the fix", "powercfg /hibernate off" in msg, msg)

sysmon.IS_WINDOWS = real_is_win
sysmon.subprocess.Popen = real_popen2
sysmon.hibernation_enabled = real_hibernation

check("hibernation_enabled is Windows-only", sysmon.hibernation_enabled() is None)

print()
if failures:
    print(f"{len(failures)} check(s) FAILED: {failures}")
    sys.exit(1)
print("all checks passed")
