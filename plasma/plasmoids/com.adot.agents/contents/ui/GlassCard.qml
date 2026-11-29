// Shared "immersive" card used by the desk widgets (same look as Now Playing):
// one rounded card, theme-tinted glass, soft shadow, optional accent glow and blurred backdrop image.
// When `framed` is false (e.g. inside a panel popup that already has a frame) it only adds padding.
import QtQuick
import QtQuick.Effects
import org.kde.kirigami as Kirigami

Item {
    id: card
    default property alias content: inner.data
    property bool framed: true
    property real radius: 18
    property url backdrop: ""
    property real backdropOpacity: 0.4
    property real glow: 0.14
    property int padding: 14

    readonly property color bg: Kirigami.Theme.backgroundColor
    readonly property color accent: Kirigami.Theme.highlightColor

    Rectangle {
        id: body
        visible: card.framed
        anchors.fill: parent
        anchors.margins: card.framed ? 6 : 0           // room for the shadow
        radius: card.radius
        color: Qt.rgba(card.bg.r, card.bg.g, card.bg.b, 0.90)        // opaque enough for text on bright, busy wallpapers
        layer.enabled: card.framed
        layer.effect: MultiEffect {
            shadowEnabled: true
            shadowColor: Qt.rgba(0, 0, 0, 0.5)
            shadowBlur: 1.0
            shadowVerticalOffset: 3
            autoPaddingEnabled: true
        }
    }

    // blurred backdrop image, clipped to the card's rounded shape
    Image {
        id: backdropImage
        anchors.fill: body
        source: card.framed ? card.backdrop : ""
        fillMode: Image.PreserveAspectCrop
        asynchronous: true
        visible: false
    }
    Rectangle { id: shape; anchors.fill: body; radius: card.radius; visible: false; layer.enabled: true }
    MultiEffect {
        anchors.fill: body
        source: backdropImage
        visible: card.framed && card.backdrop != "" && backdropImage.status === Image.Ready
        opacity: card.backdropOpacity
        autoPaddingEnabled: false
        blurEnabled: true
        blur: 1.0
        blurMax: 64
        maskEnabled: true
        maskSource: shape
    }

    // soft accent glow from the top
    Rectangle {
        visible: card.framed && card.glow > 0
        anchors.fill: body
        radius: card.radius
        gradient: Gradient {
            GradientStop { position: 0.0; color: Qt.rgba(card.accent.r, card.accent.g, card.accent.b, card.glow) }
            GradientStop { position: 0.55; color: "transparent" }
        }
    }

    Item {
        id: inner
        anchors.fill: body
        anchors.margins: card.framed ? card.padding : 0
    }
}
