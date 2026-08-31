#!/usr/bin/env python3
"""
Setup wizard for the Telegram -> Claude Code bridge.

    python setup.py          # full guided setup
    python setup.py --check  # verify an existing setup without changing it

Does everything that does not require your Telegram account: validates the
token, discovers your chat id by watching for your first message, picks a
working directory and permission mode, writes .env, registers the bot's
command menu, and installs autostart for this OS.

The one thing you must do yourself is create the bot with @BotFather in
Telegram and paste the token here - nobody else can do that for your account.

English on purpose: Hebrew renders right-to-left badly in most terminals.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent
ENV_PATH = REPO / ".env"
BOT_SCRIPT = REPO / "telegram_claude_bot.py"

IS_WINDOWS = os.name == "nt"
IS_MAC = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")


# --------------------------------------------------------------------------
# Terminal helpers
# --------------------------------------------------------------------------

USE_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")

# Set by --visible-token, for terminals where pasting into a hidden prompt
# does not work and the reader cannot tell whether anything arrived.
VISIBLE_TOKEN = False


def paint(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if USE_COLOR else text


def heading(text: str) -> None:
    print()
    print(paint(text, "1;36"))
    print(paint("-" * len(text), "36"))


def ok(text: str) -> None:
    print(f"  {paint('OK', '1;32')}    {text}")


def warn(text: str) -> None:
    print(f"  {paint('WARN', '1;33')}  {text}")


def bad(text: str) -> None:
    print(f"  {paint('FAIL', '1;31')}  {text}")


def info(text: str) -> None:
    print(f"        {text}")


def ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        answer = input(f"  {prompt}{suffix}: ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        sys.exit("Cancelled.")
    return answer or default


def ask_secret(prompt: str) -> str:
    """Prompt for a secret without echoing it to the screen.

    The token is a password to this machine, and a terminal transcript is easy
    to screenshot or share while asking for help - so it must never appear.
    """
    if VISIBLE_TOKEN:
        return ask(prompt)
    try:
        return getpass.getpass(f"  {prompt}: ").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        sys.exit("Cancelled.")
    except Exception:  # no terminal capable of masking (rare, e.g. some IDEs)
        warn("This terminal cannot hide typing - the token will be visible on screen.")
        warn("Clear it afterwards with Clear-Host, and avoid screenshotting this window.")
        return ask(prompt)


def ask_yes(prompt: str, default: bool = True) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        answer = ask(f"{prompt} ({hint})").lower()
        if not answer:
            return default
        if answer in ("y", "yes"):
            return True
        if answer in ("n", "no"):
            return False


# --------------------------------------------------------------------------
# Telegram API
# --------------------------------------------------------------------------


def telegram(token: str, method: str, payload: dict | None = None, timeout: int = 30):
    """Call the Bot API. Returns (result, error_message)."""
    data = json.dumps(payload or {}).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=data,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            detail = json.loads(exc.read().decode("utf-8")).get("description", "")
        except (ValueError, OSError):
            detail = f"HTTP {exc.code}"
        return None, detail or f"HTTP {exc.code}"
    except urllib.error.URLError as exc:
        return None, f"network error: {exc.reason}"
    except (OSError, ValueError) as exc:
        return None, str(exc)
    if not body.get("ok"):
        return None, body.get("description", "rejected by Telegram")
    return body.get("result"), ""


BOT_COMMANDS = [
    ("screenshot", "A picture of the screen right now"),
    ("sys", "Uptime, CPU, memory, disk, battery"),
    ("ps", "The busiest processes"),
    ("open", "Open a site, file or app and focus it"),
    ("apps", "What has a window open"),
    ("close", "Close an application"),
    ("play", "Play or pause whatever is playing"),
    ("next", "Skip forward"),
    ("prev", "Skip back"),
    ("vol", "Volume: up, down or mute"),
    ("lock", "Lock the screen"),
    ("awake", "Keep the machine awake, or let it sleep"),
    ("sleep", "Put the machine to sleep now"),
    ("wake", "Wake another machine on this network"),
    ("cycle", "Sleep, waking now and then to check for messages"),
    ("shots", "Screenshot after every task, on or off"),
    ("schedule", "Have Windows wake this machine on a schedule"),
    ("version", "Which copy of the code is running"),
    ("watch", "Tell me when something happens"),
    ("watches", "What is being watched"),
    ("unwatch", "Stop watching something"),
    ("clip", "Read the clipboard, or set it"),
    ("ls", "What is in a folder"),
    ("get", "Send me a file from the machine"),
    ("status", "What is running right now"),
    ("queue", "How many tasks are waiting"),
    ("stop", "Cancel the running task"),
    ("new", "Start a fresh conversation"),
    ("pwd", "Show the working directory"),
    ("cd", "Change the working directory"),
    ("id", "Show this chat's id"),
    ("help", "List the commands"),
]


# --------------------------------------------------------------------------
# .env rendering
# --------------------------------------------------------------------------

PERMISSION_CHOICES = {
    "1": (
        "acceptEdits",
        "Read Glob Grep Bash(ls *) Bash(cat *) Bash(df *) Bash(ps *) "
        "Bash(git status) Bash(git log *)",
        "Watch and ask, change nothing",
    ),
    "2": ("acceptEdits", "", "Edit files, no shell commands"),
    "3": ("bypassPermissions", "", "Fully autonomous, including shell"),
}


def render_env(
    token: str,
    chat_id: str,
    work_dir: str,
    permission_mode: str,
    allowed_tools: str = "",
    claude_bin: str = "",
    extra_dirs: str = "",
) -> str:
    """Build the .env file contents. Pure, so it can be tested."""
    lines = [
        "# Written by setup.py. The token below is a password to this computer -",
        "# do not share it and do not commit this file (.gitignore already covers it).",
        "",
        f"TELEGRAM_BOT_TOKEN={token}",
        f"ALLOWED_CHAT_IDS={chat_id}",
        f"WORK_DIR={work_dir}",
        "",
        f"PERMISSION_MODE={permission_mode}",
    ]
    if allowed_tools:
        lines += [
            "",
            "# Read-only allowlist: plain-language questions about this machine work,",
            "# but nothing can modify anything.",
            f"ALLOWED_TOOLS={allowed_tools}",
        ]
    if extra_dirs:
        lines += [
            "",
            "# Folders outside WORK_DIR that Claude may also reach, comma separated.",
            f"EXTRA_DIRS={extra_dirs}",
        ]
    if claude_bin:
        lines += [
            "",
            "# Full path, because background services get a much smaller PATH.",
            f"CLAUDE_BIN={claude_bin}",
        ]
    lines += [
        "",
        "TASK_TIMEOUT_SECONDS=1800",
        "",
    ]
    return "\n".join(lines)


def read_existing_env() -> dict[str, str]:
    values: dict[str, str] = {}
    if not ENV_PATH.is_file():
        return values
    for raw in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


# --------------------------------------------------------------------------
# Autostart
# --------------------------------------------------------------------------


def windows_startup_vbs(pythonw: str, script: str, workdir: str) -> str:
    return (
        "' Starts the Claude Telegram bridge at login, with no console window.\n"
        "' Written by setup.py. Delete this file to disable autostart.\n"
        'Set shell = CreateObject("WScript.Shell")\n'
        f'shell.CurrentDirectory = "{workdir}"\n'
        f'shell.Run """{pythonw}"" ""{script}""", 0, False\n'
    )


def systemd_unit(python: str, script: str, workdir: str) -> str:
    return f"""[Unit]
Description=Telegram to Claude Code bridge
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={workdir}
ExecStart={python} {script}
Restart=always
RestartSec=10
Environment=PATH={os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin')}
Environment=DISPLAY=:0

[Install]
WantedBy=default.target
"""


def launchd_plist(python: str, script: str, workdir: str, log: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.claude.telegrambot</string>
    <key>ProgramArguments</key>
    <array>
        <string>{python}</string>
        <string>{script}</string>
    </array>
    <key>WorkingDirectory</key>
    <string>{workdir}</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>{os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin')}</string>
    </dict>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>{log}</string>
    <key>StandardErrorPath</key>
    <string>{log}</string>
</dict>
</plist>
"""


def install_autostart() -> bool:
    """Install a per-user autostart entry for this OS. Returns True on success."""
    script = str(BOT_SCRIPT)
    workdir = str(REPO)

    if IS_WINDOWS:
        pythonw = Path(sys.executable).with_name("pythonw.exe")
        runner = str(pythonw if pythonw.exists() else Path(sys.executable))
        startup = (
            Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming"))
            / "Microsoft/Windows/Start Menu/Programs/Startup"
        )
        try:
            startup.mkdir(parents=True, exist_ok=True)
            target = startup / "claude-telegram-bot.vbs"
            target.write_text(windows_startup_vbs(runner, script, workdir), encoding="utf-8")
        except OSError as exc:
            bad(f"Could not write the startup entry: {exc}")
            return False
        ok(f"Autostart installed: {target}")
        info("It will start at your next login. Delete that file to disable it.")
        return True

    if IS_LINUX:
        unit_dir = Path.home() / ".config/systemd/user"
        try:
            unit_dir.mkdir(parents=True, exist_ok=True)
            unit = unit_dir / "claude-telegram-bot.service"
            unit.write_text(systemd_unit(sys.executable, script, workdir), encoding="utf-8")
        except OSError as exc:
            bad(f"Could not write the systemd unit: {exc}")
            return False
        ok(f"Wrote {unit}")
        for cmd in (
            ["systemctl", "--user", "daemon-reload"],
            ["systemctl", "--user", "enable", "--now", "claude-telegram-bot"],
        ):
            result = subprocess.run(cmd, capture_output=True, text=True)
            if result.returncode != 0:
                warn(f"`{' '.join(cmd)}` failed: {result.stderr.strip()[:200]}")
                info("Run it yourself once you are in a graphical login session.")
                return False
        ok("Service enabled and started")
        info("Logs:  journalctl --user -u claude-telegram-bot -f")
        info("So it survives logout:  sudo loginctl enable-linger $USER")
        return True

    if IS_MAC:
        agents = Path.home() / "Library/LaunchAgents"
        log = "/tmp/claude-telegram-bot.log"
        try:
            agents.mkdir(parents=True, exist_ok=True)
            plist = agents / "com.claude.telegrambot.plist"
            plist.write_text(launchd_plist(sys.executable, script, workdir, log), encoding="utf-8")
        except OSError as exc:
            bad(f"Could not write the launch agent: {exc}")
            return False
        ok(f"Wrote {plist}")
        subprocess.run(["launchctl", "unload", str(plist)], capture_output=True, text=True)
        result = subprocess.run(["launchctl", "load", str(plist)], capture_output=True, text=True)
        if result.returncode != 0:
            warn(f"launchctl load failed: {result.stderr.strip()[:200]}")
            return False
        ok("Launch agent loaded")
        info(f"Logs:  tail -f {log}")
        info("Grant Screen Recording to Python for /screenshot to work.")
        return True

    warn(f"No autostart recipe for {sys.platform}; start the bot manually.")
    return False


# --------------------------------------------------------------------------
# Wizard steps
# --------------------------------------------------------------------------


def check_python() -> bool:
    version = sys.version_info
    if version < (3, 9):
        bad(f"Python {version.major}.{version.minor} is too old; 3.9+ is required.")
        return False
    ok(f"Python {version.major}.{version.minor}.{version.micro}")
    return True


def check_claude() -> str:
    found = shutil.which("claude")
    if not found:
        bad("The claude CLI was not found on PATH.")
        info("Install it with:  npm install -g @anthropic-ai/claude-code")
        info("Then run this setup again.")
        return ""
    ok(f"Claude CLI: {found}")

    result = subprocess.run(
        [found, "--version"], capture_output=True, text=True, timeout=60
    )
    if result.returncode == 0 and result.stdout.strip():
        info(result.stdout.strip().splitlines()[0])
    else:
        warn("`claude --version` did not run cleanly; the bot may not be able to start it.")
    return found


def prompt_token(existing: str) -> str:
    heading("Step 1 - Telegram bot token")
    if existing:
        info("A token is already configured.")
        if ask_yes("Keep it?", True):
            result, error = telegram(existing, "getMe")
            if result:
                ok(f"Token valid: @{result.get('username')}")
                return existing
            warn(f"The saved token no longer works ({error}). Enter a new one.")
        # fall through to asking

    info("In Telegram, open @BotFather, send /newbot, and copy the token it gives you.")
    info("It looks like  7123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw")
    if not VISIBLE_TOKEN:
        info("Typing stays hidden, so the screen will not change as you paste.")
        info("In PowerShell, RIGHT-CLICK pastes. Then press Enter even though")
        info("nothing appears - if the token arrived, the next line confirms it.")

    empties = 0
    while True:
        token = ask_secret("Paste the token (it will not be shown)")
        if not token:
            empties += 1
            bad("Nothing was received.")
            if empties == 1:
                info("Try right-click to paste instead of Ctrl+V, then press Enter.")
            else:
                info("Paste does not seem to reach this prompt. Cancel with Ctrl+C")
                info("and run:  py setup.py --visible-token")
                info("That shows the token as you paste it - clear the screen")
                info("afterwards with Clear-Host, and do not screenshot the window.")
            continue
        if ":" not in token:
            bad("That does not look like a token - it should contain a colon.")
            continue
        result, error = telegram(token, "getMe")
        if result:
            ok(f"Token valid: @{result.get('username')}")
            return token
        bad(f"Telegram rejected that token: {error}")
        if not ask_yes("Try again?", True):
            sys.exit("Cancelled.")


def discover_chat_id(token: str, existing: str) -> str:
    heading("Step 2 - Your chat id")
    if existing and existing not in ("0", ""):
        info(f"Currently authorized: {existing}")
        if ask_yes("Keep it?", True):
            return existing

    me, _ = telegram(token, "getMe")
    handle = f"@{me.get('username')}" if me else "your bot"
    info(f"Open {handle} in Telegram, press START, and send it any message.")
    info("Waiting... (Ctrl+C to cancel)")

    # Clear the backlog first, so an old message cannot authorize the wrong chat.
    telegram(token, "getUpdates", {"offset": -1, "timeout": 0})
    deadline = time.time() + 300
    offset = None
    while time.time() < deadline:
        params: dict = {"timeout": 20, "allowed_updates": ["message"]}
        if offset is not None:
            params["offset"] = offset
        updates, error = telegram(token, "getUpdates", params, timeout=40)
        if updates is None:
            if "conflict" in error.lower():
                bad("Another copy of the bot is already polling Telegram.")
                info("Stop the running bot (or its service), then run setup again.")
                sys.exit(1)
            warn(error)
            time.sleep(3)
            continue
        for update in updates:
            offset = update["update_id"] + 1
            message = update.get("message") or {}
            chat = message.get("chat") or {}
            if not chat.get("id"):
                continue
            chat_id = str(chat["id"])
            who = chat.get("username") or chat.get("first_name") or "unknown"
            ok(f"Got a message from {who} (chat id {chat_id})")
            return chat_id
    sys.exit("Timed out waiting for a message. Run setup again when you are ready.")


def prompt_work_dir(existing: str) -> str:
    heading("Step 3 - Working directory")
    info("Where tasks run by default. You can change it any time with /cd in the chat.")
    default = existing or str(Path.home() / "projects")
    while True:
        raw = ask("Full path", default)
        path = Path(os.path.expanduser(raw)).resolve()
        if path.is_dir():
            ok(f"Working directory: {path}")
            return str(path)
        if ask_yes(f"{path} does not exist. Create it?", True):
            try:
                path.mkdir(parents=True, exist_ok=True)
                ok(f"Created {path}")
                return str(path)
            except OSError as exc:
                bad(f"Could not create it: {exc}")


def current_choice(existing_mode: str, existing_tools: str) -> str:
    """Which numbered option the saved settings correspond to, if any."""
    if existing_mode == "bypassPermissions":
        return "3"
    if existing_mode == "acceptEdits":
        return "1" if existing_tools.strip() else "2"
    return ""


def prompt_scope(work_dir: str, existing: str) -> str:
    """Which folders outside the working directory Claude may reach."""
    heading("Step 4 - Which folders Claude may reach")
    info("Claude is confined to the working directory unless told otherwise.")
    info("Anything outside it is invisible to it - including your Downloads.")
    print()
    home = Path.home()
    common = [home / "Downloads", home / "Desktop", home / "Documents"]
    print(f"    1) Only {work_dir}  (default)")
    print("    2) Also Downloads, Desktop and Documents")
    print(f"    3) Your whole user folder - {home}")
    print()
    if existing:
        info(f"Currently also: {existing}")

    default = "1"
    if existing:
        default = "3" if existing.strip() == str(home) else "2"
        info("Press Enter to keep it.")

    choice = ask("Choose 1, 2 or 3", default)
    if existing and choice == default:
        # "Keep it" has to mean exactly what is already there, not a fresh
        # guess at which common folders happen to exist right now.
        ok("Keeping the folders already granted")
        return existing
    if choice == "3":
        ok(f"Claude may reach everything under {home}")
        return str(home)
    if choice == "2":
        picked = [str(p) for p in common if p.is_dir()]
        if not picked:
            warn("None of those folders exist; keeping the working directory only.")
            return ""
        ok("Claude may also reach: " + ", ".join(Path(p).name for p in picked))
        return ",".join(picked)
    ok("Claude stays inside the working directory")
    return ""


def prompt_permission(existing_mode: str, existing_tools: str) -> tuple[str, str]:
    heading("Step 5 - How much Claude may do unattended")
    info("Nobody is at the keyboard to approve anything, so this decides what is")
    info("pre-approved. You can change it later by editing .env.")
    print()
    print("    1) Watch and ask, change nothing")
    print("       Answer questions about the machine, read files. Cannot modify anything.")
    print("    2) Edit files, no shell commands  (default)")
    print("       Can write code. Tasks needing a terminal come back unfinished.")
    print("    3) Fully autonomous, including shell")
    print("       Runs anything. Point WORK_DIR at a folder you would not mind losing.")
    print()
    # Default to whatever is already configured. Defaulting to 2 regardless
    # meant pressing Enter silently downgraded an existing level 3 install.
    default = current_choice(existing_mode, existing_tools) or "2"
    if existing_mode:
        label = PERMISSION_CHOICES.get(default, (None, None, existing_mode))[2]
        info(f"Currently: {default}) {label}")
        info("Press Enter to keep it.")
    choice = ask("Choose 1, 2 or 3", default)
    mode, tools, label = PERMISSION_CHOICES.get(choice, PERMISSION_CHOICES["2"])
    ok(label)
    if mode == "bypassPermissions":
        warn("Anything you send will run without confirmation. Keep the token secret.")
    return mode, tools


def register_commands(token: str) -> None:
    heading("Step 6 - Command menu")
    payload = {"commands": [{"command": c, "description": d} for c, d in BOT_COMMANDS]}
    result, error = telegram(token, "setMyCommands", payload)
    if result:
        ok(f"Registered {len(BOT_COMMANDS)} commands - the / menu now works in the chat")
    else:
        warn(f"Could not register the command menu: {error}")
        info("Not fatal; the commands still work by typing them.")


def write_env(contents: str) -> None:
    heading("Step 7 - Writing .env")
    if ENV_PATH.is_file():
        backup = ENV_PATH.with_suffix(".env.bak")
        try:
            shutil.copy2(ENV_PATH, backup)
            info(f"Backed up the old file to {backup.name}")
        except OSError as exc:
            warn(f"Could not back up the old .env: {exc}")
    ENV_PATH.write_text(contents, encoding="utf-8")
    try:
        if not IS_WINDOWS:
            ENV_PATH.chmod(0o600)
    except OSError:
        pass
    ok(f"Wrote {ENV_PATH}")


def send_confirmation(token: str, chat_id: str) -> None:
    text = (
        "Setup complete. I am connected to this computer.\n\n"
        "Send me any instruction and I will run it here, or try /sys to see "
        "what the machine is doing."
    )
    result, error = telegram(token, "sendMessage", {"chat_id": chat_id, "text": text})
    if result:
        ok("Sent a confirmation message to your chat - go look at Telegram")
    else:
        warn(f"Could not send the confirmation message: {error}")


# --------------------------------------------------------------------------
# --check
# --------------------------------------------------------------------------


def autostart_entry() -> tuple[Path | None, str]:
    """The autostart file this OS would use, and what it contains."""
    if IS_WINDOWS:
        path = (
            Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming"))
            / "Microsoft/Windows/Start Menu/Programs/Startup"
            / "claude-telegram-bot.vbs"
        )
    elif IS_LINUX:
        path = Path.home() / ".config/systemd/user/claude-telegram-bot.service"
    else:
        path = Path.home() / "Library/LaunchAgents/com.claude.telegram.bridge.plist"
    if not path.is_file():
        return path, ""
    try:
        return path, path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return path, ""


def check_autostart() -> bool:
    """Does the thing that starts at login point at THIS folder?

    Two clones of the repo is the quiet way an update appears not to land:
    git pull updates one, autostart keeps launching the other.
    """
    path, contents = autostart_entry()
    if not contents:
        warn(f"No autostart entry at {path}")
        info("The bot only runs while you start it by hand. Run the setup to install one.")
        return True

    if str(BOT_SCRIPT) in contents:
        ok(f"Autostart runs this folder's bot: {path}")
        return True

    bad(f"Autostart points somewhere else, not at {BOT_SCRIPT}")
    other = re.findall(r"[A-Za-z]:\\[^\"']*telegram_claude_bot\.py|/[^\s\"']*telegram_claude_bot\.py", contents)
    if other:
        info(f"It starts: {other[0]}")
        info("That is the copy answering in Telegram - update that one, or")
    info(f"reinstall autostart for this folder:  {'python' if IS_WINDOWS else 'python3'} setup.py --autostart")
    return False


def run_check() -> int:
    heading("Checking the current setup")
    values = read_existing_env()
    problems = 0

    if not check_python():
        problems += 1
    if not check_claude():
        problems += 1
    if not check_autostart():
        problems += 1

    token = values.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        bad("No TELEGRAM_BOT_TOKEN in .env")
        problems += 1
    else:
        result, error = telegram(token, "getMe")
        if result:
            ok(f"Token valid: @{result.get('username')}")
        else:
            bad(f"Token rejected: {error}")
            problems += 1

    chat_ids = values.get("ALLOWED_CHAT_IDS", "")
    if not chat_ids or chat_ids == "0":
        bad("ALLOWED_CHAT_IDS is not set - the bot will refuse to start")
        problems += 1
    else:
        ok(f"Authorized chats: {chat_ids}")

    work_dir = values.get("WORK_DIR", "")
    if not work_dir:
        bad("No WORK_DIR in .env")
        problems += 1
    elif not Path(work_dir).is_dir():
        bad(f"WORK_DIR does not exist: {work_dir}")
        problems += 1
    else:
        ok(f"Working directory: {work_dir}")

    mode = values.get("PERMISSION_MODE", "acceptEdits")
    ok(f"Permission mode: {mode}" + (" + read-only allowlist" if values.get("ALLOWED_TOOLS") else ""))
    extra = values.get("EXTRA_DIRS", "")
    ok(f"Also reachable: {extra}" if extra else "Reachable: the working directory only")

    print()
    if problems:
        print(paint(f"{problems} problem(s) found. Run `python setup.py` to fix them.", "1;31"))
        return 1
    print(paint("Everything checks out.", "1;32"))
    return 0


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------


def run_menu_refresh() -> int:
    """Re-register the / menu after an update, without the rest of the wizard."""
    heading("Refreshing the command menu")
    token = read_existing_env().get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        bad("No TELEGRAM_BOT_TOKEN in .env - run the setup first.")
        return 1
    register_commands(token)
    info("Close and reopen the chat in Telegram if the / menu still looks old.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Set up the Telegram -> Claude Code bridge.")
    parser.add_argument("--check", action="store_true", help="verify without changing anything")
    parser.add_argument(
        "--autostart",
        action="store_true",
        help="reinstall the login entry so it starts this folder's bot",
    )
    parser.add_argument(
        "--commands",
        action="store_true",
        help="re-register the / menu after an update, changing nothing else",
    )
    parser.add_argument(
        "--visible-token",
        action="store_true",
        help="show the token as you type it, for terminals where pasting into a hidden prompt fails",
    )
    args = parser.parse_args()

    global VISIBLE_TOKEN
    VISIBLE_TOKEN = args.visible_token

    print()
    print(paint("  Telegram -> Claude Code bridge, setup", "1;36"))
    print(f"  {platform.system()} {platform.release()} | {REPO}")

    if args.check:
        return run_check()
    if args.commands:
        return run_menu_refresh()
    if args.autostart:
        heading("Reinstalling autostart")
        return 0 if install_autostart() else 1

    heading("Step 0 - Requirements")
    if not check_python():
        return 1
    claude_bin = check_claude()
    if not claude_bin:
        return 1

    existing = read_existing_env()
    token = prompt_token(existing.get("TELEGRAM_BOT_TOKEN", ""))
    chat_id = discover_chat_id(token, existing.get("ALLOWED_CHAT_IDS", ""))
    work_dir = prompt_work_dir(existing.get("WORK_DIR", ""))
    extra_dirs = prompt_scope(work_dir, existing.get("EXTRA_DIRS", ""))
    mode, tools = prompt_permission(
        existing.get("PERMISSION_MODE", ""), existing.get("ALLOWED_TOOLS", "")
    )

    register_commands(token)
    write_env(render_env(token, chat_id, work_dir, mode, tools, claude_bin, extra_dirs))
    send_confirmation(token, chat_id)

    heading("Step 8 - Start at login")
    info("Otherwise the bot only runs while a terminal window stays open.")
    if ask_yes("Install autostart now?", True):
        install_autostart()
    else:
        info("Skipped. You can run this setup again later to install it.")

    heading("Done")
    runner = "python" if IS_WINDOWS else "python3"
    print(f"  Start the bot now with:   {runner} telegram_claude_bot.py")
    print("  Then message your bot in Telegram. Try /sys or /screenshot.")
    print(f"  Re-check anything later:  {runner} setup.py --check")
    print(f"  Refresh the / menu:       {runner} setup.py --commands")
    print(f"  Repoint autostart here:   {runner} setup.py --autostart")
    print()
    warn("The machine must be awake to receive tasks - turn off sleep mode.")
    print()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nCancelled.")
        sys.exit(1)
