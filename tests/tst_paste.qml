import QtQuick
import QtTest
import QtQuick.VirtualKeyboard
import QtQuick.VirtualKeyboard.Settings

Item {
    width: 1000
    height: 450
    TextEdit { id: editor; width: 500; height: 100; focus: true }
    InputPanel { id: panel; width: parent.width; y: editor.height }

    TestCase {
        name: "PasteAndPersonalDictionary"
        when: windowShown

        function test_paste_data() {
            return [{ tag: "same word", paste: "again", select: true, expected: "again" },
                    { tag: "separator", paste: " ", select: false, expected: "again " },
                    { tag: "empty clipboard", paste: "", select: false, expected: "again" }]
        }
        function test_paste(data) {
            VirtualKeyboardSettings.locale = "en_US"
            editor.text = "again"
            editor.cursorPosition = editor.length
            if (data.select)
                editor.select(0, editor.length)
            editor.forceActiveFocus()
            Qt.inputMethod.show()
            tryCompare(InputContext, "inputItem", editor)
            let action
            tryVerify(() => !!(action = findChild(panel, "deckPaste")))
            const wordRow = findChild(panel, "deckSuggestion0").parent
            const model = wordRow.personalization
            model.session = "test"
            model.tracker = { pos: editor.length, canStart: true, word: "again",
                              punctuation: "", edits: [], previous: ["before"] }
            const before = model.tracker
            action.controller.commitClipboardText(data.paste)
            // Check synchronously, before Qt delivers surrounding-text notifications.
            if (data.paste)
                verify(!model.tracker || (!model.tracker.word && !model.tracker.previous.length && !model.tracker.edits.length))
            else
                compare(model.tracker, before)
            tryCompare(editor, "text", data.expected)
        }
    }
}
