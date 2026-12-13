import QtQuick
import QtTest
import QtQuick.VirtualKeyboard.Components as VK
import "../src"
import "../src/DeckAlternates.js" as Alternates

Item {
    id: panel
    width: 640
    height: 240
    VK.BaseKey {
        id: period
        x: 540
        y: 170
        width: 58
        height: 46
        weight: 1
        text: "."
        key: Qt.Key_Period
        showPreview: false
        smallTextVisible: false
        uppercased: false
        // The Russian and English Plasma layouts both supply this native list.
        alternativeKeys: Alternates.keys(text, "!.?", true)
        smallText: Alternates.hint(text, alternativeKeys, uppercased)
    }
    VK.BaseKey {
        id: letter
        width: 58
        height: 46
        weight: 1
        showPreview: false
        smallTextVisible: false
        uppercased: false
        property var nativeKeys: []
        property bool numberRow: true
        alternativeKeys: Alternates.keys(text, nativeKeys, numberRow)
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
            for (const shown of [true, false])
                compare(Alternates.keys(".", "!.?", shown), [".", ",", "?", "!", "…", ":", ";"])
            compare(Alternates.keys("б", [], true), ["б", "«", "“"])
            compare(Alternates.keys("ю", [], true), ["ю", "»", "”"])
            compare(Alternates.hint("е", Alternates.keys("е", "её", false), true), "Ё")
            compare(Alternates.hint("ь", Alternates.keys("ь", "ьъ", true), true), "Ъ")
            compare(Alternates.keys(",", [], true), [])
            const options = Alternates.keys("e", "êe3ëèé", true)
            compare(options, ["e", "{", "[", "("])
            compare(Alternates.hint("e", options, true), "{")
            // A letter outside the supported alphabets keeps its layout's variants.
            compare(Array.from(Alternates.keys("ç", "çćč", true)), ["ç", "ć", "č"])
        }
        function test_every_letter_has_a_stationary_choice() {
            // Plasma's Russian page has 31 letter keys. Ё and ъ are under е and ь.
            const rows = [
                { letters: "йцукенгшщзх", hints: "[]{}ё<>/\\|=", compact: "1234ё67890=" },
                { letters: "фывапролджэ", hints: "@#₽_&-+();—" },
                { letters: "ячсмитьбю", hints: "*\"':!?ъ«»" },
                { letters: "qwertyuiop", hints: "[]{}<>/\\|=", compact: "1234567890" },
                { letters: "asdfghjkl", hints: "@#$_&-+()" },
                { letters: "zxcvbnm", hints: "*\"':;!?" }
            ]
            const native = { "е": "её", "ь": "ьъ", e: "êe3ëèé", r: "ŕr4ř",
                             t: "ţt5ŧť", y: "ÿy6ýŷ", l: "ĺŀłļľl" }
            for (const shown of [true, false]) {
                letter.numberRow = shown
                for (const row of rows) {
                    const expected = !shown && row.compact ? row.compact : row.hints
                    compare(expected.length, row.letters.length)
                    for (let i = 0; i < row.letters.length; ++i) {
                        const symbol = row.letters[i]
                        letter.text = symbol
                        letter.nativeKeys = native[symbol] || []
                        const options = letter.effectiveAlternativeKeys
                        const description = symbol + " (number row " + shown + ")"
                        verify(options.length > 0, description)
                        compare(new Set(options).size, options.length, description)
                        verify(!options.includes(symbol), description)
                        // Native accents and digit shortcuts must not leak into the curated menu.
                        compare(letter.alternativeKeys, Alternates.keys(symbol, [], shown), description)
                        if (shown)
                            verify(!/[0-9]/.test(options.join("")), description)
                        verify(options.includes(row.hints[i]), description)
                        const hint = Alternates.hint(symbol, letter.alternativeKeys, false)
                        compare(hint, expected[i], description)
                        compare(Alternates.hint(symbol, letter.alternativeKeys, true), hint.toUpperCase(), description)
                        compare(options[letter.effectiveAlternativeKeysHighlightIndex], hint, description)
                    }
                }
            }
        }
        function test_new_letter_holds_emit_the_printed_hint() {
            letter.numberRow = true
            for (const symbol of ["w", "ф"]) {
                letter.text = symbol
                letter.nativeKeys = symbol === "w" ? "w2" : []
                const hint = Alternates.hint(symbol, letter.alternativeKeys, false)
                verify(hint.length > 0)
                right.begin(letter, Qt.point(570, 190))
                tryVerify(() => right.opened)
                right.release()
                compare(choices.count, 1)
                compare(choices.signalArguments[0][1], hint)
                choices.clear()
                compare(taps.count, 0)
            }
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
            right.begin(period, Qt.point(570, 190))
            right.release()
            right.release()
            compare(taps.count, 1)
            compare(taps.signalArguments[0][0].text, ".")
            compare(choices.count, 0)
            verify(!right.opened && !right.tracking)
        }
        function test_holdSelectFromEitherSide() {
            compare(period.smallText, ",")
            compare(period.effectiveAlternativeKeys[period.effectiveAlternativeKeysHighlightIndex], ",")
            left.begin(period, Qt.point(240, 190))
            right.begin(period, Qt.point(570, 190))
            tryVerify(() => left.opened && right.opened)
            compare(left.choices[left.selected], ",")
            compare(right.choices[right.selected], ",")
            verify(right.x + right.width <= panel.width)
            verify(left.x + left.width < panel.width * 0.55)
            const question = right.choices.indexOf("?")
            verify(question >= 0)
            compare(Math.abs(question - right.selected), 1)
            const selectX = right.x + (question + 0.5) * right.cellWidth
            right.update(Qt.point(selectX, 189))
            right.release()
            right.release()
            left.release()
            compare(choices.count, 1)
            compare(choices.signalArguments[0][1], "?")
            compare(otherChoices.signalArguments[0][1], ",")
            compare(taps.count, 0)
            right.begin(period, Qt.point(570, 190))
            right.release()
            compare(taps.count, 1)
        }
        function test_cancel() {
            right.begin(period, Qt.point(570, 190))
            tryVerify(() => right.opened)
            right.update(Qt.point(570, 90))
            right.release()
            right.begin(period, Qt.point(570, 190))
            right.cancel()
            right.release()
            compare(taps.count, 0)
            compare(choices.count, 0)
        }
        function test_lostController() {
            right.begin(period, Qt.point(570, 190))
            tryVerify(() => right.opened)
            tryVerify(() => !right.tracking, 1000)
            right.release()
            compare(taps.count, 0)
            compare(choices.count, 0)
        }
    }
}
