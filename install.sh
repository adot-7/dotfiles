#!/usr/bin/env bash
# Install these dotfiles for the current user (KDE Plasma 6, Fedora).
# Existing files are backed up to ~/.config-backup/dotfiles-<timestamp>/ before being replaced.
#
#   ./install.sh            install configs, theme, KWin script, widgets, helpers
#   ./install.sh --dry-run  show what would be installed
set -euo pipefail
cd "$(dirname "$0")"
DRY=false; [[ "${1:-}" == "--dry-run" ]] && DRY=true
BACKUP="$HOME/.config-backup/dotfiles-$(date +%Y%m%d-%H%M%S)"

say() { printf '\033[1;36m==>\033[0m %s\n' "$*"; }

# copy a file or folder, replacing @HOME@ with this user's home directory
put() {
  local src="$1" dst="$2"
  if $DRY; then echo "    $src -> $dst"; return; fi
  if [[ -e "$dst" ]]; then mkdir -p "$BACKUP/$(dirname "${dst#$HOME/}")"; cp -a "$dst" "$BACKUP/${dst#$HOME/}"; fi
  mkdir -p "$(dirname "$dst")"; rm -rf "$dst"; cp -a "$src" "$dst"
  grep -rlI '@HOME@' "$dst" 2>/dev/null | while read -r f; do sed -i "s|@HOME@|$HOME|g" "$f"; done
}

say "Terminal and shell"
put config/ghostty/config                 "$HOME/.config/ghostty/config"
put config/ghostty/gtk.css                "$HOME/.config/ghostty/gtk.css"
put config/starship                       "$HOME/.config/starship-templates"
put config/ghostty/shaders                "$HOME/.config/ghostty/shaders"
put config/herdr/config.toml              "$HOME/.config/herdr/config.toml"
[[ -e "$HOME/.config/opencode/opencode.jsonc" ]] || put config/opencode/opencode.jsonc "$HOME/.config/opencode/opencode.jsonc"
put config/starship/starship.toml         "$HOME/.config/starship.toml"
put config/starship/starship-home.toml    "$HOME/.config/starship-home.toml"
put config/zsh/zshrc                      "$HOME/.zshrc"
put config/zsh/today-tools.zsh            "$HOME/.config/zsh/today-tools.zsh"   # ?? (ask Haiku for a command), p (project jump)
put config/zsh/keys.txt                   "$HOME/.config/zsh/keys.txt"          # Ctrl+/ or `keys`: every shortcut, searchable
put config/environment.d/10-local-bin.conf "$HOME/.config/environment.d/10-local-bin.conf"

say "Look: Klassy preset, Clear Glass Plasma style, GNOME-app colours"
put config/klassy/Adwaita_Glass.klpw      "$HOME/.local/share/klassy-presets/Adwaita_Glass.klpw"
put plasma/desktoptheme/clear-glass       "$HOME/.local/share/plasma/desktoptheme/clear-glass"
put config/gtk-4.0/libadwaita-kde.css     "$HOME/.config/gtk-4.0/libadwaita-kde.css"

say "Window management: maximize with gaps"
put plasma/kwin-scripts/maximize-gaps     "$HOME/.local/share/kwin/scripts/maximize-gaps"
put plasma/kwin-scripts/today-shortcuts   "$HOME/.local/share/kwin/scripts/today-shortcuts"   # Meta+` drop-down terminal, Meta+Shift+N sticky note
put plasma/kwin-scripts/window-memory     "$HOME/.local/share/kwin/scripts/window-memory"     # session-restored windows go back to their desktop and screen
put config/systemd/window-memory.service  "$HOME/.config/systemd/user/window-memory.service"  # stores the layout (today-hub/window-memory.py)
put config/dbus/org.adot.WindowMemory.service "$HOME/.local/share/dbus-1/services/org.adot.WindowMemory.service"   # starts it on demand at login
[[ -e "$HOME/.config/window-memory/relaunch.conf" ]] || put config/window-memory/relaunch.conf "$HOME/.config/window-memory/relaunch.conf"   # relaunch at login: on/off, deny list

say "Desktop widgets and their helpers"
# the same self-contained packages as on the KDE Store: helpers bundled in contents/code (see build-plasmoids.sh)
$DRY || ./build-plasmoids.sh >/dev/null
for w in plasma/plasmoids/*; do put "build/plasmoids/$(basename "$w")" "$HOME/.local/share/plasma/plasmoids/$(basename "$w")"; done
for f in today-hub/*.py today-hub/*.sh today-hub/phone-bot-icon.*; do put "$f" "$HOME/.local/share/today-hub/$(basename "$f")"; done
mkdir -p "$HOME/.local/bin" && ln -sf "$HOME/.local/share/today-hub/desk-layout.py" "$HOME/.local/bin/desk-layout"   # save/restore widget layouts
[[ -e "$HOME/.config/today-hub/config.json" ]] || put today-hub/config.example.json "$HOME/.config/today-hub/config.json"

say "Wallpaper colours (kde-material-you-colors)"
put config/material-you/config.conf       "$HOME/.config/kde-material-you-colors/config.conf"
put config/systemd/material-you-colors.service "$HOME/.config/systemd/user/material-you-colors.service"
put config/systemd/phone-bridge.service   "$HOME/.config/systemd/user/phone-bridge.service"   # Telegram phone bridge; idles until enabled in ~/.config/today-hub/phone.json
for u in today-digest.service today-digest.timer today-quick-terminal.service today-voice-note.service; do put "config/systemd/$u" "$HOME/.config/systemd/user/$u"; done

$DRY && exit 0

say "Applying"
grep -q "libadwaita-kde.css" "$HOME/.config/gtk-4.0/gtk.css" 2>/dev/null || echo "@import 'libadwaita-kde.css';" >> "$HOME/.config/gtk-4.0/gtk.css"
command -v klassy-settings >/dev/null && { klassy-settings -i "$HOME/.local/share/klassy-presets/Adwaita_Glass.klpw" -f >/dev/null 2>&1; klassy-settings -w "Adwaita Glass" >/dev/null 2>&1; } || echo "    (install klassy to apply the window style)"
kwriteconfig6 --file kwinrc --group org.kde.kdecoration2 --key library org.kde.klassy
kwriteconfig6 --file kwinrc --group org.kde.kdecoration2 --key theme Klassy
kwriteconfig6 --file kwinrc --group Plugins --key maximize-gapsEnabled true
kwriteconfig6 --file kwinrc --group Plugins --key today-shortcutsEnabled true
kwriteconfig6 --file kwinrc --group Plugins --key window-memoryEnabled true
# window rule: the Today sticky note (Meta+N) opens centred, on top, focused, without a taskbar entry
if ! grep -q "Description=Today note" "$HOME/.config/kwinrulesrc" 2>/dev/null; then
  R=today-note
  for kv in Description="Today note" wmclass=org.kde.plasmashell wmclassmatch=1 title="Today note" titlematch=1 \
            above=true aboverule=2 fsplevel=0 fsplevelrule=2 placement=5 placementrule=2 \
            skiptaskbar=true skiptaskbarrule=2 skipswitcher=true skipswitcherrule=2; do
    kwriteconfig6 --file kwinrulesrc --group "$R" --key "${kv%%=*}" "${kv#*=}"
  done
  rules=$(kreadconfig6 --file kwinrulesrc --group General --key rules)
  rules="${rules:+$rules,}$R"
  kwriteconfig6 --file kwinrulesrc --group General --key rules "$rules"
  kwriteconfig6 --file kwinrulesrc --group General --key count "$(tr ',' '\n' <<<"$rules" | grep -c .)"
fi
# Meta+` drop-down terminal and Meta+Shift+N (open the sticky note) come from the today-shortcuts KWin script (works without re-login)
kwriteconfig6 --file kglobalshortcutsrc --group kwin --key "Walk Through Windows of Current Application" $'Alt+`,Alt+`\tMeta+`,Walk Through Windows of Current Application'
qdbus-qt6 org.kde.KWin /KWin reconfigure 2>/dev/null || true
plasma-apply-desktoptheme clear-glass >/dev/null 2>&1 || true
# bolder top-bar icons (Breeze + filled Adwaita glyphs + macOS-style batteries)
python3 -I "$HOME/.local/share/today-hub/build-icons.py" && /usr/libexec/plasma-changeicons Breeze-Bold >/dev/null 2>&1 || true
xdg-mime default org.kde.dolphin.desktop inode/directory 2>/dev/null || true
# apps follow the wallpaper too: Firefox through Pywalfox (also install the Pywalfox add-on), VS Code, Obsidian
command -v uv >/dev/null && { uv tool install -q pywalfox 2>/dev/null; "$HOME/.local/bin/pywalfox" install >/dev/null 2>&1; } || true
python3 -I "$HOME/.local/share/today-hub/theme-apps.py" vscode-adopt 2>/dev/null || true
python3 -I "$HOME/.local/share/today-hub/theme-hook.py" >/dev/null 2>&1 || true
systemctl --user daemon-reload
systemctl --user enable --now material-you-colors.service 2>/dev/null || echo "    (install kde-material-you-colors to enable wallpaper colours)"
systemctl --user enable --now today-digest.timer 2>/dev/null || true
# yazi (terminal file manager) is not packaged for Fedora: fetch the official release binary
if ! command -v yazi >/dev/null && command -v gh >/dev/null; then
  t=$(mktemp -d) && gh release download -R sxyazi/yazi --pattern 'yazi-x86_64-unknown-linux-gnu.zip' -D "$t" 2>/dev/null \
    && unzip -q "$t"/*.zip -d "$t" && install -m755 "$t"/yazi-x86_64-unknown-linux-gnu/{yazi,ya} "$HOME/.local/bin/"; rm -rf "$t"
fi
systemctl --user enable --now window-memory.service 2>/dev/null || echo "    (window memory needs python3-dbus)"

cat <<EOF

Done. Backups of replaced files: $BACKUP
Next steps:
  - Add the widgets: right-click the desktop -> Enter Edit Mode -> Add Widgets -> Today, Agents, GitHub, Focus, Now Playing
  - Right-click Today -> Configure: your Obsidian vault and your calendar's private iCal address
    (or edit ~/.config/today-hub/config.json and ~/.config/today-hub/ical-url, chmod 600, as before).
    Calendar packages:  uv venv ~/.local/share/today-hub/.venv &&
    uv pip install --python ~/.local/share/today-hub/.venv/bin/python icalendar recurring-ical-events
  - Firefox: install the Pywalfox add-on (https://addons.mozilla.org/firefox/addon/pywalfox/), open it, press "Fetch Pywal colors".
  - Chrome: Settings -> Appearance -> Theme -> QT (follows the KDE colours live).
  - Log out and back in once.
EOF
