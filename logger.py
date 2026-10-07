"""Record what the printer is doing during every print, as ground truth for calibration.

Read-only against the printer. Leave it running; it writes one log per print to logs/.
Usage: py -3.12 logger.py http://<printer-ip>:7125

Each log is JSON lines: a header, then two samples per second. virtual_sdcard.file_position
is the byte offset of the G-code line being read, so a sample maps to a layer or to a CFS
operation (M8200), and the time the offset stays on that line is how long the operation took.
The G-code is saved next to the log because a re-sliced upload overwrites it on the printer.
"""
import collections
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

LOGS = Path(__file__).parent / "logs"
INTERVAL = 0.5
QUERY = ("print_stats&virtual_sdcard=file_position,is_active,layer&extruder=temperature,target"
         "&heater_bed=temperature,target&gcode_move=speed_factor&box=filament,T1"
         "&temperature_fan%20chamber_fan=temperature,speed")


def get(url):
    with urllib.request.urlopen(url, timeout=30) as r:
        return r.read()


def sample(base):
    result = json.loads(get(f"{base}/printer/objects/query?{QUERY}"))["result"]
    s = result["status"]
    stats = s["print_stats"]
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
        "cfs_wheel": (s.get("box", {}).get("T1") or {}).get("measuring_wheel"),
        "cfs_slot": (s.get("box", {}).get("T1") or {}).get("filament"),
        "chamber": s.get("temperature_fan chamber_fan", {}).get("temperature"),
        "chamber_fan": s.get("temperature_fan chamber_fan", {}).get("speed"),
    }


def main(base):
    LOGS.mkdir(exist_ok=True)
    log, name = None, None
    # The firmware heats and levels while still reporting "standby", so the preparation phase
    # is only known in hindsight: keep the last 20 minutes and write them when the print starts.
    before = collections.deque(maxlen=int(20 * 60 / INTERVAL))
    print(f"watching {base}, logs in {LOGS}")
    while True:
        try:
            row = sample(base)
        except (OSError, ValueError, KeyError) as e:  # printer off, restarting, or busy
            print(f"no sample: {e}")
            time.sleep(5)
            continue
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
        time.sleep(INTERVAL)


if __name__ == "__main__":
    if sys.stdout is None:  # started by pythonw (scheduled task, no window): keep the output in a file
        sys.stdout = sys.stderr = open(Path(__file__).parent / "logger.log", "a", buffering=1, encoding="utf-8")
    main(sys.argv[1].rstrip("/"))
