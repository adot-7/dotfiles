import QtQuick
import QtQuick.Layouts
import QtQuick.Effects
import org.kde.plasma.plasmoid
import org.kde.plasma.core as PlasmaCore
import org.kde.plasma.components as PC3
import org.kde.kirigami as Kirigami
import org.kde.plasma.private.mpris as Mpris

PlasmoidItem {
    id: root
    preferredRepresentation: fullRepresentation
    readonly property color accent: Kirigami.Theme.highlightColor
    readonly property color textMain: Kirigami.Theme.textColor
    readonly property color textDim: Qt.rgba(textMain.r, textMain.g, textMain.b, 0.70)
    readonly property color card: Qt.rgba(1, 1, 1, 0.045)
    readonly property color cardBorder: Qt.rgba(1, 1, 1, 0.08)
    readonly property var player: mpris.currentPlayer
    readonly property bool playing: !!player && player.playbackStatus === Mpris.PlaybackStatus.Playing
    readonly property string artwork: player ? player.artUrl : ""
    readonly property real duration: player ? Math.max(0, player.length) : 0
    readonly property real position: player ? Math.max(0, player.position) : 0
    readonly property real progress: duration > 0 ? Math.min(1, position / duration) : 0
    function timeText(microseconds) {
        const seconds = Math.floor(Math.max(0, microseconds) / 1000000)
        return Math.floor(seconds / 60) + ":" + (seconds % 60).toString().padStart(2, "0")
    }
    onPlayerChanged: { if (player) player.updatePosition() }
    onPlayingChanged: { if (player) player.updatePosition() }
    Mpris.Mpris2Model { id: mpris }
    Timer {
        interval: 1000
        repeat: true
        running: root.playing
        onTriggered: { if (root.player) root.player.updatePosition() }
    }
    component RoundButton: PC3.ToolButton {
        property bool primary: false
        focusPolicy: Qt.StrongFocus
        implicitWidth: primary ? 38 : 28
        implicitHeight: implicitWidth
        icon.width: primary ? 22 : 18
        icon.height: primary ? 22 : 18
        icon.color: primary ? Kirigami.Theme.highlightedTextColor : root.textMain
        opacity: enabled ? 1 : 0.3
        background: Rectangle {
            radius: width / 2
            color: parent.primary ? root.accent : root.card
            opacity: parent.down ? 0.65 : (parent.hovered || parent.activeFocus ? 1 : 0.85)
            border.width: parent.activeFocus ? 1 : 0
            border.color: root.textMain
        }
    }
    // No Plasma frame: the widget is one rounded card of its own (no square frame, no translucent border)
    Plasmoid.backgroundHints: PlasmaCore.Types.NoBackground

    fullRepresentation: Item {
        id: surface
        // on the desktop the size you give it wins: Plasma grows widgets smaller than their preferred size back on load
        Layout.preferredWidth: (Plasmoid.formFactor === PlasmaCore.Types.Planar) ? Kirigami.Units.gridUnit * 12 : Kirigami.Units.gridUnit * 22
        Layout.preferredHeight: (Plasmoid.formFactor === PlasmaCore.Types.Planar) ? Kirigami.Units.gridUnit * 6 : Kirigami.Units.gridUnit * 9
        Layout.minimumWidth: Kirigami.Units.gridUnit * 12
        Layout.minimumHeight: Kirigami.Units.gridUnit * 6
        readonly property real radius: 18
        readonly property bool stacked: width < height * 1.15     // portrait slot: art on top, info below

        // card body: theme-tinted glass with a soft drop shadow
        Rectangle {
            id: body
            anchors.fill: parent
            anchors.margins: 6                       // room for the shadow
            radius: surface.radius
            color: Qt.rgba(Kirigami.Theme.backgroundColor.r, Kirigami.Theme.backgroundColor.g, Kirigami.Theme.backgroundColor.b, 0.82)
            layer.enabled: true
            layer.effect: MultiEffect {
                shadowEnabled: true
                shadowColor: Qt.rgba(0, 0, 0, 0.55)
                shadowBlur: 1.0
                shadowVerticalOffset: 3
                autoPaddingEnabled: true
            }
        }
        // A separate alpha mask keeps the blurred texture inside the rounded card.
        Image {
            id: backdrop
            anchors.fill: body
            source: root.artwork
            fillMode: Image.PreserveAspectCrop
            asynchronous: true
            visible: false
        }
        Rectangle {
            id: roundedMask
            anchors.fill: body
            radius: surface.radius
            color: Qt.rgba(root.textMain.r, root.textMain.g, root.textMain.b, 1)
            layer.enabled: true
            visible: false
        }
        MultiEffect {
            anchors.fill: body
            source: backdrop
            visible: root.artwork !== "" && backdrop.status === Image.Ready
            opacity: 0.55
            autoPaddingEnabled: false
            blurEnabled: true
            blur: 1.0
            blurMax: 64
            maskEnabled: true
            maskSource: roundedMask
        }
        GridLayout {
            id: content
            anchors.fill: body
            anchors.margins: 14
            columns: surface.stacked ? 1 : 2
            columnSpacing: 12
            rowSpacing: 12
            visible: !!root.player

            Item {
                Layout.alignment: Qt.AlignCenter
                Layout.preferredWidth: surface.stacked ? Math.max(80, Math.min(content.width, content.height - 150))
                                                                      : Math.min(content.height, content.width * 0.36)
                Layout.preferredHeight: Layout.preferredWidth
                Rectangle {
                    anchors.fill: parent
                    radius: 12
                    color: root.card
                    border.color: root.cardBorder
                    Kirigami.Icon {
                        anchors.centerIn: parent
                        width: Math.min(48, parent.width * 0.45); height: width
                        source: root.player && root.player.iconName ? root.player.iconName : "media-album-cover"
                        color: root.textDim
                        visible: cover.status !== Image.Ready
                    }
                }
                Kirigami.ShadowedImage {
                    id: cover
                    anchors.fill: parent
                    source: root.artwork
                    asynchronous: true
                    fillMode: Image.PreserveAspectCrop
                    radius: 12
                    visible: status === Image.Ready
                }
                MouseArea {
                    anchors.fill: parent
                    enabled: !!root.player && root.player.canRaise
                    cursorShape: Qt.PointingHandCursor
                    onClicked: { if (root.player && root.player.canRaise) root.player.Raise() }
                }
            }
            ColumnLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumWidth: 0
                spacing: 2
                PC3.Label {
                    Layout.fillWidth: true
                    text: root.player && root.player.track ? root.player.track : "Unknown track"
                    textFormat: Text.PlainText
                    font.pixelSize: 16
                    font.weight: Font.DemiBold
                    color: root.textMain
                    elide: Text.ElideRight
                    maximumLineCount: 1
                }
                PC3.Label {
                    Layout.fillWidth: true
                    text: root.player ? [root.player.artist, root.player.album].filter(function(s) { return !!s }).join(" · ") : ""
                    textFormat: Text.PlainText
                    font.pixelSize: 13
                    color: root.textDim
                    elide: Text.ElideRight
                    maximumLineCount: 1
                }
                Item { Layout.fillHeight: true; Layout.minimumHeight: 0 }
                Item {
                    Layout.fillWidth: true
                    implicitHeight: 24
                    Rectangle {
                        width: parent.width; height: 3; radius: 1.5
                        color: root.cardBorder
                        Rectangle { width: parent.width * root.progress; height: parent.height; radius: 1.5; color: root.accent }
                    }
                    MouseArea {
                        anchors.left: parent.left; anchors.right: parent.right
                        anchors.top: parent.top; anchors.topMargin: -6
                        height: 15
                        enabled: !!root.player && root.player.canSeek && root.duration > 0
                        cursorShape: Qt.PointingHandCursor
                        onClicked: function(mouse) {
                            if (!root.player || !root.player.canSeek || width <= 0) return
                            const target = Math.round(Math.max(0, Math.min(1, mouse.x / width)) * root.duration)
                            root.player.Seek(target - root.position)
                            root.player.updatePosition()
                        }
                    }
                    PC3.Label {
                        anchors.left: parent.left; anchors.bottom: parent.bottom
                        text: root.timeText(root.position)
                        color: root.textDim; font.pixelSize: 11
                        font.features: ({ "tnum": 1 })
                    }
                    PC3.Label {
                        anchors.right: parent.right; anchors.bottom: parent.bottom
                        text: root.timeText(root.duration)
                        color: root.textDim; font.pixelSize: 11
                        font.features: ({ "tnum": 1 })
                    }
                }
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 4
                    RoundButton {
                        icon.name: "media-skip-backward"
                        Accessible.name: "Previous track"
                        enabled: !!root.player && root.player.canGoPrevious
                        onClicked: { if (root.player && root.player.canGoPrevious) root.player.Previous() }
                    }
                    RoundButton {
                        primary: true
                        icon.name: root.playing ? "media-playback-pause" : "media-playback-start"
                        Accessible.name: root.playing ? "Pause" : "Play"
                        enabled: !!root.player && (root.playing ? root.player.canPause : root.player.canPlay)
                        onClicked: { if (enabled && root.player) root.player.PlayPause() }
                    }
                    RoundButton {
                        icon.name: "media-skip-forward"
                        Accessible.name: "Next track"
                        enabled: !!root.player && root.player.canGoNext
                        onClicked: { if (root.player && root.player.canGoNext) root.player.Next() }
                    }
                    PC3.Label {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        text: root.player ? root.player.identity : ""
                        textFormat: Text.PlainText
                        horizontalAlignment: Text.AlignRight
                        color: root.textDim; font.pixelSize: 11
                        elide: Text.ElideRight
                    }
                }
            }
        }
        ColumnLayout {
            anchors.centerIn: parent
            visible: !root.player
            spacing: 8
            Kirigami.Icon {
                Layout.alignment: Qt.AlignHCenter
                implicitWidth: 32; implicitHeight: 32
                source: "audio-x-generic"
                color: root.textDim
            }
            PC3.Label { text: "Nothing playing"; color: root.textDim }
        }
    }
}
