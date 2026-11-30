pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.VirtualKeyboard
import QtQuick.VirtualKeyboard.Components

Key {
    id: pasteKey
    required property QtObject controller
    objectName: "deckPaste"
    key: Qt.Key_Paste
    displayText: InputContext.locale.startsWith("ru") ? "Вставить" : "Paste"
    functionKey: true
    noKeyEvent: true
    noModifier: true
    highlighted: true
    Layout.fillWidth: false
    Layout.preferredWidth: controller.pasteKeyWidth
    Accessible.role: Accessible.Button
    Accessible.name: displayText
    Accessible.onPressAction: clicked()
    onClicked: pasteKey.controller.pasteClipboard()
}
