pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.VirtualKeyboard.Components
import "DeckAlternates.js" as Alternates

KeyboardRow {
    id: row
    objectName: "deckNumberRow"
    required property bool russian
    required property QtObject deckPalette
    visible: deckPalette.showNumberRow
    Repeater {
        model: "1234567890".split("")
        Key {
            required property string modelData
            objectName: "deckDigit" + modelData
            key: Qt.Key_0 + Number(modelData)
            text: modelData
            noModifier: true
            readonly property bool deckHasAlternates: true
            alternativeKeys: Alternates.digitKeys(modelData, row.russian)
            smallText: Alternates.hint(text, alternativeKeys, false)
            smallTextVisible: false
            DeckKeyHint { hintPalette: row.deckPalette }
        }
    }
}
