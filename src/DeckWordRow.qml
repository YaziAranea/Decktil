pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Layouts
import QtQuick.VirtualKeyboard
import QtQuick.VirtualKeyboard.Components
import "DeckWords.js" as Dictionary
import "DeckSpelling.js" as Spelling
import "DeckMorphData.js" as Morph
import "DeckNext.js" as NextWords
import "DeckPrediction.js" as Prediction

KeyboardRow {
    id: row
    required property QtObject controller
    // Keep the letter rows stationary as suggestions appear or disappear.
    readonly property int stripHeight: Math.round(Math.max(24, Math.min(38, parent.height * 0.12)))
    Layout.minimumHeight: stripHeight
    Layout.maximumHeight: stripHeight
    Layout.preferredHeight: stripHeight

    readonly property bool blocked: Prediction.fieldBlocked(
        InputContext.inputMethodHints, InputContext.selectedText, InputContext.preeditText,
        InputContext.cursorPosition, InputContext.anchorPosition)
    readonly property bool searchQuery: blocked && Prediction.plainSearch(
        InputContext.inputMethodHints, InputContext.selectedText, InputContext.preeditText,
        InputContext.cursorPosition, InputContext.anchorPosition, InputContext.surroundingText)
    readonly property var wordContext: blocked && !searchQuery ? null : Prediction.context(
        InputContext.surroundingText, InputContext.cursorPosition, InputContext.locale)
    readonly property var choices: Prediction.choices(
        wordContext, Dictionary.words, NextWords.bigram, NextWords.trigram,
        blocked ? [] : personal.words, Spelling.spelling, Morph.model, NextWords.suffix,
        Prediction.canAppendSpace(InputContext.surroundingText, InputContext.cursorPosition))
    readonly property var candidates: choices.words

    property DeckPersonal personalization: DeckPersonal {
        id: personal
        active: row.visible
        blocked: row.blocked
        context: row.wordContext
    }
    Connections {
        target: row.controller
        function onAboutToPaste() { personal.resetSequence() }
    }

    function choose(candidate) {
        if (!wordContext || settle.running || !candidate || candidates.indexOf(candidate) < 0)
            return
        const text = InputContext.surroundingText
        const pos = InputContext.cursorPosition
        const edit = Prediction.choiceEdit(wordContext, candidate, Prediction.canAppendSpace(text, pos),
                                           choices.continuation)
        if (edit) {
            // Prevent a second tap on the old list before the native editor acknowledges the edit.
            settle.restart()
            if (!blocked)
                personal.key(edit.text, candidate, false, edit.replaceLength)
            InputContext.commit(edit.text, edit.replaceFrom, edit.replaceLength)
        }
    }
    Connections {
        target: InputContext
        function onSurroundingTextChanged() { settle.stop() }
        function onInputItemChanged() { settle.stop() }
        function onLocaleChanged() { settle.stop() }
    }
    Timer {
        id: settle
        interval: 320
    }
    Repeater {
        model: 3
        Key {
            required property int index
            objectName: "deckSuggestion" + index
            text: row.candidates[index] || ""
            displayText: text
            noKeyEvent: true
            visible: text.length > 0
            enabled: visible
            onClicked: row.choose(text)
        }
    }
}
