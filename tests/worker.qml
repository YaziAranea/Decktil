import QtQml
import "DeckPrediction.js" as Prediction

QtObject {
    id: test
    property bool ru: LANG_RU
    property int step: 0
    property string typed: ru ? "п" : "h"
    property string locale: ru ? "ru_RU" : "en_US"
    property var cases: ru ? [
        ["к новому др", "другу"], ["из больш", "большого"], ["првиет", "привет"],
        ["подключить ", "плагин"], ["перед важной встр", "встречей"], ["22 стул", "стула"], ["живу в лес", "лесу"], ["к плаг", "плагину"], ["плаг", "плагин"]
    ] : [["hel", "hello"], ["keybaord", "keyboard"], ["plug", "plugin"]]
    property DeckSuggestions row: DeckSuggestions {
        context: Prediction.context(test.typed, test.typed.length, test.locale)
        atEnd: true
        personal: []
        onAnsweredChanged: if (answered) Qt.callLater(test.check)
    }
    function fail(message) {
        console.error(message)
        Qt.exit(1)
    }
    function check() {
        if (!row.answered || !row.query || row.answered !== row.query) return
        const expected = cases[step]
        console.log(typed, JSON.stringify(row.choices.words))
        if (typed !== expected[0] || !row.choices.words.includes(expected[1]))
            return fail("Missing " + expected[1])
        if (++step === cases.length) {
            row.active = false
            if (row.choices.words.length) return fail("Inactive row retained old choices")
            Qt.exit(0)
        } else {
            typed = cases[step][0]
        }
    }
    property Timer deadline: Timer {
        interval: 18000
        running: true
        onTriggered: test.fail("Missing worker response for " + test.typed)
    }
    Component.onCompleted: Qt.callLater(function() {
        if (!row.choices.words.length) return fail("Missing first-character preview")
        row.request()
        // Simulate a new editor taking focus while the worker loads.
        typed = ""
        if (row.choices.words.length) return fail("Stale preview after clearing text")
        typed = cases[0][0]
        row.request()
    })
}
