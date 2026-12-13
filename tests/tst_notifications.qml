import QtQuick
import QtTest
import "../src" as Deck

Item {
    id: page
    width: 500
    height: 170
    property QtObject deckAppearance: QtObject {
        property QtObject palette: QtObject {
            property int updates: 0
            function refreshPanelLimit() { updates++ }
        }
    }

    Deck.DeckSelector { id: selector; layout: page }
    SignalSpy { id: settings; target: selector; signalName: "personalChanged" }
    SignalSpy { id: cancellations; target: selector; signalName: "repeatCancelled" }

    TestCase {
        name: "DesktopInputNotifications"
        when: windowShown
        function test_dispatch() {
            const palette = page.deckAppearance.palette
            selector.input.dbusPersonalChanged()
            compare(settings.count, 1)
            compare(cancellations.count, 0)
            selector.input.dbusCancelRepeat()
            compare(settings.count, 1)
            compare(cancellations.count, 1)
            selector.input.dbusCodexPanelLimitChanged()
            tryCompare(palette, "updates", 1)
            for (let i = 0; i < 20; ++i)
                selector.input.dbusFrame(0, 0, 0, 0, 0, 0, 0, 0, 0, i + 1)
            compare(settings.count, 1)
            compare(cancellations.count, 1)
            compare(palette.updates, 1)
        }
    }
}
