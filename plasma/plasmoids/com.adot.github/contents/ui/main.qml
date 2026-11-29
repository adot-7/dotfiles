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
    readonly property color textDim: Qt.rgba(textMain.r, textMain.g, textMain.b, 0.80)
    readonly property color card: Qt.rgba(1, 1, 1, 0.045)
    readonly property color cardBorder: Qt.rgba(1, 1, 1, 0.08)
    // the helper ships inside this package (contents/code/github.py); resolve it from wherever Plasma installed it
    function codePath(name) { return decodeURIComponent(Qt.resolvedUrl("../code/" + name).toString().replace(/^file:\/\//, "")) }
    readonly property string helper: "/usr/bin/python3 -I '" + codePath("github.py").replace(/'/g, "'\\''") + "'"

    property var gh: ({})
    property bool loading: false

    P5Support.DataSource {
        id: exec
        engine: "executable"
        connectedSources: []
        property var callbacks: ({})
        onNewData: function (source, data) {
            var cbs = callbacks[source] || []; delete callbacks[source]; disconnectSource(source)
            var d; try { d = JSON.parse(data["stdout"]) } catch (e) { root.loading = false; return }
            for (var i = 0; i < cbs.length; i++) if (cbs[i]) cbs[i](d)
        }
        // The command itself is the source name: P5Support keeps every source name it has seen as a property
        // forever, so unique names per call made Plasma slower with every refresh. Identical calls in flight share one run.
        function run(cmd, cb) { if (callbacks[cmd]) { callbacks[cmd].push(cb); return } callbacks[cmd] = [cb]; connectSource(cmd) }
    }
    function refresh(force) {
        loading = true
        exec.run(helper + (force ? " refresh" : ""), function (d) { root.gh = d; root.loading = false })
    }
    Timer { interval: 10 * 60000; running: true; repeat: true; triggeredOnStart: true; onTriggered: root.refresh(false) }

    function maxCount() { var m = 1, d = gh.days || []; for (var i = 0; i < d.length; i++) m = Math.max(m, d[i].count); return m }
    function ciColor(s) {
        if (s === "SUCCESS") return Kirigami.Theme.positiveTextColor
        if (s === "FAILURE" || s === "ERROR") return Kirigami.Theme.negativeTextColor
        if (s === "PENDING" || s === "EXPECTED") return Kirigami.Theme.neutralTextColor
        return root.textDim
    }
    function ciLabel(s) { return s === "SUCCESS" ? "checks passed" : (s === "FAILURE" || s === "ERROR") ? "checks failing" : (s ? "checks running" : "no checks") }

    fullRepresentation: Item {
        // on the desktop the size you give it wins: Plasma grows widgets smaller than their preferred size back on load
        Layout.preferredWidth: (Plasmoid.formFactor === PlasmaCore.Types.Planar) ? Kirigami.Units.gridUnit * 13 : Kirigami.Units.gridUnit * 24
        Layout.preferredHeight: (Plasmoid.formFactor === PlasmaCore.Types.Planar) ? Kirigami.Units.gridUnit * 10 : Kirigami.Units.gridUnit * 24
        Layout.minimumWidth: Kirigami.Units.gridUnit * 13
        Layout.minimumHeight: Kirigami.Units.gridUnit * 10

        component SectionTitle: PC3.Label {
            font.pixelSize: 11; font.letterSpacing: 1.2; font.weight: Font.DemiBold
            font.capitalization: Font.AllUppercase; color: root.textDim
        }
        component PrRow: MouseArea {
            id: pr
            property var item
            property bool review: false
            Layout.fillWidth: true
            implicitHeight: prRow.implicitHeight + 8
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: Qt.openUrlExternally(item.url)
            Rectangle { anchors.fill: parent; radius: 8; color: pr.containsMouse ? Qt.rgba(1, 1, 1, 0.05) : "transparent" }
            RowLayout {
                id: prRow
                anchors.fill: parent
                anchors.leftMargin: 6; anchors.rightMargin: 6
                spacing: 8
                Rectangle {
                    width: 8; height: 8; radius: 4
                    color: pr.review ? root.accent : root.ciColor(pr.item.ci)
                    PC3.ToolTip.text: pr.review ? "Review requested" : root.ciLabel(pr.item.ci)
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 0
                    PC3.Label { text: pr.item.title; elide: Text.ElideRight; Layout.fillWidth: true; font.pixelSize: 13 }
                    PC3.Label {
                        text: pr.item.repo + " #" + pr.item.number + (pr.review ? "  ·  by " + pr.item.author
                              : (pr.item.draft ? "  ·  draft" : "") + (pr.item.review === "APPROVED" ? "  ·  approved" : pr.item.review === "CHANGES_REQUESTED" ? "  ·  changes requested" : ""))
                        color: root.textDim; font.pixelSize: 11; elide: Text.ElideRight; Layout.fillWidth: true
                    }
                }
            }
        }

        GlassCard {
            anchors.fill: parent
            framed: root.onDesktop
            glow: 0.12
            ColumnLayout {
                anchors.fill: parent
                anchors.margins: root.onDesktop ? 0 : Kirigami.Units.largeSpacing
                spacing: Kirigami.Units.largeSpacing

                // header: avatar, name, streak
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 10
                    Kirigami.ShadowedImage {
                        Layout.preferredWidth: 40; Layout.preferredHeight: 40
                        source: root.gh.avatar || ""
                        radius: 20
                        color: root.card
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 0
                        PC3.Label { text: root.gh.name || "GitHub"; font.pixelSize: 16; font.weight: Font.DemiBold; elide: Text.ElideRight; Layout.fillWidth: true }
                        PC3.Label { text: root.gh.login ? "@" + root.gh.login + "  ·  " + root.gh.total + " contributions this year" : (root.gh.error || "Loading…"); color: root.textDim; font.pixelSize: 12; elide: Text.ElideRight; Layout.fillWidth: true }
                    }
                    ColumnLayout {
                        spacing: -2
                        visible: root.gh.streak !== undefined
                        PC3.Label { Layout.alignment: Qt.AlignRight; text: root.gh.streak || 0; font.pixelSize: 26; font.weight: Font.Light; color: root.accent }
                        PC3.Label { Layout.alignment: Qt.AlignRight; text: (root.gh.streak === 1 ? "day" : "days") + " streak"; font.pixelSize: 11; color: root.textDim }
                    }
                    PC3.ToolButton {
                        icon.name: "view-refresh-symbolic"; flat: true
                        enabled: !root.loading
                        onClicked: root.refresh(true)
                    }
                }

                // contribution heatmap (last 18 weeks, columns = weeks)
                Rectangle {
                    Layout.fillWidth: true
                    implicitHeight: heat.implicitHeight + 16
                    radius: 12; color: root.card; border.color: root.cardBorder
                    Grid {
                        id: heat
                        anchors.centerIn: parent
                        rows: 7
                        flow: Grid.TopToBottom
                        spacing: 3
                        readonly property real cell: Math.max(6, Math.min(14, (parent.width - 16 - 17 * 3) / 18))
                        Repeater {
                            model: root.gh.days || []
                            delegate: Rectangle {
                                required property var modelData
                                width: heat.cell; height: heat.cell; radius: 3
                                color: modelData.count === 0 ? Qt.rgba(1, 1, 1, 0.06)
                                     : Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.25 + 0.75 * Math.min(1, modelData.count / root.maxCount()))
                                PC3.ToolTip.text: modelData.count + " on " + modelData.date
                                PC3.ToolTip.visible: hm.containsMouse
                                MouseArea { id: hm; anchors.fill: parent; hoverEnabled: true }
                            }
                        }
                    }
                }

                // PRs and review requests
                Rectangle {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    radius: 12; color: root.card; border.color: root.cardBorder
                    Flickable {
                        anchors.fill: parent
                        anchors.margins: 8
                        clip: true
                        contentHeight: lists.implicitHeight
                        ColumnLayout {
                            id: lists
                            width: parent.width
                            spacing: 2
                            RowLayout {
                                Layout.fillWidth: true
                                visible: (root.gh.reviews || []).length > 0
                                SectionTitle { text: "Review requests · " + (root.gh.reviewCount || 0); Layout.fillWidth: true }
                            }
                            Repeater { model: root.gh.reviews || []; delegate: PrRow { required property var modelData; item: modelData; review: true } }
                            RowLayout {
                                Layout.fillWidth: true
                                Layout.topMargin: (root.gh.reviews || []).length > 0 ? 8 : 0
                                SectionTitle { text: "Your open PRs · " + (root.gh.prCount || 0); Layout.fillWidth: true }
                                PC3.ToolButton {
                                    text: "All"; flat: true; font.pixelSize: 12
                                    onClicked: Qt.openUrlExternally("https://github.com/pulls")
                                }
                            }
                            Repeater { model: root.gh.prs || []; delegate: PrRow { required property var modelData; item: modelData } }
                            PC3.Label {
                                visible: (root.gh.prs || []).length === 0 && !root.loading
                                text: root.gh.hint ? root.gh.error : "No open pull requests"; color: root.textDim; Layout.alignment: Qt.AlignHCenter
                                Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.WordWrap
                            }
                        }
                    }
                }
            }
        }
    }
}
