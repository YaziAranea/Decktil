pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.VirtualKeyboard
import "../DecktilStyle" as SharedStyle

QtObject {
    id: skin
    required property Item layout
    property bool desktopMode: false
    property var keyboard: null
    readonly property var palette: SharedStyle.Palette
    readonly property bool presented: !!layout && layout.visible && !!layout.Window.window && layout.Window.window.visible
    readonly property bool usingSkin: !!palette && palette.usingSkin
    readonly property color textColor: palette ? palette.textColor : systemColors.text
    readonly property color accentColor: palette ? palette.accentColor : systemColors.highlight
    readonly property color accentTextColor: palette ? palette.accentTextColor : systemColors.highlightedText
    readonly property color popupColor: palette ? palette.popupColor : systemColors.window
    property SystemPalette systemColors: SystemPalette {}
    property Item backdrop: null
    property bool decorated: false
    function translucent(color, alpha) { return Qt.rgba(color.r, color.g, color.b, alpha) }
    function findKeyboard() {
        for (let item = layout; item; item = item.parent) {
            if (item.keyboardLayoutLoader !== undefined && item.style !== undefined) return item
        }
        return null
    }
    // Leave input, focus, hit targets and the native layout geometry to Breeze.
    // Attach paint only to the backing item inside its existing key panel.
    function decorateKeys(item) {
        let count = 0
        if (item.keyPanelDelegate !== undefined) {
            for (let loader of item.children) {
                const panel = loader.item
                if (!panel || !panel.background || panel.control !== item) continue
                if (!panel.background.children.some(child => child.objectName === "decktilKeyGradient")) {
                    // Check optional properties once. Reading them in Binding.when
                    // re-enters the binding when switching back to the system theme.
                    const paint = keyPaint.createObject(panel.background, {
                        keyControl: item, keyPanel: panel,
                        hasRadius: panel.radius !== undefined, hasColor: panel.color !== undefined
                    })
                    if (paint) decorateLegends(panel, paint)
                }
                ++count
            }
        } else {
            for (let child of item.children) count += decorateKeys(child)
        }
        return count
    }
    function decorateLegends(item, paint) {
        if (item.isMask !== undefined && item.color !== undefined && item.source !== undefined) {
            glyphPaint.createObject(item, {glyph: item, paint: paint})
            return
        }
        if (item.font !== undefined && item.text !== undefined && item.horizontalAlignment !== undefined) {
            if (!item.anchors.centerIn) return
            labelPaint.createObject(item, {label: item, paint: paint})
            return
        }
        for (let child of item.children) decorateLegends(child, paint)
    }
    function decorate() {
        keyboard = findKeyboard()
        if (!keyboard || !keyboard.style) return
        if (!backdrop) {
            for (let child of keyboard.children) {
                if (child.sourceComponent === keyboard.style.keyboardBackground && child.item) {
                    backdrop = panelPaint.createObject(child.item)
                    break
                }
            }
        }
        decorated = decorateKeys(layout) > 0 && !!backdrop
    }

    property Timer waitForPanels: Timer {
        running: skin.presented && !skin.decorated
        interval: 250
        repeat: true
        onTriggered: skin.decorate()
    }
    onUsingSkinChanged: Qt.callLater(decorate)
    onPresentedChanged: if (presented) Qt.callLater(refresh)
    function refresh() {
        keyboard = findKeyboard()
        palette.desktopMode = skin.desktopMode
        palette.keyboard = keyboard || layout
        palette.reload()
        Qt.callLater(decorate)
    }
    Component.onCompleted: Qt.callLater(refresh)
    Component.onDestruction: if (backdrop) backdrop.destroy()

    property Component panelPaint: Component {
        Rectangle {
            objectName: "decktilPanelGradient"
            anchors.fill: parent
            visible: skin.usingSkin && skin.layout.visible
            gradient: Gradient {
                orientation: skin.palette.horizontal ? Gradient.Horizontal : Gradient.Vertical
                GradientStop { position: 0; color: skin.palette.backgroundStart }
                GradientStop { position: 1; color: skin.palette.backgroundEnd }
            }
        }
    }
    property Component keyPaint: Component {
        Rectangle {
            id: paint
            objectName: "decktilKeyGradient"
            required property Item keyControl
            required property Item keyPanel
            required property bool hasRadius
            required property bool hasColor
            readonly property bool indicated: keyControl.pressed ||
                (keyControl.key === Qt.Key_Shift && InputContext.capsLockActive)
            readonly property bool enter: keyControl.key === Qt.Key_Return || keyControl.key === Qt.Key_Enter
            readonly property bool digit: keyControl.objectName.startsWith("deckDigit")
            readonly property bool suggestion: keyControl.objectName.startsWith("deckSuggestion")
            readonly property bool space: keyControl.key === Qt.Key_Space
            readonly property bool secondary: !suggestion && !space && (keyControl.functionKey || keyControl.highlighted)
            readonly property color foreground: enter ? skin.accentTextColor : skin.textColor
            readonly property bool sculpted: skin.usingSkin || ((digit || skin.palette.depth !== 55) && !!skin.palette.theme)
            readonly property real relief: suggestion ? 0 : skin.palette.depth / 100
            readonly property int lift: indicated ? 0 : Math.round(relief * 3)
            // In a continuous gradient each key samples its own segment of the row.
            // Use layout geometry only. Touch locations and typing never move the gradient.
            readonly property real rowWidth: Math.max(1, skin.layout.width)
            readonly property real leftEdge: keyControl.x + (keyControl.parent ? keyControl.parent.x : 0)
            readonly property color startTone: tone(skin.palette.continuous ? sample(leftEdge) : skin.palette.keyStart)
            readonly property color endTone: tone(skin.palette.continuous ? sample(leftEdge + keyControl.width) : skin.palette.keyEnd)
            function sample(x) {
                return Qt.tint(skin.palette.keyStart, skin.translucent(skin.palette.keyEnd,
                                Math.max(0, Math.min(1, x / rowWidth))))
            }
            function tone(base) {
                if (!skin.usingSkin && skin.palette.theme) {
                    const theme = skin.palette.theme
                    return indicated ? theme.normalKeyPressedBackgroundColor
                                     : digit ? skin.palette.digitTone(theme.normalKeyBackgroundColor)
                                     : secondary ? theme.highlightedKeyBackgroundColor : theme.normalKeyBackgroundColor
                }
                if (enter)
                    return indicated ? Qt.tint(skin.accentColor, skin.translucent(foreground, 0.13)) : skin.accentColor
                if (indicated)
                    return Qt.tint(base, skin.translucent(skin.accentColor, 0.30))
                if (digit)
                    return skin.palette.digitTone(base)
                if (suggestion)
                    return Qt.tint(base, skin.translucent(skin.palette.backgroundStart, 0.56))
                if (secondary)
                    return Qt.tint(base, skin.translucent(skin.accentColor, 0.16))
                return base
            }
            // Paint the lower lip inside the original key, never over a neighbour.
            anchors.fill: parent
            anchors.bottomMargin: lift
            visible: sculpted
            radius: Math.max(0, Math.min(skin.palette.radius, height / 2, width / 2))
            Binding {
                target: paint.keyPanel; property: "radius"
                when: paint.hasRadius && (paint.sculpted || skin.palette.radius !== 10)
                value: paint.radius
            }
            Binding {
                target: paint.keyPanel; property: "color"
                when: paint.sculpted && paint.hasColor
                value: Qt.tint(paint.endTone, Qt.rgba(0, 0, 0, .20 + paint.relief * .25))
            }
            border.width: indicated ? 2 : (relief > 0 ? 1 : 0)
            border.color: indicated ? (enter ? foreground : skin.accentColor)
                         : Qt.rgba(1, 1, 1, 0.06 + relief * 0.14)
            gradient: Gradient {
                orientation: skin.palette.horizontal ? Gradient.Horizontal : Gradient.Vertical
                GradientStop { position: 0; color: paint.startTone }
                GradientStop { position: 1; color: paint.endTone }
            }
            Rectangle {
                visible: paint.space && paint.height >= 22
                width: Math.min(parent.width * 0.3, 85)
                height: 2
                radius: 1
                anchors.horizontalCenter: parent.horizontalCenter
                anchors.bottom: parent.bottom
                anchors.bottomMargin: 3
                color: skin.translucent(skin.accentColor, 0.7)
            }
        }
    }

    property Component labelPaint: Component {
        QtObject {
            id: legend
            required property Item label
            required property Item paint
            readonly property bool resize: skin.usingSkin || skin.palette.labelSize !== 100
            readonly property real size: {
                const factor = skin.palette.labelSize / 100
                const count = Math.max(1, label.text.length)
                const base = paint.suggestion ? 49 : paint.space ? 43 : count > 1 ? 47 : 62
                const scale = skin.keyboard && skin.keyboard.style ? skin.keyboard.style.scaleHint : 0.34
                const desired = Math.max(12, base * scale * factor)
                return Math.max(9, Math.round(Math.min(desired, paint.height * 0.80,
                                (paint.width - 8) / (count * 0.68))))
            }
            property Binding sizeBinding: Binding {
                target: legend.label; property: "font.pixelSize"
                value: legend.size; when: legend.resize
            }
            property Binding weightBinding: Binding {
                target: legend.label; property: "font.weight"
                value: legend.paint.digit ? Font.DemiBold : legend.paint.suggestion ? Font.Normal : Font.Medium
                when: skin.usingSkin || legend.paint.digit
            }
            property Binding labelColor: Binding {
                target: legend.label; property: "color"
                value: legend.paint.foreground; when: skin.usingSkin
            }
            property Binding labelOpacity: Binding {
                target: legend.label; property: "opacity"
                value: 0.86; when: skin.usingSkin && legend.paint.space
            }
        }
    }

    property Component glyphPaint: Component {
        QtObject {
            id: glyphStyle
            required property Item glyph
            required property Item paint
            property Binding tint: Binding { target: glyphStyle.glyph; property: "color"; value: glyphStyle.paint.foreground; when: skin.usingSkin }
            property Binding mask: Binding { target: glyphStyle.glyph; property: "isMask"; value: true; when: skin.usingSkin }
        }
    }
}
