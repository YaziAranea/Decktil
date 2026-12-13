pragma ComponentBehavior: Bound
import QtQml
import QtQml.WorkerScript
import "DeckPrediction.js" as Prediction
import "DeckQuick.js" as Quick

QtObject {
    id: suggestions
    required property var context
    required property var personal
    required property bool atEnd
    property bool active: true

    // Coalesce changes while the worker loads or answers an earlier request.
    // Only the current context can supply an edit, even after a locale switch.
    readonly property string query: active && context ? JSON.stringify([context, personal, atEnd]) : ""
    property string pending: ""
    property string answered: ""
    property var result: null
    readonly property var choices: !query ? ({words: [], continuation: false})
        : query === answered && result ? result
        : Prediction.choices(context, Quick.words, {}, {}, personal, null, null, {}, atEnd)

    function request() {
        if (query && query !== answered && !pending) {
            pending = query
            engine.sendMessage({context: context, personal: Array.from(personal || []), atEnd: atEnd})
        }
    }
    onQueryChanged: {
        answered = ""
        result = null
        Qt.callLater(request)
    }

    property WorkerScript engine: WorkerScript {
        source: "DeckWorker.mjs"
        onMessage: reply => {
            if (suggestions.pending && suggestions.query === suggestions.pending) {
                suggestions.result = reply
                suggestions.answered = suggestions.pending
            }
            suggestions.pending = ""
            suggestions.request()
        }
    }
}
