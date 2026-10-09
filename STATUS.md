# k2eta status (updated 2026-10-08 19:30)

Read this first in a new session. k2eta predicts print time on the Creality K2 Plus + CFS
from sliced G-code. Repo: https://github.com/YogevBokobza/k2eta (MIT), local checkout
`D:\Projects\k2eta`. It grew inside https://github.com/YogevBokobza/3dPrintAI (PR #1, merged
2026-10-07) and moved here the same day; the k2tune experiment log there (`experiments/log.jsonl`,
rounds 36–66) holds the print-quality side of the same test prints.

## Goal agreed with the user

- Predict the time from the file starting to the print ending within ±2% on clean prints
  (no pause, no speed change), plus the preparation time and a finish clock time.
- Input: printer IP (default: newest file on the printer) or a G-code path. Raw STL is out
  of scope: the user slices in Creality Print as usual.
- The printer stays read-only. Nothing is installed on it and no G-code is sent to it.
- Ships with this printer's calibration as the default; every user's logger re-calibrates
  from their own prints.
- Local web page, English and Hebrew. Packaging as a single exe and a Docker image for the
  home server come after accuracy is proven.

## How the model works

`predicted = simulation + base_hidden + retraction_hidden * retractions + sum(change_hidden[slot unloaded])`

- **Simulation:** klipper_estimator v3.7.3 (downloaded to `bin/` on first use) with the
  printer's limits from Moonraker (`k2.json`). The purge after a filament change is real
  `G1 E` moves in the G-code, so the simulation already covers it per transition.
- **Arcs:** Creality's `gcode_arcs` splits G2/G3 by a chord tolerance (0.012 mm) with the
  segment length clamped to 0.1–1.0 mm. klipper_estimator reads 0.012 as a fixed segment
  length, which was wrong by up to 7% on arc-heavy G-code (arc fitting + gyroid infill).
  `expand_arcs()` in `k2eta.py` replays the firmware's `planArc` arithmetic before
  simulating. Settings are read from the printer into `arcs.json`.
- **Hidden time** (firmware-side, not in the G-code), all measured from logs:
  - start and end sequences: `base_hidden`, about 84 s (about 40 s start, 44 s end);
  - `retraction_hidden`: about 0.05 s per `G1 E-` line. Empirical; the physical cause is
    not known;
  - CFS cut, retract and load (`M8200`): 58–68 s per change, keyed by the slot being
    **unloaded** (not the one loaded).
- Current values are in `profile.json` (11 prints).

## Evidence so far

| Print | Predicted before printing | Actual | Error |
|---|---|---|---|
| 4-colour tower, 24 changes | 4281 s | 4252.5 s | +0.67% (passed) |
| Long single-colour test, 2 h | 8248 s | 7711.5 s | +7.0% (failed; led to the arc fix) |
| Long test re-sliced (`eSUN - PLA+`, HQ Tuned with scarf seam), corrected model | 7726 s | 7720.5 s | +0.07% (passed) |
| Seam cylinder, 30 x 20 mm (predicted after sending, before the end) | 1966 s | 1965.4 s | +0.03% (passed) |
| Band box, 60 x 60 x 12 mm, rectilinear infill | 1657 s | 1651.5 s | +0.33% (passed) |
| Band box, cubic infill | 1629 s | 1626.3 s | +0.17% (passed) |
| Band box, cubic, 5 top + 4 bottom layers, spool T1C | 1723 s | 1722.8 s | +0.01% (passed) |
| Band box, rectilinear (`HQ Tuned [k2tune 3]`), cold start | 1656 s | 1651.4 s | +0.28% (passed) |
| 3-colour tower, 12 changes (slots A, C, D), new model | 2324 s | 2328.2 s | −0.18% (passed) |
| Band box with a slicer `PAUSE` at layer 26, 2 min wait | 1655 s (pause excluded) | 1846.9 s total; 1660.8 s without the 186 s pause window | −0.35% (passed on the clean part) |
| Band box, rectilinear, sent through `watch` (printer file carries k2eta's M73) | 1655 s | 1651.0 s | +0.24% (passed) |
| Max volumetric speed test (speed ramps to the flow limit), sent through `watch`; slicer said 1895 s (−5.1%) | 1995 s | 1997.8 s | −0.14% (passed) |
| Max volumetric speed test, second run, sent through `watch`; slicer said 794 s (−11.4%) | 895 s | 895.8 s | −0.09% (passed) |

After the arc and retraction fixes, 16 single-colour prints from the printer's history
that were never used for calibration: 14 within 2%, most within 1%. Outliers:
`Cube_PLA_8m50s` −2.5%, `Cube_PLA_28m19s` −4.8% (unexplained). These are hindsight checks
against Moonraker's `total_duration`, not pre-registered predictions.

The third row is the first pre-registered test of the corrected model (arc expansion +
per-retraction hidden time); the slicer's own estimate for that file was 7508 s (−2.8%).
Since the fixes: eight pre-registered single-colour passes (all within 0.4%) and one
multi-colour pass on a model never used for calibration (12 changes, −0.18%).

## Files

- `logger.py <moonraker url>`: leave running during prints. Writes `logs/<time>_<name>.jsonl`
  plus a copy of the G-code; keeps 20 minutes of history so the preparation phase (the
  firmware reports `standby` while heating and levelling) is in the log. Also records the chamber
  temperature, chamber fan speed, the CFS measuring wheel and the loaded slot letter
  (`box.T1.measuring_wheel`, `box.T1.filament`; for k2tune's diagnosis, not used by the model).
  The filament load at the start of every print (toolhead is empty between prints) happens
  inside the file's start sequence, about 50 s in, so it is part of `base_hidden`.
- `k2eta.py calibrate`: rebuilds `profile.json` from every clean log.
- `k2eta.py predict <file.gcode>`: prediction for a file.
- `k2eta.py post-process <file.gcode>`: rewrites the slicer's `M73 P R` lines and the
  `; estimated printing time` header in place with k2eta's numbers (klipper_estimator's own
  `post-process` for the simulated elapsed time at every M73, plus the hidden time passed by
  then). `k2eta.exe` (PyInstaller one-file, git-ignored, build:
  `py -3.12 -m PyInstaller --onefile --name k2eta --distpath . k2eta.py` from the repo root) must sit
  in this folder next to `profile.json`, `k2.json`, `arcs.json` and `bin/`. Creality Print:
  process preset → Others → post-processing scripts, one line:
  `"D:\Projects\k2eta\k2eta.exe" post-process`. About 8 s per export. Also asks the slicer to rename the
  output with k2eta's time (`<gcode>.output_name`, the PrusaSlicer/Orca convention). Creality
  Print's source (master, 2026-09-24) honours it on Export (`BackgroundSlicingProcess::finalize_gcode`)
  and on print-host uploads (`prepare_upload`, the "Fluidd" device type 1001). Tried 2026-10-08 in
  Creality Print 7.2.2: the printer added as Add Device → Other → Octo/Klipper
  (`http://192.168.1.50:7125`, Moonraker's `octoprint_compat` answers) is saved in `deviceInfo.json`
  but never appears in the WiFi device list, so it cannot become the current device and its
  "Send print" path is unreachable. Export was not tried (the user does not export).
- `predict` reports slicer pauses (`PAUSE`, `M600`) with their layer; the wait is not included.
- `k2eta.py watch`: rewrites every slice Creality Print makes in its temp folder
  (`%TEMP%\crealityprint_model\*\*\Metadata\*.gcode`) as soon as it stops changing, because the
  slicer's "send to printer" uploads that file as sliced and never runs post-processing scripts
  (`SendToPrinter.cpp`, `handle_send_gcode` → `get_tmp_gcode_path()`). The file name on the
  printer keeps the slicer's time; the content carries k2eta's `M73`. That name is built in
  `print_manage/App/SendToPrinter.cpp` as `<object>_<filament>_<slicer time>` from the slicer's
  in-memory estimate (it ignores `filename_format`); the send dialog lets the user edit it.
  Moonraker refuses to move a file that is printing ("File currently in use", 403).
  The send re-stamps the `; creality_task_id` line in that file, and the watcher sees that as a
  change. Since 2026-10-08 `post_process` writes only when its output differs from the file, so a
  file that already carries k2eta's numbers is never rewritten (a write truncates the file first,
  which hung the upload at "Uploading 100%").
- `background.ps1 status|start|stop|enable|disable`: the watcher and the logger run at logon
  without a window (shortcuts to `pythonw.exe` in the user's Startup folder, created
  2026-10-07; `schtasks ONLOGON` needs admin and was not used). Output goes to `k2eta.log` and
  `logger.log` here. `stop` is until the next logon; `disable` removes the shortcuts.
- `web.py` live ETA: while `paused` the remaining time is held and includes about 60 s for the
  restart (reheat, purge, wipe); for 60 s after Resume the countdown waits; pauses still ahead in
  the file are listed, their wait excluded.
- `web.py [port] [--no-browser]`: local page on http://127.0.0.1:8125 (prediction with
  breakdown and thumbnail, live ETA, accuracy history, refresh interval, EN/HE).
- `calibration_model.py [colours] [changes]`, `long_test_model.py [section height]`:
  generators for the test models in `calibration/`.
- `feasibility.py`: the original phase-1 check; superseded by `k2eta.py`.
- `tests/test_k2eta.py` (repo root): unittest checks for the G-code parsers and
  `expand_arcs` geometry; `py -3.12 -m unittest discover tests` from the repo root.
- Git-ignored: `bin/`, `logs/`, `k2.json`, `arcs.json`, exported `calibration/*.gcode`,
  `calibration/calibration_filament.3mf` (contains the printer IP).

## How a pre-registered test goes

1. User slices, exports the G-code to `calibration/`, and gives the path. Do not let
   them send it to the printer yet.
2. Run `py -3.12 k2eta.py predict <path>` and tell the user the number before the print.
3. User starts `py -3.12 logger.py http://192.168.1.50:7125`, then sends the same slice
   (no re-slicing: check with `cmp -l` afterwards). Creality Print stamps a new timestamp
   into the `; creality_task_id` comment (line 8) when it sends, so up to a few bytes in
   that one line may differ; anything else means a re-slice.
4. After `print ended`: compare `total_duration` in the last log row with the prediction,
   then run `calibrate`.

## Known gaps, in rough priority

1. Done 2026-10-06: pre-registered single- and multi-colour tests passed. Next accuracy
   work: more prints from other users' printers (the per-slot change times are this
   printer's).
2. Done 2026-10-06: `post-process` + `k2eta.exe`, 2026-10-07: `watch` (Creality Print's send
   dialog uploads the plate's temp G-code without running post-processing scripts, so the
   watcher rewrites that file in place). Confirmed 2026-10-07: with the rewritten file the
   Creality screen shows 27 min at the first layer (slicer file: 25:48), Fluidd's "Slicer (M73)"
   estimate 25 min remaining after the ~2 min start sequence, Moonraker `estimated_time` 1654.
   Both the screen and Fluidd follow the file.
   Slicer `PAUSE` measured 2026-10-07 (band box, layer 26, user waited 121 s): the firmware
   parks, wipes and drops the nozzle to 140 °C (about 10 s to the `paused` state), and after
   Resume reheats to 220, purges and wipes (about 60 s until motion restarts). `print_duration`
   freezes while paused, `total_duration` runs on. So a pause costs the wait plus about 70 s;
   `predict` reports the pause layer and excludes it; `calibrate` skips paused logs. Not yet in
   the live ETA (web.py): freeze the remaining time while paused and add ~60 s on resume.
3. Preparation time is a plain mean (about 160 s from a warm bed, about 300 s cold); model
   it on start temperatures once there are more logs.
4. Roughly every third filament change takes about 7 s longer; cause unknown, it is the
   remaining spread per change.
5. Web page: sliced 3MF input, thumbnail for dropped files, a "could run until" range for
   CFS retries, starting the logger from the page. The English page, file drop and mobile
   layout were not tested in a browser.
6. Only PLA and only Windows were exercised.
7. Slicer values measured for this printer: `machine_load_filament_time` +
   `machine_unload_filament_time` = 64 s in total (default 54). The split is not measurable
   from the logs; 31 + 33 keeps Creality's ratio.

## Pitfalls already hit

- Binary STL with zero normals and round coordinates is read as ASCII by Creality Print
  ("The file does not contain any geometry data"); `write_stl` writes real normals.
- A second agent session committed k2tune work onto the `k2eta` branch while it was checked
  out in this shared folder. Check `git branch --show-current` before committing.
- 2026-10-08: two `watch` processes ran at once (two "watching" lines at once in `k2eta.log`).
  Each one rewrote the slice, and the other one saw that as a new change. The result was a
  rewrite every 1.4 s for hours (25,951 for the temperature tower). Sends of those slices hung
  at "Uploading 100%" with the printer in standby; cancel and resend worked. One watcher alone
  also rewrote the file about 1 s after each send's task-id stamp (the Benchy at 19:11). Fixed
  by the write-only-if-different check above. With it, two watchers are harmless. The extra
  watcher's origin is unknown: `background.ps1 status` lists the running ones.
  Creality Print also changes the temp file about every 20 min while a project is open (14:48
  Benchy, 15:10 to 18:51). The cause and the content of that change were not checked. If it
  keeps k2eta's numbers, the watcher now writes nothing; if it restores the slicer's M73, the
  watcher rewrites the file once.
- `file_position` runs about 2 s ahead of the nozzle; `calibrate` corrects the timed
  filament-change windows for it (`lead`).
