import QtQuick
import QtQuick.Layouts
import org.kde.plasma.plasmoid
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.components as PC3
import org.kde.plasma.plasma5support as P5Support
import org.kde.kirigami as Kirigami

PlasmoidItem {
    id: root
    readonly property bool onDesktop: Plasmoid.formFactor === PlasmaCore.Types.Planar
    Plasmoid.backgroundHints: onDesktop ? PlasmaCore.Types.NoBackground : PlasmaCore.Types.DefaultBackground
    preferredRepresentation: fullRepresentation

    readonly property color accent: Kirigami.Theme.highlightColor
    readonly property color textMain: Kirigami.Theme.textColor
    readonly property color textDim: Qt.rgba(textMain.r, textMain.g, textMain.b, 0.58)
    readonly property color card: Qt.rgba(1, 1, 1, 0.045)
    readonly property color cardBorder: Qt.rgba(1, 1, 1, 0.08)
    readonly property string helper: "/usr/bin/python3 -I @HOME@/.local/share/today-hub/agents.py"
    readonly property string herdr: "@HOME@/.local/bin/herdr"

    property var sessions: []
    property var standalone: []
    property var counts: ({ working: 0, blocked: 0, idle: 0, done: 0 })
    property bool showStopped: false

    P5Support.DataSource {
        id: exec
        engine: "executable"
        connectedSources: []
        property var callbacks: ({})
        onNewData: function (source, data) {
            var cb = callbacks[source]; delete callbacks[source]; disconnectSource(source)
            if (cb) { try { cb(JSON.parse(data["stdout"])) } catch (e) { } }
        }
        function run(cmd, cb) { var c = cmd + " #" + Date.now() + Math.random(); callbacks[c] = cb; connectSource(c) }
    }
    function refresh() {
        exec.run(helper, function (d) { root.sessions = d.sessions || []; root.standalone = d.standalone || []; root.counts = d.counts || root.counts })
    }
    function launch(cmd) { exec.run("setsid -f /usr/bin/ghostty -e " + cmd + " >/dev/null 2>&1", null) }
    function attach(name) { launch(name === "default" ? herdr : herdr + " session attach " + name) }
    function stopSession(name) { exec.run(herdr + " session stop " + name, function () { root.refresh() }) }
    Timer { interval: 5000; running: true; repeat: true; triggeredOnStart: true; onTriggered: root.refresh() }

    function statusColor(s) {
        if (s === "working") return root.accent
        if (s === "blocked") return Kirigami.Theme.negativeTextColor
        if (s === "done") return Kirigami.Theme.positiveTextColor
        return root.textDim
    }
    function statusText(s) { return s === "blocked" ? "needs you" : (s === "unknown" ? "" : s) }
    function fmtTokens(n) { if (!n && n !== 0) return ""; return n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? Math.round(n / 1e3) + "k" : String(n) }
    function ago(sec) { if (sec === undefined) return ""; return sec < 60 ? "just now" : sec < 3600 ? Math.round(sec / 60) + "m ago" : Math.round(sec / 3600) + "h ago" }
    function agentName(a) { return a === "shell" ? "shell" : a.charAt(0).toUpperCase() + a.slice(1) }
    function runningSessions() { return sessions.filter(function (s) { return s.status === "running" }) }
    function stoppedSessions() { return sessions.filter(function (s) { return s.status !== "running" }) }

    fullRepresentation: Item {
        Layout.preferredWidth: Kirigami.Units.gridUnit * 24
        Layout.preferredHeight: Kirigami.Units.gridUnit * 22
        Layout.minimumWidth: Kirigami.Units.gridUnit * 18
        Layout.minimumHeight: Kirigami.Units.gridUnit * 14

        component Pill: Rectangle {
            property string label
            property color tint
            radius: height / 2
            implicitHeight: pillText.implicitHeight + 6
            implicitWidth: pillText.implicitWidth + 16
            color: Qt.rgba(tint.r, tint.g, tint.b, 0.16)
            PC3.Label { id: pillText; anchors.centerIn: parent; text: parent.label; color: parent.tint; font.pixelSize: 11; font.weight: Font.DemiBold }
        }
        component SectionTitle: PC3.Label {
            font.pixelSize: 10; font.letterSpacing: 1.2; font.weight: Font.DemiBold; color: root.textDim
        }

        // One agent (or shell) row with its stats
        component AgentRow: ColumnLayout {
            id: row
            property var a
            Layout.fillWidth: true
            spacing: 3
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Rectangle {
                    width: 26; height: 26; radius: 8
                    color: row.a.agent === "shell" ? Qt.rgba(1, 1, 1, 0.06) : Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.18)
                    Kirigami.Icon {
                        visible: row.a.agent === "shell"
                        anchors.centerIn: parent; width: 14; height: 14
                        source: "utilities-terminal-symbolic"; color: root.textDim; isMask: true
                    }
                    PC3.Label {
                        visible: row.a.agent !== "shell"
                        anchors.centerIn: parent; text: row.a.agent.charAt(0).toUpperCase()
                        font.pixelSize: 12; font.weight: Font.Bold; color: root.accent
                    }
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 0
                    PC3.Label {
                        Layout.fillWidth: true; elide: Text.ElideRight; font.pixelSize: 12
                        text: root.agentName(row.a.agent) + "  ·  " + row.a.project + (row.a.model ? "  ·  " + row.a.model : "")
                    }
                    PC3.Label {
                        Layout.fillWidth: true; elide: Text.ElideMiddle; font.pixelSize: 10; color: root.textDim
                        text: row.a.title ? row.a.title : row.a.cwd
                    }
                }
                Rectangle {
                    visible: row.a.agent !== "shell" && root.statusText(row.a.status) !== ""
                    width: 7; height: 7; radius: 4
                    color: root.statusColor(row.a.status)
                    SequentialAnimation on opacity {
                        running: row.a.status === "working"; loops: Animation.Infinite
                        NumberAnimation { to: 0.25; duration: 700 } NumberAnimation { to: 1; duration: 700 }
                    }
                }
                PC3.Label {
                    visible: row.a.agent !== "shell"
                    text: root.statusText(row.a.status); color: root.statusColor(row.a.status); font.pixelSize: 11
                }
            }
            // context bar + numbers
            RowLayout {
                visible: row.a.contextPct !== undefined && row.a.contextPct !== null
                Layout.fillWidth: true
                Layout.leftMargin: 34
                spacing: 8
                Rectangle {
                    Layout.fillWidth: true
                    height: 4; radius: 2
                    color: Qt.rgba(1, 1, 1, 0.08)
                    Rectangle {
                        width: parent.width * Math.min(1, (row.a.contextPct || 0) / 100); height: parent.height; radius: 2
                        color: (row.a.contextPct || 0) >= 80 ? Kirigami.Theme.negativeTextColor : root.accent
                    }
                }
                PC3.Label {
                    font.pixelSize: 10; color: root.textDim; font.features: ({ "tnum": 1 })
                    text: (row.a.contextPct || 0) + "% of " + root.fmtTokens(row.a.window)
                          + (row.a.total ? "  ·  " + root.fmtTokens(row.a.total) + " total" : "")
                          + (row.a.idleSec !== undefined ? "  ·  " + root.ago(row.a.idleSec) : "")
                }
            }
        }

        GlassCard {
            anchors.fill: parent
            framed: root.onDesktop
            glow: 0.10
            ColumnLayout {
                anchors.fill: parent
                anchors.margins: root.onDesktop ? 0 : Kirigami.Units.largeSpacing
                spacing: Kirigami.Units.smallSpacing

                RowLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    PC3.Label { text: "Agents"; font.pixelSize: 18; font.weight: Font.DemiBold; Layout.fillWidth: true }
                    Pill { visible: root.counts.blocked > 0; label: root.counts.blocked + " need you"; tint: Kirigami.Theme.negativeTextColor }
                    Pill { visible: root.counts.working > 0; label: root.counts.working + " working"; tint: root.accent }
                    Pill { visible: root.counts.idle > 0; label: root.counts.idle + " idle"; tint: root.textDim }
                    PC3.ToolButton {
                        icon.name: "list-add"; flat: true; onClicked: root.launch(root.herdr)
                        PC3.ToolTip.text: "Open herdr"; PC3.ToolTip.visible: hovered
                    }
                }

                Flickable {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    contentHeight: col.implicitHeight
                    ColumnLayout {
                        id: col
                        width: parent.width
                        spacing: Kirigami.Units.smallSpacing

                        Repeater {
                            model: root.runningSessions()
                            delegate: Rectangle {
                                required property var modelData
                                Layout.fillWidth: true
                                radius: 12; color: root.card; border.color: root.cardBorder
                                implicitHeight: sesCol.implicitHeight + 16
                                ColumnLayout {
                                    id: sesCol
                                    anchors.fill: parent; anchors.margins: 8
                                    spacing: 6
                                    RowLayout {
                                        Layout.fillWidth: true
                                        Rectangle {
                                            width: 8; height: 8; radius: 4
                                            color: modelData.attached ? Kirigami.Theme.positiveTextColor : Kirigami.Theme.neutralTextColor
                                        }
                                        ColumnLayout {
                                            Layout.fillWidth: true
                                            spacing: 0
                                            PC3.Label { text: modelData.name; font.weight: Font.DemiBold; Layout.fillWidth: true; elide: Text.ElideRight }
                                            PC3.Label {
                                                text: (modelData.attached ? "attached" : "in background")
                                                      + "  ·  " + modelData.tabs + (modelData.tabs === 1 ? " tab" : " tabs")
                                                      + (modelData.tokens ? "  ·  " + root.fmtTokens(modelData.tokens) + " tokens" : "")
                                                color: root.textDim; font.pixelSize: 10
                                            }
                                        }
                                        PC3.ToolButton { text: "Open"; flat: true; font.pixelSize: 11; onClicked: root.attach(modelData.name) }
                                        PC3.ToolButton {
                                            icon.name: "media-playback-stop"; flat: true
                                            onClicked: root.stopSession(modelData.name)
                                            PC3.ToolTip.text: "Stop " + modelData.name + " (ends its shells and agents)"; PC3.ToolTip.visible: hovered
                                        }
                                    }
                                    Repeater { model: modelData.panes; delegate: AgentRow { required property var modelData; a: modelData } }
                                }
                            }
                        }

                        SectionTitle { visible: root.standalone.length > 0; text: "OUTSIDE HERDR"; Layout.topMargin: 4 }
                        Repeater { model: root.standalone; delegate: AgentRow { required property var modelData; a: modelData } }

                        RowLayout {
                            visible: root.stoppedSessions().length > 0
                            Layout.fillWidth: true
                            Layout.topMargin: 4
                            SectionTitle { text: "STOPPED SESSIONS · " + root.stoppedSessions().length; Layout.fillWidth: true }
                            PC3.ToolButton { text: root.showStopped ? "Hide" : "Show"; flat: true; font.pixelSize: 11; onClicked: root.showStopped = !root.showStopped }
                        }
                        Flow {
                            visible: root.showStopped
                            Layout.fillWidth: true
                            spacing: 6
                            Repeater {
                                model: root.stoppedSessions()
                                delegate: PC3.Button {
                                    required property var modelData
                                    text: modelData.name
                                    font.pixelSize: 11
                                    onClicked: root.attach(modelData.name)
                                    PC3.ToolTip.text: "Start and open " + modelData.name; PC3.ToolTip.visible: hovered
                                }
                            }
                        }

                        PC3.Label {
                            visible: root.runningSessions().length === 0 && root.standalone.length === 0
                            Layout.fillWidth: true; Layout.topMargin: Kirigami.Units.largeSpacing
                            horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; color: root.textDim
                            text: "No agents running. Open a stopped session or press + to start herdr."
                        }
                    }
                }
            }
        }
    }
}
