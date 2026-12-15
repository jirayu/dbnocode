"""Tkinter Thai text editor popup — the ONLY place Thai is displayed.

The curses TUI cannot show or accept Thai text: PDCurses renders each
combining vowel/tone mark in its own cell (crooked columns, stray glyphs,
big gaps) and getch() drops Thai keystrokes entirely. So Thai entry is
routed here instead: a small native tkinter window (ships with Python on
Windows) that renders Thai correctly and accepts the Thai keyboard layout
natively. The finished text is returned to the curses app, stored in the
field/cell, and displayed everywhere else stripped (grids/forms draw the
ASCII part only) — the real Thai value is kept for the PDF printer.

Typing flow used by every input loop in the app:
    key = normalize_wch(win.get_wch())
    if is_unicode_char(key):            # a Thai/Unicode key was pressed
        val = edit_via_key(win, label=..., current=..., typed=key)
        if val is not None:
            ...store into field/cell...
        continue

Unicode typed ahead while the window was opening is drained and appended,
so fast typists don't lose characters.
"""
import sys


def _dlog(msg):
    """Append a debug line to thai_tk_debug.log next to the app — used to
    diagnose hangs (parent stage vs child stage). Never raises."""
    try:
        import os
        import time
        here = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(os.path.dirname(here), "thai_tk_debug.log")
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S')} tk {msg}\n")
    except Exception:
        pass


def _focus_console():
    """Best-effort: bring the console back to the foreground after the Tk
    window closes so typing can continue without a mouse click."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def ask_text(label="", initial="", multiline=False, pairs=None, preset=None):
    """Open a modal Thai text window. Returns the entered text, or None on
    cancel / failure. Keys: Enter (or Ctrl+Enter multiline) = OK · Esc =.

    `pairs` is the print description store (thai_name.py) — english
    description -> equivalent Thai description. This is not language
    translation: it is the description used only for printing, since the
    curses UI cannot display or accept Thai. This is the only
    lookup source; there is no per-field phrase memo.

    `preset` optionally seeds the input with a known translation for the
    field's current value (pre-selected; Enter accepts, typing overwrites).

    The Tk window ALWAYS runs in a child process (tui/thai_tk_child.py):
    inside the curses process, Tk's message pump and PDCurses' console
    state conflict (dialog invisible, app stalls). There is NO in-process
    fallback — if the child cannot run, we return None immediately instead
    of risking a hang. Every stage is logged to thai_tk_debug.log.
    """
    import json
    import os
    import subprocess

    _dlog(f"ask_text label={label!r} initial_len={len(initial)} "
          f"multiline={multiline} pairs={len(pairs or [])} "
          f"preset={bool(preset)}")
    payload = json.dumps({"label": label, "initial": initial,
                          "multiline": bool(multiline),
                          "pairs": [list(p) for p in (pairs or [])],
                          "preset": str(preset or "")})
    try:
        if getattr(sys, "frozen", False):
            # PyInstaller EXE — re-invoke the app itself with the child flag
            # (main.py routes it to thai_tk_child.run_child()).
            cmd = [sys.executable, "--thai-tk-input"]
        else:
            cmd = [sys.executable,
                   os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "thai_tk_child.py")]
        _dlog(f"spawn {' '.join(cmd)}")
        proc = subprocess.run(
            cmd, input=payload.encode("utf-8"),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=600)
        out = proc.stdout.decode("utf-8", "replace").strip()
        err = proc.stderr.decode("utf-8", "replace").strip()
        _dlog(f"child rc={proc.returncode} out_len={len(out)} "
              f"err={err[:300]!r}")
        if not out:
            return None
        data = json.loads(out)
        if data.get("ok"):
            val = str(data.get("value") or "")
            _dlog(f"result ok len={len(val)}")
            return val
        _dlog("result cancelled")
        return None
    except Exception as e:
        _dlog(f"ask_text FAILED {type(e).__name__}: {e!r}")
        return None


def edit_via_key(win, label="", current="", typed="", multiline=False,
                 pairs=None, preset=None):
    """One-call flow for the curses input loops: drain keys typed ahead,
    open the Tk editor seeded with current + typed + drained, then refresh
    the curses window afterwards. Returns the new value or None on cancel.

    `pairs` (optional) — (english, thai) print descriptions from the
    common store (thai_name.py) — the single, centralized source.
    `preset` (optional) — known Thai description for the field's current
    value; seeds the input pre-selected (define once: Enter accepts,
    typing overwrites).
    `win` is the curses window/stdscr the caller is reading keys from — it
    is only used for drain + redraw, never for Thai display.
    """
    try:
        from thai_util import drain_thai_ahead
    except ImportError:
        try:
            from .thai_util import drain_thai_ahead
        except ImportError:
            drain_thai_ahead = None

    seed = str(current or "")
    if typed:
        seed += typed
    if drain_thai_ahead is not None:
        try:
            seed += drain_thai_ahead(win)
        except Exception:
            pass

    val = ask_text(label, initial=seed, multiline=multiline,
                   pairs=pairs, preset=preset)

    try:
        win.touchwin()
        win.refresh()
    except Exception:
        pass
    return val
