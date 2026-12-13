pragma Singleton
pragma ComponentBehavior: Bound
import QtQuick
import QtCore
import org.kde.plasma.workspace.dbus as DBus

// One owner per keyboard. Locale and symbol pages may overlap while the layout loader
// switches them; stacking independent Bindings would restore an obsolete custom palette.
QtObject {
    id: skin
    property Item keyboard: null
    readonly property bool presented: !!keyboard && keyboard.visible && !!keyboard.Window.window && keyboard.Window.window.visible
    // Fullscreen Decktil uses a different Window and keeps its existing size.
    property bool desktopMode: false
    readonly property var desktopPanel: desktopMode && keyboard ? keyboard.Window.window : null
    readonly property var breeze: desktopPanel && keyboard.style ? keyboard.style : null
    readonly property string profileService: "local.deck.PlasmaKeyboard"
    property int codexPanelLimit: 0
    property int panelRequest: 0
    readonly property real compactHeight: desktopPanel ? codexPanelLimit - Number(desktopPanel.padding ?? 0) * 2 : 0
    readonly property bool compactPanel: breeze && compactHeight >= 150 &&
        compactHeight < breeze.targetKeyboardHeight && keyboard.width > 0

    function refreshPanelLimit() {
        const request = ++panelRequest
        if (!desktopPanel || !bridgeOwner.registered) {
            codexPanelLimit = 0
            return
        }
        DBus.SessionBus.asyncCall({ service: profileService, path: "/Pads", iface: profileService,
            member: "CodexPanelLimit", signature: "()", arguments: [] }, reply => {
            if (request === panelRequest && bridgeOwner.registered && desktopPanel)
                codexPanelLimit = Number(reply.value.value ?? reply.value)
        }, () => {
            if (request === panelRequest)
                codexPanelLimit = 0
        })
    }
    onDesktopPanelChanged: Qt.callLater(refreshPanelLimit)
    property DBus.DBusServiceWatcher geometryOwner: DBus.DBusServiceWatcher {
        id: bridgeOwner
        busType: DBus.BusType.Session
        watchedService: skin.profileService
        onRegisteredChanged: skin.refreshPanelLimit()
    }
    property DBus.SignalWatcher geometryNotifications: DBus.SignalWatcher {
        busType: DBus.BusType.Session
        service: skin.profileService
        path: "/Pads"
        iface: skin.profileService
        function dbusCodexPanelLimitChanged() { skin.refreshPanelLimit() }
    }
    property Binding compactDesignWidth: Binding {
        target: skin.breeze; property: "keyboardDesignWidth"; when: skin.compactPanel
        // Qt computes rendered height from designWidth. Unlike maxHeight,
        // adjusting the ratio does not scale the touch targets horizontally.
        value: skin.compactPanel ? skin.breeze.keyboardDesignHeight * skin.keyboard.width / skin.compactHeight : 0
    }
    property Binding compactTopInset: Binding {
        target: skin.breeze; property: "keyboardRelativeTopMargin"; when: skin.compactPanel
        value: skin.compactPanel ? 14 / skin.compactHeight : 0
    }
    property string preset: "default"
    property color backgroundStart: "#31363B"
    property color backgroundEnd: "#31363B"
    property color keyStart: "#454B50"
    property color keyEnd: "#454B50"
    property color ink: "#FCFCFC"
    property color highlight: "#3DAEE9"
    property bool horizontal: false
    property bool continuous: false
    readonly property bool usingSkin: preset !== "default"
    readonly property var theme: keyboard && keyboard.style ? keyboard.style.theme || null : null
    readonly property color textColor: usingSkin ? ink : (theme ? theme.keyTextColor : systemColors.text)
    readonly property color accentColor: usingSkin ? highlight : systemColors.highlight
    readonly property color popupColor: translucent(usingSkin ? backgroundEnd : (theme ? theme.secondaryColor : systemColors.window), 0.92)
    readonly property color accentTextColor: luminance(accentColor) > 0.179 ? "#000000" : "#FFFFFF"
    property SystemPalette systemColors: SystemPalette {}

    property Settings settings: Settings {
        location: StandardPaths.writableLocation(StandardPaths.GenericConfigLocation) + "/decktil/appearance.ini"
        category: "Appearance"
    }
    property bool showNumberRow: true
    property Settings layoutSettings: Settings {
        location: skin.settings.location
        category: "Layout"
    }
    property Settings styleSettings: Settings {
        location: skin.settings.location
        category: "Style"
    }
    property int radius: 10
    property int depth: 55
    property int labelSize: 100
    property int hintSize: 100
    property bool showHints: true
    property color leftPad: "#52C9FF"
    property color rightPad: "#FFBB59"
    function bounded(name, fallback, lo, hi) {
        const raw = String(styleSettings.value(name, fallback))
        const value = Number(raw)
        return /^\d+$/.test(raw) && value >= lo && value <= hi ? value : fallback
    }
    function readColor(name, fallback) {
        const raw = String(styleSettings.value(name, fallback))
        return /^#[a-fA-F0-9]{6}$/.test(raw) ? raw : fallback
    }
    function reload() {
        styleSettings.sync()
        radius = bounded("radius", 10, 0, 18)
        depth = bounded("depth", 55, 0, 100)
        labelSize = bounded("labelSize", 100, 85, 120)
        hintSize = bounded("hintSize", 100, 75, 125)
        showHints = String(styleSettings.value("showHints", true)).toLowerCase() !== "false"
        leftPad = readColor("leftPad", "#52C9FF")
        rightPad = readColor("rightPad", "#FFBB59")
        layoutSettings.sync()
        showNumberRow = String(layoutSettings.value("numberRow", true)).toLowerCase() !== "false"
        settings.sync()
        preset = settings.value("preset", "default")
        if (usingSkin) {
            backgroundStart = settings.value("backgroundStart", "#31363B")
            backgroundEnd = settings.value("backgroundEnd", "#31363B")
            keyStart = settings.value("keyStart", "#454B50")
            keyEnd = settings.value("keyEnd", "#454B50")
            ink = settings.value("text", "#FCFCFC")
            highlight = settings.value("accent", "#3DAEE9")
            const direction = settings.value("direction", "vertical")
            continuous = direction === "flow"
            horizontal = continuous || direction === "horizontal"
        }
    }
    function translucent(color, alpha) {
        return Qt.rgba(color.r, color.g, color.b, alpha)
    }
    function luminance(color) {
        function linear(value) { return value <= 0.04045 ? value / 12.92 : Math.pow((value + 0.055) / 1.055, 2.4) }
        return 0.2126 * linear(color.r) + 0.7152 * linear(color.g) + 0.0722 * linear(color.b)
    }
    function digitTone(base) {
        return Qt.tint(base, translucent(accentColor, 0.12))
    }
    readonly property var digitHintStyle: usingSkin ? hintStyle(digitTone(keyStart), digitTone(keyEnd))
        : hintStyle(digitTone(theme ? theme.normalKeyBackgroundColor : systemColors.button))
    readonly property var keyHintStyle: usingSkin ? hintStyle(keyStart, keyEnd)
        : hintStyle(theme ? theme.normalKeyBackgroundColor : systemColors.button)
    readonly property var pressedKeyHintStyle: usingSkin
        ? hintStyle(Qt.tint(keyStart, translucent(accentColor, 0.30)), Qt.tint(keyEnd, translucent(accentColor, 0.30)))
        : hintStyle(theme ? theme.normalKeyPressedBackgroundColor : systemColors.highlight)
    function hintStyle(start, end = start) {
        let darkest = 1
        let lightest = 0
        // A gradient's darkest point can fall between its endpoints.
        for (let i = 0; i <= 16; ++i) {
            const light = luminance(Qt.tint(start, translucent(end, i / 16)))
            darkest = Math.min(darkest, light)
            lightest = Math.max(lightest, light)
        }
        const preferred = Qt.tint(textColor, translucent(accentColor, 0.35))
        for (const ink of [preferred, textColor, Qt.rgba(1, 1, 1, 1), Qt.rgba(0, 0, 0, 1)]) {
            const light = luminance(ink)
            if ((light + 0.05) / (lightest + 0.05) >= 4.6 || (darkest + 0.05) / (light + 0.05) >= 4.6)
                return { ink: ink, needsBacking: false, backing: "transparent" }
        }
        return { ink: preferred, needsBacking: true, backing: luminance(preferred) > 0.179 ? "black" : "white" }
    }
    property Timer settingsPoll: Timer {
        running: skin.presented
        repeat: true
        interval: 750
        onTriggered: skin.reload()
    }
    onPresentedChanged: if (presented) Qt.callLater(reload)
    Component.onCompleted: Qt.callLater(reload)
    // Breeze uses these roles for native glyphs and its alternate-character picker.
    // When the page or custom palette goes away, Binding restores the original KDE bindings.
    readonly property bool hasTheme: !!theme
    readonly property bool colorsActive: hasTheme && usingSkin
    property Binding keyUnderlay: Binding { target: skin.theme; property: "normalKeyBackgroundColor"; value: skin.keyStart; when: skin.colorsActive }
    property Binding functionUnderlay: Binding { target: skin.theme; property: "highlightedKeyBackgroundColor"; value: skin.keyStart; when: skin.colorsActive }
    property Binding pressedUnderlay: Binding { target: skin.theme; property: "normalKeyPressedBackgroundColor"; value: skin.keyStart; when: skin.colorsActive }
    property Binding mainText: Binding { target: skin.theme; property: "keyTextColor"; value: skin.ink; when: skin.colorsActive }
    property Binding smallText: Binding { target: skin.theme; property: "keySmallTextColor"; value: skin.ink; when: skin.colorsActive }
    property Binding popupSurface: Binding { target: skin.theme; property: "popupBackgroundColor"; value: skin.popupColor; when: skin.hasTheme }
    property Binding popupInk: Binding { target: skin.theme; property: "popupTextColor"; value: skin.ink; when: skin.colorsActive }
    property Binding popupSelectedInk: Binding { target: skin.theme; property: "popupTextSelectedColor"; value: skin.ink; when: skin.colorsActive }
    property Binding popupBorder: Binding { target: skin.theme; property: "popupBorderColor"; value: skin.accentColor; when: skin.colorsActive }
    property Binding popupHighlight: Binding { target: skin.theme; property: "popupHighlightColor"; value: skin.translucent(skin.accentColor, 0.28); when: skin.colorsActive }
    property Binding popupHighlightBorder: Binding { target: skin.theme; property: "popupHighlightBorderColor"; value: skin.accentColor; when: skin.colorsActive }
    property Binding indicator: Binding { target: skin.theme; property: "modeKeyAccentColor"; value: skin.accentColor; when: skin.colorsActive }
}
