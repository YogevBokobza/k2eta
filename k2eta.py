"""Predict K2 + CFS print time from G-code, calibrated on logs of real prints.

    py -3.12 k2eta.py calibrate                 learn profile.json from every log in logs/
    py -3.12 k2eta.py predict <file.gcode>      predicted duration and finish time
    py -3.12 k2eta.py post-process <file.gcode> rewrite M73 and the time header in place (slicer post-processing)
    py -3.12 k2eta.py watch                     rewrite every slice Creality Print makes, so "send to printer" carries them

klipper_estimator simulates every move in the G-code, including the purge after a filament
change. What it cannot see is firmware-side time: the CFS cut, retract and load (M8200) and
the start and end sequences. Calibration measures that hidden time from logger.py logs.
"""
import bisect
import json
import math
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

__version__ = "1.0.1"

FROZEN = getattr(sys, "frozen", False)  # the installed k2eta.exe (PyInstaller)
HERE = Path(sys.executable).parent if FROZEN else Path(__file__).parent
RESOURCES = Path(getattr(sys, "_MEIPASS", HERE))  # the page, the default profile and klipper_estimator ship here
# What k2eta learns and records: logs, the profile, the printer's limits. Next to the code when run
# from a checkout (and in Docker); in the user's local app data when installed.
DATA = Path(os.environ.get("K2ETA_DATA") or (
    Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "k2eta" if FROZEN else HERE))
PROFILE = DATA / "profile.json"
CONFIG = DATA / "k2.json"
ARCS = DATA / "arcs.json"
SETTINGS = DATA / "settings.json"
ESTIMATOR_VERSION = "v3.7.3"


def ensure_data():
    """Create the data folder; the first run starts from the calibration that ships with k2eta."""
    (DATA / "logs").mkdir(parents=True, exist_ok=True)
    if not PROFILE.exists() and (RESOURCES / "profile.json").exists():
        PROFILE.write_bytes((RESOURCES / "profile.json").read_bytes())


def load_settings():
    try:
        return json.loads(SETTINGS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_settings(**changes):
    """Merge changes into settings.json. Another printer drops the old one's saved limits.

    Only a change from one printer to another: the first choice keeps limits saved before
    settings.json existed (a checkout that ran logger.py with the address on the command line).
    """
    settings = load_settings()
    old = moonraker(settings.get("printer") or "")
    if "printer" in changes and old and moonraker(changes["printer"] or "") != old:
        for path in (CONFIG, ARCS):
            path.unlink(missing_ok=True)
    settings.update(changes)
    DATA.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(settings, indent=1), encoding="utf-8")
    return settings


def moonraker(printer):
    """Moonraker base URL from what the user typed: an IP, a host name, or a full URL. "" for none."""
    url = printer.strip().rstrip("/")
    if not url:
        return ""
    if not re.match(r"^https?://", url):
        url = "http://" + url
    if not re.search(r":\d+$", url):
        url += ":7125"
    return url


def ensure_config(printer=None):
    """Fetch the printer's motion limits once; the simulation needs them. False if no printer is known."""
    if CONFIG.exists():
        return True
    base = moonraker(printer or load_settings().get("printer") or "")
    if not base:
        return False
    fetch_config(base)
    return True
CHANGE_START = b"; CP TOOLCHANGE START"
CHANGE_END = b"M8200 O"  # the CFS hands the nozzle back to the print


def estimator():
    """Path of the klipper_estimator binary, downloaded on first use."""
    asset = {"win32": "klipper_estimator.exe", "darwin": "klipper_estimator_osx"}.get(sys.platform, "klipper_estimator_linux")
    bundled = RESOURCES / "bin" / asset
    if bundled.exists():
        return bundled
    path = DATA / "bin" / asset
    if not path.exists():
        path.parent.mkdir(exist_ok=True)
        print(f"downloading {asset} {ESTIMATOR_VERSION}")
        urllib.request.urlretrieve(
            f"https://github.com/Annex-Engineering/klipper_estimator/releases/download/{ESTIMATOR_VERSION}/{asset}", path)
        path.chmod(0o755)
    return path


def run_estimator(*args):
    """Run klipper_estimator without a console window and without Windows error dialogs.

    Under pythonw (the background watcher) a console child occasionally failed to start with
    0xc0000142 and Windows showed a dialog for it; no window and no dialog, the retry handles it.
    """
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.kernel32.SetErrorMode(0x8003)  # SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX, inherited by children
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run([estimator(), *args], capture_output=True, check=True, stdin=subprocess.DEVNULL, creationflags=flags)


def fetch_config(base):
    """Save the printer's live motion limits from Moonraker for the simulation."""
    out = run_estimator("--config_moonraker_url", base, "dump-config").stdout
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_bytes(out)
    with urllib.request.urlopen(f"{base}/printer/objects/query?configfile=settings", timeout=30) as r:
        settings = json.loads(r.read())["result"]["status"]["configfile"]["settings"]
    ARCS.write_text(json.dumps(settings.get("gcode_arcs", {})))


WORD = re.compile(rb"([A-Z])\s*(-?\d*\.?\d+)")


def expand_arcs(lines):
    """Replace G2/G3 with the straight segments Creality's firmware turns them into.

    Creality's gcode_arcs picks the segment count from a chord tolerance and clamps the segment
    length between a minimum and a maximum. klipper_estimator reads the tolerance as a fixed
    segment length instead, which on arc-fitted G-code (gyroid infill, round walls) moved the
    simulated time by several percent. The arithmetic below follows the firmware's planArc.
    """
    arcs = json.loads(ARCS.read_text()) if ARCS.exists() else {}
    if "max_mm_per_arc_segment" not in arcs:
        return lines  # stock Klipper arcs: klipper_estimator already models those
    accuracy, longest, shortest = arcs["resolution"], arcs["max_mm_per_arc_segment"], arcs["min_mm_per_arc_segment"]
    pos = {b"X": 0.0, b"Y": 0.0, b"Z": 0.0, b"E": 0.0}
    absolute, absolute_e, out = True, True, []
    for line in lines:
        if line[:1] not in (b"G", b"M"):
            out.append(line)
            continue
        code, _, rest = line.partition(b";")[0].partition(b" ")
        if code in (b"G2", b"G3"):
            w = {k: float(v) for k, v in WORD.findall(rest)}
            target = {k: w.get(k, pos[k]) for k in (b"X", b"Y", b"Z")}
            i, j = w.get(b"I", 0.0), w.get(b"J", 0.0)
            radius = math.hypot(i, j)
            centre_x, centre_y = pos[b"X"] + i, pos[b"Y"] + j
            to_x, to_y = target[b"X"] - centre_x, target[b"Y"] - centre_y
            angle = math.atan2(-i * to_y + j * to_x, -i * to_x - j * to_y)
            if angle < 0:
                angle += 2 * math.pi
            if code == b"G2":
                angle -= 2 * math.pi
            if angle == 0 and target[b"X"] == pos[b"X"] and target[b"Y"] == pos[b"Y"]:
                angle = 2 * math.pi
            lift = target[b"Z"] - pos[b"Z"]
            travel = math.hypot(radius * angle, lift)
            if radius == 0 or travel == 0:  # R-form or degenerate arc: one straight move keeps the simulation going
                out.append(b"G1 X%.4f Y%.4f" % (target[b"X"], target[b"Y"])
                           + (b" E%g" % w[b"E"] if b"E" in w else b"") + (b" F%g" % w[b"F"] if b"F" in w else b""))
                pos.update(target)
                if b"E" in w and absolute_e:
                    pos[b"E"] = w[b"E"]
                continue
            fewest = math.ceil(2 * math.pi / math.sqrt(8 * accuracy / radius) * abs(angle) / (2 * math.pi))
            segments = max(math.floor(travel / longest), fewest)
            if travel / segments > longest:
                segments = math.ceil(travel / longest)
            elif travel / segments < shortest:
                segments = max(1, math.floor(travel / shortest))
            e_total = w.get(b"E")
            e_start = pos[b"E"] if absolute_e else 0.0
            e_step = 0.0 if e_total is None else (e_total - e_start) / segments
            feed = b" F%g" % w[b"F"] if b"F" in w else b""
            for n in range(1, segments + 1):
                a = n * angle / segments
                x = centre_x - i * math.cos(a) + j * math.sin(a)
                y = centre_y - i * math.sin(a) - j * math.cos(a)
                if n == segments:
                    x, y = target[b"X"], target[b"Y"]
                g1 = b"G1 X%.4f Y%.4f" % (x, y)
                if lift:
                    g1 += b" Z%.4f" % (pos[b"Z"] + lift * n / segments)
                if e_step:
                    g1 += b" E%.5f" % (e_start + e_step * n if absolute_e else e_step)
                out.append(g1 + feed)
            pos.update(target)
            if e_total is not None and absolute_e:
                pos[b"E"] = e_total
            continue
        out.append(line)
        if code in (b"G0", b"G1", b"G92"):
            for k, v in WORD.findall(rest):
                if k in pos:
                    value = float(v)
                    relative = code != b"G92" and not (absolute_e if k == b"E" else absolute)
                    pos[k] = pos[k] + value if relative else value
        elif code == b"G90":
            absolute = absolute_e = True
        elif code == b"G91":
            absolute = absolute_e = False
        elif code == b"M82":
            absolute_e = True
        elif code == b"M83":
            absolute_e = False
    return out


def gcode_only(lines):
    """Drop lines that are not G-code, a comment or blank.

    A file on the printer once ended with the upload's multipart boundary
    (Califlower, 2026-10-16). The firmware printed it, but klipper_estimator stops on such a line.
    """
    return [line for line in lines if line.lstrip()[:1] in (b"", b";") or line.lstrip()[:1].isalpha()]


def simulate(lines):
    """Seconds klipper_estimator gives for these G-code lines."""
    with tempfile.NamedTemporaryFile(suffix=".gcode", delete=False) as f:
        f.write(b"\n".join(expand_arcs(gcode_only(lines))))
    try:
        out = run_estimator("--config_file", CONFIG, "estimate", "--format", "json", f.name).stdout
    finally:
        Path(f.name).unlink()
    return sum(s["total_time"] for s in json.loads(out)["sequences"])


def filament_changes(lines):
    """(first line, last line, slot unloaded) of every mid-print filament change.

    The hidden time follows the slot being unloaded, not the one loaded: measured per unloaded
    slot it repeats within a few seconds between prints, per loaded slot it does not.
    """
    changes, start, loaded = [], None, None
    for i, line in enumerate(lines):
        if line.startswith(CHANGE_START):
            start, unloaded = i, loaded
        elif line[:1] == b"T" and line[1:].strip().isdigit():
            loaded = int(line[1:])
        elif start is not None and line.startswith(CHANGE_END):
            if unloaded is not None and loaded != unloaded:
                changes.append((start, i, unloaded))
            start = None
    return changes


def pauses(lines):
    """Line indices where the print stops and waits for the user (slicer "Add pause", M600)."""
    return [i for i, line in enumerate(lines) if line.split(b";")[0].strip().upper() in (b"PAUSE", b"M600", b"M0", b"M400 U1")]


def layer_lines(lines):
    return [i for i, line in enumerate(lines) if line.startswith(b";LAYER_CHANGE")]


def retractions(lines):
    return sum(1 for line in lines if line.startswith(b"G1 E-"))


START_MACRO = re.compile(rb"^(START_PRINT\w*|PURGE_\w+|BOX_\w+|M109)\b")


def start_signature(lines):
    """Names of the firmware macros in the start sequence, which set its hidden time.

    Creality Print 7.3.0 starts the nozzle at 140 °C and adds PURGE_CHECK, BOX_GO_TO_EXTRUDE_POS,
    M109 S220, BOX_NOZZLE_CLEAN and PURGE_LIFT to the start (some presets also START_PRINT_V2);
    measured 2026-10, that start hides about 25 s more than 7.2.2's plain START_PRINT.
    """
    layers = layer_lines(lines)
    head = lines[:layers[0]] if layers else lines
    return " ".join(sorted({m.group(1).decode() for line in head if (m := START_MACRO.match(line))}))


def start_temperatures(lines):
    """"<nozzle>/<bed>" the start sequence waits for, such as "220/55", or "" when not found.

    The firmware's heating inside the file (M109 after START_PRINT_V2) is hidden time too, and it
    grows with the target: a PETG start (250/70) took 50 s longer than a PLA one (220/55).
    """
    layers = layer_lines(lines)
    nozzle = bed = None
    for line in lines[:layers[0]] if layers else lines:
        code = line.split(b";")[0]
        if code.startswith(b"M109") and nozzle is None:
            m = re.search(rb"S(\d+)", code)
            nozzle = m and int(m.group(1))
        elif code.startswith(b"START_PRINT"):
            m = re.search(rb"BED_TEMP=(\d+)", code)
            bed = m and int(m.group(1))
            m = re.search(rb"EXTRUDER_TEMP=(\d+)", code)
            if m and int(m.group(1)) > 150:  # 7.2 heats to the print temperature here; 7.3 to 140, then M109
                nozzle = int(m.group(1))
    return f"{nozzle}/{bed}" if nozzle and bed else ""


def start_keys(lines):
    """Keys of the start time, most specific first: macros with temperatures, then macros only."""
    sig, temps = start_signature(lines), start_temperatures(lines)
    return [f"{sig} @{temps}", sig] if temps else [sig]


def first_tool(lines):
    """The filament (slicer T number) the start sequence loads, or None."""
    layers = layer_lines(lines)
    for line in lines[:layers[0]] if layers else lines:
        if line[:1] == b"T" and line[1:].strip().isdigit():
            return int(line[1:])
    return None


def cfs_slot(value):
    """A physical CFS slot as "T1A".."T4D", from what logger.py recorded; None when nothing is loaded.

    Logs before 2026-12 hold only the letter of the first CFS unit ("A"); those are unit T1.
    """
    if not value or value == "None":
        return None
    value = str(value)
    return value if re.fullmatch(r"T[1-4][A-D]", value) else f"T1{value}" if re.fullmatch(r"[A-D]", value) else None


def slot_of(tool, slot_map=None):
    """The physical slot a filament prints from, when the mapping is known; else None.

    The G-code only names filaments (T0, T1...); the slot each one comes from is chosen in the
    send dialog and is not in the file. Guessing it from the last print's mapping was tried
    (2026-12-06, leave-one-out on 51 prints) and made predictions worse: the mapping changes
    from print to print. So before a print, slot-dependent times use the average slot.
    """
    return (slot_map or {}).get(str(tool))


def change_seconds(tool, profile, slot_map=None):
    """Hidden seconds of one filament change away from this filament.

    By the physical slot unloaded (tube length and the CFS unit differ per slot); else by filament
    number (logs from before slots were recorded); else the mean of the same CFS unit's slots
    (a second unit that was never measured gets no values of the first); else the mean of all.
    """
    hidden = profile.get("change_hidden", {})
    slot = slot_of(tool, slot_map)
    if slot in hidden:
        return hidden[slot]
    if slot is None and str(tool) in hidden:
        return hidden[str(tool)]
    same_unit = [v for k, v in hidden.items() if slot and k[:2] == slot[:2]]
    if same_unit:
        return statistics.mean(same_unit)
    return statistics.mean(hidden.values()) if hidden else 0.0


def base_hidden(lines, profile, slot_map=None):
    """Hidden seconds of the start and end sequences: by start sequence (else the mean of all),
    plus the offset of the slot the first filament loads from (a longer tube loads slower)."""
    known = profile.get("start_hidden", {})
    base = next((known[k] for k in start_keys(lines) if k in known), profile["base_hidden"])
    tool = first_tool(lines)
    slot = slot_of(tool, slot_map) if tool is not None else None
    return base + profile.get("start_slot", {}).get(slot, 0.0)


def read_rows(f):
    """Rows of a logger.py log, without broken ones.

    A row can be cut short: the temperature tower log (2026-10-08) has half a row at line 5634,
    probably from two loggers writing the same file at once.
    """
    for line in f:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            yield row


def measure(log_path):
    """Where one logged print spent time the simulation does not have.

    The print is split at the first and last layer change: the start and end sequences carry a
    fixed hidden time (plus an offset by the slot loaded first), the body carries hidden time per
    retraction, and filament changes are timed one by one, by the physical slot unloaded.
    """
    with open(log_path, encoding="utf-8") as f:
        header, *rows = list(read_rows(f)) or [None]
    if header is None:
        return None  # empty log
    started = next((i for i, r in enumerate(rows) if r["state"] == "printing"), None)
    if started is None:
        return None  # cancelled before the file started
    if rows[started]["total_duration"] > 30:
        return None  # the logger started mid-print (3DBenchy 2026-10-08 19:44): no start to time from
    # Preparation: from the first heater target (the firmware starts heating) to the file starting.
    # The printer clock restarts at a reboot; heater targets from before one belong to another session.
    since = max((i + 1 for i in range(started) if rows[i + 1]["eventtime"] < rows[i]["eventtime"]), default=0)
    heating = next((r for r in rows[since:started] if r["nozzle_target"] > 0 or r["bed_target"] > 0), None)
    prep = rows[started]["eventtime"] - heating["eventtime"] if heating else None
    # The print ends at the first "complete"; rows after it can be a second logger's copy of the same
    # print (temperature tower, 2026-10-08), with the clock going back.
    ended = next((i for i in range(started, len(rows)) if rows[i]["state"] != "printing"), len(rows) - 1)
    rows = rows[started:ended + 1]
    if rows[-1]["state"] != "complete" or any(r["state"] == "paused" or r["speed_factor"] != 1 for r in rows):
        return None  # cancelled, paused or sped up: not a clean measurement
    lines = (log_path.parent / header["gcode"]).read_bytes().split(b"\n")
    offsets = [0]
    for line in lines[:-1]:
        offsets.append(offsets[-1] + len(line) + 1)
    positions = [r["file_position"] for r in rows]

    def row_at(line_index):  # the first sample in which the G-code reader had got to this line
        return min(bisect.bisect_left(positions, offsets[line_index]), len(rows) - 1)

    def reached(line_index):  # printer clock when the G-code reader first got to this line
        return rows[row_at(line_index)]["eventtime"]

    slots = [cfs_slot(r.get("cfs_slot")) for r in rows]

    def loaded_before(line_index):  # the physical slot in the toolhead up to this line
        return next((s for s in reversed(slots[:row_at(line_index) + 1]) if s), None)

    layers = layer_lines(lines)
    if len(layers) < 2:
        return None  # another slicer, a test file or a one-layer print: no body to split off
    first, last = layers[0], layers[-1]
    sim_total, sim_first, sim_last = simulate(lines), simulate(lines[:first]), simulate(lines[:last])
    # Physical slots, from the samples: the G-code only names filaments (T0...), and logs from before
    # 2026-10-06 recorded no slot. Those keep the filament number as the key.
    start_slot = next((s for s in slots[:row_at(first) + 1] if s), None)
    by_slot, changes_actual, changes_sim = {}, 0.0, 0.0
    for start, end, unloaded in filament_changes(lines):
        actual = reached(end + 1) - reached(start)
        sim = sim_total - simulate(lines[:start] + lines[end + 1:])
        by_slot.setdefault(loaded_before(start) or str(unloaded), []).append(actual - sim)
        changes_actual += actual
        changes_sim += sim
    ends = (reached(first) - rows[0]["eventtime"] - sim_first) + (rows[-1]["eventtime"] - reached(last) - (sim_total - sim_last))
    body = (reached(last) - reached(first) - changes_actual) - (sim_last - sim_first - changes_sim)
    return {"by_slot": by_slot, "ends": ends, "body": body, "retractions": retractions(lines[first:last]),
            "changes": sum(len(v) for v in by_slot.values()), "prep": prep, "start": start_signature(lines),
            "start_keys": start_keys(lines), "start_slot": start_slot}


MIN_PRINTS = 3  # clean prints before a user's own measurements replace the shipped calibration
MIN_SLOT_PRINTS = 2  # prints that start from a slot before it gets its own start offset
MEASURE_VERSION = 4  # part of the measured.json key: a change to measure() re-measures every log
MIN_RETRACTION_PRINTS = 5  # the per-retraction fit is noisy on fewer
MIN_CHANGES = 6  # timed filament changes before the printer's own replace the shipped change times


def measured_logs(verbose=True):
    """measure() of every log, cached by file sizes in measured.json: a log is simulated once."""
    cache_path = DATA / "measured.json"
    try:
        cache = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    measured, fresh = [], {}
    for log_path in sorted((DATA / "logs").glob("*.jsonl")):
        gcode = log_path.with_suffix(".gcode")
        if not gcode.exists():
            continue
        key = f"{log_path.name}:{log_path.stat().st_size}:{gcode.stat().st_size}:{MEASURE_VERSION}"
        if key in cache:
            m = cache[key]
        else:
            try:
                m = measure(log_path)
            except (subprocess.CalledProcessError, json.JSONDecodeError, KeyError) as e:
                if verbose:
                    print(f"{log_path.name}: skipped, could not be measured ({type(e).__name__})")
                continue
            if verbose:
                print(f"{log_path.name}: {'skipped, not a clean print' if m is None else 'ok'}")
        fresh[key] = m
        if m is not None:
            measured.append(m)
    cache_path.write_text(json.dumps(fresh), encoding="utf-8")
    return measured


def start_times(measured):
    """Start-and-end hidden time per start sequence, and an offset per slot the first filament
    loaded from: ends = start_hidden[sequence] + start_slot[slot].

    A sequence is keyed twice: with the temperatures it heats to ("<macros> @220/55") and by its
    macros alone, for temperatures not printed yet. The times and the slot offsets are fitted
    together (alternating means, on the most specific key), since prints from one slot may mostly
    use one sequence. A slot needs MIN_SLOT_PRINTS prints for an offset; offsets average to zero
    over the prints that have one, so an unknown slot (offset 0) gets the average slot.
    """
    def keys(m):
        return m.get("start_keys") or [m["start"]]

    offset = {}
    for _ in range(20):
        by_key = {}
        for m in measured:
            by_key.setdefault(keys(m)[0], []).append(m["ends"] - offset.get(m.get("start_slot"), 0.0))
        start_hidden = {k: statistics.mean(v) for k, v in by_key.items()}
        by_slot = {}
        for m in measured:
            if m.get("start_slot"):
                by_slot.setdefault(m["start_slot"], []).append(m["ends"] - start_hidden[keys(m)[0]])
        offset = {k: statistics.mean(v) for k, v in by_slot.items() if len(v) >= MIN_SLOT_PRINTS}
        counted = [m["start_slot"] for m in measured if m.get("start_slot") in offset]
        if counted:
            centre = statistics.mean(offset[s] for s in counted)
            offset = {k: v - centre for k, v in offset.items()}
    by_macros = {}
    for m in measured:
        if len(keys(m)) > 1:
            by_macros.setdefault(keys(m)[1], []).append(m["ends"] - offset.get(m.get("start_slot"), 0.0))
    start_hidden.update({k: statistics.mean(v) for k, v in by_macros.items()})
    return ({k: round(v, 1) for k, v in sorted(start_hidden.items())},
            {k: round(v, 1) for k, v in sorted(offset.items())})


def calibrate(verbose=True):
    """Rebuild profile.json from the clean logs. Returns the profile, or None with too few prints.

    What the logs do not cover keeps the shipped value: a slot never unloaded mid-print, a start
    sequence never printed, the per-retraction time with fewer than MIN_RETRACTION_PRINTS prints.
    Change times are keyed by physical slot ("T1A"), or by filament number ("0") for logs that did
    not record slots.
    """
    measured = measured_logs(verbose)
    if len(measured) < MIN_PRINTS:
        if verbose:
            print(f"{len(measured)} clean print(s) logged; calibration starts at {MIN_PRINTS}. "
                  "Until then the shipped calibration is used.")
        return None
    shipped = RESOURCES / "profile.json"
    profile, by_slot, lead = fit(measured, json.loads(shipped.read_text()) if shipped.exists() else {})
    PROFILE.write_text(json.dumps(profile, indent=1) + "\n")
    if verbose:
        print(json.dumps(profile, indent=1))
        for slot, v in sorted(by_slot.items()):
            print(f"change away from slot {slot}: {statistics.mean(v) + lead:.1f} s hidden, spread {max(v) - min(v):.1f}, n={len(v)}")
        if by_slot:
            mean = statistics.mean(x for v in by_slot.values() for x in v) + lead
            print(f"slicer: set machine_load_filament_time + machine_unload_filament_time to {mean:.0f} s in total")
    return profile


def fit(measured, base):
    """(profile, change windows by slot, lead) from measured logs; base fills what they do not cover."""
    # Body hidden time = per_retraction * retractions + lead * filament changes, least squares.
    # lead is negative: the G-code reader runs about two seconds ahead of the nozzle when a
    # change starts, so each timed change window is that much too long and the body too short.
    rr = sum(m["retractions"] ** 2 for m in measured)
    rc = sum(m["retractions"] * m["changes"] for m in measured)
    cc = sum(m["changes"] ** 2 for m in measured)
    rb = sum(m["retractions"] * m["body"] for m in measured)
    cb = sum(m["changes"] * m["body"] for m in measured)
    det = rr * cc - rc * rc
    if det > 1e-9 * max(rr * cc, 1):
        per_retraction, lead = (rb * cc - cb * rc) / det, (cb * rr - rb * rc) / det
    else:  # only single-colour logs, or only one kind of print: no way to separate the two
        per_retraction, lead = (rb / rr if rr and not cc else 0.0), 0.0
    if sum(1 for m in measured if m["retractions"]) < MIN_RETRACTION_PRINTS and "retraction_hidden" in base:
        per_retraction = base["retraction_hidden"]
    by_slot = {}
    for m in measured:
        for slot, hidden in m["by_slot"].items():
            by_slot.setdefault(str(slot), []).extend(hidden)
    prep = [m["prep"] for m in measured if m["prep"] is not None]
    start_hidden, start_slot = start_times(measured)
    profile = {
        "base_hidden": round(statistics.mean(m["ends"] for m in measured), 1),  # a start sequence not seen yet
        "start_hidden": {**base.get("start_hidden", {}), **start_hidden},
        "start_slot": {**base.get("start_slot", {}), **start_slot},
        "retraction_hidden": round(per_retraction, 4),
        # The printer's own change times replace the shipped ones as a whole, once there are enough.
        # Merged, the shipped values would outlive every measurement: they are keyed by filament
        # number ("0"...), which a log that records slots never writes, and a prediction made before
        # the print (slot mapping unknown) looks that key up first.
        "change_hidden": ({slot: round(statistics.mean(v) + lead, 1) for slot, v in sorted(by_slot.items())}
                          if sum(len(v) for v in by_slot.values()) >= MIN_CHANGES else base.get("change_hidden", {})),
        # ponytail: median, so a printer left heating for half an hour does not move it. Preparation
        # depends on how cold the bed and nozzle start; model it on start temperature once there are
        # enough logs from both cold and hot starts.
        "prep": round(statistics.median(prep), 1) if prep else base.get("prep"),
        "prints": len(measured),
    }
    return profile, by_slot, lead


def hidden_time(lines, profile, slot_map=None):
    """(filament change count, their hidden seconds, hidden seconds of retractions) for these lines."""
    changes = filament_changes(lines)
    return (len(changes), sum(change_seconds(tool, profile, slot_map) for _, _, tool in changes),
            profile.get("retraction_hidden", 0.0) * retractions(lines))


def predict(lines, profile=None, slot_map=None):
    """Predicted seconds for G-code lines, from the file starting to the print ending.

    slot_map ({"0": "T1B", ...}) is the printer's filament-to-slot mapping, when known.
    """
    profile = profile or json.loads(PROFILE.read_text())
    changes, change_time, retraction_time = hidden_time(lines, profile, slot_map)
    sim = simulate(lines)
    base = base_hidden(lines, profile, slot_map)
    total = sim + change_time + retraction_time + base
    layers = layer_lines(lines)
    return {"total": total, "from_first_layer": total - (simulate(lines[:layers[0]]) if layers else 0.0),
            "motion": sim + retraction_time, "changes": changes, "change_hidden": change_time,
            "base_hidden": base, "prep": profile.get("prep"),
            "pauses": [bisect.bisect_right(layers, i) for i in pauses(lines)]}  # 1-based layer of each pause


def remaining(lines, line_index, total, profile=None):
    """Predicted seconds left when the printer is reading this line; total is predict()'s for the whole file."""
    profile = profile or json.loads(PROFILE.read_text())
    _, change_time, retraction_time = hidden_time(lines[:line_index], profile)
    # ponytail: re-simulates the part already printed on every call, and counts the whole start
    # and end hidden time as still ahead until the print finishes.
    return total - simulate(lines[:line_index]) - change_time - retraction_time


def post_process(path):
    """Rewrite the slicer's M73 progress lines and time header with k2eta's numbers, in place.

    klipper_estimator's own post-process writes M73 P with three decimals, which gives the
    simulated elapsed time at every M73 to better than 0.1 s; k2eta adds the hidden time that
    has passed by that line. It only recognises known slicers, so the header line is made to
    look like OrcaSlicer's in the temporary copy.
    """
    lines = path.read_bytes().split(b"\n")
    profile = json.loads(PROFILE.read_text())
    p = predict(lines, profile)
    expanded = [line for line in expand_arcs(gcode_only(lines)) if not line.startswith(b"M73 C")]  # Creality's layer marker, not progress
    orca = b"; generated by OrcaSlicer 2.3.0 on 2000-01-01 at 00:00:00"
    # Replace the slicer's own header line, never a move: gcode_only may have shifted the indexes.
    header = next((i for i, line in enumerate(expanded[:20]) if line.startswith(b"; generated by")), None)
    if header is None:
        expanded.insert(0, orca)
    else:
        expanded[header] = orca
    with tempfile.NamedTemporaryFile(suffix=".gcode", delete=False) as f:
        f.write(b"\n".join(expanded))
    try:
        run_estimator("--config_file", CONFIG, "post-process", f.name)
        fractions = [float(WORD.search(line[4:]).group(2)) / 100
                     for line in Path(f.name).read_bytes().split(b"\n") if line.startswith(b"M73 P")]
    finally:
        Path(f.name).unlink()
    per_retraction = profile.get("retraction_hidden", 0.0)
    sim_total = p["motion"] - per_retraction * retractions(lines)
    h, m, s = int(p["total"]) // 3600, int(p["total"]) % 3600 // 60, int(p["total"]) % 60
    slicer_style = (f"{h}h " if h else "") + f"{m}m {s}s"  # the slicer writes "25m 48s", "2h 5m 8s"
    changes = filament_changes(lines)
    # ponytail: the start and end sequences share base_hidden half and half; only their sum is measured.
    hidden, change_at, n_ret, k = p["base_hidden"] / 2, 0, 0, 0
    for i, line in enumerate(lines):
        if change_at < len(changes) and i > changes[change_at][1]:
            hidden += change_seconds(changes[change_at][2], profile)
            change_at += 1
        if line.startswith(b"G1 E-"):
            n_ret += 1
        cr = b"\r" if line.endswith(b"\r") else b""
        if line.startswith(b"M73 P"):
            elapsed = fractions[k] * sim_total + hidden + n_ret * per_retraction
            left = max(p["total"] - elapsed, 0.0)
            lines[i] = b"M73 P%d R%d" % (min(round(100 * elapsed / p["total"]), 100), round(left / 60)) + cr
            k += 1
        elif line.startswith(b"; estimated printing time (normal mode) = "):
            lines[i] = b"; estimated printing time (normal mode) = " + slicer_style.encode() + cr
    assert k == len(fractions), (k, len(fractions))
    new = b"\n".join(lines)
    # Already k2eta's numbers (only Creality's task-id stamp changed, or a second watcher): do not
    # touch the file. A write truncates it first, which breaks a send that is uploading it.
    p["rewritten"] = new != path.read_bytes()  # re-read: another watcher may have written it meanwhile
    if p["rewritten"]:
        path.write_bytes(new)
    # The slicer names the file with its own {print_time} before scripts run. PrusaSlicer/Orca let a
    # script pick the final name by writing it to "<gcode>.output_name"; untested in Creality Print.
    final = os.environ.get("SLIC3R_PP_OUTPUT_NAME")
    if final:
        renamed = re.sub(r"(\d+h)?(\d+m)?\d+s(?=\.gcode$)", slicer_style.replace(" ", ""), final, count=1)
        if renamed != final:
            Path(str(path) + ".output_name").write_text(renamed, encoding="utf-8")
    return p


def watch(folder=None, interval=0.5, stop=None):
    """Post-process every G-code Creality Print slices, so "send to printer" uploads k2eta's numbers.

    Creality Print's send dialog uploads the plate's temporary G-code as sliced and never runs
    the post-processing scripts (SendToPrinter.cpp: handle_send_gcode uses get_tmp_gcode_path()).
    Rewriting that temporary file in place works while the slicer is open, so this loop watches
    the slicer's temp folder and rewrites each new slice once it stops changing. Export still runs
    the script itself; post_process is idempotent, so a second pass changes nothing.

    Race: "send" first re-stamps the task-id line in that same file and uploads it at once, so the
    rewrite must land between the slice finishing and the click. With a 0.5 s poll it takes about
    1.5 s; a slice that is sent faster than that reaches the printer with the slicer's M73. The
    re-stamp is a change too, but post_process leaves a file that already carries k2eta's numbers
    untouched, so the upload is not truncated under the slicer. Before that, two watchers running
    at once rewrote each other's output every 1.4 s for hours and hung every send.
    """
    folder = Path(folder or Path(tempfile.gettempdir()) / "crealityprint_model")
    print(f"k2eta: watching {folder} for new slices")
    done, pending, told = {}, {}, False
    while not (stop and stop.is_set()):
        for path in folder.glob("*/*/Metadata/*.gcode"):
            try:
                stamp = (path.stat().st_mtime_ns, path.stat().st_size)
            except OSError:
                continue
            if done.get(path) == stamp:
                continue
            if pending.get(path) != stamp:  # changed since the last look: wait one more round
                pending[path] = stamp
                continue
            try:  # the simulation needs the printer's limits: no printer chosen yet, or it is off
                ready, reason = ensure_config(), "choose the printer on the page first; slices are left as they are"
            except Exception as e:
                ready, reason = False, f"could not read the printer's limits ({e}); trying again"
            if not ready:
                if told != reason:  # once, not every half second
                    print(f"k2eta: {reason}")
                    told = reason
                continue
            try:
                p = post_process(path)
                if p["rewritten"]:
                    print(f"{time.strftime('%H:%M:%S')} {path.parent.parent.name}: {hms(p['total'])}"
                          + (f", pause at layer {', '.join(map(str, p['pauses']))}" if p["pauses"] else ""))
            except PermissionError:  # the slicer still has it open: next round
                continue
            except Exception as e:  # a slice without M73, or half written: report, try again next round
                print(f"{time.strftime('%H:%M:%S')} {path.name}: {e}")
                continue
            done[path] = (path.stat().st_mtime_ns, path.stat().st_size)  # after our own write; a later change is a new stamp
            pending.pop(path, None)
        if stop:
            stop.wait(interval)
        else:
            time.sleep(interval)


def hms(seconds):
    return f"{int(seconds) // 3600}h {int(seconds) % 3600 // 60:02d}m {int(seconds) % 60:02d}s"


USAGE = """k2eta {version}: print-time prediction for the Creality K2 with CFS

  k2eta                         run in the background: tray icon, page, logger, slice watcher
  k2eta predict <file.gcode>    predicted duration and finish time
  k2eta calibrate               learn the profile from the logged prints
  k2eta post-process <file>     rewrite M73 and the time header in place (slicer script)
  k2eta watch                   rewrite every slice Creality Print makes (the app does this too)

Data: {data}"""


def main():
    ensure_data()
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help", "help"):
        print(USAGE.format(version=__version__, data=DATA))
    elif sys.argv[1] in ("-V", "--version"):
        print(__version__)
    elif sys.argv[1] == "calibrate":
        calibrate()
    elif sys.argv[1] == "watch":
        watch(*sys.argv[2:3])
    elif sys.argv[1] == "post-process" or (len(sys.argv) == 2 and Path(sys.argv[1]).is_file()):  # a slicer may pass only the path
        ensure_config()
        p = post_process(Path(sys.argv[-1]))
        print(f"k2eta: M73 and time header rewritten, {hms(p['total'])} from file start to end")
    elif sys.argv[1] == "predict" and len(sys.argv) > 2:
        if not ensure_config():
            sys.exit("k2eta: no printer chosen yet. Run the app once and choose it on the page,\n"
                     f"or put {{\"printer\": \"<printer-ip>\"}} in {SETTINGS}")
        p = predict(Path(sys.argv[2]).read_bytes().split(b"\n"))
        if p["pauses"]:
            print(f"pauses in the file:       layer {', '.join(map(str, p['pauses']))}: the print waits for you there; that time is not included")
        print(f"file start to end:       {hms(p['total'])}  ({p['total']:.0f} s)")
        print(f"first layer to end:      {hms(p['from_first_layer'])}")
        print(f"filament changes:        {p['changes']}, {p['change_hidden']:.0f} s of CFS time the G-code does not show")
        print(f"finish if started now:   {time.strftime('%a %Y-%m-%d %H:%M', time.localtime(time.time() + p['total']))}"
              "  (plus heating and levelling before the file starts)")
    else:
        sys.exit(USAGE.format(version=__version__, data=DATA))


def run_cli():
    """main() with a log of any failure: a slicer only shows "script failed"."""
    try:
        main()
    except Exception:
        import traceback
        DATA.mkdir(parents=True, exist_ok=True)
        (DATA / "post-process.log").open("a", encoding="utf-8").write(
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} {sys.argv[1:]}\n{traceback.format_exc()}\n")
        raise


if __name__ == "__main__":
    if sys.stdout is None:  # started by pythonw (no window): keep the output in a file
        DATA.mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(DATA / "k2eta.log", "a", buffering=1, encoding="utf-8")
    run_cli()
