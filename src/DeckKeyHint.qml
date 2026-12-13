import QtQuick

Text {
    id: hint
    objectName: "deckKeyHint"
    required property QtObject hintPalette
    readonly property var hintStyle: parent.pressed ? hintPalette.pressedKeyHintStyle
        : parent.objectName.startsWith("deckDigit") ? hintPalette.digitHintStyle : hintPalette.keyHintStyle
    enabled: false
    visible: hintPalette.showHints && text.length > 0
    z: 3
    anchors.right: parent.right
    anchors.top: parent.top
    anchors.rightMargin: Math.max(5, Math.round(Math.min(parent.width * 0.10, parent.height * 0.25) + Math.max(0, hintPalette.radius - 10) * 0.30))
    anchors.topMargin: Math.max(3, Math.round(parent.height * 0.10))
    text: parent.smallText
    textFormat: Text.PlainText
    font.pixelSize: Math.max(10, Math.round(Math.min(24, parent.height * 0.52, parent.width * 0.25,
                                                     Math.min(20, parent.height * 0.40) * hintPalette.hintSize / 100)))
    font.weight: Font.DemiBold
    color: hintStyle.ink

    // A gradient from black to white has no single legible foreground.
    Rectangle {
        visible: hint.hintStyle.needsBacking
        z: -1
        anchors.fill: parent
        anchors.leftMargin: -3
        anchors.rightMargin: -3
        radius: 3
        color: hint.hintStyle.backing
    }
}
