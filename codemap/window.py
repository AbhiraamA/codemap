"""Opens codemap in its own terminal window."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

from .ui import say, warn


def me():
    """How the person starts this program, for the hints it prints."""
    name = os.path.basename(sys.argv[0])
    if name in ("codemap", "codemap.exe", "codemap-script.py"):
        return "codemap"
    if name in ("__main__.py", "-c"):
        return "python -m codemap"
    return "python " + (sys.argv[0] if " " not in sys.argv[0] else '"%s"' % sys.argv[0])


def relaunch(python):
    """The command that starts this same copy of codemap again, with the given Python."""
    home = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # the folder, or the .pyz, we live in
    return [python, "-c", "import sys; sys.path.insert(0, %r); from codemap.cli import run; run()" % home]


def has_screen():
    """Can a window open where this is running? Not over SSH or in a cloud workspace."""
    if os.name == "nt" or os.environ.get("WSL_DISTRO_NAME"):
        return True
    if sys.platform == "darwin":
        return not os.environ.get("SSH_CONNECTION")
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def launch_script(words, hold):
    """A small script that carries on exactly where this terminal is: same folder, same settings."""
    import shlex

    fd, path = tempfile.mkstemp(prefix="codemap-window-", suffix=".command")
    skip = re.compile(
        r"^(TERM|TERM_.*|COLORTERM|COLUMNS|LINES|SHLVL|PWD|OLDPWD|_|TMUX.*|STY|VSCODE_.*|WINDOWID|ITERM.*|KITTY.*|BASH_FUNC.*)$"
    )
    with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as fh:
        fh.write("#!/bin/sh\nrm -f -- %s\n" % shlex.quote(path))  # it may hold private settings, so it goes first
        for k, v in os.environ.items():
            if re.match(r"^[A-Za-z_]\w*$", k) and not skip.match(k):
                fh.write("export %s=%s\n" % (k, shlex.quote(v)))
        fh.write("export CODEMAP_WINDOW=1\n")
        fh.write('[ "$TERM" = xterm ] && export TERM=xterm-256color\n')  # it can show them, it just doesn't say so
        fh.write("printf '\\033[8;46;132t'\nsleep 0.2\n")  # ask for a roomy window
        fh.write("cd %s\n%s\n" % (shlex.quote(os.getcwd()), " ".join(map(shlex.quote, words))))
        if hold:
            fh.write("printf '\\n  Press Enter to close this window. '\nread -r _\n")
    os.chmod(path, 0o700)
    return path


def open_window(args, hold):
    """Runs codemap again in a new terminal window. True if one opened."""
    exe = shutil.which("codemap") if me() == "codemap" else None
    words = ([exe] if exe else relaunch(sys.executable)) + args
    if os.name == "nt":
        line = subprocess.list2cmdline(words)
        os.environ["CODEMAP_WINDOW"] = "1"
        subprocess.Popen('cmd /s /c "%s%s"' % (line, " & pause" if hold else ""), creationflags=0x10)  # its own console
        return True
    script, title = launch_script(words, hold), "codemap"
    ways = []
    if os.environ.get("WSL_DISTRO_NAME"):
        ways.append(["cmd.exe", "/c", "start", "wsl.exe", "-d", os.environ["WSL_DISTRO_NAME"], "--", "sh", script])
    elif sys.platform == "darwin" and has_screen():
        mine = {"iTerm.app": "iTerm", "WarpTerminal": "Warp", "ghostty": "Ghostty"}.get(
            os.environ.get("TERM_PROGRAM", "")
        )
        ways += [["open", "-a", mine, script]] if mine else []
        ways.append(["open", "-a", "Terminal", script])
    elif has_screen():
        chosen = os.environ.get("TERMINAL")
        ways += [[chosen, "-e", script]] if chosen else []
        ways += [
            ["ghostty", "-e", script],
            ["kitty", "--title", title, script],
            ["wezterm", "start", "--", script],
            ["alacritty", "-e", script],
            ["foot", script],
            ["gnome-terminal", "--", script],
            ["kgx", "--", script],
            ["konsole", "-e", script],
            ["xfce4-terminal", "-x", script],
            ["tilix", "-e", script],
            ["x-terminal-emulator", "-e", script],
            [
                "xterm",
                "-fa",
                "Monospace",
                "-fs",
                "11",
                "-geometry",
                "130x45",
                "-bg",
                "#14161b",
                "-fg",
                "#d8dae0",
                "-T",
                title,
                "-e",
                script,
            ],
        ]
    if not has_screen() and os.environ.get("TMUX"):
        ways.append(["tmux", "new-window", "-n", title, script])
    for way in ways:
        found = shutil.which(way[0])
        if not found or (way[0] == "x-terminal-emulator" and "xterm" in os.path.basename(os.path.realpath(found))):
            continue  # plain xterm needs the settings on the last line
        try:
            p = subprocess.Popen(
                way,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            continue
        for _ in range(30):  # it worked once the script has started and removed itself
            if not os.path.exists(script):
                return True
            if p.poll() not in (None, 0):
                break
            time.sleep(0.1)
        else:
            if p.poll() in (None, 0):
                return True
    try:
        os.unlink(script)
    except OSError:
        pass
    return False


def no_window():
    """What to do instead, when this machine has no screen of its own."""
    editor = os.environ.get("TERM_PROGRAM") == "vscode" or os.environ.get("CODESPACES")
    say(
        "\n  "
        + warn("I can't open a window from here.")
        + (
            "  This looks like a remote machine, so it has no screen to open one on."
            if not has_screen()
            else "  I couldn't find a terminal app I know how to open."
        )
    )
    if editor:
        say('  In VS Code or Codespaces: right-click this terminal\'s tab and pick "Move Terminal into New Window".')
    else:
        say("  Instead, open a second terminal yourself, go to this folder and run %s there." % me())
    say()
