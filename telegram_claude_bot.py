#!/usr/bin/env python3
"""
Telegram -> Claude Code bridge.

Runs as a background service on your own computer. Every message you send to
your private Telegram bot is executed as a Claude Code task in a working
directory on that machine, and the result is sent back to you in the chat.

Only the Python standard library is used, so there is nothing to pip install.

Configuration comes from environment variables, optionally loaded from a .env
file sitting next to this script. See .env.example.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import os
import atexit
import difflib
import queue
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bot_commands  # noqa: E402  (local module, must follow the path setup)
import sysmon  # noqa: E402  (local module, must follow the path setup above)

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

SCRIPT_DIR = Path(__file__).resolve().parent
IS_WINDOWS = os.name == "nt"

TELEGRAM_MAX_CHARS = 4000        # Telegram's hard limit is 4096; leave headroom.
MAX_CHUNKS_INLINE = 4            # Longer replies are uploaded as a .txt file.
POLL_TIMEOUT = 30                # Long-poll seconds for getUpdates.
PROGRESS_INTERVAL = 12           # Seconds between progress-message edits.


def load_dotenv(path: Path) -> None:
    """Minimal .env loader: KEY=VALUE lines, # comments, optional quotes."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        # Real environment variables win over the file.
        os.environ.setdefault(key, value)


load_dotenv(SCRIPT_DIR / ".env")


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


BOT_TOKEN = env("TELEGRAM_BOT_TOKEN")
ALLOWED_CHAT_IDS = {
    part.strip() for part in env("ALLOWED_CHAT_IDS").split(",") if part.strip()
}
DEFAULT_WORK_DIR = env("WORK_DIR") or str(Path.home())

# Resolve the CLI to a full path up front. On Windows `claude` is installed as
# claude.cmd, and CreateProcess only ever appends .exe when searching PATH, so a
# bare name would fail there even with a perfectly good install. shutil.which
# honours PATHEXT and is a no-op for a path that is already absolute.
CLAUDE_BIN = env("CLAUDE_BIN") or "claude"
CLAUDE_BIN = shutil.which(CLAUDE_BIN) or CLAUDE_BIN
PERMISSION_MODE = env("PERMISSION_MODE") or "acceptEdits"
MODEL = env("MODEL")
ALLOWED_TOOLS = env("ALLOWED_TOOLS")
DISALLOWED_TOOLS = env("DISALLOWED_TOOLS")
# Claude confines its file tools to the working directory. Every extra folder
# listed here is handed over with --add-dir, which is the only way it can
# reach Downloads, the Desktop, or anything else outside WORK_DIR.
EXTRA_DIRS = [d.strip() for d in env("EXTRA_DIRS").split(",") if d.strip()]
# The MAC of a machine this bot may wake. Only useful when the bot runs on a
# device that never sleeps - the sleeping machine cannot wake itself.
WOL_MAC = env("WOL_MAC")
WOL_BROADCAST = env("WOL_BROADCAST") or "255.255.255.255"
TASK_TIMEOUT = int(env("TASK_TIMEOUT_SECONDS") or "1800")
STATE_FILE = Path(env("STATE_FILE") or (SCRIPT_DIR / "bot_state.json"))
LOG_FILE = env("LOG_FILE")

API_BASE = f"https://api.telegram.org/bot{BOT_TOKEN}"
FILE_API_BASE = f"https://api.telegram.org/file/bot{BOT_TOKEN}"
DOWNLOAD_SUBDIR = "downloads"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)]
    + ([logging.FileHandler(LOG_FILE, encoding="utf-8")] if LOG_FILE else []),
)
log = logging.getLogger("tg-claude")


# --------------------------------------------------------------------------
# Telegram API
# --------------------------------------------------------------------------


# HTTP 409 means another copy of this bot holds Telegram's single allowed
# polling connection. That never clears on its own, so it needs a different
# message from a transient network blip - and it needs saying once, not on
# every retry.
CONFLICT_HELP = (
    "Another copy of this bot is already connected to Telegram, so this one "
    "cannot receive anything. Telegram allows only one at a time.\n"
    "        This window is the spare - close it with Ctrl+C and the other copy "
    "keeps working.\n"
    "        To see the background copy:  Get-Process pythonw\n"
    "        To stop it instead:          Stop-Process -Name pythonw"
)
_warned: set[str] = set()


def api_call(method: str, payload: dict, timeout: int = 60) -> dict | list | None:
    """POST a JSON request to the Bot API. Returns the `result` field or None."""
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        f"{API_BASE}/{method}",
        data=data,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:500]
        if exc.code == 409:
            if "conflict" not in _warned:
                _warned.add("conflict")
                log.warning("%s", CONFLICT_HELP)
            return None
        _warned.discard("conflict")
        log.warning("%s failed: HTTP %s %s", method, exc.code, detail)
        return None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        log.warning("%s network error: %s", method, exc)
        return None
    except json.JSONDecodeError as exc:
        log.warning("%s returned non-JSON: %s", method, exc)
        return None
    if not body.get("ok"):
        log.warning("%s rejected: %s", method, body.get("description"))
        return None
    return body.get("result")


def send_message(
    chat_id: str,
    text: str,
    reply_to: int | None = None,
    buttons: list[list[tuple[str, str]]] | None = None,
) -> dict | None:
    payload = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if reply_to is not None:
        payload["reply_to_message_id"] = reply_to
        payload["allow_sending_without_reply"] = True
    if buttons:
        payload["reply_markup"] = {
            "inline_keyboard": [
                [{"text": label, "callback_data": data} for label, data in row]
                for row in buttons
            ]
        }
    result = api_call("sendMessage", payload)
    return result if isinstance(result, dict) else None


def edit_message(chat_id: str, message_id: int, text: str) -> None:
    api_call(
        "editMessageText",
        {"chat_id": chat_id, "message_id": message_id, "text": text},
    )


def send_chat_action(chat_id: str, action: str = "typing") -> None:
    api_call("sendChatAction", {"chat_id": chat_id, "action": action}, timeout=15)


def upload(
    method: str,
    field: str,
    chat_id: str,
    filename: str,
    content: bytes,
    caption: str = "",
) -> bool:
    """Upload a file using a hand-rolled multipart/form-data body."""
    boundary = f"----tgclaude{uuid.uuid4().hex}"
    parts: list[bytes] = []

    def add_field(name: str, value: str) -> None:
        parts.append(
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
            f"{value}\r\n".encode("utf-8")
        )

    add_field("chat_id", str(chat_id))
    if caption:
        add_field("caption", caption[:1000])

    mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; '
        f'filename="{filename}"\r\nContent-Type: {mime}\r\n\r\n'.encode("utf-8")
    )
    parts.append(content)
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))

    req = urllib.request.Request(
        f"{API_BASE}/{method}",
        data=b"".join(parts),
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        urllib.request.urlopen(req, timeout=180).read()
        return True
    except (urllib.error.URLError, OSError) as exc:
        log.warning("%s failed: %s", method, exc)
        return False


def send_document(chat_id: str, filename: str, content: bytes, caption: str = "") -> None:
    if not upload("sendDocument", "document", chat_id, filename, content, caption):
        send_message(chat_id, "(failed to upload the file)")


def send_photo(chat_id: str, filename: str, content: bytes, caption: str = "") -> None:
    """Send an image inline, falling back to a file if Telegram rejects it.

    sendPhoto re-encodes and caps dimensions, which a very large screenshot can
    trip over; sending the original bytes as a document always works.
    """
    if upload("sendPhoto", "photo", chat_id, filename, content, caption):
        return
    log.info("sendPhoto rejected the image, retrying as a document")
    send_document(chat_id, filename, content, caption)


def safe_filename(name: str) -> str:
    """A filename that cannot escape the folder it is meant to land in."""
    name = os.path.basename(name.replace("\\", "/")).strip()
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = name.strip(". ")
    return (name or "file")[:120]


def unique_path(folder: Path, name: str) -> Path:
    """A path in `folder` that does not overwrite anything already there."""
    target = folder / name
    if not target.exists():
        return target
    stem, suffix = target.stem, target.suffix
    for index in range(1, 500):
        candidate = folder / f"{stem} ({index}){suffix}"
        if not candidate.exists():
            return candidate
    return folder / f"{stem}-{uuid.uuid4().hex[:8]}{suffix}"


def attachment_of(message: dict) -> tuple[str, str] | None:
    """Find a downloadable attachment. Returns (file_id, suggested_name)."""
    if doc := message.get("document"):
        return doc["file_id"], doc.get("file_name") or f"{doc['file_id']}.bin"
    if photos := message.get("photo"):
        largest = max(photos, key=lambda p: p.get("file_size") or 0)
        return largest["file_id"], f"photo-{time.strftime('%Y%m%d-%H%M%S')}.jpg"
    for kind, default in (
        ("video", "video.mp4"),
        ("audio", "audio.mp3"),
        ("voice", "voice.ogg"),
        ("video_note", "video-note.mp4"),
        ("animation", "animation.mp4"),
    ):
        if item := message.get(kind):
            name = item.get("file_name") or f"{time.strftime('%Y%m%d-%H%M%S')}-{default}"
            return item["file_id"], name
    return None


def download_attachment(chat_id: str, message: dict) -> Path | None:
    """Save a file sent in the chat into the working directory."""
    found = attachment_of(message)
    if not found:
        return None
    file_id, suggested = found

    info = api_call("getFile", {"file_id": file_id})
    if not isinstance(info, dict) or not info.get("file_path"):
        send_message(
            chat_id,
            "Telegram would not hand over that file. Files above 20MB cannot be "
            "downloaded by a bot - put it somewhere I can fetch with a link instead.",
        )
        return None

    entry = state.get(chat_id)
    folder = Path(entry.get("work_dir") or DEFAULT_WORK_DIR) / DOWNLOAD_SUBDIR
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        send_message(chat_id, f"Could not create {folder}: {exc}")
        return None

    # Prefer the name Telegram kept; fall back to the extension of its own path.
    name = safe_filename(suggested)
    if "." not in name:
        name += Path(str(info["file_path"])).suffix
    target = unique_path(folder, name)

    url = f"{FILE_API_BASE}/{info['file_path']}"
    try:
        with urllib.request.urlopen(url, timeout=300) as response, target.open("wb") as out:
            shutil.copyfileobj(response, out)
    except (urllib.error.URLError, OSError) as exc:
        log.warning("[%s] download failed: %s", chat_id, exc)
        send_message(chat_id, f"The download failed: {exc}")
        return None

    log.info("[%s] saved %s (%s bytes)", chat_id, target, target.stat().st_size)
    return target


def send_long(chat_id: str, text: str, filename_hint: str = "claude-output") -> None:
    """Send text, chunking it, or uploading it as a file when it is very long."""
    text = text.rstrip() or "(empty response)"
    chunks = split_text(text, TELEGRAM_MAX_CHARS)
    if len(chunks) <= MAX_CHUNKS_INLINE:
        for chunk in chunks:
            send_message(chat_id, chunk)
        return
    send_message(chat_id, chunks[0] + "\n\n[...truncated - full output attached]")
    send_document(
        chat_id,
        f"{filename_hint}.txt",
        text.encode("utf-8"),
        caption="Full output",
    )


def split_text(text: str, limit: int) -> list[str]:
    """Split on line boundaries where possible, hard-splitting over-long lines."""
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            if current:
                chunks.append(current)
            current = line
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks or [""]


# --------------------------------------------------------------------------
# Per-chat state (working directory + Claude session id), persisted to disk
# --------------------------------------------------------------------------


class State:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.Lock()
        self.data: dict[str, dict] = {}
        if path.is_file():
            try:
                self.data = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError) as exc:
                log.warning("could not read state file: %s", exc)

    def get(self, chat_id: str) -> dict:
        with self.lock:
            return dict(
                self.data.get(chat_id, {"work_dir": DEFAULT_WORK_DIR, "session_id": None})
            )

    def update(self, chat_id: str, **fields) -> None:
        with self.lock:
            entry = self.data.setdefault(
                chat_id, {"work_dir": DEFAULT_WORK_DIR, "session_id": None}
            )
            entry.update(fields)
            try:
                tmp = self.path.with_name(self.path.name + ".tmp")
                tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
                tmp.replace(self.path)
            except OSError as exc:
                log.warning("could not write state file: %s", exc)


state = State(STATE_FILE)


# --------------------------------------------------------------------------
# Running Claude Code
# --------------------------------------------------------------------------


class Job:
    """A single Claude Code run, cancellable via /stop."""

    def __init__(self, chat_id: str, prompt: str):
        self.chat_id = chat_id
        self.prompt = prompt
        self.process: subprocess.Popen | None = None
        self.cancelled = False

    def cancel(self) -> bool:
        self.cancelled = True
        proc = self.process
        if proc is None or proc.poll() is not None:
            return False
        try:
            if IS_WINDOWS:
                proc.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError) as exc:
            log.warning("could not signal process group: %s", exc)
            try:
                proc.kill()
            except OSError:
                return False
        return True


def build_command(prompt: str, session_id: str | None) -> list[str]:
    cmd = [
        CLAUDE_BIN,
        "-p",
        prompt,
        "--output-format",
        "stream-json",
        "--verbose",
        "--permission-mode",
        PERMISSION_MODE,
    ]
    for extra in EXTRA_DIRS:
        cmd += ["--add-dir", extra]
    if session_id:
        cmd += ["--resume", session_id]
    if MODEL:
        cmd += ["--model", MODEL]
    if ALLOWED_TOOLS:
        cmd += ["--allowed-tools", ALLOWED_TOOLS]
    if DISALLOWED_TOOLS:
        cmd += ["--disallowed-tools", DISALLOWED_TOOLS]
    return cmd


def describe_tool(name: str, tool_input: dict) -> str:
    """One short human-readable line describing a tool call, for progress updates."""
    if not isinstance(tool_input, dict):
        return name
    if name == "Bash":
        return f"Bash: {str(tool_input.get('command', ''))[:80]}"
    for key in ("file_path", "path", "pattern", "url", "query"):
        if key in tool_input:
            return f"{name}: {str(tool_input[key])[:80]}"
    return name


class Attempt:
    """Outcome of one `claude -p` invocation."""

    def __init__(self) -> None:
        self.text = ""
        self.session_id: str | None = None
        self.steps = 0
        self.meta: dict = {}
        self.returncode = -1
        self.stderr = ""
        self.started_ok = False


def run_once(
    job: Job,
    work_dir: str,
    session_id: str | None,
    status_id: int | None,
    started: float,
) -> Attempt:
    """Run Claude once and stream its progress into the status message."""
    chat_id = job.chat_id
    out = Attempt()
    out.session_id = session_id

    cmd = build_command(job.prompt, session_id)
    log.info("[%s] running in %s (resume=%s)", chat_id, work_dir, bool(session_id))

    last_progress = 0.0
    steps = 0
    last_step = ""
    final_text = ""
    result_meta: dict = {}
    stderr_tail: list[str] = []

    popen_kwargs: dict = {
        "cwd": work_dir,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "stdin": subprocess.DEVNULL,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
    }
    if IS_WINDOWS:
        # NEW_PROCESS_GROUP so /stop can send CTRL_BREAK to the whole tree;
        # NO_WINDOW so claude.exe does not pop a console over the desktop -
        # pythonw has no console of its own for it to inherit.
        popen_kwargs["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP | sysmon.CREATE_NO_WINDOW
        )
    else:
        popen_kwargs["start_new_session"] = True

    try:
        job.process = subprocess.Popen(cmd, **popen_kwargs)
    except FileNotFoundError:
        locate = "Get-Command claude" if IS_WINDOWS else "which claude"
        out.stderr = (
            f"Could not run '{CLAUDE_BIN}'.\n"
            f"Run `{locate}` in a normal terminal and put the full path it prints "
            "into CLAUDE_BIN in .env, then restart the bot.\n"
            "(Background services get a much smaller PATH than your terminal, so "
            "this is expected the first time.)"
        )
        return out
    except OSError as exc:
        out.stderr = f"Failed to start Claude: {exc}"
        return out

    out.started_ok = True
    proc = job.process

    def drain_stderr() -> None:
        if proc.stderr is None:
            return
        for line in proc.stderr:
            stderr_tail.append(line.rstrip())
            del stderr_tail[:-40]

    err_thread = threading.Thread(target=drain_stderr, daemon=True)
    err_thread.start()

    def watchdog() -> None:
        deadline = started + TASK_TIMEOUT
        while proc.poll() is None:
            if time.time() > deadline:
                log.warning("[%s] timeout after %ss, terminating", chat_id, TASK_TIMEOUT)
                job.cancel()
                return
            time.sleep(2)

    threading.Thread(target=watchdog, daemon=True).start()

    if proc.stdout is not None:
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            etype = event.get("type")

            if etype == "system" and event.get("session_id"):
                session_id = event["session_id"]

            elif etype == "assistant":
                for block in event.get("message", {}).get("content", []) or []:
                    if block.get("type") == "tool_use":
                        steps += 1
                        last_step = describe_tool(
                            block.get("name", "tool"), block.get("input", {})
                        )

            elif etype == "result":
                result_meta = event
                if event.get("session_id"):
                    session_id = event["session_id"]
                raw = event.get("result")
                if isinstance(raw, str):
                    final_text = raw
                elif raw is not None:
                    final_text = json.dumps(raw, ensure_ascii=False, indent=2)

            now = time.time()
            if status_id and now - last_progress >= PROGRESS_INTERVAL:
                last_progress = now
                elapsed = int(now - started)
                detail = f"\n{last_step}" if last_step else ""
                edit_message(
                    chat_id,
                    status_id,
                    f"Working... {elapsed}s / {steps} step(s){detail}",
                )
                send_chat_action(chat_id)

    out.returncode = proc.wait()
    err_thread.join(timeout=2)

    out.text = final_text
    out.session_id = session_id
    out.steps = steps
    out.meta = result_meta
    out.stderr = "\n".join(stderr_tail).strip()
    return out


def run_claude(job: Job) -> None:
    chat_id = job.chat_id
    entry = state.get(chat_id)
    work_dir = entry.get("work_dir") or DEFAULT_WORK_DIR
    session_id = entry.get("session_id")

    if not Path(work_dir).is_dir():
        send_message(chat_id, f"Working directory does not exist: {work_dir}\nUse /cd <path>.")
        return

    status = send_message(chat_id, "Working...")
    status_id = status.get("message_id") if status else None
    started = time.time()

    result = run_once(job, work_dir, session_id, status_id, started)

    # A stored session id can go stale (pruned history, a directory that moved),
    # and that would otherwise break every future message in this chat. Drop it
    # and retry once from scratch before reporting a failure.
    if not result.text and not job.cancelled and session_id and result.started_ok:
        log.info("[%s] retrying without --resume (stale session %s)", chat_id, session_id)
        state.update(chat_id, session_id=None)
        result = run_once(job, work_dir, None, status_id, started)

    if result.session_id:
        state.update(chat_id, session_id=result.session_id)

    if status_id:
        api_call("deleteMessage", {"chat_id": chat_id, "message_id": status_id})

    elapsed = int(time.time() - started)

    if job.cancelled:
        send_message(chat_id, f"Stopped after {elapsed}s.")
        return

    if not result.text:
        detail = f"\n\n{result.stderr[-1500:]}" if result.stderr else ""
        if not result.started_ok:
            send_message(chat_id, result.stderr)
            return
        send_message(
            chat_id,
            f"Claude exited with code {result.returncode} and produced no result.{detail}",
        )
        send_finish_shot(chat_id, job)
        return

    footer_bits = [f"{elapsed}s", f"{result.steps} step(s)"]
    cost = result.meta.get("total_cost_usd")
    if isinstance(cost, (int, float)):
        footer_bits.append(f"${cost:.3f}")
    if result.meta.get("is_error"):
        footer_bits.append("ended with an error")
    footer = "\n\n-- " + " / ".join(footer_bits)

    send_long(chat_id, result.text + footer)
    send_finish_shot(chat_id, job)


# --------------------------------------------------------------------------
# Command handling
# --------------------------------------------------------------------------

# Asking for a picture of the screen in plain language should get a picture,
# not a Claude task that has no way to send one back. Matched in Hebrew and
# English; anything left over after the phrase still runs as a task, so
# "take a screenshot and tell me what is open" does both.
SCREENSHOT_PATTERNS = [
    r"screen ?shots?",
    r"take (a |another )?(picture|photo|shot) of (the |my )?screen",
    r"show me (the |my |your )?screen",
    r"what(\'s| is)? on (the |my |your )?screen",
    r"צילום מסך",
    r"צילומי מסך",
    r"תצלם(\s+לי)?(\s+את)?(\s+ה?מסך)?",
    r"צלם(\s+לי)?(\s+את)?(\s+ה?מסך)?",
    r"תראה לי את ה?מסך",
    r"מה (יש )?על ה?מסך",
    r"סקרין ?שוט",
]
SCREENSHOT_RE = re.compile("|".join(f"(?:{p})" for p in SCREENSHOT_PATTERNS), re.IGNORECASE)


# Words that carry no instruction on their own. Without this, "send me a
# screenshot" leaves three words behind and buys a pointless Claude call.
FILLER_WORDS = {
    "send", "me", "a", "an", "the", "please", "to", "give", "take", "get", "my",
    "and", "then", "also", "of", "for", "now", "can", "you", "just", "it",
    "תשלח", "שלח", "לי", "את", "ה", "בבקשה", "תן", "תוכל", "עכשיו", "וגם",
    "ואז", "גם", "אפשר", "רגע", "בוא",
}


def meaningful_words(text: str) -> list[str]:
    return [w for w in re.findall(r"[\w\u0590-\u05FF]+", text) if w.lower() not in FILLER_WORDS]


def screenshot_request(text: str) -> tuple[bool, str]:
    """Does this ask for a screenshot, and what else does it ask for?

    Returns (matched, leftover). The leftover is the message minus the phrase
    that matched, so a request that carries a real instruction as well can
    still be run as a task.
    """
    match = SCREENSHOT_RE.search(text)
    if not match:
        return False, text
    leftover = (text[: match.start()] + " " + text[match.end() :]).strip()
    leftover = re.sub(r"^[\s,.:;\-ו]+|[\s,.:;\-]+$", "", leftover)
    return True, leftover


HELP = """Send me any instruction and I will run it as a Claude Code task on this computer.

Controlling the machine:
/open <url|app> - open a site, file or app and bring it to the front
/apps - what has a window open
/close <app> - close an application
/play /pause /next /prev - whatever is playing
/vol up|down|mute - volume
/lock - lock the screen (everything keeps running)
/awake on|off - keep the machine awake so I stay reachable
/sleep now - put it to sleep (I go quiet until you wake it)
/wake - send a wake packet to another machine on this network
/cycle 30 - sleep, waking every 30 min to check for messages (/cycle on repeats it)
/schedule 60 - the same, kept by Windows: survives restarts and crashes
/wakers - what is allowed to wake this machine, and what woke it last
/quiet 23:00 07:00 - no wake notices and no holding it up at night
/ready - one tap: be up and usable, and say so the moment you are
/wakeup 14:30 - wake the machine at a time you pick (or /wakeup 45 for minutes)
/shots on|off - a picture of the screen after every task (on by default)
/clip - read the clipboard;  /clip <text> - set it

Telling you first:
/watch disk 20 | cpu 90 | process <name> | file <path>
/watches - what is being watched;  /unwatch <number>

Files:
/ls <path> - what is in a folder
/get <path> - send me that file
/find <name> - search for a file anywhere I can reach
/recent - the files that changed most recently
/zip <folder> - bundle a folder and send it here

Watching the machine:
/screenshot - every monitor in one picture (/screenshot 2 for just the second)
/screens - what monitors this machine has
/sys - uptime, CPU, memory, disk, battery
/ps - the busiest processes
/open <url or path> - open a site or file on that screen

Running tasks:
/status - show what is running right now
/queue - how many tasks are waiting
/stop - cancel the running task
/new - start a fresh conversation (forget context)

Setup:
/help - this message
/id - show this chat's id (needed for ALLOWED_CHAT_IDS)
/pwd - show the current working directory
/version - which copy of the code is running, and from where
/menu - choose which commands show up when you type /
/update - pull the newest code and restart, from here
/restart - restart me without pulling anything
/cd <path> - change the working directory

Send me a file and I save it into the working directory. Add a caption to say
what to do with it - upload it somewhere, rename it, convert it.

Anything that is not a command is sent straight to Claude Code."""


class ChatWorker(threading.Thread):
    """One worker thread per chat, so tasks run in order and never overlap."""

    def __init__(self, chat_id: str):
        super().__init__(daemon=True)
        self.chat_id = chat_id
        self.queue: queue.Queue[Job] = queue.Queue()
        self.current: Job | None = None

    def run(self) -> None:
        while True:
            job = self.queue.get()
            self.current = job
            try:
                run_claude(job)
            except Exception:  # keep the worker alive whatever happens
                log.exception("[%s] job crashed", self.chat_id)
                send_message(
                    self.chat_id,
                    "Internal error while running the task; see the bot log.",
                )
                send_finish_shot(self.chat_id, job)
            finally:
                self.current = None
                self.queue.task_done()


workers: dict[str, ChatWorker] = {}
workers_lock = threading.Lock()


def worker_for(chat_id: str) -> ChatWorker:
    with workers_lock:
        worker = workers.get(chat_id)
        if worker is None:
            worker = ChatWorker(chat_id)
            worker.start()
            workers[chat_id] = worker
        return worker


KNOWN_COMMANDS = (
    "start", "help", "id", "pwd", "cd", "new", "status", "queue", "stop",
    "sys", "system", "ps", "top", "screenshot", "screen", "shot", "open",
    "apps", "close", "play", "pause", "playpause", "next", "skip", "prev",
    "previous", "back", "vol", "volume", "lock", "awake", "stayawake",
    "sleep", "wake", "cycle", "shots", "watch", "watches", "watching",
    "unwatch", "clip", "clipboard", "ls", "dir", "files", "get",
    "version", "ver", "schedule", "menu", "update", "restart",
    "wakers", "waketimers", "quiet", "wakeup", "alarm",
    "find", "recent", "latest", "zip", "screens", "monitors",
    "ready", "usenow",
)


def handle_command(chat_id: str, text: str) -> bool:
    """Returns True if the text was a bot command and has been handled."""
    match = re.match(r"^/([a-zA-Z_]+)(?:@\w+)?(?:\s+(.*))?$", text, re.DOTALL)
    if not match:
        return False
    cmd = match.group(1).lower()
    arg = (match.group(2) or "").strip()
    entry = state.get(chat_id)

    if cmd in ("start", "help"):
        send_message(chat_id, HELP)
    elif cmd == "id":
        send_message(chat_id, f"Chat id: {chat_id}")
    elif cmd == "pwd":
        send_message(chat_id, entry.get("work_dir") or DEFAULT_WORK_DIR)
    elif cmd == "cd":
        if not arg:
            send_message(chat_id, "Usage: /cd <path>")
        else:
            target = Path(os.path.expanduser(arg))
            if not target.is_absolute():
                target = Path(entry.get("work_dir") or DEFAULT_WORK_DIR) / target
            target = target.resolve()
            if target.is_dir():
                state.update(chat_id, work_dir=str(target), session_id=None)
                send_message(chat_id, f"Working directory: {target}\n(context reset)")
            else:
                send_message(chat_id, f"Not a directory: {target}")
    elif cmd == "new":
        state.update(chat_id, session_id=None)
        send_message(chat_id, "Context cleared. The next message starts a fresh conversation.")
    elif cmd == "status":
        worker = workers.get(chat_id)
        job = worker.current if worker else None
        send_message(chat_id, f"Running: {job.prompt[:300]}" if job else "Idle.")
    elif cmd == "queue":
        worker = workers.get(chat_id)
        waiting = worker.queue.qsize() if worker else 0
        running = 1 if worker and worker.current else 0
        send_message(chat_id, f"{running} running, {waiting} waiting.")
    elif cmd == "stop":
        worker = workers.get(chat_id)
        job = worker.current if worker else None
        if job and job.cancel():
            send_message(chat_id, "Stopping...")
        else:
            send_message(chat_id, "Nothing is running.")

    # Machine observation. These shell out, so they run off the polling thread
    # to keep the bot answering while they work.
    elif cmd in ("sys", "system"):
        spawn(lambda: send_message(chat_id, sysmon.system_report(entry.get("work_dir"))))
    elif cmd in ("ps", "top"):
        spawn(lambda: send_long(chat_id, sysmon.process_list(), "processes"))
    elif cmd in ("screenshot", "screen", "shot"):
        spawn(lambda: do_screenshot(chat_id, arg))
    elif cmd in ("screens", "monitors"):
        spawn(lambda: send_message(chat_id, sysmon.screen_layout()))
    elif cmd == "open":
        spawn(lambda: do_open(chat_id, arg))
    elif cmd == "apps":
        spawn(lambda: send_long(chat_id, sysmon.list_windows(), "windows"))
    elif cmd == "close":
        if not arg:
            send_message(chat_id, "Usage: /close <app>\nFor example: /close spotify")
        else:
            spawn(lambda: send_message(chat_id, sysmon.close_app(arg)[1]))
    elif cmd in ("play", "pause", "playpause"):
        spawn(lambda: do_media(chat_id, "playpause", "Play/pause sent."))
    elif cmd in ("next", "skip"):
        spawn(lambda: do_media(chat_id, "next", "Skipped forward."))
    elif cmd in ("prev", "previous", "back"):
        spawn(lambda: do_media(chat_id, "previous", "Skipped back."))
    elif cmd in ("vol", "volume"):
        spawn(lambda: do_volume(chat_id, arg))
    elif cmd == "lock":
        spawn(lambda: do_lock(chat_id))
    elif cmd in ("awake", "stayawake"):
        spawn(lambda: do_awake(chat_id, arg))
    elif cmd == "sleep":
        spawn(lambda: do_sleep(chat_id, arg))
    elif cmd == "wake":
        spawn(lambda: do_wake(chat_id, arg))
    elif cmd == "cycle":
        spawn(lambda: do_cycle(chat_id, arg))
    elif cmd == "schedule":
        spawn(lambda: do_schedule(chat_id, arg))
    elif cmd == "quiet":
        do_quiet(chat_id, arg)
    elif cmd in ("wakeup", "alarm"):
        spawn(lambda: do_wakeup(chat_id, arg))
    elif cmd in ("ready", "usenow"):
        spawn(lambda: do_ready(chat_id))
    elif cmd in ("wakers", "waketimers"):
        spawn(lambda: send_long(chat_id, sysmon.wake_sources(), "wake sources"))
    elif cmd == "shots":
        do_shots(chat_id, arg)
    elif cmd == "menu":
        spawn(lambda: do_menu(chat_id, arg))
    elif cmd == "update":
        spawn(lambda: do_update(chat_id))
    elif cmd == "restart":
        spawn(lambda: do_restart(chat_id))
    elif cmd in ("version", "ver"):
        spawn(lambda: send_message(chat_id, version_report()))
    elif cmd == "watch":
        do_watch(chat_id, arg)
    elif cmd in ("watches", "watching"):
        do_watches(chat_id)
    elif cmd == "unwatch":
        do_unwatch(chat_id, arg)
    elif cmd in ("clip", "clipboard"):
        spawn(lambda: do_clipboard(chat_id, arg))
    elif cmd in ("ls", "dir", "files"):
        spawn(lambda: do_ls(chat_id, arg))
    elif cmd == "get":
        spawn(lambda: do_get(chat_id, arg))
    elif cmd == "find":
        spawn(lambda: do_find(chat_id, arg))
    elif cmd in ("recent", "latest"):
        spawn(lambda: do_recent(chat_id, arg))
    elif cmd == "zip":
        spawn(lambda: do_zip(chat_id, arg))

    else:
        # Handing an unknown slash command to Claude gets you Claude's own
        # "unknown command" back, which reads like the bot is broken.
        near = difflib.get_close_matches(cmd, KNOWN_COMMANDS, n=1, cutoff=0.6)
        hint = f"\nDid you mean /{near[0]}?" if near else ""
        send_message(
            chat_id,
            f"I do not have a /{cmd} command.{hint}\n"
            "Send /help for the list.\n"
            "If it was just built for you, send /update - I am running the code "
            "that was on disk when I started.\n"
            "And if you meant it as a task for Claude, send it without the slash.",
        )
    return True


def spawn(fn) -> None:
    threading.Thread(target=fn, daemon=True).start()


def do_open(chat_id: str, target: str) -> None:
    okay, message = sysmon.open_target(target)
    send_message(chat_id, message)
    if okay:
        # Proof it actually landed on the screen, which is the whole point of
        # opening something on a machine nobody is sitting at. open_target
        # already waited for the window before focusing it.
        time.sleep(1.5)
        image, _ = sysmon.screenshot()
        if image:
            send_photo(chat_id, "screen.png", image, caption=time.strftime("%H:%M:%S"))


VOLUME_STEPS = 5   # each key press moves the system volume about 2%


def do_media(chat_id: str, action: str, done: str) -> None:
    okay, problem = sysmon.press_media(action)
    send_message(chat_id, done if okay else (problem or f"Could not send {action}."))


def do_volume(chat_id: str, arg: str) -> None:
    choice = arg.strip().lower()
    actions = {
        "up": ("volumeup", VOLUME_STEPS, "Volume up."),
        "down": ("volumedown", VOLUME_STEPS, "Volume down."),
        "mute": ("mute", 1, "Muted (send it again to unmute)."),
        "unmute": ("mute", 1, "Unmuted (this toggles, so check /screenshot)."),
    }
    if choice not in actions:
        send_message(chat_id, "Usage: /vol up | down | mute")
        return
    action, times, done = actions[choice]
    okay, problem = sysmon.press_media(action, times)
    send_message(chat_id, done if okay else (problem or "Could not change the volume."))


def do_awake(chat_id: str, arg: str) -> None:
    choice = arg.strip().lower()
    if choice in ("", "status"):
        holding = sysmon.awake_state()
        send_message(
            chat_id,
            "Staying awake — I will keep answering.\nSend /awake off to let it sleep."
            if holding else
            "Sleeping normally. Once it sleeps I stop answering until you wake it.\n"
            "Send /awake on before you leave to keep me reachable.",
        )
        return
    if choice not in ("on", "off"):
        send_message(chat_id, "Usage: /awake on | off\nOr /awake on its own to see the state.")
        return

    # Either answer ends the countdown: "on" makes the hold open-ended, and
    # "off" means let it sleep now rather than in forty minutes.
    cancel_wake_grace()
    # "Stay awake" and "keep dropping back to sleep" cannot both be true.
    cycle_was_on = stop_cycle() if choice == "on" else False
    okay, message = sysmon.keep_awake(choice == "on")
    if okay and choice == "on":
        message = "Staying awake for as long as you want now - no countdown."
        if cycle_was_on:
            message += "\nThe wake cycle is off - it would have put you back to sleep."
    send_message(chat_id, message)


def do_wake(chat_id: str, arg: str) -> None:
    mac = arg.strip() or WOL_MAC
    if not mac:
        send_message(
            chat_id,
            "Usage: /wake <mac address>\n"
            "Or set WOL_MAC in .env and just send /wake.\n\n"
            "This only works from a device that is awake on the same network as "
            "the machine you are waking - a sleeping machine cannot wake itself.",
        )
        return
    okay, message = sysmon.wake_on_lan(mac, WOL_BROADCAST)
    send_message(chat_id, message)


def do_sleep(chat_id: str, arg: str) -> None:
    # Sleeping ends the conversation until someone is physically there, so it
    # takes a deliberate word rather than a bare command.
    if arg.strip().lower() != "now":
        send_message(
            chat_id,
            "This puts the machine to sleep, and then I cannot answer you at all "
            "until you wake it yourself.\n\nSend /sleep now if that is what you want.",
        )
        return

    # With a cycle running, "sleep" means "back to sleep until the next
    # alarm", not "sleep until someone walks over to the machine".
    if cycle_state() is not None:
        minutes = cycle_state()
        send_message(chat_id, f"Back to sleep. I will be up again within {minutes} minutes.")
        okay, problem = cycle_sleep()
        if not okay:
            send_message(chat_id, problem)
        return

    okay, message = sysmon.sleep_now()
    send_message(chat_id, message)


def do_lock(chat_id: str) -> None:
    okay, problem = sysmon.lock_screen()
    send_message(
        chat_id,
        "Screen locked. Everything keeps running behind it, including me."
        if okay else (problem or "Could not lock the screen."),
    )


def do_clipboard(chat_id: str, arg: str) -> None:
    if arg:
        okay, message = sysmon.clipboard_set(arg)
        send_message(chat_id, message)
        return
    okay, content = sysmon.clipboard_get()
    send_long(chat_id, content if okay else content, "clipboard")


def do_ls(chat_id: str, arg: str) -> None:
    entry = state.get(chat_id)
    target = arg.strip() or (entry.get("work_dir") or DEFAULT_WORK_DIR)
    okay, listing = sysmon.list_dir(target)
    send_long(chat_id, listing, "listing")


# Telegram accepts uploads up to 50MB; stop short of it so the failure is a
# clear message rather than a rejected upload.
MAX_UPLOAD_BYTES = 45 * 1024 * 1024


def do_get(chat_id: str, arg: str) -> None:
    if not arg:
        send_message(chat_id, "Usage: /get <full path>\nUse /ls to find it first.")
        return
    entry = state.get(chat_id)
    path = Path(os.path.expanduser(arg.strip().strip('"').strip("\'")))
    if not path.is_absolute():
        path = Path(entry.get("work_dir") or DEFAULT_WORK_DIR) / path
    if not path.is_file():
        send_message(chat_id, f"No such file:\n{path}")
        return
    size = path.stat().st_size
    if size > MAX_UPLOAD_BYTES:
        send_message(
            chat_id,
            f"{path.name} is {sysmon.human_bytes(size)}. Telegram caps uploads at "
            "50MB - zip it or split it first.",
        )
        return
    send_chat_action(chat_id, "upload_document")
    try:
        content = path.read_bytes()
    except OSError as exc:
        send_message(chat_id, f"Could not read it: {exc}")
        return
    send_document(chat_id, path.name, content, caption=f"{sysmon.human_bytes(size)}")


def reachable_roots(chat_id: str) -> list[str]:
    """Everywhere this chat may look: the working directory and what it was
    explicitly given on top of it."""
    entry = state.get(chat_id)
    roots = [entry.get("work_dir") or DEFAULT_WORK_DIR]
    roots.extend(EXTRA_DIRS)
    seen: list[str] = []
    for root in roots:
        if root and root not in seen:
            seen.append(root)
    return seen


def do_find(chat_id: str, arg: str) -> None:
    needle = arg.strip()
    if not needle:
        send_message(
            chat_id,
            "Usage: /find <part of a name>\nFor example: /find homework\n"
            "Looks through the working directory and any folder you granted "
            "on top of it.",
        )
        return

    send_chat_action(chat_id, "typing")
    roots = reachable_roots(chat_id)
    hits = sysmon.find_files(needle, roots)
    if not hits:
        send_message(
            chat_id,
            f"Nothing named like {needle} under:\n" + "\n".join(roots)
            + "\n\nAdd folders with EXTRA_DIRS in .env if it lives elsewhere.",
        )
        return
    listing = "\n".join(str(path) for path in hits)
    send_long(
        chat_id,
        f"{len(hits)} match(es) for {needle}:\n{listing}\n\n"
        "Send /get <path> for any of them.",
        "matches",
    )


def do_recent(chat_id: str, arg: str) -> None:
    words = arg.split()
    limit = 15
    if words and words[-1].isdigit():
        limit = max(1, min(int(words[-1]), 50))
        words = words[:-1]

    if words:
        folder = Path(os.path.expanduser(" ".join(words)))
        if not folder.is_absolute():
            folder = Path(state.get(chat_id).get("work_dir") or DEFAULT_WORK_DIR) / folder
        if not folder.is_dir():
            send_message(chat_id, f"Not a folder:\n{folder}")
            return
        roots = [str(folder)]
    else:
        roots = reachable_roots(chat_id)

    send_chat_action(chat_id, "typing")
    rows = sysmon.recent_files(roots, limit)
    if not rows:
        send_message(chat_id, "Nothing there.\n" + "\n".join(roots))
        return
    send_long(
        chat_id,
        f"Last {len(rows)} changed:\n{sysmon.describe_files(rows)}\n\n"
        "Send /get <path> for any of them.",
        "recent",
    )


def do_zip(chat_id: str, arg: str) -> None:
    if not arg.strip():
        send_message(
            chat_id,
            "Usage: /zip <folder>\nBundles the folder and sends it here.\n"
            "For a single file, /get is enough.",
        )
        return

    folder = Path(os.path.expanduser(arg.strip().strip('"').strip("'")))
    if not folder.is_absolute():
        folder = Path(state.get(chat_id).get("work_dir") or DEFAULT_WORK_DIR) / folder

    send_chat_action(chat_id, "upload_document")
    okay, made = sysmon.zip_folder(str(folder))
    if not okay:
        send_message(chat_id, made)
        return

    archive = Path(made)
    try:
        size = archive.stat().st_size
        content = archive.read_bytes() if size <= MAX_UPLOAD_BYTES else b""
    except OSError as exc:
        send_message(chat_id, f"Could not read the zip: {exc}")
        return

    if not content:
        # Too big to send, so it stays on disk where it can still be useful.
        send_message(
            chat_id,
            f"{folder.name} zips to {sysmon.human_bytes(size)}, and Telegram stops "
            "at 50MB.\nThe zip is waiting at:\n" + made,
        )
        return

    send_document(chat_id, archive.name, content,
                  caption=f"{folder.name} - {sysmon.human_bytes(size)}")
    # It only existed to be sent. A temp folder filling with old zips helps
    # nobody, least of all a disk that may already be under a watch.
    try:
        archive.unlink()
    except OSError:
        pass


def do_screenshot(chat_id: str, arg: str = "") -> None:
    choice = arg.strip()
    monitor = int(choice) if choice.isdigit() else 0

    send_chat_action(chat_id, "upload_photo")
    image, error = sysmon.screenshot(monitor)
    if image is None:
        send_message(chat_id, error or "Screenshot failed.")
        return

    # The size is read out of the PNG itself, so a capture that came back
    # smaller than the desktop shows up in the caption rather than being
    # something you have to notice by eye.
    size = sysmon.png_size(image)
    where = f"monitor {monitor}" if monitor else "all monitors"
    measured = f" - {size[0]}x{size[1]}" if size else ""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    send_photo(chat_id, "screen.png", image, caption=f"{stamp} ({where}{measured})")


# A task usually ends by changing something on screen. Sending the picture
# unasked is how you see what actually happened, not just what Claude says
# happened.
SHOTS_DEFAULT = True


def shots_enabled(chat_id: str) -> bool:
    return bool(state.get(chat_id).get("shots", SHOTS_DEFAULT))


def send_finish_shot(chat_id: str, job: "Job") -> None:
    """Show the screen once a task is done, if this chat wants that."""
    if not shots_enabled(chat_id):
        return
    image, error = sysmon.screenshot()
    if image is None:
        # A locked screen or a machine with no display would otherwise attach
        # the same complaint to every single task.
        log.info("[%s] no screenshot after the task: %s", chat_id, error)
        return
    prompt = " ".join(job.prompt.split())
    if len(prompt) > 120:
        prompt = prompt[:117] + "..."
    send_photo(chat_id, "screen.png", image, caption=f"After: {prompt}")


SHOTS_USAGE = (
    "Usage: /shots on | off\n"
    "On means a picture of the screen after every task I finish.\n"
    "/screenshot still works whenever you ask, either way."
)


def do_shots(chat_id: str, arg: str) -> None:
    choice = arg.strip().lower()
    if choice in ("", "status"):
        send_message(
            chat_id,
            "I send a picture of the screen after every task. /shots off to stop."
            if shots_enabled(chat_id)
            else "I do not send screenshots after tasks. /shots on to turn it back on.",
        )
        return
    if choice not in ("on", "off"):
        send_message(chat_id, SHOTS_USAGE)
        return
    state.update(chat_id, shots=choice == "on")
    send_message(
        chat_id,
        "Right - a picture of the screen after every task from now on."
        if choice == "on"
        else "No more screenshots after tasks. Ask for one any time with /screenshot.",
    )


BOT_FILE = Path(__file__).resolve()


def running_commit() -> str:
    """The commit of the checkout this process is actually running from."""
    code, out, _ = sysmon._run(
        ["git", "-C", str(BOT_FILE.parent), "log", "-1", "--format=%h %ad %s",
         "--date=short"],
        timeout=10,
    )
    return out.strip() if code == 0 and out.strip() else "not a git checkout"


def version_report() -> str:
    """Which copy of the code is answering, and how old it is.

    Two clones of this repo look identical from Telegram, so when an update
    seems not to have landed, this is the question that settles it.
    """
    changed = time.strftime("%Y-%m-%d %H:%M", time.localtime(BOT_FILE.stat().st_mtime))
    newest = ", ".join("/" + c for c in ("cycle", "shots", "wake") if c in KNOWN_COMMANDS)
    return (
        f"Running from:\n{BOT_FILE}\n\n"
        f"File last changed: {changed}\n"
        f"Commit: {running_commit()}\n\n"
        f"Newest commands in this copy: {newest}\n"
        "If that path is not the folder you ran git pull in, that is the problem."
    )


# --------------------------------------------------------------------------
# The / menu: kept in step with the code, and yours to choose
# --------------------------------------------------------------------------

# Telegram holds the menu on its own servers, not in this file, so a command
# added here stayed invisible until somebody re-ran the setup wizard. The bot
# now publishes it at every start: the menu can never be older than the code.


def publish_menu(names, chat_id: str | None = None) -> bool:
    """Put this list of commands in the / menu, for one chat or for all."""
    params: dict = {"commands": bot_commands.payload(list(names))}
    if chat_id is not None:
        params["scope"] = {"type": "chat", "chat_id": int(chat_id)}
    return api_call("setMyCommands", params) is not None


def chat_menu(chat_id: str) -> list[str]:
    """The commands this chat chose, or the default list."""
    chosen = state.get(chat_id).get("menu")
    if not isinstance(chosen, list) or not chosen:
        return list(bot_commands.DEFAULT_MENU)
    return [name for name in chosen if name in bot_commands.NAMES]


def refresh_menus() -> None:
    """Publish the menu everyone sees, then each chat's own choice over it."""
    if not publish_menu(bot_commands.DEFAULT_MENU):
        log.warning("Could not publish the command menu; it may look out of date")
        return
    for chat_id in ALLOWED_CHAT_IDS:
        if state.get(chat_id).get("menu"):
            publish_menu(chat_menu(chat_id), chat_id)


MENU_USAGE = (
    "Usage:\n"
    "/menu screenshot cycle sys     put exactly these in the menu\n"
    "/menu all                      every command there is\n"
    "/menu reset                    back to the usual short list\n\n"
    "The menu is the list you get when you type / in Telegram. Every command "
    "keeps working whether or not it is in there."
)


def do_menu(chat_id: str, arg: str) -> None:
    words = arg.replace(",", " ").split()

    if not words:
        current = chat_menu(chat_id)
        rest = [n for n in bot_commands.NAMES if n not in current]
        send_message(
            chat_id,
            "In your menu now:\n"
            + "  ".join("/" + n for n in current)
            + ("\n\nAlso available, not in the menu:\n" + "  ".join("/" + n for n in rest)
               if rest else "")
            + "\n\n" + MENU_USAGE,
        )
        return

    wanted = [w.lower().lstrip("/") for w in words]

    if wanted == ["reset"]:
        state.update(chat_id, menu=None)
        chosen = list(bot_commands.DEFAULT_MENU)
    elif wanted == ["all"]:
        chosen = list(bot_commands.NAMES)
        state.update(chat_id, menu=chosen)
    else:
        unknown = [w for w in wanted if w not in bot_commands.NAMES]
        if unknown:
            send_message(
                chat_id,
                "No such command: " + ", ".join("/" + u for u in unknown) + "\n"
                "Send /menu on its own to see every name you can pick.",
            )
            return
        # Keep the catalogue's order rather than the order they were typed, so
        # the menu reads the same way every time.
        chosen = [n for n in bot_commands.NAMES if n in set(wanted)]
        state.update(chat_id, menu=chosen)

    if not publish_menu(chosen, chat_id):
        send_message(chat_id, "Telegram would not take the new menu. Nothing changed.")
        return
    send_message(
        chat_id,
        "Your menu is now:\n"
        + "  ".join("/" + n for n in chosen)
        + "\n\nClose and reopen the chat if the / list still looks old.",
    )


# --------------------------------------------------------------------------
# Updating and restarting from the chat
# --------------------------------------------------------------------------

# Pulling and restarting meant walking to the machine, which is the one thing
# this bot exists to avoid - and a restart that was skipped is why an update
# kept looking like it had not landed.


def git(*args: str, timeout: int = 120) -> tuple[int, str]:
    code, out, err = sysmon._run(
        ["git", "-C", str(BOT_FILE.parent), *args], timeout=timeout
    )
    return code, (out or err).strip()


def code_compiles() -> tuple[bool, str]:
    """Would the code on disk survive a restart?

    Restarting into a file that will not parse leaves nothing running and no
    way to fix it from here, so this is checked before anything is restarted.
    """
    import py_compile

    for name in ("telegram_claude_bot.py", "sysmon.py", "bot_commands.py"):
        path = BOT_FILE.parent / name
        if not path.is_file():
            continue
        try:
            py_compile.compile(str(path), doraise=True)
        except py_compile.PyCompileError as exc:
            return False, str(exc)
        except OSError as exc:
            return False, f"{name}: {exc}"
    return True, ""


def restart_now() -> None:
    """Replace this process with a fresh one running the code on disk."""
    # The new process claims the lock, so this one has to let go of it first.
    release_lock()
    log.info("restarting into %s", BOT_FILE)
    os.execv(sys.executable, [sys.executable, str(BOT_FILE)])


def do_restart(chat_id: str) -> None:
    okay, problem = code_compiles()
    if not okay:
        send_message(
            chat_id,
            "Not restarting - the code on disk would not start:\n\n"
            f"{problem[:1500]}\n\n"
            "I am still running the old version, so you have not lost anything.",
        )
        return
    send_message(chat_id, "Restarting. Give me a few seconds, then send /version.")
    restart_now()


def do_update(chat_id: str) -> None:
    send_chat_action(chat_id, "typing")
    before = running_commit()

    code, out = git("pull", "--ff-only")
    if code != 0:
        send_message(
            chat_id,
            f"git pull failed:\n{out[:1500]}\n\nNothing changed - I am still running "
            f"{before}.",
        )
        return

    if "Already up to date" in out or "Already up-to-date" in out:
        send_message(chat_id, f"Already on the newest version:\n{before}")
        return

    okay, problem = code_compiles()
    if not okay:
        send_message(
            chat_id,
            "Pulled, but the new code will not start:\n\n"
            f"{problem[:1000]}\n\n"
            "I am staying on the version already running, so you can still reach me. "
            "This needs fixing at the machine.",
        )
        return

    send_message(
        chat_id,
        f"Pulled:\n{running_commit()}\n\nRestarting - send /version in a few seconds.",
    )
    restart_now()


# --------------------------------------------------------------------------
# Buttons
# --------------------------------------------------------------------------

# Typing /wakeup 5 and tapping a button do the same thing, but only one of
# them feels like a remote control - and that is the whole point of a phone.

WAKE_BUTTON_CHOICES = (5, 15, 30, 60, 120)


def wake_buttons() -> list[list[tuple[str, str]]]:
    labels = [(f"{m} min" if m < 60 else f"{m // 60}h", f"wake:{m}")
              for m in WAKE_BUTTON_CHOICES]
    return [
        [("Use it now", "ready:now")],
        labels[:3],
        labels[3:],
        [("Cancel the alarm", "wake:off")],
    ]


def handle_button(press: dict) -> None:
    """A tap on one of our own buttons.

    Telegram leaves the button spinning until the press is answered, so that
    happens first, whatever the tap turns out to ask for.
    """
    press_id = press.get("id")
    message = press.get("message") or {}
    chat_id = str((message.get("chat") or {}).get("id", ""))
    data = str(press.get("data") or "")

    def answered(note: str = "") -> None:
        if press_id:
            api_call(
                "answerCallbackQuery",
                {"callback_query_id": press_id, "text": note[:200]},
                timeout=15,
            )

    if chat_id not in ALLOWED_CHAT_IDS:
        log.warning("ignoring a button press from unauthorized chat %s", chat_id)
        answered("This bot is private.")
        return

    # Only our own buttons, and only the values we put on them: a callback can
    # carry any text at all, so nothing here is taken on trust.
    if data == "ready:now":
        answered("Waking it for you")
        spawn(lambda: do_ready(chat_id))
        return

    if data == "wake:off":
        answered("Clearing the alarm")
        spawn(lambda: do_wakeup(chat_id, "off"))
        return

    if data.startswith("wake:"):
        minutes = data.split(":", 1)[1]
        if minutes.isdigit() and int(minutes) in WAKE_BUTTON_CHOICES:
            answered(f"Waking in {minutes} minutes")
            spawn(lambda: do_wakeup(chat_id, minutes))
            return

    answered("I do not know that button.")
    log.warning("unknown button data: %r", data[:80])


def handle_message(message: dict) -> None:
    chat = message.get("chat") or {}
    chat_id = str(chat.get("id", ""))
    if not chat_id:
        return

    if chat_id not in ALLOWED_CHAT_IDS:
        log.warning("rejected message from unauthorized chat %s", chat_id)
        send_message(
            chat_id,
            "This bot is private.\n"
            "If it is yours, add this chat id to ALLOWED_CHAT_IDS and restart it:\n"
            f"{chat_id}",
        )
        return

    # A message means this is not a quiet tick, so the machine stays up.
    note_activity()

    text = (message.get("text") or message.get("caption") or "").strip()

    # A file sent in the chat lands in the working directory, so the next
    # instruction can just refer to it.
    saved = None
    if attachment_of(message):
        send_chat_action(chat_id, "typing")
        saved = download_attachment(chat_id, message)
        if saved is None:
            return
        send_message(chat_id, f"Saved:\n{saved}")
        if not text:
            send_message(
                chat_id,
                "Tell me what to do with it - for example: upload it to the site, "
                "rename it, or convert it.",
            )
            return

    if not text:
        send_message(chat_id, "Send me text, or a file with a caption saying what to do.")
        return

    if handle_command(chat_id, text):
        return

    wants_shot, leftover = screenshot_request(text)
    if wants_shot:
        spawn(lambda: do_screenshot(chat_id))
        # Only a request that carries a real instruction beyond the phrase is
        # worth a Claude call as well.
        if len(meaningful_words(leftover)) < 3:
            return
        text = leftover

    if saved is not None:
        # Name the file explicitly; the caption alone rarely says where it went.
        text = f"{text}\n\nThe file I just sent is at: {saved}"

    worker = worker_for(chat_id)
    worker.queue.put(Job(chat_id, text))
    if worker.current is not None or worker.queue.qsize() > 1:
        send_message(chat_id, f"Queued (position {worker.queue.qsize()}).")


# --------------------------------------------------------------------------
# Watches: the bot speaking first
# --------------------------------------------------------------------------

WATCH_INTERVAL = 30      # seconds between checks
WAKE_GAP = 180           # a jump larger than this means the machine slept

# A machine woken by a timer would fall straight back to sleep on its idle
# timer, long before anyone in a lesson looks at their phone. Holding it awake
# for a while turns the wake notice into something you can actually act on.
WAKE_GRACE_SECONDS = 40 * 60

_grace_lock = threading.Lock()
_grace_until: float | None = None


def start_wake_grace() -> None:
    """Hold the machine awake for a while after it wakes on its own."""
    global _grace_until
    held, problem = sysmon.keep_awake(True)
    if not held:
        log.warning("could not hold the machine awake after waking: %s", problem)
        return
    with _grace_lock:
        _grace_until = time.time() + WAKE_GRACE_SECONDS


def cancel_wake_grace() -> None:
    """Stop the countdown, leaving whatever the user asked for in place."""
    global _grace_until
    with _grace_lock:
        _grace_until = None


def expire_wake_grace() -> bool:
    """Release the hold if its time is up. True if it was released now."""
    global _grace_until
    with _grace_lock:
        if _grace_until is None or time.time() < _grace_until:
            return False
        _grace_until = None
    sysmon.keep_awake(False)
    return True


# --------------------------------------------------------------------------
# The sleep cycle: asleep nearly always, awake often enough to hear you
# --------------------------------------------------------------------------

# Wake-on-LAN needs a second machine at home to send the packet. This needs
# nothing: the machine sets its own alarm before sleeping, gets up, looks for
# a message, and lies back down if there is none. The cost is latency - you
# wait at most one interval - and a minute of power per interval.

CYCLE_MIN_MINUTES = 5
CYCLE_MAX_MINUTES = 12 * 60
CYCLE_DEFAULT_MINUTES = 30
CYCLE_SETTLE_SECONDS = 120   # how long each quiet tick stays up before sleeping

_cycle_lock = threading.Lock()
_cycle_minutes: int | None = None
_cycle_resleep_at: float | None = None

# Set when Windows keeps the schedule, so the cycle stops arming its own.
scheduled_wake_minutes: int | None = None


def cycle_state() -> int | None:
    """The interval in minutes, or None when the cycle is off."""
    with _cycle_lock:
        return _cycle_minutes


def stop_cycle() -> bool:
    """Stop waking on a timer. True if it was running."""
    global _cycle_minutes, _cycle_resleep_at
    with _cycle_lock:
        was_running = _cycle_minutes is not None
        _cycle_minutes = None
        _cycle_resleep_at = None
    sysmon.cancel_wake_timer()
    return was_running


def note_activity() -> None:
    """You spoke, so this tick is not a quiet one - stay up and deal with it."""
    global _cycle_resleep_at
    with _cycle_lock:
        was_settling = _cycle_resleep_at is not None
        _cycle_resleep_at = None
    if was_settling:
        start_wake_grace()


def woke_on_our_alarm(gap: float) -> bool:
    """Did an alarm get us up, or did somebody wake the machine?

    A sleep far shorter than the interval was not our alarm - most likely a
    person is standing at the machine, and sliding it back to sleep two
    minutes later with no explanation would be rude.
    """
    minutes = cycle_state()
    if minutes is None:
        return False
    return gap >= minutes * 60 * 0.6


def begin_cycle_tick() -> None:
    """The machine just got up on its own alarm. Wait a little for a message."""
    global _cycle_resleep_at
    sysmon.keep_awake(True)
    with _cycle_lock:
        _cycle_resleep_at = time.time() + CYCLE_SETTLE_SECONDS


def anything_running() -> bool:
    with workers_lock:
        current = list(workers.values())
    return any(w.current is not None or not w.queue.empty() for w in current)


def cycle_due() -> bool:
    """Is this tick over with nothing to show for it? Work postpones sleep."""
    global _cycle_resleep_at
    with _cycle_lock:
        if _cycle_minutes is None or _cycle_resleep_at is None:
            return False
        if time.time() < _cycle_resleep_at:
            return False
    if anything_running():
        with _cycle_lock:
            _cycle_resleep_at = time.time() + CYCLE_SETTLE_SECONDS
        return False
    with _cycle_lock:
        _cycle_resleep_at = None
    return True


def cycle_sleep() -> tuple[bool, str]:
    """Set the next alarm, then drop the machine back to sleep."""
    minutes = cycle_state()
    if minutes is None:
        return False, "The wake cycle is not running."

    if scheduled_wake_minutes is None:
        armed, message = sysmon.arm_wake_timer(minutes * 60)
        if not armed:
            # Sleeping now would mean sleeping with no way back, so do not.
            stop_cycle()
            return False, (
                f"{message}\nStaying awake instead - sleeping with no alarm set "
                "would leave the machine unreachable."
            )
    else:
        # Windows holds the alarm; this process setting another would only add
        # a second wake between the scheduled ones.
        message = f"Windows will wake it again within {minutes} minutes."

    cancel_wake_grace()
    sysmon.keep_awake(False)
    slept, sleep_message = sysmon.sleep_now()
    if not slept:
        stop_cycle()
        return False, sleep_message
    return True, message


def chosen_interval(chat_id: str) -> int:
    """The interval this chat picked last, or a sensible first guess."""
    try:
        minutes = int(state.get(chat_id).get("cycle_minutes", CYCLE_DEFAULT_MINUTES))
    except (TypeError, ValueError):
        return CYCLE_DEFAULT_MINUTES
    return minutes if CYCLE_MIN_MINUTES <= minutes <= CYCLE_MAX_MINUTES else CYCLE_DEFAULT_MINUTES


def cycle_usage(chat_id: str) -> str:
    return (
        "Usage:\n"
        "/cycle 30      sleep now, wake every 30 minutes to check for messages\n"
        f"/cycle on      the same, with the {chosen_interval(chat_id)} minutes you "
        "picked last\n"
        "/cycle off     stop, and stay awake\n\n"
        f"The interval can be {CYCLE_MIN_MINUTES} to {CYCLE_MAX_MINUTES} minutes. "
        "You wait at most one interval for an answer, and the machine is only up "
        f"about {CYCLE_SETTLE_SECONDS // 60} minutes of each one."
    )


def do_cycle(chat_id: str, arg: str) -> None:
    global _cycle_minutes
    choice = arg.strip().lower()

    if choice in ("off", "stop", "0"):
        send_message(
            chat_id,
            "Wake cycle off. The machine stays up now and sleeps on its normal "
            "idle timer."
            if stop_cycle()
            else "The wake cycle was not running.",
        )
        return

    if not choice:
        minutes = cycle_state()
        send_message(
            chat_id,
            f"Waking every {minutes} minutes to check for messages.\n"
            "Send /cycle off to stop."
            if minutes is not None
            else cycle_usage(chat_id),
        )
        return

    # "on" repeats whatever you chose last, so the interval is picked once.
    if choice in ("on", "start"):
        minutes = chosen_interval(chat_id)
    elif choice.isdigit():
        minutes = int(choice)
    else:
        send_message(chat_id, cycle_usage(chat_id))
        return
    if not CYCLE_MIN_MINUTES <= minutes <= CYCLE_MAX_MINUTES:
        send_message(
            chat_id,
            f"Pick between {CYCLE_MIN_MINUTES} and {CYCLE_MAX_MINUTES} minutes.\n"
            "Shorter than that and the machine spends more time waking than asleep.",
        )
        return

    if anything_running():
        send_message(chat_id, "Something is still running. Let it finish, or /stop it first.")
        return

    if sysmon.wake_timers_allowed() is False:
        send_message(chat_id, sysmon.WAKE_TIMERS_FIX)
        return

    with _cycle_lock:
        _cycle_minutes = minutes
    # Remembered so the next time is just /cycle on.
    state.update(chat_id, cycle_minutes=minutes)

    # Said before sleeping, not after - once the machine suspends, nothing
    # else gets sent.
    send_message(
        chat_id,
        f"Going to sleep. I will wake every {minutes} minutes, look for a message "
        "from you, and go back to sleep if there is none.\n"
        f"Send me anything and you will have an answer within {minutes} minutes.\n"
        "Send /cycle off when you want it to stay up.",
    )
    okay, problem = cycle_sleep()
    if not okay:
        send_message(chat_id, problem)


SCHEDULE_USAGE = (
    "Usage:\n"
    "/schedule 60     have Windows wake this machine every 60 minutes, for good\n"
    "/schedule off    stop that (asks you to confirm - it strands the machine)\n\n"
    "Unlike /cycle, this survives a restart, a crash, and a sleep nobody armed - "
    "so it still works when you forgot to send anything before you left.\n"
    f"The interval can be {CYCLE_MIN_MINUTES} to {CYCLE_MAX_MINUTES} minutes."
)


def adopt_schedule() -> int | None:
    """Follow whatever standing schedule Windows already holds.

    Called at startup too, so a machine that reboots comes back into the same
    arrangement without anybody asking it to.
    """
    global scheduled_wake_minutes, _cycle_minutes
    minutes = sysmon.wake_schedule_minutes()
    scheduled_wake_minutes = minutes
    if minutes is not None:
        with _cycle_lock:
            _cycle_minutes = minutes
    return minutes


def waking_hours() -> tuple[int | None, int | None]:
    """When the machine may be woken: the hours the quiet window leaves over.

    Returned as the start and the length in minutes, which is the shape a
    daily scheduled task wants. Both None when there are no quiet hours.
    """
    window = quiet_hours()
    if window is None:
        return None, None
    quiet_start, quiet_end = window
    return quiet_end, (quiet_start - quiet_end) % (24 * 60)


WAKEUP_USAGE = (
    "Usage:\n"
    "/wakeup 14:30    wake the machine at half past two\n"
    "/wakeup 45       wake it in 45 minutes\n"
    "/wakeup off      forget the alarm\n\n"
    "A sleeping machine cannot hear you, so the alarm has to be set while it is "
    "awake - which includes the couple of minutes it is up on each /schedule "
    "check. Send this any time: it is picked up on the next one, and the alarm "
    "is set from that moment."
)


def minutes_until(text: str) -> int | None:
    """Minutes from now to what was asked for: a clock time, or a count."""
    if ":" in text or "." in text:
        target = parse_clock(text)
        if target is None:
            return None
        now = time.localtime()
        # The same time tomorrow if today's has already gone by.
        return (target - (now.tm_hour * 60 + now.tm_min)) % (24 * 60) or 24 * 60
    if text.isdigit():
        return int(text)
    return None


def do_ready(chat_id: str) -> None:
    """One tap that means: be usable, and tell me when you are.

    Tapped while the machine is up, this answers at once. Tapped while it is
    asleep, the message waits in Telegram and is read at the next wake - so
    the same handler covers both, and the reply lands exactly when the machine
    is ready to be used rather than when the tap was made.
    """
    cancel_wake_grace()
    start_wake_grace()
    minutes = WAKE_GRACE_SECONDS // 60
    send_message(
        chat_id,
        f"Up and yours for the next {minutes} minutes.\n"
        "Send whatever you need - it runs straight away, no waiting for the next "
        "check.\n\n"
        "/awake on to keep it up for the rest of the day, /sleep now to send it "
        "back down early.",
    )


def do_wakeup(chat_id: str, arg: str) -> None:
    choice = arg.strip().lower()

    if not choice:
        send_message(
            chat_id,
            "When should the machine wake up?\n\n" + WAKEUP_USAGE,
            buttons=wake_buttons(),
        )
        return

    if choice in ("off", "cancel", "stop"):
        state.update(MACHINE_KEY, alarm_at=None)
        send_message(chat_id, sysmon.cancel_wake_at()[1])
        return

    # Reading this message at all means the machine is already up, so there is
    # nothing here to wake - a natural thing to type, and worth answering
    # rather than filing under "not a time".
    if choice in ("now", "wake", "up"):
        send_message(
            chat_id,
            "The machine is already awake - that is how I am reading this.\n"
            "/wakeup is for a wake later on: /wakeup 45, or /wakeup 14:30.\n"
            "To keep it up from now, send /awake on.",
        )
        return

    minutes = minutes_until(choice)
    if minutes is None or minutes < 1:
        send_message(chat_id, WAKEUP_USAGE)
        return
    if minutes > 7 * 24 * 60:
        send_message(chat_id, "That is more than a week out. Pick something nearer.")
        return

    okay, message = sysmon.schedule_wake_at(minutes)
    if not okay:
        send_message(chat_id, message)
        return
    # An alarm you set is the one wake worth interrupting you for: it is the
    # moment you were waiting to do something with the machine.
    state.update(MACHINE_KEY, alarm_at=time.time() + minutes * 60)
    send_message(
        chat_id,
        f"{message}\nThat is {sysmon.human_duration(minutes * 60)} from now.\n"
        "I will tell you the moment it is up.\nSend /wakeup off to call it off.",
    )


def do_schedule(chat_id: str, arg: str) -> None:
    global scheduled_wake_minutes
    choice = arg.strip().lower()

    if choice in ("", "status"):
        minutes = sysmon.wake_schedule_minutes()
        if minutes is None:
            send_message(chat_id, SCHEDULE_USAGE)
            return
        when = sysmon.next_wake_time()
        send_message(
            chat_id,
            f"Windows wakes this machine every {minutes} minutes.\n"
            + (f"Next wake: {when}. Anything you send before then is answered "
               "at that point.\n" if when else "")
            + "Send /schedule off to stop.",
        )
        return

    if choice in ("off", "stop", "0", "off confirm", "confirm"):
        # Turning this off from away is the one change that cannot be undone
        # from away: with nothing left to wake the machine, no message will
        # ever be read again until somebody is standing at it.
        if "confirm" not in choice:
            send_message(
                chat_id,
                "This is the only thing that wakes the machine while it sleeps.\n"
                "Turn it off and nothing you send will be read until you are back "
                "at the machine yourself - not even /schedule to switch it on "
                "again.\n\n"
                "Send /schedule off confirm if that is what you want.",
            )
            return
        okay, message = sysmon.remove_wake_schedule()
        if okay:
            scheduled_wake_minutes = None
            stop_cycle()
        send_message(chat_id, message)
        return

    if not choice.isdigit():
        send_message(chat_id, SCHEDULE_USAGE)
        return

    minutes = int(choice)
    if not CYCLE_MIN_MINUTES <= minutes <= CYCLE_MAX_MINUTES:
        send_message(
            chat_id,
            f"Pick between {CYCLE_MIN_MINUTES} and {CYCLE_MAX_MINUTES} minutes.",
        )
        return

    okay, message = sysmon.install_wake_schedule(minutes, *waking_hours())
    if not okay:
        send_message(chat_id, message)
        return

    adopt_schedule()
    upcoming = sysmon.next_wake_time()
    window = quiet_hours()
    quiet_note = (
        f"\nThose asleep hours are the quiet hours you set ({clock(window[0])} to "
        f"{clock(window[1])}).\n" if window else "\n"
    )
    send_message(
        chat_id,
        message + "\n" + quiet_note + "\n"
        "You do not have to tell me anything before you leave any more: when the "
        "machine sleeps, it comes back up on its own, looks for a message, and "
        f"goes back to sleep if there is none.\nAsk for anything and you will "
        f"have an answer within {minutes} minutes."
        + (f"\nNext wake: {upcoming}." if upcoming else ""),
    )


def describe_watch(watch: dict) -> str:
    kind, arg = watch.get("kind"), watch.get("arg")
    return {
        "disk": f"disk free drops below {arg}GB",
        "cpu": f"CPU stays above {arg}%",
        "process": f"{arg} stops running",
        "file": f"{arg} appears or changes",
    }.get(kind, f"{kind} {arg}")


def evaluate_watch(watch: dict, work_dir: str) -> tuple[bool | None, str]:
    """Is this watch tripped right now? None means we could not tell."""
    kind, arg = watch.get("kind"), watch.get("arg")

    if kind == "disk":
        free = sysmon.disk_free_bytes(work_dir)
        if free is None:
            return None, ""
        limit = float(arg) * 1024 ** 3
        return free < limit, f"Only {sysmon.human_bytes(free)} of disk left."

    if kind == "cpu":
        load = sysmon.cpu_percent()
        if load is None:
            return None, ""
        return load > float(arg), f"CPU has been at {load:.0f}%."

    if kind == "process":
        running = sysmon.process_running(str(arg))
        if running is None:
            return None, ""
        return not running, f"{arg} is no longer running."

    if kind == "file":
        path = Path(str(arg))
        if not path.exists():
            return False, ""
        stamp = str(path.stat().st_mtime)
        changed = watch.get("seen") not in (None, stamp)
        watch["seen"] = stamp
        if watch.get("seen_once") is None:
            watch["seen_once"] = True
            return False, ""
        return changed, f"{path.name} changed."

    return None, ""


def check_watches() -> None:
    for chat_id in list(ALLOWED_CHAT_IDS):
        entry = state.get(chat_id)
        watches = entry.get("watches") or []
        if not watches:
            continue
        work_dir = entry.get("work_dir") or DEFAULT_WORK_DIR
        changed = False
        for watch in watches:
            try:
                tripped, detail = evaluate_watch(watch, work_dir)
            except (OSError, ValueError, TypeError) as exc:
                log.warning("watch %s failed: %s", watch.get("id"), exc)
                continue
            if tripped is None:
                continue
            # Fire on the edge only, so a condition that stays true does not
            # send the same message every half minute.
            if tripped and not watch.get("tripped"):
                watch["tripped"] = True
                changed = True
                send_message(chat_id, f"Heads up: {detail}\n({describe_watch(watch)})")
            elif not tripped and watch.get("tripped"):
                watch["tripped"] = False
                changed = True
        if changed:
            state.update(chat_id, watches=watches)


# --------------------------------------------------------------------------
# Quiet hours
# --------------------------------------------------------------------------

# Windows wakes itself at night for its own maintenance, and the wake notice
# answered every one of those by holding the machine up for forty minutes and
# saying so - at three in the morning, to a phone on a bedside table.

# Machine-wide settings live under a key no chat id can collide with.
MACHINE_KEY = "_machine"


def quiet_hours() -> tuple[int, int] | None:
    """Start and end of the quiet window in minutes past midnight."""
    value = state.get(MACHINE_KEY).get("quiet")
    if not isinstance(value, list) or len(value) != 2:
        return None
    try:
        start, end = int(value[0]), int(value[1])
    except (TypeError, ValueError):
        return None
    if not (0 <= start < 24 * 60 and 0 <= end < 24 * 60) or start == end:
        return None
    return start, end


def in_quiet_hours(now: float | None = None) -> bool:
    window = quiet_hours()
    if window is None:
        return False
    start, end = window
    stamp = time.localtime(now if now is not None else time.time())
    minute = stamp.tm_hour * 60 + stamp.tm_min
    if start < end:
        return start <= minute < end
    # A window that runs past midnight, which is the usual case.
    return minute >= start or minute < end


def clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def parse_clock(text: str) -> int | None:
    match = re.fullmatch(r"(\d{1,2})[:.]?(\d{2})?", text.strip())
    if not match:
        return None
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    if hour > 23 or minute > 59:
        return None
    return hour * 60 + minute


QUIET_USAGE = (
    "Usage:\n"
    "/quiet 23:00 07:00    stay quiet between those hours\n"
    "/quiet off            no quiet hours\n\n"
    "During quiet hours I do not announce a wake and do not hold the machine "
    "awake for it - Windows wakes itself at night for updates, and that is "
    "nobody's business at three in the morning.\n"
    "Anything you send still works at any hour."
)


def reschedule_for_quiet() -> str:
    """Move the standing wake schedule to match the quiet hours just set."""
    minutes = sysmon.wake_schedule_minutes()
    if minutes is None:
        return "There is no wake schedule to move. /schedule 60 sets one up."
    okay, message = sysmon.install_wake_schedule(minutes, *waking_hours())
    if not okay:
        return "The wake schedule could not be moved:\n" + message
    return message


def do_quiet(chat_id: str, arg: str) -> None:
    words = arg.replace("-", " ").replace("to", " ").split()

    if not words:
        window = quiet_hours()
        send_message(
            chat_id,
            f"Quiet between {clock(window[0])} and {clock(window[1])}.\n"
            "Send /quiet off to stop."
            if window
            else "No quiet hours - I answer a night-time wake like any other.\n\n"
            + QUIET_USAGE,
        )
        return

    if words[0].lower() in ("off", "stop", "none"):
        state.update(MACHINE_KEY, quiet=None)
        send_message(chat_id, "Quiet hours off.\n\n" + reschedule_for_quiet())
        return

    if len(words) != 2:
        send_message(chat_id, QUIET_USAGE)
        return

    start, end = parse_clock(words[0]), parse_clock(words[1])
    if start is None or end is None or start == end:
        send_message(chat_id, QUIET_USAGE)
        return

    state.update(MACHINE_KEY, quiet=[start, end])
    reply = (
        f"Quiet between {clock(start)} and {clock(end)}.\n"
        "A wake in that window passes without a word, and I will not hold the "
        "machine up for it.\nSend me anything at any hour and it still runs."
    )
    send_message(chat_id, reply + "\n\n" + reschedule_for_quiet())


ALARM_SLACK_SECONDS = 180


def alarm_came_due() -> bool:
    """Was this wake the one-off alarm? Clears it either way once it is past.

    Windows wakes a minute or so either side of the time it was given, so the
    comparison is deliberately loose.
    """
    when = state.get(MACHINE_KEY).get("alarm_at")
    if not isinstance(when, (int, float)):
        return False
    if time.time() < when - ALARM_SLACK_SECONDS:
        return False
    state.update(MACHINE_KEY, alarm_at=None)
    return True


# --------------------------------------------------------------------------
# Noticing that a newer version exists
# --------------------------------------------------------------------------

# A command built but not pulled answers exactly like a command that was never
# built, and the person on the other end has no way to tell the difference.
# So the bot goes and looks, rather than waiting to be asked.

UPDATE_CHECK_SECONDS = 6 * 3600
_last_update_check = 0.0


def updates_waiting() -> tuple[str, str] | None:
    """(remote head, one line per commit) when the branch is ahead of us."""
    code, _ = git("fetch", "--quiet", timeout=90)
    if code != 0:
        return None
    code, head = git("rev-parse", "@{u}")
    if code != 0 or not head.strip():
        return None
    code, listing = git("log", "--oneline", "HEAD..@{u}")
    if code != 0 or not listing.strip():
        return None
    return head.split()[0], listing.strip()


def check_for_updates(force: bool = False) -> None:
    """Say once, quietly, that there is something newer to pull."""
    global _last_update_check
    if not force and time.time() - _last_update_check < UPDATE_CHECK_SECONDS:
        return
    _last_update_check = time.time()

    if in_quiet_hours():
        return

    found = updates_waiting()
    if found is None:
        return
    head, listing = found

    # Once per version, not once per check.
    if state.get(MACHINE_KEY).get("update_told") == head:
        return
    state.update(MACHINE_KEY, update_told=head)

    lines = listing.splitlines()
    announce(
        f"There is a newer version of me - {len(lines)} commit(s) waiting:\n"
        + "\n".join(lines[:8])[:800]
        + "\n\nSend /update when you want it."
    )


def watch_tick(gap: float) -> None:
    """One round of the background loop, given how long since the last one."""
    # The clock jumping far further than we slept means the machine was
    # suspended in between - which is the only way to notice a wake, since
    # the process itself is never restarted by one.
    if gap > WAKE_GAP and alarm_came_due():
        # You asked for this one. It gets said out loud even mid-cycle and
        # even at night, and the machine is held up so you can use it.
        start_wake_grace()
        announce(
            f"Up, as you asked.\nHolding it awake for {WAKE_GRACE_SECONDS // 60} "
            "minutes - connect or send me something.\n"
            "Send /awake on to keep it up for longer."
        )
    elif gap > WAKE_GAP and woke_on_our_alarm(gap):
        # An alarm we set ourselves. Say nothing - the whole point is that
        # most of these ticks are nobody's business.
        begin_cycle_tick()
    elif gap > WAKE_GAP and in_quiet_hours():
        # Windows woke itself for its own reasons. Let it settle back down
        # rather than holding it up and saying so in the middle of the night.
        log.info("woke during quiet hours after %s; leaving it alone",
                 sysmon.human_duration(gap))
    elif gap > WAKE_GAP:
        start_wake_grace()
        minutes = WAKE_GRACE_SECONDS // 60
        announce(
            f"The machine just woke up (asleep for {sysmon.human_duration(gap)}).\n"
            f"I am holding it awake for {minutes} minutes so you have time to "
            "reply.\nSend /awake on if you want it up for the rest of the day."
        )

    if expire_wake_grace():
        minutes = cycle_state()
        if minutes is None:
            announce(
                f"That was the {WAKE_GRACE_SECONDS // 60} minutes - letting it "
                "sleep again.\nWake it and send /awake on if you still need it."
            )
        else:
            # Releasing the hold with a cycle running would drop the machine onto
            # its idle timer with no alarm set - asleep for good.
            announce(
                f"That was the {WAKE_GRACE_SECONDS // 60} minutes - back to sleep. "
                f"I will be up again within {minutes} minutes."
            )
            back_to_sleep()

    if cycle_due():
        back_to_sleep()

    try:
        check_watches()
    except Exception:
        log.exception("watch check failed")

    try:
        check_for_updates()
    except Exception:
        log.exception("update check failed")


def announce(message: str) -> None:
    """Say something to everyone allowed to command this bot."""
    for chat_id in ALLOWED_CHAT_IDS:
        send_message(chat_id, message)


def back_to_sleep() -> None:
    """Sleep until the next alarm, telling you if that turned out impossible."""
    okay, problem = cycle_sleep()
    if not okay:
        announce(problem)


def watcher_loop() -> None:
    last = time.time()
    while True:
        time.sleep(WATCH_INTERVAL)
        now = time.time()
        watch_tick(now - last)
        last = now


WATCH_USAGE = (
    "Usage:\n"
    "/watch disk 20        tell me when free space drops below 20GB\n"
    "/watch cpu 90         tell me when the CPU is pegged\n"
    "/watch process chrome tell me when chrome stops running\n"
    "/watch file C:\\path\\out.zip   tell me when that file appears or changes\n\n"
    "/watches to list them, /unwatch <number> to remove one."
)


def do_watch(chat_id: str, arg: str) -> None:
    parts = arg.split(maxsplit=1)
    if len(parts) < 2:
        send_message(chat_id, WATCH_USAGE)
        return
    kind, value = parts[0].lower(), parts[1].strip()

    if kind not in ("disk", "cpu", "process", "file"):
        send_message(chat_id, WATCH_USAGE)
        return
    if kind in ("disk", "cpu"):
        try:
            float(value)
        except ValueError:
            send_message(chat_id, f"/watch {kind} needs a number.\n\n{WATCH_USAGE}")
            return

    entry = state.get(chat_id)
    watches = entry.get("watches") or []
    watch = {"id": max((w.get("id", 0) for w in watches), default=0) + 1,
             "kind": kind, "arg": value, "tripped": False}
    watches.append(watch)
    state.update(chat_id, watches=watches)
    send_message(chat_id, f"Watching: {describe_watch(watch)}\n(number {watch['id']})")


def do_watches(chat_id: str) -> None:
    watches = state.get(chat_id).get("watches") or []
    if not watches:
        send_message(chat_id, "Nothing is being watched.\n\n" + WATCH_USAGE)
        return
    lines = [
        f"{w['id']}. {describe_watch(w)}" + ("  [tripped]" if w.get("tripped") else "")
        for w in watches
    ]
    send_message(chat_id, "\n".join(lines) + "\n\n/unwatch <number> to remove one.")


def do_unwatch(chat_id: str, arg: str) -> None:
    watches = state.get(chat_id).get("watches") or []
    if arg.strip().lower() == "all":
        state.update(chat_id, watches=[])
        send_message(chat_id, "Stopped watching everything.")
        return
    try:
        wanted = int(arg.strip())
    except ValueError:
        send_message(chat_id, "Usage: /unwatch <number>  (or /unwatch all)")
        return
    remaining = [w for w in watches if w.get("id") != wanted]
    if len(remaining) == len(watches):
        send_message(chat_id, f"There is no watch number {wanted}.")
        return
    state.update(chat_id, watches=remaining)
    send_message(chat_id, f"Stopped watching number {wanted}.")


# --------------------------------------------------------------------------
# Main loop
# --------------------------------------------------------------------------


# Two copies of the bot both long-poll Telegram, each stealing updates from
# the other, and the older one answers as if the newer were never started.
# That failure is silent from the chat, so it is worth refusing outright.
LOCK_PATH = Path(env("LOCK_FILE") or STATE_FILE.with_suffix(".lock"))


def read_lock() -> int | None:
    """The pid recorded in the lock file, if it holds a usable one."""
    try:
        return int(LOCK_PATH.read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return None


def claim_lock() -> None:
    """Refuse to start while another copy of this bot is running.

    Anything that goes wrong in here is logged and ignored: a lock that
    cannot be read or written must never be the reason the bot will not run.
    """
    try:
        holder = read_lock()
        if holder is not None and holder != os.getpid() and sysmon.pid_alive(holder):
            kill = (
                f"Stop-Process -Id {holder} -Force" if IS_WINDOWS
                else f"kill {holder}"
            )
            log.error(
                "Another copy of this bot is already running as pid %s, and two "
                "copies fight over every message. This one is stopping.\n"
                "If that one is the old code, end it and start again:  %s",
                holder,
                kill,
            )
            sys.exit(1)
        if holder is not None:
            log.info("Taking over a stale lock from pid %s", holder)
        LOCK_PATH.write_text(f"{os.getpid()}\n", encoding="utf-8")
        atexit.register(release_lock)
    except SystemExit:
        raise
    except Exception:
        log.warning("Could not use the lock file at %s", LOCK_PATH, exc_info=True)


def release_lock() -> None:
    """Drop our own lock. Never touch one another process has taken."""
    try:
        if read_lock() == os.getpid():
            LOCK_PATH.unlink()
    except OSError:
        pass


def preflight() -> None:
    problems = []
    if not BOT_TOKEN:
        problems.append("TELEGRAM_BOT_TOKEN is not set.")
    if not ALLOWED_CHAT_IDS:
        problems.append(
            "ALLOWED_CHAT_IDS is empty - refusing to start, since that would let "
            "anyone who finds the bot run commands on this machine. Put a placeholder "
            "id in .env, send the bot /id from your own Telegram account, then put "
            "the id it reports into .env and restart."
        )
    if not Path(DEFAULT_WORK_DIR).is_dir():
        problems.append(f"WORK_DIR does not exist: {DEFAULT_WORK_DIR}")
    if problems:
        for problem in problems:
            log.error("%s", problem)
        sys.exit(1)


def main() -> None:
    preflight()
    claim_lock()

    me = api_call("getMe", {})
    if not isinstance(me, dict):
        log.error("Could not reach Telegram. Check TELEGRAM_BOT_TOKEN and connectivity.")
        sys.exit(1)
    log.info("Connected as @%s", me.get("username"))
    log.info("Authorized chats: %s", ", ".join(sorted(ALLOWED_CHAT_IDS)))
    log.info("Work dir: %s | permission mode: %s", DEFAULT_WORK_DIR, PERMISSION_MODE)
    log.info("Claude CLI: %s", CLAUDE_BIN)
    # Logged every start, so a log from a stale clone identifies itself.
    log.info("Running from: %s (%s)", BOT_FILE, running_commit())
    if not Path(CLAUDE_BIN).is_file():
        locate = "Get-Command claude" if IS_WINDOWS else "which claude"
        log.warning(
            "'%s' was not found on PATH. Tasks will fail until you set CLAUDE_BIN "
            "in .env to the full path from `%s`.",
            CLAUDE_BIN,
            locate,
        )

    # Published every start, so the menu can never be older than the code.
    refresh_menus()

    standing = adopt_schedule()
    if standing is not None:
        log.info("Windows wakes this machine every %s minutes", standing)

    threading.Thread(target=watcher_loop, daemon=True).start()

    offset = None
    backoff = 1
    while True:
        params: dict = {
            "timeout": POLL_TIMEOUT,
            "allowed_updates": ["message", "callback_query"],
        }
        if offset is not None:
            params["offset"] = offset
        updates = api_call("getUpdates", params, timeout=POLL_TIMEOUT + 15)
        if not isinstance(updates, list):
            time.sleep(backoff)
            backoff = min(backoff * 2, 60)
            continue
        backoff = 1
        for update in updates:
            offset = update["update_id"] + 1
            message = update.get("message")
            if message:
                try:
                    handle_message(message)
                except Exception:
                    log.exception("failed to handle message")
            press = update.get("callback_query")
            if press:
                try:
                    handle_button(press)
                except Exception:
                    log.exception("failed to handle a button press")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log.info("Shutting down.")
