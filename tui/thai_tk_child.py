# -*- coding: utf-8 -*-
"""Child process for thai_tk.ask_text — the Tk Thai input window.

Runs SEPARATE from the curses app process: Tk's message pump and PDCurses'
console mode/input thread don't always cooperate inside one process. The
parent spawns this script, feeds it a JSON payload on stdin, and reads a
JSON result from stdout. Nothing here imports curses or the app package,
so it also runs standalone and inside the PyInstaller EXE
(main.py --thai-tk-input).

IMPORTANT: the dialog is the ROOT window itself (root.mainloop). On this
project's target machines a Toplevel over a withdrawn root NEVER MAPS
(mapped=0, 1x1 geometry — the dialog stays invisible and the app looks
hung); a plain tk.Tk() root maps reliably (verified 2026-11-16).

stdin : {"label": str, "initial": str, "multiline": bool}
stdout: {"ok": bool, "value": str|null}   (ok=false = cancel)

Test hooks (env):
    THAI_TK_SELFTEST=1      -> no window, prints ok immediately
    THAI_TK_AUTOCLOSE=ms    -> window cancels itself after ms (headless test)
"""
import sys
import json
import os
import time

# Dialog font — sized to roughly match the curses TUI text scale.
# Leelawadee UI: ships with Windows, full Thai glyph coverage.
FONT_FAMILY = "Leelawadee UI"
FONT_SIZE = int(os.environ.get("THAI_TK_FONT_SIZE", "14"))
FONT = (FONT_FAMILY, FONT_SIZE)
FONT_LABEL = (FONT_FAMILY, FONT_SIZE, "bold")


def _dlog(msg):
    """Append a debug line to thai_tk_debug.log next to the app."""
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        path = os.path.join(os.path.dirname(here), "thai_tk_debug.log")
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S')} child "
                    f"[pid={os.getpid()}] {msg}\n")
    except Exception:
        pass


def _bring_to_front(win):
    """Force the dialog above the console AND take keyboard focus.

    focus_force() alone is not enough on Windows (focus-stealing
    prevention keeps the console foreground — the user has to click the
    dialog before typing). So we do it the Win32 way: attach our thread's
    input queue to the current foreground thread (grants foreground
    rights), SetForegroundWindow, then detach. An ALT tap fallback is
    included because Windows allows SetForegroundWindow right after an
    ALT press/release.
    """
    try:
        win.deiconify()
        win.lift()
        win.attributes("-topmost", True)
        win.focus_force()
    except Exception:
        pass
    if sys.platform != "win32":
        return
    try:
        import ctypes
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        hwnd = int(win.frame(), 16)
        if not hwnd:
            return
        fg = user32.GetForegroundWindow()
        fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        cur_tid = kernel32.GetCurrentThreadId()
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        user32.SetForegroundWindow(hwnd)
        user32.SetFocus(hwnd)
        if attached:
            user32.AttachThreadInput(cur_tid, fg_tid, False)
        got = user32.GetForegroundWindow() == hwnd
        _dlog(f"focus attach={attached} foreground_now={got}")
        if not got:
            # ALT-tap fallback: Windows grants foreground after ALT press+release
            user32.keybd_event(0x12, 0, 0, 0)      # ALT down
            user32.keybd_event(0x12, 0, 2, 0)      # ALT up (KEYEVENTF_KEYUP)
            user32.SetForegroundWindow(hwnd)
            user32.SetFocus(hwnd)
            _dlog(f"focus alt-tap foreground_now="
                  f"{user32.GetForegroundWindow() == hwnd}")
    except Exception as e:
        _dlog(f"bring_to_front failed {type(e).__name__}: {e!r}")


def _focus_recheck(win):
    """Second chance: if the console stole focus back after the dialog
    mapped, take it again (some window managers reorder late)."""
    try:
        import ctypes
        hwnd = int(win.frame(), 16)
        if ctypes.windll.user32.GetForegroundWindow() == hwnd:
            _dlog("focus recheck: still foreground (ok)")
            return
        _dlog("focus recheck: lost foreground — retrying")
        _bring_to_front(win)
    except Exception as e:
        _dlog(f"focus recheck failed {type(e).__name__}: {e!r}")


def _restore_console():
    """Give focus back to the console when the dialog closes."""
    if sys.platform == "win32":
        try:
            import ctypes
            hwnd = ctypes.windll.kernel32.GetConsoleWindow()
            if hwnd:
                ctypes.windll.user32.SetForegroundWindow(hwnd)
        except Exception:
            pass


def run_child():
    """Read the payload, show the dialog, print the JSON result."""
    # Headless round-trip test hook (no window): THAI_TK_SELFTEST=1
    if os.environ.get("THAI_TK_SELFTEST"):
        sys.stdout.write(json.dumps({"ok": True, "value": "SELFTEST-THAI-OK"}))
        return
    _dlog("child started")
    try:
        raw = sys.stdin.buffer.read()
        data = json.loads(raw.decode("utf-8"))
    except Exception:
        _dlog("payload read failed")
        sys.stdout.write(json.dumps({"ok": False, "value": None}))
        return

    label = str(data.get("label") or "")
    initial = str(data.get("initial") or "")
    multiline = bool(data.get("multiline"))
    pairs = []
    for p in (data.get("pairs") or []):
        try:
            orig, thai = str(p[0] or "").strip(), str(p[1] or "").strip()
        except Exception:
            continue
        if orig and thai and orig != thai:
            pairs.append((orig, thai))
    preset = str(data.get("preset") or "").strip()
    _dlog(f"payload label={label!r} initial_len={len(initial)} "
          f"multiline={multiline} pairs={len(pairs)} preset={bool(preset)}")

    result = {"ok": False, "value": None}
    done = {"flag": False}
    root = None
    try:
        import tkinter as tk

        # The dialog IS the root window (see module docstring: Toplevel
        # over a withdrawn root never maps on target machines).
        root = tk.Tk()
        root.title(label or "Thai input")
        root.resizable(False, False)
        _dlog("tk root created")

        frm = tk.Frame(root, padx=14, pady=10)
        frm.pack(fill="both", expand=True)

        def ok(ev=None):
            if done["flag"]:
                return "break"
            done["flag"] = True
            if multiline:
                result["value"] = txt.get("1.0", "end-1c")
            else:
                result["value"] = ent.get()
            result["ok"] = True
            root.destroy()
            return "break"

        def cancel(ev=None):
            if done["flag"]:
                return "break"
            done["flag"] = True
            result["ok"] = False
            result["value"] = None
            root.destroy()
            return "break"

        if label:
            tk.Label(frm, text=label, anchor="w", font=FONT_LABEL).pack(fill="x")

        if multiline:
            txt = tk.Text(frm, width=46, height=8, font=FONT)
            txt.pack(fill="both", expand=True)
            if initial:
                txt.insert("1.0", initial)
            txt.bind("<Control-Return>", ok)
            txt.bind("<Escape>", cancel)
            txt.focus_set()
        else:
            ent = tk.Entry(frm, width=46, font=FONT)
            ent.pack(fill="x")
            if initial:
                ent.insert(0, initial)
            ent.bind("<Return>", ok)
            ent.bind("<KP_Enter>", ok)
            ent.bind("<Escape>", cancel)
            ent.focus_set()

        btns = tk.Frame(frm)
        btns.pack(fill="x", pady=(10, 0))
        tk.Button(btns, text="ตกลง (Enter)", width=14, font=FONT,
                  command=ok).pack(side="left")
        tk.Button(btns, text="ยกเลิก (Esc)", width=14, font=FONT,
                  command=cancel).pack(side="right")

        # Focus hint — on some consoles the dialog can't steal keyboard
        # focus; Tab always works (first Tab lands on the input field).
        tk.Label(frm, text="ถ้าพิมพ์ไม่ได้ กด Tab หนึ่งครั้งแล้วพิมพ์ได้เลย",
                 fg="#666666", anchor="w",
                 font=(FONT_FAMILY, max(10, FONT_SIZE - 3))).pack(
            fill="x", pady=(8, 0))

        # ── Common-catalog preset (define once — thai_name.py): a field
        # whose current value already has a Thai description opens with that
        # Thai pre-selected; Enter accepts it, typing overwrites. ──
        if preset and not multiline:
            try:
                ent.delete(0, "end")
                ent.insert(0, preset)
                ent.selection_range(0, "end")
                ent.icursor("end")
            except Exception:
                pass

        # ── Lookup list removed (user request): the dialog shows ONLY the
        # input. The print description store (thai_name.py) still works
        # invisibly via `preset` above — a field whose value is already
        # described in Thai opens pre-seeded with that Thai. Browsing and
        # editing lives in System → Thai Descriptions. ──

        root.protocol("WM_DELETE_WINDOW", cancel)

        # Window-level keys — work even when the keyboard focus is on the
        # window itself rather than the input field (no auto-focus after
        # popup; the user may TAB first). Multiline keeps Enter = newline:
        # only Ctrl+Enter confirms there.
        if multiline:
            root.bind("<Control-Return>", ok)
        else:
            root.bind("<Return>", ok)
            root.bind("<KP_Enter>", ok)
        root.bind("<Escape>", cancel)

        root.update_idletasks()
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        ww, wh = root.winfo_reqwidth(), root.winfo_reqheight()
        root.geometry(f"{ww}x{wh}+{max(0, (sw - ww) // 2)}"
                      f"+{max(0, (sh - wh) // 2)}")

        # Focus once mapped + visibility probe + test auto-close
        root.after(60, lambda: _bring_to_front(root))
        root.after(300, lambda: _dlog(
            f"win mapped={root.winfo_ismapped()} "
            f"viewable={root.winfo_viewable()} "
            f"geom={root.winfo_geometry()}"))
        root.after(380, lambda: _focus_recheck(root))
        _ac = os.environ.get("THAI_TK_AUTOCLOSE")
        if _ac:
            try:
                root.after(max(200, int(_ac)), cancel)
            except Exception:
                pass

        _dlog("mainloop enter")
        root.mainloop()
        _dlog(f"mainloop returned ok={result['ok']} "
              f"value_len={len(result['value'] or '')}")
    except Exception as e:
        _dlog(f"child TK ERROR {type(e).__name__}: {e!r}")
        result = {"ok": False, "value": None}
    finally:
        _restore_console()

    sys.stdout.write(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    run_child()
