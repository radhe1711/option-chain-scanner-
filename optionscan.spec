# PyInstaller build of the scanner as one self-contained executable.
#
# A .spec rather than a command line because --add-data uses ';' on Windows and
# ':' elsewhere, and getting that wrong produces a build that only fails at
# runtime, when the page or the config cannot be found.
#
# Both data files land where settings.py and app.py already look for them:
#   config.yaml     -> APP_DIR/config.yaml        (settings.config_path)
#   ui.html         -> the optionscan package dir (app.UI)
# so the bundle needs no path special-casing in the code itself.

a = Analysis(
    ["launch.py"],
    datas=[("config.yaml", "."), ("optionscan/ui.html", "optionscan")],
    hiddenimports=["pyotp"],
    # matplotlib is imported inside cli._plot and is only reached by the
    # --plot flag on the command line. The UI draws its own chart in the
    # browser, so excluding it keeps about 60 MB out of the executable.
    excludes=["matplotlib", "tkinter", "PyQt5", "PySide2", "IPython", "pytest"],
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name="NIFTY-Option-Scanner",
    console=True,          # the window carries the URL and any startup error
    upx=False,
)
