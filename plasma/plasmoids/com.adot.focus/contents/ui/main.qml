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
    readonly property color textDim: Qt.rgba(textMain.r, textMain.g, textMain.b, 0.70)
    readonly property color card: Qt.rgba(1, 1, 1, 0.045)
    readonly property color cardBorder: Qt.rgba(1, 1, 1, 0.08)
    readonly property string hub: "@HOME@/.local/share/today-hub/.venv/bin/python @HOME@/.local/share/today-hub/hub.py"

    property int focusMin: 25
    property int breakMin: 5
    property string mode: "focus"            // "focus" | "break"
    property bool running: false
    property int total: focusMin * 60
    property int remaining: total
    property var tasks: []                  // open tasks from Tasks.md
    property int taskIndex: -1              // -1 = no task
    property var finishedTask: null         // task of the focus session that just ended
    property int sessionsToday: 0
    property int minutesToday: 0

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
    function enc(s) { return "'" + encodeURIComponent(s).replace(/'/g, "%27") + "'" }
    function shellQuote(s) { return "'" + String(s).replace(/'/g, "'\\''") + "'" }
    function loadTasks() {
        exec.run(hub + " tasks", function (d) {
            var all = (d.tasks || []).filter(function (t) { return !t.done })
            var open = all.filter(function (t) { return t.section !== "later" }).concat(all.filter(function (t) { return t.section === "later" }))
            var keep = root.taskIndex >= 0 && root.tasks[root.taskIndex] ? root.tasks[root.taskIndex].text : ""
            root.tasks = open
            root.taskIndex = -1
            for (var i = 0; i < open.length; i++) if (open[i].text === keep) root.taskIndex = i
        })
        exec.run(hub + " focus-today", function (d) { root.sessionsToday = d.sessions; root.minutesToday = d.minutes })
    }
    function notify(title, body) {
        exec.run("notify-send -a Focus -i chronometer " + shellQuote(title) + " " + shellQuote(body), null)
        exec.run("canberra-gtk-play -i complete", null)
    }
    function currentTask() { return taskIndex >= 0 && tasks[taskIndex] ? tasks[taskIndex] : null }

    function setMode(m) {
        mode = m
        total = (m === "focus" ? focusMin : breakMin) * 60
        remaining = total
    }
    function preset(f, b) { focusMin = f; breakMin = b; running = false; setMode("focus") }
    function reset() { running = false; setMode(mode) }
    function finish() {
        running = false
        if (mode === "focus") {
            var t = currentTask()
            finishedTask = t
            exec.run(hub + " log-focus " + focusMin + " " + enc(t ? t.text : ""), function (d) {
                root.sessionsToday = d.sessions; root.minutesToday = d.minutes
            })
            notify("Focus session done", (t ? t.text + " · " : "") + "take a " + breakMin + " min break")
            setMode("break")
            running = true                     // breaks start on their own
        } else {
            notify("Break over", "Ready for the next focus session")
            setMode("focus")
        }
    }
    function markFinishedDone() {
        if (!finishedTask) return
        exec.run(hub + " toggle-task " + finishedTask.id + " " + enc(finishedTask.text), function () { root.finishedTask = null; root.loadTasks() })
    }

    Timer {
        interval: 1000; repeat: true; running: root.running
        onTriggered: { if (root.remaining > 0) root.remaining--; if (root.remaining <= 0) root.finish() }
    }
    Timer { interval: 10000; running: true; repeat: true; triggeredOnStart: true; onTriggered: if (!root.running) root.loadTasks() }

    function mmss(s) { var m = Math.floor(s / 60), r = s % 60; return m + ":" + (r < 10 ? "0" : "") + r }

    fullRepresentation: Item {
        Layout.preferredWidth: Kirigami.Units.gridUnit * 17
        Layout.preferredHeight: Kirigami.Units.gridUnit * 22
        Layout.minimumWidth: Kirigami.Units.gridUnit * 14
        Layout.minimumHeight: Kirigami.Units.gridUnit * 18

        component Chip: MouseArea {
            property string label
            property bool active: false
            implicitWidth: chipText.implicitWidth + 18
            implicitHeight: chipText.implicitHeight + 8
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            Rectangle {
                anchors.fill: parent; radius: height / 2
                color: parent.active ? Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.22) : (parent.containsMouse ? Qt.rgba(1, 1, 1, 0.07) : Qt.rgba(1, 1, 1, 0.04))
                border.color: parent.active ? root.accent : "transparent"
            }
            PC3.Label { id: chipText; anchors.centerIn: parent; text: parent.label; font.pixelSize: 12; color: parent.active ? root.accent : root.textMain }
        }

        GlassCard {
            anchors.fill: parent
            framed: root.onDesktop
            glow: 0.22
            ColumnLayout {
                anchors.fill: parent
                anchors.margins: root.onDesktop ? 0 : Kirigami.Units.largeSpacing
                spacing: Kirigami.Units.largeSpacing

                RowLayout {
                    Layout.fillWidth: true
                    PC3.Label { text: "Focus"; font.pixelSize: 18; font.weight: Font.DemiBold; Layout.fillWidth: true }
                    PC3.Label {
                        text: root.tasks.filter(function (t) { return t.section !== "later" }).length + " for today · " + root.minutesToday + " min focused"
                        color: root.textDim; font.pixelSize: 12
                    }
                }

                // progress ring
                Item {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.minimumHeight: Kirigami.Units.gridUnit * 8
                    Canvas {
                        id: ring
                        readonly property real size: Math.min(parent.width, parent.height)
                        width: size; height: size
                        anchors.centerIn: parent
                        property real progress: root.total > 0 ? 1 - root.remaining / root.total : 0
                        property color fg: root.mode === "focus" ? root.accent : Kirigami.Theme.positiveTextColor
                        onProgressChanged: requestPaint()
                        onFgChanged: requestPaint()
                        onWidthChanged: requestPaint()
                        onPaint: {
                            var ctx = getContext("2d"), r = width / 2 - 8
                            ctx.reset()
                            ctx.lineWidth = 7; ctx.lineCap = "round"
                            ctx.strokeStyle = Qt.rgba(1, 1, 1, 0.08)
                            ctx.beginPath(); ctx.arc(width / 2, height / 2, r, 0, 2 * Math.PI); ctx.stroke()
                            if (progress > 0) {
                                ctx.strokeStyle = fg
                                ctx.beginPath(); ctx.arc(width / 2, height / 2, r, -Math.PI / 2, -Math.PI / 2 + 2 * Math.PI * progress); ctx.stroke()
                            }
                        }
                    }
                    ColumnLayout {
                        anchors.centerIn: ring
                        spacing: 0
                        PC3.Label {
                            Layout.alignment: Qt.AlignHCenter
                            text: root.mmss(root.remaining)
                            font.family: "Inter Display"; font.weight: Font.Light
                            font.pixelSize: Math.max(28, ring.size * 0.2)
                            font.features: ({ "tnum": 1 })
                        }
                        PC3.Label {
                            Layout.alignment: Qt.AlignHCenter
                            text: root.mode === "focus" ? (root.running ? "Focusing" : "Focus") : "Break"
                            color: root.mode === "focus" ? root.accent : Kirigami.Theme.positiveTextColor
                            font.pixelSize: 13; font.weight: Font.DemiBold; font.letterSpacing: 1.2
                            font.capitalization: Font.AllUppercase
                        }
                    }
                }

                // task picker
                PC3.ComboBox {
                    Layout.fillWidth: true
                    enabled: !root.running || root.mode === "break"
                    model: ["No task"].concat(root.tasks.map(function (t) { return (t.section === "later" ? "Later · " : "") + t.text }))
                    currentIndex: root.taskIndex + 1
                    onActivated: function (i) { root.taskIndex = i - 1 }
                }

                // after a focus session: offer to tick the task
                Rectangle {
                    visible: root.finishedTask !== null
                    Layout.fillWidth: true
                    implicitHeight: doneRow.implicitHeight + 12
                    radius: 10
                    color: Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.12)
                    RowLayout {
                        id: doneRow
                        anchors.fill: parent; anchors.margins: 6; anchors.leftMargin: 10
                        PC3.Label { text: "Finished it?"; Layout.fillWidth: true; font.pixelSize: 13 }
                        PC3.ToolButton { text: "Mark done"; flat: true; font.pixelSize: 12; onClicked: root.markFinishedDone() }
                        PC3.ToolButton { icon.name: "window-close-symbolic"; flat: true; onClicked: root.finishedTask = null }
                    }
                }

                // presets
                RowLayout {
                    Layout.alignment: Qt.AlignHCenter
                    spacing: 6
                    Chip { label: "25 / 5";  active: root.focusMin === 25; onClicked: root.preset(25, 5) }
                    Chip { label: "50 / 10"; active: root.focusMin === 50; onClicked: root.preset(50, 10) }
                    Chip { label: "90 / 15"; active: root.focusMin === 90; onClicked: root.preset(90, 15) }
                }

                // controls
                RowLayout {
                    Layout.alignment: Qt.AlignHCenter
                    spacing: Kirigami.Units.largeSpacing
                    PC3.ToolButton { icon.name: "view-refresh-symbolic"; flat: true; onClicked: root.reset(); PC3.ToolTip.text: "Reset"; PC3.ToolTip.visible: hovered }
                    MouseArea {
                        implicitWidth: 52; implicitHeight: 52
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.running = !root.running
                        Rectangle { anchors.fill: parent; radius: width / 2; color: root.accent }
                        Kirigami.Icon {
                            anchors.centerIn: parent; width: 22; height: 22
                            source: root.running ? "media-playback-pause" : "media-playback-start"
                            color: Kirigami.Theme.highlightedTextColor; isMask: true
                        }
                    }
                    PC3.ToolButton { icon.name: "media-skip-forward"; flat: true; onClicked: root.finish(); PC3.ToolTip.text: root.mode === "focus" ? "End focus now" : "Skip break"; PC3.ToolTip.visible: hovered }
                }
            }
        }
    }
}
