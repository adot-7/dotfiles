#!/usr/bin/env bash
# Meta+Shift+N: first press opens the sticky note and starts Handy recording; second press stops it,
# and Handy types the transcript into the note. (Meta+N alone opens the note without recording.)
STATE="${XDG_RUNTIME_DIR:-/tmp}/today-voice-note"
if [[ -e "$STATE" ]] && (( $(date +%s) - $(stat -c %Y "$STATE") < 600 )); then
    rm -f "$STATE"
    handy --toggle-transcription
    exit 0
fi
# open the note through the Today widget's own global shortcut (the one bound to Meta+N)
WID=$(grep -oE '^activate widget [0-9]+=Meta\+N' ~/.config/kglobalshortcutsrc | head -1 | sed 's/=.*//')
qdbus-qt6 org.kde.kglobalaccel /component/plasmashell org.kde.kglobalaccel.Component.invokeShortcut "${WID:-activate widget 66}"
sleep 0.45                       # let the note window take focus before Handy starts typing into it
touch "$STATE"
handy --toggle-transcription
