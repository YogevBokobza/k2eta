# k2eta

**Print times you can plan around, for the Creality K2 with CFS.**

Creality Print's estimate for the K2 is usually about 6% short, and on a short print it can be
a quarter short. k2eta predicts the real time from the sliced file, usually within
half a percent, and puts that number on the printer's screen.

[עברית](README.he.md)

![The k2eta page: live status, a prediction with its breakdown, and the accuracy of past prints](docs/images/page-en.png)

## How accurate

Measured on a K2 Plus with CFS, from the file starting to the print ending:

| | k2eta | Creality Print |
|---|---|---|
| 13 predictions written down before printing | all within 0.7% | 3–11% short, where recorded |
| 53 logged prints with no pause or speed change | 49 within 2%, median error 0.3% | median 6% short, up to 26% |

The slicer can't see time that happens inside the firmware: the start and end sequences,
every CFS cut, retract and load, and the motion limits the printer actually uses. k2eta
simulates every move with your printer's own limits, then adds that hidden time as measured on
real prints. The [development notes](docs/DEVELOPMENT.md) list every test, including the one
prediction that missed (7% over, before the arc fix) and the four logged prints outside 2%.

## What you get

- **The right time on the printer.** Slice and send from Creality Print as usual. The printer's
  screen and Fluidd count down from k2eta's time instead of the slicer's.
- **A page on your computer.** A live countdown with the clock time the print will finish,
  a prediction for any file before you print it, and how far off each past print was.
- **It learns your printer.** Every print is logged. After three clean prints, k2eta
  recalibrates on its own, and it keeps doing so after each one.
- **It stays out of the way.** k2eta runs in the tray, starts with Windows, and tells you when a
  print is done. It only reads from the printer: nothing is installed on it, and nothing is sent
  to it.

## Install

1. Download `k2eta-setup-<version>.exe` from [Releases](https://github.com/YogevBokobza/k2eta/releases/latest)
   and run it. No administrator rights are needed.
2. Windows may warn that the app is from an unknown publisher (the installer isn't code-signed).
   Choose **More info → Run anyway**.
3. The page opens and looks for your printer on the network. Click **Use** next to it, or type
   its IP address, which the printer's network settings show.

That's it. From then on, k2eta starts when you log in to Windows.

**Requirements:** Windows 10 or 11, Creality Print, and the computer and printer on the same
network. k2eta talks to the printer through Moonraker on port 7125. To check that the port is
open, open `http://<printer-ip>:7125/server/info` in a browser; it should show a short JSON reply.

## Using it

- **Sending prints:** nothing changes. k2eta rewrites each slice in the second after Creality
  Print finishes it, so wait a moment between **Slice** and **Send**. A file sent faster than
  that keeps the slicer's numbers. The file name on the printer still shows the slicer's time;
  Creality Print sets the name itself.
- **The tray icon:** hover over it to see what the printer is doing and when it will finish.
  Right-click for the page, **Start with Windows**, the data folder, and **Quit**.
- **Pauses:** if a file has a pause (filament swap, `M600`), the page says at which layer. The
  time you wait there is not included in the prediction.
- **Export instead of Send:** add k2eta as a post-processing script in Creality Print
  (process preset → Others → Post-processing scripts):

  ```
  "C:\Users\<you>\AppData\Local\Programs\k2eta\k2eta.exe" post-process
  ```

  OrcaSlicer has the same setting (not tested).

## Good to know

- k2eta has been tested on one K2 Plus with CFS, with PLA and PETG, sliced in Creality Print 7.2
  and 7.3. Other K2 models should work. It starts from this printer's calibration, so the first
  few predictions on another printer may be off by a little more, until its own prints replace it.
  What differs between setups is measured on yours: the printer's motion limits from the first
  print; the start time (it depends on the temperatures and on the CFS slot, since tubes differ
  in length) and the time of each CFS change, per slot and per CFS unit, from your own prints.
- Your data stays on your computer, in `%LOCALAPPDATA%\k2eta`: the print logs, the calibration,
  the printer address. k2eta sends no telemetry and needs no internet connection.
- The page is only reachable from your own computer (`127.0.0.1:8125`).
- Uninstalling (Windows Settings → Apps) keeps the data folder. Delete it by hand if you want
  it gone.

## Advanced

<details>
<summary>Command line</summary>

The installed app includes `k2eta-cli.exe`, next to `k2eta.exe`:

```
k2eta-cli predict part.gcode      predicted time and finish time for a file
k2eta-cli calibrate               recalibrate now on every logged print
k2eta-cli post-process part.gcode rewrite the file's progress lines and time header
```

</details>

<details>
<summary>Run from source</summary>

Python 3.12:

```powershell
git clone https://github.com/YogevBokobza/k2eta
cd k2eta
py -3.12 -m pip install pystray pillow
py -3.12 app.py                      # the tray app; or web.py, logger.py <ip>, k2eta.py predict <file>
py -3.12 -m unittest discover tests
.\packaging\build.ps1                # the app and, with Inno Setup 6, the installer
```

Run from a checkout, k2eta keeps its data in the checkout folder. Set `K2ETA_DATA` to use
another folder.

</details>

<details>
<summary>Home server (Docker)</summary>

The page and the logger also run on a Linux server, from a checkout. Put a `.env` next to
`docker-compose.yml`:

```
PRINTER=192.168.1.50
K2ETA_HOSTS=192.168.1.10:8125
```

`K2ETA_HOSTS` lists the addresses browsers use to reach the server. Run `docker compose up -d`,
then open `http://192.168.1.10:8125`. The page has no login, so keep it on your home network.
The slice watcher needs Creality Print on the same machine, so it does not run there.

</details>

## Help wanted

All the hidden-time measurements so far come from one printer. If you run k2eta on another K2,
your logs make it better for everyone. Open an issue and attach a few files from
`%LOCALAPPDATA%\k2eta\logs`: each print has a `.jsonl` log and its `.gcode`.

## Credits

k2eta simulates moves with [klipper_estimator](https://github.com/Annex-Engineering/klipper_estimator),
which ships inside the app. MIT licence.
