# Build the Windows app and its installer.
#   .\packaging\build.ps1            -> dist\k2eta\ (the app) and dist\k2eta-setup-<version>.exe
# Needs Python 3.12 with pyinstaller, pystray and pillow, and Inno Setup 6 for the installer
# (skipped with a message when iscc.exe is not found). GitHub Actions runs the same script.
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot
Set-Location $root
$python, $pythonArgs = if (Get-Command py -ErrorAction SilentlyContinue) { "py", @("-3.12") } else { "python", @() }
function Invoke-Python { & $python @pythonArgs @args; if ($LASTEXITCODE) { throw "python $args failed" } }

$version = (Select-String -Path k2eta.py -Pattern '^__version__ = "(.+)"').Matches[0].Groups[1].Value
Write-Host "k2eta $version"
New-Item -ItemType Directory -Force build\bin | Out-Null

# klipper_estimator ships inside the app, so the first prediction needs no download.
$estimator = "build\bin\klipper_estimator.exe"
if (-not (Test-Path $estimator)) {
    $tag = (Select-String -Path k2eta.py -Pattern '^ESTIMATOR_VERSION = "(.+)"').Matches[0].Groups[1].Value
    Invoke-WebRequest "https://github.com/Annex-Engineering/klipper_estimator/releases/download/$tag/klipper_estimator.exe" -OutFile $estimator
}

Invoke-Python -c "import app; img = app.icon_image(256); img.save('build/k2eta.ico', sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])"

Invoke-Python -m PyInstaller --noconfirm --clean --distpath dist --workpath build\pyinstaller packaging\k2eta.spec

$iscc = @((Get-Command iscc -ErrorAction SilentlyContinue).Source,
          "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
          "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { $_ -and (Test-Path $_) } | Select-Object -First 1
if ($iscc) {
    & $iscc "/DAppVersion=$version" packaging\k2eta.iss
    if ($LASTEXITCODE) { throw "iscc failed" }
    Write-Host "installer: dist\k2eta-setup-$version.exe"
} else {
    Write-Host "Inno Setup not found: built dist\k2eta\ only (install Inno Setup 6 for the installer)"
}
