import QtQuick

Text {
    id: hint
    objectName: "deckKeyHint"
    required property QtObject hintPalette
    readonly property var hintStyle: parent.pressed ? hintPalette.pressedKeyHintStyle : hintPalette.keyHintStyle
    enabled: false
    visible: text.length > 0
    z: 3
    anchors.right: parent.right
    anchors.top: parent.top
    anchors.rightMargin: Math.max(4, Math.round(Math.min(parent.width * 0.085, parent.height * 0.23)))
    anchors.topMargin: Math.max(2, Math.round(parent.height * 0.075))
    text: parent.smallText
    textFormat: Text.PlainText
    font.pixelSize: Math.max(10, Math.round(Math.min(20, parent.height * 0.42, parent.width * 0.24)))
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
