' Windows autostart helper: launches the bot with no console window.
'
' Setup:
'   1. Edit the path below to match where you cloned this repo.
'   2. Press Win+R, type   shell:startup   and press Enter.
'   3. Put a shortcut to this .vbs file in the folder that opens.
'   4. It now starts every time you log in.
'
' To have it run even before anyone logs in, use Task Scheduler instead:
'   Create Task -> "Run whether user is logged on or not"
'   Trigger: At startup
'   Action: Start a program -> pythonw.exe
'           Arguments: C:\Users\YOURNAME\claude_automation\telegram_claude_bot.py
'
' Also set Settings -> System -> Power & battery -> Sleep = Never,
' otherwise the machine will not be awake to receive your messages.

Set shell = CreateObject("WScript.Shell")
shell.Run "pythonw ""C:\Users\YOURNAME\claude_automation\telegram_claude_bot.py""", 0, False
