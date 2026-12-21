# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for self-contained El Grande desktop builds (Windows & macOS)."""

import os
from pathlib import Path
import sys
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
ICON_DIR = ROOT / "build" / "icons"

datas = []

# Keep all Desk .py sources & brand PNGs on disk so covenant verification & templates work 100%
abd_dir = ROOT / "integrations" / "all_by_devoll"
for py in sorted(abd_dir.glob("*.py")):
    if py.name.startswith("test_"):
        continue
    datas.append((str(py), "integrations/all_by_devoll"))

for png in sorted((abd_dir / "brand").glob("*.png")):
    datas.append((str(png), "integrations/all_by_devoll/brand"))

# Include full outreach workspace (excluding caches, tests, runtime DBs)
outreach_dir = ROOT / "outreach"
skip_dirs = {"__pycache__", "tests", "logs", "exports", "profile"}
skip_files = {".env", "leads.db"}
for path in sorted(outreach_dir.rglob("*")):
    if not path.is_file():
        continue
    rel = path.relative_to(outreach_dir)
    if any(part in skip_dirs for part in rel.parts) or rel.name in skip_files or path.suffix == ".pyc":
        continue
    dest = Path("outreach") / rel.parent
    datas.append((str(path), str(dest)))

# Include tzdata & reportlab data files so ZoneInfo and PDF generation work offline everywhere
datas += collect_data_files("tzdata")
datas += collect_data_files("reportlab")

hiddenimports = sorted(set(
    [
        "flask",
        "jinja2",
        "werkzeug",
        "httpx",
        "httpcore",
        "anyio",
        "sniffio",
        "h11",
        "certifi",
        "idna",
        "dotenv",
        "dns",
        "dns.resolver",
        "dns.rdatatype",
        "PIL",
        "PIL.Image",
        "reportlab",
        "reportlab.pdfgen",
        "reportlab.pdfgen.canvas",
        "reportlab.lib.pagesizes",
        "reportlab.lib.colors",
        "reportlab.lib.utils",
        "tzdata",
        "zoneinfo",
        "sqlite3",
        "imaplib",
        "smtplib",
        "email.mime.multipart",
        "email.mime.text",
        "email.mime.image",
        "email.mime.application",
        "email.parser",
        "email.header",
        "email.policy",
        "email.message",
        "email.utils",
        "http",
        "http.client",
        "http.cookies",
        "http.server",
        "ast",
        "base64",
        "calendar",
        "collections",
        "contextlib",
        "csv",
        "dataclasses",
        "datetime",
        "decimal",
        "functools",
        "hashlib",
        "hmac",
        "html",
        "html.parser",
        "importlib",
        "io",
        "ipaddress",
        "itertools",
        "json",
        "logging",
        "platform",
        "random",
        "secrets",
        "socket",
        "ssl",
        "string",
        "subprocess",
        "tempfile",
        "textwrap",
        "threading",
        "unicodedata",
        "urllib.error",
        "urllib.parse",
        "urllib.request",
        "uuid",
        "xml.sax.saxutils",
        "zipfile",
        "tkinter",
        "tkinter.messagebox",
    ]
    + collect_submodules("dns")
    + collect_submodules("reportlab.graphics")
    + collect_submodules("reportlab.pdfbase")
))

icon_file = None
if sys.platform == "win32" and (ICON_DIR / "el-grande.ico").is_file():
    icon_file = str(ICON_DIR / "el-grande.ico")
elif sys.platform == "darwin" and (ICON_DIR / "el-grande.icns").is_file():
    icon_file = str(ICON_DIR / "el-grande.icns")

a = Analysis(
    [str(ROOT / "packaging" / "el_grande_desktop.py")],
    pathex=[str(ROOT)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "playwright"],
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ElGrande",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=icon_file,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=False,
    name="ElGrande",
)

if sys.platform == "darwin":
    app = BUNDLE(
        coll,
        name="El Grande.app",
        icon=icon_file,
        bundle_identifier="com.tomeygeneral.elgrande",
        info_plist={
            "CFBundleDisplayName": "El Grande",
            "CFBundleShortVersionString": "0.30.1",
            "CFBundleVersion": "0.30.1",
            "NSHighResolutionCapable": True,
            "LSUIElement": False,
        },
    )
