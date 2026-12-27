import QtQuick
import QtTest
import QtQuick.VirtualKeyboard
import "../src" as Deck

Item {
    id: layout
    width: 400
    height: 150
    property var delivered: []
    property var deckAppearance: null

    TextEdit {
        id: editor
        width: 300
        height: 80
        focus: true
        Keys.onPressed: event => {
            layout.delivered.push(event.key)
            // Like the Codex composer, recall history on Up in a blank field.
            if (event.key === Qt.Key_Up && !text.trim()) {
                text = "prior message"
                event.accepted = true
            }
        }
    }
    InputPanel { width: parent.width; y: editor.height }
    Deck.DeckSelector { id: selector; layout: layout }

    TestCase {
        name: "EraseWithoutNavigation"
        when: windowShown
        function test_alternate_commits_only_the_chosen_symbol() {
            editor.text = "abc"
            editor.forceActiveFocus()
            Qt.inputMethod.show()
            tryCompare(InputContext, "inputItem", editor)
            editor.select(1, 2)
            layout.delivered = []
            for (const [key, text] of [[Qt.Key_A, "@"], [Qt.Key_S, "#"], [Qt.Key_2, "@"],
                                       [Qt.Key_3, "#"], [Qt.Key_E, "ё"]]) {
                selector.chooseAlternate({key: key, visible: true, enabled: true}, text, 1, 0)
            }
            tryCompare(editor, "text", "a@#@#ёc")
            compare(layout.delivered, [])
        }
        function test_x_sends_only_backspace_data() {
            return [{tag: "empty", value: ""}, {tag: "last character", value: "x"}]
        }
        function test_x_sends_only_backspace(data) {
            editor.text = data.value
            editor.cursorPosition = data.value.length
            editor.forceActiveFocus()
            Qt.inputMethod.show()
            tryCompare(InputContext, "inputItem", editor)
            tryCompare(InputContext, "surroundingText", data.value)
            layout.delivered = []
            selector.startErase(selector.eraseButton, 1)
            wait(450)
            compare(layout.delivered, [Qt.Key_Backspace])
            compare(editor.text, "")
        }
    }
}
