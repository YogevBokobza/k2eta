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

HERE = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent  # k2eta.exe lives in this folder
PROFILE = HERE / "profile.json"
CONFIG = HERE / "k2.json"
ARCS = HERE / "arcs.json"
ESTIMATOR_VERSION = "v3.7.3"
CHANGE_START = b"; CP TOOLCHANGE START"
CHANGE_END = b"M8200 O"  # the CFS hands the nozzle back to the print


def estimator():
    """Path of the klipper_estimator binary, downloaded on first use."""
    asset = {"win32": "klipper_estimator.exe", "darwin": "klipper_estimator_osx"}.get(sys.platform, "klipper_estimator_linux")
    path = HERE / "bin" / asset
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
    with CONFIG.open("wb") as f:
        subprocess.run([estimator(), "--config_moonraker_url", base, "dump-config"], stdout=f, check=True)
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


def base_hidden(lines, profile):
    """Hidden seconds of the start and end sequences: by start sequence, else the mean of all."""
    return profile.get("start_hidden", {}).get(start_signature(lines), profile["base_hidden"])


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
    fixed hidden time, the body carries hidden time per retraction, and filament changes are
    timed one by one, by the slot unloaded.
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

    def reached(line_index):  # printer clock when the G-code reader first got to this line
        return rows[min(bisect.bisect_left(positions, offsets[line_index]), len(rows) - 1)]["eventtime"]

    layers = layer_lines(lines)
    if len(layers) < 2:
        return None  # another slicer, a test file or a one-layer print: no body to split off
    first, last = layers[0], layers[-1]
    sim_total, sim_first, sim_last = simulate(lines), simulate(lines[:first]), simulate(lines[:last])
    by_slot, changes_actual, changes_sim = {}, 0.0, 0.0
    for start, end, slot in filament_changes(lines):
        actual = reached(end + 1) - reached(start)
        sim = sim_total - simulate(lines[:start] + lines[end + 1:])
        by_slot.setdefault(slot, []).append(actual - sim)
        changes_actual += actual
        changes_sim += sim
    ends = (reached(first) - rows[0]["eventtime"] - sim_first) + (rows[-1]["eventtime"] - reached(last) - (sim_total - sim_last))
    body = (reached(last) - reached(first) - changes_actual) - (sim_last - sim_first - changes_sim)
    return {"by_slot": by_slot, "ends": ends, "body": body, "retractions": retractions(lines[first:last]),
            "changes": sum(len(v) for v in by_slot.values()), "prep": prep, "start": start_signature(lines)}


def calibrate():
    measured = []
    for log_path in sorted((HERE / "logs").glob("*.jsonl")):
        if not log_path.with_suffix(".gcode").exists():
            continue
        try:
            m = measure(log_path)
        except (subprocess.CalledProcessError, json.JSONDecodeError, KeyError) as e:
            print(f"{log_path.name}: skipped, could not be measured ({type(e).__name__})")
            continue
        print(f"{log_path.name}: {'skipped, not a clean print' if m is None else 'ok'}")
        if m is not None:
            measured.append(m)
    if not measured:
        sys.exit("no clean logs in logs/")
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
    by_slot = {}
    for m in measured:
        for slot, hidden in m["by_slot"].items():
            by_slot.setdefault(slot, []).extend(hidden)
    prep = [m["prep"] for m in measured if m["prep"] is not None]
    by_start = {}
    for m in measured:
        by_start.setdefault(m["start"], []).append(m["ends"])
    profile = {
        "base_hidden": round(statistics.mean(m["ends"] for m in measured), 1),  # a start sequence not seen yet
        "start_hidden": {start: round(statistics.mean(v), 1) for start, v in sorted(by_start.items())},
        "retraction_hidden": round(per_retraction, 4),
        "change_hidden": {str(slot): round(statistics.mean(v) + lead, 1) for slot, v in sorted(by_slot.items())},
        # ponytail: median, so a printer left heating for half an hour does not move it. Preparation
        # depends on how cold the bed and nozzle start; model it on start temperature once there are
        # enough logs from both cold and hot starts.
        "prep": round(statistics.median(prep), 1) if prep else None,
        "prints": len(measured),
    }
    PROFILE.write_text(json.dumps(profile, indent=1) + "\n")
    print(json.dumps(profile, indent=1))
    for slot, v in sorted(by_slot.items()):
        print(f"change away from slot {slot}: {statistics.mean(v) + lead:.1f} s hidden, spread {max(v) - min(v):.1f}, n={len(v)}")
    if by_slot:
        mean = statistics.mean(x for v in by_slot.values() for x in v) + lead
        print(f"slicer: set machine_load_filament_time + machine_unload_filament_time to {mean:.0f} s in total")


def hidden_time(lines, profile):
    """(filament change count, their hidden seconds, hidden seconds of retractions) for these lines."""
    hidden = profile["change_hidden"]
    fallback = statistics.mean(hidden.values()) if hidden else 0.0  # a slot never calibrated
    changes = filament_changes(lines)
    return (len(changes), sum(hidden.get(str(slot), fallback) for _, _, slot in changes),
            profile.get("retraction_hidden", 0.0) * retractions(lines))


def predict(lines, profile=None):
    """Predicted seconds for G-code lines, from the file starting to the print ending."""
    profile = profile or json.loads(PROFILE.read_text())
    changes, change_time, retraction_time = hidden_time(lines, profile)
    sim = simulate(lines)
    base = base_hidden(lines, profile)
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
    fallback = statistics.mean(profile["change_hidden"].values()) if profile["change_hidden"] else 0.0  # as hidden_time
    for i, line in enumerate(lines):
        if change_at < len(changes) and i > changes[change_at][1]:
            hidden += profile["change_hidden"].get(str(changes[change_at][2]), fallback)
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


def watch(folder=None, interval=0.5):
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
    print(f"k2eta: watching {folder} for new slices (Ctrl+C to stop)")
    done, pending = {}, {}
    while True:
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
        time.sleep(interval)


def hms(seconds):
    return f"{int(seconds) // 3600}h {int(seconds) % 3600 // 60:02d}m {int(seconds) % 60:02d}s"


def main():
    if sys.argv[1] == "calibrate":
        calibrate()
    elif sys.argv[1] == "watch":
        watch(*sys.argv[2:3])
    elif sys.argv[1] == "post-process" or len(sys.argv) == 2:  # a slicer may pass only the G-code path
        p = post_process(Path(sys.argv[-1]))
        print(f"k2eta: M73 and time header rewritten, {hms(p['total'])} from file start to end")
    else:
        p = predict(Path(sys.argv[2]).read_bytes().split(b"\n"))
        if p["pauses"]:
            print(f"pauses in the file:       layer {', '.join(map(str, p['pauses']))}: the print waits for you there; that time is not included")
        print(f"file start to end:       {hms(p['total'])}  ({p['total']:.0f} s)")
        print(f"first layer to end:      {hms(p['from_first_layer'])}")
        print(f"filament changes:        {p['changes']}, {p['change_hidden']:.0f} s of CFS time the G-code does not show")
        print(f"finish if started now:   {time.strftime('%a %Y-%m-%d %H:%M', time.localtime(time.time() + p['total']))}"
              "  (plus heating and levelling before the file starts)")


if __name__ == "__main__":
    if sys.stdout is None:  # started by pythonw (scheduled task, no window): keep the output in a file
        sys.stdout = sys.stderr = open(Path(__file__).parent / "k2eta.log", "a", buffering=1, encoding="utf-8")
    try:
        main()
    except Exception:  # the slicer only shows "script failed": keep the reason next to the exe
        import traceback
        (HERE / "post-process.log").open("a", encoding="utf-8").write(
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} {sys.argv[1:]}\n{traceback.format_exc()}\n")
        raise
