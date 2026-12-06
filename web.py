"""Local web page for k2eta: predict a print, follow it live, see past accuracy.

The k2eta app serves it in the background; on its own:
    py -3.12 web.py [port=8125] [--no-browser]   then open http://127.0.0.1:8125
Read-only against the printer. Serves only this computer (binds 127.0.0.1), unless K2ETA_HOSTS
lists the Host values other machines reach it by (e.g. 192.168.1.10:8125,nas.lan:8125): then it
binds every interface and accepts those too. No login: keep it on the LAN.
"""
import bisect
import concurrent.futures
import ipaddress
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import k2eta

cache = {}  # (printer, file name, size, modified) -> G-code lines and its prediction
RESIMULATE = 10  # seconds between simulations of the running print; in between the page counts down
analysing = threading.Lock()  # the page asks for the live state and a prediction at once: simulate once
last_remaining = {}  # printer -> (file name, time computed, seconds left)
resumed = {}  # printer -> (last state seen, time the print resumed)
RESUME_OVERHEAD = 60  # s: after Resume the firmware reheats, purges and wipes before moving (measured 2026-10-07)
HOSTS = [h.strip() for h in os.environ.get("K2ETA_HOSTS", "").split(",") if h.strip()]


moonraker = k2eta.moonraker


def get_json(url):
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.loads(r.read())["result"]


UNITS = {"d": 86400, "h": 3600, "m": 60, "s": 1}


def slicer_estimate(lines, name=None):
    """Seconds the slicer estimated, or None.

    Creality Print's "send" names the file <object>_<filament>_<slicer time>.gcode. That name keeps
    the slicer's own time after the watcher rewrote the header with k2eta's, so it comes first.
    """
    m = re.search(r"_((?:\d+d)?(?:\d+h)?(?:\d+m)?\d+s)\.gcode$", name or "")
    if m:
        return sum(int(n) * UNITS[u] for n, u in re.findall(r"(\d+)([dhms])", m.group(1)))
    for line in lines[:400] + lines[-4000:]:
        m = re.match(rb"; estimated printing time \(normal mode\) = (.*)", line)
        if m:
            units = {b"d": 86400, b"h": 3600, b"m": 60, b"s": 1}
            return sum(int(n) * units[u] for n, u in re.findall(rb"(\d+)([dhms])", m.group(1)))
    return None


def analysed(printer, name):
    """G-code lines, line offsets and prediction of a file on the printer, cached until it changes."""
    base = moonraker(printer)
    meta = get_json(f"{base}/server/files/metadata?filename={urllib.parse.quote(name)}")
    key = (base, name, meta["size"], meta["modified"], k2eta.PROFILE.stat().st_mtime)
    with analysing:
        if key in cache:
            return cache[key]
        k2eta.ensure_config(printer)
        with urllib.request.urlopen(f"{base}/server/files/gcodes/{urllib.parse.quote(name)}", timeout=120) as r:
            cache[key] = analyse(r.read(), name)
        # The slicer embeds preview images; Moonraker extracts them next to the G-code.
        thumbs = meta.get("thumbnails") or []
        if thumbs:
            folder = name.rsplit("/", 1)[0] + "/" if "/" in name else ""
            best = max(thumbs, key=lambda t: t["width"])["relative_path"]
            cache[key]["thumbnail"] = f"{base}/server/files/gcodes/{urllib.parse.quote(folder + best)}"
    return cache[key]


def analyse(gcode, name=None):
    lines = gcode.split(b"\n")
    offsets = [0]
    for line in lines[:-1]:
        offsets.append(offsets[-1] + len(line) + 1)
    return {"lines": lines, "offsets": offsets, "slicer": slicer_estimate(lines, name),
            "layers": [i for i, line in enumerate(lines) if line.startswith(b";LAYER_CHANGE")],
            "prediction": k2eta.predict(lines)}


def files(printer):
    listing = get_json(f"{moonraker(printer)}/server/files/list?root=gcodes")
    newest = sorted(listing, key=lambda f: -f["modified"])[:30]
    return [{"name": f["path"], "size": f["size"], "modified": f["modified"]} for f in newest]


def live(printer):
    base = moonraker(printer)
    s = get_json(f"{base}/printer/objects/query?print_stats&virtual_sdcard=file_position"
                 "&extruder=temperature,target&heater_bed=temperature,target&idle_timeout=state")["status"]
    stats = s["print_stats"]
    out = {"state": stats["state"], "filename": stats["filename"], "elapsed": stats["total_duration"],
           "nozzle": s["extruder"], "bed": s["heater_bed"]}
    if stats["state"] == "standby" and s["idle_timeout"]["state"] == "Printing" and s["heater_bed"]["target"] > 0:
        out["state"] = "preparing"  # the firmware heats and levels before it starts the file
    if stats["state"] in ("printing", "paused"):
        a = analysed(printer, stats["filename"])
        line = bisect.bisect_right(a["offsets"], s["virtual_sdcard"]["file_position"]) - 1
        name, at, left = last_remaining.get(base, (None, 0, 0))
        if name != stats["filename"] or time.time() - at >= RESIMULATE:
            at = time.time()
            left = k2eta.remaining(a["lines"], line, a["prediction"]["total"])
            last_remaining[base] = (stats["filename"], at, left)
        prev_state, resumed_at = resumed.get(base, (None, 0))
        if prev_state == "paused" and stats["state"] == "printing":
            resumed_at = time.time()
        resumed[base] = (stats["state"], resumed_at)
        restart = max(0.0, RESUME_OVERHEAD - (time.time() - resumed_at))  # reheat, purge and wipe still ahead
        if stats["state"] == "paused":
            left += RESUME_OVERHEAD  # the wait itself is the user's; the restart is not
        elif restart == 0:
            left = max(0, left - (time.time() - at))
        else:
            left += restart
        layer = bisect.bisect_right(a["layers"], line)
        out.update(remaining=left, finish=time.time() + left, total=a["prediction"]["total"],
                   layer=layer, layers=len(a["layers"]), thumbnail=a.get("thumbnail"),
                   pauses_ahead=[n for n in a["prediction"]["pauses"] if n > layer])
    return out


def history():
    """Predicted (with today's profile) against actual, for every logged print that completed."""
    rows = []
    profile_key = k2eta.PROFILE.stat().st_mtime
    for log in sorted((k2eta.DATA / "logs").glob("*.jsonl"), reverse=True):
        gcode = log.with_suffix(".gcode")
        lines = log.read_text(encoding="utf-8").splitlines()
        try:
            header, last = json.loads(lines[0]), json.loads(lines[-1])
        except (IndexError, json.JSONDecodeError):
            continue  # empty, or the logger is writing it right now
        if last.get("state") != "complete" or not gcode.exists():
            continue
        key = (log.name, profile_key)
        if key not in cache:
            try:
                a = analyse(gcode.read_bytes(), header["filename"])
            except Exception as e:  # one unreadable file must not empty the table
                print(f"history: {log.name}: {e}")
                continue
            cache[key] = {"prediction": a["prediction"], "slicer": a["slicer"]}  # not the G-code lines
        a = cache[key]
        text = "\n".join(lines)  # a pause or a speed change puts time in "actual" that no file shows
        disturbed = '"state": "paused"' in text or re.search(r'"speed_factor": (?!1\.0[,}])', text) is not None
        rows.append({"name": header["filename"], "ended": last["t"], "actual": last["total_duration"], "disturbed": disturbed,
                     "predicted": a["prediction"]["total"], "slicer": a["slicer"]})
    return rows


def local_networks():
    """The /24 networks this computer is on (private addresses only)."""
    addresses = set()
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # picks the interface of the default route; sends nothing
            addresses.add(s.getsockname()[0])
    except OSError:
        pass
    try:
        addresses.update(a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET))
    except OSError:
        pass
    return {ipaddress.ip_network(f"{a}/24", strict=False) for a in addresses
            if ipaddress.ip_address(a).is_private and not ipaddress.ip_address(a).is_loopback}


def discover():
    """Moonraker printers on the local networks: [{"address", "name"}]. Takes a few seconds."""
    def probe(host):
        try:
            with urllib.request.urlopen(f"http://{host}:7125/printer/info", timeout=0.8) as r:
                info = json.loads(r.read())["result"]
            return {"address": str(host), "name": info.get("hostname") or str(host)}
        except Exception:
            return None
    hosts = [h for net in local_networks() for h in net.hosts()]
    with concurrent.futures.ThreadPoolExecutor(64) as pool:
        return [p for p in pool.map(probe, hosts) if p]


class Handler(BaseHTTPRequestHandler):
    def reply(self, body, content_type="application/json", status=200):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:  # the page was reloaded or closed while a simulation ran
            pass

    def handle_api(self, compute):
        try:
            result = compute()
        except Exception as e:  # a printer that is off or a bad file must reach the page as a message
            return self.reply({"error": f"{type(e).__name__}: {e}"}, status=502)
        self.reply(result)

    def local(self):  # a page on another site can aim the browser at 127.0.0.1: Host catches DNS rebinding, Sec-Fetch-Site a plain cross-site request
        port = self.server.server_port
        return (self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}", *HOSTS)
                and self.headers.get("Sec-Fetch-Site", "same-origin") in ("same-origin", "none"))

    def do_GET(self):
        if not self.local():
            return self.reply({"error": "forbidden"}, status=403)
        url = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        if url.path == "/":
            self.reply((k2eta.RESOURCES / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif url.path == "/api/settings":
            self.reply({"printer": k2eta.load_settings().get("printer", ""), "version": k2eta.__version__})
        elif url.path == "/api/discover":
            self.handle_api(discover)
        elif url.path == "/api/files":
            self.handle_api(lambda: files(q["printer"]))
        elif url.path == "/api/predict":
            self.handle_api(lambda: {k: v for k, v in analysed(q["printer"], q["file"]).items()
                                     if k in ("prediction", "slicer", "thumbnail")})
        elif url.path == "/api/live":
            self.handle_api(lambda: live(q["printer"]))
        elif url.path == "/api/history":
            self.handle_api(history)
        else:
            self.reply({"error": "not found"}, status=404)

    def do_POST(self):  # a G-code file dropped on the page, or the printer chosen
        if not self.local():
            return self.reply({"error": "forbidden"}, status=403)
        if self.path == "/api/settings":
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
            return self.handle_api(lambda: {"printer": k2eta.save_settings(printer=str(body.get("printer", "")).strip())["printer"]})
        if self.path != "/api/predict":
            return self.reply({"error": "not found"}, status=404)
        gcode = self.rfile.read(int(self.headers["Content-Length"]))
        self.handle_api(lambda: {k: v for k, v in analyse(gcode).items() if k in ("prediction", "slicer")})

    def log_message(self, *args):  # the page polls every few seconds; keep the terminal quiet
        pass


def server(port=8125):
    """The page's HTTP server, bound but not yet serving."""
    return ThreadingHTTPServer(("0.0.0.0" if HOSTS else "127.0.0.1", port), Handler)


if __name__ == "__main__":
    k2eta.ensure_data()
    port = next((int(a) for a in sys.argv[1:] if a.isdigit()), 8125)
    server = server(port)
    print(f"k2eta on http://127.0.0.1:{port}  (Ctrl+C to stop)")
    if "--no-browser" not in sys.argv:
        webbrowser.open(f"http://127.0.0.1:{port}")
    server.serve_forever()
