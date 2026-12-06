"""Record what the printer is doing during every print, as ground truth for calibration.

Read-only against the printer. The k2eta app runs it in the background; on its own:
    py -3.12 logger.py <printer-ip>
It writes one log per print to logs/ in k2eta's data folder.

Each log is JSON lines: a header, then two samples per second. virtual_sdcard.file_position
is the byte offset of the G-code line being read, so a sample maps to a layer or to a CFS
operation (M8200), and the time the offset stays on that line is how long the operation took.
The G-code is saved next to the log because a re-sliced upload overwrites it on the printer.
"""
import collections
import json
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import k2eta

LOGS = k2eta.DATA / "logs"
INTERVAL = 0.5
QUERY = ("print_stats&virtual_sdcard=file_position,is_active,layer&extruder=temperature,target"
         "&heater_bed=temperature,target&gcode_move=speed_factor&box=filament,T1,T2,T3,T4"
         "&temperature_fan%20chamber_fan=temperature,speed")


def get(url):
    with urllib.request.urlopen(url, timeout=30) as r:
        return r.read()


def loaded_slot(box):
    """("T1B", that unit's state) for the slot in the toolhead, over up to four CFS units; (None, None)."""
    for unit in ("T1", "T2", "T3", "T4"):
        state = box.get(unit) or {}
        letter = state.get("filament")
        if letter and letter != "None":
            return f"{unit}{letter}", state
    return None, box.get("T1") or {}


def sample(base):
    result = json.loads(get(f"{base}/printer/objects/query?{QUERY}"))["result"]
    s = result["status"]
    stats = s["print_stats"]
    slot, unit = loaded_slot(s.get("box", {}))
    return {
        "t": time.time(),
        "eventtime": result["eventtime"],
        "state": stats["state"],
        "filename": stats["filename"],
        "print_duration": stats["print_duration"],
        "total_duration": stats["total_duration"],
        "file_position": s["virtual_sdcard"]["file_position"],
        "layer": s["virtual_sdcard"].get("layer"),
        "nozzle": s["extruder"]["temperature"],
        "nozzle_target": s["extruder"]["target"],
        "bed": s["heater_bed"]["temperature"],
        "bed_target": s["heater_bed"]["target"],
        "speed_factor": s["gcode_move"]["speed_factor"],
        "box_filament": s.get("box", {}).get("filament"),
        "cfs_wheel": unit.get("measuring_wheel"),  # of the unit feeding the toolhead
        "cfs_slot": slot,  # "T1A".."T4D"; logs before 2026-12 hold the first unit's letter only
        "chamber": s.get("temperature_fan chamber_fan", {}).get("temperature"),
        "chamber_fan": s.get("temperature_fan chamber_fan", {}).get("speed"),
    }


def run(printer, stop=None, on_end=None):
    """Log every print until stop is set. printer() gives the Moonraker URL, or "" while none is chosen.

    on_end(row) is called with the last sample of each print that ends (complete, cancelled, error).
    """
    stop = stop or threading.Event()
    LOGS.mkdir(parents=True, exist_ok=True)
    log, name, base, last_error = None, None, None, None
    # The firmware heats and levels while still reporting "standby", so the preparation phase
    # is only known in hindsight: keep the last 20 minutes and write them when the print starts.
    before = collections.deque(maxlen=int(20 * 60 / INTERVAL))
    while not stop.is_set():
        if printer() != base:  # first start, or the user chose another printer
            base = printer()
            before.clear()
            if base:
                print(f"watching {base}, logs in {LOGS}")
        if not base:
            stop.wait(2)
            continue
        try:
            row = sample(base)
        except (OSError, ValueError, KeyError) as e:  # printer off, restarting, or busy
            if str(e) != last_error:  # once per kind of failure, not every 5 s for a printer left off
                print(f"no sample: {e}")
                last_error = str(e)
            stop.wait(5)
            continue
        last_error = None
        active = row["state"] in ("printing", "paused")
        if log is not None and active and row["filename"] != name:  # a sample gap hid the end of the last print
            print(f"print changed without an end sample: closing {name}")
            log.close()
            log = None
        if active and log is None:
            name = row["filename"]
            stem = f"{time.strftime('%Y%m%d-%H%M%S')}_{Path(name).stem}"
            try:
                (LOGS / f"{stem}.gcode").write_bytes(get(f"{base}/server/files/gcodes/{urllib.parse.quote(name)}"))
            except OSError as e:
                print(f"could not save G-code: {e}")
            log = (LOGS / f"{stem}.jsonl").open("w", encoding="utf-8")
            log.write(json.dumps({"filename": name, "gcode": f"{stem}.gcode", "interval": INTERVAL}) + "\n")
            log.writelines(json.dumps(r) + "\n" for r in before)
            before.clear()
            print(f"print started: {name}")
        if log is None:
            before.append(row)
        else:
            log.write(json.dumps(row) + "\n")
            log.flush()
            if not active:  # the final sample carries the end state and the final durations
                print(f"print ended: {row['state']}, {row['print_duration']:.0f} s")
                log.close()
                log = None
                if on_end:
                    on_end(row)
        stop.wait(INTERVAL)
    if log is not None:
        log.close()


if __name__ == "__main__":
    if sys.stdout is None:  # started by pythonw (no window): keep the output in a file
        sys.stdout = sys.stderr = open(k2eta.DATA / "logger.log", "a", buffering=1, encoding="utf-8")
    url = k2eta.moonraker(sys.argv[1] if len(sys.argv) > 1 else k2eta.load_settings().get("printer", ""))
    if not url:
        sys.exit("usage: logger.py <printer-ip>")
    run(lambda: url)
