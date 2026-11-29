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
    preferredRepresentation: fullRepresentation

    readonly property color accent: Kirigami.Theme.highlightColor
    readonly property color textMain: Kirigami.Theme.textColor
    readonly property color textDim: Qt.rgba(textMain.r, textMain.g, textMain.b, 0.70)
    readonly property color card: Qt.rgba(1, 1, 1, 0.045)
    readonly property color cardBorder: Qt.rgba(1, 1, 1, 0.08)
    // the helper ships inside this package (contents/code/agents.py); resolve it from wherever Plasma installed it.
    // Settings (all optional, empty = find automatically) go to it as environment variables.
    function codePath(name) { return decodeURIComponent(Qt.resolvedUrl("../code/" + name).toString().replace(/^file:\/\//, "")) }
    readonly property string helper: {
        var c = Plasmoid.configuration, env = []
        if (c.herdrPath) env.push("AGENTS_HERDR=" + q(c.herdrPath))
        if (c.codexbarPath) env.push("AGENTS_CODEXBAR=" + q(c.codexbarPath))
        if (c.terminal) env.push("AGENTS_TERMINAL=" + q(c.terminal))
        return (env.length ? "env " + env.join(" ") + " " : "") + "/usr/bin/python3 -I " + q(codePath("agents.py"))
    }
    property string herdr: ""                 // found by agents.py ("" = not installed)
    property var term: ({})                   // { kind: ghostty|konsole|kitty|alacritty|wezterm, path }
    property bool loaded: false

    property var sessions: []
    property var standalone: []
    property var counts: ({ working: 0, blocked: 0, idle: 0, done: 0 })
    property var limits: []
    property var recent: []
    property var folders: []
    property bool showStopped: false
    property bool newOpen: false
    property string newAgent: "claude"
    property string newStatus: ""
    property var prev: ({})            // last seen status per agent, for notifications
    property bool primed: false

    // ---------- backend ----------
    P5Support.DataSource {
        id: exec
        engine: "executable"
        connectedSources: []
        property var callbacks: ({})
        onNewData: function (source, data) {
            var cs = callbacks[source] || []; delete callbacks[source]; disconnectSource(source)
            var out = data["stdout"] || "", d = null
            try { d = JSON.parse(out) } catch (e) { }
            for (var i = 0; i < cs.length; i++) {
                var c = cs[i]
                if (!c.cb) continue
                if (c.raw) c.cb(out)
                else if (d !== null) c.cb(d)
            }
        }
        // The command itself is the source name: P5Support keeps every source name it has seen as a property
        // forever, so unique names per call made Plasma slower with every refresh. Identical calls in flight share one run.
        function start(cmd, entry) { if (callbacks[cmd]) { callbacks[cmd].push(entry); return } callbacks[cmd] = [entry]; connectSource(cmd) }
        function run(cmd, cb) { start(cmd, { cb: cb, raw: false }) }
        function runRaw(cmd, cb) { start(cmd, { cb: cb, raw: true }) }
    }
    function q(s) { return "'" + String(s).replace(/'/g, "'\\''") + "'" }
    // own systemd scope: otherwise the terminal (and any herdr server it starts) lives in plasmashell's cgroup
    // and is killed whenever Plasma restarts or crashes
    // cwd: start folder ("" = home); cmd: an already shell-quoted command line
    function launch(cwd, cmd) {
        var t = root.term.kind || "ghostty", p = q(root.term.path || "ghostty"), dir = cwd ? q(cwd) : "\"$HOME\"", line
        if (t === "konsole") line = p + " --workdir " + dir + " -e " + cmd
        else if (t === "kitty") line = p + " --directory " + dir + " " + cmd
        else if (t === "alacritty") line = p + " --working-directory " + dir + " -e " + cmd
        else if (t === "wezterm") line = p + " start --cwd " + dir + " -- " + cmd
        else line = p + " --working-directory=" + dir + " -e " + cmd
        exec.run("setsid -f systemd-run --user --scope --collect --slice=app.slice -q -- " + line + " >/dev/null 2>&1", null)
    }
    function attach(name) { if (herdr) launch("", name === "default" ? q(herdr) : q(herdr) + " session attach " + q(name)) }
    function stopSession(name) { if (herdr) exec.run(q(herdr) + " session stop " + q(name), function () { root.refresh() }) }
    function resume(r) {
        var cmd = r.agent === "codex" ? (r.home ? "CODEX_HOME=" + r.home + " " : "") + "codex resume " + r.id : "claude --resume " + r.id
        // your login shell, interactive, so PATH and aliases match a normal terminal; stays open afterwards
        launch(r.cwd, "\"${SHELL:-/bin/bash}\" -ic " + q(cmd + "; exec $SHELL"))
    }
    function createSession(name, folder) {
        if (!name || !folder) { newStatus = "Give the session a name and a folder"; return }
        newStatus = "Starting…"
        exec.run(helper + " new-session " + q(name) + " " + q(folder) + " " + q(newAgent === "shell" ? "" : newAgent), function (d) {
            root.newStatus = d.ok ? "" : (d.error || "Couldn't start the session")
            if (d.ok) root.newOpen = false
            root.refresh()
        })
    }
    // Alerts: only one widget copy (one per screen) sends each one; during a focus session they're held
    // and delivered as one summary when the session ends.
    property bool focusActive: false
    property var held: []
    function notify(title, body, sessionName) {
        if (focusActive) { held = held.concat([title + " · " + body]); return }
        var key = title + "|" + body + "|" + Math.floor(Date.now() / 60000)
        exec.run(helper + " claim " + q(key), function (d) {
            if (!d || !d.ok) return
            var cmd = "notify-send -a Agents -i utilities-terminal " + (sessionName ? "-A open=Open " : "") + q(title) + " " + q(body)
            exec.runRaw(cmd, function (out) { if (sessionName && out.trim() === "open") root.attach(sessionName) })
        })
    }
    onFocusActiveChanged: {
        if (focusActive || held.length === 0) return
        var lines = held.slice(-6), more = held.length - lines.length
        held = []
        notify("While you were focusing", lines.join("\n") + (more > 0 ? "\n+" + more + " more" : ""), "")
    }

    function checkTransitions(sessions, standalone) {
        var now = Date.now(), next = {}
        for (var i = 0; i < sessions.length; i++) {
            var s = sessions[i]
            for (var j = 0; j < (s.panes || []).length; j++) {
                var p = s.panes[j]; if (p.agent === "shell") continue
                var key = s.name + "|" + p.cwd + "|" + p.agent, old = prev[key]
                next[key] = { status: p.status, since: old && old.status === p.status ? old.since : now }
                if (primed && old && old.status === "working" && p.status === "blocked")
                    notify(agentName(p.agent) + " needs you", s.name + " · " + p.project, s.name)
                if (primed && old && old.status === "working" && p.status === "done")
                    notify(agentName(p.agent) + " finished", s.name + " · " + p.project, s.name)
            }
        }
        for (var k = 0; k < standalone.length; k++) {
            var a = standalone[k], key2 = "sa|" + a.cwd + "|" + a.agent, old2 = prev[key2]
            next[key2] = { status: a.status, since: old2 && old2.status === a.status ? old2.since : now }
            if (primed && old2 && old2.status === "working" && a.status === "idle" && now - old2.since > 120000)
                notify(agentName(a.agent) + " finished", a.project + " (outside herdr)", "")
        }
        prev = next; primed = true
    }
    function refresh() {
        exec.run(helper, function (d) {
            root.sessions = d.sessions || []; root.standalone = d.standalone || []; root.counts = d.counts || root.counts
            root.focusActive = d.focus === true
            root.herdr = d.herdr || ""
            root.term = d.terminal || ({})
            root.loaded = true
            root.checkTransitions(root.sessions, root.standalone)
        })
    }
    function refreshLimits(force) { exec.run(helper + " usage" + (force ? " refresh" : ""), function (d) { root.limits = d || []; root.remindResets() }) }
    // once a day: spare free resets that expire within 48 h
    function remindResets() {
        for (var i = 0; i < limits.length; i++) {
            var l = limits[i]
            if (!(l.resets > 0) || !l.resetsExpire) continue
            var hrs = (new Date(l.resetsExpire) - new Date()) / 3600000
            if (hrs < 0 || hrs > 48) continue
            var title = l.provider + (l.plan ? " " + l.plan : "") + ": " + l.resets + (l.resets === 1 ? " free reset" : " free resets")
            var body = "The next one expires " + dayText(l.resetsExpire) + ". Use it before then."
            var key = "resets|" + l.provider + "|" + Qt.formatDate(new Date(), "yyyy-MM-dd")
            exec.run(helper + " claim " + q(key) + " 86400", function (title, body) { return function (d) {
                if (d && d.ok) exec.runRaw("notify-send -a Agents -i chronometer " + q(title) + " " + q(body), null)
            } }(title, body))
        }
    }
    function refreshRecent() { exec.run(helper + " recent", function (d) { root.recent = d.recent || []; root.folders = d.folders || [] }) }
    // every 5 s while an agent is working (to catch "needs you" / "finished" quickly), every 15 s otherwise
    Timer { interval: root.counts.working > 0 ? 5000 : 15000; running: true; repeat: true; triggeredOnStart: true; onTriggered: root.refresh() }
    Timer { interval: 180000; running: true; repeat: true; triggeredOnStart: true; onTriggered: root.refreshLimits(false) }
    Timer { interval: 60000; running: true; repeat: true; triggeredOnStart: true; onTriggered: root.refreshRecent() }

    // ---------- formatting ----------
    function statusColor(s) {
        if (s === "working") return root.accent
        if (s === "blocked") return Kirigami.Theme.negativeTextColor
        if (s === "done") return Kirigami.Theme.positiveTextColor
        return root.textDim
    }
    function statusText(s) { return s === "blocked" ? "needs you" : (s === "unknown" ? "" : s) }
    function fmtTokens(n) { if (!n && n !== 0) return ""; return n >= 1e6 ? (n / 1e6).toFixed(1) + "M" : n >= 1e3 ? Math.round(n / 1e3) + "k" : String(n) }
    function ago(sec) { if (sec === undefined) return ""; return sec < 60 ? "just now" : sec < 3600 ? Math.round(sec / 60) + "m ago" : sec < 86400 ? Math.round(sec / 3600) + "h ago" : Math.round(sec / 86400) + "d ago" }
    function agentName(a) { return a === "shell" ? "shell" : a.charAt(0).toUpperCase() + a.slice(1) }
    function resetText(iso) {
        if (!iso) return ""
        var d = new Date(iso), hrs = (d - new Date()) / 3600000
        return "resets " + (hrs < 20 ? Qt.formatTime(d, "h:mm AP").toLowerCase() : Qt.formatDate(d, "ddd d MMM"))
    }
    function dayText(iso) {
        if (!iso) return ""
        var d = new Date(iso), days = Math.floor((d - new Date()) / 86400000)
        return days < 1 ? Qt.formatTime(d, "h:mm AP").toLowerCase() : days < 6 ? Qt.formatDate(d, "ddd") : Qt.formatDate(d, "d MMM")
    }
    function runningSessions() { return sessions.filter(function (s) { return s.status === "running" }) }
    function stoppedSessions() { return sessions.filter(function (s) { return s.status !== "running" }) }

    fullRepresentation: Item {
        // on the desktop the size you give it wins: Plasma grows widgets smaller than their preferred size back on load
        Layout.preferredWidth: (Plasmoid.formFactor === PlasmaCore.Types.Planar) ? Kirigami.Units.gridUnit * 14 : Kirigami.Units.gridUnit * 44
        Layout.preferredHeight: (Plasmoid.formFactor === PlasmaCore.Types.Planar) ? Kirigami.Units.gridUnit * 10 : Kirigami.Units.gridUnit * 26
        Layout.minimumWidth: Kirigami.Units.gridUnit * 14
        Layout.minimumHeight: Kirigami.Units.gridUnit * 10

        component Pill: Rectangle {
            property string label
            property color tint
            radius: height / 2
            implicitHeight: pillText.implicitHeight + 6
            implicitWidth: pillText.implicitWidth + 16
            color: Qt.rgba(tint.r, tint.g, tint.b, 0.16)
            PC3.Label { id: pillText; anchors.centerIn: parent; text: parent.label; color: parent.tint; font.pixelSize: 12; font.weight: Font.DemiBold }
        }
        component SectionTitle: PC3.Label { font.pixelSize: 11; font.letterSpacing: 1.2; font.weight: Font.DemiBold; color: root.textDim }
        component Badge: Rectangle {
            property string agent
            width: 26; height: 26; radius: 8
            color: agent === "shell" ? Qt.rgba(1, 1, 1, 0.06) : Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.18)
            Kirigami.Icon { visible: parent.agent === "shell"; anchors.centerIn: parent; width: 14; height: 14; source: "utilities-terminal-symbolic"; color: root.textDim; isMask: true }
            PC3.Label { visible: parent.agent !== "shell"; anchors.centerIn: parent; text: parent.agent === "claude" ? "✳" : parent.agent === "codex" ? ">_" : parent.agent.charAt(0).toUpperCase(); font.family: parent.agent === "codex" ? "JetBrainsMono Nerd Font" : ""; font.pixelSize: parent.agent === "codex" ? 11 : 13; font.weight: Font.Bold; color: root.accent }
        }
        component Bar: Rectangle {
            property real value: 0
            property color tint: root.accent
            height: 4; radius: 2; color: Qt.rgba(1, 1, 1, 0.08)
            Rectangle { width: parent.width * Math.max(0, Math.min(1, parent.value)); height: parent.height; radius: 2; color: parent.tint }
        }
        // one agent (or shell pane) with its stats
        component AgentRow: ColumnLayout {
            id: row
            property var a
            Layout.fillWidth: true
            spacing: 3
            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                Badge { agent: row.a.agent }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 0
                    PC3.Label { Layout.fillWidth: true; elide: Text.ElideRight; font.pixelSize: 13
                                text: root.agentName(row.a.agent) + "  ·  " + row.a.project + (row.a.model ? "  ·  " + row.a.model : "") }
                    PC3.Label { Layout.fillWidth: true; elide: Text.ElideRight; font.pixelSize: 11; color: root.textDim
                                text: row.a.title ? row.a.title : row.a.cwd }
                }
                Rectangle {
                    visible: row.a.agent !== "shell" && root.statusText(row.a.status) !== ""
                    width: 7; height: 7; radius: 4; color: root.statusColor(row.a.status)
                    // stepped blink (1 redraw/s); a smooth infinite animation repaints the whole desktop every frame
                    property bool dim: false
                    opacity: dim ? 0.3 : 1
                    Timer { interval: 1000; repeat: true; running: row.a.status === "working"
                            onTriggered: parent.dim = !parent.dim; onRunningChanged: if (!running) parent.dim = false }
                }
                PC3.Label { visible: row.a.agent !== "shell"; text: root.statusText(row.a.status); color: root.statusColor(row.a.status); font.pixelSize: 12 }
            }
            RowLayout {
                visible: row.a.contextPct !== undefined && row.a.contextPct !== null
                Layout.fillWidth: true; Layout.leftMargin: 34; spacing: 8
                Bar { Layout.fillWidth: true; value: (row.a.contextPct || 0) / 100; tint: (row.a.contextPct || 0) >= 80 ? Kirigami.Theme.negativeTextColor : root.accent }
                PC3.Label { font.pixelSize: 11; color: root.textDim; font.features: ({ "tnum": 1 })
                            text: (row.a.contextPct || 0) + "% of " + root.fmtTokens(row.a.window) + (row.a.total ? "  ·  " + root.fmtTokens(row.a.total) + " total" : "") + (row.a.idleSec !== undefined ? "  ·  " + root.ago(row.a.idleSec) : "") }
            }
        }
        component Chip: MouseArea {
            property string label
            property bool active: false
            implicitWidth: chipText.implicitWidth + 18; implicitHeight: chipText.implicitHeight + 8
            hoverEnabled: true; cursorShape: Qt.PointingHandCursor
            Rectangle { anchors.fill: parent; radius: height / 2
                color: parent.active ? Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.22) : (parent.containsMouse ? Qt.rgba(1, 1, 1, 0.07) : Qt.rgba(1, 1, 1, 0.04))
                border.color: parent.active ? root.accent : "transparent" }
            PC3.Label { id: chipText; anchors.centerIn: parent; text: parent.label; font.pixelSize: 12; color: parent.active ? root.accent : root.textMain }
        }

        GlassCard {
            anchors.fill: parent
            framed: root.onDesktop
            glow: 0.10
            ColumnLayout {
                anchors.fill: parent
                anchors.margins: root.onDesktop ? 0 : Kirigami.Units.largeSpacing
                spacing: Kirigami.Units.smallSpacing

                // header
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 6
                    PC3.Label { text: "Agents"; font.pixelSize: 18; font.weight: Font.DemiBold; Layout.fillWidth: true }
                    Pill { visible: root.counts.blocked > 0; label: root.counts.blocked + " need you"; tint: Kirigami.Theme.negativeTextColor }
                    Pill { visible: root.counts.working > 0; label: root.counts.working + " working"; tint: root.accent }
                    Pill { visible: root.counts.idle > 0; label: root.counts.idle + " idle"; tint: root.textDim }
                    PC3.ToolButton { icon.name: root.newOpen ? "window-close-symbolic" : "list-add"; flat: true; onClicked: root.newOpen = !root.newOpen
                                     PC3.ToolTip.text: "New herdr session"; PC3.ToolTip.visible: hovered }
                }

                // new session panel
                Rectangle {
                    visible: root.newOpen
                    Layout.fillWidth: true
                    implicitHeight: newCol.implicitHeight + 16
                    radius: 12; color: root.card; border.color: root.cardBorder
                    ColumnLayout {
                        id: newCol
                        anchors.fill: parent; anchors.margins: 8
                        spacing: 6
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 6
                            PC3.TextField { id: newName; Layout.preferredWidth: Kirigami.Units.gridUnit * 9; placeholderText: "session name" }
                            PC3.ComboBox {
                                id: newFolder
                                Layout.fillWidth: true
                                editable: true
                                model: root.folders
                                displayText: editText
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 6
                            PC3.Label { text: "Start with"; color: root.textDim; font.pixelSize: 12 }
                            Chip { label: "Claude"; active: root.newAgent === "claude"; onClicked: root.newAgent = "claude" }
                            Chip { label: "Codex"; active: root.newAgent === "codex"; onClicked: root.newAgent = "codex" }
                            Chip { label: "Shell"; active: root.newAgent === "shell"; onClicked: root.newAgent = "shell" }
                            PC3.Label { Layout.fillWidth: true; text: root.newStatus; color: Kirigami.Theme.negativeTextColor; font.pixelSize: 12; elide: Text.ElideRight }
                            PC3.Button { text: "Create"; icon.name: "list-add"; onClicked: root.createSession(newName.text, newFolder.editText) }
                        }
                    }
                }

                // Side by side on wide screens (each column scrolls on its own). On narrow screens, such as the
                // laptop panel, everything stacks into one column and the whole widget scrolls as one page.
                Flickable {
                    id: page
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    clip: true
                    interactive: grid.stacked && contentHeight > height
                    contentWidth: width
                    contentHeight: grid.stacked ? grid.implicitHeight : height
                    boundsBehavior: Flickable.StopAtBounds
                    QQC2.ScrollBar.vertical: PC3.ScrollBar { policy: page.interactive ? QQC2.ScrollBar.AsNeeded : QQC2.ScrollBar.AlwaysOff }
                GridLayout {
                    id: grid
                    width: page.width - (page.interactive ? 10 : 0)
                    height: stacked ? implicitHeight : page.height
                    columns: page.width > Kirigami.Units.gridUnit * 34 ? 2 : 1
                    readonly property bool stacked: columns === 1
                    columnSpacing: Kirigami.Units.largeSpacing
                    rowSpacing: Kirigami.Units.smallSpacing

                    // ===== left: sessions and agents =====
                    Flickable {
                        id: leftFlick
                        Layout.fillWidth: true
                        Layout.preferredWidth: 3
                        // side by side: fill the column. Stacked (narrow, e.g. the laptop screen): take what the
                        // sessions need, up to about half the height, so limits and recents don't squeeze it to nothing
                        Layout.fillHeight: !grid.stacked
                        Layout.preferredHeight: grid.stacked ? leftCol.implicitHeight : -1
                        interactive: !grid.stacked
                        clip: true
                        contentHeight: leftCol.implicitHeight
                        boundsBehavior: Flickable.StopAtBounds
                        QQC2.ScrollBar.vertical: PC3.ScrollBar { policy: !grid.stacked && leftFlick.contentHeight > leftFlick.height ? QQC2.ScrollBar.AsNeeded : QQC2.ScrollBar.AlwaysOff }
                        ColumnLayout {
                            id: leftCol
                            width: leftFlick.width - (!grid.stacked && leftFlick.contentHeight > leftFlick.height ? 10 : 0)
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
                                            Rectangle { width: 8; height: 8; radius: 4; color: modelData.attached ? Kirigami.Theme.positiveTextColor : Kirigami.Theme.neutralTextColor }
                                            ColumnLayout {
                                                Layout.fillWidth: true
                                                spacing: 0
                                                PC3.Label { text: modelData.name; font.weight: Font.DemiBold; Layout.fillWidth: true; elide: Text.ElideRight }
                                                PC3.Label { text: (modelData.attached ? "attached" : "in background") + "  ·  " + modelData.tabs + (modelData.tabs === 1 ? " tab" : " tabs") + (modelData.tokens ? "  ·  " + root.fmtTokens(modelData.tokens) + " tokens" : "")
                                                            color: root.textDim; font.pixelSize: 11 }
                                            }
                                            PC3.ToolButton { text: "Open"; flat: true; font.pixelSize: 12; onClicked: root.attach(modelData.name) }
                                            PC3.ToolButton { icon.name: "media-playback-stop-symbolic"; flat: true; onClicked: root.stopSession(modelData.name)
                                                             PC3.ToolTip.text: "Stop " + modelData.name + " (ends its shells and agents)"; PC3.ToolTip.visible: hovered }
                                        }
                                        Repeater { model: modelData.panes; delegate: AgentRow { required property var modelData; a: modelData } }
                                    }
                                }
                            }

                            SectionTitle { visible: root.standalone.length > 0; text: "OUTSIDE HERDR"; Layout.topMargin: 4 }
                            Repeater { model: root.standalone; delegate: AgentRow { required property var modelData; a: modelData } }

                            RowLayout {
                                visible: root.stoppedSessions().length > 0
                                Layout.fillWidth: true; Layout.topMargin: 4
                                SectionTitle { text: "STOPPED SESSIONS · " + root.stoppedSessions().length; Layout.fillWidth: true }
                                PC3.ToolButton { text: root.showStopped ? "Hide" : "Show"; flat: true; font.pixelSize: 12; onClicked: root.showStopped = !root.showStopped }
                            }
                            Flow {
                                visible: root.showStopped
                                Layout.fillWidth: true
                                spacing: 6
                                Repeater {
                                    model: root.stoppedSessions()
                                    delegate: PC3.Button { required property var modelData; text: modelData.name; font.pixelSize: 12; onClicked: root.attach(modelData.name)
                                                           PC3.ToolTip.text: "Start and open " + modelData.name; PC3.ToolTip.visible: hovered }
                                }
                            }
                            PC3.Label {
                                visible: root.runningSessions().length === 0 && root.standalone.length === 0
                                Layout.fillWidth: true; Layout.topMargin: Kirigami.Units.largeSpacing
                                horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap; color: root.textDim
                                text: !root.loaded || root.herdr ? "No agents running. Press + to start a session, or resume a recent one."
                                      : "No agents running. Install herdr (herdr.dev) for sessions, or set its path in the widget settings."
                            }
                        }
                    }

                    // ===== right: limits and recent conversations =====
                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.fillHeight: !grid.stacked
                        Layout.preferredWidth: 2
                        spacing: Kirigami.Units.smallSpacing

                        Rectangle {
                            visible: root.limits.length > 0
                            Layout.fillWidth: true
                            implicitHeight: limCol.implicitHeight + 16
                            radius: 12; color: root.card; border.color: root.cardBorder
                            ColumnLayout {
                                id: limCol
                                anchors.fill: parent; anchors.margins: 8
                                spacing: 6
                                RowLayout {
                                    Layout.fillWidth: true
                                    SectionTitle { text: "LIMITS"; Layout.fillWidth: true }
                                    PC3.ToolButton { icon.name: "view-refresh-symbolic"; flat: true; implicitWidth: 22; implicitHeight: 22; onClicked: root.refreshLimits(true) }
                                }
                                Repeater {
                                    model: root.limits
                                    delegate: ColumnLayout {
                                        required property var modelData
                                        Layout.fillWidth: true
                                        spacing: 3
                                        RowLayout {
                                            Layout.fillWidth: true
                                            spacing: 6
                                            PC3.Label { text: modelData.provider; font.pixelSize: 13; font.weight: Font.DemiBold }
                                            PC3.Label { text: modelData.plan || ""; visible: text !== ""; font.pixelSize: 11; color: root.textDim }
                                            PC3.Label {
                                                Layout.fillWidth: true
                                                horizontalAlignment: Text.AlignRight
                                                elide: Text.ElideLeft
                                                visible: (modelData.resets || 0) > 0
                                                text: "↻ " + modelData.resets + (modelData.resets === 1 ? " reset" : " resets") + " · next expires " + root.dayText(modelData.resetsExpire)
                                                font.pixelSize: 11; color: root.textDim
                                                PC3.ToolTip.text: "Free full rate-limit resets on this account. Use one in Codex before the next one expires."
                                                PC3.ToolTip.visible: resetHover.hovered
                                                HoverHandler { id: resetHover }
                                            }
                                        }
                                        Repeater {
                                            model: modelData.windows
                                            delegate: ColumnLayout {
                                                required property var modelData
                                                Layout.fillWidth: true
                                                spacing: 2
                                                RowLayout {
                                                    Layout.fillWidth: true
                                                    PC3.Label { text: modelData.label; font.pixelSize: 12; color: root.textDim; Layout.preferredWidth: Kirigami.Units.gridUnit * 3.5 }
                                                    PC3.Label { text: modelData.used + "%"; font.pixelSize: 12; font.features: ({ "tnum": 1 }) }
                                                    PC3.Label { text: root.resetText(modelData.resetsAt); font.pixelSize: 11; color: root.textDim; Layout.fillWidth: true; elide: Text.ElideRight }
                                                }
                                                Bar { Layout.fillWidth: true; value: modelData.used / 100
                                                      tint: modelData.used >= 85 ? Kirigami.Theme.negativeTextColor : root.accent }
                                            }
                                        }
                                    }
                                }
                            }
                        }

                        Rectangle {
                            Layout.fillWidth: true
                            Layout.fillHeight: !grid.stacked
                            Layout.preferredHeight: grid.stacked ? recentCol.implicitHeight + 16 : -1
                            radius: 12; color: root.card; border.color: root.cardBorder
                            ColumnLayout {
                                id: recentCol
                                anchors.fill: parent; anchors.margins: 8
                                spacing: 4
                                SectionTitle { text: "RECENT CONVERSATIONS" }
                                ListView {
                                    id: recentList
                                    Layout.fillWidth: true
                                    Layout.fillHeight: !grid.stacked
                                    Layout.preferredHeight: grid.stacked ? Math.max(contentHeight, Kirigami.Units.gridUnit * 2) : -1
                                    Layout.minimumHeight: grid.stacked ? 0 : Kirigami.Units.gridUnit * 4
                                    interactive: !grid.stacked
                                    clip: true
                                    spacing: 2
                                    boundsBehavior: Flickable.StopAtBounds
                                    QQC2.ScrollBar.vertical: PC3.ScrollBar { policy: grid.stacked ? QQC2.ScrollBar.AlwaysOff : QQC2.ScrollBar.AsNeeded }
                                    model: root.recent
                                    delegate: MouseArea {
                                        id: rr
                                        required property var modelData
                                        width: ListView.view.width - (grid.stacked ? 0 : 10)
                                        implicitHeight: rrow.implicitHeight + 8
                                        hoverEnabled: true
                                        Rectangle { anchors.fill: parent; radius: 8; color: rr.containsMouse ? Qt.rgba(1, 1, 1, 0.05) : "transparent" }
                                        RowLayout {
                                            id: rrow
                                            anchors.fill: parent; anchors.leftMargin: 4; anchors.rightMargin: 4
                                            spacing: 8
                                            Badge { agent: rr.modelData.agent; scale: 0.85 }
                                            ColumnLayout {
                                                Layout.fillWidth: true
                                                spacing: 0
                                                PC3.Label { Layout.fillWidth: true; elide: Text.ElideRight; font.pixelSize: 13; text: rr.modelData.prompt }
                                                PC3.Label { Layout.fillWidth: true; elide: Text.ElideRight; font.pixelSize: 11; color: root.textDim
                                                            text: rr.modelData.project + "  ·  " + root.ago(rr.modelData.ago) }
                                            }
                                            PC3.ToolButton { text: "Resume"; flat: true; font.pixelSize: 12; onClicked: root.resume(rr.modelData)
                                                             PC3.ToolTip.text: "Open this conversation in Ghostty"; PC3.ToolTip.visible: hovered }
                                        }
                                    }
                                    PC3.Label { anchors.centerIn: parent; visible: recentList.count === 0; text: "No recent conversations"; color: root.textDim }
                                }
                            }
                        }
                    }
                }
                }
            }
        }
    }
}
