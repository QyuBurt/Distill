# Distill rendering candidate

The ordinary launcher uses Qt Widgets. The two launchers select a renderer for one process. They do not edit settings or change the database format. A new copy has its own data folder. Keep your normal installation intact.

| Windows, from this directory | Result |
|---|---|
| `.\Launch-Accelerated.cmd` | Request Qt Quick for Attract and the large video preview |
| `.\Launch-Original.cmd` | Use the original Widgets renderer and bypass the Quick imports |
| `.\Launch-Accelerated.cmd --render-check --renderer quick --out .\preview --seconds 20` | Play the Attract workload at the current screen resolution with disposable artwork |

On Linux use `DISTILL_RENDERER=quick python3 -m distill` or `DISTILL_RENDERER=widgets python3 -m distill`. Use the project's Python dependencies. A full PySide6 installation includes the Quick, QML, QuickWidgets and Multimedia modules. The CPU-side library and layout improvements apply to both modes.

Press **Ctrl+Shift+A** in Distill with an eligible library to enter Attract. The standalone replay uses generated artwork and works with an empty library. Press Esc to end it early. An interrupted qualification run returns a nonzero status.

## How the paths fit together

* The existing Attract controller owns scenes, elapsed time, input, actions, displays, power and cleanup. A top-level Quick view retains artwork, text and overlays as scene graph images. QPainter produces the original glyphs and rounded art only as content changes. The small color wash and the progress strip update during playback. Qt Quick composites the screen. Smaller backdrops stay at their native resolution and the scene graph scales their centre crop. Larger pictures are downsampled before upload.
* Qt chooses the graphics API. Missing Quick or QML, known software adapters, a failed graphics initialization or a scene graph error return the show to Widgets. Force the original launcher on the next start if a driver crashes. The launcher never persists the accelerator choice.
* Trailers and the large preview use Qt Multimedia VideoOutput when supported. The large preview shares its player with the tile. The tile keeps its rounded Widget controls and coalesces CPU frame conversions. A missing multimedia QML plugin can use the original video sink. On Windows, a Quick-to-Quick trailer change gives the previous video texture 80 ms to retire during the crossfade before opening the new source. A skip, exit or switch to battery cancels the pending start. Decode support varies by driver and codec.
* Games, Recomp, Resonance, page transitions and standard controls remain Widgets. The table and grid use models. Cover decoding runs on workers. Repeated album refreshes reuse unchanged tiles. The main stack measures only the visible page. This keeps Qt's existing focus, accessibility, scroll and styling behavior.
* A battery limits Attract to 30 fps and suppresses video. Reduce Motion uses the existing reveal, zoom, drift and wave rules.

## Reproduce checks

Use an isolated source copy with `python -m pip install -r requirements-dev.txt`. Run on an unlocked desktop and leave the replay in front. Here `..\original` denotes Qb's unmodified source tree. Put the trace outputs outside the source if you intend to repackage it.

```powershell
python -B devtools\render_check.py --renderer widgets --source ..\original --out ..\raster --captures
python -B devtools\render_check.py --renderer quick --out ..\quick --captures
python -B devtools\render_check.py --renderer quick --out ..\trailer --video C:\Media\sample.mp4 --seconds 60
python -B devtools\attract_cycles.py
python -B devtools\library_check.py --out ..\games.json --captures ..\library-images
python -B devtools\albums_check.py
python -B devtools\navigation_check.py --out ..\switches.json
python -B -m unittest tests.test_rendering
```

The last three performance scripts also accept `--source ..\original`. The library test uses 5,000 generated rows. The navigation check builds the application on a temporary profile, disables background work and measures through the first event drain. For the live graphics loss and battery test, set `$env:DISTILL_TEST_GPU='1'` before running the unit tests.

On Windows, run the command below once per physical display configuration. Supply the path to a PresentMon CLI supporting v1 metrics and use a fresh output directory each time. No program here grants trace rights, changes display settings or adjusts system power policy.

```powershell
python -B devtools\qualify_render.py --original ..\original --presentmon "C:\Program Files\AMD\CNext\CNext\PresentMon-x64.exe" --out ..\display-4k60
```

The command requires the local input desktop and checks foreground visibility during each replay. It runs three timed one-minute samples per renderer with five seconds of warm-up. Inspect `present.csv`, `run.json` and `display.json`. It rejects missing foreground, incomplete display tracking and ambiguous swap chains. Raster GDI can lack a traceable per-process swap chain. In that case obtain a compositor trace attributing visible surface updates to the replay window before making a comparison. A missing trace leaves the display result open. Qt swap signals and repaint timings are diagnostic only.

Test 3840 × 2160 at 60 Hz, 1920 × 1080 at 120 or 144 Hz, then 240 Hz separately. Keep resolution, display, scale and assets identical for comparisons. Require 98% of intervals within 1.5 periods, at least 50% fewer late intervals when raster misses, no repeatable GUI delay above 50 ms and no p95 scroll or switch regression above 10%. Check visuals, power, input and memory separately. Keep Widgets as the default pending owner acceptance.

## Packaging

See [the Windows build instructions](BUILD-WINDOWS.md) for the strict `Distill.spec` recipe and the separate Attract demonstration. The scoped QtQml hook includes QtQuick, QtQml, Models, WorkerScript and QtMultimedia. Distill's own QML files live next to their Python loaders. Set `DISTILL_ONEFILE=1` for the single executable. Run `Distill.exe --self-test report.txt` and `Distill.exe --render-check --renderer quick --out replay --captures` in a disposable install. Check the Widgets path and real media too. Distribution requires every release dependency and a successful self-test.
