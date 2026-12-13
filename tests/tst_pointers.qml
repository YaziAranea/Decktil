import QtQuick
import QtTest
import QtQuick.VirtualKeyboard
import "../src" as Deck

Item {
    id: panel
    width: 1280
    height: 360
    property var deckAppearance: null
    property real rowHeight: height
    QtObject {
        id: theme
        property QtObject palette: QtObject {
            property color leftPad: "#000000"
            property color rightPad: "#ffffff"
            property int radius: 11
            property bool showHints: true
            function luminance(color) { return color.r }
        }
    }

    component Letter: Item {
        required property string text
        readonly property int key: text.charCodeAt(0)
        readonly property int keyType: QtVirtualKeyboard.KeyType.Key
        signal clicked()
        property bool deckHasAlternates: false
        property string smallText: ""
        height: panel.rowHeight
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
        function cleanup() {
            frame(0, 0, 0, 0, 0)
            panel.deckAppearance = null
            panel.rowHeight = panel.height
            theme.palette.showHints = true
            a.deckHasAlternates = false
            a.smallText = ""
        }
        function test_theme_and_confirmed_contrast() {
            frame(0, 0, 0, 0)
            compare(selector.leftMarker.border.color, "#52c9ff")
            compare(selector.rightMarker.border.color, "#ffbb59")
            panel.deckAppearance = theme
            compare(selector.leftMarker.radius, theme.palette.radius)
            compare(selector.leftMarker.border.color, theme.palette.leftPad)
            compare(selector.rightMarker.border.color, theme.palette.rightPad)
            const left = findChild(selector.feedbackLayer, "deckLeftCaption")
            const right = findChild(selector.feedbackLayer, "deckRightCaption")
            compare(left.color, "#ffffff")
            compare(right.color, "#101725")
            compare(left.parent.color, theme.palette.leftPad)
            compare(right.parent.color, theme.palette.rightPad)
            frame(0, 0, 0, 0, 3, 3)
            compare(left.parent.color, "#ffffff")
            compare(right.parent.color, "#101725")
            compare(left.color, theme.palette.leftPad)
            compare(right.color, theme.palette.rightPad)
            compare(receiver.typed, "ac")
        }
        function test_top_row_hints_and_ring_pressure() {
            panel.deckAppearance = theme
            panel.rowHeight = 45
            a.smallText = "!"
            a.deckHasAlternates = true
            frame(0, 32767, 0, 32767)
            const hint = findChild(selector.feedbackLayer, "deckLeftHint")
            const symbol = findChild(selector.feedbackLayer, "deckLeftAlternateHint")
            const cursor = findChild(selector.feedbackLayer, "deckLeftCursor")
            verify(hint.visible && hint.y >= a.height && hint.y + hint.height <= panel.height)
            verify(symbol.visible)
            compare(symbol.text, "!")
            compare(cursor.color.a, 0)
            const width = cursor.border.width
            selector.updateFrame(0, 32767, 0, 32767, 3, 0, 0, 31, 0, ++serial)
            verify(cursor.border.width > width)
            theme.palette.showHints = false
            verify(!symbol.visible && hint.visible)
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
