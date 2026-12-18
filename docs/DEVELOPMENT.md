# k2eta: development notes (updated 2026-12-18)

How the model was built and checked, what each part does, and what is still open. Users want
the [README](../README.md); this is for contributors and for anyone checking the numbers.
k2eta started in another of the author's repositories and moved here on 2026-10-07.

## Goals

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
  - start and end sequences: `start_hidden`, keyed by the firmware macros in the start
    sequence (`start_signature()`: `START_PRINT*`, `PURGE_*`, `BOX_*`, `M109`). Creality Print
    7.2.2's plain `START_PRINT`: about 83 s. Creality Print 7.3.0 (used since 2026-10-10)
    starts the nozzle at 140 °C and adds `PURGE_CHECK`, `BOX_GO_TO_EXTRUDE_POS`, `M109 S220`,
    `BOX_NOZZLE_CLEAN` and `PURGE_LIFT`: about 103 s with `START_PRINT`, 109 s with
    `START_PRINT_V2`. A start sequence never logged uses `base_hidden`, the mean of all prints.
    Since 2026-12-06 each sequence is also keyed with the temperatures it heats to
    (`start_temperatures()`, `"<macros> @250/70"`): the firmware's `M109` wait inside the file is
    hidden time too, and the first PETG print (250/70) took 50 s longer than PLA (220/55).
    Temperatures not printed yet use the sequence's own mean, then `base_hidden`. Leave-one-out
    on 51 prints: PETG −0.8% → +0.4%, within 1% 43 → 46, median 0.27% → 0.33% (noise);
  - `start_slot`: an offset by the physical CFS slot the first filament loads from (tube length):
    T1A +1.9 s, T1B −3.7 s, T1C −4.3 s, fitted together with the sequence times
    (`start_times()`, alternating means; a slot needs 2 prints). The G-code does not say which slot
    a filament comes from (the send dialog maps it), so predictions before printing use the
    average slot (offset 0); `predict(lines, slot_map=...)` applies it when the mapping is known.
    Guessing the mapping from the last print was tried and made leave-one-out worse (within 1%
    46 → 40; a 2-colour print went to +2.8%): the user's mapping changes between prints;
  - `retraction_hidden`: about 0.033 s per `G1 E-` line (0.05 on the first 11 prints). Empirical;
    the physical cause is not known, and the line count is only a proxy: the band box went from
    117 to 234 such lines on 2026-10-09 (same model, new slice) while its body hidden time stayed
    at about 7 s. Z-hops, wipes and layer count fit worse (leave-one-out, 2026-11-24);
  - CFS cut, retract and load (`M8200`): 58–70 s per change, keyed by the slot being
    **unloaded** (not the one loaded). Since 2026-12-06 by physical slot (`T1A`…`T4D`, from the
    logger's `cfs_slot`, which now covers all four CFS units); logs from before 2026-10-06 have no
    slot and keep the filament number (`"0"`). Prediction (`change_seconds()`): the physical slot
    when the mapping is known, else the filament-number value, else the mean of the same CFS unit,
    else the mean of all; a second CFS unit gets its own values once it has been measured.
    Before a print the mapping is never known, so the filament-number value is used. Calibration
    therefore replaces the shipped change times as a whole once a printer has 6 timed changes
    of its own (`MIN_CHANGES`). Up to 1.0.0 it merged them, and since newer logs only write
    physical slots, every printer kept this one's filament-number values before each print.
- Current values are in `profile.json` (51 prints, recalibrated 2026-12-06).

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
| Band box, rectilinear, a tuned process preset, cold start | 1656 s | 1651.4 s | +0.28% (passed) |
| 3-colour tower, 12 changes (slots A, C, D), new model | 2324 s | 2328.2 s | −0.18% (passed) |
| Band box with a slicer `PAUSE` at layer 26, 2 min wait | 1655 s (pause excluded) | 1846.9 s total; 1660.8 s without the 186 s pause window | −0.35% (passed on the clean part) |
| Band box, rectilinear, sent through `watch` (printer file carries k2eta's M73) | 1655 s | 1651.0 s | +0.24% (passed) |
| Max volumetric speed test (speed ramps to the flow limit), sent through `watch`; slicer said 1895 s (−5.1%) | 1995 s | 1997.8 s | −0.14% (passed) |
| Max volumetric speed test, second run, sent through `watch`; slicer said 794 s (−11.4%) | 895 s | 895.8 s | −0.09% (passed) |
| Temperature tower 230–200 °C, Creality Print 7.3.3 (first file from that version), `START_PRINT_V2`, slot B, sent through `watch`; first test of the 2026-11-24 profile; slicer said 4431 s (−4.3%) | 4642 s | 4629.5 s | +0.27% (passed) |

After the arc and retraction fixes, 16 single-colour prints from the printer's history
that were never used for calibration: 14 within 2%, most within 1%. Outliers:
`Cube_PLA_8m50s` −2.5%, `Cube_PLA_28m19s` −4.8% (unexplained). These are hindsight checks
against Moonraker's `total_duration`, not pre-registered predictions.

Recalibration 2026-11-24 on 39 clean logs (2026-10-05 to 10-16), leave-one-out (each print
predicted from a profile fitted without it; hindsight, not pre-registered):

| Model | Within 2% | Within 1% | Median error | Outside 2% |
|---|---|---|---|---|
| One `base_hidden` for all files | 38/39 | 32 | 0.56% | retraction tower −3.0% |
| `start_hidden` by start sequence (current) | 36/39 | 34 | 0.28% | the three PA patterns, −3% (gap 7) |

The 11-print profile from 2026-10-08, checked on the 24 later prints, had 17/24 within 2%.

The third row is the first pre-registered test of the corrected model (arc expansion +
per-retraction hidden time); the slicer's own estimate for that file was 7508 s (−2.8%).
Since the fixes: eight pre-registered single-colour passes (all within 0.4%) and one
multi-colour pass on a model never used for calibration (12 changes, −0.18%).

## Files

- `app.py`: the Windows app (`k2eta.exe` when installed). One process, one instance (named
  mutex `Local\k2eta`): the page server, the logger and the watcher as threads, and a tray icon
  (open the page, status with k2eta's finish time, start with Windows through the
  `HKCU\...\Run` value `k2eta`, open the data folder, quit) with a notification when a print
  finishes. A second start opens the page of the first. `--background` (the logon command)
  skips opening the page unless no printer is chosen yet. Output: `k2eta.log` in the data folder,
  rotated at 2 MB. Replaces `background.ps1` (two `pythonw` processes started from Startup
  shortcuts), which ran two watchers at once on 2026-10-08 (see Pitfalls).
- Data folder (`k2eta.DATA`): next to the code in a checkout and in Docker;
  `%LOCALAPPDATA%\k2eta` in the installed app; `K2ETA_DATA` overrides both. Holds `logs/`,
  `profile.json` (copied from the shipped one on first run), `k2.json` and `arcs.json` (the
  printer's limits, fetched on first use and dropped when another printer is chosen),
  `settings.json` (`printer`), `bin/` (klipper_estimator when not bundled), the logs.
- `logger.py`: `run(printer, stop, on_end)` samples the printer every 0.5 s while printing and
  writes `logs/<time>_<name>.jsonl` plus a copy of the G-code; keeps 20 minutes of history so the
  preparation phase (the firmware reports `standby` while heating and levelling) is in the log.
  Also records the chamber temperature, chamber fan speed, the CFS measuring wheel and the loaded
  slot letter (`box.T1.measuring_wheel`, `box.T1.filament`; not used by the model). The filament
  load at the start of every print (the toolhead is empty between prints) happens inside the
  file's start sequence, about 50 s in, so it is part of the start hidden time.
  On its own: `py -3.12 logger.py <printer-ip>`.
- `k2eta.py calibrate`: rebuilds `profile.json` from every clean log.
- `k2eta.py predict <file.gcode>`: prediction for a file. Reports slicer pauses (`PAUSE`,
  `M600`) with their layer; the wait is not included.
- `k2eta.py post-process <file.gcode>`: rewrites the slicer's `M73 P R` lines and the
  `; estimated printing time` header in place with k2eta's numbers (klipper_estimator's own
  `post-process` for the simulated elapsed time at every M73, plus the hidden time passed by
  then). Installed: Creality Print → process preset → Others → Post-processing scripts, one
  line, `"%LOCALAPPDATA%\Programs\k2eta\k2eta.exe" post-process` with the path written out.
  Also asks the slicer to rename the output with k2eta's time (`<gcode>.output_name`, the
  PrusaSlicer/Orca convention). Creality Print's source (master, 2026-09-24) honours it on Export
  (`BackgroundSlicingProcess::finalize_gcode`) and on print-host uploads (`prepare_upload`, the
  "Fluidd" device type 1001). Tried 2026-10-08 in Creality Print 7.2.2: the printer added as Add
  Device → Other → Octo/Klipper (Moonraker's `octoprint_compat` answers) is saved in
  `deviceInfo.json` but never appears in the WiFi device list, so it cannot become the current
  device and its "Send print" path is unreachable. Export was not tried.
- `k2eta.py watch` (a thread of the app): rewrites every slice Creality Print makes in its temp
  folder (`%TEMP%\crealityprint_model\*\*\Metadata\*.gcode`) as soon as it stops changing,
  because the slicer's "send to printer" uploads that file as sliced and never runs
  post-processing scripts (`SendToPrinter.cpp`, `handle_send_gcode` → `get_tmp_gcode_path()`).
  The file name on the printer keeps the slicer's time; the content carries k2eta's `M73`. That
  name is built in `print_manage/App/SendToPrinter.cpp` as `<object>_<filament>_<slicer time>`
  from the slicer's in-memory estimate (it ignores `filename_format`); the send dialog lets the
  user edit it. Moonraker refuses to move a file that is printing ("File currently in use", 403).
  The send re-stamps the `; creality_task_id` line in that file, and the watcher sees that as a
  change. Since 2026-10-08 `post_process` writes only when its output differs from the file, so a
  file that already carries k2eta's numbers is never rewritten (a write truncates the file first,
  which hung the upload at "Uploading 100%"). With no printer chosen the watcher leaves slices
  alone.
- `web.py` (a thread of the app; on its own `py -3.12 web.py [port] [--no-browser]`): the page
  on http://127.0.0.1:8125: prediction with breakdown and thumbnail, live ETA, accuracy history,
  printer search (`/api/discover` probes port 7125 on every address of the computer's private /24
  networks, about 6 s), English and Hebrew. Live ETA: while `paused` the remaining time is held
  and includes about 60 s for the restart (reheat, purge, wipe); for 60 s after Resume the
  countdown waits; pauses still ahead in the file are listed, their wait excluded.
- `packaging/`: `build.ps1` builds `dist\k2eta\` (`k2eta.exe`, the tray app, and
  `k2eta-cli.exe`, the same commands with terminal output, over one `_internal` folder; spec in
  `k2eta.spec`, klipper_estimator bundled) and, with Inno Setup 6, the per-user installer
  `dist\k2eta-setup-<version>.exe` (`k2eta.iss`; no admin; optional start with Windows;
  uninstall keeps the data folder). `.github/workflows/build.yml` runs the tests and the build on
  every pull request (installer as an artifact) and publishes a release for a tag `v<version>`
  that matches `__version__` in `k2eta.py`.
- `tools/calibration_model.py [colours] [changes]`, `tools/long_test_model.py [section height]`:
  generators for the test models in `calibration/`.
- `tests/test_k2eta.py`: unittest checks for the G-code parsers, `expand_arcs` geometry,
  post-processing and settings; `py -3.12 -m unittest discover tests` from the repo root.
- Git-ignored: `bin/`, `logs/`, `k2.json`, `arcs.json`, `settings.json`, `build/`, `dist/`,
  exported `calibration/*.gcode`, `calibration/calibration_filament.3mf` (contains a printer IP).

## How a pre-registered test goes

1. Slice, export the G-code to `calibration/`. Do not send it to the printer yet.
2. Run `k2eta-cli predict <path>` (or `py -3.12 k2eta.py predict <path>`) and write the
   number down before the print.
3. With the logger running (the app, or `logger.py`), send the same slice (no re-slicing: compare
   the files afterwards). Creality Print stamps a new `; creality_task_id` when it sends, and the
   watcher rewrites the `M73` lines and the time header; anything else differing means a re-slice.
4. After the print ends: compare `total_duration` in the last log row with the prediction,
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
   `predict` reports the pause layer and excludes it; `calibrate` skips paused logs. The live
   ETA in `web.py` handles it too (see Files).
3. Preparation time is the median of the logs (159 s; about 160 s from a warm bed, about
   300 s cold, and one print waited 31 min heated); model it on start temperatures once there
   are more logs.
4. Roughly every third filament change takes about 7 s longer; cause unknown, it is the
   remaining spread per change.
5. Web page: sliced 3MF input, thumbnail for dropped files, a "could run until" range for
   CFS retries, starting the logger from the page. File drop and the mobile layout were not
   tested in a browser.
6. Only PLA and PETG were printed, and the app ran only on Windows.
7. Orca's pressure-advance patterns (`pa_wide`, `pa_fine`, `pa_fine2`, 4 layers) come out about
   3% short with `start_hidden`: the whole pattern sits after the last `;LAYER_CHANGE`, so its
   many `SET_PRESSURE_ADVANCE` lines land in "start and end" time. Test prints, not a priority.
8. `cube_35` (one layer, 2026-10-12, first print after a printer reboot): total minus
   print_duration was 193 s instead of about 80; the model is 13% short. Unexplained. `measure`
   skips one-layer prints, as they have no body to split off.
9. Packaging: the exe is not code-signed, so Windows SmartScreen warns on the first run. Only
   Creality Print's temp folder is watched; OrcaSlicer and Bambu Studio "send" paths are not.
10. Slicer values measured for this printer: `machine_load_filament_time` +
   `machine_unload_filament_time` = 64 s in total (default 54). The split is not measurable
   from the logs; 31 + 33 keeps Creality's ratio.

## Pitfalls already hit

- Binary STL with zero normals and round coordinates is read as ASCII by Creality Print
  ("The file does not contain any geometry data"); `write_stl` writes real normals.
- 2026-10-08: two `watch` processes ran at once (two "watching" lines at once in `k2eta.log`).
  Each one rewrote the slice, and the other one saw that as a new change. The result was a
  rewrite every 1.4 s for hours (25,951 for the temperature tower). Sends of those slices hung
  at "Uploading 100%" with the printer in standby; cancel and resend worked. One watcher alone
  also rewrote the file about 1 s after each send's task-id stamp (the Benchy at 19:11). Fixed
  by the write-only-if-different check above. With it, two watchers are harmless. The extra
  watcher's origin is unknown. The app (2026-12) runs one watcher per user, guarded by a mutex.
  Creality Print also changes the temp file about every 20 min while a project is open (14:48
  Benchy, 15:10 to 18:51). The cause and the content of that change were not checked. If it
  keeps k2eta's numbers, the watcher now writes nothing; if it restores the slicer's M73, the
  watcher rewrites the file once.
- Logs that `measure` must not trust, all found 2026-11-24 and now handled in code:
  a log that starts mid-print (3DBenchy 2026-10-08 19:44, first row already 1690 s in; it
  pulled `retraction_hidden` to zero); a printer reboot, where the clock restarts and heater
  targets from before it gave a negative preparation time (`cube_35`, Califlower 12:39); and
  a log with a second logger's copy of the print appended after `complete`, plus half a row
  (temperature tower 2026-10-08).
- The Califlower file uploaded 2026-10-16 12:39 ends with the upload's multipart boundary
  (`--------------------------83db418c1e8bda68--`). The firmware printed it; klipper_estimator
  stopped on that line, which broke `predict` for the file and `calibrate` as a whole.
  `gcode_only()` now drops lines that are not G-code before simulating. The cause on the
  upload side was not checked.
- `file_position` runs about 2 s ahead of the nozzle; `calibrate` corrects the timed
  filament-change windows for it (`lead`).
