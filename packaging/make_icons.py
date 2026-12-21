#!/usr/bin/env python3
"""Generate crisp Tomey General Company app icons for Windows (.ico), macOS (.icns), and ChromeOS (.png)."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "integrations" / "all_by_devoll" / "brand" / "tomey.png"
OUT = ROOT / "build" / "icons"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    from PIL import Image, ImageDraw

    base = Image.open(SRC).convert("RGBA")
    size = 1024
    canvas = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)
    pad = 24
    radius = 180
    # Tomey red badge with crisp teal border
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=radius,
        fill=(201, 3, 30, 255),
        outline=(0, 196, 191, 255),
        width=28,
    )
    inner = int(size * 0.78)
    logo = base.resize((inner, inner), Image.Resampling.LANCZOS)
    offset = (size - inner) // 2
    canvas.alpha_composite(logo, (offset, offset))

    png_256 = OUT / "el-grande.png"
    canvas.resize((256, 256), Image.Resampling.LANCZOS).save(png_256, format="PNG")

    ico_path = OUT / "el-grande.ico"
    canvas.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )

    icns_path = OUT / "el-grande.icns"
    if sys.platform == "darwin" and shutil.which("iconutil"):
        iconset = OUT / "el-grande.iconset"
        if iconset.exists():
            shutil.rmtree(iconset)
        iconset.mkdir(parents=True)
        for sz in (16, 32, 64, 128, 256, 512):
            canvas.resize((sz, sz), Image.Resampling.LANCZOS).save(iconset / f"icon_{sz}x{sz}.png")
            canvas.resize((sz * 2, sz * 2), Image.Resampling.LANCZOS).save(iconset / f"icon_{sz}x{sz}@2x.png")
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(icns_path)], check=True)
    else:
        try:
            canvas.save(icns_path, format="ICNS")
        except Exception:
            pass

    print(f"Generated icons in {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
