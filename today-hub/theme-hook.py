#!/usr/bin/env python3
"""Run by kde-material-you-colors after it generates a new colour scheme.

Reads the active Plasma colour scheme and re-themes the things that don't follow it on their own:
  - Ghostty  (~/.config/ghostty/themes/material-you, then asks running Ghostty windows to reload)
  - Starship (~/.config/starship*.toml from ~/.config/starship-templates)
  - Firefox (Pywalfox), Chrome, VS Code and Obsidian (theme-apps.py)
Plasma, Klassy title bars, the Today widget and GNOME/libadwaita apps follow the scheme automatically.
"""
import configparser, colorsys, importlib.util, os, signal, subprocess
from pathlib import Path

HOME = Path.home()

def active_scheme() -> Path:
    kg = configparser.RawConfigParser(strict=False); kg.optionxform = str
    kg.read(HOME / ".config/kdeglobals")
    name = kg.get("General", "ColorScheme", fallback="BreezeDark")
    for d in (HOME / ".local/share/color-schemes", Path("/usr/share/color-schemes")):
        p = d / f"{name}.colors"
        if p.exists():
            return p
    raise SystemExit(f"colour scheme {name} not found")

def rgb(s):
    s = s.strip()
    if s.startswith("#"):                       # "#rrggbb" or "#aarrggbb"
        h = s[1:][-6:]
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    return tuple(int(x) for x in s.split(",")[:3])   # "r,g,b[,a]"
def hx(c):   return "#%02x%02x%02x" % tuple(max(0, min(255, round(v))) for v in c)
def mix(a, b, t): return tuple(a[i] * (1 - t) + b[i] * t for i in range(3))
def hue_shift(c, h_to, s=None, l=None):
    h, ll, ss = colorsys.rgb_to_hls(*(v / 255 for v in c))
    r, g, b = colorsys.hls_to_rgb(h_to, l if l is not None else ll, s if s is not None else ss)
    return (r * 255, g * 255, b * 255)

def main():
    cs = configparser.RawConfigParser(strict=False); cs.optionxform = str
    cs.read(active_scheme())
    view_bg = rgb(cs["Colors:View"]["BackgroundNormal"])
    win_bg  = rgb(cs["Colors:Window"]["BackgroundNormal"])
    fg      = rgb(cs["Colors:View"]["ForegroundNormal"])
    dim     = rgb(cs["Colors:View"]["ForegroundInactive"])
    accent  = rgb(cs["Colors:Selection"]["BackgroundNormal"])
    neg     = rgb(cs["Colors:View"].get("ForegroundNegative", "255,122,133"))
    # Same colour as the KWin title bar (Klassy paints it with the scheme's Header background), so
    # Ghostty's title bar and terminal read as one surface; fall back to a deepened view colour.
    term_bg = rgb(cs["Colors:Header"]["BackgroundNormal"]) if cs.has_option("Colors:Header", "BackgroundNormal") else mix(view_bg, (0, 0, 0), 0.35)

    # ANSI palette: proper hues (red, green, yellow, blue, magenta, cyan) with vivid saturation, nudged
    # slightly toward the wallpaper accent so they sit well with the scheme; brights are lighter versions.
    acc_h = colorsys.rgb_to_hls(*(v / 255 for v in accent))[0]
    def tint(h, s, l, pull=0.08):                      # move hue h a little toward the accent hue
        d = ((acc_h - h + 0.5) % 1.0) - 0.5
        return hue_shift(accent, (h + d * pull) % 1.0, s, l)
    L, LB = 0.70, 0.80
    pal = {
        0: mix(term_bg, fg, 0.18), 8: mix(term_bg, fg, 0.45),
        1: tint(0.98, 0.78, L), 9: tint(0.98, 0.80, LB),
        2: tint(0.35, 0.58, L), 10: tint(0.35, 0.62, LB),
        3: tint(0.12, 0.85, L), 11: tint(0.12, 0.88, LB),
        4: tint(0.60, 0.80, L), 12: tint(0.60, 0.82, LB),
        5: tint(0.83, 0.68, L), 13: tint(0.83, 0.72, LB),
        6: tint(0.50, 0.62, L), 14: tint(0.50, 0.66, LB),
        7: mix(fg, term_bg, 0.15), 15: fg,
    }
    theme = [f"background = {hx(term_bg)}", f"foreground = {hx(fg)}", f"cursor-color = {hx(accent)}",
             f"selection-background = {hx(mix(term_bg, accent, 0.35))}", f"selection-foreground = {hx(fg)}"]
    theme += [f"palette = {i}={hx(pal[i])}" for i in range(16)]
    (HOME / ".config/ghostty/themes/material-you").write_text("\n".join(theme) + "\n")

    # Firefox (Pywalfox), Chrome, VS Code and Obsidian: see theme-apps.py
    sel = cs["Colors:Selection"]
    P = {"bg": term_bg, "deep": view_bg, "alt": rgb(cs["Colors:Window"].get("BackgroundAlternate", "45,32,35")),
         "fg": fg, "dim": dim, "accent": accent, "on_accent": rgb(sel.get("ForegroundNormal", "0,0,0")),
         "pal": pal, "mix": mix, "hx": hx}
    try:
        spec = importlib.util.spec_from_file_location("theme_apps", Path(__file__).with_name("theme-apps.py"))
        apps = importlib.util.module_from_spec(spec); spec.loader.exec_module(apps)
        themed_apps = apps.apply_all(P)
    except Exception as e:
        themed_apps = [f"apps failed: {e}"]

    # Starship from templates
    subs = {"{FG}": hx(fg), "{ACCENT}": hx(accent), "{DIM}": hx(dim), "{ERR}": hx(neg)}
    for name in ("starship", "starship-home"):
        t = (HOME / f".config/starship-templates/{name}.toml").read_text()
        for k, v in subs.items():
            t = t.replace(k, v)
        (HOME / f".config/{name}.toml").write_text(t)

    # GNOME Files keeps running in the background and never re-reads GTK colours.
    # If it has no open windows, quit the background instance so it starts fresh with new colours.
    try:
        tree = subprocess.run(["busctl", "--user", "tree", "org.gnome.Nautilus"],
                              capture_output=True, text=True, timeout=5).stdout
        if tree and "/org/gnome/Nautilus/window/" not in tree:
            subprocess.run(["nautilus", "-q"], timeout=5)
    except Exception:
        pass

    # Ask running Ghostty windows to reload their config (SIGUSR2)
    try:
        for pid in subprocess.run(["pgrep", "-x", "ghostty"], capture_output=True, text=True).stdout.split():
            # skip the background instance that hosts the drop-down terminal: a reload makes it lose
            # its Wayland connection and quit (it picks up the new colours next time it starts)
            if b"--initial-window=false" in Path(f"/proc/{pid}/cmdline").read_bytes():
                continue
            os.kill(int(pid), signal.SIGUSR2)
    except Exception:
        pass
    print(f"themed: accent {hx(accent)}, terminal bg {hx(term_bg)}; apps: {', '.join(themed_apps)}")

if __name__ == "__main__":
    main()
