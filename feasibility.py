"""Phase 1 feasibility check: klipper_estimator vs the print time Moonraker recorded.

Read-only against the printer. Usage: py -3.12 feasibility.py http://<printer-ip>:7125
"""
import json
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

HERE = Path(__file__).parent
ESTIMATOR = HERE / "bin" / "klipper_estimator.exe"
# Firmware-side CFS operations (prepare, cut, retract, load, ...): no time in the G-code itself.
CFS_OP = re.compile(rb"^M8200 ([A-Z])", re.M)


def get(url):
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.read()


def main(base):
    config = HERE / "k2.json"
    with config.open("wb") as f:
        subprocess.run([ESTIMATOR, "--config_moonraker_url", base, "dump-config"], stdout=f, check=True)

    jobs = json.loads(get(f"{base}/server/history/list?limit=50&order=desc"))["result"]["jobs"]
    rows, seen = [], set()
    for job in jobs:
        name = job["filename"]
        # A re-sliced upload overwrites the file, so only the newest job per name matches it.
        if job["status"] != "completed" or not job.get("exists") or name in seen:
            continue
        seen.add(name)
        gcode = get(f"{base}/server/files/gcodes/{urllib.parse.quote(name)}")
        if job["metadata"].get("size") not in (None, len(gcode)):
            continue
        with tempfile.NamedTemporaryFile(suffix=".gcode", delete=False) as f:
            f.write(gcode)
        try:
            out = subprocess.run([ESTIMATOR, "--config_file", config, "estimate", "--format", "json", f.name],
                                 capture_output=True, check=True).stdout
        finally:
            Path(f.name).unlink()
        simulated = sum(s["total_time"] for s in json.loads(out)["sequences"])
        ops = Counter(m.decode() for m in CFS_OP.findall(gcode))
        rows.append((name, job["print_duration"], job["metadata"].get("estimated_time") or 0, simulated, ops))

    print(f"{'file':<42}{'actual':>8}{'slicer':>8}{'sim':>8}{'gap':>7}{'gap%':>7}  CFS ops")
    for name, actual, slicer, simulated, ops in rows:
        gap = actual - simulated
        print(f"{name[:40]:<42}{actual:>8.0f}{slicer:>8.0f}{simulated:>8.0f}{gap:>7.0f}{100 * gap / actual:>6.1f}%  "
              + " ".join(f"{k}{v}" for k, v in sorted(ops.items())))


if __name__ == "__main__":
    main(sys.argv[1].rstrip("/"))
