import QtQuick
import QtQuick.Window
import QtQuick.Layouts
import QtQuick.Controls as QQC2
import org.kde.plasma.components as PC3
import org.kde.kirigami as Kirigami

// Sticky-note popup for longer thoughts: type, entry (kept exactly as written), links/resources.
// Esc closes and keeps the draft; Ctrl+Enter saves and closes.
Window {
    id: win
    width: 440; height: 400
    minimumWidth: 340; minimumHeight: 300
    flags: Qt.Window | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
    color: "transparent"
    title: "Today note"

    property color accent: Kirigami.Theme.highlightColor
    property var saveFn: null                    // function(kind, entry, links, callback(result))
    property string kind: "log"
    property string status: ""
    property bool busy: false
    readonly property var kinds: [["log", "Log"], ["win", "Win"], ["learning", "Learning"], ["idea", "Idea"], ["video idea", "Video idea"]]
    readonly property color textMain: Kirigami.Theme.textColor
    readonly property color textDim: Qt.rgba(textMain.r, textMain.g, textMain.b, 0.70)
    readonly property color field: Qt.rgba(textMain.r, textMain.g, textMain.b, 0.06)
    readonly property color fieldBorder: Qt.rgba(textMain.r, textMain.g, textMain.b, 0.12)

    function openNote(prefill) {
        if (prefill && prefill.trim() !== "") entry.text = prefill
        status = ""
        show(); raise(); requestActivate()
        entry.forceActiveFocus()
        entry.cursorPosition = entry.text.length
        refocus.restart()
    }
    // the first activation request can arrive before KWin has mapped the window; ask again shortly after
    Timer { id: refocus; interval: 180; onTriggered: { win.raise(); win.requestActivate(); entry.forceActiveFocus() } }
    // Say or type the type first ("idea: ...", "video idea ...", "win ...", "learned ...") and the chip
    // follows; the keyword is dropped when saving. Picking a chip yourself turns this off for the note.
    property bool kindManual: false
    readonly property var kindWords: [["video idea", "video idea"], ["idea", "idea"], ["win", "win"],
                                      ["learning", "learning"], ["learned", "learning"], ["til", "learning"], ["log", "log"]]
    function leadingKind(text) {
        var s = text.replace(/^\s+/, "").toLowerCase()
        for (var i = 0; i < kindWords.length; i++) {
            var w = kindWords[i][0]
            if (s.indexOf(w) === 0 && /^[\s:,.\-–—]/.test(s.charAt(w.length) || "x") ) return { kind: kindWords[i][1], len: text.length - s.length + w.length }
        }
        return null
    }
    function submit() {
        if (busy || entry.text.trim() === "" || !saveFn) return
        var text = entry.text, lead = leadingKind(text)
        if (lead && (!kindManual || lead.kind === kind)) {
            kind = lead.kind
            text = text.slice(lead.len).replace(/^[\s:,.\-–—]+/, "")
        }
        busy = true; status = "Saving…"
        saveFn(kind, text, links.text, function (d) {
            busy = false
            if (!d || !d.ok) { status = (d && d.error) || "Couldn't save"; return }
            entry.text = ""; links.text = ""; kind = "log"; kindManual = false
            win.close()
        })
    }

    Shortcut { sequence: "Esc"; onActivated: win.close() }
    Shortcut { sequences: ["Ctrl+Return", "Ctrl+Enter"]; onActivated: win.submit() }

    Rectangle {
        id: body
        anchors.fill: parent
        radius: 18
        color: Qt.rgba(Kirigami.Theme.backgroundColor.r, Kirigami.Theme.backgroundColor.g, Kirigami.Theme.backgroundColor.b, 0.96)
        border.color: fieldBorder
        border.width: 1

        // accent wash at the top, like the desktop cards
        Rectangle {
            anchors { left: parent.left; right: parent.right; top: parent.top; margins: 1 }
            height: 90; radius: 17
            gradient: Gradient {
                GradientStop { position: 0; color: Qt.rgba(win.accent.r, win.accent.g, win.accent.b, 0.16) }
                GradientStop { position: 1; color: "transparent" }
            }
        }

        DragHandler { target: null; onActiveChanged: if (active) win.startSystemMove() }

        ColumnLayout {
            anchors.fill: parent
            anchors.margins: 16
            spacing: 10

            RowLayout {
                Layout.fillWidth: true
                Kirigami.Icon { source: "draw-freehand-symbolic"; implicitWidth: 18; implicitHeight: 18; color: win.accent }
                PC3.Label { text: "New note"; font.pixelSize: 15; font.weight: Font.DemiBold }
                PC3.Label { text: Qt.formatDateTime(new Date(), "ddd d MMM, h:mm AP"); font.pixelSize: 12; color: win.textDim; Layout.fillWidth: true }
                PC3.ToolButton { icon.name: "window-close-symbolic"; flat: true; implicitWidth: 26; implicitHeight: 26; onClicked: win.close() }
            }

            Flow {
                Layout.fillWidth: true
                spacing: 6
                Repeater {
                    model: win.kinds
                    delegate: Rectangle {
                        required property var modelData
                        readonly property bool on: win.kind === modelData[0]
                        implicitWidth: chipLabel.implicitWidth + 20; implicitHeight: 26; radius: 13
                        color: on ? win.accent : win.field
                        border.color: on ? win.accent : win.fieldBorder
                        PC3.Label { id: chipLabel; anchors.centerIn: parent; text: parent.modelData[1]; font.pixelSize: 12
                                    font.weight: parent.on ? Font.DemiBold : Font.Normal
                                    color: parent.on ? Kirigami.Theme.highlightedTextColor : win.textMain }
                        MouseArea { anchors.fill: parent; cursorShape: Qt.PointingHandCursor; onClicked: { win.kind = parent.modelData[0]; win.kindManual = true } }
                    }
                }
            }

            Rectangle {
                Layout.fillWidth: true; Layout.fillHeight: true
                radius: 12; color: win.field
                border.color: entry.activeFocus ? win.accent : win.fieldBorder
                QQC2.ScrollView {
                    anchors.fill: parent; anchors.margins: 4
                    PC3.TextArea {
                        id: entry
                        wrapMode: TextEdit.Wrap
                        onTextChanged: { if (!win.kindManual) { var l = win.leadingKind(text); win.kind = l ? l.kind : "log" } }
                        font.pixelSize: 14
                        placeholderText: "Write it exactly as it comes…"
                        background: Item {}
                        KeyNavigation.priority: KeyNavigation.BeforeItem
                        KeyNavigation.tab: links
                    }
                }
            }

            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 64
                radius: 12; color: win.field
                border.color: links.activeFocus ? win.accent : win.fieldBorder
                QQC2.ScrollView {
                    anchors.fill: parent; anchors.margins: 2
                    PC3.TextArea {
                        id: links
                        wrapMode: TextEdit.Wrap
                        font.pixelSize: 12
                        placeholderText: "Links, resources, voice-note transcript (one per line)"
                        background: Item {}
                        KeyNavigation.priority: KeyNavigation.BeforeItem
                        KeyNavigation.backtab: entry
                    }
                }
            }

            RowLayout {
                Layout.fillWidth: true
                PC3.Label {
                    Layout.fillWidth: true
                    text: win.status !== "" ? win.status : "Ctrl+Enter save  ·  Esc close (draft kept)"
                    font.pixelSize: 11; color: win.textDim; elide: Text.ElideRight
                }
                PC3.Button {
                    text: "Save"
                    icon.name: "document-save-symbolic"
                    enabled: !win.busy && entry.text.trim() !== ""
                    onClicked: win.submit()
                }
            }
        }
    }
}
