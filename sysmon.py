"""
Read-only machine observation for the Telegram bridge.

Answers "what is my computer doing right now" without going through Claude:
a screenshot, a system summary, and the busiest processes. Uses only tools
that ship with each OS, so there is nothing to install.

Every function returns text (or bytes) that is safe to send straight to a
chat, and explains itself when something is unavailable rather than raising.
"""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

IS_WINDOWS = os.name == "nt"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")


# The bot runs as pythonw, which has no console. Starting a console program
# from it makes Windows allocate a fresh console *window* - which flashes on
# screen and lands in the screenshot we were asked to take. CREATE_NO_WINDOW
# gives the child its console without showing one. The constant is only
# defined on Windows builds of CPython, so it is spelled out here.
CREATE_NO_WINDOW = 0x08000000


def _no_window_kwargs() -> dict:
    return {"creationflags": CREATE_NO_WINDOW} if IS_WINDOWS else {}


def _run(cmd: list[str], timeout: int = 25) -> tuple[int, str, str]:
    """Run a command, never raising. Returns (returncode, stdout, stderr)."""
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **_no_window_kwargs(),
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except FileNotFoundError:
        return 127, "", f"{cmd[0]}: not found"
    except subprocess.TimeoutExpired:
        return 124, "", f"{cmd[0]}: timed out after {timeout}s"
    except OSError as exc:
        return 1, "", str(exc)


def ps_quote(value: str) -> str:
    """Quote a value as a PowerShell single-quoted literal.

    Single quotes suppress every form of expansion, and a doubled quote is the
    escape - so a value quoted this way can never become code.
    """
    return "'" + value.replace("'", "''") + "'"


def _powershell(script: str, timeout: int = 25) -> tuple[int, str, str]:
    return _run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            script,
        ],
        timeout=timeout,
    )


def human_bytes(num: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(num) < 1024 or unit == "TB":
            return f"{num:.0f}{unit}" if unit == "B" else f"{num:.1f}{unit}"
        num /= 1024
    return f"{num:.1f}TB"


def human_duration(seconds: float) -> str:
    seconds = int(max(seconds, 0))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f"{days}d {hours}h {minutes}m"
    if hours:
        return f"{hours}h {minutes}m"
    return f"{minutes}m"


# --------------------------------------------------------------------------
# Screenshot
# --------------------------------------------------------------------------

# Without SetProcessDPIAware, Windows hands a scaled desktop size to a program
# that never said it understood scaling - so on a 150% display the capture
# comes back covering two thirds of the screen, and on two monitors it looks
# like half of them went missing.
WINDOWS_SHOT = r"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type -TypeDefinition 'using System.Runtime.InteropServices; public class ShotDpi { [DllImport("user32.dll")] public static extern bool SetProcessDPIAware(); }'
try { [ShotDpi]::SetProcessDPIAware() | Out-Null } catch { }
$screens = [System.Windows.Forms.Screen]::AllScreens
$pick = {monitor}
if ($pick -gt 0 -and $pick -le $screens.Count) {
    $area = $screens[$pick - 1].Bounds
} else {
    $area = [System.Windows.Forms.SystemInformation]::VirtualScreen
}
$bmp = New-Object System.Drawing.Bitmap($area.Width, $area.Height)
$gfx = [System.Drawing.Graphics]::FromImage($bmp)
$gfx.CopyFromScreen($area.Location, [System.Drawing.Point]::Empty, $area.Size)
$bmp.Save('{path}', [System.Drawing.Imaging.ImageFormat]::Png)
$gfx.Dispose(); $bmp.Dispose()
"""

WINDOWS_SCREENS = r"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -TypeDefinition 'using System.Runtime.InteropServices; public class ShotDpi2 { [DllImport("user32.dll")] public static extern bool SetProcessDPIAware(); }'
try { [ShotDpi2]::SetProcessDPIAware() | Out-Null } catch { }
$i = 0
foreach ($s in [System.Windows.Forms.Screen]::AllScreens) {
    $i++
    $b = $s.Bounds
    $main = if ($s.Primary) { ' (main)' } else { '' }
    Write-Output ("{0}. {1}x{2} at {3},{4}{5}" -f $i, $b.Width, $b.Height, $b.X, $b.Y, $main)
}
$v = [System.Windows.Forms.SystemInformation]::VirtualScreen
Write-Output ("All together: {0}x{1}" -f $v.Width, $v.Height)
"""

# Tried in order; the first one installed wins.
LINUX_SHOT_TOOLS = [
    ("grim", ["grim", "{path}"]),                          # wayland
    ("gnome-screenshot", ["gnome-screenshot", "-f", "{path}"]),
    ("spectacle", ["spectacle", "-b", "-n", "-o", "{path}"]),
    ("scrot", ["scrot", "-o", "{path}"]),
    ("maim", ["maim", "{path}"]),
    ("import", ["import", "-window", "root", "{path}"]),   # imagemagick
]


def png_size(data: bytes) -> tuple[int, int] | None:
    """Width and height straight out of a PNG header, no decoding needed."""
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    return (width, height) if width and height else None


def screen_layout() -> str:
    """The monitors this machine has, and how big the whole desktop is."""
    if not IS_WINDOWS:
        return "Listing monitors is only wired up for Windows here."
    code, out, err = _powershell(WINDOWS_SCREENS, timeout=40)
    if code != 0 or not out.strip():
        return f"Could not read the monitor layout.\n{(err or out).strip()[:300]}"
    return out.strip()


def screenshot(monitor: int = 0) -> tuple[bytes | None, str]:
    """Capture the screen. Returns (png_bytes, error_message).

    Zero means every monitor in one image; one and up pick a single screen.
    """
    tmp = Path(tempfile.gettempdir()) / f"tgclaude-shot-{os.getpid()}-{int(time.time())}.png"
    try:
        if IS_WINDOWS:
            script = WINDOWS_SHOT.replace("{path}", str(tmp))
            script = script.replace("{monitor}", str(int(monitor)))
            code, _, err = _powershell(script, timeout=40)
            if code != 0 and not tmp.exists():
                return None, (
                    "Screenshot failed.\n"
                    "This works only when the bot runs in your own logged-in desktop "
                    "session. A service set to 'run whether user is logged on or not' "
                    "has no screen to capture.\n"
                    f"{err[:300]}"
                )

        elif IS_MAC:
            code, _, err = _run(["screencapture", "-x", "-t", "png", str(tmp)], timeout=40)
            if code != 0 and not tmp.exists():
                return None, (
                    "Screenshot failed.\n"
                    "macOS needs Screen Recording permission for whatever launched the "
                    "bot: System Settings -> Privacy & Security -> Screen Recording. "
                    "Add Terminal (or Python), then restart the bot.\n"
                    f"{err[:300]}"
                )

        elif IS_LINUX:
            if not os.environ.get("DISPLAY") and not os.environ.get("WAYLAND_DISPLAY"):
                return None, (
                    "No display found (DISPLAY and WAYLAND_DISPLAY are both unset).\n"
                    "A background service does not inherit your graphical session. Add "
                    "Environment=DISPLAY=:0 to the systemd unit, or run the bot from a "
                    "terminal inside your desktop session."
                )
            tried = []
            for name, template in LINUX_SHOT_TOOLS:
                if not shutil.which(name):
                    tried.append(name)
                    continue
                code, _, err = _run([p.replace("{path}", str(tmp)) for p in template], timeout=40)
                if code == 0 and tmp.exists() and tmp.stat().st_size:
                    break
                tried.append(f"{name} (failed: {err[:80]})")
            else:
                return None, (
                    "No working screenshot tool found. Install one, e.g.:\n"
                    "  sudo apt install gnome-screenshot\n"
                    "  sudo apt install scrot\n"
                    f"Tried: {', '.join(tried)}"
                )
        else:
            return None, f"Screenshots are not supported on {sys.platform}."

        if not tmp.exists() or not tmp.stat().st_size:
            return None, "The screenshot tool ran but produced no image."
        return tmp.read_bytes(), ""

    except OSError as exc:
        return None, f"Screenshot failed: {exc}"
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


# --------------------------------------------------------------------------
# System summary
# --------------------------------------------------------------------------


def _uptime_seconds() -> float | None:
    if IS_LINUX:
        try:
            return float(Path("/proc/uptime").read_text().split()[0])
        except (OSError, ValueError, IndexError):
            return None
    if IS_MAC:
        code, out, _ = _run(["sysctl", "-n", "kern.boottime"])
        if code == 0 and "sec =" in out:
            try:
                boot = int(out.split("sec =")[1].split(",")[0].strip())
                return time.time() - boot
            except (ValueError, IndexError):
                return None
    return None


def _memory() -> tuple[int, int] | None:
    """Returns (used_bytes, total_bytes)."""
    if IS_LINUX:
        try:
            info = {}
            for line in Path("/proc/meminfo").read_text().splitlines():
                key, _, rest = line.partition(":")
                info[key] = int(rest.strip().split()[0]) * 1024
            total = info.get("MemTotal")
            avail = info.get("MemAvailable", info.get("MemFree"))
            if total and avail is not None:
                return total - avail, total
        except (OSError, ValueError, IndexError):
            return None
    if IS_MAC:
        code, out, _ = _run(["sysctl", "-n", "hw.memsize"])
        if code != 0:
            return None
        try:
            total = int(out)
        except ValueError:
            return None
        code, vm, _ = _run(["vm_stat"])
        if code != 0:
            return None
        pages, page_size = {}, 4096
        for line in vm.splitlines():
            if "page size of" in line:
                try:
                    page_size = int(line.split("page size of")[1].split()[0])
                except (ValueError, IndexError):
                    pass
                continue
            key, _, rest = line.partition(":")
            digits = rest.strip().rstrip(".")
            if digits.isdigit():
                pages[key.strip()] = int(digits)
        free = sum(pages.get(k, 0) for k in ("Pages free", "Pages inactive", "Pages speculative"))
        return total - free * page_size, total
    return None


def _cpu_percent() -> float | None:
    """A rough busy percentage, sampled over a short interval on Linux."""
    if IS_LINUX:
        def sample() -> tuple[int, int] | None:
            try:
                fields = [int(x) for x in Path("/proc/stat").read_text().split("\n")[0].split()[1:]]
            except (OSError, ValueError, IndexError):
                return None
            return sum(fields), fields[3] + (fields[4] if len(fields) > 4 else 0)

        first = sample()
        if first is None:
            return None
        time.sleep(0.35)
        second = sample()
        if second is None:
            return None
        total_delta = second[0] - first[0]
        idle_delta = second[1] - first[1]
        if total_delta <= 0:
            return None
        return max(0.0, min(100.0, 100.0 * (1 - idle_delta / total_delta)))
    return None


def _windows_facts() -> dict:
    script = (
        "$os=Get-CimInstance Win32_OperatingSystem;"
        "$cpu=(Get-CimInstance Win32_Processor|Measure-Object -Property LoadPercentage"
        " -Average).Average;"
        "$bat=Get-CimInstance Win32_Battery|Select-Object -First 1;"
        "[pscustomobject]@{"
        "uptime_seconds=((Get-Date)-$os.LastBootUpTime).TotalSeconds;"
        "mem_total_kb=$os.TotalVisibleMemorySize;"
        "mem_free_kb=$os.FreePhysicalMemory;"
        "cpu_percent=$cpu;"
        "battery_percent=$bat.EstimatedChargeRemaining;"
        "battery_charging=$(if($bat){$bat.BatteryStatus -ne 1}else{$null})"
        "}|ConvertTo-Json -Compress"
    )
    code, out, _ = _powershell(script)
    if code != 0 or not out:
        return {}
    try:
        data = json.loads(out)
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _battery_line() -> str | None:
    if IS_MAC:
        code, out, _ = _run(["pmset", "-g", "batt"])
        if code == 0 and "%" in out:
            for line in out.splitlines():
                if "%" in line:
                    pct = line.split("%")[0].split()[-1]
                    charging = "AC Power" in out or "charging" in line
                    return f"{pct}% ({'charging' if charging else 'on battery'})"
    if IS_LINUX:
        base = Path("/sys/class/power_supply")
        if base.is_dir():
            for entry in sorted(base.glob("BAT*")):
                try:
                    pct = (entry / "capacity").read_text().strip()
                    status = (entry / "status").read_text().strip().lower()
                    return f"{pct}% ({status})"
                except OSError:
                    continue
    return None


def system_report(work_dir: str | None = None) -> str:
    """A short, human-readable summary of the machine's current state."""
    lines = [f"{socket.gethostname()} - {platform.system()} {platform.release()}"]

    facts = _windows_facts() if IS_WINDOWS else {}

    uptime = facts.get("uptime_seconds") if IS_WINDOWS else _uptime_seconds()
    if uptime:
        lines.append(f"Uptime: {human_duration(float(uptime))}")

    if IS_WINDOWS:
        cpu = facts.get("cpu_percent")
        if cpu is not None:
            lines.append(f"CPU: {float(cpu):.0f}%")
    else:
        cpu = _cpu_percent()
        parts = []
        if cpu is not None:
            parts.append(f"{cpu:.0f}%")
        try:
            load = os.getloadavg()
            parts.append(f"load {load[0]:.2f} {load[1]:.2f} {load[2]:.2f}")
        except (OSError, AttributeError):
            pass
        if parts:
            lines.append("CPU: " + ", ".join(parts))

    if IS_WINDOWS:
        total_kb, free_kb = facts.get("mem_total_kb"), facts.get("mem_free_kb")
        if total_kb and free_kb is not None:
            total, used = int(total_kb) * 1024, (int(total_kb) - int(free_kb)) * 1024
            lines.append(
                f"Memory: {human_bytes(used)} / {human_bytes(total)} "
                f"({100 * used / total:.0f}%)"
            )
    else:
        mem = _memory()
        if mem:
            used, total = mem
            lines.append(
                f"Memory: {human_bytes(used)} / {human_bytes(total)} "
                f"({100 * used / total:.0f}%)"
            )

    target = work_dir if work_dir and Path(work_dir).is_dir() else str(Path.home())
    try:
        usage = shutil.disk_usage(target)
        lines.append(
            f"Disk ({target}): {human_bytes(usage.free)} free of {human_bytes(usage.total)}"
        )
    except OSError:
        pass

    if IS_WINDOWS:
        pct = facts.get("battery_percent")
        if pct is not None:
            charging = facts.get("battery_charging")
            suffix = "" if charging is None else (" (charging)" if charging else " (on battery)")
            lines.append(f"Battery: {pct}%{suffix}")
    else:
        battery = _battery_line()
        if battery:
            lines.append(f"Battery: {battery}")

    if len(lines) == 1:
        lines.append("(no further details available on this platform)")
    return "\n".join(lines)


# --------------------------------------------------------------------------
# Processes
# --------------------------------------------------------------------------


def process_list(limit: int = 12) -> str:
    """The busiest processes, as a small text table."""
    if IS_WINDOWS:
        script = (
            f"Get-Process|Sort-Object CPU -Descending|Select-Object -First {limit} "
            "Name,CPU,WorkingSet|ConvertTo-Json -Compress"
        )
        code, out, err = _powershell(script)
        if code != 0 or not out:
            return f"Could not list processes.\n{err[:300]}"
        try:
            rows = json.loads(out)
        except ValueError:
            return f"Could not parse the process list.\n{out[:300]}"
        if isinstance(rows, dict):
            rows = [rows]
        lines = [f"{'CPU(s)':>8}  {'MEM':>8}  NAME"]
        for row in rows:
            cpu = row.get("CPU") or 0
            mem = row.get("WorkingSet") or 0
            lines.append(f"{float(cpu):8.1f}  {human_bytes(float(mem)):>8}  {row.get('Name', '?')}")
        return "\n".join(lines)

    cmd = (
        ["ps", "-Aro", "pcpu,pmem,comm"]          # BSD/macOS: -r sorts by CPU
        if IS_MAC
        else ["ps", "-eo", "pcpu,pmem,comm", "--sort=-pcpu"]
    )
    code, out, err = _run(cmd)
    if code != 0 or not out:
        return f"Could not list processes.\n{err[:300]}"
    rows = out.splitlines()
    header, body = rows[0], rows[1:limit + 1]
    return "\n".join([header] + body)


# --------------------------------------------------------------------------
# Opening things on the machine
# --------------------------------------------------------------------------


# A bare word like "spotify" or "notepad" is an application, not a URL. Kept
# to a plain token so it can never be anything but a program name.
APP_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+-]{0,60}$")

# Opening something is no use if it lands behind everything else, so the new
# window is pulled to the front. AppActivate is used rather than
# SetForegroundWindow because Windows lets it through the foreground lock.
FOCUS_SCRIPT = r"""
$pat = '{hint}'
$candidates = Get-Process -ErrorAction SilentlyContinue |
    Where-Object { $_.MainWindowHandle -ne 0 }
$proc = $candidates |
    Where-Object { $_.ProcessName -like "*$pat*" -or $_.MainWindowTitle -like "*$pat*" } |
    Sort-Object StartTime -Descending -ErrorAction SilentlyContinue |
    Select-Object -First 1
if (-not $proc) {
    $proc = $candidates |
        Sort-Object StartTime -Descending -ErrorAction SilentlyContinue |
        Select-Object -First 1
}
if ($proc) {
    $shell = New-Object -ComObject WScript.Shell
    $null = $shell.AppActivate($proc.Id)
    Write-Output $proc.ProcessName
}
"""


def focus_hint(target: str) -> str:
    """A word likely to appear in the window title or process name."""
    parsed = urllib.parse.urlsplit(target)
    if parsed.scheme in ("http", "https") and parsed.hostname:
        parts = [p for p in parsed.hostname.split(".") if p not in ("www", "com", "org", "net", "co", "il")]
        return parts[0] if parts else parsed.hostname
    return Path(target).stem or target


def focus_window(hint: str) -> str:
    """Bring a matching window to the front. Returns the process name, or ""."""
    if not IS_WINDOWS:
        return ""
    safe_hint = re.sub(r"[^A-Za-z0-9 ._-]", "", hint)[:40]
    code, out, _ = _powershell(FOCUS_SCRIPT.replace("{hint}", safe_hint), timeout=25)
    return out.strip().splitlines()[-1] if code == 0 and out.strip() else ""


def launch_app(name: str) -> tuple[bool, str]:
    """Start an installed application by name."""
    if not APP_NAME_RE.match(name):
        return False, f"Not a URL, a file, or an application name:\n{name}"
    if IS_WINDOWS:
        code, _, err = _powershell(
            f"Start-Process -FilePath {ps_quote(name)} -ErrorAction Stop", timeout=25
        )
    elif IS_MAC:
        code, _, err = _run(["open", "-a", name], timeout=25)
    else:
        if not shutil.which(name):
            return False, f"No such application: {name}"
        subprocess.Popen([name], **_no_window_kwargs())
        code, err = 0, ""
    if code != 0:
        return False, (
            f"Could not start '{name}'.\n"
            "Check the spelling, or send the full path to its .exe instead.\n"
            f"{err[:200]}"
        )
    return True, ""


def open_target(target: str) -> tuple[bool, str]:
    """Open a URL or a local file with whatever the OS uses by default.

    Deliberately narrow: an http/https URL, a bare domain, or a path that
    already exists. Nothing is passed through a shell, and any other scheme
    (file:, javascript:, custom handlers) is refused - this runs unattended,
    so the set of things it can be talked into doing stays small.
    """
    target = target.strip().strip('"').strip("'")
    if not target:
        return False, "Usage: /open <url or path>\nFor example: /open github.com"

    parsed = urllib.parse.urlsplit(target)

    if parsed.scheme in ("http", "https"):
        opened = target
    elif parsed.scheme and parsed.scheme not in ("http", "https"):
        # A drive letter parses as a scheme on Windows (c:\...), so let a real
        # path through and refuse everything else.
        candidate = Path(os.path.expanduser(target))
        if len(parsed.scheme) == 1 and candidate.exists():
            opened = str(candidate.resolve())
        else:
            return False, f"Refusing to open '{parsed.scheme}:' links. Use http, https, or a file path."
    else:
        candidate = Path(os.path.expanduser(target))
        if candidate.exists():
            opened = str(candidate.resolve())
        elif "." in target and " " not in target:
            opened = "https://" + target   # a bare domain like github.com
        else:
            started, problem = launch_app(target)
            if not started:
                return False, problem
            focused = focus_window(target)
            return True, (
                f"Opened {target} on {socket.gethostname()}"
                + (f" and brought {focused} to the front." if focused else ".")
            )

    try:
        if IS_WINDOWS:
            os.startfile(opened)  # type: ignore[attr-defined]  # noqa: S606
        elif IS_MAC:
            subprocess.Popen(["open", opened], **_no_window_kwargs())
        else:
            if not shutil.which("xdg-open"):
                return False, "xdg-open is not installed, so nothing can be opened here."
            subprocess.Popen(["xdg-open", opened], **_no_window_kwargs())
    except OSError as exc:
        return False, f"Could not open it: {exc}"

    # Give the window a moment to exist before reaching for it.
    time.sleep(2)
    focused = focus_window(focus_hint(target))

    front = f"\n\n{focused} is in front now." if focused else ""
    return True, (
        f"Opened on {socket.gethostname()}:\n{opened}{front}\n\n"
        "If the screen is locked it is waiting behind the lock screen - "
        "/screenshot will show you."
    )


# --------------------------------------------------------------------------
# Remote control: media, volume, windows, clipboard, files
# --------------------------------------------------------------------------

# SendKeys maps these character codes onto the keyboard's media keys, which is
# the only way to drive whatever happens to be playing without knowing which
# player it is.
MEDIA_KEYS = {
    "playpause": 179,
    "next": 176,
    "previous": 177,
    "stop": 178,
    "mute": 173,
    "volumedown": 174,
    "volumeup": 175,
}

# playerctl speaks MPRIS, which every Linux player worth using implements.
LINUX_MEDIA = {
    "playpause": "play-pause",
    "next": "next",
    "previous": "previous",
    "stop": "stop",
}

MAC_MEDIA = {
    "playpause": 16,   # NX_KEYTYPE_PLAY
    "next": 17,
    "previous": 18,
}


def press_media(action: str, times: int = 1) -> tuple[bool, str]:
    """Press a media or volume key `times` times."""
    if action not in MEDIA_KEYS:
        return False, f"Unknown media action: {action}"

    if IS_WINDOWS:
        code = MEDIA_KEYS[action]
        script = (
            "$w = New-Object -ComObject WScript.Shell; "
            f"1..{int(times)} | ForEach-Object {{ $w.SendKeys([char]{code}); Start-Sleep -Milliseconds 40 }}"
        )
        status, _, err = _powershell(script, timeout=25)
        return (status == 0), (err[:200] if status else "")

    if IS_MAC:
        if action in MAC_MEDIA:
            key = MAC_MEDIA[action]
            status, _, err = _run([
                "osascript", "-e",
                f'tell application "System Events" to key code {key}',
            ])
            return (status == 0), (err[:200] if status else "")
        step = {"volumeup": "+10", "volumedown": "-10"}.get(action)
        if step:
            status, _, err = _run([
                "osascript", "-e",
                f"set volume output volume (output volume of (get volume settings) {step[0]} {step[1:]})",
            ])
            return (status == 0), (err[:200] if status else "")
        if action == "mute":
            status, _, err = _run(["osascript", "-e", "set volume with output muted"])
            return (status == 0), (err[:200] if status else "")
        return False, f"{action} is not supported on macOS here."

    if action in LINUX_MEDIA:
        if not shutil.which("playerctl"):
            return False, "playerctl is not installed (sudo apt install playerctl)."
        status, _, err = _run(["playerctl", LINUX_MEDIA[action]])
        return (status == 0), (err[:200] if status else "")
    if not shutil.which("amixer"):
        return False, "amixer is not installed, so volume cannot be changed here."
    arg = {"volumeup": "5%+", "volumedown": "5%-", "mute": "toggle"}[action]
    status, _, err = _run(["amixer", "-q", "set", "Master", arg])
    return (status == 0), (err[:200] if status else "")


def lock_screen() -> tuple[bool, str]:
    """Lock the session, leaving everything running behind it."""
    if IS_WINDOWS:
        code, _, err = _run(["rundll32.exe", "user32.dll,LockWorkStation"])
    elif IS_MAC:
        code, _, err = _run([
            "osascript", "-e",
            'tell application "System Events" to keystroke "q" using {control down, command down}',
        ])
    elif shutil.which("loginctl"):
        code, _, err = _run(["loginctl", "lock-session"])
    else:
        return False, "No way to lock the screen on this system."
    return (code == 0), (err[:200] if code else "")


def list_windows(limit: int = 20) -> str:
    """The applications with a visible window, as they appear on the taskbar."""
    if IS_WINDOWS:
        script = (
            "Get-Process -ErrorAction SilentlyContinue | "
            "Where-Object { $_.MainWindowTitle -ne '' } | "
            f"Select-Object -First {int(limit)} | "
            "ForEach-Object { $_.ProcessName + '  |  ' + $_.MainWindowTitle }"
        )
        code, out, err = _powershell(script)
        if code != 0:
            return f"Could not list windows.\n{err[:200]}"
        return out or "Nothing has a window open right now."

    if IS_MAC:
        code, out, _ = _run([
            "osascript", "-e",
            'tell application "System Events" to get name of every process whose visible is true',
        ])
        return out.replace(", ", "\n") if code == 0 and out else "Could not list windows."

    if shutil.which("wmctrl"):
        code, out, _ = _run(["wmctrl", "-l"])
        if code == 0:
            return "\n".join(out.splitlines()[:limit]) or "No windows open."
    return "Install wmctrl to list windows here (sudo apt install wmctrl)."


def close_app(name: str) -> tuple[bool, str]:
    """Ask an application to close, the same way clicking its X would."""
    if not APP_NAME_RE.match(name):
        return False, f"Not an application name: {name}"

    if IS_WINDOWS:
        script = (
            f"$p = Get-Process -Name {ps_quote(name)} -ErrorAction SilentlyContinue; "
            "if (-not $p) { Write-Output 'NOTRUNNING'; exit 0 }; "
            "$n = 0; $p | ForEach-Object { if ($_.CloseMainWindow()) { $n++ } }; "
            "Write-Output $n"
        )
        code, out, err = _powershell(script)
        if code != 0:
            return False, f"Could not close {name}.\n{err[:200]}"
        if out.strip() == "NOTRUNNING":
            return False, f"{name} is not running."
        return True, f"Asked {name} to close ({out.strip()} window(s))."

    if IS_MAC:
        code, _, err = _run(["osascript", "-e", f'tell application "{name}" to quit'])
        return (code == 0), (f"Closed {name}." if code == 0 else err[:200])

    code, _, err = _run(["pkill", "-TERM", "-x", name])
    return (code == 0), (f"Closed {name}." if code == 0 else f"{name} is not running.")


def clipboard_get() -> tuple[bool, str]:
    if IS_WINDOWS:
        code, out, err = _powershell("Get-Clipboard -Raw")
    elif IS_MAC:
        code, out, err = _run(["pbpaste"])
    elif shutil.which("xclip"):
        code, out, err = _run(["xclip", "-selection", "clipboard", "-o"])
    else:
        return False, "Install xclip to read the clipboard here."
    if code != 0:
        return False, f"Could not read the clipboard.\n{err[:200]}"
    return True, out or "(the clipboard is empty)"


def clipboard_set(text: str) -> tuple[bool, str]:
    if IS_WINDOWS:
        code, _, err = _powershell(f"Set-Clipboard -Value {ps_quote(text)}")
    elif IS_MAC:
        code, err = _pipe_into(["pbcopy"], text)
    elif shutil.which("xclip"):
        code, err = _pipe_into(["xclip", "-selection", "clipboard"], text)
    else:
        return False, "Install xclip to set the clipboard here."
    if code != 0:
        return False, f"Could not set the clipboard.\n{err[:200]}"
    return True, "Copied to the clipboard there."


def _pipe_into(cmd: list[str], text: str) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            cmd, input=text, text=True, capture_output=True, timeout=15,
            **_no_window_kwargs(),
        )
        return proc.returncode, proc.stderr.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)


def list_dir(path: str, limit: int = 60) -> tuple[bool, str]:
    """A directory listing, folders first, with sizes."""
    target = Path(os.path.expanduser(path)).expanduser()
    if not target.is_absolute():
        return False, f"Give a full path.\n{target}"
    if not target.exists():
        return False, f"No such folder:\n{target}"
    if target.is_file():
        return True, f"{target.name}  {human_bytes(target.stat().st_size)}\n(that is a file, not a folder)"

    try:
        entries = sorted(target.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
    except OSError as exc:
        return False, f"Could not read it: {exc}"

    lines = [str(target), ""]
    for entry in entries[:limit]:
        try:
            if entry.is_dir():
                lines.append(f"[DIR]  {entry.name}")
            else:
                lines.append(f"{human_bytes(entry.stat().st_size):>8}  {entry.name}")
        except OSError:
            lines.append(f"       {entry.name}  (unreadable)")
    if len(entries) > limit:
        lines.append(f"... and {len(entries) - limit} more")
    if len(entries) == 0:
        lines.append("(empty)")
    return True, "\n".join(lines)


# --------------------------------------------------------------------------
# Staying awake on demand
# --------------------------------------------------------------------------

# Windows releases a sleep block when the thread that asked for it ends, so
# the request is held by a thread that stays alive until it is told to stop.
# This leaves the machine's own power settings untouched: sleep behaves
# normally again the moment the block is released, or if the bot stops.
ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001

_awake_lock = threading.Lock()
_awake_release: threading.Event | None = None
_awake_process: subprocess.Popen | None = None


def awake_state() -> bool:
    with _awake_lock:
        if IS_WINDOWS:
            return _awake_release is not None
        return _awake_process is not None and _awake_process.poll() is None


def _hold_awake_windows(release: threading.Event) -> None:
    import ctypes

    try:
        ctypes.windll.kernel32.SetThreadExecutionState(  # type: ignore[attr-defined]
            ES_CONTINUOUS | ES_SYSTEM_REQUIRED
        )
        release.wait()
    finally:
        try:
            ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS)  # type: ignore[attr-defined]
        except OSError:
            pass


def keep_awake(on: bool) -> tuple[bool, str]:
    """Hold the machine awake, or let it sleep normally again."""
    global _awake_release, _awake_process

    with _awake_lock:
        already = (_awake_release is not None) if IS_WINDOWS else (
            _awake_process is not None and _awake_process.poll() is None
        )

        if on and already:
            return True, "Already staying awake."
        if not on and not already:
            return True, "Sleep is already back to normal."

        if on:
            if IS_WINDOWS:
                release = threading.Event()
                threading.Thread(
                    target=_hold_awake_windows, args=(release,), daemon=True
                ).start()
                _awake_release = release
            else:
                cmd = (
                    ["caffeinate", "-i"] if IS_MAC
                    else ["systemd-inhibit", "--what=idle:sleep", "--mode=block",
                          "sleep", "infinity"]
                )
                if not shutil.which(cmd[0]):
                    return False, f"{cmd[0]} is not available, so sleep cannot be held off here."
                try:
                    _awake_process = subprocess.Popen(
                        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        **_no_window_kwargs(),
                    )
                except OSError as exc:
                    return False, f"Could not hold off sleep: {exc}"
            return True, (
                "Staying awake. I will keep answering until you turn this off, "
                "the machine restarts, or the bot stops.\n"
                "Your power settings are untouched."
            )

        if IS_WINDOWS:
            if _awake_release is not None:
                _awake_release.set()
                _awake_release = None
        elif _awake_process is not None:
            _awake_process.terminate()
            _awake_process = None
        return True, (
            "Sleep is back to normal. Once the machine sleeps I stop answering "
            "until you wake it yourself."
        )


def cpu_percent() -> float | None:
    """Current CPU load as a percentage, on any platform."""
    if IS_WINDOWS:
        value = _windows_facts().get("cpu_percent")
        try:
            return float(value) if value is not None else None
        except (TypeError, ValueError):
            return None
    return _cpu_percent()


def disk_free_bytes(path: str) -> int | None:
    target = path if Path(path).is_dir() else str(Path.home())
    try:
        return shutil.disk_usage(target).free
    except OSError:
        return None


def process_running(name: str) -> bool | None:
    """Is a process by this name running? None if we could not tell."""
    if not APP_NAME_RE.match(name):
        return None
    if IS_WINDOWS:
        code, out, _ = _powershell(
            f"if (Get-Process -Name {ps_quote(name)} -ErrorAction SilentlyContinue) "
            "{ 'YES' } else { 'NO' }"
        )
        if code != 0:
            return None
        return out.strip().endswith("YES")
    code, out, _ = _run(["pgrep", "-x", name])
    if code not in (0, 1):
        return None
    return code == 0


def normalize_mac(mac: str) -> str | None:
    """Reduce a MAC in any common notation to twelve lower-case hex digits."""
    digits = re.sub(r"[^0-9a-fA-F]", "", mac)
    return digits.lower() if len(digits) == 12 else None


def magic_packet(mac: str) -> bytes | None:
    """The Wake-on-LAN payload: six 0xFF bytes, then the MAC sixteen times."""
    clean = normalize_mac(mac)
    if clean is None:
        return None
    return b"\xff" * 6 + bytes.fromhex(clean) * 16


def wake_on_lan(mac: str, broadcast: str = "255.255.255.255") -> tuple[bool, str]:
    """Send a wake packet to a sleeping machine on this network.

    Only useful from a machine that is itself awake - which is the whole point
    of running this from a second device that never sleeps.
    """
    packet = magic_packet(mac)
    if packet is None:
        return False, (
            f"That is not a MAC address:\n{mac}\n"
            "It should be twelve hex digits, like  A1:B2:C3:D4:E5:F6"
        )

    sent_to = []
    # Port 9 is the usual one, but some hardware only listens on 7.
    for port in (9, 7):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                sock.sendto(packet, (broadcast, port))
            sent_to.append(port)
        except OSError as exc:
            log_detail = f"port {port}: {exc}"
            if not sent_to:
                return False, f"Could not send the wake packet ({log_detail})."
    return True, (
        f"Wake packet sent to {normalize_mac(mac)} on {broadcast} "
        f"(port{'s' if len(sent_to) > 1 else ''} {', '.join(map(str, sent_to))}).\n"
        "It only works if that machine is asleep on this same network."
    )


def hibernation_enabled() -> bool | None:
    """Is hibernate among the states this machine offers? None if unknown."""
    if not IS_WINDOWS:
        return None
    code, out, _ = _run(["powercfg", "/a"])
    if code != 0 or not out:
        return None
    # `powercfg /a` lists what is available first, then what is not, so only
    # the text before the "not available" heading counts as offered.
    available = out.split("The following sleep states are not available")[0]
    return "hibernate" in available.lower()


def sleep_now() -> tuple[bool, str]:
    """Put the machine to sleep immediately. Never shuts down."""
    if IS_WINDOWS:
        # SetSuspendState blocks until the machine resumes, so it is started
        # and left alone rather than waited on - waiting would look like a
        # hang for however long the machine stays asleep.
        script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "[System.Windows.Forms.Application]::SetSuspendState('Suspend', $false, $false)"
        )
        try:
            subprocess.Popen(
                [
                    "powershell", "-NoProfile", "-NonInteractive",
                    "-ExecutionPolicy", "Bypass", "-Command", script,
                ],
                **_no_window_kwargs(),
            )
        except OSError as exc:
            return False, f"Could not sleep: {exc}"

        note = ""
        # Windows quietly turns a sleep request into hibernation when
        # hibernation is enabled - and a hibernated machine powers down its
        # network card, so Wake-on-LAN stops working.
        if hibernation_enabled():
            note = (
                "\n\nNote: hibernation is enabled, so Windows may hibernate instead "
                "of sleeping. Wake-on-LAN usually does not work from hibernation.\n"
                "To force real sleep, run as administrator:  powercfg /hibernate off"
            )
        return True, (
            "Going to sleep. I cannot answer again until you wake it yourself." + note
        )

    if IS_MAC:
        code, _, err = _run(["pmset", "sleepnow"])
    elif shutil.which("systemctl"):
        code, _, err = _run(["systemctl", "suspend"])
    else:
        return False, "No way to sleep this machine from here."
    if code != 0:
        return False, f"Could not sleep: {err[:200]}"
    return True, "Going to sleep. I cannot answer again until you wake it yourself."


# --------------------------------------------------------------------------
# Waking on a timer: the machine as its own alarm clock
# --------------------------------------------------------------------------

# The sleep and wake settings live under these two GUIDs. powercfg has no
# friendly alias for the wake-timer switch, so the raw ones it is.
_SUB_SLEEP = "238c9fa8-0aad-41ed-83f4-97be242c8f20"
_ALLOW_WAKE_TIMERS = "bd3b718a-0680-4d9d-8ab2-e1d2b4ac806d"

# Held so the timer is not closed the moment the arming call returns - a
# closed handle is a cancelled alarm.
_wake_timer_handle: int | None = None


def wake_timers_allowed() -> bool | None:
    """Is the machine allowed to wake itself on a timer? None if unknown.

    Windows ignores wake timers entirely when this is off, so an alarm that
    was set perfectly still never fires.
    """
    if not IS_WINDOWS:
        return None
    code, out, _ = _run(
        ["powercfg", "/query", "SCHEME_CURRENT", _SUB_SLEEP, _ALLOW_WAKE_TIMERS]
    )
    if code != 0 or not out:
        return None
    match = re.search(r"Current AC Power Setting Index:\s*(0x[0-9a-fA-F]+)", out)
    if not match:
        return None
    # 0 is off, 1 is on, 2 is "important wake timers only" - which still lets
    # a scheduled task through but not a plain waitable timer.
    return int(match.group(1), 16) == 1


WAKE_TIMERS_FIX = (
    "Windows is set to ignore wake timers, so the machine will not get up on "
    "its own.\nTurn it on: Control Panel > Power Options > Change plan settings "
    "> Change advanced power settings > Sleep > Allow wake timers > Enable.\n"
    "Or run this in PowerShell:\n"
    f"powercfg /setacvalueindex SCHEME_CURRENT {_SUB_SLEEP} {_ALLOW_WAKE_TIMERS} 1\n"
    "powercfg /setactive SCHEME_CURRENT"
)


def arm_wake_timer(seconds: int) -> tuple[bool, str]:
    """Ask Windows to resume this machine in `seconds`.

    A waitable timer created with the resume flag wakes the machine from
    sleep. It belongs to this process, so it disappears if the bot stops -
    which is what you want: no alarm outlives the thing that set it.
    """
    global _wake_timer_handle

    if seconds < 1:
        return False, "A wake timer needs a positive number of seconds."
    if not IS_WINDOWS:
        return False, "Waking on a timer is only wired up for Windows here."

    import ctypes

    cancel_wake_timer()
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    kernel32.CreateWaitableTimerW.restype = ctypes.c_void_p
    kernel32.CreateWaitableTimerW.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p,
    ]
    kernel32.SetWaitableTimer.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_longlong), ctypes.c_long,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
    ]

    handle = kernel32.CreateWaitableTimerW(None, True, None)
    if not handle:
        return False, f"Could not create the wake timer (error {kernel32.GetLastError()})."

    # Negative means "relative to now", counted in 100-nanosecond ticks.
    due = ctypes.c_longlong(-int(seconds) * 10_000_000)
    armed = kernel32.SetWaitableTimer(handle, ctypes.byref(due), 0, None, None, True)
    if not armed:
        error = kernel32.GetLastError()
        kernel32.CloseHandle(ctypes.c_void_p(handle))
        return False, f"Could not set the wake timer (error {error})."

    _wake_timer_handle = handle
    note = "" if wake_timers_allowed() is not False else "\n\n" + WAKE_TIMERS_FIX
    return True, f"The machine will wake itself in {human_duration(seconds)}." + note


def cancel_wake_timer() -> bool:
    """Drop any alarm we set. True if there was one to drop."""
    global _wake_timer_handle
    if _wake_timer_handle is None:
        return False

    import ctypes

    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    handle = ctypes.c_void_p(_wake_timer_handle)
    kernel32.CancelWaitableTimer(handle)
    kernel32.CloseHandle(handle)
    _wake_timer_handle = None
    return True


def pid_alive(pid: int) -> bool:
    """Is a process with this id running right now?

    Deliberately not os.kill(pid, 0): on Windows that call does not test a
    process, it terminates it.
    """
    if pid <= 0:
        return False
    if IS_WINDOWS:
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            got = kernel32.GetExitCodeProcess(ctypes.c_void_p(handle), ctypes.byref(code))
            return bool(got) and code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # somebody else's process, but it is there
    except OSError:
        return False
    return True


# --------------------------------------------------------------------------
# A standing wake schedule, kept by Windows rather than by this process
# --------------------------------------------------------------------------

# A waitable timer dies with the process that set it, so it cannot help after
# a reboot, a crash, or a sleep nobody armed. A scheduled task outlives all
# three: Windows wakes the machine whether or not the bot was ready for it.
WAKE_TASK_NAME = "ClaudeBotWakeCheck"


def install_wake_schedule(
    minutes: int,
    start_minutes: int | None = None,
    window_minutes: int | None = None,
) -> tuple[bool, str]:
    """Have Windows wake this machine every `minutes`.

    With a start and a window it repeats daily inside those hours only, which
    is how the machine is left alone at night. Without them it repeats around
    the clock.
    """
    if not IS_WINDOWS:
        return False, "A standing wake schedule is only wired up for Windows here."
    if minutes < 1:
        return False, "A wake schedule needs a positive number of minutes."

    windowed = start_minutes is not None and window_minutes is not None
    if windowed and window_minutes < minutes:
        return False, (
            f"The waking hours are only {window_minutes} minutes long, which is "
            f"shorter than the {minutes} minute interval. Widen one or the other."
        )

    if windowed:
        when = (
            f"-Daily -At ([datetime]::Today.AddMinutes({int(start_minutes)})) "
            f"-RepetitionDuration (New-TimeSpan -Minutes {int(window_minutes)}) "
        )
    else:
        when = (
            "-Once -At (Get-Date).AddMinutes(1) "
            "-RepetitionDuration (New-TimeSpan -Days 3650) "
        )

    # The task does nothing on purpose. Waking the machine is the whole job;
    # the bot is already running and notices the wake by itself.
    script = (
        "$action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument '/c exit'; "
        "$trigger = New-ScheduledTaskTrigger " + when
        + f"-RepetitionInterval (New-TimeSpan -Minutes {int(minutes)}); "
        "$settings = New-ScheduledTaskSettingsSet -WakeToRun -AllowStartIfOnBatteries "
        "-DontStopIfGoingOnBatteries -StartWhenAvailable "
        "-ExecutionTimeLimit (New-TimeSpan -Minutes 1); "
        f"Register-ScheduledTask -TaskName {ps_quote(WAKE_TASK_NAME)} -Action $action "
        "-Trigger $trigger -Settings $settings -Force | Out-Null; 'OK'"
    )
    code, out, err = _powershell(script, timeout=60)
    if code != 0 or "OK" not in out:
        detail = (err or out).strip()[:300]
        return False, f"Could not create the wake schedule:\n{detail}"

    note = "" if wake_timers_allowed() is not False else "\n\n" + WAKE_TIMERS_FIX
    if not windowed:
        return True, (
            f"Windows will now wake this machine every {minutes} minutes, around "
            "the clock.\nIt survives a restart, a crash, and a sleep nobody armed."
            + note
        )

    # Naming only one of the two windows invites reading it as the other, so
    # both are spelled out and labelled.
    first = f"{start_minutes // 60:02d}:{start_minutes % 60:02d}"
    end = (start_minutes + window_minutes) % (24 * 60)
    last = f"{end // 60:02d}:{end % 60:02d}"
    return True, (
        f"Awake hours: {first} to {last}. In those hours Windows wakes this "
        f"machine every {minutes} minutes.\n"
        f"Asleep: {last} to {first}. It is not woken at all then.\n"
        "This survives a restart, a crash, and a sleep nobody armed." + note
    )


def next_wake_time() -> str | None:
    """When the standing schedule will next wake the machine, as HH:MM.

    "Some time in the next hour" is not an answer anyone can plan around, and
    Task Scheduler already knows the exact minute.
    """
    if not IS_WINDOWS:
        return None
    code, out, _ = _powershell(
        f"$t = Get-ScheduledTask -TaskName {ps_quote(WAKE_TASK_NAME)} "
        "-ErrorAction SilentlyContinue; "
        "if ($t) { ($t | Get-ScheduledTaskInfo).NextRunTime.ToString('HH:mm') }",
        timeout=40,
    )
    when = out.strip().splitlines()[-1].strip() if out.strip() else ""
    return when if re.fullmatch(r"\d{2}:\d{2}", when) else None


def wake_schedule_minutes() -> int | None:
    """The interval of the standing schedule, or None when there is none."""
    if not IS_WINDOWS:
        return None
    script = (
        f"$t = Get-ScheduledTask -TaskName {ps_quote(WAKE_TASK_NAME)} "
        "-ErrorAction SilentlyContinue; "
        "if ($t) { $t.Triggers[0].Repetition.Interval } else { '' }"
    )
    code, out, _ = _powershell(script, timeout=30)
    if code != 0 or not out.strip():
        return None
    # Repetition intervals come back as ISO 8601 durations: PT30M, PT1H, P1D.
    match = re.search(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?", out.strip())
    if not match or not any(match.groups()):
        return None
    days, hours, mins = (int(g or 0) for g in match.groups())
    total = days * 24 * 60 + hours * 60 + mins
    return total or None


def remove_wake_schedule() -> tuple[bool, str]:
    """Take the standing schedule away again."""
    if not IS_WINDOWS:
        return False, "A standing wake schedule is only wired up for Windows here."
    script = (
        f"Unregister-ScheduledTask -TaskName {ps_quote(WAKE_TASK_NAME)} "
        "-Confirm:$false -ErrorAction SilentlyContinue; 'OK'"
    )
    code, out, err = _powershell(script, timeout=60)
    if code != 0 or "OK" not in out:
        return False, f"Could not remove the wake schedule:\n{(err or out).strip()[:300]}"
    return True, "The machine will no longer wake itself on a schedule."


def wake_sources() -> str:
    """What is allowed to wake this machine, and what woke it last.

    A machine that gets up on its own is usually blamed on the last thing
    that was set up, and it is usually something older.
    """
    if not IS_WINDOWS:
        return "Listing wake sources is only wired up for Windows here."

    parts = []

    code, out, _ = _run(["powercfg", "/lastwake"], timeout=20)
    last = out.strip() if code == 0 and out.strip() else ""
    parts.append("What woke it last:\n" + (last or "Windows did not record it."))

    # powercfg only knows the most recent wake. Windows keeps a longer record
    # in the event log, which is the only way to answer "why did it wake at
    # three in the morning" once the morning has come.
    code, out, _ = _powershell(
        "Get-WinEvent -FilterHashtable @{LogName='System';"
        "ProviderName='Microsoft-Windows-Power-Troubleshooter'} -MaxEvents 5 "
        "-ErrorAction SilentlyContinue | ForEach-Object { "
        "$s = ($_.Message -split \"`n\" | Select-String 'Wake Source') -join ' '; "
        "$_.TimeCreated.ToString('MM-dd HH:mm') + '  ' + $s.Trim() }",
        timeout=60,
    )
    history = out.strip() if code == 0 else ""
    if history:
        parts.append("Recent wakes Windows recorded:\n" + history)

    code, out, _ = _run(["powercfg", "/waketimers"], timeout=20)
    timers = out.strip() if code == 0 else ""
    if not timers or "no active wake timers" in timers.lower():
        parts.append("Wake timers set right now:\nNone.")
    else:
        parts.append("Wake timers set right now:\n" + timers)

    # powercfg only shows a timer once it is armed, which is usually just
    # before it fires. The durable answer is which tasks are allowed to wake
    # the machine at all, and that lives in Task Scheduler.
    code, out, _ = _powershell(
        "Get-ScheduledTask | Where-Object { $_.Settings.WakeToRun } | "
        "ForEach-Object { $_.TaskPath + $_.TaskName }",
        timeout=60,
    )
    tasks = out.strip() if code == 0 else ""
    parts.append(
        "Tasks allowed to wake it:\n" + (tasks if tasks else "None.")
    )

    code, out, _ = _run(["powercfg", "/devicequery", "wake_armed"], timeout=20)
    devices = out.strip() if code == 0 else ""
    if devices and "none" not in devices.lower():
        note = ""
        # Only worth saying when something on the desk is actually listed -
        # a network card is there because Wake-on-LAN was turned on, and
        # blaming the mouse for that only sends people looking in the wrong
        # place.
        if re.search(r"keyboard|mouse|touchpad|hid ", devices, re.I):
            note = "\n\nA mouse or keyboard here means a nudge of the desk wakes it too."
        elif re.search(r"ethernet|network|wi-?fi|wireless|gbe", devices, re.I):
            note = (
                "\n\nThe network card is on this list because Wake-on-LAN is enabled. "
                "It answers a wake packet, and on some cards other traffic too."
            )
        parts.append("Hardware allowed to wake it:\n" + devices + note)

    return "\n\n".join(parts)


# --------------------------------------------------------------------------
# A one-off alarm
# --------------------------------------------------------------------------

WAKE_ONCE_TASK = "ClaudeBotWakeAt"


def schedule_wake_at(minutes_from_now: int) -> tuple[bool, str]:
    """Have Windows wake this machine once, that many minutes from now.

    A scheduled task rather than a timer this process holds: the point is to
    survive whatever happens between now and then, a restart included.
    """
    if not IS_WINDOWS:
        return False, "A one-off wake alarm is only wired up for Windows here."
    if minutes_from_now < 1:
        return False, "Pick a time that has not passed yet."

    script = (
        f"$when = (Get-Date).AddMinutes({int(minutes_from_now)}); "
        "$action = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument '/c exit'; "
        "$trigger = New-ScheduledTaskTrigger -Once -At $when; "
        "$settings = New-ScheduledTaskSettingsSet -WakeToRun -AllowStartIfOnBatteries "
        "-DontStopIfGoingOnBatteries -StartWhenAvailable "
        "-ExecutionTimeLimit (New-TimeSpan -Minutes 1); "
        f"Register-ScheduledTask -TaskName {ps_quote(WAKE_ONCE_TASK)} -Action $action "
        "-Trigger $trigger -Settings $settings -Force | Out-Null; "
        "$when.ToString('HH:mm')"
    )
    code, out, err = _powershell(script, timeout=60)
    when = out.strip().splitlines()[-1] if out.strip() else ""
    if code != 0 or not re.fullmatch(r"\d{2}:\d{2}", when):
        return False, f"Could not set the alarm:\n{(err or out).strip()[:300]}"

    note = "" if wake_timers_allowed() is not False else "\n\n" + WAKE_TIMERS_FIX
    return True, f"Alarm set. The machine will wake itself at {when}." + note


def cancel_wake_at() -> tuple[bool, str]:
    """Take the one-off alarm away again."""
    if not IS_WINDOWS:
        return False, "A one-off wake alarm is only wired up for Windows here."
    code, out, err = _powershell(
        f"Unregister-ScheduledTask -TaskName {ps_quote(WAKE_ONCE_TASK)} "
        "-Confirm:$false -ErrorAction SilentlyContinue; 'OK'",
        timeout=60,
    )
    if code != 0 or "OK" not in out:
        return False, f"Could not clear the alarm:\n{(err or out).strip()[:300]}"
    return True, "The one-off alarm is gone."


# --------------------------------------------------------------------------
# Reaching files from a phone
# --------------------------------------------------------------------------

# Folders that hold thousands of files nobody is ever looking for from a chat.
SKIP_DIRS = {
    ".git", "__pycache__", "node_modules", ".venv", "venv", "env",
    "AppData", "Windows", "Program Files", "Program Files (x86)",
    "$Recycle.Bin", "System Volume Information", "Library", ".cache",
}

WALK_SECONDS = 20        # a phone is waiting; stop looking before it gives up
WALK_MAX_FILES = 200_000


def walk_files(roots: list[str], deadline: float | None = None):
    """Every file under these roots, skipping the folders nobody searches.

    Stops at a deadline rather than trying to be complete: a partial answer
    now beats a perfect one after the chat has timed out.
    """
    if deadline is None:
        deadline = time.time() + WALK_SECONDS
    seen = 0
    for root in roots:
        base = Path(os.path.expanduser(root))
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base, onerror=lambda e: None):
            dirnames[:] = [
                d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
            ]
            for name in filenames:
                yield Path(dirpath) / name
                seen += 1
                if seen >= WALK_MAX_FILES:
                    return
            if time.time() > deadline:
                return


def find_files(needle: str, roots: list[str], limit: int = 40) -> list[Path]:
    """Files whose name contains this text, nearest match first."""
    wanted = needle.strip().lower()
    if not wanted:
        return []
    hits: list[Path] = []
    for path in walk_files(roots):
        if wanted in path.name.lower():
            hits.append(path)
            if len(hits) >= limit:
                break
    # An exact name beats something that merely contains it.
    hits.sort(key=lambda p: (p.name.lower() != wanted, len(p.name)))
    return hits


def recent_files(roots: list[str], limit: int = 15) -> list[tuple[Path, float, int]]:
    """The most recently changed files, newest first."""
    found: list[tuple[Path, float, int]] = []
    for path in walk_files(roots):
        try:
            stat = path.stat()
        except OSError:
            continue
        found.append((path, stat.st_mtime, stat.st_size))
    found.sort(key=lambda row: row[1], reverse=True)
    return found[:limit]


def describe_files(rows: list[tuple[Path, float, int]]) -> str:
    lines = []
    for path, when, size in rows:
        stamp = time.strftime("%m-%d %H:%M", time.localtime(when))
        lines.append(f"{stamp}  {human_bytes(size):>8}  {path}")
    return "\n".join(lines)


def zip_folder(path: str, into: str | None = None) -> tuple[bool, str]:
    """Bundle a folder into a zip and return where it landed."""
    source = Path(os.path.expanduser(path))
    if not source.is_dir():
        return False, f"Not a folder:\n{source}"

    target_dir = Path(into) if into else Path(tempfile.gettempdir())
    stamp = time.strftime("%Y%m%d-%H%M%S")
    base = target_dir / f"{source.name or 'folder'}-{stamp}"
    try:
        made = shutil.make_archive(str(base), "zip", root_dir=str(source))
    except (OSError, ValueError) as exc:
        return False, f"Could not zip it: {exc}"
    return True, made
