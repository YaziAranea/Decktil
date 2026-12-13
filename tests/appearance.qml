import QtQuick
import "layouts/fallback"

Window {
    visible: true
    width: 240
    height: 120
    TextInput { id: field; text: "привет hello"; focus: true; Component.onCompleted: select(2, 7) }
    Item {
        // Model the native keyboard retaining its owner while layout pages are destroyed.
        property alias keyboardLayoutLoader: page
        property var style: null
        Loader {
            id: page
            sourceComponent: Item {
                id: layout
                property QtObject skin: DeckAppearance { layout: layout }
            }
        }
    }
    readonly property var skin: page.item ? page.item.skin : null
    Loader {
        id: key
        width: 88
        height: 40
        active: !!skin
        sourceComponent: Item {
            property string smallText: "?"
            property bool pressed: false
            property alias hint: label
            DeckKeyHint { id: label; hintPalette: skin.palette }
        }
    }
    property var firstPalette: null
    property bool initialized: false
    function hintIsReadable(needsBacking) {
        for (const name of ["", "deckDigit3"]) {
            key.item.objectName = name
            if (!checkContrast(needsBacking)) return false
        }
        return true
    }
    function checkContrast(needsBacking) {
        const hint = key.item.hint
        if (!hint || !hint.visible || hint.opacity !== 1 || hint.font.pixelSize < 15
                || hint.x <= key.width / 2 + 10 || hint.x + hint.implicitWidth > key.width
                || hint.y < 0 || hint.y + hint.implicitHeight > key.height
                || hint.hintStyle.needsBacking !== needsBacking)
            return false
        function contrast(color) {
            const ink = skin.palette.luminance(hint.color)
            const background = skin.palette.luminance(color)
            return (Math.max(background, ink) + 0.05) / (Math.min(background, ink) + 0.05)
        }
        const palette = skin.palette
        for (const pressed of [false, true]) {
            key.item.pressed = pressed
            if (hint.hintStyle.needsBacking) {
                if (contrast(hint.children[0].color) < 4.5 || !hint.children[0].visible) return false
            } else {
                for (let i = 0; i <= 64; ++i) {
                    let sample = Qt.tint(palette.keyStart, palette.translucent(palette.keyEnd, i / 64))
                    if (pressed) sample = Qt.tint(sample, palette.translucent(palette.accentColor, 0.3))
                    else if (key.item.objectName) sample = palette.digitTone(sample)
                    if (contrast(sample) < 4.5) return false
                }
            }
        }
        key.item.pressed = false
        return true
    }
    Timer {
        interval: 80
        running: true
        repeat: true
        onTriggered: {
            if (!skin || !skin.palette) return
            if (!initialized && skin.palette.preset === "porcelain") {
                if (String(skin.textColor) !== "#252b36" || String(skin.accentColor) !== "#2857ba"
                        || String(skin.accentTextColor) !== "#ffffff" || skin.palette.horizontal || !hintIsReadable(false)) {
                    Qt.exit(2)
                    return
                }
                initialized = true
                firstPalette = skin.palette
                page.active = false
                page.active = true
                console.warn("Decktil palette loaded")
                return
            }
            if (!initialized || skin.palette.preset !== "custom") return
            const correct = skin.palette === firstPalette && skin.palette.horizontal && String(skin.palette.backgroundEnd) === "#432138"
                && String(skin.palette.keyStart) === "#195858" && String(skin.textColor) === "#f9ffff"
                && String(skin.accentColor) === "#ffdb60" && String(skin.accentTextColor) === "#000000"
                && skin.palette.radius === 14 && skin.palette.depth === 25
                && skin.palette.labelSize === 110 && skin.palette.hintSize === 115
                && String(skin.palette.leftPad) === "#8040f2" && String(skin.palette.rightPad) === "#acf5a7"
                && field.text === "привет hello" && field.selectionStart === 2 && field.selectionEnd === 7 && field.activeFocus
                && hintIsReadable(false)
            skin.palette.keyStart = "black"
            skin.palette.keyEnd = "white"
            const customReadable = hintIsReadable(true)
            if (!correct || !customReadable)
                console.error("Palette verification failed", correct, customReadable, skin.palette.keyHintStyle)
            Qt.exit(correct && customReadable ? 0 : 2)
        }
    }
}
