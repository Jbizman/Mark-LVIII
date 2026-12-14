"""
Generate assets/hercules.ico (cyan/emerald orb) and install Desktop + Start Menu
Windows .lnk shortcuts pointing to wscript.exe -> scripts/launch-hercules.vbs.
"""
from __future__ import annotations

import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS_DIR = ROOT / "assets"
ICON_PATH = ASSETS_DIR / "hercules.ico"
VBS_PATH = ROOT / "scripts" / "launch-hercules.vbs"


def build_hercules_icon(out_path: Path = ICON_PATH) -> Path:
    """Render a multi-resolution cyan/emerald glowing orb .ico via Pillow."""
    import PIL.Image
    import PIL.ImageDraw
    import PIL.ImageFilter

    out_path.parent.mkdir(parents=True, exist_ok=True)

    cyan = (0, 212, 255)
    emerald = (0, 255, 136)
    dark = (1, 10, 18)
    white = (224, 248, 255)

    def _render(sz: int) -> PIL.Image.Image:
        s = sz * 4
        img = PIL.Image.new("RGBA", (s, s), (0, 0, 0, 0))
        d = PIL.ImageDraw.Draw(img)
        cx = cy = s // 2
        r = s // 2 - max(2, s // 32)

        # Outer halo
        halo = PIL.Image.new("RGBA", (s, s), (0, 0, 0, 0))
        hd = PIL.ImageDraw.Draw(halo)
        hd.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*cyan, 75))
        halo = halo.filter(PIL.ImageFilter.GaussianBlur(max(2, s // 20)))
        img = PIL.Image.alpha_composite(img, halo)
        d = PIL.ImageDraw.Draw(img)

        # Dark orb backing
        r_bg = int(r * 0.90)
        d.ellipse([cx - r_bg, cy - r_bg, cx + r_bg, cy + r_bg], fill=(*dark, 255))

        # Outer cyan ring
        lw = max(2, s // 24)
        d.ellipse([cx - r_bg, cy - r_bg, cx + r_bg, cy + r_bg], outline=(*cyan, 235), width=lw)

        # Segmented emerald accent arcs
        r_arc = int(r * 0.72)
        arc_w = max(2, s // 28)
        for start in (25, 115, 205, 295):
            d.arc(
                [cx - r_arc, cy - r_arc, cx + r_arc, cy + r_arc],
                start=start,
                end=start + 52,
                fill=(*emerald, 235),
                width=arc_w,
            )

        # Inner glowing core
        glow = PIL.Image.new("RGBA", (s, s), (0, 0, 0, 0))
        gd = PIL.ImageDraw.Draw(glow)
        rc = max(2, int(r * 0.24))
        gd.ellipse([cx - rc * 2, cy - rc * 2, cx + rc * 2, cy + rc * 2], fill=(*emerald, 140))
        glow = glow.filter(PIL.ImageFilter.GaussianBlur(max(2, s // 14)))
        img = PIL.Image.alpha_composite(img, glow)
        d = PIL.ImageDraw.Draw(img)

        d.ellipse([cx - rc, cy - rc, cx + rc, cy + rc], fill=(*white, 255))

        # Subtle orbital ring ticks
        r_tick_in = int(r * 0.44)
        r_tick_out = int(r * 0.56)
        tick_w = max(1, s // 64)
        for i in range(12):
            ang = math.radians(i * 30)
            col = (*emerald, 210) if i % 2 == 0 else (*cyan, 190)
            d.line(
                [
                    cx + int(r_tick_in * math.cos(ang)),
                    cy + int(r_tick_in * math.sin(ang)),
                    cx + int(r_tick_out * math.cos(ang)),
                    cy + int(r_tick_out * math.sin(ang)),
                ],
                fill=col,
                width=tick_w,
            )

        return img.resize((sz, sz), PIL.Image.LANCZOS)

    sizes = [256, 128, 64, 48, 32, 16]
    frames = [_render(sz) for sz in sizes]
    frames[0].save(
        out_path,
        format="ICO",
        append_images=frames[1:],
        sizes=[(sz, sz) for sz in sizes],
    )
    return out_path


def create_shortcut(lnk_path: Path, target: Path, arguments: str, work_dir: Path, icon_path: Path) -> None:
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from win32com.client import Dispatch  # type: ignore

        sh = Dispatch("WScript.Shell")
        sc = sh.CreateShortCut(str(lnk_path))
        sc.TargetPath = str(target)
        sc.Arguments = arguments
        sc.WorkingDirectory = str(work_dir)
        sc.Description = "Hercules Fleet Voice Director (Mark-LVIII)"
        sc.IconLocation = f"{icon_path},0"
        sc.save()
        return
    except ImportError:
        pass

    vbs_lines = [
        'Set ws = CreateObject("WScript.Shell")',
        f'Set sc = ws.CreateShortcut("{lnk_path}")',
        f'sc.TargetPath = "{target}"',
        f'sc.Arguments = "{arguments.replace(chr(34), chr(34) + chr(34))}"',
        f'sc.WorkingDirectory = "{work_dir}"',
        'sc.Description = "Hercules Fleet Voice Director (Mark-LVIII)"',
        f'sc.IconLocation = "{icon_path},0"',
        "sc.Save",
    ]
    fd, tmp = tempfile.mkstemp(suffix=".vbs")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(vbs_lines))
        proc = subprocess.Popen(
            ["wscript.exe", "/nologo", tmp],
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW,
        )
        proc.wait(timeout=10)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def install_shortcuts() -> tuple[Path, Path]:
    icon = build_hercules_icon(ICON_PATH)
    wscript = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wscript.exe"
    args = f'"{VBS_PATH}"'

    desktop_lnk = Path.home() / "Desktop" / "Hercules Voice.lnk"
    start_menu_lnk = (
        Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Hercules Voice.lnk"
    )
    create_shortcut(desktop_lnk, wscript, args, ROOT, icon)
    create_shortcut(start_menu_lnk, wscript, args, ROOT, icon)
    return desktop_lnk, start_menu_lnk


if __name__ == "__main__":
    d_lnk, s_lnk = install_shortcuts()
    print(f"icon={ICON_PATH}")
    print(f"desktop={d_lnk}")
    print(f"start_menu={s_lnk}")
