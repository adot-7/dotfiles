#!/usr/bin/env python3
"""Build "Breeze Bold": Breeze, but the top-bar status icons (battery, Wi-Fi, Bluetooth, volume,
microphone, wired network) use GNOME Adwaita's filled symbolic glyphs, recoloured the KDE way
(.ColorScheme-Text) so they follow the colour scheme. Everything else inherits breeze-dark.
Run again after Adwaita updates. Output: ~/.local/share/icons/Breeze-Bold
"""
import re, shutil
from pathlib import Path

ADW = Path("/usr/share/icons/Adwaita/symbolic/status")
OUT = Path.home() / ".local/share/icons/Breeze-Bold"
PAD = 1.6            # padding (in 16-unit glyph space) so glyphs sit at Breeze's optical size

def recolour(svg: str) -> str:
    svg = re.sub(r'<svg\b[^>]*>', lambda m: (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="22" height="22" '
        f'viewBox="{-PAD} {-PAD} {16 + 2 * PAD} {16 + 2 * PAD}">'
        '<defs><style id="current-color-scheme" type="text/css">.ColorScheme-Text { color:#fcfcfc; }</style></defs>'), svg, count=1)
    # every shape takes the scheme's text colour; keep existing opacity values
    svg = re.sub(r'\sfill="[^"]*"', '', svg)
    svg = re.sub(r'\sclass="[^"]*"', '', svg)           # Adwaita's success/warning classes: one colour, like SF Symbols
    svg = re.sub(r'<(path|rect|circle|ellipse|polygon|g)\b', r'<\1 class="ColorScheme-Text" fill="currentColor"', svg)
    return svg

def battery_svg(level, charging):
    """macOS-style horizontal battery: rounded body, cap, fill to the charge level, bolt when charging."""
    body = '<path fill-rule="evenodd" d="M4.5 6.5h12a2.5 2.5 0 0 1 2.5 2.5v5a2.5 2.5 0 0 1-2.5 2.5h-12A2.5 2.5 0 0 1 2 14V9a2.5 2.5 0 0 1 2.5-2.5zm0 1.5A1 1 0 0 0 3.5 9v5a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V9a1 1 0 0 0-1-1z"/>'
    cap = '<rect x="19.6" y="9.6" width="1.6" height="3.8" rx="0.8"/>'
    w = max(0.0, 12.4 * level / 100)
    fill = f'<rect x="4.3" y="8.8" width="{w:.2f}" height="5.4" rx="1"/>' if w > 0.3 else ""
    bolt = "M11.6 4.6 7.4 12h3.1l-1.1 6.4 4.3-7.6h-3.1z"
    head = ('<svg xmlns="http://www.w3.org/2000/svg" width="22" height="22" viewBox="0 0 22 22">'
            '<defs><style id="current-color-scheme" type="text/css">.ColorScheme-Text { color:#fcfcfc; }</style>')
    if not charging:
        return head + f'</defs><g class="ColorScheme-Text" fill="currentColor">{body}{cap}{fill}</g></svg>'
    # knock a halo out of the battery around the bolt, then draw the bolt
    return (head + f'<mask id="m"><rect width="22" height="22" fill="#fff"/><path d="{bolt}" fill="#000" stroke="#000" stroke-width="2.2" stroke-linejoin="round"/></mask></defs>'
            f'<g class="ColorScheme-Text" fill="currentColor"><g mask="url(#m)">{body}{cap}{fill}</g><path d="{bolt}"/></g></svg>')


def bluetooth_connected_svg():
    """Adwaita's Bluetooth rune, nudged left, with two signal arcs: shown while a device is connected
    (Plasma's network-bluetooth-activated), so it's distinguishable from "on, nothing connected"."""
    rune = recolour((ADW / "bluetooth-active-symbolic.svg").read_text())
    body = rune[rune.index("</defs>") + len("</defs>"):rune.rindex("</svg>")]
    arc = ('<path class="ColorScheme-Text" fill="none" stroke="currentColor" stroke-width="1.5" '
           'stroke-linecap="round" d="{}"/>')
    return (rune[:rune.index("</defs>") + len("</defs>")] +
            f'<g transform="translate(-2.4 0)">{body}</g>' +
            arc.format("M 11.6 5.4 A 3.1 3.1 0 0 1 11.6 10.6") +
            arc.format("M 13.6 3.6 A 5.4 5.4 0 0 1 13.6 12.4") + "</svg>")


def mapping():
    m = {}
    for lvl in range(0, 101, 10):
        b = f"battery-{lvl:03d}"
        a = f"battery-level-{lvl}"
        charging = f"{a}-charged" if lvl == 100 else f"{a}-charging"
        for prof in ("", "-profile-balanced", "-profile-performance", "-profile-powersave"):
            m[f"{b}{prof}"] = f"{a}-symbolic"
            m[f"{b}-charging{prof}"] = f"{charging}-symbolic"
    m.update({"battery-missing": "battery-missing-symbolic", "battery-empty": "battery-level-0-symbolic",
              "battery-full": "battery-level-100-symbolic", "battery-full-charging": "battery-level-100-charged-symbolic"})
    wifi = {0: "none", 20: "weak", 25: "weak", 40: "ok", 50: "ok", 60: "good", 75: "good", 80: "excellent", 100: "excellent"}
    for pct, name in wifi.items():
        for suf in ("", "-limited", "-locked"):
            m[f"network-wireless-{pct}{suf}"] = f"network-wireless-signal-{name}-symbolic"
        m[f"network-wireless-connected-{pct:02d}" if pct == 0 else f"network-wireless-connected-{pct}"] = f"network-wireless-signal-{name}-symbolic"
    for name in ("excellent", "good", "ok", "weak", "none"):
        m[f"network-wireless-signal-{name}"] = f"network-wireless-signal-{name}-symbolic"
    m.update({
        "network-wireless-acquiring": "network-wireless-acquiring-symbolic",
        "network-wireless-disconnected": "network-wireless-offline-symbolic",
        "network-wireless-off": "network-wireless-disabled-symbolic",
        "network-wireless-available": "network-wireless-signal-none-symbolic",
        "network-wired-activated": "network-wired-symbolic", "network-wired": "network-wired-symbolic",
        "network-wired-disconnected": "network-wired-disconnected-symbolic",
        "network-bluetooth": "bluetooth-active-symbolic", "network-bluetooth-inactive": "bluetooth-disabled-symbolic",
        "audio-volume-high": "audio-volume-high-symbolic", "audio-volume-medium": "audio-volume-medium-symbolic",
        "audio-volume-low": "audio-volume-low-symbolic", "audio-volume-muted": "audio-volume-muted-symbolic",
        "audio-volume-high-warning": "audio-volume-overamplified-symbolic", "audio-volume-high-danger": "audio-volume-overamplified-symbolic",
        "microphone-sensitivity-high": "microphone-sensitivity-high-symbolic", "microphone-sensitivity-medium": "microphone-sensitivity-medium-symbolic",
        "microphone-sensitivity-low": "microphone-sensitivity-low-symbolic", "microphone-sensitivity-muted": "microphone-sensitivity-muted-symbolic",
    })
    return m

def main():
    if OUT.exists():
        shutil.rmtree(OUT)
    d = OUT / "status/22"
    d.mkdir(parents=True)
    n = 0
    for breeze, adw in mapping().items():
        src = ADW / f"{adw}.svg"
        if not src.exists():
            continue
        svg = recolour(src.read_text())
        for name in (breeze, f"{breeze}-symbolic"):       # Plasma asks for either form
            (d / f"{name}.svg").write_text(svg)
            n += 1
    for lvl in range(0, 101, 10):                         # our own horizontal batteries replace Adwaita's vertical ones
        for charging in (False, True):
            svg = battery_svg(lvl, charging)
            base = f"battery-{lvl:03d}" + ("-charging" if charging else "")
            for prof in ("", "-profile-balanced", "-profile-performance", "-profile-powersave"):
                for name in (base + prof, base + prof + "-symbolic"):
                    (d / f"{name}.svg").write_text(svg)
    for name in ("network-bluetooth-activated", "network-bluetooth-activated-locked"):   # a device is connected
        for n2 in (name, name + "-symbolic"):
            (d / f"{n2}.svg").write_text(bluetooth_connected_svg())
    for name, lvl, ch in (("battery-full", 100, False), ("battery-full-charging", 100, True), ("battery-empty", 0, False)):
        for n2 in (name, name + "-symbolic"):
            (d / f"{n2}.svg").write_text(battery_svg(lvl, ch))
    (OUT / "index.theme").write_text(
        "[Icon Theme]\nName=Breeze Bold\nComment=Breeze with filled Adwaita status icons in the top bar\n"
        "Inherits=breeze-dark,breeze,hicolor\nDirectories=status/22\n\n"
        "[status/22]\nSize=22\nMinSize=16\nMaxSize=64\nType=Scalable\nContext=Status\n")
    print(f"built {n} icons in {OUT}")

if __name__ == "__main__":
    main()
