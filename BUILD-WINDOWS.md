# Distill · Windows builds

Use a clean Windows x64 source folder. The reference toolchain is CPython 3.12.10, PySide6 6.11.1 and PyInstaller 6.21.0. Run these PowerShell blocks **from the folder containing Distill.spec**. Keep personal data, private keys, signing material and an existing `data` folder out of the build tree. No installation outside the virtual environment is needed.

## Environment

```powershell
python -m venv ..\build-env
$py = (Resolve-Path ..\build-env\Scripts\python.exe).Path
& $py -m pip install -r requirements-dev.txt "PySide6==6.11.1" "pyinstaller==6.21.0"
if ($LASTEXITCODE) { throw 'Dependency installation failed' }
& $py -m pip check
if ($LASTEXITCODE) { throw 'Dependency check failed' }
& $py -m pip freeze | Set-Content -Encoding utf8 ..\build-packages.txt
```

For the tested versions, use [the complete version list](../Evidence/Build-versions.txt) from the handoff. On a Windows x64 CPython 3.12 machine with access to your approved package source, prepare the wheel folder with `python -m pip download --only-binary=:all: -r ..\Evidence\Build-versions.txt -d ..\wheels`. Verify the downloaded files against your trusted distribution records. Transfer the wheels separately. Use the following in a fresh environment **instead of the install block above**.

```powershell
python -m venv ..\build-env
$py = (Resolve-Path ..\build-env\Scripts\python.exe).Path
& $py -m pip install --no-index --only-binary=:all: --find-links ..\wheels -r ..\Evidence\Build-versions.txt
if ($LASTEXITCODE) { throw 'Offline installation failed' }
& $py -m pip install --no-index --only-binary=:all: --find-links ..\wheels --dry-run -r requirements-dev.txt
if ($LASTEXITCODE) { throw 'Requirements differ or a wheel is missing' }
& $py -m pip check
if ($LASTEXITCODE) { throw 'Dependency check failed' }
```

Confirm the dry run proposes no new installation. Both variants need the complete compression, metadata and catalog dependencies. The optional logo and media libraries were present for these builds. No wheels, developer environment, private keys or user profiles are included.

## Full application

The strict [Distill.spec](Distill.spec) produces both application formats. The helper below aborts on a failed step. Tests run on a disposable profile. The fast group leaves the live Qt window checks for a separate desktop run.

```powershell
$env:DISTILL_SKIP_UI_TESTS = '1'
try {
    & $py -B -m unittest discover -s tests -t .
    if ($LASTEXITCODE) { throw 'Regression tests failed' }
} finally { Remove-Item Env:\DISTILL_SKIP_UI_TESTS -ErrorAction SilentlyContinue }
try {
    foreach ($kind in 'Portable','OneFile') {
        $env:DISTILL_ONEFILE = if ($kind -eq 'OneFile') { '1' } else { '0' }
        & $py -B -m PyInstaller --noconfirm --clean --distpath "..\Build\$kind" --workpath "..\Work\$kind" Distill.spec
        if ($LASTEXITCODE) { throw "$kind build failed" }
    }
} finally { Remove-Item Env:\DISTILL_ONEFILE -ErrorAction SilentlyContinue }
Copy-Item -Path Launch-*.cmd -Destination ..\Build\Portable\Distill
Copy-Item -Path Launch-*.cmd -Destination ..\Build\OneFile
```

Use an unused output directory. The portable folder must keep `Distill.exe` and `_internal` together. Give the one-file executable its own folder so the two profiles stay separate. The existing `build_exe.bat` remains available for a local build of either format.

## Verify the executables

To check the **supplied** executables without rebuilding, run `& $py -B devtools\check_windows_builds.py --portable ..\Portable --onefile ..\OneFile\Distill.exe --video ..\Evidence\Pattern.mp4 --out ..\SuppliedCheck` from a fresh extraction before launching the applications. A system Python 3.12 also works for this helper.

Run from a local desktop with hardware graphics. Supply a short H.264/AAC file and a fresh report directory. A generated clip is included in the review bundle.

```powershell
& $py -B devtools\check_windows_builds.py --portable ..\Build\Portable\Distill --onefile ..\Build\OneFile\Distill.exe --video ..\Evidence\Pattern.mp4 --out ..\BuildCheck
if ($LASTEXITCODE) { throw 'Windows verification failed' }
```

The helper copies each package to a fresh folder, removes development search paths and runs the full `--self-test`. It also checks Quick, explicit Widgets, a forced graphics fallback, four captures per renderer and a real video texture. The diagnostic capture returns 1 when a requested accelerator falls back to Widgets. The full self-test must return **0**. Inspect warnings about compression backends. Confirm each optional feature where installed.

On a second machine without Python or Qt, repeat both executable self-tests, normal launch, both launchers, playback, input, shutdown and re-entry. Use the [physical presentation protocol](RENDERING.md#reproduce-checks) on a local foreground display with trace permissions before accepting pacing. The package checks cannot establish physical cadence.

## Standalone Attract demo

The demonstration is an independent executable for the generated two-scene replay. Its entry point is [attract_demo.py](devtools/attract_demo.py). It uses the same renderer, QML, artwork preparation and input controller as the application. It does not open the library or run the main window.

```powershell
& $py -B devtools\build_demo.py --out ..\DemoBuild
if ($LASTEXITCODE) { throw 'Demo build failed' }
& '..\DemoBuild\Attract Demo.exe'
```

Use `--renderer widgets` for the original renderer. For unattended capture use `--renderer quick --out .\replay --captures`. This demonstration has its own acceptance checks. It cannot establish whether a full Distill package passes the required dependency tests.
