#!/usr/bin/env python3
"""
The command catalogue, shared by the bot and the setup wizard.

Kept in its own module so the / menu Telegram shows and the commands the bot
actually answers can never drift apart: both sides read this list.
"""

from __future__ import annotations

# Order matters - this is the order Telegram shows them in.
CATALOGUE: tuple[tuple[str, str], ...] = (
    ("screenshot", "Every monitor in one picture"),
    ("screens", "What monitors this machine has"),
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
    ("schedule", "Have Windows wake this machine on a schedule"),
    ("wakers", "What can wake this machine, and what woke it last"),
    ("ready", "Be up and usable now, and say so"),
    ("wakeup", "Wake the machine at a time you pick"),
    ("quiet", "Hours to keep quiet and not hold the machine awake"),
    ("shots", "Screenshot after every task, on or off"),
    ("watch", "Tell me when something happens"),
    ("watches", "What is being watched"),
    ("unwatch", "Stop watching something"),
    ("clip", "Read the clipboard, or set it"),
    ("ls", "What is in a folder"),
    ("get", "Send me a file from the machine"),
    ("find", "Search for a file by name"),
    ("recent", "The files that changed most recently"),
    ("zip", "Bundle a folder and send it here"),
    ("status", "What is running right now"),
    ("queue", "How many tasks are waiting"),
    ("stop", "Cancel the running task"),
    ("new", "Start a fresh conversation"),
    ("pwd", "Show the working directory"),
    ("cd", "Change the working directory"),
    ("id", "Show this chat's id"),
    ("version", "Which copy of the code is running"),
    ("menu", "Choose which commands appear in this menu"),
    ("update", "Pull the newest code and restart"),
    ("restart", "Restart the bot"),
    ("help", "List the commands"),
)

NAMES: tuple[str, ...] = tuple(name for name, _ in CATALOGUE)

DESCRIPTIONS: dict[str, str] = dict(CATALOGUE)

# Telegram shows at most a hundred, but a menu you have to scroll is a menu
# nobody reads. This is what a new chat gets before it picks its own.
DEFAULT_MENU: tuple[str, ...] = (
    "screenshot", "sys", "open", "apps", "cycle", "schedule", "shots",
    "awake", "sleep", "ready", "wakeup", "wakers", "quiet", "watch", "get", "status",
    "find", "recent", "zip", "stop", "new",
    "menu", "update", "help",
)


def payload(names: tuple[str, ...] | list[str]) -> list[dict[str, str]]:
    """The commands array Telegram's setMyCommands wants, in catalogue order."""
    wanted = set(names)
    return [
        {"command": name, "description": text}
        for name, text in CATALOGUE
        if name in wanted
    ]
