#!/usr/bin/env python3
"""
Checks the read-only machine observation helpers.

    python3 tests/test_sysmon.py

The point of these is that nothing here may raise or hang: every function has
to return something sendable to a chat even when the underlying tool is
missing, unsupported, or has no display to look at.
"""

from __future__ import annotations

import os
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

# Captured before the first stub: every "restore" below reaches for this, and
# reaching for whatever was current would only hand back an earlier stub.
REAL_POPEN = sysmon.subprocess.Popen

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

real_popen = REAL_POPEN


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
real_popen2 = REAL_POPEN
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

# --- Wake-on-LAN --------------------------------------------------------------

check("a colon MAC normalizes", sysmon.normalize_mac("A1:B2:C3:D4:E5:F6") == "a1b2c3d4e5f6",
      sysmon.normalize_mac("A1:B2:C3:D4:E5:F6"))
check("a dashed MAC normalizes", sysmon.normalize_mac("a1-b2-c3-d4-e5-f6") == "a1b2c3d4e5f6")
check("bare hex normalizes", sysmon.normalize_mac("A1B2C3D4E5F6") == "a1b2c3d4e5f6")
check("Cisco dotted notation normalizes", sysmon.normalize_mac("a1b2.c3d4.e5f6") == "a1b2c3d4e5f6")
check("spaces around a MAC are ignored", sysmon.normalize_mac("  a1:b2:c3:d4:e5:f6 ") == "a1b2c3d4e5f6")
check("a short MAC is rejected", sysmon.normalize_mac("a1:b2:c3") is None)
check("a long MAC is rejected", sysmon.normalize_mac("a1:b2:c3:d4:e5:f6:07") is None)
check("non-hex characters are rejected", sysmon.normalize_mac("zz:b2:c3:d4:e5:f6") is None)
check("an empty MAC is rejected", sysmon.normalize_mac("") is None)

packet = sysmon.magic_packet("A1:B2:C3:D4:E5:F6")
check("the packet is 102 bytes", packet is not None and len(packet) == 102, packet and len(packet))
check("it opens with six 0xFF bytes", packet[:6] == b"\xff" * 6, packet[:6])
check("the MAC then repeats sixteen times",
      packet[6:] == bytes.fromhex("a1b2c3d4e5f6") * 16)
check("a bad MAC produces no packet", sysmon.magic_packet("not a mac") is None)


class _FakeSocket:
    """Stands in for a UDP socket and records what was sent where."""

    def __init__(self, sends: list, fail_ports: tuple[int, ...] = ()) -> None:
        self.sends = sends
        self.fail_ports = fail_ports
        self.broadcast = False
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True
        return False

    def setsockopt(self, level, option, value):
        if option == sysmon.socket.SO_BROADCAST and value:
            self.broadcast = True

    def sendto(self, data, addr):
        if addr[1] in self.fail_ports:
            raise OSError("network is unreachable")
        self.sends.append((data, addr))


real_socket = sysmon.socket.socket
sends: list = []
made: list[_FakeSocket] = []


def _socket_factory(fail_ports=()):
    def factory(family, kind):
        sock = _FakeSocket(sends, fail_ports)
        made.append(sock)
        return sock
    return factory


sysmon.socket.socket = _socket_factory()
okay, msg = sysmon.wake_on_lan("A1:B2:C3:D4:E5:F6", "192.168.1.255")
check("a wake packet is sent", okay, msg)
check("it goes to both ports", sorted(addr[1] for _, addr in sends) == [7, 9], sends)
check("it goes to the broadcast address given",
      all(addr[0] == "192.168.1.255" for _, addr in sends), sends)
check("every packet is the magic packet",
      all(data == packet for data, _ in sends), len(sends))
check("broadcast was enabled on every socket", all(s.broadcast for s in made), made)
check("every socket was closed", all(s.closed for s in made), made)
check("the reply names the machine woken", "a1b2c3d4e5f6" in msg, msg)
check("the reply says it only works on the same network", "same network" in msg, msg)

sends.clear()
made.clear()
sysmon.socket.socket = _socket_factory(fail_ports=(7,))
okay, msg = sysmon.wake_on_lan("a1b2c3d4e5f6")
check("one working port is enough", okay, msg)
check("the working port still got the packet", [addr[1] for _, addr in sends] == [9], sends)
check("the reply names only the port that worked", "port 9" in msg, msg)
check("it defaults to the whole-network broadcast",
      all(addr[0] == "255.255.255.255" for _, addr in sends), sends)

sends.clear()
made.clear()
sysmon.socket.socket = _socket_factory(fail_ports=(7, 9))
okay, msg = sysmon.wake_on_lan("a1b2c3d4e5f6")
check("no reachable port is reported as a failure", not okay, msg)
check("the failure explains itself", "Could not send" in msg, msg)
check("nothing was sent", sends == [], sends)

sends.clear()
made.clear()
okay, msg = sysmon.wake_on_lan("hello")
check("a bad MAC never opens a socket", not okay and made == [], (okay, made))
check("a bad MAC is explained rather than dropped", "not a MAC address" in msg, msg)
check("the explanation shows the expected shape", "A1:B2:C3:D4:E5:F6" in msg, msg)

sysmon.socket.socket = real_socket


# --- waking on an alarm this machine sets itself ------------------------------

check("a timer is refused on a platform that cannot do it",
      sysmon.arm_wake_timer(60)[0] is False or sysmon.IS_WINDOWS)
check("the refusal names the limitation",
      sysmon.IS_WINDOWS or "Windows" in sysmon.arm_wake_timer(60)[1],
      sysmon.arm_wake_timer(60)[1])
check("a nonsense interval is refused before anything else",
      sysmon.arm_wake_timer(0) == (False, "A wake timer needs a positive number of seconds."),
      sysmon.arm_wake_timer(0))
check("cancelling an alarm nobody set is harmless", sysmon.cancel_wake_timer() is False)

check("wake timer policy is unknown off Windows",
      sysmon.IS_WINDOWS or sysmon.wake_timers_allowed() is None)

real_run = sysmon._run
real_is_win_wt = sysmon.IS_WINDOWS
sysmon.IS_WINDOWS = True

sysmon._run = lambda cmd, timeout=15: (0, "Current AC Power Setting Index: 0x00000001", "")
check("an enabled wake timer reads as allowed", sysmon.wake_timers_allowed() is True)

sysmon._run = lambda cmd, timeout=15: (0, "Current AC Power Setting Index: 0x00000000", "")
check("a disabled wake timer reads as blocked", sysmon.wake_timers_allowed() is False)

# 2 means "important wake timers only", which a plain waitable timer is not.
sysmon._run = lambda cmd, timeout=15: (0, "Current AC Power Setting Index: 0x00000002", "")
check("important-only also counts as blocked", sysmon.wake_timers_allowed() is False)

sysmon._run = lambda cmd, timeout=15: (1, "", "boom")
check("a failed query is unknown, not a no", sysmon.wake_timers_allowed() is None)

sysmon._run = lambda cmd, timeout=15: (0, "nothing that looks like a setting", "")
check("unparseable output is unknown too", sysmon.wake_timers_allowed() is None)

queried: list[list[str]] = []
sysmon._run = lambda cmd, timeout=15: (queried.append(cmd), (0, "Current AC Power Setting Index: 0x00000001", ""))[1]
sysmon.wake_timers_allowed()
check("it asks powercfg about the current scheme",
      queried and queried[0][:3] == ["powercfg", "/query", "SCHEME_CURRENT"], queried)

sysmon._run = real_run
sysmon.IS_WINDOWS = real_is_win_wt

check("the fix text points at the setting to change",
      "Allow wake timers" in sysmon.WAKE_TIMERS_FIX, sysmon.WAKE_TIMERS_FIX)
check("the fix text also gives a command to run",
      "powercfg /setacvalueindex" in sysmon.WAKE_TIMERS_FIX)

# --- is that process still there? --------------------------------------------

# Never os.kill(pid, 0) on Windows - that call terminates the process it is
# supposed to be asking about.
check("this process is alive", sysmon.pid_alive(os.getpid()) is True)
check("pid zero is not a process", sysmon.pid_alive(0) is False)
check("a negative pid is not a process", sysmon.pid_alive(-5) is False)
missing = 999999
while sysmon.pid_alive(missing) and missing > 2:
    missing -= 1
check("a pid nobody is using reads as gone", sysmon.pid_alive(missing) is False, missing)


# --- the wake schedule Windows keeps -----------------------------------------

check("installing is refused off Windows", sysmon.install_wake_schedule(60)[0] is False or sysmon.IS_WINDOWS)
check("a nonsense interval is refused first",
      sysmon.install_wake_schedule(0)[1].startswith("A standing wake schedule")
      or "positive number" in sysmon.install_wake_schedule(0)[1],
      sysmon.install_wake_schedule(0)[1])
check("there is no schedule to read off Windows",
      sysmon.IS_WINDOWS or sysmon.wake_schedule_minutes() is None)

real_ps = sysmon._powershell
real_win = sysmon.IS_WINDOWS
sysmon.IS_WINDOWS = True
scripts: list[str] = []

real_allowed = sysmon.wake_timers_allowed
sysmon.wake_timers_allowed = lambda: True
sysmon._powershell = lambda script, timeout=30: (scripts.append(script), (0, "OK", ""))[1]
okay, message = sysmon.install_wake_schedule(90)
check("a schedule is installed", okay, message)
script = scripts[-1]
check("it asks to wake the machine", "-WakeToRun" in script, script)
check("with the interval requested", "New-TimeSpan -Minutes 90" in script, script)
check("repeating rather than firing once", "-RepetitionDuration" in script, script)
check("and the task does nothing itself", "/c exit" in script, script)
check("it replaces an existing task instead of failing", "-Force" in script, script)
check("the reply says it outlives a restart", "survives a restart" in message, message)


# The same schedule, but only during waking hours.
scripts.clear()
sysmon.wake_timers_allowed = lambda: True
sysmon._powershell = lambda script, timeout=30: (scripts.append(script), (0, "OK", ""))[1]
okay, message = sysmon.install_wake_schedule(60, 7 * 60, 16 * 60)
script = scripts[-1]
check("a windowed schedule repeats daily", "-Daily" in script, script)
check("starting at the hour given", "AddMinutes(420)" in script, script)
check("and running only as long as the window",
      "New-TimeSpan -Minutes 960" in script, script)
check("the reply names the awake hours", "Awake hours: 07:00 to 23:00" in message, message)
# Naming one window invites reading it as the other, so both are spelled out.
check("and the hours it stays asleep", "Asleep: 23:00 to 07:00" in message, message)
check("saying plainly that it is not woken then",
      "not woken at all" in message, message)
check("a schedule with no window still runs round the clock",
      "around the clock" in sysmon.install_wake_schedule(60)[1])

okay, message = sysmon.install_wake_schedule(90, 7 * 60, 60)
check("a window shorter than the interval is refused", not okay, message)
check("and explains which is which", "shorter than the 90 minute" in message, message)

sysmon._powershell = lambda script, timeout=30: (1, "", "Access is denied.")
okay, message = sysmon.install_wake_schedule(90)
check("a refused install is reported", not okay and "Could not create" in message, message)
check("and passes on what Windows said", "Access is denied" in message, message)

for text, expected in (("PT30M", 30), ("PT1H", 60), ("PT2H30M", 150), ("P1D", 1440)):
    sysmon._powershell = lambda script, timeout=30, _t=text: (0, _t, "")
    check(f"{text} reads as {expected} minutes", sysmon.wake_schedule_minutes() == expected,
          sysmon.wake_schedule_minutes())

sysmon._powershell = lambda script, timeout=30: (0, "", "")
check("no task means no schedule", sysmon.wake_schedule_minutes() is None)
sysmon._powershell = lambda script, timeout=30: (0, "not a duration", "")
check("output that makes no sense means no schedule", sysmon.wake_schedule_minutes() is None)
sysmon._powershell = lambda script, timeout=30: (1, "", "boom")
check("a failed query means no schedule", sysmon.wake_schedule_minutes() is None)

scripts.clear()
sysmon._powershell = lambda script, timeout=30: (scripts.append(script), (0, "OK", ""))[1]
okay, message = sysmon.remove_wake_schedule()
check("the schedule can be removed", okay, message)
check("by unregistering the task", "Unregister-ScheduledTask" in scripts[-1], scripts[-1])
check("without stopping to ask", "-Confirm:$false" in scripts[-1], scripts[-1])

# A machine set to ignore wake timers gets told so, since the schedule alone
# would then be silently useless.
sysmon.wake_timers_allowed = lambda: False
sysmon._powershell = lambda script, timeout=30: (0, "OK", "")
okay, message = sysmon.install_wake_schedule(90)
check("a machine that ignores wake timers is warned", "Allow wake timers" in message, message)

sysmon.wake_timers_allowed = real_allowed
sysmon._powershell = real_ps
sysmon.IS_WINDOWS = real_win


# --- what is allowed to wake this machine ------------------------------------

# A machine that gets up on its own is usually blamed on the newest thing set
# up, and it is usually something older that nobody remembers.
check("wake sources are Windows-only", sysmon.IS_WINDOWS or "only wired up for Windows" in sysmon.wake_sources())

real_run_w = sysmon._run
real_win_w = sysmon.IS_WINDOWS
sysmon.IS_WINDOWS = True
asked: list[list[str]] = []


def _fake_powercfg(cmd, timeout=15):
    asked.append(cmd)
    if "/lastwake" in cmd:
        return 0, "Wake History Count - 1\nWake Source Count - 1\nType: Wake Timer\nOwner: Task Scheduler\nOwner Supplied Reason: NT TASK\\ClaudeBotWakeCheck", ""
    if "/waketimers" in cmd:
        return 0, "Timer set by [SERVICE] Task Scheduler expires at 8:00:00.\nReason: NT TASK\\WakeAtEight", ""
    return 0, "HID Keyboard Device\nEthernet Controller", ""


sysmon._run = _fake_powercfg
report = sysmon.wake_sources()
check("it says what woke it last", "What woke it last" in report, report)
check("naming the task responsible", "ClaudeBotWakeCheck" in report, report)
check("it lists the timers still set", "WakeAtEight" in report, report)
check("and the hardware that may wake it", "HID Keyboard Device" in report, report)
check("with a word on what that means", "nudge of the desk" in report, report)

# A network card is on that list because Wake-on-LAN was turned on. Blaming a
# mouse that is not listed only sends you looking in the wrong place.
sysmon._run = lambda cmd, timeout=15: (
    (0, "Realtek PCIe GbE Family Controller", "") if "wake_armed" in cmd
    else (0, "", "")
)
report = sysmon.wake_sources()
check("a network card is not blamed on the desk", "nudge of the desk" not in report, report)
check("it is explained as Wake-on-LAN", "Wake-on-LAN is enabled" in report, report)
sysmon._run = _fake_powercfg
check("it asks powercfg three ways",
      [c[1] for c in asked if c[0] == "powercfg"] == ["/lastwake", "/waketimers", "/devicequery"],
      asked)

# powercfg only lists a timer once it is armed, which is usually moments
# before it fires - so a machine that wakes daily can report none right now.
# The durable answer is which tasks are allowed to wake it at all.
real_ps_w = sysmon._powershell

# powercfg only knows the last wake, so the event log is the only way to
# answer the question the morning after.
ps_scripts: list[str] = []


def _fake_ps(script, timeout=30):
    ps_scripts.append(script)
    if "Power-Troubleshooter" in script:
        return 0, "09-01 03:12  Wake Source: Timer - Windows Update", ""
    return 0, "\\WakeAtEight\n\\Microsoft\\Windows\\UpdateOrchestrator\\Reboot", ""


sysmon._powershell = _fake_ps
report = sysmon.wake_sources()
check("past wakes are listed with their times", "03:12" in report, report)
check("and with what caused each one", "Timer - Windows Update" in report, report)
check("it reads them from the event log",
      any("Power-Troubleshooter" in s for s in ps_scripts), ps_scripts)

sysmon._powershell = lambda script, timeout=30: (
    (0, "", "") if "Power-Troubleshooter" in script
    else (0, "\\WakeAtEight\n\\Microsoft\\Windows\\UpdateOrchestrator\\Reboot", "")
)
report = sysmon.wake_sources()
check("no recorded history is simply left out",
      "Recent wakes Windows recorded" not in report, report)
check("tasks allowed to wake it are listed", "WakeAtEight" in report, report)
check("including the ones Windows set up itself", "UpdateOrchestrator" in report, report)

sysmon._powershell = lambda script, timeout=30: (0, "", "")
report = sysmon.wake_sources()
check("no such tasks reads as none", "Tasks allowed to wake it:\nNone." in report, report)
sysmon._powershell = real_ps_w

sysmon._run = lambda cmd, timeout=15: (0, "There are no active wake timers in the system.", "")
report = sysmon.wake_sources()
check("no timers reads as none", "Wake timers set right now:\nNone." in report, report)

sysmon._run = lambda cmd, timeout=15: (1, "", "boom")
report = sysmon.wake_sources()
check("a machine that will not answer still gets a report",
      "did not record it" in report, report)
check("and claims no timers it could not see", "None." in report, report)

sysmon._run = real_run_w
sysmon.IS_WINDOWS = real_win_w


# --- the one-off alarm -------------------------------------------------------

check("an alarm is Windows-only off Windows",
      sysmon.IS_WINDOWS or sysmon.schedule_wake_at(30)[0] is False)

real_ps_a = sysmon._powershell
real_win_a = sysmon.IS_WINDOWS
real_allowed_a = sysmon.wake_timers_allowed
sysmon.IS_WINDOWS = True
sysmon.wake_timers_allowed = lambda: True
alarm_scripts: list[str] = []

sysmon._powershell = lambda script, timeout=30: (alarm_scripts.append(script), (0, "14:30", ""))[1]
okay, message = sysmon.schedule_wake_at(45)
check("the alarm is set", okay, message)
script = alarm_scripts[-1]
check("it wakes the machine", "-WakeToRun" in script, script)
check("once, not repeatedly", "-Once" in script and "Repetition" not in script, script)
check("at the distance asked for", "AddMinutes(45)" in script, script)
check("the reply names the time it will wake", "at 14:30" in message, message)

check("a time already gone is refused", sysmon.schedule_wake_at(0)[0] is False)

sysmon._powershell = lambda script, timeout=30: (0, "not a time", "")
okay, message = sysmon.schedule_wake_at(45)
check("an answer that is not a time is a failure", not okay, message)
check("and says so plainly", "Could not set the alarm" in message, message)

sysmon._powershell = lambda script, timeout=30: (1, "", "Access is denied.")
okay, message = sysmon.schedule_wake_at(45)
check("a refused alarm passes on what Windows said", "Access is denied" in message, message)

alarm_scripts.clear()
sysmon._powershell = lambda script, timeout=30: (alarm_scripts.append(script), (0, "OK", ""))[1]
okay, message = sysmon.cancel_wake_at()
check("the alarm can be cleared", okay, message)
check("by unregistering its own task",
      "Unregister-ScheduledTask" in alarm_scripts[-1]
      and sysmon.WAKE_ONCE_TASK in alarm_scripts[-1], alarm_scripts[-1])
check("which is not the standing schedule's task",
      sysmon.WAKE_ONCE_TASK != sysmon.WAKE_TASK_NAME)

sysmon.wake_timers_allowed = lambda: False
sysmon._powershell = lambda script, timeout=30: (0, "14:30", "")
check("a machine that ignores wake timers is warned here too",
      "Allow wake timers" in sysmon.schedule_wake_at(45)[1])

sysmon.wake_timers_allowed = real_allowed_a
sysmon._powershell = real_ps_a
sysmon.IS_WINDOWS = real_win_a


# When the next wake lands, straight from Task Scheduler.
check("no next wake off Windows", sysmon.IS_WINDOWS or sysmon.next_wake_time() is None)

real_ps_nw = sysmon._powershell
real_win_nw = sysmon.IS_WINDOWS
sysmon.IS_WINDOWS = True

sysmon._powershell = lambda script, timeout=30: (0, "20:00", "")
check("a time comes back as it is", sysmon.next_wake_time() == "20:00")

sysmon._powershell = lambda script, timeout=30: (0, "", "")
check("no scheduled task means no time", sysmon.next_wake_time() is None)

sysmon._powershell = lambda script, timeout=30: (0, "sometime tomorrow", "")
check("an answer that is not a time is refused", sysmon.next_wake_time() is None)

sysmon._powershell = lambda script, timeout=30: (1, "", "boom")
check("a failed lookup is not a guess", sysmon.next_wake_time() is None)

asked_nw: list[str] = []
sysmon._powershell = lambda script, timeout=30: (asked_nw.append(script), (0, "07:00", ""))[1]
sysmon.next_wake_time()
check("it asks about the standing task, not the one-off alarm",
      sysmon.WAKE_TASK_NAME in asked_nw[-1] and sysmon.WAKE_ONCE_TASK not in asked_nw[-1],
      asked_nw[-1])

sysmon._powershell = real_ps_nw
sysmon.IS_WINDOWS = real_win_nw

print()
if failures:
    print(f"{len(failures)} check(s) FAILED: {failures}")
    sys.exit(1)
print("all checks passed")
