# k2eta

Print-time prediction for the Creality K2 Plus with CFS, from sliced G-code, calibrated on logs
of your own prints. The printer stays read-only: nothing is installed on it and no G-code is
sent to it.

On the printer this was built on, eleven calibrated prints and nine predictions registered
before printing all landed within ±0.4 % of the real time (file start to print end), where the
slicer's own estimate was 3–8 % short.

## What it does

- `k2eta.py predict <file.gcode>`: duration from the file starting to the print ending, the
  CFS time the G-code does not show, slicer pauses in the file, and the finish clock time.
- `k2eta.py post-process <file.gcode>`: rewrites the slicer's `M73` progress lines and the
  `; estimated printing time` header in place, so the printer screen and Fluidd show these
  numbers. Works as a Creality Print / OrcaSlicer post-processing script.
- `k2eta.py watch`: rewrites every slice Creality Print makes in its temp folder, because the
  slicer's "send to printer" uploads that file as sliced and skips post-processing scripts.
- `logger.py <moonraker url>`: samples the printer every 0.5 s and writes one log per print.
- `k2eta.py calibrate`: rebuilds `profile.json` from every clean log (no pause, no speed change).
- `web.py [port] [--no-browser]`: local page (English and Hebrew) with prediction, live ETA,
  and the accuracy history. Default http://127.0.0.1:8125.

## How it works

```text
predicted = simulation + base_hidden + retraction_hidden * retractions + sum(change_hidden[slot unloaded])
```

- **Simulation:** [klipper_estimator](https://github.com/Annex-Engineering/klipper_estimator)
  (downloaded to `bin/` on first use) with the printer's motion limits from Moonraker
  (`k2.json`). G2/G3 arcs are first expanded the way Creality's `gcode_arcs` does it (chord
  tolerance, segment length clamped), which klipper_estimator gets wrong by several percent on
  arc-fitted G-code.
- **Hidden time**, measured from the logs: the start and end sequences (`base_hidden`), a
  small cost per retraction, and the CFS cut, retract and load per filament change, keyed by
  the slot being unloaded.

`STATUS.md` has the evidence table, the measured behaviour of pauses, and the open gaps.

## Setup (Windows)

Requirements: Python 3.12 (`py -3.12`), a K2 Plus reachable over Moonraker (port 7125).

```powershell
cd k2eta
py -3.12 logger.py http://<printer-ip>:7125      # leave running during prints
py -3.12 k2eta.py calibrate                      # after a few clean prints
py -3.12 k2eta.py predict path\to\file.gcode
```

`profile.json` ships with this printer's calibration; your logger replaces it with yours.

### Numbers on the printer screen

Build the one-file executable and add it as a post-processing script:

```powershell
py -3.12 -m pip install pyinstaller
py -3.12 -m PyInstaller --onefile --name k2eta --distpath . k2eta.py
```

Creality Print → process preset → Others → Post-processing scripts:

```
"D:\Projects\k2eta\k2eta.exe" post-process
```

That covers Export. For "send to printer" run the watcher (`k2eta.py watch`), or let
`background.ps1 enable` start the watcher and the logger at logon without a window
(`status`, `start`, `stop`, `disable` likewise). Output goes to `k2eta.log` and `logger.log`.

## Server (Docker)

The page and the logger also run on a Linux server, from a checkout of this repo. Put a `.env`
next to `docker-compose.yml`:

```
PRINTER=http://192.168.1.50:7125
K2ETA_HOSTS=192.168.1.10:8125
```

`K2ETA_HOSTS` is how browsers reach the server (comma-separated). Then `docker compose up -d` and
open http://192.168.1.10:8125. Calibrate with `docker compose run --rm web python k2eta.py calibrate`.
The page has no login: keep it on the LAN.

## Tests

```powershell
py -3.12 -m unittest discover tests
```

## Status

Measured on one printer (K2 Plus + CFS, Creality Print 7.2, PLA) and on Windows only. See
`STATUS.md` for what is verified, what is a plain mean, and what is next.

MIT licence.
