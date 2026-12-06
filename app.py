"""k2eta in the background: a tray icon over the page, the print logger and the slice watcher.

    k2eta.exe                    start (or, when already running, open the page)
    k2eta.exe --background       start without opening the page (how Windows starts it at logon)
    k2eta.exe predict <file>     and the other commands of k2eta.py, in a console

One process, one instance: a second start only opens the page of the first.
Output goes to k2eta.log in the data folder (%LOCALAPPDATA%\\k2eta when installed).
"""
import os
import sys
import threading
import time
import webbrowser

import k2eta

NAME = "k2eta"
PORT = 8125
CLI = {"predict", "calibrate", "post-process", "watch", "-h", "--help", "help", "-V", "--version"}
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def attach_console():
    """A windowed exe has no console: borrow the one it was started from, if any."""
    if sys.platform == "win32" and k2eta.FROZEN:
        import ctypes
        if ctypes.windll.kernel32.AttachConsole(-1):  # ATTACH_PARENT_PROCESS
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)
            sys.stderr = sys.stdout
    if sys.stdout is None:  # started by a slicer with no console: nowhere to print
        sys.stdout = sys.stderr = open(os.devnull, "w")


def log_to_file():
    """Send print() output of every thread to k2eta.log, keeping one older file of 2 MB."""
    path = k2eta.DATA / "k2eta.log"
    if path.exists() and path.stat().st_size > 2_000_000:
        path.replace(path.with_suffix(".log.1"))
    f = open(path, "a", encoding="utf-8", buffering=1)

    class Stamped:
        def write(self, text):
            for line in text.splitlines():
                if line.strip():
                    f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {line}\n")

        def flush(self):
            f.flush()
    sys.stdout = sys.stderr = Stamped()


def already_running():
    """True when another k2eta holds the instance lock. The lock lives as long as this process."""
    if sys.platform != "win32":
        return False
    import ctypes
    global _mutex
    _mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\k2eta")
    return ctypes.windll.kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS


def start_command():
    """The command line Windows runs at logon."""
    if k2eta.FROZEN:
        return f'"{sys.executable}" --background'
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return f'"{pythonw}" "{os.path.abspath(__file__)}" --background'


def autostart(enable=None):
    """Whether k2eta starts with Windows (HKCU Run key, no admin); with enable, set it first."""
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        if enable is True:
            winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, start_command())
        elif enable is False:
            try:
                winreg.DeleteValue(key, NAME)
            except FileNotFoundError:
                pass
        try:
            winreg.QueryValueEx(key, NAME)
            return True
        except FileNotFoundError:
            return False


def icon_image(size=64, busy=False):
    """The tray icon: a clock face over a print bed. Green while a print runs."""
    from PIL import Image, ImageDraw
    s = size / 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    colour = (45, 212, 167) if busy else (230, 237, 243)
    d.rounded_rectangle([4 * s, 50 * s, 60 * s, 58 * s], radius=3 * s, fill=colour)  # bed
    d.ellipse([12 * s, 4 * s, 52 * s, 44 * s], outline=colour, width=max(2, round(5 * s)))  # clock
    d.line([32 * s, 24 * s, 32 * s, 12 * s], fill=colour, width=max(2, round(4 * s)))
    d.line([32 * s, 24 * s, 41 * s, 30 * s], fill=colour, width=max(2, round(4 * s)))
    return img


class App:
    def __init__(self, show_page):
        import logger
        import web
        self.logger, self.web = logger, web
        self.stop = threading.Event()
        self.status = "Starting…"
        self.printing = False
        self.show_page = show_page
        self.url = f"http://127.0.0.1:{PORT}"

    def printer(self):
        return k2eta.moonraker(k2eta.load_settings().get("printer") or "")

    def open_page(self, *_):
        webbrowser.open(self.url)

    def open_folder(self, *_):
        os.startfile(k2eta.DATA)

    def print_ended(self, row):
        if row["state"] != "complete":
            return
        if self.icon:
            self.icon.notify(f"{row['filename']} finished after {k2eta.hms(row['total_duration'])}", "Print finished")
        threading.Thread(target=self.recalibrate, name="calibrate", daemon=True).start()

    def recalibrate(self):
        """Learn from the print that just ended (a paused or sped-up print is skipped inside)."""
        try:
            profile = k2eta.calibrate(verbose=False)
            if profile:
                print(f"calibrated on {profile['prints']} prints")
        except Exception as e:
            print(f"calibration failed: {e}")

    def watch_status(self):
        """Keep the tray tooltip on what the printer is doing, with k2eta's finish time."""
        while not self.stop.is_set():
            base = self.printer()
            if not base:
                status, printing = "Choose your printer on the page", False
            else:
                try:
                    live = self.web.live(base)
                    printing = live["state"] in ("printing", "paused", "preparing")
                    if "finish" in live:
                        status = (f"{live['state'].capitalize()} {live['filename']}: done at "
                                  f"{time.strftime('%H:%M', time.localtime(live['finish']))}")
                    else:
                        status = {"standby": "Printer idle", "complete": "Print finished",
                                  "preparing": "Heating and levelling"}.get(live["state"], live["state"].capitalize())
                except Exception:
                    status, printing = "Printer not reachable", False
            if status != self.status or printing != self.printing:
                self.status, self.printing = status, printing
                if self.icon:
                    self.icon.title = f"k2eta: {status}"[:127]
                    self.icon.icon = icon_image(64, printing)
                    self.icon.update_menu()
            self.stop.wait(20)

    def quit(self, *_):
        self.stop.set()
        self.server.shutdown()
        self.icon.stop()

    def run(self):
        import pystray
        try:
            self.server = self.web.server(PORT)
        except OSError:
            print(f"port {PORT} is in use; is another k2eta running from another folder?")
            raise
        print(f"k2eta {k2eta.__version__} on {self.url}, data in {k2eta.DATA}")
        threads = [
            threading.Thread(target=self.server.serve_forever, name="page", daemon=True),
            threading.Thread(target=self.logger.run, args=(self.printer, self.stop, self.print_ended), name="logger", daemon=True),
            threading.Thread(target=k2eta.watch, kwargs={"stop": self.stop}, name="watcher", daemon=True),
            threading.Thread(target=self.watch_status, name="status", daemon=True),
        ]
        self.icon = None
        menu = pystray.Menu(
            pystray.MenuItem("Open k2eta", self.open_page, default=True),
            pystray.MenuItem(lambda _: self.status, None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Start with Windows", lambda *_: autostart(not autostart()), checked=lambda _: autostart()),
            pystray.MenuItem("Open data folder", self.open_folder),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", self.quit),
        )
        self.icon = pystray.Icon(NAME, icon_image(64), "k2eta", menu)
        for t in threads:
            t.start()
        if self.show_page or not self.printer():  # first run: the page asks for the printer
            self.open_page()
        self.icon.run()


def main():
    if len(sys.argv) > 1 and (sys.argv[1] in CLI or sys.argv[1].lower().endswith(".gcode")):
        attach_console()
        k2eta.run_cli()
        return
    k2eta.ensure_data()
    if already_running():
        webbrowser.open(f"http://127.0.0.1:{PORT}")
        return
    log_to_file()
    App(show_page="--background" not in sys.argv).run()


if __name__ == "__main__":
    main()
