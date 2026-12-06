# PyInstaller spec, run by packaging\build.ps1 from the repository root.
# Two programs over one shared _internal folder:
#   k2eta.exe      the tray app, no console (also what a slicer runs as a post-processing script)
#   k2eta-cli.exe  the same commands with output in the terminal (predict, calibrate, ...)
import os

root = os.path.abspath(os.path.join(SPECPATH, ".."))
datas = [(os.path.join(root, "index.html"), "."), (os.path.join(root, "profile.json"), ".")]
binaries = [(os.path.join(root, "build", "bin", "klipper_estimator.exe"), "bin")]
excludes = ["numpy", "tkinter", "unittest", "pydoc", "test"]
icon = os.path.join(root, "build", "k2eta.ico")

app = Analysis([os.path.join(root, "app.py")], pathex=[root], datas=datas, binaries=binaries,
               hiddenimports=["pystray._win32"], excludes=excludes)
cli = Analysis([os.path.join(root, "k2eta.py")], pathex=[root], excludes=excludes + ["PIL", "pystray"])

app_exe = EXE(PYZ(app.pure), app.scripts, [], exclude_binaries=True, name="k2eta", icon=icon, console=False)
cli_exe = EXE(PYZ(cli.pure), cli.scripts, [], exclude_binaries=True, name="k2eta-cli", icon=icon, console=True)

COLLECT(app_exe, app.binaries, app.datas, cli_exe, cli.binaries, cli.datas, name="k2eta")
