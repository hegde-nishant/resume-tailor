# PyInstaller spec: builds dist/Resume Tailor.app
from PyInstaller.utils.hooks import collect_submodules

a = Analysis(
    ["run_app.py"],
    datas=[("resume_tailor/ui", "resume_tailor/ui")],
    hiddenimports=collect_submodules("keyring.backends") + ["webview.platforms.cocoa"],
    excludes=["tkinter", "matplotlib", "numpy.tests", "playwright", "requests", "bs4"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Resume Tailor", console=False)
coll = COLLECT(exe, a.binaries, a.datas, name="Resume Tailor")
app = BUNDLE(
    coll,
    name="Resume Tailor.app",
    bundle_identifier="com.nishanthegde.resumetailor",
    info_plist={"NSHighResolutionCapable": True, "CFBundleShortVersionString": "1.0.0"},
)
