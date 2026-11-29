#!/usr/bin/env bash
# Meta+Shift+N: open the Today sticky note (same as Meta+N). Dictate into it with Handy's own shortcut.
WID=$(grep -oE '^activate widget [0-9]+=Meta\+N' ~/.config/kglobalshortcutsrc | head -1 | sed 's/=.*//')
exec qdbus-qt6 org.kde.kglobalaccel /component/plasmashell org.kde.kglobalaccel.Component.invokeShortcut "${WID:-activate widget 66}"
