"""Quicken Classic (Windows): One Step Update, then QIF export of all accounts.

Task Scheduler "Quicken Export" (setup_export_task.ps1) runs it nightly AND whenever you
unlock or sign in, with --if-due; the desktop shortcut "Quicken Export for Binder" runs it on
demand. It drives the Quicken UI, so it only works on an unlocked desktop: Windows refuses
UI automation behind the lock screen. With --if-due, a locked desktop or an export already
made today is a quiet no-op, so the next unlock catches up. After a successful export it runs
books_sync.py right away (sync -> bean-check -> export_tables), so the books update at once.

  py -3 quicken_export.py            normal run
  py -3 quicken_export.py --if-due   skip if locked or already exported today (scheduled runs)
  py -3 quicken_export.py --if-unlocked  on demand (Books app Sync button): exit 3 if locked
  py -3 quicken_export.py --inspect  dump Quicken's window/control tree to logs/ (calibration)
  py -3 quicken_export.py --no-update   export only

Passwords (optional) come from Windows Credential Manager via `keyring`
(service "quicken-binder", users "datafile" and "vault"); setup.ps1 stores them.
Every step is logged to logs/<date>.log; on failure a screenshot is saved next to it.
"""
import datetime as dt
import json
import logging
import os
import subprocess
import sys
import time

from pywinauto import Application, Desktop
from pywinauto.findwindows import ElementNotFoundError
from pywinauto.keyboard import send_keys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)  # the quicken-tm project root
# Personal paths live in the gitignored config.local.json (copy config.example.json).
with open(os.path.join(REPO, "config.local.json"), encoding="utf-8") as _f:
    _PATHS = json.load(_f)["paths"]
OUT_DIR = _PATHS["export_dir"]  # where the QIF exports go
LOG_DIR = os.path.join(HERE, "logs")
TODAY = dt.date.today().isoformat()
STAMP = dt.datetime.now().strftime("%Y-%m-%d_%H%M")
STARTED = time.time()

CFG = {
    "exe": [r"C:\Program Files (x86)\Quicken\qw.exe", r"C:\Program Files\Quicken\qw.exe"],
    "main_title": r".*Quicken.*",
    "osu_timeout_s": 900,
    "startup_timeout_s": 240,
    "out_file": os.path.join(OUT_DIR, f"Quicken_{STAMP}.QIF"),  # unique name: no overwrite prompt
}

os.makedirs(LOG_DIR, exist_ok=True)
logging.basicConfig(filename=os.path.join(LOG_DIR, f"{TODAY}.log"), level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("qexport")
log.addHandler(logging.StreamHandler(sys.stdout))


def desktop_locked() -> bool:
    """True while the lock screen is up (LogonUI.exe only runs then, or at sign-in)."""
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq LogonUI.exe", "/NH"], capture_output=True, text=True)
    return "LogonUI.exe" in r.stdout


def exported_today():
    """The newest QIF written today, if any: a later unlock then has nothing to do."""
    qifs = [os.path.join(OUT_DIR, f) for f in os.listdir(OUT_DIR) if f.lower().endswith(".qif")]
    today = [f for f in qifs if dt.date.fromtimestamp(os.path.getmtime(f)) == dt.date.today()]
    return os.path.basename(max(today, key=os.path.getmtime)) if today else None


def books_sync():
    """Pick the new export up into the books now instead of waiting for the 3:00 AM task."""
    py = os.path.join(REPO, ".venv", "Scripts", "python.exe")
    r = subprocess.run([py, os.path.join(HERE, "books_sync.py")], cwd=HERE, capture_output=True, text=True, timeout=900)
    log.info("books_sync exit %s", r.returncode)


def screenshot(tag):
    try:
        from PIL import ImageGrab
        p = os.path.join(LOG_DIR, f"{TODAY}-{dt.datetime.now():%H%M}-{tag}.png")  # one per failure, not one per day
        ImageGrab.grab().save(p)
        log.info("screenshot %s", p)
    except Exception as e:  # noqa: BLE001
        log.warning("screenshot failed: %s", e)


def secret(user):
    try:
        import keyring
        return keyring.get_password("quicken-binder", user)
    except Exception:  # noqa: BLE001
        return None


def top_windows():
    """Visible top-level windows. Windows can vanish mid-scan (e.g. the OSU
    progress window closing), so each one is wrapped defensively."""
    from pywinauto import findwindows
    out = []
    try:
        elems = findwindows.find_elements(backend="win32", visible_only=True, top_level_only=True)
    except Exception:  # noqa: BLE001
        return out
    for el in elems:
        try:
            w = Desktop(backend="win32").window(handle=el.handle).wrapper_object()
            out.append((w, w.window_text()))
        except Exception:  # noqa: BLE001
            continue
    return out


def find_dialog(title_parts, timeout=5):
    end = time.time() + timeout
    while True:
        for w, t in top_windows():
            if any(p.lower() in (t or "").lower() for p in title_parts):
                try:
                    if w.is_visible():
                        return w
                except Exception:  # noqa: BLE001
                    pass
        if time.time() >= end:
            return None
        time.sleep(0.5)


def click_button(win, labels):
    try:
        buttons = win.descendants(class_name="Button")
    except Exception:  # noqa: BLE001
        return False
    for c in buttons:
        txt = c.window_text().replace("&", "")
        if any(txt.lower().startswith(l.lower()) for l in labels):
            log.info("click '%s' in '%s'", txt, win.window_text())
            c.click()
            return True
    return False


def handle_password(kind):
    dlg = find_dialog(["Password"], timeout=3)
    if not dlg:
        return
    pw = secret(kind)
    if not pw:
        raise RuntimeError(f"Quicken asked for a {kind} password and none is stored (run setup.ps1)")
    log.info("entering %s password", kind)
    dlg.set_focus()
    send_keys(pw.replace("{", "{{}").replace("}", "{}}"), with_spaces=True, pause=0.02)
    send_keys("{ENTER}")
    time.sleep(3)


def quicken_running():
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq qw.exe", "/NH"], capture_output=True, text=True)
    return "qw.exe" in r.stdout


def main_window(app):
    """Quicken's main window: its frame, window class QFRAME (title 'Quicken Classic ... - <file> -
    [Home]'). Matching by title is ambiguous because its message boxes are titled plain 'Quicken'
    (class #32770), and by size because a minimized main window measures 160x28, smaller than any
    dialog. Returns a WindowSpecification, which has .wait() and .wrapper_object(); the
    'largest window' version (2026-11-08) returned a wrapper, which has neither, and every run
    failed from 2026-11-10 to 2026-12-10."""
    return app.window(class_name="QFRAME")


def clear_info_prompts(rounds=3):
    """Dismiss Quicken message boxes that only inform (their sole button is OK), such as
    'No payment required. You have an outstanding balance of $0.00' after One Step Update.
    They are modal and swallow the menu keys. Prompts that ask something (Yes/No/Cancel)
    are left alone and logged, so nothing is ever confirmed or discarded by accident."""
    cleared = 0
    for _ in range(rounds):
        found = False
        for w, t in top_windows():
            if t != "Quicken":
                continue
            try:
                buttons = [b.window_text().replace("&", "").strip() for b in w.descendants(class_name="Button")
                           if b.is_visible()]
                text = " ".join(s.window_text() for s in w.descendants(class_name="Static") if s.window_text()).strip()
            except Exception:  # noqa: BLE001
                continue
            if [b for b in buttons if b] == ["OK"]:
                log.info("dismissed Quicken message: %s", text[:160] or "(no text)")
                click_button(w, ["OK"])
                cleared += 1
                found = True
                time.sleep(1)
            elif buttons:
                log.warning("Quicken prompt left open (buttons %s): %s", buttons, text[:160])
        if not found:
            break
    return cleared


def start_quicken():
    if quicken_running():
        app = Application(backend="win32").connect(path="qw.exe", timeout=10)
        log.info("connected to running Quicken")
        clear_info_prompts()
        return app, False
    exe = next((p for p in CFG["exe"] if os.path.exists(p)), None)
    if not exe:
        raise RuntimeError("qw.exe not found; set CFG['exe']")
    log.info("starting %s", exe)
    subprocess.Popen([exe])
    end = time.time() + CFG["startup_timeout_s"]
    while time.time() < end:
        handle_password("datafile")
        clear_info_prompts()
        try:
            app = Application(backend="win32").connect(path="qw.exe", timeout=2)
            main_window(app).wait("ready", timeout=30)
            time.sleep(8)  # let Quicken finish its own startup chores
            clear_info_prompts()
            return app, True
        except Exception:  # noqa: BLE001
            time.sleep(3)
    raise RuntimeError("Quicken main window did not appear")


def dismiss_popups():
    clear_info_prompts()
    for title in ["Quicken Update", "What's New", "Quicken Message", "Tip", "Reminder"]:
        w = find_dialog([title], timeout=1)
        if w:
            click_button(w, ["Close", "Not now", "Later", "OK", "Done", "Cancel"])


def esc(text):
    """Escape text for pywinauto send_keys."""
    out = ""
    for ch in text:
        out += "{%s}" % ch if ch in "+^%~(){}[]" else ch
    return out


def menu_keys(main, alt_key, downs, extra=""):
    """Quicken Classic draws its own menu bar: navigate it by keyboard.
    Calibrated 2026-10-29 on Quicken Classic Business & Personal R69.29."""
    clear_info_prompts()  # a modal message box would swallow these keys
    main.set_focus()
    time.sleep(0.5)
    send_keys("{ESC}{ESC}")
    send_keys("%" + alt_key)
    time.sleep(0.8)
    send_keys("{DOWN %d}" % downs)
    time.sleep(0.3)
    if extra:
        send_keys(extra)
        time.sleep(0.5)
    send_keys("{ENTER}")


def one_step_update(main):
    log.info("One Step Update (Tools > One Step Update...)")
    menu_keys(main, "t", 10)
    dlg = find_dialog(["One Step Update Settings"], timeout=20)
    if dlg is None:
        raise RuntimeError("One Step Update Settings dialog not found")
    handle_password("vault")
    dlg.set_focus()
    if not click_button(dlg, ["Update Now"]):
        send_keys("{ENTER}")  # Update Now is the default button
    seen = find_dialog(["One Step Update Progress"], timeout=30) is not None
    log.info("progress window seen: %s", seen)
    end = time.time() + CFG["osu_timeout_s"]
    while time.time() < end:
        summ = find_dialog(["One Step Update Summary"], timeout=1)
        if summ:
            screenshot("osu-summary")
            click_button(summ, ["Close", "OK", "Done"])
            log.info("OSU finished (summary)")
            return
        if not find_dialog(["One Step Update Progress"], timeout=1):
            log.info("OSU finished (progress window closed)")
            time.sleep(5)
            return
        time.sleep(5)
    raise RuntimeError("One Step Update timed out")


def export_qif(main):
    out = CFG["out_file"]
    log.info("QIF export (File > File Export > QIF) -> %s", out)
    dlg = None
    for attempt in (1, 2):  # a message box popping up mid-keystrokes eats the menu once; clear it and retry
        menu_keys(main, "f", 10, extra="{RIGHT}")
        dlg = find_dialog(["QIF Export"], timeout=20)
        if dlg is not None:
            break
        log.warning("QIF Export dialog not found (attempt %d)", attempt)
        screenshot("no-export-dialog")
        send_keys("{ESC}{ESC}")
        clear_info_prompts()
    if dlg is None:
        raise RuntimeError("QIF Export dialog not found")
    dlg.set_focus()
    time.sleep(0.5)
    # the file field opens focused and selected; account defaults to <All accounts>,
    # dates default to the file's earliest transaction through today; Transactions is ticked.
    edits = [e for e in dlg.descendants(class_name="Edit") if e.is_visible()]
    try:
        edits[0].set_edit_text(out)
    except Exception:  # noqa: BLE001
        send_keys("^a" + esc(out), with_spaces=True, pause=0.01)
    time.sleep(0.5)
    # include the category list so income vs expense categories resolve downstream
    for chk in dlg.descendants(class_name="Button"):
        try:
            if chk.window_text().replace("&", "") == "Category list" and chk.get_check_state() == 0:
                chk.click()
                log.info("ticked Category list")
        except Exception:  # noqa: BLE001
            pass
    if not click_button(dlg, ["OK"]):
        send_keys("{ENTER}")
    try:
        main_title = main.window_text()
    except Exception:  # noqa: BLE001
        main_title = ""
    end = time.time() + 120
    while time.time() < end:
        if os.path.exists(out) and os.path.getmtime(out) >= STARTED and not find_dialog(["QIF Export"], timeout=0):
            break
        # any confirmation Quicken raises (e.g. overwrite) gets a Yes
        for w, t in top_windows():
            if t and t != main_title and ("Quicken" in t or t.startswith("QIF")):
                if click_button(w, ["Yes", "Replace"]):
                    log.info("confirmed prompt '%s'", t)
        time.sleep(1)
    if not (os.path.exists(out) and os.path.getmtime(out) >= STARTED):
        raise RuntimeError("export file was not written")
    time.sleep(3)
    log.info("exported %d bytes", os.path.getsize(out))


def finish_reconciles():
    """Park any open Reconcile window with 'Finish Later' (keeps the cleared marks).
    Quicken can open one by itself after One Step Update downloads a statement
    balance; closing it any other way prompts 'close without saving?'. Never
    answer Yes to that prompt: it discards reconcile work."""
    for _ in range(5):
        # 'close without saving' prompt from an earlier close attempt -> No (keep work)
        for w, t in top_windows():
            try:
                if t == "Quicken" and any("without saving" in (c.window_text() or "")
                                          for c in w.descendants(class_name="Static")):
                    click_button(w, ["No"])
                    time.sleep(1)
            except Exception:  # noqa: BLE001
                pass
        rec = find_dialog(["Reconcile:"], timeout=0)
        if not rec:
            return
        log.info("open reconcile window '%s' -> Finish Later", rec.window_text())
        if not click_button(rec, ["Finish Later"]):
            log.warning("no Finish Later button in '%s'", rec.window_text())
            return
        time.sleep(2)


def close_dialogs():
    """Cancel any Quicken dialog left open so exit keystrokes can't land in it."""
    finish_reconciles()
    for title in ["QIF Export", "One Step Update Settings", "One Step Update Summary"]:
        w = find_dialog([title], timeout=0)
        if w:
            if not click_button(w, ["Cancel", "Close"]):
                try:
                    w.close()
                except Exception:  # noqa: BLE001
                    pass
            log.info("closed leftover dialog '%s'", title)
            time.sleep(1)


def exit_quicken(main):
    log.info("exiting Quicken")
    close_dialogs()
    try:
        main.close(wait_time=30)  # WM_CLOSE to the MAIN window only (not app.top_window())
    except Exception as e:  # noqa: BLE001
        log.warning("close failed: %s", e)
        finish_reconciles()  # a prompt may have appeared mid-close; answer it safely
        screenshot("exit")
        return
    w = find_dialog(["Backup", "Back Up"], timeout=15)
    if w:
        click_button(w, ["Exit", "Close", "No"])


def inspect():
    app, _ = start_quicken()
    path = os.path.join(LOG_DIR, f"{TODAY}-inspect.txt")
    with open(path, "w", encoding="utf-8") as f:
        sys.stdout, old = f, sys.stdout
        try:
            app.top_window().print_control_identifiers(depth=3)
            print("\n\nMENU:")
            for item in app.top_window().menu().items():
                print(item.text(), [s.text() for s in (item.sub_menu().items() if item.sub_menu() else [])])
        finally:
            sys.stdout = old
    screenshot("inspect")
    log.info("wrote %s", path)


def main():
    if "--inspect" in sys.argv:
        return inspect()
    if "--if-unlocked" in sys.argv and desktop_locked():
        # On-demand run from the Books app (phone): report the lock instead of failing on it.
        log.info("desktop locked; can't drive Quicken until the PC is unlocked")
        sys.exit(3)
    if "--if-due" in sys.argv:
        if desktop_locked():
            log.info("desktop locked; skipping (the next unlock will run it)")
            return
        done = exported_today()
        if done:
            log.info("already exported today (%s); skipping", done)
            return
    ok = False
    started = False
    main_handle = None
    try:
        app, started = start_quicken()
        main_win = main_window(app).wrapper_object()  # this window, even if a Reconcile window opens later
        main_handle = main_win.handle
        close_dialogs()  # a dialog left open in a running Quicken would swallow the menu keys
        dismiss_popups()
        if "--no-update" not in sys.argv:
            one_step_update(main_win)
            dismiss_popups()
            finish_reconciles()  # OSU can pop a Reconcile window that would take the menu keys
        export_qif(main_win)
        log.info("OK")
        ok = True
    except Exception as e:  # noqa: BLE001
        log.exception("FAILED: %s", e)
        screenshot("error")
        sys.exit(1)
    finally:
        if started:
            try:
                exit_quicken(Desktop(backend="win32").window(handle=main_handle).wrapper_object()
                             if main_handle else app.top_window())
            except Exception:  # noqa: BLE001
                pass
    if ok:
        books_sync()


if __name__ == "__main__":
    main()
