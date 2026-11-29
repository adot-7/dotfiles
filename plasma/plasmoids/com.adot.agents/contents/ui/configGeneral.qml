import QtQuick
import QtQuick.Layouts
import QtQuick.Controls as QQC2
import org.kde.kirigami as Kirigami
import org.kde.kcmutils as KCM

// Settings for Agents. All optional: empty fields are found automatically.
KCM.SimpleKCM {
    property alias cfg_herdrPath: herdrPath.text
    property alias cfg_codexbarPath: codexbarPath.text
    property string cfg_terminal
    property string cfg_herdrPathDefault
    property string cfg_codexbarPathDefault
    property string cfg_terminalDefault

    readonly property var terminals: [["", "Automatic (first one installed)"], ["ghostty", "Ghostty"], ["konsole", "Konsole"],
                                      ["kitty", "kitty"], ["alacritty", "Alacritty"], ["wezterm", "WezTerm"]]

    Kirigami.FormLayout {
        QQC2.TextField { id: herdrPath; Kirigami.FormData.label: "herdr:"; Layout.minimumWidth: Kirigami.Units.gridUnit * 16; placeholderText: "automatic (~/.local/bin/herdr or PATH)" }
        QQC2.TextField { id: codexbarPath; Kirigami.FormData.label: "CodexBar CLI:"; Layout.minimumWidth: Kirigami.Units.gridUnit * 16; placeholderText: "automatic (optional, for usage limits)" }
        QQC2.ComboBox {
            Kirigami.FormData.label: "Terminal:"
            model: terminals.map(function (t) { return t[1] })
            currentIndex: Math.max(0, terminals.findIndex(function (t) { return t[0] === cfg_terminal }))
            onActivated: function (i) { cfg_terminal = terminals[i][0] }
        }
        QQC2.Label {
            Layout.fillWidth: true; Layout.maximumWidth: Kirigami.Units.gridUnit * 24
            wrapMode: Text.WordWrap; opacity: 0.7; font: Kirigami.Theme.smallFont
            text: "herdr (herdr.dev) runs the agent sessions. Claude Code and Codex agents started outside herdr show up too. Usage limits need the CodexBar CLI (github.com/Lucenx9/codexbar-plasma installs it); without it the Limits card stays hidden."
        }
    }
}
