#!/usr/bin/env python3
"""
Tests for the setup wizard.

    python3 tests/test_setup.py

Covers the pure builders (.env, autostart files) and drives the whole wizard
end to end with scripted answers against a fake Telegram API, so a broken
wizard is caught here rather than by a person half way through setup.
"""

from __future__ import annotations

import http.server
import io
import json
import pathlib
import socketserver
import sys
import tempfile
import threading
import time

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import setup as wiz  # noqa: E402

# Captured before any test stub replaces them.
PRISTINE_ASK_SECRET = wiz.ask_secret

failures: list[str] = []


def check(name: str, cond: bool, extra: object = "") -> None:
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f"  -> {extra}"))
    if not cond:
        failures.append(name)


# --------------------------------------------------------------------------
# render_env
# --------------------------------------------------------------------------

env_text = wiz.render_env(
    "123:ABC", "555", "/home/me/projects", "acceptEdits", "Read Grep", "/usr/bin/claude"
)


def parse_env(text: str) -> dict[str, str]:
    out = {}
    for raw in text.splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            out[key.strip()] = value.strip()
    return out


parsed = parse_env(env_text)
check("render_env writes the token", parsed.get("TELEGRAM_BOT_TOKEN") == "123:ABC", parsed)
check("render_env writes the chat id", parsed.get("ALLOWED_CHAT_IDS") == "555", parsed)
check("render_env writes the work dir", parsed.get("WORK_DIR") == "/home/me/projects", parsed)
check("render_env writes the mode", parsed.get("PERMISSION_MODE") == "acceptEdits", parsed)
check("render_env writes allowed tools", parsed.get("ALLOWED_TOOLS") == "Read Grep", parsed)
check("render_env writes claude bin", parsed.get("CLAUDE_BIN") == "/usr/bin/claude", parsed)

with_dirs = parse_env(wiz.render_env(
    "1:B", "9", "/tmp", "bypassPermissions", "", "", "/home/me/Downloads,/home/me/Desktop"))
check("render_env writes extra dirs",
      with_dirs.get("EXTRA_DIRS") == "/home/me/Downloads,/home/me/Desktop", with_dirs)

lean = parse_env(wiz.render_env("1:B", "9", "/tmp", "bypassPermissions"))
check("render_env omits empty extra dirs", "EXTRA_DIRS" not in lean, lean)
check("render_env omits empty allowed tools", "ALLOWED_TOOLS" not in lean, lean)
check("render_env omits empty claude bin", "CLAUDE_BIN" not in lean, lean)

# The bot's own loader must understand what the wizard writes - these two
# parsers drifting apart would produce a file that looks fine and does nothing.
sys.path.insert(0, str(REPO))
bot_env_path = pathlib.Path(tempfile.mkdtemp()) / ".env"
bot_env_path.write_text(env_text, encoding="utf-8")
import os  # noqa: E402

before = dict(os.environ)
for key in parsed:
    os.environ.pop(key, None)
# Import the loader alone rather than the module, which would start configuring itself.
loader_src = (REPO / "telegram_claude_bot.py").read_text(encoding="utf-8")
start = loader_src.index("def load_dotenv")
end = loader_src.index("load_dotenv(SCRIPT_DIR")
namespace: dict = {"os": os, "Path": pathlib.Path}
exec(compile(loader_src[start:end], "loader", "exec"), namespace)  # noqa: S102
namespace["load_dotenv"](bot_env_path)
check("the bot's loader reads the wizard's token", os.environ.get("TELEGRAM_BOT_TOKEN") == "123:ABC")
check("the bot's loader reads the chat id", os.environ.get("ALLOWED_CHAT_IDS") == "555")
check("the bot's loader reads allowed tools", os.environ.get("ALLOWED_TOOLS") == "Read Grep")
os.environ.clear()
os.environ.update(before)

# --------------------------------------------------------------------------
# Autostart file builders
# --------------------------------------------------------------------------

vbs = wiz.windows_startup_vbs(r"C:\Py\pythonw.exe", r"C:\bot\telegram_claude_bot.py", r"C:\bot")
check("vbs runs hidden", ", 0, False" in vbs, vbs)
check("vbs quotes the interpreter path", '""C:\\Py\\pythonw.exe""' in vbs, vbs)
check("vbs quotes the script path", '""C:\\bot\\telegram_claude_bot.py""' in vbs, vbs)
check("vbs sets the working directory", 'shell.CurrentDirectory = "C:\\bot"' in vbs, vbs)

unit = wiz.systemd_unit("/usr/bin/python3", "/home/me/bot/telegram_claude_bot.py", "/home/me/bot")
check("unit starts the bot", "ExecStart=/usr/bin/python3 /home/me/bot/telegram_claude_bot.py" in unit)
check("unit restarts on failure", "Restart=always" in unit)
check("unit carries a PATH", "Environment=PATH=" in unit)
check("unit sets DISPLAY for screenshots", "Environment=DISPLAY=:0" in unit)
check("unit installs into the user target", "WantedBy=default.target" in unit)

plist = wiz.launchd_plist("/usr/bin/python3", "/Users/me/bot/bot.py", "/Users/me/bot", "/tmp/x.log")
check("plist is well-formed xml", plist.lstrip().startswith("<?xml"))
check("plist has the label", "com.claude.telegrambot" in plist)
check("plist runs at load", "<key>RunAtLoad</key>" in plist)
check("plist keeps the bot alive", "<key>KeepAlive</key>" in plist)
try:
    import plistlib

    data = plistlib.loads(plist.encode("utf-8"))
    check("plist parses as a real plist", data.get("Label") == "com.claude.telegrambot", data)
    check("plist program args are correct", data.get("ProgramArguments") == ["/usr/bin/python3", "/Users/me/bot/bot.py"], data)
except Exception as exc:  # noqa: BLE001
    check("plist parses as a real plist", False, exc)

# --------------------------------------------------------------------------
# Full wizard run against a fake Telegram
# --------------------------------------------------------------------------

calls: list[tuple[str, dict]] = []
pending: list[dict] = []
lock = threading.Lock()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        method = self.path.rsplit("/", 1)[-1]
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        payload = json.loads(raw) if raw else {}
        with lock:
            calls.append((method, payload))

        if method == "getMe":
            result: object = {"username": "wizard_test_bot", "id": 7}
        elif method == "getUpdates":
            if payload.get("offset") == -1:
                result = []
            else:
                with lock:
                    result = pending[:]
                    pending.clear()
                if not result:
                    time.sleep(0.1)
        else:
            result = True

        body = json.dumps({"ok": True, "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


srv = Server(("127.0.0.1", 0), Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
port = srv.server_address[1]

real_telegram = wiz.telegram


def fake_telegram(token, method, payload=None, timeout=30):
    """Same call, pointed at the local fake."""
    import urllib.request

    data = json.dumps(payload or {}).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/bot{token}/{method}",
        data=data,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode())
    return (body.get("result"), "") if body.get("ok") else (None, body.get("description", ""))


tmp = pathlib.Path(tempfile.mkdtemp(prefix="wizard-"))
work = tmp / "projects"

wiz.telegram = fake_telegram
wiz.ENV_PATH = tmp / ".env"
wiz.REPO = tmp
wiz.BOT_SCRIPT = tmp / "telegram_claude_bot.py"
wiz.USE_COLOR = False

# The chat id step waits for a real message; queue one up.
with lock:
    pending.append(
        {"update_id": 1, "message": {"chat": {"id": 424242, "first_name": "Matan"}, "text": "hi"}}
    )

answers = iter([
    "8123456789:AAtestTokenForTheWizard",  # token
    str(work),                             # work dir
    "y",                                   # create it
    "1",                                   # folder scope: working dir only
    "1",                                   # permission: read-only
    "n",                                   # skip autostart
])
wiz.ask = lambda prompt, default="": next(answers, default)
wiz.ask_secret = lambda prompt: next(answers, "")
wiz.ask_yes = lambda prompt, default=True: next(answers, "y" if default else "n") in ("y", "yes")

captured = io.StringIO()
real_stdout = sys.stdout
sys.stdout = captured
try:
    sys.argv = ["setup.py"]
    code = wiz.main()
finally:
    sys.stdout = real_stdout

output = captured.getvalue()
check("wizard completes successfully", code == 0, f"exit={code}\n{output[-600:]}")
check("wizard created the work dir", work.is_dir(), work)
check("wizard wrote .env", wiz.ENV_PATH.is_file())

written = parse_env(wiz.ENV_PATH.read_text())
check("wizard saved the token", written.get("TELEGRAM_BOT_TOKEN") == "8123456789:AAtestTokenForTheWizard", written)
check("wizard saved the discovered chat id", written.get("ALLOWED_CHAT_IDS") == "424242", written)
check("wizard saved the work dir", written.get("WORK_DIR") == str(work), written)
check("wizard applied the read-only choice", written.get("PERMISSION_MODE") == "acceptEdits" and "ALLOWED_TOOLS" in written, written)
check("wizard granted no extra folders", "EXTRA_DIRS" not in written, written)

methods = [m for m, _ in calls]
check("wizard validated the token", "getMe" in methods, methods)
check("wizard registered the command menu", "setMyCommands" in methods, methods)
check("wizard sent a confirmation message", "sendMessage" in methods, methods)

cmd_payload = next(p for m, p in calls if m == "setMyCommands")
names = [c["command"] for c in cmd_payload["commands"]]
check("command menu includes the watch commands", {"screenshot", "sys", "ps"} <= set(names), names)
check("command menu includes wake", "wake" in names, names)
check("command menu includes cycle", "cycle" in names, names)
check("command menu includes shots", "shots" in names, names)
check("command menu includes version", "version" in names, names)
check("command menu includes schedule", "schedule" in names, names)
check("command menu includes wakers", "wakers" in names, names)
check("command menu includes quiet", "quiet" in names, names)
check("command menu includes wakeup", "wakeup" in names, names)
check("command menu includes ready", "ready" in names, names)
check("command menu includes find", "find" in names, names)
check("command menu has no leading slashes", all(not n.startswith("/") for n in names), names)
check("every command has a description", all(c.get("description") for c in cmd_payload["commands"]))

confirm = next(p for m, p in calls if m == "sendMessage")
check("confirmation goes to the discovered chat", str(confirm.get("chat_id")) == "424242", confirm)

# The backlog must be dropped before listening, or an old message from someone
# else could authorize the wrong chat.
update_calls = [p for m, p in calls if m == "getUpdates"]
check("wizard clears the backlog first", update_calls and update_calls[0].get("offset") == -1, update_calls[:1])

# What starts at login has to be this folder's bot. A second clone is the
# quiet way an update looks like it did not land.
real_entry = wiz.autostart_entry

wiz.autostart_entry = lambda: (pathlib.Path("/nowhere/autostart"), "")
captured = io.StringIO()
sys.stdout = captured
try:
    missing_ok = wiz.check_autostart()
finally:
    sys.stdout = real_stdout
check("no autostart entry is not a failure", missing_ok is True, captured.getvalue())
check("but it is called out", "No autostart entry" in captured.getvalue(), captured.getvalue())

wiz.autostart_entry = lambda: (
    pathlib.Path("/nowhere/autostart"),
    f"ExecStart=/usr/bin/python3 {wiz.BOT_SCRIPT}\n",
)
captured = io.StringIO()
sys.stdout = captured
try:
    same_ok = wiz.check_autostart()
finally:
    sys.stdout = real_stdout
check("an entry pointing here passes", same_ok is True, captured.getvalue())

wiz.autostart_entry = lambda: (
    pathlib.Path("/nowhere/autostart"),
    'shell.Run """C:\\Py\\pythonw.exe"" ""C:\\other\\telegram_claude_bot.py"""\n',
)
captured = io.StringIO()
sys.stdout = captured
try:
    other_ok = wiz.check_autostart()
finally:
    sys.stdout = real_stdout
report = captured.getvalue()
check("an entry pointing at another clone fails", other_ok is False, report)
check("and names the copy that actually starts",
      "C:\\other\\telegram_claude_bot.py" in report, report)
check("and says how to repoint it", "--autostart" in report, report)

# The rest of the checks are about .env, so keep autostart out of their way.
wiz.autostart_entry = lambda: (pathlib.Path("/nowhere/autostart"), "")

# --check must pass against what the wizard just wrote.
captured = io.StringIO()
sys.stdout = captured
try:
    sys.argv = ["setup.py", "--check"]
    check_code = wiz.main()
finally:
    sys.stdout = real_stdout
check("--check passes on a fresh setup", check_code == 0, captured.getvalue()[-500:])

# --check must fail loudly on a setup that would refuse to start.
wiz.ENV_PATH.write_text(wiz.render_env("8123456789:AAtestTokenForTheWizard", "0", str(work), "acceptEdits"))
captured = io.StringIO()
sys.stdout = captured
try:
    check_code = wiz.main()
finally:
    sys.stdout = real_stdout
check("--check rejects an empty allowlist", check_code == 1, captured.getvalue()[-400:])

# --commands re-registers the menu after an update and touches nothing else.
wiz.ENV_PATH.write_text(
    wiz.render_env("8123456789:AAtestTokenForTheWizard", "424242", str(work), "acceptEdits")
)
before = wiz.ENV_PATH.read_text()
mark = len(calls)
captured = io.StringIO()
sys.stdout = captured
try:
    sys.argv = ["setup.py", "--commands"]
    menu_code = wiz.main()
finally:
    sys.stdout = real_stdout
menu_calls = [m for m, _ in calls[mark:]]
check("--commands succeeds", menu_code == 0, captured.getvalue()[-400:])
check("--commands re-registers the menu", menu_calls == ["setMyCommands"], menu_calls)
check("--commands leaves .env alone", wiz.ENV_PATH.read_text() == before)

wiz.ENV_PATH.write_text("WORK_DIR=" + str(work) + "\n")
captured = io.StringIO()
sys.stdout = captured
try:
    menu_code = wiz.main()
finally:
    sys.stdout = real_stdout
check("--commands without a token fails rather than guessing", menu_code == 1,
      captured.getvalue()[-300:])

# An empty paste must say so and re-prompt, not silently loop - "nothing
# happens" is exactly what a hidden prompt looks like when it is working.
import io as _io
tries = iter(["", "", "8123456789:AAtestTokenForTheWizard"])
wiz.ask_secret = lambda prompt: next(tries)
wiz.ask_yes = lambda prompt, default=True: default
cap = _io.StringIO()
sys.stdout = cap
try:
    got = wiz.prompt_token("")
finally:
    sys.stdout = real_stdout
msg = cap.getvalue()
check("empty paste is reported", msg.count("Nothing was received") == 2, msg[-300:])
check("first empty suggests right-click", "right-click" in msg, msg[-300:])
check("second empty offers --visible-token", "--visible-token" in msg, msg[-300:])
check("prompt still returns the token", got == "8123456789:AAtestTokenForTheWizard", got)
check("hidden-input hint shown up front", "will not change as you paste" in msg)

# --visible-token routes through the plain prompt instead of getpass.
wiz.ask_secret = PRISTINE_ASK_SECRET
wiz.VISIBLE_TOKEN = True
wiz.ask = lambda prompt, default="": "visible-path-token"
check("visible mode uses the plain prompt", wiz.ask_secret("x") == "visible-path-token")
wiz.VISIBLE_TOKEN = False

# Pressing Enter must keep the level already configured, never quietly drop
# an autonomous install back to the safe default.
check("bypassPermissions maps to 3", wiz.current_choice("bypassPermissions", "") == "3")
check("acceptEdits with an allowlist maps to 1", wiz.current_choice("acceptEdits", "Read Grep") == "1")
check("acceptEdits alone maps to 2", wiz.current_choice("acceptEdits", "") == "2")
check("an unset mode has no default", wiz.current_choice("", "") == "")

seen_default = {}
wiz.ask = lambda prompt, default="": seen_default.setdefault(prompt, default) or default
cap = _io.StringIO()
sys.stdout = cap
try:
    mode, tools = wiz.prompt_permission("bypassPermissions", "")
finally:
    sys.stdout = real_stdout
check("Enter keeps bypassPermissions", mode == "bypassPermissions", (mode, tools))
check("the prompt offers 3 as the default", seen_default.get("Choose 1, 2 or 3") == "3", seen_default)
check("the current level is shown by number", "Currently: 3)" in cap.getvalue(), cap.getvalue())

seen_default.clear()
cap = _io.StringIO()
sys.stdout = cap
try:
    mode, tools = wiz.prompt_permission("acceptEdits", "Read Grep")
finally:
    sys.stdout = real_stdout
check("Enter keeps the read-only allowlist", mode == "acceptEdits" and tools, (mode, tools))
# Folder scope: Enter must keep what is already granted.
seen_default.clear()
cap = _io.StringIO()
sys.stdout = cap
try:
    kept = wiz.prompt_scope("/work", "/home/me/Downloads,/home/me/Desktop")
finally:
    sys.stdout = real_stdout
check("Enter keeps the granted folders", kept, kept)
check("the scope prompt shows what is granted", "Currently also:" in cap.getvalue(), cap.getvalue())

wiz.ask = lambda prompt, default="": "1"
cap = _io.StringIO()
sys.stdout = cap
try:
    none_granted = wiz.prompt_scope("/work", "")
finally:
    sys.stdout = real_stdout
check("choosing 1 grants nothing extra", none_granted == "", none_granted)

wiz.ask = lambda prompt, default="": "3"
cap = _io.StringIO()
sys.stdout = cap
try:
    whole_home = wiz.prompt_scope("/work", "")
finally:
    sys.stdout = real_stdout
check("choosing 3 grants the home folder", whole_home == str(pathlib.Path.home()), whole_home)

wiz.ask = lambda prompt, default="": seen_default.setdefault(prompt, default) or default
check("a fresh install still defaults to 2", (lambda: (seen_default.clear(), wiz.prompt_permission("", ""), seen_default.get("Choose 1, 2 or 3"))[2])() == "2", seen_default)

srv.shutdown()
wiz.telegram = real_telegram

print()
if failures:
    print(f"{len(failures)} check(s) FAILED: {failures}")
    sys.exit(1)
print("all checks passed")
