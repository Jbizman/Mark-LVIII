"""
Generate assets/<name>.png (cyan/emerald orb) and install Linux Mint Desktop +
application menu .desktop launchers pointing to scripts/switch-voice.sh mark-lviii.
"""
from __future__ import annotations

import argparse
import math
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

ASSETS_DIR = ROOT / "assets"
SWITCH_SCRIPT = ROOT / "scripts" / "switch-voice.sh"


def build_orb_png(out_path: Path, size: int = 256) -> Path:
    """Render a crisp cyan/emerald glowing orb PNG icon via Pillow."""
    import PIL.Image
    import PIL.ImageDraw
    import PIL.ImageFilter

    out_path.parent.mkdir(parents=True, exist_ok=True)

    cyan = (0, 212, 255)
    emerald = (0, 255, 136)
    dark = (1, 10, 18)
    white = (224, 248, 255)

    s = size * 4
    img = PIL.Image.new("RGBA", (s, s), (0, 0, 0, 0))
    cx = cy = s // 2
    r = s // 2 - max(2, s // 32)

    halo = PIL.Image.new("RGBA", (s, s), (0, 0, 0, 0))
    hd = PIL.ImageDraw.Draw(halo)
    hd.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*cyan, 75))
    halo = halo.filter(PIL.ImageFilter.GaussianBlur(max(2, s // 20)))
    img = PIL.Image.alpha_composite(img, halo)
    d = PIL.ImageDraw.Draw(img)

    r_bg = int(r * 0.90)
    d.ellipse([cx - r_bg, cy - r_bg, cx + r_bg, cy + r_bg], fill=(*dark, 255))

    lw = max(2, s // 24)
    d.ellipse([cx - r_bg, cy - r_bg, cx + r_bg, cy + r_bg], outline=(*cyan, 235), width=lw)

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

    glow = PIL.Image.new("RGBA", (s, s), (0, 0, 0, 0))
    gd = PIL.ImageDraw.Draw(glow)
    rc = max(2, int(r * 0.24))
    gd.ellipse([cx - rc * 2, cy - rc * 2, cx + rc * 2, cy + rc * 2], fill=(*emerald, 140))
    glow = glow.filter(PIL.ImageFilter.GaussianBlur(max(2, s // 14)))
    img = PIL.Image.alpha_composite(img, glow)
    d = PIL.ImageDraw.Draw(img)

    d.ellipse([cx - rc, cy - rc, cx + rc, cy + rc], fill=(*white, 255))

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

    out_img = img.resize((size, size), PIL.Image.LANCZOS)
    out_img.save(out_path, format="PNG")
    return out_path


def _resolve_display_name(node_config: Path | None = None) -> str:
    if node_config is not None:
        os.environ["MARK_LVIII_NODE_CONFIG"] = str(node_config)
    from memory.config_manager import get_node_identity

    return str(get_node_identity().get("display_name") or "CATALYST").strip()


def _write_desktop_entry(path: Path, display_name: str, icon_path: Path) -> Path:
    name_title = display_name.title()
    content = (
        "[Desktop Entry]\n"
        "Version=1.0\n"
        "Type=Application\n"
        f"Name={name_title} Voice\n"
        f"Comment={name_title} Fleet Voice Director (Mark-LVIII)\n"
        f'Exec="{SWITCH_SCRIPT}" mark-lviii\n'
        f"Path={ROOT}\n"
        f"Icon={icon_path}\n"
        "Terminal=false\n"
        "Categories=Utility;AudioVideo;\n"
        "StartupNotify=false\n"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8"))
    os.chmod(path, 0o755)
    try:
        subprocess.run(
            ["gio", "set", str(path), "metadata::trusted", "true"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=5,
        )
    except Exception:
        pass
    return path


def install_launchers(
    *,
    node_config: Path | None = None,
    home_dir: Path | None = None,
) -> tuple[Path, Path, Path]:
    display_name = _resolve_display_name(node_config)
    slug = display_name.lower().replace(" ", "-")
    name_title = display_name.title()

    icon_path = build_orb_png(ASSETS_DIR / f"{slug}.png")
    if SWITCH_SCRIPT.is_file():
        try:
            os.chmod(SWITCH_SCRIPT, 0o755)
        except OSError:
            pass

    home = home_dir or Path.home()
    desktop_entry = _write_desktop_entry(
        home / "Desktop" / f"{name_title} Voice.desktop",
        display_name,
        icon_path,
    )
    app_menu_entry = _write_desktop_entry(
        home / ".local" / "share" / "applications" / f"{slug}-voice.desktop",
        display_name,
        icon_path,
    )
    return icon_path, desktop_entry, app_menu_entry


def main() -> int:
    parser = argparse.ArgumentParser(description="Install Linux Mint .desktop launcher for Mark-LVIII.")
    parser.add_argument("--node-config", type=Path, default=None, help="Optional path to node config JSON.")
    args = parser.parse_args()

    icon, desktop, app_menu = install_launchers(node_config=args.node_config)
    print(f"icon={icon}")
    print(f"desktop={desktop}")
    print(f"app_menu={app_menu}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
