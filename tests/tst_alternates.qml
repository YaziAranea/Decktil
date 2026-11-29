import QtQuick
import QtTest
import "../src"
import "../src/DeckAlternates.js" as Alternates

Item {
    id: panel
    width: 640
    height: 240
    Item {
        id: key
        x: 540
        y: 170
        width: 58
        height: 46
        property var effectiveAlternativeKeys: ["?", "!", "…"]
        property bool uppercased: false
    }
    DeckHold {
        id: right
        layout: panel
        leftHand: false
        accent: "orange"
        holdInterval: 25
    }
    DeckHold {
        id: left
        layout: panel
        leftHand: true
        accent: "cyan"
        holdInterval: 25
    }
    SignalSpy { id: taps; target: right; signalName: "tapped" }
    SignalSpy { id: choices; target: right; signalName: "chosen" }
    SignalSpy { id: otherChoices; target: left; signalName: "chosen" }

    TestCase {
        name: "DeckAlternates"
        when: windowShown

        function init() {
            right.cancel()
            left.cancel()
            taps.clear()
            choices.clear()
            otherChoices.clear()
        }
        function test_language_and_punctuation_families() {
            compare(Alternates.keys(".", "!.?", true), [".", "?", "!", "…", ":", ";"])
            compare(Alternates.keys("б", [], true), ["б", "«", "“", "‘"])
            compare(Alternates.keys("ю", [], true), ["ю", "»", "”", "’"])
            compare(Alternates.hint("е", Alternates.keys("е", "её", false), true), "Ё")
            compare(Alternates.hint("ь", Alternates.keys("ь", "ьъ", true), true), "Ъ")
            compare(Alternates.keys(",", [], true), [])
            const options = Alternates.keys("e", "êe3ëèé", true)
            compare(options, ["e", "é", "è", "ê", "ë"])
            compare(Alternates.hint("e", options, true), "É")
            compare(Alternates.keys("w", "w2", true), [])
        }
        function test_symbols_follow_the_digit_row_setting() {
            const digits = "1234567890"
            for (const row of ["qwertyuiop", "йцукенгшщз"]) {
                const ru = row[0] === "й"
                const shifted = ru ? '!"№;%:?*()' : "!@#$%^&*()"
                for (let i = 0; i < row.length; ++i) {
                    const key = row[i]
                    const digit = digits[i]
                    const native = key + digit
                    const symbols = Alternates.digitKeys(digit, ru)
                    compare(Alternates.hint(digit, symbols, false), shifted[i])
                    const collapsed = Alternates.keys(key, native, false)
                    compare(Alternates.hint(key, collapsed, false), key === "е" ? "ё" : digit)
                    for (const symbol of symbols)
                        verify(collapsed.includes(symbol))
                    compare(new Set(collapsed).size, collapsed.length)
                    verify(!Alternates.keys(key, native, true).includes(digit))
                }
            }
            compare(Alternates.digitKeys("9", false), ["9", "(", "[", "{", "<"])
            compare(Alternates.digitKeys("0", true), ["0", ")", "]", "}", ">"])
        }
        function test_shortTap() {
            right.begin(key, Qt.point(570, 190))
            right.release()
            right.release()
            compare(taps.count, 1)
            compare(choices.count, 0)
            verify(!right.opened && !right.tracking)
        }
        function test_holdSelectFromEitherSide() {
            left.begin(key, Qt.point(240, 190))
            right.begin(key, Qt.point(570, 190))
            tryVerify(() => left.opened && right.opened)
            compare(left.choices[left.selected], "?")
            compare(right.choices[right.selected], "?")
            verify(right.x + right.width <= panel.width)
            verify(left.x + left.width < panel.width * 0.55)
            const selectX = right.x + (right.choices.indexOf("!") + 0.5) * right.cellWidth
            right.update(Qt.point(selectX, 189))
            right.release()
            right.release()
            left.release()
            compare(choices.count, 1)
            compare(choices.signalArguments[0][1], "!")
            compare(otherChoices.signalArguments[0][1], "?")
            compare(taps.count, 0)
            right.begin(key, Qt.point(570, 190))
            right.release()
            compare(taps.count, 1)
        }
        function test_cancel() {
            right.begin(key, Qt.point(570, 190))
            tryVerify(() => right.opened)
            right.update(Qt.point(570, 90))
            right.release()
            right.begin(key, Qt.point(570, 190))
            right.cancel()
            right.release()
            compare(taps.count, 0)
            compare(choices.count, 0)
        }
        function test_lostController() {
            right.begin(key, Qt.point(570, 190))
            tryVerify(() => right.opened)
            tryVerify(() => !right.tracking, 1000)
            right.release()
            compare(taps.count, 0)
            compare(choices.count, 0)
        }
    }
}
