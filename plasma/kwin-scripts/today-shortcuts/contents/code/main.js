// Global shortcuts that start small systemd user units. Shortcuts added to a running session through
// .desktop files stay inactive until the next login; ones a KWin script registers work immediately.
// Rebind them in System Settings > Shortcuts > KWin.
function startUnit(unit) {
    callDBus("org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager",
             "StartUnit", unit, "replace");
}
registerShortcut("Today: drop-down terminal", "Toggle Ghostty's drop-down terminal", "Meta+`",
                 function () { startUnit("today-quick-terminal.service"); });
registerShortcut("Today: open note", "Open the sticky note (dictate into it with Handy)", "Meta+Shift+N",
                 function () { startUnit("today-voice-note.service"); });
