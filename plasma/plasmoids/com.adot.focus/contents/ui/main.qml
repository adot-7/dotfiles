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
    // the helper ships inside this package (contents/code/hub.py); resolve it from wherever Plasma installed it
    function codePath(name) { return decodeURIComponent(Qt.resolvedUrl("../code/" + name).toString().replace(/^file:\/\//, "")) }
    readonly property string hub: "/usr/bin/python3 -I " + shellQuote(codePath("hub.py")) + " --widget focus"

    // Timer state lives in ~/.local/state/today-hub/focus.json (via hub.py), shared by every Focus widget
    // on every screen; each widget watches that file and the tasks folder and refreshes the moment they change.
    property var st: ({ mode: "focus", focusMin: 25, breakMin: 5, running: false, endsAt: 0, remaining: 1500, task: "", finished: "", seg: "" })
    readonly property int focusMin: st.focusMin
    readonly property int breakMin: st.breakMin
    readonly property string mode: st.mode
    readonly property bool running: st.running
    readonly property int total: (mode === "focus" ? focusMin : breakMin) * 60
    property double nowMs: Date.now()
    readonly property int remaining: running ? Math.max(0, Math.ceil((st.endsAt - nowMs) / 1000)) : st.remaining
    property var tasks: []                  // open tasks, Today first
    readonly property int taskIndex: { for (var i = 0; i < tasks.length; i++) if (tasks[i].text === st.task) return i; return -1 }
    readonly property string finishedTask: st.finished || ""
    property int sessionsToday: 0
    property int minutesToday: 0
    property string finishingSeg: ""

    P5Support.DataSource {
        id: exec
        engine: "executable"
        connectedSources: []
        property var callbacks: ({})
        onNewData: function (source, data) {
            var cbs = callbacks[source] || []; delete callbacks[source]; disconnectSource(source)
            var d; try { d = JSON.parse(data["stdout"]) } catch (e) { return }
            for (var i = 0; i < cbs.length; i++) if (cbs[i]) cbs[i](d)
        }
        // The command itself is the source name: P5Support keeps every source name it has seen as a property
        // forever, so unique names per call made Plasma slower with every refresh. Identical calls in flight share one run.
        function run(cmd, cb) { if (callbacks[cmd]) { callbacks[cmd].push(cb); return } callbacks[cmd] = [cb]; connectSource(cmd) }
    }
    function enc(s) { return "'" + encodeURIComponent(s).replace(/'/g, "%27") + "'" }
    function shellQuote(s) { return "'" + String(s).replace(/'/g, "'\\''") + "'" }
    function applyState(d) {
        if (d && d.state) root.st = d.state
        if (d && d.sessions !== undefined) { root.sessionsToday = d.sessions; root.minutesToday = d.minutes }
    }
    function loadState() { exec.run(hub + " focus-get", applyState) }
    function setState(patch) { exec.run(hub + " focus-set " + enc(JSON.stringify(patch)), applyState) }
    function loadTasks() {
        exec.run(hub + " tasks", function (d) {
            var all = (d.tasks || []).filter(function (t) { return !t.done })
            root.tasks = all.filter(function (t) { return t.section !== "later" }).concat(all.filter(function (t) { return t.section === "later" }))
        })
    }
    function notify(title, body) {
        exec.run("notify-send -a Focus -i chronometer " + shellQuote(title) + " " + shellQuote(body), null)
        exec.run("canberra-gtk-play -i complete", null)
    }
    function currentTask() { return taskIndex >= 0 ? tasks[taskIndex] : null }
    function selectTask(i) { setState({ task: i >= 0 && tasks[i] ? tasks[i].text : "" }) }
    function preset(f, b) { setState({ action: "preset", focusMin: f, breakMin: b }) }
    function reset() { setState({ action: "reset" }) }
    function toggleRunning() { setState({ action: "toggle" }) }
    // every widget asks; hub.py lets exactly one claim the end of a segment, and only that one notifies
    function finish(force) {
        if (!force && finishingSeg === st.seg) return
        finishingSeg = st.seg
        exec.run(hub + " focus-finish " + st.seg + (force ? " force" : ""), function (d) {
            root.applyState(d)
            if (d && d.claimed && d.notify) root.notify(d.notify[0], d.notify[1])
        })
    }
    function markFinishedDone() {
        if (!finishedTask) return
        exec.run(hub + " toggle-task x:0 " + enc(finishedTask), function () { root.setState({ finished: "" }); root.loadTasks() })
    }

    Timer {
        interval: 500; repeat: true; running: root.running
        onTriggered: { root.nowMs = Date.now(); if (root.remaining <= 0) root.finish(false) }
    }
    // instant refresh: wait for a change to the timer state or Tasks.md, reload, wait again
    property var watchDirs: null
    property string watching: ""
    property double watchStarted: 0
    P5Support.DataSource {
        id: watcher
        engine: "executable"
        connectedSources: []
        onNewData: function (source, data) {
            disconnectSource(source)
            root.loadState(); root.loadTasks()
            if (Date.now() - root.watchStarted < 1000) rearm.restart(); else Qt.callLater(root.watch)   // don't spin if inotifywait fails
        }
    }
    Timer { id: rearm; interval: 10000; onTriggered: root.watch() }
    function watch() {
        if (!watchDirs || !watchDirs.inotify) return
        watchStarted = Date.now()
        var t = watchDirs.tasks && watchDirs.tasksPattern
        watching = "inotifywait -qq -t 900 -e close_write,moved_to,delete --include "
                   + shellQuote("(" + (t ? watchDirs.tasksPattern.replace(/\$$/, "") + "|" : "") + "focus\\.json)$") + " "
                   + (t ? shellQuote(watchDirs.tasks) + " " : "") + shellQuote(watchDirs.state)
        watcher.connectSource(watching)   // fixed name: see exec.run
    }
    function loadWatchDirs() {
        exec.run(hub + " watch-dirs", function (d) {
            if (root.watchDirs && JSON.stringify(d) === JSON.stringify(root.watchDirs) && root.watching) return
            if (root.watching) { watcher.disconnectSource(root.watching); root.watching = "" }   // tasks file changed in the settings
            root.watchDirs = d; root.watch()
        })
    }
    // settings page -> hub.py; empty fields use the Today widget's settings (or ~/.config/today-hub/config.json)
    function applySettings(then) {
        var c = Plasmoid.configuration
        exec.run(hub + " configure " + enc(JSON.stringify({ vault_dir: c.vaultDir, tasks: c.tasksFile })), then)
    }
    Connections {
        target: Plasmoid.configuration
        function onValueChanged() { settingsTimer.restart() }
    }
    Timer { id: settingsTimer; interval: 800; onTriggered: root.applySettings(function () { root.loadTasks(); root.loadState(); root.loadWatchDirs() }) }
    Component.onCompleted: applySettings(function () { root.loadState(); root.loadTasks(); root.loadWatchDirs() })
    Timer { interval: 60000; running: true; repeat: true; onTriggered: { root.loadTasks(); root.loadState() } }   // fallback

    function mmss(s) { var m = Math.floor(s / 60), r = s % 60; return m + ":" + (r < 10 ? "0" : "") + r }

    fullRepresentation: Item {
        // on the desktop the size you give it wins: Plasma grows widgets smaller than their preferred size back on load
        Layout.preferredWidth: (Plasmoid.formFactor === PlasmaCore.Types.Planar) ? Kirigami.Units.gridUnit * 12 : Kirigami.Units.gridUnit * 17
        Layout.preferredHeight: (Plasmoid.formFactor === PlasmaCore.Types.Planar) ? Kirigami.Units.gridUnit * 14 : Kirigami.Units.gridUnit * 22
        Layout.minimumWidth: Kirigami.Units.gridUnit * 12
        Layout.minimumHeight: Kirigami.Units.gridUnit * 14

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
                    id: taskBox
                    Layout.fillWidth: true
                    enabled: !root.running || root.mode === "break"
                    model: ["No task"].concat(root.tasks.map(function (t) { return (t.section === "later" ? "Later · " : "") + t.text }))
                    currentIndex: root.taskIndex + 1
                    onActivated: function (i) { root.selectTask(i - 1) }
                    // a new model resets ComboBox to the first entry; put the shared task back afterwards
                    onModelChanged: Qt.callLater(function () { taskBox.currentIndex = Qt.binding(function () { return root.taskIndex + 1 }) })
                }

                // after a focus session: offer to tick the task
                Rectangle {
                    visible: root.finishedTask !== ""
                    Layout.fillWidth: true
                    implicitHeight: doneRow.implicitHeight + 12
                    radius: 10
                    color: Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.12)
                    RowLayout {
                        id: doneRow
                        anchors.fill: parent; anchors.margins: 6; anchors.leftMargin: 10
                        PC3.Label { text: "Finished it?"; Layout.fillWidth: true; font.pixelSize: 13 }
                        PC3.ToolButton { text: "Mark done"; flat: true; font.pixelSize: 12; onClicked: root.markFinishedDone() }
                        PC3.ToolButton { icon.name: "window-close-symbolic"; flat: true; onClicked: root.setState({ finished: "" }) }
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
                        onClicked: root.toggleRunning()
                        Rectangle { anchors.fill: parent; radius: width / 2; color: root.accent }
                        Kirigami.Icon {
                            anchors.centerIn: parent; width: 22; height: 22
                            source: root.running ? "media-playback-pause" : "media-playback-start"
                            color: Kirigami.Theme.highlightedTextColor; isMask: true
                        }
                    }
                    PC3.ToolButton { icon.name: "media-skip-forward"; flat: true; onClicked: root.finish(true); PC3.ToolTip.text: root.mode === "focus" ? "End focus now" : "Skip break"; PC3.ToolTip.visible: hovered }
                }
            }
        }
    }
}
