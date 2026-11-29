import QtQuick
import QtTest
import QtQuick.VirtualKeyboard
import "../src" as Deck

Item {
    id: panel
    width: 1280
    height: 360
    property var deckAppearance: null

    component Letter: Item {
        required property string text
        readonly property int key: text.charCodeAt(0)
        readonly property int keyType: QtVirtualKeyboard.KeyType.Key
        signal clicked()
        height: parent.height
    }
    // The raw centre of each pad lands just inside the first key of its pair.
    Letter { id: a; x: 0; width: 352; text: "a" }
    Letter { id: b; x: 352; width: 288; text: "b" }
    Letter { id: c; x: 640; width: 288; text: "c" }
    Letter { id: d; x: 928; width: 352; text: "d" }

    QtObject {
        id: receiver
        property string typed: ""
        property int feedbackCount: 0
        function key(code, text) { typed += text }
        function feedback(serial, clicked, cues) { ++feedbackCount }
    }
    Deck.DeckSelector { id: selector; layout: panel; gamePanel: receiver }

    TestCase {
        name: "TrackpadPointers"
        when: windowShown
        property int serial: 0

        function frame(lx, ly, rx, ry, touches = 3, pressed = 0) {
            selector.updateFrame(lx, ly, rx, ry, touches, pressed, pressed, 0, 0, ++serial)
        }
        function comparePosition(actual, expected) {
            fuzzyCompare(actual.x, expected.x, 0.01)
            fuzzyCompare(actual.y, expected.y, 0.01)
        }
        function init() {
            frame(0, 0, 0, 0, 0)
            receiver.typed = ""
            receiver.feedbackCount = 0
        }
        function test_jitter_at_adjacent_keys() {
            frame(0, 0, 0, 0)
            const left = selector.padPosition(0, 0, 0)
            const right = selector.padPosition(1, 0, 0)
            compare(selector.leftKey, a)
            compare(selector.rightKey, c)
            const initialFeedback = receiver.feedbackCount
            for (const offset of [110, -90, 75, -105, 0, 110]) {
                frame(offset, offset, -offset, offset)
                comparePosition(selector.leftPosition, left)
                comparePosition(selector.rightPosition, right)
            }
            compare(receiver.feedbackCount, initialFeedback)
            frame(110, 75, 110, -75, 3, 3)
            compare(receiver.typed, "ac")
        }
        function test_slow_then_fast_movement() {
            frame(0, 0, 0, 0)
            const right = selector.padPosition(1, 0, 0)
            for (let i = 1; i <= 20; ++i)
                frame(i * 60, 0, 0, 0)
            compare(selector.leftKey, b)
            comparePosition(selector.rightPosition, right)
            frame(-12000, 14000, 12000, -14000, 3, 3)
            comparePosition(selector.leftPosition, selector.padPosition(0, -12000, 14000))
            comparePosition(selector.rightPosition, selector.padPosition(1, 12000, -14000))
            compare(receiver.typed, "ad")
        }
        function test_lift_resets_only_that_pad() {
            frame(0, 0, 0, 0)
            const right = selector.padPosition(1, 0, 0)
            frame(0, 0, 110, 0, 2)
            compare(selector.leftKey, null)
            frame(110, 0, 110, 0, 3, 3)
            comparePosition(selector.leftPosition, selector.padPosition(0, 110, 0))
            comparePosition(selector.rightPosition, right)
            compare(receiver.typed, "bc")
        }
        function test_reopen_and_resize_start_at_current_touch() {
            frame(0, 0, 0, 0)
            panel.visible = false
            panel.visible = true
            verify(!selector.leftMarker.visible && !selector.rightMarker.visible)
            frame(110, 0, 110, 0)
            comparePosition(selector.leftPosition, selector.padPosition(0, 110, 0))
            comparePosition(selector.rightPosition, selector.padPosition(1, 110, 0))
            try {
                panel.width += 1
                verify(!selector.leftMarker.visible && !selector.rightMarker.visible)
                frame(110, 0, 110, 0)
                comparePosition(selector.leftPosition, selector.padPosition(0, 110, 0))
                comparePosition(selector.rightPosition, selector.padPosition(1, 110, 0))
            } finally {
                panel.width = 1280
            }
        }
        function test_touchscreen_drag_keeps_exact_coordinates() {
            selector.updateFrame(0, 0, 0, 0, 1, 1, 1, 0, 0, -1)
            selector.updateFrame(110, 0, 0, 0, 1, 0, 1, 0, 0, -1)
            comparePosition(selector.leftPosition, selector.padPosition(0, 110, 0))
            compare(selector.leftKey, b)
            compare(receiver.typed, "a")
        }
    }
}
