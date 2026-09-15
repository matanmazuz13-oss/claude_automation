#!/usr/bin/env python3
"""
Offline end-to-end test for telegram_claude_bot.py.

Runs the real bot against a fake Telegram API on localhost and a fake `claude`
executable, so it needs no bot token, no network and no Claude login.

    python3 tests/test_bot.py

Use it to confirm the bot logic works before you start debugging tokens,
PATHs and permissions on a new machine.
"""

from __future__ import annotations

import http.server
import importlib
import json
import os
import pathlib
import re
import socket
import socketserver
import stat
import sys
import tempfile
import threading
import time

REPO = pathlib.Path(__file__).resolve().parent.parent
TMP = pathlib.Path(tempfile.mkdtemp(prefix="tgclaude-test-"))
WORK = TMP / "work"
WORK.mkdir()
ARGV_LOG = TMP / "argv.log"


def write_fake_claude(name: str, body: str) -> str:
    """Create an executable stub standing in for the claude CLI."""
    path = TMP / name
    path.write_text(
        "#!/usr/bin/env python3\n"
        "import json,sys\n"
        "args=sys.argv[1:]\n"
        f"open({str(ARGV_LOG)!r},'a').write(json.dumps(args)+'\\n')\n"
        + body
    )
    path.chmod(path.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return str(path)


NORMAL = write_fake_claude(
    "claude_ok",
    "p=lambda o:(print(json.dumps(o)),sys.stdout.flush())\n"
    "p({'type':'system','subtype':'init','session_id':'sess-abc'})\n"
    "p({'type':'assistant','message':{'content':[{'type':'tool_use','name':'Bash',"
    "'input':{'command':'ls -la'}}]}})\n"
    "p({'type':'assistant','message':{'content':[{'type':'tool_use','name':'Read',"
    "'input':{'file_path':'/x/y.py'}}]}})\n"
    "p({'type':'result','subtype':'success','session_id':'sess-abc','is_error':False,"
    "'total_cost_usd':0.0123,'result':'Done. Prompt was: '+args[args.index('-p')+1]})\n",
)
HUGE = write_fake_claude(
    "claude_huge",
    "print(json.dumps({'type':'result','subtype':'success','session_id':'s2',"
    "'result':'\\n'.join('line %d %s'%(i,'z'*100) for i in range(400))}))\n",
)
CRASH = write_fake_claude(
    "claude_crash",
    "print('Invalid API key', file=sys.stderr)\nsys.exit(1)\n",
)
SLOW = write_fake_claude("claude_slow", "import time\ntime.sleep(300)\n")
STALE = write_fake_claude(
    "claude_stale",
    "if '--resume' in args:\n"
    "    print('No conversation found with session ID', file=sys.stderr)\n"
    "    sys.exit(1)\n"
    "print(json.dumps({'type':'result','subtype':'success','session_id':'s-new',"
    "'result':'recovered fine'}))\n",
)


# --------------------------------------------------------------------------
# Fake Telegram Bot API
# --------------------------------------------------------------------------

sent: list[tuple[str, dict]] = []
pending: list[dict] = []
reject: set[str] = set()   # API methods the fake server should refuse (400)
conflict: set[str] = set() # API methods that should answer 409, as Telegram
                           # does when a second copy is already polling
lock = threading.Lock()
msg_seq = [1000]


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):  # silence the default access log
        pass

    def do_POST(self):
        method = self.path.rsplit("/", 1)[-1]
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            payload = json.loads(raw)
        except ValueError:
            # A multipart upload. Keep the size, and pull out the plain-text
            # fields so checks can look at the caption we attached.
            payload = {"_multipart_bytes": len(raw)}
            for name, value in re.findall(
                rb'name="([^"]+)"\r\n\r\n(.*?)\r\n--', raw, re.S
            ):
                payload.setdefault(name.decode(), value.decode("utf-8", "replace"))
        with lock:
            sent.append((method, payload))

        if method in conflict:
            body = json.dumps({
                "ok": False,
                "error_code": 409,
                "description": "Conflict: terminated by other getUpdates request; "
                               "make sure that only one bot instance is running",
            }).encode()
            self.send_response(409)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if method in reject:
            body = json.dumps({"ok": False, "description": "rejected by test"}).encode()
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if method == "getMe":
            result: object = {"username": "test_bot", "id": 1}
        elif method == "getUpdates":
            with lock:
                result = pending[:]
                pending.clear()
            if not result:
                time.sleep(0.2)
        elif method == "getFile":
            wanted = payload.get("file_id", "")
            if wanted == "too-big":
                body = json.dumps({"ok": False, "description": "file is too big"}).encode()
                self.send_response(400)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            result = {"file_id": wanted, "file_path": f"documents/{wanted}.dat"}
        elif method in ("sendMessage", "editMessageText"):
            msg_seq[0] += 1
            result = {"message_id": msg_seq[0]}
        else:
            result = True

        body = json.dumps({"ok": True, "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


    def do_GET(self):
        # Telegram serves file downloads from /file/bot<token>/<file_path>.
        with lock:
            sent.append(("GET", {"path": self.path}))
        body = b"FILE-CONTENTS-" + self.path.rsplit("/", 1)[-1].encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


srv = Server(("127.0.0.1", 0), Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()

# --------------------------------------------------------------------------
# Load the bot, pointed at the fakes
# --------------------------------------------------------------------------

os.environ.update(
    TELEGRAM_BOT_TOKEN="test-token",
    ALLOWED_CHAT_IDS="555",
    WORK_DIR=str(WORK),
    CLAUDE_BIN=NORMAL,
    STATE_FILE=str(TMP / "state.json"),
    PERMISSION_MODE="acceptEdits",
    MODEL="opus",
    TASK_TIMEOUT_SECONDS="60",
)
sys.path.insert(0, str(REPO))
bot = importlib.import_module("telegram_claude_bot")
bot_commands = importlib.import_module("bot_commands")
bot.API_BASE = f"http://127.0.0.1:{srv.server_address[1]}/bottest-token"
bot.PROGRESS_INTERVAL = 0.05  # force progress edits to fire during the test
bot.FILE_API_BASE = f"http://127.0.0.1:{srv.server_address[1]}/file/bottest-token"

failures: list[str] = []


def check(name: str, cond: bool, extra: object = "") -> None:
    print(("PASS  " if cond else "FAIL  ") + name + ("" if cond else f"  -> {extra}"))
    if not cond:
        failures.append(name)


uid = [1]


def push(chat_id: int, text: str) -> None:
    uid[0] += 1
    with lock:
        pending.append(
            {
                "update_id": uid[0],
                "message": {"message_id": uid[0], "chat": {"id": chat_id}, "text": text},
            }
        )


def push_button(chat_id: int, data: str) -> None:
    uid[0] += 1
    with lock:
        pending.append(
            {
                "update_id": uid[0],
                "callback_query": {
                    "id": f"cb{uid[0]}",
                    "data": data,
                    "message": {"message_id": uid[0], "chat": {"id": chat_id}},
                },
            }
        )


def push_file(chat_id: int, attachment: dict, caption: str = "") -> None:
    uid[0] += 1
    message = {"message_id": uid[0], "chat": {"id": chat_id}}
    message.update(attachment)
    if caption:
        message["caption"] = caption
    with lock:
        pending.append({"update_id": uid[0], "message": message})


def wait_for(pred, timeout: float = 25) -> list[tuple[str, dict]]:
    end = time.time() + timeout
    while time.time() < end:
        with lock:
            snap = list(sent)
        if pred(snap):
            return snap
        time.sleep(0.1)
    with lock:
        return list(sent)


def texts(snap, method: str = "sendMessage") -> list[str]:
    return [p.get("text", "") for m, p in snap if m == method]


def argv_lines() -> list[list[str]]:
    if not ARGV_LOG.exists():
        return []
    return [json.loads(line) for line in ARGV_LOG.read_text().splitlines()]


def last_argv() -> list[str]:
    return argv_lines()[-1]


def read_state() -> dict:
    return json.loads((TMP / "state.json").read_text())


# --------------------------------------------------------------------------
# Pure-function checks
# --------------------------------------------------------------------------

long_line = "x" * 9500
parts = bot.split_text(long_line, 4000)
check("split_text hard-splits long lines", len(parts) == 3 and "".join(parts) == long_line)
check("split_text keeps short text whole", bot.split_text("a\nb\nc", 4000) == ["a\nb\nc"])
parts = bot.split_text("\n".join(["y" * 3000] * 3), 4000)
check("split_text splits on line boundaries", len(parts) == 3 and all(len(p) <= 4000 for p in parts))
check("describe_tool Bash", bot.describe_tool("Bash", {"command": "git status"}) == "Bash: git status")
check("describe_tool path", bot.describe_tool("Read", {"file_path": "/a/b"}) == "Read: /a/b")
check("describe_tool bare", bot.describe_tool("Glob", {}) == "Glob")

# --------------------------------------------------------------------------
# Live checks against the running poll loop
# --------------------------------------------------------------------------

threading.Thread(target=bot.main, daemon=True).start()
time.sleep(0.6)
check("getMe called at startup", any(m == "getMe" for m, _ in sent))

push(999, "rm -rf /")
snap = wait_for(lambda s: any("private" in t for t in texts(s)))
check("unauthorized chat rejected", any("This bot is private" in t for t in texts(snap)))
check("unauthorized chat id echoed", any("999" in t for t in texts(snap)))
check("unauthorized chat ran nothing", argv_lines() == [], argv_lines())

push(555, "/id")
snap = wait_for(lambda s: any("Chat id: 555" in t for t in texts(s)))
check("/id replies with chat id", any("Chat id: 555" in t for t in texts(snap)))

push(555, "/pwd")
snap = wait_for(lambda s: any(t == str(WORK) for t in texts(s)))
check("/pwd shows work dir", any(t == str(WORK) for t in texts(snap)))

mark = len(sent)
push(555, "summarize this project")
snap = wait_for(lambda s: any("Done. Prompt was:" in t for t in texts(s[mark:])))
tail = texts(snap[mark:])
check("task returns Claude's result", any("Done. Prompt was: summarize this project" in t for t in tail), tail)
check("footer shows cost", any("$0.012" in t for t in tail), tail)
check("footer shows step count", any("2 step(s)" in t for t in tail), tail)
check("progress message sent", any(t.startswith("Working...") for t in tail), tail)
check("progress message edited", any(m == "editMessageText" for m, _ in snap))
check("progress message deleted", any(m == "deleteMessage" for m, _ in snap))
check("typing action sent", any(m == "sendChatAction" for m, _ in snap))

argv = last_argv()
check("passes -p prompt", argv[argv.index("-p") + 1] == "summarize this project", argv)
check("passes stream-json", "stream-json" in argv, argv)
check("passes permission mode", argv[argv.index("--permission-mode") + 1] == "acceptEdits", argv)
check("passes model", argv[argv.index("--model") + 1] == "opus", argv)

# Extra folders must reach Claude as --add-dir, or they do nothing at all.
real_extra = bot.EXTRA_DIRS
bot.EXTRA_DIRS = [r"C:\Users\admin\Downloads", r"C:\Users\admin\Desktop"]
built = bot.build_command("do a thing", None)
check("each extra folder becomes --add-dir", built.count("--add-dir") == 2, built)
check("the extra folders are passed verbatim",
      built[built.index("--add-dir") + 1] == r"C:\Users\admin\Downloads", built)
bot.EXTRA_DIRS = []
check("no extra folders means no --add-dir", "--add-dir" not in bot.build_command("x", None))
bot.EXTRA_DIRS = real_extra
check("first run has no --resume", "--resume" not in argv, argv)
check("session id persisted", read_state()["555"]["session_id"] == "sess-abc", read_state())

push(555, "now add tests")
wait_for(lambda s: any("now add tests" in t for t in texts(s)))
time.sleep(0.4)
argv = last_argv()
check("second run resumes session", argv[argv.index("--resume") + 1] == "sess-abc", argv)

push(555, "/new")
wait_for(lambda s: any("Context cleared" in t for t in texts(s)))
push(555, "fresh start")
wait_for(lambda s: any("fresh start" in t for t in texts(s)))
time.sleep(0.4)
check("/new drops --resume", "--resume" not in last_argv(), last_argv())

sub = WORK / "sub"
sub.mkdir(exist_ok=True)
push(555, f"/cd {sub}")
snap = wait_for(lambda s: any("Working directory" in t and str(sub) in t for t in texts(s)))
check("/cd accepts a real dir", any("Working directory" in t and str(sub) in t for t in texts(snap)))
push(555, "/cd /no/such/place")
snap = wait_for(lambda s: any("Not a directory" in t for t in texts(s)))
check("/cd rejects a missing dir", any("Not a directory" in t for t in texts(snap)))

push(555, "/stop")
snap = wait_for(lambda s: any("Nothing is running" in t for t in texts(s)))
check("/stop when idle", any("Nothing is running" in t for t in texts(snap)))

bot.CLAUDE_BIN = HUGE
push(555, "make something huge")
snap = wait_for(lambda s: any(m == "sendDocument" for m, _ in s))
check("huge output uploaded as a document", any(m == "sendDocument" for m, _ in snap))
check("truncation notice sent", any("truncated" in t for t in texts(snap)))

bot.CLAUDE_BIN = CRASH
push(555, "this will fail")
snap = wait_for(lambda s: any("exited with code" in t for t in texts(s)))
check("crash reported with exit code", any("exited with code 1" in t for t in texts(snap)))
check("stderr surfaced to the user", any("Invalid API key" in t for t in texts(snap)))

bot.CLAUDE_BIN = "/definitely/not/here/claude"
push(555, "missing binary")
snap = wait_for(lambda s: any("Could not run" in t for t in texts(s)))
check("missing binary names CLAUDE_BIN", any("CLAUDE_BIN" in t for t in texts(snap)))

bot.CLAUDE_BIN = SLOW
push(555, "take forever")
time.sleep(1.5)
push(555, "/stop")
snap = wait_for(lambda s: any(t.startswith("Stopped after") for t in texts(s)), timeout=20)
check("/stop cancels a running task", any(t.startswith("Stopped after") for t in texts(snap)), texts(snap)[-3:])

ARGV_LOG.write_text("")
bot.CLAUDE_BIN = STALE
bot.state.update("555", session_id="dead-session")
push(555, "recover please")
snap = wait_for(lambda s: any("recovered fine" in t for t in texts(s)), timeout=20)
check("stale session recovered", any("recovered fine" in t for t in texts(snap)), texts(snap)[-3:])
attempts = argv_lines()
check("retried exactly twice", len(attempts) == 2, attempts)
check("first attempt used --resume", bool(attempts) and "--resume" in attempts[0])
check("retry dropped --resume", len(attempts) > 1 and "--resume" not in attempts[1])
check("new session id stored after recovery", read_state()["555"]["session_id"] == "s-new", read_state())

# --------------------------------------------------------------------------
# Machine observation commands
# --------------------------------------------------------------------------

push(555, "/help")
snap = wait_for(lambda s: any("/screenshot" in t for t in texts(s)))
help_text = next((t for t in texts(snap) if "/screenshot" in t), "")
check("/help lists the watch commands", all(c in help_text for c in ("/screenshot", "/sys", "/ps")))
check("/help lists /wake", "/wake" in help_text)
check("/help lists /cycle", "/cycle" in help_text)
check("/help lists /shots", "/shots" in help_text)
check("/help lists /version", "/version" in help_text)
check("/help lists /schedule", "/schedule" in help_text)
check("/help lists /wakers", "/wakers" in help_text)
check("/help lists /quiet", "/quiet" in help_text)
check("/help lists /wakeup", "/wakeup" in help_text)
check("/help lists /ready", "/ready" in help_text)
check("/help lists /find", "/find" in help_text)
check("/help fits in one message", 0 < len(help_text) < 4000, len(help_text))

push(555, "/sys")
snap = wait_for(lambda s: any(socket.gethostname() in t for t in texts(s)), timeout=40)
check("/sys reports the machine", any(socket.gethostname() in t for t in texts(snap)), texts(snap)[-2:])

push(555, "/ps")
snap = wait_for(lambda s: any("%CPU" in t or "CPU(s)" in t for t in texts(s)), timeout=40)
check("/ps lists processes", any("%CPU" in t or "CPU(s)" in t for t in texts(snap)), texts(snap)[-2:])

# A real capture cannot be assumed (CI and containers are headless), so drive
# both branches with a stubbed sysmon.screenshot.
PNG = b"\x89PNG\r\n\x1a\n" + b"fake image bytes" * 40
real_screenshot = bot.sysmon.screenshot

bot.sysmon.screenshot = lambda monitor=0: (PNG, "")
push(555, "/screenshot")
snap = wait_for(lambda s: any(m == "sendPhoto" for m, _ in s), timeout=30)
check("/screenshot sends a photo", any(m == "sendPhoto" for m, _ in snap))
check("upload_photo action sent", any(p.get("action") == "upload_photo" for m, p in snap if m == "sendChatAction"))

# If Telegram refuses the photo, the bytes must still reach the user as a file.
mark = len(sent)
reject.add("sendPhoto")
push(555, "/screenshot")
snap = wait_for(lambda s: any(m == "sendDocument" for m, _ in s[mark:]), timeout=30)
check("a rejected photo falls back to a document", any(m == "sendDocument" for m, _ in snap[mark:]))
reject.discard("sendPhoto")

bot.sysmon.screenshot = lambda monitor=0: (None, "No display found (DISPLAY and WAYLAND_DISPLAY are both unset).")
push(555, "/screenshot")
snap = wait_for(lambda s: any("No display found" in t for t in texts(s)), timeout=30)
check("a failed screenshot explains itself", any("No display found" in t for t in texts(snap)))

bot.sysmon.screenshot = real_screenshot

# --- two monitors ------------------------------------------------------------

# A capture that came back smaller than the desktop used to be something you
# had to notice by eye; the caption carries the size now.
def _png_of(width: int, height: int) -> bytes:
    return (b"\x89PNG\r\n\x1a\n" + b"\x00" * 8
            + width.to_bytes(4, "big") + height.to_bytes(4, "big") + b"rest" * 20)


check("a PNG's size is read from its header",
      bot.sysmon.png_size(_png_of(3840, 1080)) == (3840, 1080))
check("anything that is not a PNG has no size", bot.sysmon.png_size(b"nope") is None)
check("a truncated PNG has no size either", bot.sysmon.png_size(b"\x89PNG\r\n\x1a\n") is None)

asked_monitor: list[int] = []
bot.sysmon.screenshot = lambda monitor=0: (
    asked_monitor.append(monitor), (_png_of(3840, 1080), "")
)[1]

mark = len(sent)
push(555, "/screenshot")
snap = wait_for(lambda s: any(m == "sendPhoto" for m, _ in s[mark:]), timeout=30)
shot = [p for m, p in snap[mark:] if m == "sendPhoto"][-1]
check("/screenshot asks for every monitor", asked_monitor == [0], asked_monitor)
check("the caption says so", "all monitors" in str(shot.get("caption", "")), shot)
check("and carries the size that came back",
      "3840x1080" in str(shot.get("caption", "")), shot)

asked_monitor.clear()
mark = len(sent)
push(555, "/screenshot 2")
snap = wait_for(lambda s: any(m == "sendPhoto" for m, _ in s[mark:]), timeout=30)
shot = [p for m, p in snap[mark:] if m == "sendPhoto"][-1]
check("/screenshot 2 asks for the second monitor", asked_monitor == [2], asked_monitor)
check("and the caption names it", "monitor 2" in str(shot.get("caption", "")), shot)

asked_monitor.clear()
mark = len(sent)
push(555, "/screenshot both please")
snap = wait_for(lambda s: any(m == "sendPhoto" for m, _ in s[mark:]), timeout=30)
check("words are not a monitor number", asked_monitor == [0], asked_monitor)

bot.sysmon.screen_layout = lambda: "1. 1920x1080 at 0,0 (main)\n2. 1920x1080 at 1920,0\nAll together: 3840x1080"
mark = len(sent)
push(555, "/screens")
snap = wait_for(lambda s: any("All together" in t for t in texts(s[mark:])), timeout=30)
layout = next(t for t in texts(snap[mark:]) if "All together" in t)
check("/screens lists both monitors", layout.count("1920x1080") == 2, layout)
check("and the size of the two together", "3840x1080" in layout, layout)

# A capture that fails still explains itself rather than sending nothing.
bot.sysmon.screenshot = lambda monitor=0: (None, "Screenshot failed. No session.")
mark = len(sent)
push(555, "/screenshot")
snap = wait_for(lambda s: any("Screenshot failed" in t for t in texts(s[mark:])), timeout=30)
check("a failed capture is explained",
      not any(m == "sendPhoto" for m, _ in snap[mark:]), [m for m, _ in snap[mark:]])

bot.sysmon.screenshot = lambda monitor=0: (PNG, "")




# --- one bot at a time -------------------------------------------------------

# Two copies both long-poll Telegram and steal each other's messages, and the
# older one answers as if the new code had never been started.
real_lock_path = bot.LOCK_PATH
bot.LOCK_PATH = pathlib.Path(TMP) / "instance.lock"

bot.LOCK_PATH.write_text("")
check("an empty lock file holds no pid", bot.read_lock() is None)
bot.LOCK_PATH.write_text("not a number\n")
check("a corrupt lock file holds no pid", bot.read_lock() is None)
bot.LOCK_PATH.unlink()
check("a missing lock file holds no pid", bot.read_lock() is None)

bot.claim_lock()
check("starting writes our own pid", bot.read_lock() == os.getpid(), bot.LOCK_PATH.read_text())

# A lock left behind by a crash must not keep the bot down for good.
dead = 999999
while bot.sysmon.pid_alive(dead):
    dead -= 1
bot.LOCK_PATH.write_text(f"{dead}\n")
bot.claim_lock()
check("a stale lock is taken over", bot.read_lock() == os.getpid(), bot.LOCK_PATH.read_text())

# A live holder is the one case that stops a start.
bot.LOCK_PATH.write_text("4242\n")
real_alive = bot.sysmon.pid_alive
bot.sysmon.pid_alive = lambda pid: pid == 4242
stopped = False
try:
    bot.claim_lock()
except SystemExit as exc:
    stopped = exc.code == 1
check("a second copy refuses to start", stopped)
check("and leaves the running copy's lock alone", bot.read_lock() == 4242, bot.LOCK_PATH.read_text())

# A lock we do not own is never deleted on the way out.
bot.release_lock()
check("release leaves another pid's lock in place", bot.read_lock() == 4242)
bot.sysmon.pid_alive = real_alive

bot.LOCK_PATH.write_text(f"{os.getpid()}\n")
bot.release_lock()
check("release drops our own lock", not bot.LOCK_PATH.exists())

# A lock file that cannot be written is a warning, not a reason to stay down.
bot.LOCK_PATH = pathlib.Path("/no/such/directory/instance.lock")
survived = True
try:
    bot.claim_lock()
except SystemExit:
    survived = False
check("an unusable lock path never blocks startup", survived)

bot.LOCK_PATH = real_lock_path




# --- reaching files from a phone ---------------------------------------------

# Away from the machine, the question is nearly always "where is that file"
# and "send it to me", and a full path typed on a phone is not the answer.
work_before_files = read_state()["555"].get("work_dir")
bot.state.update("555", work_dir=str(WORK))
FILES = WORK / "papers"
FILES.mkdir(exist_ok=True)
(FILES / "homework.docx").write_text("essay")
(FILES / "homework-old.docx").write_text("draft")
(FILES / "budget.xlsx").write_text("numbers")
noise = FILES / "node_modules"
noise.mkdir(exist_ok=True)
(noise / "homework.docx").write_text("not this one")

mark = len(sent)
push(555, f"/find homework")
snap = wait_for(lambda s: any("match" in t for t in texts(s[mark:])), timeout=30)
answer = next(t for t in texts(snap[mark:]) if "match" in t)
check("/find finds the file", "homework.docx" in answer, answer)
check("and its near neighbours too", "homework-old.docx" in answer, answer)
check("but not what it was not asked for", "budget.xlsx" not in answer, answer)
check("folders nobody searches are skipped", "node_modules" not in answer, answer)
check("the exact name comes first",
      answer.index("homework.docx") < answer.index("homework-old.docx"), answer)
check("it says how to fetch one", "/get" in answer, answer)

mark = len(sent)
push(555, "/find")
snap = wait_for(lambda s: any("Usage: /find" in t for t in texts(s[mark:])), timeout=20)
check("/find with nothing explains itself",
      any("Usage: /find" in t for t in texts(snap[mark:])))

mark = len(sent)
push(555, "/find zzzznothing")
snap = wait_for(lambda s: any("Nothing named" in t for t in texts(s[mark:])), timeout=30)
check("a miss says where it looked",
      any(str(WORK) in t for t in texts(snap[mark:])), texts(snap[mark:]))

mark = len(sent)
push(555, "/recent 5")
snap = wait_for(lambda s: any("Last" in t and "changed" in t for t in texts(s[mark:])),
                timeout=30)
recent = next(t for t in texts(snap[mark:]) if "changed" in t)
check("/recent lists the newest files", "homework" in recent or "budget" in recent, recent)
check("with a size and a time on each row",
      re.search(r"\d\d-\d\d \d\d:\d\d", recent) is not None, recent)
check("it honours the count asked for", recent.count("\n") <= 8, recent)

mark = len(sent)
push(555, "/recent /no/such/folder")
snap = wait_for(lambda s: any("Not a folder" in t for t in texts(s[mark:])), timeout=20)
check("a folder that is not there is refused",
      any("Not a folder" in t for t in texts(snap[mark:])))

# A whole folder, bundled and sent, because /get is one file at a time.
mark = len(sent)
push(555, f"/zip {FILES}")
snap = wait_for(lambda s: any(m == "sendDocument" for m, _ in s[mark:]), timeout=30)
docs = [p for m, p in snap[mark:] if m == "sendDocument"]
check("/zip sends an archive", len(docs) == 1, len(docs))
check("named after the folder", "papers" in str(docs[0].get("caption", "")), docs[0])

mark = len(sent)
push(555, "/zip")
snap = wait_for(lambda s: any("Usage: /zip" in t for t in texts(s[mark:])), timeout=20)
check("/zip with nothing explains itself", any("Usage: /zip" in t for t in texts(snap[mark:])))

mark = len(sent)
push(555, f"/zip {FILES / 'homework.docx'}")
snap = wait_for(lambda s: any("Not a folder" in t for t in texts(s[mark:])), timeout=20)
check("/zip refuses a single file, since /get already sends one",
      any("Not a folder" in t for t in texts(snap[mark:])))

# An archive too big for Telegram is left on disk rather than half-sent.
real_cap = bot.MAX_UPLOAD_BYTES
bot.MAX_UPLOAD_BYTES = 1
mark = len(sent)
push(555, f"/zip {FILES}")
snap = wait_for(lambda s: any("stops at 50MB" in t for t in texts(s[mark:])), timeout=30)
check("an oversized zip is not sent",
      not any(m == "sendDocument" for m, _ in snap[mark:]), [m for m, _ in snap[mark:]])
check("and its path is handed over instead",
      any(".zip" in t for t in texts(snap[mark:])), texts(snap[mark:]))
bot.MAX_UPLOAD_BYTES = real_cap
bot.state.update("555", work_dir=work_before_files)

# --- /wakeup: an alarm for a time you pick -----------------------------------

alarms: list[int] = []
cancelled_alarms: list[int] = []
bot.sysmon.schedule_wake_at = lambda m: (
    alarms.append(m), (True, "Alarm set. The machine will wake itself at 14:30.")
)[1]
bot.sysmon.cancel_wake_at = lambda: (
    cancelled_alarms.append(1), (True, "The one-off alarm is gone.")
)[1]

# A count of minutes, and a time on the clock, both from the same command.
check("a count of minutes is taken as such", bot.minutes_until("45") == 45)
check("a clock time is measured from now", isinstance(bot.minutes_until("14:30"), int))
check("a time already past today lands tomorrow",
      0 < bot.minutes_until(time.strftime("%H:%M")) <= 24 * 60,
      bot.minutes_until(time.strftime("%H:%M")))
check("nonsense is not a time", bot.minutes_until("soon") is None)
check("an impossible clock time is refused", bot.minutes_until("99:99") is None)

mark = len(sent)
push(555, "/wakeup 45")
snap = wait_for(lambda s: any("Alarm set" in t for t in texts(s[mark:])), timeout=20)
check("/wakeup 45 sets an alarm for 45 minutes", alarms == [45], alarms)
check("and says how far off that is",
      any("45m" in t for t in texts(snap[mark:])), texts(snap[mark:]))

alarms.clear()
mark = len(sent)
push(555, "/wakeup 14:30")
snap = wait_for(lambda s: any("Alarm set" in t for t in texts(s[mark:])), timeout=20)
check("a clock time also sets one", len(alarms) == 1, alarms)
check("never in the past", alarms[0] > 0, alarms)

alarms.clear()
mark = len(sent)
push(555, "/wakeup")
snap = wait_for(lambda s: any("Usage:" in t for t in texts(s[mark:])), timeout=20)
check("/wakeup alone explains itself", alarms == [], alarms)
check("and says why it must be set while awake",
      any("cannot hear you" in t for t in texts(snap[mark:])), texts(snap[mark:]))

# "Now" is a natural thing to type, and reading the message at all means the
# machine is up - so it gets an answer rather than the usage text.
alarms.clear()
mark = len(sent)
push(555, "/wakeup now")
snap = wait_for(lambda s: any("already awake" in t for t in texts(s[mark:])), timeout=20)
check("/wakeup now sets no alarm", alarms == [], alarms)
check("it says what to send instead",
      any("/awake on" in t for t in texts(snap[mark:])), texts(snap[mark:]))

mark = len(sent)
push(555, "/wakeup tomorrow morning")
snap = wait_for(lambda s: any("Usage:" in t for t in texts(s[mark:])), timeout=20)
check("words set no alarm", alarms == [], alarms)

mark = len(sent)
push(555, "/wakeup 20000")
snap = wait_for(lambda s: any("more than a week" in t for t in texts(s[mark:])), timeout=20)
check("an absurd distance is refused", alarms == [], alarms)

mark = len(sent)
push(555, "/wakeup off")
snap = wait_for(lambda s: any("alarm is gone" in t for t in texts(s[mark:])), timeout=20)
check("/wakeup off clears it", cancelled_alarms == [1], cancelled_alarms)

# An alarm Windows refuses must not be reported as set.
bot.sysmon.schedule_wake_at = lambda m: (False, "Could not set the alarm:\naccess denied")
mark = len(sent)
push(555, "/wakeup 30")
snap = wait_for(lambda s: any("Could not set" in t for t in texts(s[mark:])), timeout=20)
check("a refused alarm is not claimed as set",
      not any("Alarm set" in t for t in texts(snap[mark:])), texts(snap[mark:]))

# --- noticing that a newer version exists ------------------------------------

# A command built but not pulled answers exactly like one that was never
# built, and from the chat there is no way to tell the two apart. So the bot
# looks for itself rather than waiting to be asked.
real_git_uc = bot.git
bot.state.update(bot.MACHINE_KEY, update_told=None, quiet=None)
bot._last_update_check = 0.0

git_log_uc: list[tuple] = []


def _git_behind(*args, timeout=120):
    git_log_uc.append(args)
    if args[0] == "fetch":
        return 0, ""
    if args[0] == "rev-parse":
        return 0, "abc123def456"
    if args[0] == "log":
        return 0, "f2ee301 Capture the whole desktop\n5758814 Say something when the alarm"
    return 1, ""


bot.git = _git_behind
mark = len(sent)
bot.check_for_updates(force=True)
said = texts(sent[mark:])
check("a newer version is announced", any("newer version" in t for t in said), said)
check("with how many commits", any("2 commit" in t for t in said), said)
check("and what they were", any("Capture the whole desktop" in t for t in said), said)
check("and what to do about it", any("/update" in t for t in said), said)
check("it fetched before deciding", ("fetch", "--quiet") in git_log_uc, git_log_uc)

# Once per version, not once per check.
mark = len(sent)
bot.check_for_updates(force=True)
check("the same version is not announced twice",
      not any("newer version" in t for t in texts(sent[mark:])), texts(sent[mark:]))

# A newer commit than the one already mentioned is worth mentioning.
bot.git = lambda *a, timeout=120: (
    (0, "") if a[0] == "fetch"
    else (0, "999zzz") if a[0] == "rev-parse"
    else (0, "aaa1111 Something newer")
)
mark = len(sent)
bot.check_for_updates(force=True)
check("a version after that one is announced",
      any("Something newer" in t for t in texts(sent[mark:])), texts(sent[mark:]))

# Nothing waiting is silence, not a message saying so.
bot.git = lambda *a, timeout=120: (
    (0, "") if a[0] == "fetch" else (0, "999zzz") if a[0] == "rev-parse" else (0, "")
)
mark = len(sent)
bot.check_for_updates(force=True)
check("being up to date is not worth a message",
      not any("newer version" in t for t in texts(sent[mark:])), texts(sent[mark:]))

# No network, no noise.
bot.git = lambda *a, timeout=120: (128, "fatal: could not read from remote")
mark = len(sent)
bot.check_for_updates(force=True)
check("a failed fetch says nothing at all",
      not any("newer version" in t for t in texts(sent[mark:])), texts(sent[mark:]))

# Not at three in the morning.
bot.git = _git_behind
bot.state.update(bot.MACHINE_KEY, update_told=None)
real_quiet_uc = bot.in_quiet_hours
bot.in_quiet_hours = lambda now=None: True
mark = len(sent)
bot.check_for_updates(force=True)
check("quiet hours are quiet about this too",
      not any("newer version" in t for t in texts(sent[mark:])), texts(sent[mark:]))
bot.in_quiet_hours = real_quiet_uc

# And it does not go looking on every round of the loop.
bot.state.update(bot.MACHINE_KEY, update_told=None)
bot._last_update_check = time.time()
git_log_uc.clear()
bot.check_for_updates()
check("checks are spaced out, not run every tick", git_log_uc == [], git_log_uc)
check("six hours apart", bot.UPDATE_CHECK_SECONDS == 6 * 3600, bot.UPDATE_CHECK_SECONDS)

bot.git = real_git_uc
bot.state.update(bot.MACHINE_KEY, update_told=None)

# --- the wake you actually asked for -----------------------------------------

# Every other wake is background noise; this one is the moment you were
# waiting for, so it is said out loud even mid-cycle and even at night.
bot.sysmon.schedule_wake_at = lambda m: (
    alarms.append(m), (True, "Alarm set. The machine will wake itself at 14:30.")
)[1]
bot.state.update(bot.MACHINE_KEY, alarm_at=None)
bot.stop_cycle()
bot.cancel_wake_grace()
check("no alarm means no alarm wake", not bot.alarm_came_due())

bot.state.update(bot.MACHINE_KEY, alarm_at=time.time() + 3600)
check("an alarm still an hour off has not come due", not bot.alarm_came_due())
check("and is left standing", bot.state.get(bot.MACHINE_KEY).get("alarm_at") is not None)

# Windows wakes a minute either side of the time it was given.
bot.state.update(bot.MACHINE_KEY, alarm_at=time.time() + 60)
check("an alarm a minute early counts", bot.alarm_came_due())
check("and is cleared once it has fired",
      bot.state.get(bot.MACHINE_KEY).get("alarm_at") is None)
check("so it never fires twice", not bot.alarm_came_due())

alarms.clear()
mark = len(sent)
push(555, "/wakeup 30")
snap = wait_for(lambda s: any("Alarm set" in t for t in texts(s[mark:])), timeout=20)
check("setting an alarm records when it is due",
      isinstance(bot.state.get(bot.MACHINE_KEY).get("alarm_at"), float),
      bot.state.get(bot.MACHINE_KEY).get("alarm_at"))
check("and promises to speak up",
      any("the moment it is up" in t for t in texts(snap[mark:])), texts(snap[mark:]))

# The wake it causes is announced and held, even with a cycle running.
bot.state.update(bot.MACHINE_KEY, alarm_at=time.time() - 10)
schedule_lookup_before = bot.sysmon.wake_schedule_minutes
bot.sysmon.wake_schedule_minutes = lambda: 60
bot.adopt_schedule()
mark = len(sent)
bot.watch_tick(gap=60 * 60)
said = texts(sent[mark:])
check("the alarm wake is announced even mid-cycle",
      any("Up, as you asked" in t for t in said), said)
check("and the machine is held up for it", bot._grace_until is not None)
bot.cancel_wake_grace()

# Even inside the quiet hours: you asked for it, so it is not noise.
bot.state.update(bot.MACHINE_KEY, alarm_at=time.time() - 10)
real_quiet = bot.in_quiet_hours
bot.in_quiet_hours = lambda now=None: True
mark = len(sent)
bot.watch_tick(gap=60 * 60)
check("quiet hours do not silence the alarm you set",
      any("Up, as you asked" in t for t in texts(sent[mark:])), texts(sent[mark:]))
bot.in_quiet_hours = real_quiet
bot.cancel_wake_grace()

# A wake with no alarm behind it goes back to being a quiet cycle tick.
mark = len(sent)
bot.watch_tick(gap=60 * 60)
check("an ordinary tick is still silent", texts(sent[mark:]) == [], texts(sent[mark:]))

cancelled_alarms.clear()
bot.state.update(bot.MACHINE_KEY, alarm_at=time.time() + 600)
mark = len(sent)
push(555, "/wakeup off")
snap = wait_for(lambda s: any("alarm is gone" in t for t in texts(s[mark:])), timeout=20)
check("calling it off forgets it was ever due",
      bot.state.get(bot.MACHINE_KEY).get("alarm_at") is None)

# Nonsense in the stored value must not become an announcement.
bot.state.update(bot.MACHINE_KEY, alarm_at="soon")
check("an unreadable alarm time is ignored", not bot.alarm_came_due())
bot.state.update(bot.MACHINE_KEY, alarm_at=None)

bot.sysmon.wake_schedule_minutes = schedule_lookup_before
bot.scheduled_wake_minutes = None
bot.stop_cycle()

# --- one tap to be usable ----------------------------------------------------

# No button can wake a sleeping machine - a tap is a message, and a sleeping
# machine reads none. What it can do is take effect the moment the machine is
# up, and say so then rather than when the tap was made.
bot.cancel_wake_grace()

mark = len(sent)
push(555, "/ready")
snap = wait_for(lambda s: any("yours for the next" in t for t in texts(s[mark:])), timeout=20)
check("/ready holds the machine awake", bot._grace_until is not None)
check("and says for how long",
      any("40 minutes" in t for t in texts(snap[mark:])), texts(snap[mark:]))
check("and that there is no waiting from here",
      any("no waiting" in t for t in texts(snap[mark:])), texts(snap[mark:]))
check("and how to keep it up longer",
      any("/awake on" in t for t in texts(snap[mark:])), texts(snap[mark:]))

# Tapping it twice does not stack two countdowns.
first = bot._grace_until
mark = len(sent)
push(555, "/ready")
wait_for(lambda s: any("yours for the next" in t for t in texts(s[mark:])), timeout=20)
check("a second tap restarts the hold rather than stacking",
      bot._grace_until is not None and bot._grace_until >= first, (first, bot._grace_until))
bot.cancel_wake_grace()

# The same thing from the button.
mark = len(sent)
push(555, "/wakeup")
snap = wait_for(lambda s: any(p.get("reply_markup") for m, p in s[mark:]
                             if m == "sendMessage"), timeout=20)
offer = next(p for m, p in snap[mark:] if m == "sendMessage" and p.get("reply_markup"))
rows = offer["reply_markup"]["inline_keyboard"]
check("the first button is the one that needs no thinking about",
      rows[0][0]["callback_data"] == "ready:now", rows[0])
check("and it is labelled for what it does",
      rows[0][0]["text"] == "Use it now", rows[0])

bot.cancel_wake_grace()
mark = len(sent)
push_button(555, "ready:now")
snap = wait_for(lambda s: any("yours for the next" in t for t in texts(s[mark:])), timeout=20)
check("the button does what the command does", bot._grace_until is not None)
answers = [p for m, p in snap[mark:] if m == "answerCallbackQuery"]
check("and the press is answered", answers, answers)
bot.cancel_wake_grace()

# --- buttons -----------------------------------------------------------------

# Typing /wakeup 5 and tapping a button do the same thing, but only one of them
# feels like a remote control, and that is what a phone is for.
alarms.clear()
bot.sysmon.schedule_wake_at = lambda m: (
    alarms.append(m), (True, "Alarm set. The machine will wake itself at 14:30.")
)[1]

mark = len(sent)
push(555, "/wakeup")
snap = wait_for(lambda s: any(p.get("reply_markup") for m, p in s[mark:]
                             if m == "sendMessage"), timeout=20)
offer = next(p for m, p in snap[mark:] if m == "sendMessage" and p.get("reply_markup"))
rows = offer["reply_markup"]["inline_keyboard"]
labels = [b["text"] for row in rows for b in row]
data = [b["callback_data"] for row in rows for b in row]
check("/wakeup offers buttons", len(labels) >= 4, labels)
check("with a five minute one", "5 min" in labels, labels)
check("and a way to call it off", "wake:off" in data, data)
check("every button carries one of our own values",
      all(d in ("wake:off", "ready:now") or d.split(":")[1].isdigit() for d in data), data)
check("no alarm is set just by offering", alarms == [], alarms)

alarms.clear()
mark = len(sent)
push_button(555, "wake:5")
snap = wait_for(lambda s: alarms != [], timeout=20)
check("tapping five minutes sets it for five", alarms == [5], alarms)
answers = [p for m, p in snap[mark:] if m == "answerCallbackQuery"]
check("the press is answered, so the button stops spinning", answers, answers)
check("and the answer says what happened",
      any("5" in str(a.get("text", "")) for a in answers), answers)

alarms.clear()
cancelled_alarms.clear()
push_button(555, "wake:off")
wait_for(lambda s: cancelled_alarms != [], timeout=20)
check("the cancel button clears the alarm", cancelled_alarms == [1], cancelled_alarms)

# A callback can carry any text at all, so nothing in it is taken on trust.
# Seven minutes is a perfectly good thing to type, and no button offers it -
# so a press claiming to be one did not come from a button of ours.
alarms.clear()
mark = len(sent)
push_button(555, "wake:7")
snap = wait_for(lambda s: any(m == "answerCallbackQuery" for m, _ in s[mark:]), timeout=20)
check("a value we never put on a button is refused", alarms == [], alarms)
check("even though typing it would have been fine", bot.minutes_until("7") == 7)

alarms.clear()
mark = len(sent)
push_button(555, "wake:99999")
snap = wait_for(lambda s: any(m == "answerCallbackQuery" for m, _ in s[mark:]), timeout=20)
check("an absurd value is refused too", alarms == [], alarms)

alarms.clear()
mark = len(sent)
push_button(555, "rm -rf /")
snap = wait_for(lambda s: any(m == "answerCallbackQuery" for m, _ in s[mark:]), timeout=20)
check("button data is never treated as a command", alarms == [], alarms)
check("and it is still answered rather than left spinning",
      any(m == "answerCallbackQuery" for m, _ in snap[mark:]))

alarms.clear()
mark = len(sent)
push_button(999, "wake:5")
snap = wait_for(lambda s: any(m == "answerCallbackQuery" for m, _ in s[mark:]), timeout=20)
check("a press from a chat that is not allowed sets nothing", alarms == [], alarms)

# --- quiet hours -------------------------------------------------------------

# Windows wakes itself at night for its own maintenance, and answering every
# one of those with a forty minute hold and a message is how a machine ends up
# on all night and a phone lights up at three in the morning.
bot.state.update(bot.MACHINE_KEY, quiet=None)
check("no quiet hours by default", bot.quiet_hours() is None)
check("and nothing counts as quiet", not bot.in_quiet_hours())

check("a clock time parses", bot.parse_clock("23:00") == 23 * 60)
check("a bare hour parses", bot.parse_clock("7") == 7 * 60)
check("a dotted time parses", bot.parse_clock("07.30") == 7 * 60 + 30)
check("an impossible hour is refused", bot.parse_clock("25:00") is None)
check("an impossible minute is refused", bot.parse_clock("07:75") is None)
check("words are not a time", bot.parse_clock("night") is None)

mark = len(sent)
push(555, "/quiet 23:00 07:00")
snap = wait_for(lambda s: any("Quiet between" in t for t in texts(s[mark:])), timeout=20)
check("the window is stored", bot.quiet_hours() == (23 * 60, 7 * 60), bot.quiet_hours())

midnight = time.mktime(time.strptime("2026-09-01 03:00", "%Y-%m-%d %H:%M"))
noon = time.mktime(time.strptime("2026-09-01 12:00", "%Y-%m-%d %H:%M"))
evening = time.mktime(time.strptime("2026-09-01 23:30", "%Y-%m-%d %H:%M"))
check("three in the morning is quiet", bot.in_quiet_hours(midnight))
check("half eleven at night is quiet", bot.in_quiet_hours(evening))
check("midday is not", not bot.in_quiet_hours(noon))

# A wake inside the window passes without a word, and without a hold.
bot.stop_cycle()
bot.cancel_wake_grace()
real_quiet_check = bot.in_quiet_hours
bot.in_quiet_hours = lambda now=None: True
mark = len(sent)
bot.watch_tick(gap=bot.WAKE_GAP + 600)
check("a night wake says nothing", texts(sent[mark:]) == [], texts(sent[mark:]))
check("and is not held awake", bot._grace_until is None, bot._grace_until)

# The same wake by day is announced as before.
bot.in_quiet_hours = lambda now=None: False
mark = len(sent)
bot.watch_tick(gap=bot.WAKE_GAP + 600)
check("a daytime wake is still announced",
      any("just woke up" in t for t in texts(sent[mark:])), texts(sent[mark:]))
check("and still held awake", bot._grace_until is not None)
bot.cancel_wake_grace()
bot.in_quiet_hours = real_quiet_check

mark = len(sent)
push(555, "/quiet")
snap = wait_for(lambda s: any("Quiet between 23:00 and 07:00" in t for t in texts(s[mark:])),
                timeout=20)
check("/quiet reports the window", bot.quiet_hours() == (23 * 60, 7 * 60))

mark = len(sent)
push(555, "/quiet 25:00 07:00")
snap = wait_for(lambda s: any("Usage:" in t for t in texts(s[mark:])), timeout=20)
check("an impossible window changes nothing", bot.quiet_hours() == (23 * 60, 7 * 60))

mark = len(sent)
push(555, "/quiet off")
snap = wait_for(lambda s: any("Quiet hours off" in t for t in texts(s[mark:])), timeout=20)
check("/quiet off clears the window", bot.quiet_hours() is None)

# Stored nonsense must never become a window.
bot.state.update(bot.MACHINE_KEY, quiet=["late", "early"])
check("unreadable stored hours are ignored", bot.quiet_hours() is None)
bot.state.update(bot.MACHINE_KEY, quiet=[0, 0])
check("a window of no length is ignored", bot.quiet_hours() is None)
bot.state.update(bot.MACHINE_KEY, quiet=None)

# --- /update and /restart: no more walking to the machine --------------------

real_execv = bot.os.execv
execs: list[list[str]] = []
bot.os.execv = lambda path, argv: execs.append(argv)

real_git = bot.git
real_compiles = bot.code_compiles
git_calls: list[tuple] = []

restart_lock_before = bot.LOCK_PATH
bot.LOCK_PATH = pathlib.Path(TMP) / "restart.lock"
bot.LOCK_PATH.write_text(f"{os.getpid()}\n")

# Restarting into code that will not parse leaves nothing running and no way
# to fix it from the chat, so it has to be checked first.
bot.code_compiles = lambda: (False, "SyntaxError: invalid syntax (line 12)")
mark = len(sent)
push(555, "/restart")
snap = wait_for(lambda s: any("Not restarting" in t for t in texts(s[mark:])), timeout=20)
check("broken code is never restarted into", execs == [], execs)
check("the error is passed on", any("SyntaxError" in t for t in texts(snap[mark:])))
check("and it says nothing was lost",
      any("still running the old version" in t for t in texts(snap[mark:])))
check("the lock is kept when we do not restart", bot.read_lock() == os.getpid())

bot.code_compiles = lambda: (True, "")
mark = len(sent)
push(555, "/restart")
# The message goes out before the exec, on purpose - once the process is
# replaced nothing else can be sent - so the reply arriving is not the end.
wait_for(lambda s: execs and any("Restarting" in t for t in texts(s[mark:])), timeout=20)
check("a good restart execs", len(execs) == 1, execs)
check("into the bot file", str(bot.BOT_FILE) in execs[0], execs[0])
check("with the running interpreter", execs[0][0] == sys.executable, execs[0])
check("and lets go of the lock first, so the new one can take it",
      not bot.LOCK_PATH.exists(), bot.LOCK_PATH.exists())

# /update: pull, check, then restart.
execs.clear()
bot.LOCK_PATH.write_text(f"{os.getpid()}\n")
bot.git = lambda *a, timeout=120: (git_calls.append(a), (1, "fatal: not a git repository"))[1]
mark = len(sent)
push(555, "/update")
snap = wait_for(lambda s: any("git pull failed" in t for t in texts(s[mark:])), timeout=20)
check("a failed pull never restarts", execs == [], execs)
check("and says what git said", any("not a git repository" in t for t in texts(snap[mark:])))
check("it pulls fast-forward only", git_calls and git_calls[-1] == ("pull", "--ff-only"),
      git_calls)

bot.git = lambda *a, timeout=120: (0, "Already up to date.")
mark = len(sent)
push(555, "/update")
snap = wait_for(lambda s: any("Already on the newest" in t for t in texts(s[mark:])), timeout=20)
check("nothing new means no restart", execs == [], execs)

bot.git = lambda *a, timeout=120: (0, "Updating 0f665c3..9658cd0\nFast-forward")
bot.code_compiles = lambda: (False, "IndentationError: unexpected indent")
mark = len(sent)
push(555, "/update")
snap = wait_for(lambda s: any("will not start" in t for t in texts(s[mark:])), timeout=20)
check("code pulled but broken does not restart", execs == [], execs)
check("and says you can still reach it",
      any("still reach me" in t for t in texts(snap[mark:])), texts(snap[mark:]))

bot.code_compiles = lambda: (True, "")
mark = len(sent)
push(555, "/update")
snap = wait_for(lambda s: execs and any("Restarting" in t for t in texts(s[mark:])), timeout=20)
check("a good update restarts", len(execs) == 1, execs)
check("it names the commit it landed on",
      any("Pulled:" in t for t in texts(snap[mark:])), texts(snap[mark:]))


# The real compile check must pass against the code in this repo.
bot.code_compiles = real_compiles
okay, problem = bot.code_compiles()
check("the code in this repo compiles", okay, problem)

bot.git = real_git
bot.os.execv = real_execv
bot.LOCK_PATH = restart_lock_before

# --- the / menu: in step with the code, and yours to choose ------------------

# Telegram keeps the menu on its own servers, so a command added to the code
# stayed invisible until somebody re-ran the wizard. The bot publishes it now.
mark = len(sent)
bot.refresh_menus()
menus = [p for m, p in sent[mark:] if m == "setMyCommands"]
check("startup publishes a menu", len(menus) >= 1, len(menus))
published = [c["command"] for c in menus[0]["commands"]]
check("the published menu comes from the catalogue",
      set(published) <= set(bot_commands.NAMES), published)
check("the newest commands are in it",
      {"cycle", "schedule", "shots"} <= set(published), published)
check("the first publish is for everyone", "scope" not in menus[0], menus[0])

check("a chat with no choice gets the default",
      bot.chat_menu("555") == list(bot_commands.DEFAULT_MENU), bot.chat_menu("555"))

mark = len(sent)
push(555, "/menu")
snap = wait_for(lambda s: any("In your menu now" in t for t in texts(s[mark:])), timeout=20)
listing = next(t for t in texts(snap[mark:]) if "In your menu now" in t)
check("/menu shows what is in the menu", "/screenshot" in listing, listing)
check("and what else could be", "not in the menu" in listing, listing)

mark = len(sent)
push(555, "/menu screenshot cycle sys")
snap = wait_for(lambda s: any("Your menu is now" in t for t in texts(s[mark:])), timeout=20)
check("a chosen menu is stored", read_state()["555"]["menu"] == ["screenshot", "sys", "cycle"],
      read_state()["555"].get("menu"))
sent_menu = [p for m, p in snap[mark:] if m == "setMyCommands"][-1]
check("it is published for this chat only",
      sent_menu.get("scope", {}).get("type") == "chat", sent_menu)
check("addressed to the right chat",
      str(sent_menu.get("scope", {}).get("chat_id")) == "555", sent_menu)
check("with exactly what was asked for",
      [c["command"] for c in sent_menu["commands"]] == ["screenshot", "sys", "cycle"],
      sent_menu["commands"])

# Typed in any order, the menu reads in catalogue order.
mark = len(sent)
push(555, "/menu sys screenshot")
snap = wait_for(lambda s: any("Your menu is now" in t for t in texts(s[mark:])), timeout=20)
check("the order is the catalogue's, not the typing order",
      read_state()["555"]["menu"] == ["screenshot", "sys"], read_state()["555"]["menu"])

# A slash in front, or commas between, is what people actually type.
mark = len(sent)
push(555, "/menu /sys, /help")
snap = wait_for(lambda s: any("Your menu is now" in t for t in texts(s[mark:])), timeout=20)
check("slashes and commas are tolerated",
      read_state()["555"]["menu"] == ["sys", "help"], read_state()["555"]["menu"])

mark = len(sent)
push(555, "/menu sys nonsense")
snap = wait_for(lambda s: any("No such command" in t for t in texts(s[mark:])), timeout=20)
check("an unknown name changes nothing",
      read_state()["555"]["menu"] == ["sys", "help"], read_state()["555"]["menu"])
check("and the unknown one is named",
      any("/nonsense" in t for t in texts(snap[mark:])), texts(snap[mark:]))

mark = len(sent)
push(555, "/menu all")
snap = wait_for(lambda s: any("Your menu is now" in t for t in texts(s[mark:])), timeout=20)
check("all means every command", read_state()["555"]["menu"] == list(bot_commands.NAMES),
      read_state()["555"]["menu"])

mark = len(sent)
push(555, "/menu reset")
snap = wait_for(lambda s: any("Your menu is now" in t for t in texts(s[mark:])), timeout=20)
check("reset forgets the choice", read_state()["555"].get("menu") is None,
      read_state()["555"].get("menu"))
check("and goes back to the default", bot.chat_menu("555") == list(bot_commands.DEFAULT_MENU))

# A stored name that no longer exists must not be published.
bot.state.update("555", menu=["sys", "removed_command"])
check("a stale stored name is dropped", bot.chat_menu("555") == ["sys"], bot.chat_menu("555"))
bot.state.update("555", menu=None)

# Telegram refusing the menu must not leave a lie behind.
mark = len(sent)
reject.add("setMyCommands")
push(555, "/menu sys")
snap = wait_for(lambda s: any("would not take" in t for t in texts(s[mark:])), timeout=20)
check("a refused menu says so", any("Nothing changed" in t for t in texts(snap[mark:])),
      texts(snap[mark:]))
reject.discard("setMyCommands")
bot.state.update("555", menu=None)

# --- /version: which copy of the code is answering ---------------------------

# Two clones of this repo are indistinguishable from the chat, so the bot has
# to be able to say where it is running from.
mark = len(sent)
push(555, "/version")
snap = wait_for(lambda s: any("Running from" in t for t in texts(s[mark:])), timeout=30)
report = next(t for t in texts(snap[mark:]) if "Running from" in t)
check("/version names the file it runs from", str(bot.BOT_FILE) in report, report)
check("/version dates the code", "File last changed:" in report, report)
check("/version reports the commit", "Commit:" in report, report)
check("/version lists the newest commands", "/cycle" in report and "/shots" in report, report)
check("/version says what a wrong path means", "git pull" in report, report)

check("the commit lookup never raises", isinstance(bot.running_commit(), str))

# --- a slash command we do not have -----------------------------------------

# Passing it to Claude instead gets Claude's own "unknown command" back, which
# reads like the bot itself is broken.
bot.CLAUDE_BIN = NORMAL
ARGV_LOG.write_text("")
mark = len(sent)
push(555, "/cycel 30")
snap = wait_for(lambda s: any("do not have" in t for t in texts(s[mark:])), timeout=20)
check("an unknown command is answered, not run", argv_lines() == [], argv_lines())
check("a near miss is suggested", any("/cycle" in t for t in texts(snap[mark:])),
      texts(snap[mark:]))
check("and it points at the list", any("/help" in t for t in texts(snap[mark:])))

mark = len(sent)
push(555, "/zzzzzz")
snap = wait_for(lambda s: any("do not have" in t for t in texts(s[mark:])), timeout=20)
check("nothing close means no guess", not any("Did you mean" in t for t in texts(snap[mark:])),
      texts(snap[mark:]))
check("an unknown command never becomes a task", argv_lines() == [], argv_lines())
check("it says how to send it as a task anyway",
      any("without the slash" in t for t in texts(snap[mark:])))
# A command that exists in the code but not in this process looks exactly the
# same from the chat, and the fix is one message rather than a trip to the PC.
check("it points at /update, the usual reason a command is missing",
      any("/update" in t for t in texts(snap[mark:])), texts(snap[mark:]))

# A path is not a command, and must still reach Claude.
mark = len(sent)
push(555, "/home/user/notes.txt tell me what is in this")
snap = wait_for(lambda s: argv_lines() != [], timeout=25)
check("a path still runs as a task", argv_lines() != [], argv_lines())
# Let it finish here: its own end-of-task photo would otherwise arrive in the
# middle of a later check and be mistaken for that check's photo.
wait_for(lambda s: any("Done. Prompt was" in t for t in texts(s[mark:])), timeout=30)

# The list behind the suggestions has to match what the chain really accepts.
import inspect as _inspect

chain = _inspect.getsource(bot.handle_command)
accepted = set(re.findall(r'cmd == "([a-z]+)"', chain))
for group in re.findall(r'cmd in \(([^)]*)\)', chain):
    accepted.update(re.findall(r'"([a-z]+)"', group))
check("every command the chain accepts is listed for suggestions",
      accepted <= set(bot.KNOWN_COMMANDS), sorted(accepted - set(bot.KNOWN_COMMANDS)))
check("and nothing listed has gone missing from the chain",
      set(bot.KNOWN_COMMANDS) <= accepted, sorted(set(bot.KNOWN_COMMANDS) - accepted))

# --- a picture of the screen after every task --------------------------------

bot.sysmon.screenshot = lambda monitor=0: (PNG, "")
bot.CLAUDE_BIN = NORMAL

check("screenshots after tasks are on to begin with", bot.shots_enabled("555"))

mark = len(sent)
push(555, "tidy the desktop")
snap = wait_for(lambda s: any(m == "sendPhoto" for m, _ in s[mark:]), timeout=30)
photos = [p for m, p in snap[mark:] if m == "sendPhoto"]
check("a finished task sends a photo", len(photos) == 1, len(photos))
check("the photo says which task it followed",
      any("tidy the desktop" in str(p.get("caption", "")) for p in photos), photos)
check("the answer is still sent as well",
      any("Done. Prompt was" in t for t in texts(snap[mark:])), texts(snap[mark:]))

# The picture matters most when the task did not work.
bot.CLAUDE_BIN = CRASH
mark = len(sent)
push(555, "this will fail")
snap = wait_for(lambda s: any(m == "sendPhoto" for m, _ in s[mark:]), timeout=30)
check("a failed task still shows the screen",
      any(m == "sendPhoto" for m, _ in snap[mark:]))
bot.CLAUDE_BIN = NORMAL

# A stopped task is not a finished one.
bot.CLAUDE_BIN = SLOW
mark = len(sent)
push(555, "take forever")
time.sleep(1.5)
push(555, "/stop")
snap = wait_for(lambda s: any(t.startswith("Stopped after") for t in texts(s[mark:])), timeout=25)
check("a stopped task sends no photo",
      not any(m == "sendPhoto" for m, _ in snap[mark:]),
      [m for m, _ in snap[mark:]])
bot.CLAUDE_BIN = NORMAL

mark = len(sent)
push(555, "/shots off")
snap = wait_for(lambda s: any("No more screenshots" in t for t in texts(s[mark:])), timeout=20)
check("/shots off is remembered", not bot.shots_enabled("555"))
check("and it survives a restart", read_state()["555"]["shots"] is False, read_state()["555"])

mark = len(sent)
push(555, "do something quiet")
snap = wait_for(lambda s: any("Done. Prompt was" in t for t in texts(s[mark:])), timeout=30)
time.sleep(0.4)
check("no photo once they are off",
      not any(m == "sendPhoto" for m, _ in sent[mark:]), [m for m, _ in sent[mark:]])

mark = len(sent)
push(555, "/screenshot")
snap = wait_for(lambda s: any(m == "sendPhoto" for m, _ in s[mark:]), timeout=30)
check("/screenshot still works with them off", any(m == "sendPhoto" for m, _ in snap[mark:]))

mark = len(sent)
push(555, "/shots")
snap = wait_for(lambda s: any("do not send" in t for t in texts(s[mark:])), timeout=20)
check("/shots reports the state it is in", not bot.shots_enabled("555"))

mark = len(sent)
push(555, "/shots maybe")
snap = wait_for(lambda s: any("Usage: /shots" in t for t in texts(s[mark:])), timeout=20)
check("/shots takes on or off, nothing else", not bot.shots_enabled("555"))

mark = len(sent)
push(555, "/shots on")
snap = wait_for(lambda s: any("after every task" in t for t in texts(s[mark:])), timeout=20)
check("/shots on turns them back on", bot.shots_enabled("555"))

# A screen that cannot be captured must not attach a complaint to every task.
bot.sysmon.screenshot = lambda monitor=0: (None, "No display found.")
mark = len(sent)
push(555, "one more task")
snap = wait_for(lambda s: any("Done. Prompt was" in t for t in texts(s[mark:])), timeout=30)
time.sleep(0.4)
check("a failed capture is not announced after every task",
      not any("No display found" in t for t in texts(sent[mark:])), texts(sent[mark:]))
check("and nothing is sent in its place",
      not any(m in ("sendPhoto", "sendDocument") for m, _ in sent[mark:]),
      [m for m, _ in sent[mark:]])

bot.sysmon.screenshot = lambda monitor=0: (PNG, "")

# Everything below this line was written before tasks took their own pictures,
# and a photo landing mid-check would race the reply it is waiting for. The
# behaviour is covered above; the rest of the file runs with it off.
bot.state.update("555", shots=False)

# The watch commands must not be reachable from an unauthorized chat.
mark = len(sent)
push(999, "/screenshot")
snap = wait_for(lambda s: any("private" in t for t in texts(s[mark:])), timeout=15)
check("unauthorized chat cannot screenshot", not any(m == "sendPhoto" for m, _ in snap[mark:]))

# --------------------------------------------------------------------------
# Watches - the bot speaking first
# --------------------------------------------------------------------------

mark = len(sent)
push(555, "/watches")
snap = wait_for(lambda s: any("Nothing is being watched" in t for t in texts(s[mark:])), timeout=20)
check("/watches is empty at first", any("Nothing is being watched" in t for t in texts(snap[mark:])))

mark = len(sent)
push(555, "/watch")
snap = wait_for(lambda s: any("Usage:" in t for t in texts(s[mark:])), timeout=20)
check("/watch with no argument explains itself", any("/watch disk 20" in t for t in texts(snap[mark:])))

mark = len(sent)
push(555, "/watch weather sunny")
snap = wait_for(lambda s: any("Usage:" in t for t in texts(s[mark:])), timeout=20)
check("an unknown watch kind is refused", any("/watch disk 20" in t for t in texts(snap[mark:])))

mark = len(sent)
push(555, "/watch disk lots")
snap = wait_for(lambda s: any("needs a number" in t for t in texts(s[mark:])), timeout=20)
check("a non-numeric threshold is refused", any("needs a number" in t for t in texts(snap[mark:])))

mark = len(sent)
push(555, "/watch disk 20")
snap = wait_for(lambda s: any("Watching:" in t for t in texts(s[mark:])), timeout=20)
check("/watch disk is accepted", any("disk free drops below 20GB" in t for t in texts(snap[mark:])), texts(snap[mark:]))
check("the watch is saved", len(read_state()["555"].get("watches", [])) == 1, read_state()["555"])

mark = len(sent)
push(555, "/watch process chrome")
wait_for(lambda s: any("chrome stops running" in t for t in texts(s[mark:])), timeout=20)
check("a second watch gets its own number",
      [w["id"] for w in read_state()["555"]["watches"]] == [1, 2], read_state()["555"]["watches"])

mark = len(sent)
push(555, "/watches")
snap = wait_for(lambda s: any("chrome stops running" in t for t in texts(s[mark:])), timeout=20)
listing = next(t for t in texts(snap[mark:]) if "chrome" in t)
check("/watches lists both", "1." in listing and "2." in listing, listing)

# Firing: edge-triggered, so a condition that stays true is reported once.
alerts: list[str] = []
real_send = bot.send_message
bot.send_message = lambda chat_id, text, reply_to=None: (alerts.append(text), real_send(chat_id, text, reply_to))[1]
bot.sysmon.disk_free_bytes = lambda path: 1 * 1024 ** 3       # 1GB free, under 20
bot.sysmon.process_running = lambda name: True

bot.check_watches()
check("a tripped watch alerts", any("Only 1.0GB of disk left" in a for a in alerts), alerts[-2:])
before = len(alerts)
bot.check_watches()
bot.check_watches()
check("it does not alert again while still true", len(alerts) == before, alerts[before:])

# Recovering, then tripping again, must alert a second time.
bot.sysmon.disk_free_bytes = lambda path: 500 * 1024 ** 3
bot.check_watches()
bot.sysmon.disk_free_bytes = lambda path: 1 * 1024 ** 3
bot.check_watches()
check("it alerts again after recovering", len(alerts) > before, alerts[-1:])

# A process watch fires on the process going away, not on it running.
before = len(alerts)
bot.sysmon.process_running = lambda name: False
bot.check_watches()
check("a process watch fires when it stops", any("chrome is no longer running" in a for a in alerts[before:]), alerts[before:])

# An unreadable probe must be skipped, not treated as tripped.
before = len(alerts)
bot.sysmon.disk_free_bytes = lambda path: None
bot.sysmon.process_running = lambda name: None
bot.check_watches()
check("an unreadable probe alerts nothing", len(alerts) == before, alerts[before:])
bot.send_message = real_send

mark = len(sent)
push(555, "/unwatch 1")
snap = wait_for(lambda s: any("Stopped watching number 1" in t for t in texts(s[mark:])), timeout=20)
check("/unwatch removes one", [w["id"] for w in read_state()["555"]["watches"]] == [2], read_state()["555"]["watches"])

mark = len(sent)
push(555, "/unwatch 99")
snap = wait_for(lambda s: any("no watch number 99" in t for t in texts(s[mark:])), timeout=20)
check("/unwatch on a missing number says so", any("no watch number 99" in t for t in texts(snap[mark:])))

mark = len(sent)
push(555, "/unwatch all")
snap = wait_for(lambda s: any("Stopped watching everything" in t for t in texts(s[mark:])), timeout=20)
check("/unwatch all clears them", read_state()["555"]["watches"] == [], read_state()["555"])

check("a disk watch is described in plain words",
      bot.describe_watch({"kind": "disk", "arg": "20"}) == "disk free drops below 20GB")
check("a file watch is described in plain words",
      "appears or changes" in bot.describe_watch({"kind": "file", "arg": "x.zip"}))

# --------------------------------------------------------------------------
# Remote control commands
# --------------------------------------------------------------------------

calls_media: list[tuple[str, int]] = []
bot.sysmon.press_media = lambda action, times=1: (calls_media.append((action, times)), (True, ""))[1]

for command, expected in [("/play", "playpause"), ("/pause", "playpause"),
                          ("/next", "next"), ("/prev", "previous")]:
    calls_media.clear()
    mark = len(sent)
    push(555, command)
    wait_for(lambda s: len(texts(s[mark:])) > 0, timeout=20)
    check(f"{command} sends {expected}", calls_media and calls_media[-1][0] == expected, calls_media)

calls_media.clear()
mark = len(sent)
push(555, "/vol up")
snap = wait_for(lambda s: any("Volume up" in t for t in texts(s[mark:])), timeout=20)
check("/vol up raises the volume", calls_media and calls_media[-1][0] == "volumeup", calls_media)
check("/vol up presses more than once", calls_media and calls_media[-1][1] > 1, calls_media)

mark = len(sent)
push(555, "/vol sideways")
snap = wait_for(lambda s: any("Usage: /vol" in t for t in texts(s[mark:])), timeout=20)
check("a bad /vol argument explains itself", any("Usage: /vol" in t for t in texts(snap[mark:])))

bot.sysmon.lock_screen = lambda: (True, "")
mark = len(sent)
push(555, "/lock")
snap = wait_for(lambda s: any("locked" in t for t in texts(s[mark:])), timeout=20)
check("/lock locks the screen", any("Screen locked" in t for t in texts(snap[mark:])))

# /awake reports and toggles; /sleep needs a deliberate word first.
awake_calls: list[bool] = []
bot.sysmon.awake_state = lambda: bool(awake_calls) and awake_calls[-1]
bot.sysmon.keep_awake = lambda on: (awake_calls.append(on), (True, "on" if on else "off"))[1]

mark = len(sent)
push(555, "/awake")
snap = wait_for(lambda s: any("Sleeping normally" in t for t in texts(s[mark:])), timeout=20)
check("/awake reports the resting state", any("Sleeping normally" in t for t in texts(snap[mark:])))

mark = len(sent)
push(555, "/awake on")
wait_for(lambda s: len(texts(s[mark:])) > 0, timeout=20)
check("/awake on holds it awake", awake_calls == [True], awake_calls)

mark = len(sent)
push(555, "/awake")
snap = wait_for(lambda s: any("Staying awake" in t for t in texts(s[mark:])), timeout=20)
check("/awake now reports it is held", any("Staying awake" in t for t in texts(snap[mark:])))

mark = len(sent)
push(555, "/awake off")
wait_for(lambda s: len(texts(s[mark:])) > 0, timeout=20)
check("/awake off releases it", awake_calls == [True, False], awake_calls)

mark = len(sent)
push(555, "/awake sideways")
snap = wait_for(lambda s: any("Usage: /awake" in t for t in texts(s[mark:])), timeout=20)
check("a bad /awake argument explains itself", any("Usage: /awake" in t for t in texts(snap[mark:])))

# A timer wake must hold the machine awake, so the notice can still be acted
# on by someone who is in a lesson when it arrives.
bot.cancel_wake_grace()
holds: list[bool] = []
bot.sysmon.keep_awake = lambda on: (holds.append(on), (True, "held" if on else "released"))[1]

bot.start_wake_grace()
check("a wake holds the machine awake", holds == [True], holds)
check("the countdown is running", bot._grace_until is not None)
check("the countdown is not over yet", bot.expire_wake_grace() is False)

bot._grace_until = time.time() - 1
check("an elapsed countdown releases once", bot.expire_wake_grace() is True)
check("releasing let it sleep", holds == [True, False], holds)
check("an elapsed countdown does not release twice", bot.expire_wake_grace() is False)

# /awake on during the countdown must make the hold open-ended.
holds.clear()
bot.start_wake_grace()
mark = len(sent)
push(555, "/awake on")
snap = wait_for(lambda s: any("no countdown" in t for t in texts(s[mark:])), timeout=20)
check("/awake on cancels the countdown", bot._grace_until is None)
check("/awake on says the hold is open-ended", any("no countdown" in t for t in texts(snap[mark:])), texts(snap[mark:]))
holds.clear()
check("a cancelled countdown never expires", bot.expire_wake_grace() is False)
check("a cancelled countdown never releases the hold", holds == [], holds)

# /awake off during the countdown must let it sleep straight away.
bot.start_wake_grace()
holds.clear()
mark = len(sent)
push(555, "/awake off")
wait_for(lambda s: len(texts(s[mark:])) > 0, timeout=20)
check("/awake off cancels the countdown", bot._grace_until is None)
check("/awake off releases immediately", holds and holds[-1] is False, holds)

check("the grace is forty minutes", bot.WAKE_GRACE_SECONDS == 40 * 60, bot.WAKE_GRACE_SECONDS)
bot.cancel_wake_grace()

slept: list[int] = []
bot.sysmon.sleep_now = lambda: (slept.append(1), (True, "Going to sleep."))[1]
mark = len(sent)
push(555, "/sleep")
snap = wait_for(lambda s: any("/sleep now" in t for t in texts(s[mark:])), timeout=20)
check("/sleep alone only warns", slept == [], slept)
check("the warning says it will go quiet", any("cannot answer you" in t for t in texts(snap[mark:])))

mark = len(sent)
push(555, "/sleep now")
snap = wait_for(lambda s: any("Going to sleep" in t for t in texts(s[mark:])), timeout=20)
check("/sleep now actually sleeps", slept == [1], slept)

# --- /wake, the one command meant for a machine that is not this one ---------

woken: list[tuple[str, str]] = []
bot.sysmon.wake_on_lan = lambda mac, broadcast: (
    woken.append((mac, broadcast)),
    (True, f"Wake packet sent to {mac}."),
)[1]

real_wol_mac = bot.WOL_MAC
real_wol_broadcast = bot.WOL_BROADCAST
bot.WOL_MAC = ""
bot.WOL_BROADCAST = "192.168.1.255"

mark = len(sent)
push(555, "/wake A1:B2:C3:D4:E5:F6")
snap = wait_for(lambda s: any("Wake packet sent" in t for t in texts(s[mark:])), timeout=20)
check("/wake sends to the MAC given", woken == [("A1:B2:C3:D4:E5:F6", "192.168.1.255")], woken)

woken.clear()
bot.WOL_MAC = "11:22:33:44:55:66"
mark = len(sent)
push(555, "/wake")
snap = wait_for(lambda s: any("Wake packet sent" in t for t in texts(s[mark:])), timeout=20)
check("/wake alone falls back to WOL_MAC", woken == [("11:22:33:44:55:66", "192.168.1.255")], woken)

woken.clear()
bot.WOL_MAC = ""
mark = len(sent)
push(555, "/wake")
snap = wait_for(lambda s: any("Usage: /wake" in t for t in texts(s[mark:])), timeout=20)
check("/wake with nothing configured explains itself", woken == [], woken)
check("the usage names the setting to fill in", any("WOL_MAC" in t for t in texts(snap[mark:])))
check("the usage says a sleeping machine cannot wake itself",
      any("cannot wake itself" in t for t in texts(snap[mark:])))

bot.WOL_MAC = real_wol_mac
bot.WOL_BROADCAST = real_wol_broadcast

# --- /cycle: asleep nearly always, awake often enough to hear you ------------

armed: list[int] = []
slept_again: list[int] = []
cancelled: list[int] = []
bot.sysmon.arm_wake_timer = lambda seconds: (
    armed.append(seconds), (True, f"The machine will wake itself in {seconds}s.")
)[1]
bot.sysmon.cancel_wake_timer = lambda: (cancelled.append(1), True)[1]
bot.sysmon.wake_timers_allowed = lambda: True
bot.sysmon.sleep_now = lambda: (slept_again.append(1), (True, "Going to sleep."))[1]


def start_cycle(minutes: int) -> None:
    """Start a cycle and wait until it has really armed and slept.

    do_cycle answers before it sleeps, on purpose, so the reply arriving is
    not proof that the alarm was set.
    """
    armed.clear()
    slept_again.clear()
    push(555, f"/cycle {minutes}")
    wait_for(lambda s: bot.cycle_state() == minutes and armed and slept_again, timeout=20)


mark = len(sent)
push(555, "/cycle")
snap = wait_for(lambda s: any("Usage:" in t for t in texts(s[mark:])), timeout=20)
check("/cycle alone explains itself when off", bot.cycle_state() is None)

mark = len(sent)
push(555, "/cycle 2")
snap = wait_for(lambda s: any("Pick between" in t for t in texts(s[mark:])), timeout=20)
check("an interval under the floor is refused", bot.cycle_state() is None, bot.cycle_state())
check("nothing slept on a refused interval", slept_again == [], slept_again)

mark = len(sent)
push(555, "/cycle every hour")
snap = wait_for(lambda s: any("Usage:" in t for t in texts(s[mark:])), timeout=20)
check("words are not an interval", bot.cycle_state() is None)

mark = len(sent)
start_cycle(30)
snap = wait_for(lambda s: any("Going to sleep" in t for t in texts(s[mark:])), timeout=20)
check("/cycle 30 starts the cycle", bot.cycle_state() == 30, bot.cycle_state())
check("the alarm is set for the interval", armed == [30 * 60], armed)
check("the machine then sleeps", slept_again == [1], slept_again)
check("the promise is made before sleeping, not after",
      any("within 30 minutes" in t for t in texts(snap[mark:])))

mark = len(sent)
push(555, "/cycle")
snap = wait_for(lambda s: any("Waking every 30" in t for t in texts(s[mark:])), timeout=20)
check("/cycle reports the running interval", bot.cycle_state() == 30)

# A tick that nobody used: settle, then straight back to sleep.
armed.clear()
slept_again.clear()
real_settle = bot.CYCLE_SETTLE_SECONDS
bot.CYCLE_SETTLE_SECONDS = 0
bot.begin_cycle_tick()
check("a quiet tick is due to sleep again", bot.cycle_due())
okay, _ = bot.cycle_sleep()
check("the quiet tick re-arms and sleeps", okay and armed == [30 * 60] and slept_again == [1],
      (armed, slept_again))
check("a tick that already slept is not due again", not bot.cycle_due())

# A tick you actually used: the message keeps it up.
holds.clear()
bot.begin_cycle_tick()
bot.note_activity()
check("a message cancels the countdown", not bot.cycle_due())
check("a message starts the forty minute hold", bot._grace_until is not None)
bot.cancel_wake_grace()

# Work in progress postpones sleeping, however quiet the chat is.
bot.CYCLE_SETTLE_SECONDS = 0
bot.begin_cycle_tick()


class _BusyWorker:
    current = "still rendering"
    queue = __import__("queue").Queue()


bot.workers["busy-test"] = _BusyWorker()
check("a running job holds the machine up", not bot.cycle_due())
del bot.workers["busy-test"]
check("once it finishes the tick sleeps", bot.cycle_due())
bot.CYCLE_SETTLE_SECONDS = real_settle

# An alarm that cannot be set must never be followed by a sleep - that would
# be a machine you cannot reach again.
armed.clear()
slept_again.clear()
bot.sysmon.arm_wake_timer = lambda seconds: (False, "Could not set the wake timer (error 5).")
okay, problem = bot.cycle_sleep()
check("a failed alarm cancels the cycle", not okay and bot.cycle_state() is None, bot.cycle_state())
check("a failed alarm never sleeps", slept_again == [], slept_again)
check("the failure says why it stayed up", "unreachable" in problem, problem)
bot.sysmon.arm_wake_timer = lambda seconds: (
    armed.append(seconds), (True, f"The machine will wake itself in {seconds}s.")
)[1]

# /awake on and the cycle contradict each other; the newer word wins.
start_cycle(45)
mark = len(sent)
push(555, "/awake on")
snap = wait_for(lambda s: len(texts(s[mark:])) > 0, timeout=20)
check("/awake on stops the cycle", bot.cycle_state() is None, bot.cycle_state())
check("and says so", any("wake cycle is off" in t for t in texts(snap[mark:])),
      texts(snap[mark:]))

# /sleep now during a cycle means "until the next alarm", not forever.
armed.clear()
slept_again.clear()
start_cycle(20)
armed.clear()
slept_again.clear()
mark = len(sent)
push(555, "/sleep now")
# The reply goes out before the machine is actually put back down, so the
# message arriving is not proof the alarm was set.
snap = wait_for(lambda s: armed and any("Back to sleep" in t for t in texts(s[mark:])),
                timeout=20)
check("/sleep now keeps the cycle alive", bot.cycle_state() == 20, bot.cycle_state())
check("and sets the next alarm", armed == [20 * 60], armed)
check("it says when it will be back", any("within 20 minutes" in t for t in texts(snap[mark:])))

cancelled.clear()

# The interval is picked once and remembered, so the next time is /cycle on.
check("a chat with no history gets a sensible default",
      bot.chosen_interval("no-such-chat") == bot.CYCLE_DEFAULT_MINUTES,
      bot.chosen_interval("no-such-chat"))

start_cycle(45)
check("the chosen interval is stored", read_state()["555"].get("cycle_minutes") == 45,
      read_state()["555"])
bot.stop_cycle()
check("and survives the cycle being stopped", bot.chosen_interval("555") == 45)

armed.clear()
slept_again.clear()
mark = len(sent)
push(555, "/cycle on")
wait_for(lambda s: bot.cycle_state() == 45 and armed, timeout=20)
check("/cycle on repeats the interval you chose", bot.cycle_state() == 45, bot.cycle_state())
check("with the alarm set to match", armed == [45 * 60], armed)
bot.stop_cycle()

# Nonsense stored by hand must not become an alarm interval.
bot.state.update("555", cycle_minutes="banana")
check("unreadable stored interval falls back", bot.chosen_interval("555") == bot.CYCLE_DEFAULT_MINUTES)
bot.state.update("555", cycle_minutes=99999)
check("an out of range stored interval falls back",
      bot.chosen_interval("555") == bot.CYCLE_DEFAULT_MINUTES)
bot.state.update("555", cycle_minutes=45)

mark = len(sent)
push(555, "/cycle")
snap = wait_for(lambda s: any("Usage:" in t for t in texts(s[mark:])), timeout=20)
check("the usage shows the interval you would repeat",
      any("45 minutes you picked last" in t for t in texts(snap[mark:])), texts(snap[mark:]))


# --- /schedule: the alarm Windows keeps, not this process --------------------

installed: list[int] = []
removed: list[int] = []
standing: list[int | None] = [None]
bot.sysmon.install_wake_schedule = lambda m, start=None, window=None: (
    installed.append(m), standing.__setitem__(0, m),
    (True, f"Windows will now wake this machine every {m} minutes, on its own.")
)[2]
bot.sysmon.remove_wake_schedule = lambda: (
    removed.append(1), standing.__setitem__(0, None),
    (True, "The machine will no longer wake itself on a schedule.")
)[2]
bot.sysmon.wake_schedule_minutes = lambda: standing[0]

bot.stop_cycle()
bot.scheduled_wake_minutes = None

mark = len(sent)
push(555, "/schedule")
snap = wait_for(lambda s: any("Usage:" in t for t in texts(s[mark:])), timeout=20)
check("/schedule alone explains itself when there is none", installed == [], installed)

mark = len(sent)
push(555, "/schedule 3")
snap = wait_for(lambda s: any("Pick between" in t for t in texts(s[mark:])), timeout=20)
check("too short an interval is refused", installed == [], installed)

mark = len(sent)
push(555, "/schedule 60")
snap = wait_for(lambda s: any("wake this machine every 60" in t for t in texts(s[mark:])),
                timeout=20)
check("/schedule 60 installs the schedule", installed == [60], installed)
check("the cycle follows the schedule", bot.cycle_state() == 60, bot.cycle_state())
check("and knows Windows holds the alarm", bot.scheduled_wake_minutes == 60)
check("it says you need not arm anything before leaving",
      any("before you leave" in t for t in texts(snap[mark:])), texts(snap[mark:]))

# With Windows holding the alarm, the bot must not set a second one of its own.
armed.clear()
slept_again.clear()
okay, message = bot.cycle_sleep()
check("a scheduled machine sleeps", okay and slept_again == [1], (okay, slept_again))
check("without arming a timer of its own", armed == [], armed)
check("and says who will wake it", "Windows will wake it" in message, message)

mark = len(sent)
push(555, "/schedule")
snap = wait_for(lambda s: any("every 60 minutes" in t for t in texts(s[mark:])), timeout=20)
check("/schedule reports the standing schedule", bot.cycle_state() == 60)
# "Some time in the next hour" is not something anyone can plan around, and
# Task Scheduler already knows the exact minute.
bot.sysmon.next_wake_time = lambda: "20:00"
mark = len(sent)
push(555, "/schedule")
snap = wait_for(lambda s: any("every 60 minutes" in t for t in texts(s[mark:])), timeout=20)
status = next(t for t in texts(snap[mark:]) if "every 60 minutes" in t)
check("the status says when it will next be up", "Next wake: 20:00" in status, status)
check("and what that means for a message sent now",
      "answered at that point" in status, status)

mark = len(sent)
push(555, "/schedule 60")
snap = wait_for(lambda s: any("Awake hours" in t or "wake this machine every 60" in t
                              for t in texts(s[mark:])), timeout=20)
check("setting one up says the same",
      any("Next wake: 20:00" in t for t in texts(snap[mark:])), texts(snap[mark:]))

# A machine that cannot say leaves the line out rather than guessing.
bot.sysmon.next_wake_time = lambda: None
mark = len(sent)
push(555, "/schedule")
snap = wait_for(lambda s: any("every 60 minutes" in t for t in texts(s[mark:])), timeout=20)
status = next(t for t in texts(snap[mark:]) if "every 60 minutes" in t)
check("an unknown next wake is simply not mentioned", "Next wake" not in status, status)
check("and the rest of the status still stands", "/schedule off" in status, status)


# A restart must come back into the same arrangement without being told.
bot.stop_cycle()
bot.scheduled_wake_minutes = None
check("a restart finds the schedule again", bot.adopt_schedule() == 60)
check("and turns the cycle back on", bot.cycle_state() == 60, bot.cycle_state())

mark = len(sent)
push(555, "/schedule off confirm")
snap = wait_for(lambda s: any("no longer wake itself" in t for t in texts(s[mark:])), timeout=20)
check("a confirmed /schedule off removes it", removed == [1], removed)
check("and stops the cycle with it", bot.cycle_state() is None, bot.cycle_state())
check("and stops claiming Windows holds an alarm", bot.scheduled_wake_minutes is None)

# Once Windows is not holding the alarm, the bot arms its own again.
armed.clear()
slept_again.clear()
start_cycle(30)
check("a plain cycle still arms its own timer", armed == [30 * 60], armed)
bot.stop_cycle()

# A schedule Windows refuses to create must not leave the bot pretending.
bot.sysmon.install_wake_schedule = lambda m: (False, "Could not create the wake schedule:\naccess denied")
mark = len(sent)
push(555, "/schedule 60")
snap = wait_for(lambda s: any("Could not create" in t for t in texts(s[mark:])), timeout=20)
check("a refused schedule leaves the cycle off", bot.cycle_state() is None, bot.cycle_state())
check("and claims no standing alarm", bot.scheduled_wake_minutes is None)

standing[0] = None
bot.sysmon.wake_schedule_minutes = lambda: None
bot.adopt_schedule()
bot.stop_cycle()

# --- the schedule keeps the quiet hours too ----------------------------------

# A quiet window that only silences the notice is half a fix: the machine is
# still getting up at three in the morning for nothing.
bot.state.update(bot.MACHINE_KEY, quiet=None)
check("with no quiet hours the schedule runs round the clock",
      bot.waking_hours() == (None, None), bot.waking_hours())

bot.state.update(bot.MACHINE_KEY, quiet=[23 * 60, 7 * 60])
check("quiet 23:00-07:00 leaves sixteen waking hours",
      bot.waking_hours() == (7 * 60, 16 * 60), bot.waking_hours())
bot.state.update(bot.MACHINE_KEY, quiet=[0, 6 * 60])
check("a window inside one day is measured the same way",
      bot.waking_hours() == (6 * 60, 18 * 60), bot.waking_hours())

bot.state.update(bot.MACHINE_KEY, quiet=[23 * 60, 7 * 60])
bot.sysmon.wake_schedule_minutes = lambda: standing[0]
installed_args: list[tuple] = []
bot.sysmon.install_wake_schedule = lambda m, start=None, window=None: (
    installed_args.append((m, start, window)), standing.__setitem__(0, m),
    (True, f"Windows will now wake this machine every {m} minutes.")
)[2]

mark = len(sent)
push(555, "/schedule 60")
snap = wait_for(lambda s: any("wake this machine every 60" in t for t in texts(s[mark:])),
                timeout=20)
check("the schedule is installed inside the waking hours",
      installed_args == [(60, 7 * 60, 16 * 60)], installed_args)
# The two windows are the same numbers in the other order, so the reply says
# which is which rather than leaving it to be worked out.
check("the reply names the quiet hours it leaves alone",
      any("quiet hours you set (23:00 to 07:00)" in t for t in texts(snap[mark:])),
      texts(snap[mark:]))

# Changing the quiet hours has to move the schedule, or the setting silently
# fails to reach the one thing that wakes the machine on purpose.
installed_args.clear()
mark = len(sent)
push(555, "/quiet 22:00 08:00")
snap = wait_for(lambda s: any("Quiet between 22:00" in t for t in texts(s[mark:])), timeout=20)
check("changing the quiet hours moves the schedule",
      installed_args == [(60, 8 * 60, 14 * 60)], installed_args)
check("and says so in the same breath",
      any("wake this machine every 60" in t for t in texts(snap[mark:])), texts(snap[mark:]))

# Turning the schedule off from away cannot be undone from away, so it takes
# a deliberate word rather than a tap.
removed.clear()
mark = len(sent)
push(555, "/schedule off")
snap = wait_for(lambda s: any("only thing that wakes" in t for t in texts(s[mark:])), timeout=20)
check("/schedule off alone only warns", removed == [], removed)
check("and says what it would cost",
      any("until you are back" in t for t in texts(snap[mark:])), texts(snap[mark:]))
check("the schedule is untouched", bot.cycle_state() is not None, bot.cycle_state())

mark = len(sent)
push(555, "/schedule off confirm")
snap = wait_for(lambda s: any("no longer wake itself" in t for t in texts(s[mark:])), timeout=20)
check("confirming does turn it off", removed == [1], removed)
check("and the cycle stops with it", bot.cycle_state() is None, bot.cycle_state())

push(555, "/schedule 60")
wait_for(lambda s: bot.cycle_state() == 60, timeout=20)

installed_args.clear()
mark = len(sent)
push(555, "/quiet off")
snap = wait_for(lambda s: any("Quiet hours off" in t for t in texts(s[mark:])), timeout=20)
check("dropping the quiet hours puts it back round the clock",
      installed_args == [(60, None, None)], installed_args)

# With nothing scheduled there is nothing to move, and that is not an error.
standing[0] = None
installed_args.clear()
mark = len(sent)
push(555, "/quiet 23:00 07:00")
snap = wait_for(lambda s: any("no wake schedule to move" in t for t in texts(s[mark:])),
                timeout=20)
check("no schedule means nothing to move", installed_args == [], installed_args)

bot.state.update(bot.MACHINE_KEY, quiet=None)
standing[0] = None
bot.sysmon.wake_schedule_minutes = lambda: None
# Leave the bot believing nothing is scheduled, or every later cycle check
# quietly skips arming its own alarm because it thinks Windows holds one.
bot.adopt_schedule()
bot.stop_cycle()

mark = len(sent)
push(555, "/cycle off")
snap = wait_for(lambda s: any("Wake cycle off" in t for t in texts(s[mark:])), timeout=20)
check("/cycle off stops it", bot.cycle_state() is None)
check("/cycle off drops the alarm too", cancelled and cancelled[-1] == 1, cancelled)

mark = len(sent)
push(555, "/cycle off")
snap = wait_for(lambda s: any("was not running" in t for t in texts(s[mark:])), timeout=20)
check("stopping twice is not an error", bot.cycle_state() is None)

# Windows ignoring wake timers makes the whole thing a trap, so refuse early.
bot.sysmon.wake_timers_allowed = lambda: False
bot.sysmon.WAKE_TIMERS_FIX = "Windows is set to ignore wake timers. Allow wake timers > Enable."
slept_again.clear()
mark = len(sent)
push(555, "/cycle 30")
snap = wait_for(lambda s: any("ignore wake timers" in t for t in texts(s[mark:])), timeout=20)
check("a machine that ignores alarms never gets put to sleep", slept_again == [], slept_again)
check("and the cycle does not start", bot.cycle_state() is None, bot.cycle_state())
bot.sysmon.wake_timers_allowed = lambda: True
bot.stop_cycle()

# A wake is only "ours" if the machine slept about as long as the interval.
# Someone pressing a key gets the normal wake notice, not a silent visit.
armed.clear()
slept_again.clear()
start_cycle(30)
check("a wake at the interval is the alarm", bot.woke_on_our_alarm(30 * 60))
check("a slightly early wake is still the alarm", bot.woke_on_our_alarm(20 * 60))
check("a wake a sixth of the way in is somebody else", not bot.woke_on_our_alarm(5 * 60))
check("a wake seconds after sleeping is somebody else", not bot.woke_on_our_alarm(20))
check("with no cycle running no wake is ours",
      (bot.stop_cycle(), not bot.woke_on_our_alarm(9999))[1])

# The forty minute hold must never expire into a sleep with no alarm behind it.
armed.clear()
slept_again.clear()
start_cycle(25)
armed.clear()
slept_again.clear()
bot.start_wake_grace()
bot._grace_until = time.time() - 1
check("the expiring hold re-arms rather than just letting go",
      bot.expire_wake_grace() and bot.cycle_sleep()[0] and armed == [25 * 60],
      (armed, slept_again))
check("and the machine is asleep again", slept_again == [1], slept_again)
bot.stop_cycle()
bot.cancel_wake_grace()

# --- one round of the background loop, driven by hand ------------------------

# Watches left over from earlier checks would fire inside the tick and make
# "said nothing" flaky, so this chat starts the round with none.
for _chat in list(bot.ALLOWED_CHAT_IDS) + ["555"]:
    bot.state.update(_chat, watches=[])

bot.stop_cycle()
bot.cancel_wake_grace()
armed.clear()
slept_again.clear()

mark = len(sent)
bot.watch_tick(gap=5)
check("a normal round says nothing", texts(sent[mark:]) == [], texts(sent[mark:]))

mark = len(sent)
bot.watch_tick(gap=bot.WAKE_GAP + 60)
snap = list(sent)
check("a wake with no cycle is announced", any("just woke up" in t for t in texts(snap[mark:])),
      texts(snap[mark:]))
check("and the machine is held awake", bot._grace_until is not None)
bot.cancel_wake_grace()

# The same wake, but on our own alarm: nothing said, and it goes back down.
start_cycle(30)
armed.clear()
slept_again.clear()
real_settle2 = bot.CYCLE_SETTLE_SECONDS
bot.CYCLE_SETTLE_SECONDS = 0

mark = len(sent)
bot.watch_tick(gap=30 * 60)          # slept about as long as the interval
check("a tick on our own alarm is silent", texts(sent[mark:]) == [], texts(sent[mark:]))
check("a silent tick does not announce a wake", bot.cycle_state() == 30)

mark = len(sent)
bot.watch_tick(gap=5)
check("the quiet tick puts it back to sleep", slept_again == [1], slept_again)
check("with the next alarm already set", armed == [30 * 60], armed)
check("and still says nothing", texts(sent[mark:]) == [], texts(sent[mark:]))

# Somebody woke the machine by hand while the cycle was running: a sleep far
# too short to have been the alarm.
armed.clear()
slept_again.clear()
mark = len(sent)
bot.watch_tick(gap=bot.WAKE_GAP + 60)
check("a wake that is not ours is announced",
      any("just woke up" in t for t in texts(sent[mark:])), texts(sent[mark:]))
check("a wake that is not ours does not sleep straight back", slept_again == [], slept_again)
check("it is held awake instead", bot._grace_until is not None)

# ...and when that hold runs out, the cycle takes over rather than stranding it.
bot._grace_until = time.time() - 1
armed.clear()
slept_again.clear()
mark = len(sent)
bot.watch_tick(gap=5)
check("the expiring hold hands back to the cycle", slept_again == [1], slept_again)
check("re-arming the alarm as it goes", armed == [30 * 60], armed)
check("and it says when it will be back",
      any("within 30 minutes" in t for t in texts(sent[mark:])), texts(sent[mark:]))

# The same expiry with no cycle running is the old goodbye.
bot.stop_cycle()
bot.start_wake_grace()
bot._grace_until = time.time() - 1
slept_again.clear()
mark = len(sent)
bot.watch_tick(gap=5)
check("with no cycle the hold just lets go",
      any("letting it sleep again" in t for t in texts(sent[mark:])), texts(sent[mark:]))
check("and nothing is forced to sleep", slept_again == [], slept_again)

bot.CYCLE_SETTLE_SECONDS = real_settle2
bot.stop_cycle()
bot.cancel_wake_grace()

bot.sysmon.list_windows = lambda limit=20: "chrome  |  GitHub\nspotify  |  Sicko Mode"
mark = len(sent)
push(555, "/apps")
snap = wait_for(lambda s: any("spotify" in t for t in texts(s[mark:])), timeout=20)
check("/apps lists windows", any("Sicko Mode" in t for t in texts(snap[mark:])))

closed: list[str] = []
bot.sysmon.close_app = lambda name: (closed.append(name), (True, f"Asked {name} to close."))[1]
mark = len(sent)
push(555, "/close spotify")
snap = wait_for(lambda s: any("to close" in t for t in texts(s[mark:])), timeout=20)
check("/close closes the named app", closed == ["spotify"], closed)
mark = len(sent)
push(555, "/close")
snap = wait_for(lambda s: any("Usage: /close" in t for t in texts(s[mark:])), timeout=20)
check("/close with no argument explains itself", any("Usage: /close" in t for t in texts(snap[mark:])))

bot.sysmon.clipboard_get = lambda: (True, "copied text here")
clip_set: list[str] = []
bot.sysmon.clipboard_set = lambda text: (clip_set.append(text), (True, "Copied to the clipboard there."))[1]
mark = len(sent)
push(555, "/clip")
snap = wait_for(lambda s: any("copied text here" in t for t in texts(s[mark:])), timeout=20)
check("/clip reads the clipboard", any("copied text here" in t for t in texts(snap[mark:])))
mark = len(sent)
push(555, "/clip hello there")
snap = wait_for(lambda s: any("Copied to the clipboard" in t for t in texts(s[mark:])), timeout=20)
check("/clip <text> sets the clipboard", clip_set == ["hello there"], clip_set)

# /ls and /get work against the real filesystem.
listing_dir = WORK / "listing"
listing_dir.mkdir(exist_ok=True)
(listing_dir / "notes.txt").write_text("hello")
mark = len(sent)
push(555, f"/ls {listing_dir}")
snap = wait_for(lambda s: any("notes.txt" in t for t in texts(s[mark:])), timeout=20)
check("/ls lists a folder", any("notes.txt" in t for t in texts(snap[mark:])))

mark = len(sent)
push(555, f"/get {listing_dir / 'notes.txt'}")
snap = wait_for(lambda s: any(m == "sendDocument" for m, _ in s[mark:]), timeout=20)
check("/get sends the file", any(m == "sendDocument" for m, _ in snap[mark:]))

mark = len(sent)
push(555, "/get /no/such/file.txt")
snap = wait_for(lambda s: any("No such file" in t for t in texts(s[mark:])), timeout=20)
check("/get reports a missing file", any("No such file" in t for t in texts(snap[mark:])))
check("a missing file uploads nothing", not any(m == "sendDocument" for m, _ in snap[mark:]))

mark = len(sent)
push(555, "/get")
snap = wait_for(lambda s: any("Usage: /get" in t for t in texts(s[mark:])), timeout=20)
check("/get with no argument explains itself", any("Usage: /get" in t for t in texts(snap[mark:])))

big = listing_dir / "big.bin"
big.write_bytes(b"0" * 100)
real_max = bot.MAX_UPLOAD_BYTES
bot.MAX_UPLOAD_BYTES = 50
mark = len(sent)
push(555, f"/get {big}")
snap = wait_for(lambda s: any("50MB" in t for t in texts(s[mark:])), timeout=20)
check("an oversized /get is refused with a reason", any("50MB" in t for t in texts(snap[mark:])), texts(snap[mark:]))
bot.MAX_UPLOAD_BYTES = real_max

mark = len(sent)
push(999, "/lock")
snap = wait_for(lambda s: any("private" in t for t in texts(s[mark:])), timeout=15)
check("an unauthorized chat cannot lock the screen", any("This bot is private" in t for t in texts(snap[mark:])))

# --------------------------------------------------------------------------
# Files sent in the chat
# --------------------------------------------------------------------------

check("safe_filename strips directories", bot.safe_filename("a/b/c.txt") == "c.txt")
check("safe_filename blocks traversal", bot.safe_filename("../../etc/passwd") == "passwd")
check("safe_filename blocks windows traversal", bot.safe_filename(r"..\..\win.ini") == "win.ini")
check("safe_filename replaces illegal characters", bot.safe_filename('a<b>:c"d|e?f*g.txt') == "a_b__c_d_e_f_g.txt", bot.safe_filename('a<b>:c"d|e?f*g.txt'))
check("safe_filename never returns empty", bot.safe_filename("...") == "file", bot.safe_filename("..."))
check("safe_filename caps the length", len(bot.safe_filename("x" * 400)) == 120)

folder = TMP / "unique"
folder.mkdir()
first = bot.unique_path(folder, "report.pdf")
first.write_text("one")
second = bot.unique_path(folder, "report.pdf")
check("unique_path avoids overwriting", second.name == "report (1).pdf", second.name)
check("unique_path keeps the extension", second.suffix == ".pdf")

check("attachment_of finds a document",
      bot.attachment_of({"document": {"file_id": "d1", "file_name": "a.txt"}}) == ("d1", "a.txt"))
check("attachment_of picks the largest photo",
      bot.attachment_of({"photo": [{"file_id": "s", "file_size": 10}, {"file_id": "l", "file_size": 99}]})[0] == "l")
check("attachment_of ignores plain text", bot.attachment_of({"text": "hello"}) is None)

downloads = WORK / "sub" / "downloads"
ARGV_LOG.write_text("")
mark = len(sent)
push_file(555, {"document": {"file_id": "abc123", "file_name": "report.pdf"}})
# Two messages follow a bare file - where it landed, then what to do with it -
# and the first arriving is not the end of the exchange.
snap = wait_for(lambda s: any("Tell me what to do" in t for t in texts(s[mark:])), timeout=30)
check("a sent file is saved", any("Saved:" in t for t in texts(snap[mark:])), texts(snap[mark:]))
saved = downloads / "report.pdf"
check("the file lands in downloads/", saved.is_file(), list(downloads.glob("*")) if downloads.exists() else "no folder")
check("the file has the real content", saved.read_bytes().startswith(b"FILE-CONTENTS-"), saved.read_bytes()[:30])
check("a bare file asks what to do", any("Tell me what to do" in t for t in texts(snap[mark:])))
check("a bare file costs no Claude call", argv_lines() == [], argv_lines())

# A filename that tries to escape must stay inside the folder.
mark = len(sent)
push_file(555, {"document": {"file_id": "evil", "file_name": "../../escaped.txt"}})
wait_for(lambda s: any("Saved:" in t for t in texts(s[mark:])), timeout=30)
check("a traversal filename stays in the folder", (downloads / "escaped.txt").is_file(),
      list(downloads.glob("*")))
check("nothing escaped upwards", not (WORK / "escaped.txt").exists() and not (WORK.parent / "escaped.txt").exists())

# With a caption, the file is saved AND the caption runs as a task naming it.
ARGV_LOG.write_text("")
mark = len(sent)
push_file(555, {"document": {"file_id": "cap1", "file_name": "logo.png"}}, caption="upload this to the site")
wait_for(lambda s: argv_lines() != [], timeout=30)
prompt = argv_lines()[-1][argv_lines()[-1].index("-p") + 1]
check("a captioned file runs the caption", "upload this to the site" in prompt, prompt)
check("the prompt names the saved path", "logo.png" in prompt, prompt)
check("the captioned file was saved too", (downloads / "logo.png").is_file())

# A file Telegram refuses to hand over must say why, not fail silently.
mark = len(sent)
push_file(555, {"document": {"file_id": "too-big", "file_name": "huge.zip"}})
snap = wait_for(lambda s: any("20MB" in t for t in texts(s[mark:])), timeout=30)
check("an oversized file is explained", any("20MB" in t for t in texts(snap[mark:])), texts(snap[mark:]))

# Asking for a screenshot in words must return an image, not a Claude task.
cases_shot_only = [
    "screenshot", "take a screenshot", "send me a screenshot", "show me the screen",
    "what's on the screen", "צילום מסך", "תצלם לי את המסך", "תשלח לי צילום מסך",
    "תראה לי את המסך", "סקרין שוט", "צלם את המסך",
]
for phrase in cases_shot_only:
    matched, leftover = bot.screenshot_request(phrase)
    check(f"matches {phrase!r}", matched, (matched, leftover))
    check(f"{phrase!r} leaves no task", len(bot.meaningful_words(leftover)) < 3, leftover)

cases_plain = ["run the tests", "מה יש בתיקייה", "git status", "תסכם לי את הקוד"]
for phrase in cases_plain:
    matched, _ = bot.screenshot_request(phrase)
    check(f"does not match {phrase!r}", not matched)

matched, leftover = bot.screenshot_request("take a screenshot and tell me which apps are open")
check("a compound request still matches", matched)
check("a compound request keeps its instruction", "which apps are open" in leftover, leftover)
check("a compound request survives the filler filter", len(bot.meaningful_words(leftover)) >= 3, leftover)
check("filler words are ignored", bot.meaningful_words("send me a") == [], bot.meaningful_words("send me a"))
check("real words are kept", bot.meaningful_words("run the tests now") == ["run", "tests"], bot.meaningful_words("run the tests now"))

# The screenshot goes out, and the leftover still runs as a task.
bot.sysmon.screenshot = lambda monitor=0: (PNG, "")
ARGV_LOG.write_text("")
mark = len(sent)
push(555, "תצלם לי את המסך")
snap = wait_for(lambda s: any(m == "sendPhoto" for m, _ in s[mark:]), timeout=30)
check("a plain-language request sends a photo", any(m == "sendPhoto" for m, _ in snap[mark:]))
time.sleep(1)
check("a bare request costs no Claude call", argv_lines() == [], argv_lines())

mark = len(sent)
push(555, "screenshot and then tell me which apps are open")
snap = wait_for(lambda s: any(m == "sendPhoto" for m, _ in s[mark:]), timeout=30)
check("a compound request sends a photo", any(m == "sendPhoto" for m, _ in snap[mark:]))
wait_for(lambda s: argv_lines() != [], timeout=25)
check("a compound request also runs the task", argv_lines() != [], argv_lines())
prompt = argv_lines()[-1][argv_lines()[-1].index("-p") + 1]
check("the task drops the screenshot phrase", "which apps are open" in prompt and "screenshot" not in prompt.lower(), prompt)
bot.sysmon.screenshot = real_screenshot

# /open must reach the machine and prove it landed with a screenshot.
opened: list[str] = []
bot.sysmon.open_target = lambda t: (True, f"Opened on host:\n{t}") if t else (False, "Usage: /open <url or path>")
bot.sysmon.screenshot = lambda monitor=0: (PNG, "")
mark = len(sent)
push(555, "/open github.com")
snap = wait_for(lambda s: any(m == "sendPhoto" for m, _ in s[mark:]), timeout=30)
check("/open confirms what it opened", any("github.com" in t for t in texts(snap[mark:])), texts(snap[mark:]))
check("/open follows up with a screenshot", any(m == "sendPhoto" for m, _ in snap[mark:]))

mark = len(sent)
push(555, "/open")
snap = wait_for(lambda s: any("Usage" in t for t in texts(s[mark:])), timeout=20)
check("/open with no argument explains itself", any("Usage" in t for t in texts(snap[mark:])))
check("a refused /open sends no screenshot", not any(m == "sendPhoto" for m, _ in snap[mark:]))
bot.sysmon.screenshot = real_screenshot

# A 409 means a second copy is already polling. That never clears by itself,
# so it must read as a fixable mistake and be said once, not once per retry.
import logging as _logging
records: list[str] = []

class _Grab(_logging.Handler):
    def emit(self, record): records.append(record.getMessage())

bot.log.addHandler(_Grab())
bot._warned.clear()
conflict.add("getUpdates")
snap = wait_for(lambda s: any("only one at a time" in r for r in records), timeout=25)
conflicts = [r for r in records if "only one at a time" in r]
check("a conflict is explained, not dumped as JSON", len(conflicts) == 1, records[-2:])
check("the conflict message says how to fix it", "Ctrl+C" in conflicts[0], conflicts[0])
check("the conflict message names the check command", "Get-Process pythonw" in conflicts[0])
check("raw 409 JSON is not logged", not any("error_code" in r for r in records), records[-2:])

seen = len(records)
time.sleep(3)
repeats = [r for r in records[seen:] if "only one at a time" in r]
check("the conflict is not repeated on every retry", repeats == [], repeats)
conflict.discard("getUpdates")

srv.shutdown()
print()
if failures:
    print(f"{len(failures)} check(s) FAILED: {failures}")
    sys.exit(1)
print("all checks passed")
