import QtQuick
import QtQuick.Layouts
import QtQuick.Controls as QQC2
import org.kde.plasma.plasmoid
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.components as PC3
import org.kde.plasma.plasma5support as P5Support
import org.kde.kirigami as Kirigami

PlasmoidItem {
    id: root
    readonly property bool onDesktop: Plasmoid.formFactor === PlasmaCore.Types.Planar
    Plasmoid.backgroundHints: onDesktop ? PlasmaCore.Types.NoBackground : PlasmaCore.Types.DefaultBackground

    // ---------- palette (wine) ----------
    // Follow the system accent / colour scheme so the widget re-themes with the desktop
    readonly property color accent: Kirigami.Theme.highlightColor
    readonly property color accentSoft: Qt.rgba(accent.r, accent.g, accent.b, 0.18)
    readonly property color onAccent: Kirigami.Theme.highlightedTextColor
    readonly property color card: Qt.rgba(1, 1, 1, 0.045)
    readonly property color cardBorder: Qt.rgba(1, 1, 1, 0.08)
    readonly property color textMain: Kirigami.Theme.textColor
    readonly property color textDim: Qt.rgba(textMain.r, textMain.g, textMain.b, 0.80)

    // the helper ships inside this package (contents/code/hub.py); resolve it from wherever Plasma installed it.
    // Settings come from the settings page (sent with "configure"), falling back to ~/.config/today-hub/config.json.
    function shq(s) { return "'" + String(s).replace(/'/g, "'\\''") + "'" }
    function codePath(name) { return decodeURIComponent(Qt.resolvedUrl("../code/" + name).toString().replace(/^file:\/\//, "")) }
    readonly property string hub: "/usr/bin/python3 -I " + shq(codePath("hub.py")) + " --widget today"
    property string vaultName: ""            // from the settings (or vault_name in config.json)
    property string tasksNote: ""            // vault-relative note names for obsidian:// links
    property string inboxNote: ""
    property string tasksHint: ""            // friendly setup hint when no vault is set

    property date now: new Date()
    property var events: []
    property var tasks: []
    property string error: ""
    property int monthOffset: 0
    property var selectedDay: null          // Date or null
    property string flash: ""

    switchWidth: Kirigami.Units.gridUnit * 24
    switchHeight: Kirigami.Units.gridUnit * 16
    toolTipMainText: Qt.formatDate(now, "dddd, d MMMM yyyy")
    toolTipSubText: upcomingToday() + (openTaskCount() ? "  ·  " + openTaskCount() + " open tasks" : "")

    // ---------- backend ----------
    P5Support.DataSource {
        id: exec
        engine: "executable"
        connectedSources: []
        property var callbacks: ({})
        onNewData: function (source, data) {
            var cbs = callbacks[source] || []
            delete callbacks[source]
            disconnectSource(source)
            var d
            try { d = JSON.parse(data["stdout"]) }
            catch (e) { console.warn("today-hub: bad output", data["stderr"]); return }
            for (var i = 0; i < cbs.length; i++) if (cbs[i]) cbs[i](d)
        }
        function run(args, cb) {
            // the command itself is the source name (P5Support never forgets source names, so unique
            // names per call slowed Plasma down over time); identical calls in flight share one run
            var cmd = root.hub + " " + args
            if (callbacks[cmd]) { callbacks[cmd].push(cb); return }
            callbacks[cmd] = [cb]
            connectSource(cmd)
        }
    }
    function enc(s) { return "'" + encodeURIComponent(s).replace(/'/g, "%27") + "'" }
    function refresh(force) {
        exec.run(force ? "refresh" : "data", function (d) {
            root.events = d.events || []
            root.tasks = d.tasks || []
            root.error = d.error || ""
            root.vaultName = d.vaultName || ""
            root.tasksNote = d.tasksNote || ""
            root.inboxNote = d.inboxNote || ""
            root.tasksHint = d.tasksHint || ""
        })
    }
    // settings page -> hub.py (written to a private file, so commands stay short and fixed)
    function applySettings(then) {
        var c = Plasmoid.configuration
        exec.run("configure " + enc(JSON.stringify({ vault_dir: c.vaultDir, vault_name: c.vaultName, tasks: c.tasksFile,
                                                      inbox: c.inboxFile, calendar: c.calendar,
                                                      sheet_url: c.sheetUrl, sheet_token: c.sheetToken })), then)
    }
    function openNote(note) {
        Qt.openUrlExternally("obsidian://open?vault=" + encodeURIComponent(root.vaultName) + "&file=" + encodeURIComponent(note))
    }
    Connections {
        target: Plasmoid.configuration
        function onValueChanged() { settingsTimer.restart() }
    }
    Timer {
        id: settingsTimer; interval: 800
        onTriggered: root.applySettings(function () { root.refresh(true); root.loadWatchDirs() })
    }
    function addEntry(text, asTask) {
        if (!text.trim()) return
        exec.run((asTask ? "add-task " : "add-thought ") + enc(text), function (d) {
            root.flash = !d.ok ? (d.error ? "Set your vault in the widget settings" : "Couldn't save") : asTask ? "Added to Tasks" : d.sheet === "pending" ? "Saved to Inbox + Sheet" : "Saved to Inbox"
            flashTimer.restart()
            refresh(false)
        })
    }
    function saveNote(kind, entry, links, cb) {
        exec.run("note " + enc(kind) + " " + enc(entry) + " " + enc(links), function (d) {
            cb(d)
            if (d.ok) {
                root.flash = d.sheet === "pending" ? "Note saved to Inbox + Sheet" : "Note saved to Inbox"
                flashTimer.restart()
            }
        })
    }
    NoteWindow { id: noteWindow; saveFn: root.saveNote }
    // global shortcut (widget settings → Keyboard Shortcuts) opens the sticky note instead of the popup
    activationTogglesExpanded: false
    Connections {
        target: Plasmoid
        function onActivated() {
            root.noteShortcutAt = Date.now()
            root.expanded = false
            noteWindow.openNote("")
        }
    }

    function toggleTask(t) {
        exec.run("toggle-task " + t.id + " " + enc(t.text), function (d) { refresh(false) })
    }
    function moveTask(t, where) {
        exec.run("move-task " + t.id + " " + enc(t.text) + " " + where, function (d) { refresh(false) })
    }

    Timer { interval: 10000; running: true; repeat: true; triggeredOnStart: true; onTriggered: root.now = new Date() }
    Timer { interval: 5 * 60000; running: true; repeat: true; onTriggered: root.refresh(false) }   // first load: after applySettings
    // tasks change from other widgets (other screens, Focus) and Obsidian: watch Tasks.md and reload
    // the moment it changes; a slow poll stays as a fallback
    function reloadTasks() { exec.run("tasks", function (d) { if (d.tasks) root.tasks = d.tasks; root.tasksHint = d.tasksHint || "" }) }
    Timer { interval: 60000; running: true; repeat: true; onTriggered: root.reloadTasks() }
    property string tasksDir: ""
    property string tasksPattern: ""
    property double watchStarted: 0
    P5Support.DataSource {
        id: watcher
        engine: "executable"
        connectedSources: []
        onNewData: function (source, data) {
            disconnectSource(source)
            root.reloadTasks()
            if (Date.now() - root.watchStarted < 1000) rearm.restart(); else Qt.callLater(root.watchTasks)   // don't spin if inotifywait fails
        }
    }
    Timer { id: rearm; interval: 10000; onTriggered: root.watchTasks() }
    property string watching: ""
    function watchTasks() {
        if (!tasksDir) return
        watchStarted = Date.now()
        watching = "inotifywait -qq -t 900 -e close_write,moved_to,delete --include " + shq(tasksPattern) + " " + shq(tasksDir)
        watcher.connectSource(watching)   // fixed name: see exec.run
    }
    function loadWatchDirs() {
        exec.run("watch-dirs", function (d) {
            var dir = d.inotify && d.tasks ? d.tasks : "", pat = d.tasksPattern || ""
            if (root.watching && dir === root.tasksDir && pat === root.tasksPattern) return
            if (root.watching) { watcher.disconnectSource(root.watching); root.watching = "" }   // tasks file changed in the settings
            root.tasksDir = dir
            root.tasksPattern = pat
            root.watchTasks()
        })
    }
    Component.onCompleted: applySettings(function () { root.refresh(false); root.loadWatchDirs() })
    Timer { id: flashTimer; interval: 2200; onTriggered: root.flash = "" }
    property double noteShortcutAt: 0
    // Plasma can still toggle the calendar popup on the shortcut; close it if it opens right after Meta+N
    onExpandedChanged: function () { if (root.expanded && Date.now() - noteShortcutAt < 800) { root.expanded = false; return }
                                     if (root.expanded) { refresh(false); monthOffset = 0; selectedDay = null } }

    // ---------- date helpers ----------
    function dayKey(d) { return d.getFullYear() + "-" + (d.getMonth() + 1) + "-" + d.getDate() }
    function sameDay(a, b) { return a && b && dayKey(a) === dayKey(b) }
    function eventDays() {
        var m = {}
        for (var i = 0; i < events.length; i++) {
            var s = new Date(events[i].start), e = new Date(events[i].end)
            if (events[i].allDay) e = new Date(e.getTime() - 1)
            for (var d = new Date(s.getFullYear(), s.getMonth(), s.getDate()); d <= e; d.setDate(d.getDate() + 1))
                m[dayKey(d)] = (m[dayKey(d)] || 0) + 1
        }
        return m
    }
    function monthCells() {
        var base = new Date(now.getFullYear(), now.getMonth() + monthOffset, 1)
        var first = Qt.locale().firstDayOfWeek % 7
        var lead = (base.getDay() - first + 7) % 7
        var start = new Date(base.getFullYear(), base.getMonth(), 1 - lead)
        var marks = eventDays(), cells = []
        for (var i = 0; i < 42; i++) {
            var d = new Date(start.getFullYear(), start.getMonth(), start.getDate() + i)
            cells.push({ date: d, inMonth: d.getMonth() === base.getMonth(), count: marks[dayKey(d)] || 0 })
        }
        return cells
    }
    function weekdayNames() {
        var first = Qt.locale().firstDayOfWeek % 7, out = []
        for (var i = 0; i < 7; i++) out.push(Qt.locale().dayName((first + i) % 7, Locale.NarrowFormat))
        return out
    }
    function agenda() {
        var list = [], cut = new Date()
        for (var i = 0; i < events.length; i++) {
            var ev = events[i], s = new Date(ev.start), e = new Date(ev.end)
            if (selectedDay) {
                var ds = new Date(selectedDay.getFullYear(), selectedDay.getMonth(), selectedDay.getDate())
                var de = new Date(ds.getTime() + 86400000)
                if (s < de && e > ds) list.push(ev)
            } else if (e > cut) list.push(ev)
        }
        return list.slice(0, 9)
    }
    function groupLabel(ev) {
        var s = new Date(ev.start), t = new Date(), tm = new Date(t.getTime() + 86400000)
        if (s < t && !selectedDay) return "Now"
        if (sameDay(s, t)) return "Today"
        if (sameDay(s, tm)) return "Tomorrow"
        return Qt.formatDate(s, "ddd d MMM")
    }
    function timeLabel(ev) {
        if (ev.allDay) return "All day"
        return Qt.formatTime(new Date(ev.start), "h:mm AP").toLowerCase()
    }
    function upcomingToday() {
        var n = 0, t = new Date()
        for (var i = 0; i < events.length; i++) if (sameDay(new Date(events[i].start), t)) n++
        return n ? n + (n === 1 ? " event today" : " events today") : "Nothing scheduled today"
    }
    function openTaskCount() { var n = 0; for (var i = 0; i < tasks.length; i++) if (!tasks[i].done && tasks[i].section === "today") n++; return n }
    function laterCount() { var n = 0; for (var i = 0; i < tasks.length; i++) if (!tasks[i].done && tasks[i].section === "later") n++; return n }
    // Today (open, then ticked today), then Later
    function sortedTasks() {
        var r = [], pick = function (sec, done) { for (var i = 0; i < tasks.length; i++) if (tasks[i].section === sec && tasks[i].done === done) r.push(tasks[i]) }
        pick("today", false); pick("today", true); pick("later", false); pick("later", true)
        return r
    }
    function taskBadge(t) {
        if (t.done) return ""
        if (t.section === "today") return t.daysOnToday >= 1 ? "since yesterday · drops to Later tomorrow" : ""
        if (t.old) return t.ageDays >= 28 ? Math.floor(t.ageDays / 7) + "w old" : t.ageDays + "d old"
        return ""
    }

    // ---------- top bar ----------
    compactRepresentation: MouseArea {
        Layout.minimumWidth: label.implicitWidth + Kirigami.Units.largeSpacing
        Layout.preferredWidth: Layout.minimumWidth
        hoverEnabled: true
        onClicked: root.expanded = !root.expanded
        // date in medium weight, time in semibold (like the macOS menu bar); sizes follow the bar's height
        // battery percentage as text (Plasma's own badge is tiny); hidden on machines without a battery
        P5Support.DataSource {
            id: power
            engine: "powermanagement"
            connectedSources: ["Battery"]
            interval: 60000
        }
        readonly property var battery: power.data["Battery"] || ({})
        Row {
            id: label
            anchors.centerIn: parent
            spacing: Math.round(clockTime.font.pixelSize * 0.7)
            // the scheme's main text colour: panel text is muted in Material You schemes and hard to read over bright wallpapers
            Kirigami.Theme.colorSet: Kirigami.Theme.View
            Kirigami.Theme.inherit: false
            PC3.Label {
                visible: parent.parent.battery["Has Battery"] === true
                text: (parent.parent.battery["Percent"] || 0) + "%"
                font.pixelSize: clockTime.font.pixelSize
                font.weight: Font.Medium
                font.features: ({ "tnum": 1 })
                color: (parent.parent.battery["Percent"] || 100) <= 15 && parent.parent.battery["State"] !== "Charging"
                       ? Kirigami.Theme.negativeTextColor : Kirigami.Theme.textColor
            }
            PC3.Label {
                text: Qt.formatDate(root.now, "ddd d MMM")
                font.pixelSize: clockTime.font.pixelSize
                font.weight: Font.Medium
                font.features: ({ "tnum": 1 })
            }
            PC3.Label {
                id: clockTime
                text: Qt.formatTime(root.now, "h:mm AP")
                font.pixelSize: Math.max(12, Math.round(label.parent.height * 0.70))
                font.weight: Font.DemiBold
                font.features: ({ "tnum": 1 })
            }
        }
    }

    // ---------- the panel ----------
    fullRepresentation: Item {
        // on the desktop the size you give it wins: Plasma grows widgets smaller than their preferred size back on load
        Layout.preferredWidth: (Plasmoid.formFactor === PlasmaCore.Types.Planar) ? Kirigami.Units.gridUnit * 26 : Kirigami.Units.gridUnit * 44
        Layout.preferredHeight: (Plasmoid.formFactor === PlasmaCore.Types.Planar) ? Kirigami.Units.gridUnit * 16 : Kirigami.Units.gridUnit * 28
        Layout.minimumWidth: Kirigami.Units.gridUnit * 26
        Layout.minimumHeight: Kirigami.Units.gridUnit * 16

        component Card: Rectangle {
            radius: 14
            color: root.card
            border.color: root.cardBorder
            border.width: 1
        }
        component SectionTitle: PC3.Label {
            font.pixelSize: 12
            font.weight: Font.DemiBold
            font.letterSpacing: 1.2
            font.capitalization: Font.AllUppercase
            color: root.textDim
        }

        GlassCard {
            anchors.fill: parent
            framed: root.onDesktop
            glow: 0.14
            RowLayout {
                anchors.fill: parent
                anchors.margins: root.onDesktop ? 0 : Kirigami.Units.largeSpacing
                spacing: Kirigami.Units.largeSpacing

                // ===== left: time + month =====
                ColumnLayout {
                    // fixed-width left column; the right column takes the rest
                    Layout.fillWidth: false
                    Layout.preferredWidth: Kirigami.Units.gridUnit * 16
                    Layout.maximumWidth: Kirigami.Units.gridUnit * 16
                    Layout.minimumWidth: Kirigami.Units.gridUnit * 14
                    Layout.fillHeight: true
                    spacing: Kirigami.Units.largeSpacing

                    ColumnLayout {
                        spacing: 0
                        RowLayout {
                            spacing: 6
                            PC3.Label {
                                text: Qt.formatTime(root.now, "h:mm AP").replace(/\s*[AP]M$/i, "")
                                font.family: "Inter Display"
                                font.pixelSize: 54
                                font.weight: Font.Light
                                font.features: ({ "tnum": 1 })
                                color: root.textMain
                            }
                            PC3.Label {
                                Layout.alignment: Qt.AlignBottom
                                Layout.bottomMargin: 10
                                text: Qt.formatTime(root.now, "AP")
                                font.pixelSize: 16
                                color: root.textDim
                            }
                        }
                        PC3.Label {
                            text: Qt.formatDate(root.now, "dddd, d MMMM")
                            font.pixelSize: 15
                            color: root.accent
                        }
                        PC3.Label {
                            text: root.upcomingToday()
                            font.pixelSize: 13
                            color: root.textDim
                            Layout.topMargin: 2
                        }
                    }

                    Card {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        ColumnLayout {
                            anchors.fill: parent
                            anchors.margins: Kirigami.Units.largeSpacing
                            spacing: Kirigami.Units.smallSpacing
                            RowLayout {
                                Layout.fillWidth: true
                                PC3.Label {
                                    Layout.fillWidth: true
                                    text: Qt.formatDate(new Date(root.now.getFullYear(), root.now.getMonth() + root.monthOffset, 1), "MMMM yyyy")
                                    font.weight: Font.DemiBold
                                }
                                PC3.ToolButton { icon.name: "go-previous-symbolic"; onClicked: root.monthOffset-- ; flat: true; implicitWidth: 26; implicitHeight: 26 }
                                PC3.ToolButton { icon.name: "go-next-symbolic"; onClicked: root.monthOffset++ ; flat: true; implicitWidth: 26; implicitHeight: 26 }
                            }
                            GridLayout {
                                Layout.fillWidth: true
                                Layout.fillHeight: true
                                columns: 7
                                rowSpacing: 2
                                columnSpacing: 2
                                Repeater {
                                    model: root.weekdayNames()
                                    PC3.Label {
                                        Layout.fillWidth: true
                                        horizontalAlignment: Text.AlignHCenter
                                        text: modelData
                                        font.pixelSize: 12
                                        color: root.textDim
                                    }
                                }
                                Repeater {
                                    model: root.monthCells()
                                    delegate: Item {
                                        required property var modelData
                                        readonly property bool isToday: root.sameDay(modelData.date, root.now)
                                        readonly property bool isSel: root.sameDay(modelData.date, root.selectedDay)
                                        Layout.fillWidth: true
                                        Layout.fillHeight: true
                                        Layout.minimumHeight: 26
                                        Rectangle {
                                            anchors.centerIn: parent
                                            width: Math.min(parent.width, parent.height, 30); height: width; radius: width / 2
                                            color: isToday ? root.accent : (isSel ? root.accentSoft : (cellMouse.containsMouse ? Qt.rgba(1,1,1,0.06) : "transparent"))
                                        }
                                        PC3.Label {
                                            anchors.centerIn: parent
                                            text: modelData.date.getDate()
                                            font.pixelSize: 13
                                            font.weight: isToday ? Font.Bold : Font.Normal
                                            color: isToday ? root.onAccent : (modelData.inMonth ? root.textMain : Qt.rgba(root.textMain.r, root.textMain.g, root.textMain.b, 0.25))
                                        }
                                        Rectangle {
                                            visible: modelData.count > 0 && !isToday
                                            width: 4; height: 4; radius: 2
                                            color: root.accent
                                            anchors.horizontalCenter: parent.horizontalCenter
                                            anchors.bottom: parent.bottom
                                            anchors.bottomMargin: 1
                                        }
                                        MouseArea {
                                            id: cellMouse
                                            anchors.fill: parent
                                            hoverEnabled: true
                                            onClicked: root.selectedDay = isSel ? null : modelData.date
                                        }
                                    }
                                }
                            }
                        }
                    }
                }

                // ===== right: agenda, tasks, capture =====
                ColumnLayout {
                    Layout.fillWidth: true
                    Layout.minimumWidth: Kirigami.Units.gridUnit * 18
                    Layout.fillHeight: true
                    spacing: Kirigami.Units.largeSpacing

                    Card {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.preferredHeight: 3
                        ColumnLayout {
                            anchors.fill: parent
                            anchors.margins: Kirigami.Units.largeSpacing
                            spacing: Kirigami.Units.smallSpacing
                            RowLayout {
                                Layout.fillWidth: true
                                SectionTitle { Layout.fillWidth: true; text: root.selectedDay ? Qt.formatDate(root.selectedDay, "dddd d MMMM") : "Up next" }
                                PC3.ToolButton {
                                    visible: root.selectedDay !== null
                                    text: "Back to upcoming"; flat: true; font.pixelSize: 12
                                    onClicked: root.selectedDay = null
                                }
                                PC3.ToolButton {
                                    icon.name: "view-calendar-symbolic"; flat: true
                                    QQC2.ToolTip.text: "Open Google Calendar"; QQC2.ToolTip.visible: hovered
                                    onClicked: Qt.openUrlExternally("https://calendar.google.com/calendar/r")
                                }
                            }
                            ListView {
                                id: agendaList
                                Layout.fillWidth: true
                                Layout.fillHeight: true
                                clip: true
                                spacing: 2
                                model: root.agenda()
                                delegate: Item {
                                    required property var modelData
                                    required property int index
                                    readonly property string grp: root.groupLabel(modelData)
                                    readonly property bool showHeader: index === 0 || root.groupLabel(agendaList.model[index - 1]) !== grp
                                    width: ListView.view.width
                                    height: row.implicitHeight + (showHeader ? hdr.implicitHeight + 6 : 0) + 4
                                    PC3.Label {
                                        id: hdr
                                        visible: showHeader
                                        text: grp
                                        font.pixelSize: 12
                                        font.weight: Font.DemiBold
                                        color: root.accent
                                    }
                                    RowLayout {
                                        id: row
                                        anchors.top: showHeader ? hdr.bottom : parent.top
                                        anchors.topMargin: showHeader ? 4 : 0
                                        width: parent.width
                                        spacing: Kirigami.Units.smallSpacing
                                        Rectangle { width: 3; Layout.fillHeight: true; radius: 2; color: modelData.allDay ? root.accentSoft : root.accent }
                                        PC3.Label {
                                            Layout.preferredWidth: Kirigami.Units.gridUnit * 4
                                            text: root.timeLabel(modelData)
                                            color: root.textDim
                                            font.pixelSize: 13
                                            font.features: ({ "tnum": 1 })
                                        }
                                        PC3.Label {
                                            Layout.fillWidth: true
                                            text: modelData.title + (modelData.location ? "  ·  " + modelData.location : "")
                                            elide: Text.ElideRight
                                            font.pixelSize: 13
                                        }
                                    }
                                    MouseArea {
                                        anchors.fill: parent
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: {
                                            var s = new Date(modelData.start)
                                            Qt.openUrlExternally("https://calendar.google.com/calendar/r/day/" + s.getFullYear() + "/" + (s.getMonth() + 1) + "/" + s.getDate())
                                        }
                                    }
                                }
                                PC3.Label {
                                    anchors.centerIn: parent
                                    width: parent.width
                                    horizontalAlignment: Text.AlignHCenter
                                    wrapMode: Text.WordWrap
                                    visible: agendaList.count === 0
                                    text: root.error ? root.error : (root.selectedDay ? "Nothing on this day" : "Nothing coming up")
                                    color: root.textDim
                                }
                            }
                        }
                    }

                    Card {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.preferredHeight: 2
                        ColumnLayout {
                            anchors.fill: parent
                            anchors.margins: Kirigami.Units.largeSpacing
                            spacing: Kirigami.Units.smallSpacing
                            RowLayout {
                                Layout.fillWidth: true
                                SectionTitle { Layout.fillWidth: true; text: "Tasks" + (root.openTaskCount() ? "  ·  " + root.openTaskCount() + " today" : "") + (root.laterCount() ? "  ·  " + root.laterCount() + " later" : "") }
                                PC3.ToolButton {
                                    visible: root.vaultName !== "" && root.tasksNote !== ""
                                    text: "Open in Obsidian"; flat: true; font.pixelSize: 12
                                    onClicked: root.openNote(root.tasksNote)
                                }
                            }
                            ListView {
                                id: taskList
                                Layout.fillWidth: true
                                Layout.fillHeight: true
                                clip: true
                                spacing: 4
                                model: root.sortedTasks()
                                section.property: "section"
                                section.delegate: PC3.Label {
                                    required property string section
                                    width: ListView.view.width
                                    topPadding: section === "later" ? 10 : 0
                                    bottomPadding: 2
                                    text: section === "today" ? "TODAY" : "LATER"
                                    font.pixelSize: 11; font.letterSpacing: 1.2; font.weight: Font.DemiBold; color: root.textDim
                                }
                                delegate: Item {
                                    id: taskRow
                                    required property var modelData
                                    width: ListView.view.width
                                    implicitHeight: Math.max(check.implicitHeight, 30)
                                    HoverHandler { id: rowHover }
                                    RowLayout {
                                        anchors.fill: parent
                                        spacing: 6
                                        PC3.CheckBox {
                                            id: check
                                            Layout.fillWidth: true
                                            topPadding: 5; bottomPadding: 5; spacing: 10
                                            font.pixelSize: 13
                                            checked: taskRow.modelData.done
                                            text: taskRow.modelData.text
                                            opacity: taskRow.modelData.done ? 0.5 : (taskRow.modelData.section === "later" ? 0.8 : 1)
                                            onToggled: root.toggleTask(taskRow.modelData)
                                            PC3.ToolTip.text: root.taskBadge(taskRow.modelData)
                                            PC3.ToolTip.visible: hovered && PC3.ToolTip.text !== ""
                                        }
                                        PC3.Label {
                                            visible: text !== "" && !rowHover.hovered
                                            text: taskRow.modelData.section === "today" ? (root.taskBadge(taskRow.modelData) !== "" ? "1d" : "")
                                                                                         : root.taskBadge(taskRow.modelData)
                                            font.pixelSize: 11; color: root.textDim
                                        }
                                        PC3.ToolButton {
                                            visible: rowHover.hovered && !taskRow.modelData.done
                                            flat: true; implicitWidth: 26; implicitHeight: 26
                                            icon.name: taskRow.modelData.section === "today" ? "go-down-symbolic" : "go-up-symbolic"
                                            PC3.ToolTip.text: taskRow.modelData.section === "today" ? "Move to Later" : "Move to Today"
                                            PC3.ToolTip.visible: hovered
                                            onClicked: root.moveTask(taskRow.modelData, taskRow.modelData.section === "today" ? "later" : "today")
                                        }
                                    }
                                }
                                PC3.Label {
                                    anchors.centerIn: parent
                                    width: parent.width
                                    horizontalAlignment: Text.AlignHCenter
                                    wrapMode: Text.WordWrap
                                    visible: taskList.count === 0
                                    text: root.tasksHint || "No tasks yet. Add one below with Ctrl+Enter"
                                    color: root.textDim
                                }
                            }
                        }
                    }

                    // capture box
                    Rectangle {
                        Layout.fillWidth: true
                        implicitHeight: capture.implicitHeight + 16
                        radius: 14
                        color: Qt.rgba(1, 1, 1, 0.06)
                        border.color: capture.activeFocus ? root.accent : root.cardBorder
                        border.width: 1
                        RowLayout {
                            anchors.fill: parent
                            anchors.leftMargin: 12
                            anchors.rightMargin: 8
                            spacing: 6
                            Kirigami.Icon { source: "draw-freehand-symbolic"; implicitWidth: 16; implicitHeight: 16; color: root.textDim }
                            PC3.TextField {
                                id: capture
                                Layout.fillWidth: true
                                placeholderText: root.flash !== "" ? root.flash : "Write a thought…   Enter: Inbox   Ctrl+Enter: Task   Shift+Enter: note"
                                background: Item {}
                                function submit(event) {
                                    if (event.modifiers & Qt.ShiftModifier) noteWindow.openNote(text)   // Shift+Enter: continue as a longer note
                                    else root.addEntry(text, (event.modifiers & Qt.ControlModifier) !== 0)
                                    text = ""
                                }
                                Keys.onReturnPressed: function (event) { submit(event) }
                                Keys.onEnterPressed: function (event) { submit(event) }
                            }
                            PC3.ToolButton {
                                icon.name: "document-new-symbolic"; flat: true
                                PC3.ToolTip.text: "Longer note with type and links (Meta+N)"
                                PC3.ToolTip.visible: hovered
                                onClicked: { noteWindow.openNote(capture.text); capture.text = "" }
                            }
                            PC3.ToolButton {
                                visible: root.vaultName !== "" && root.inboxNote !== ""
                                text: "Inbox"; flat: true; font.pixelSize: 12
                                onClicked: root.openNote(root.inboxNote)
                            }
                        }
                    }
                }
            }
        }
    }
}
