import QtQuick
import QtQuick.VirtualKeyboard
import QtQuick.VirtualKeyboard.Settings
import org.kde.plasma.workspace.dbus as DBus

QtObject {
    id: selector
    required property Item layout
    property QtObject gamePanel: null
    property real typingScale: 1
    property Item leftKey: null
    property Item rightKey: null
    property point leftPosition: Qt.point(0, 0)
    property point rightPosition: Qt.point(0, 0)
    property int contacts: 0
    property int held: 0
    property real leftPressure: 0
    property real rightPressure: 0
    property int eraseOwner: 0
    property int eraseSerial: 0
    property int emptyCheckSerial: 0
    property double emptyCheckDeadline: 0
    property double confirmEmptyAfter: 0
    property int emptyCheckGeneration: 0
    property var emptyCheckInputItem: null
    property double lastControllerFrame: 0
    readonly property int eraseButton: 16
    readonly property real pasteKeyWidth: Math.min(layout.width * 0.4, Math.max(100, layout.width * 0.105))
    signal aboutToPaste()
    signal personalChanged()
    signal repeatCancelled()

    function keyAt(item, x, y, includeDisabled = false) {
        for (let child of item.children) {
            if (!child.visible || (!includeDisabled && !child.enabled))
                continue
            const point = child.mapFromItem(layout, x, y)
            if (!child.contains(point))
                continue
            if (child.keyType !== undefined)
                return child.keyType === QtVirtualKeyboard.KeyType.FillerKey ? null : child
            const nested = keyAt(child, x, y, includeDisabled)
            if (nested)
                return nested
        }
        return null
    }

    function axis(value) {
        return Math.max(-1, Math.min(1, Number(value) * typingScale / 32767))
    }

    function padPosition(side, rawX, rawY) {
        const fraction = (axis(rawX) + 1) / 2
        const x = ((side === 0 ? 0 : 0.45) + fraction * 0.55) * (layout.width - 1)
        const y = (1 - axis(rawY)) / 2 * (layout.height - 1)
        return Qt.point(x, y)
    }

    function stablePadPosition(side, rawX, rawY, previous) {
        const point = padPosition(side, rawX, rawY)
        if (!previous)
            return point

        // At Deck resolution a resting thumb can wander a few pixels.
        // Keep that motion inside a circle and let a swipe catch up in one frame.
        const radius = 3 * layout.width / 1280
        const dx = point.x - previous.x
        const dy = point.y - previous.y
        const distance = Math.hypot(dx, dy)
        if (distance <= radius)
            return previous
        if (distance >= 3 * radius)
            return point
        const gain = 1.5 * (distance - radius) / distance
        return Qt.point(previous.x + dx * gain, previous.y + dy * gain)
    }

    function keyLabel(key) {
        if (!key)
            return ""
        const russian = InputContext.locale.startsWith("ru")
        switch (key.keyType) {
        case QtVirtualKeyboard.KeyType.SpaceKey: return russian ? "Пробел" : "Space"
        case QtVirtualKeyboard.KeyType.BackspaceKey: return russian ? "Стереть" : "Backspace"
        case QtVirtualKeyboard.KeyType.EnterKey: return key.displayText || (russian ? "Ввод" : "Enter")
        case QtVirtualKeyboard.KeyType.ShiftKey: return "Shift"
        case QtVirtualKeyboard.KeyType.ChangeLanguageKey: return russian ? "Язык" : "Language"
        case QtVirtualKeyboard.KeyType.HideKeyboardKey: return russian ? "Скрыть" : "Hide"
        default: {
            const label = key.displayText || key.text
            return key.uppercased ? label.toUpperCase() : label
        }
        }
    }

    function pasteClipboard() {
        if (gamePanel) {
            gamePanel.paste()
            return
        }
        const target = InputContext.inputItem
        const page = layout
        if (!target || !page.visible || !page.Window.window?.visible)
            return
        DBus.SessionBus.asyncCall({
            service: "local.deck.PlasmaKeyboard", path: "/Pads",
            iface: "local.deck.PlasmaKeyboard", member: "PasteClipboard", signature: "()", arguments: []
        }, reply => {
            if (!page || !page.visible || !page.Window.window?.visible || InputContext.inputItem !== target)
                return
            commitClipboardText(String(reply.value.value ?? reply.value))
        }, () => {})
    }

    function commitClipboardText(text) {
        if (!text.length)
            return
        // Editors may report identical text after a replacement. End the
        // personal learning sequence explicitly, before any acknowledgements.
        aboutToPaste()
        // Keep each UTF-8 commit below the Wayland message limit (4096 bytes).
        for (let start = 0; start < text.length;) {
            let end = Math.min(start + 900, text.length)
            const last = text.charCodeAt(end - 1)
            if (end < text.length && last >= 0xd800 && last <= 0xdbff)
                --end
            InputContext.commit(text.slice(start, end))
            start = end
        }
    }

    function activate(key) {
        if (!key || !key.enabled || !key.visible)
            return
        if (key.objectName === "changeLanguageKey") {
            const locales = VirtualKeyboardSettings.activeLocales
            if (locales.length > 1) {
                const index = locales.indexOf(InputContext.locale)
                const next = locales[(index + 1) % locales.length]
                if (!gamePanel || !gamePanel.requestLocale(next))
                    VirtualKeyboardSettings.locale = next
                return
            }
        }
        if (gamePanel && key.keyType === QtVirtualKeyboard.KeyType.HideKeyboardKey) {
            gamePanel.dismiss()
            return
        }
        if (gamePanel && key.keyType === QtVirtualKeyboard.KeyType.ShiftKey) {
            gamePanel.toggleShift()
            return
        }
        if (!key.noKeyEvent) {
            const text = key.uppercased ? key.text.toUpperCase() : key.text
            if (gamePanel)
                gamePanel.key(key.key, text)
            else
                InputContext.inputEngine.virtualKeyClick(key.key, text,
                    key.uppercased ? Qt.ShiftModifier : Qt.NoModifier)
        }
        key.clicked()
    }

    signal alternateSelected(string symbol)

    function chooseAlternate(key, symbol, side, serial) {
        if (!key || !key.enabled || !key.visible || !layout.visible || !symbol)
            return
        if (gamePanel) {
            gamePanel.key(Qt.Key_unknown, symbol)
            return
        }
        if (serial > 0) {
            const item = InputContext.inputItem
            const page = layout
            const generation = alternateGeneration
            const requested = Date.now()
            DBus.SessionBus.asyncCall({
                service: "local.deck.PlasmaKeyboard", path: "/Pads",
                iface: "local.deck.PlasmaKeyboard", member: "Alternate",
                signature: "(iis)", arguments: [new DBus.int32(side), new DBus.int32(serial),
                                               new DBus.string(symbol)]
            }, reply => {
                const action = Number(reply.value.value ?? reply.value)
                if (action !== 1 && action !== 2)
                    return
                if (page && page.visible && generation === alternateGeneration &&
                        item === InputContext.inputItem && Date.now() - requested < 120)
                    InputContext.commit(symbol)
                if (action === 2)
                    DBus.SessionBus.asyncCall({
                        service: "local.deck.PlasmaKeyboard", path: "/Pads",
                        iface: "local.deck.PlasmaKeyboard", member: "AlternateCommitted",
                        signature: "(ii)", arguments: [new DBus.int32(side), new DBus.int32(serial)]
                    })
            }, () => {})
        } else {
            // Commit the chosen glyph, never the originating A, S, 2 or 3.
            alternateSelected(symbol)
            InputContext.commit(symbol)
        }
        if (InputContext.shiftActive && !InputContext.capsLockActive &&
                InputContext.priv.shiftHandler.toggleShiftEnabled)
            InputContext.priv.shiftHandler.toggleShift()
    }

    property int alternateGeneration: 0

    function cancelHolds() {
        ++alternateGeneration
        leftHold.cancel()
        rightHold.cancel()
    }

    function resetPointers() {
        contacts = 0
        leftKey = null
        rightKey = null
    }

    function resetController() {
        resetPointers()
        held = 0
        stopErase()
        cancelEmptyCheck()
        cancelHolds()
    }

    function pressKey(key, bit, menu, position, serial) {
        menu.inputSerial = serial
        if (isBackspace(key))
            startErase(bit, 0)
        else if (key && key.deckHasAlternates && key.effectiveAlternativeKeys.length && (held & bit))
            menu.begin(key, position)
        else
            activate(key)
    }

    function trackHold(menu, bit, position) {
        if (!menu.tracking)
            return
        if (contacts & bit)
            menu.update(position)
        if (!(held & bit))
            menu.release()
    }

    function stopErase() {
        eraseTimer.stop()
        eraseOwner = 0
        eraseSerial = 0
    }

    function cancelEmptyCheck() {
        emptyCheckTimer.stop()
        emptyCheckSerial = 0
        emptyCheckInputItem = null
        ++emptyCheckGeneration
    }

    function watchForEmpty(serial, initiallyEmpty) {
        cancelEmptyCheck()
        const now = Date.now()
        emptyCheckSerial = serial
        emptyCheckInputItem = InputContext.inputItem
        emptyCheckDeadline = now + 360
        confirmEmptyAfter = initiallyEmpty ? now + 65 : 0
        emptyCheckTimer.restart()
    }

    function finishEmptyCheck(serial) {
        cancelEmptyCheck()
        stopErase()
        requestClose(serial)
    }

    function confirmEmpty(serial, paragraphMarker) {
        const generation = emptyCheckGeneration
        emptyCheckTimer.stop()
        if (paragraphMarker)
            stopErase() // Holding X at the start must not send another Backspace.
        DBus.SessionBus.asyncCall({
            service: "local.deck.PlasmaKeyboard", path: "/Pads",
            iface: "local.deck.PlasmaKeyboard", member: "ConfirmEmpty",
            signature: "(ib)", arguments: [new DBus.int32(serial), new DBus.bool(paragraphMarker)]
        }, reply => {
            if (generation !== emptyCheckGeneration || serial !== emptyCheckSerial)
                return
            refreshEditor()
            const text = InputContext.surroundingText
            if ((reply.value.value ?? reply.value) === true && layout.visible
                    && emptyCheckInputItem === InputContext.inputItem && atUnselectedStart()
                    && text === (paragraphMarker ? "\n" : "")) {
                finishEmptyCheck(serial)
            } else {
                cancelEmptyCheck()
            }
        }, () => {
            if (generation === emptyCheckGeneration)
                cancelEmptyCheck()
        })
    }

    function refreshEditor() {
        // Plasma receives surrounding text and caret changes asynchronously.
        // Re-query its focused input listener before deciding to dismiss.
        // qmllint disable missing-property
        Qt.inputMethod.update(Qt.ImSurroundingText | Qt.ImCurrentSelection | Qt.ImCursorPosition | Qt.ImAnchorPosition)
        // qmllint enable missing-property
    }

    function atUnselectedStart() {
        const hints = InputContext.inputMethodHints
        return !(hints & (Qt.ImhHiddenText | Qt.ImhSensitiveData))
            && !InputContext.preeditText.length && !InputContext.selectedText.length
            && InputContext.cursorPosition === 0 && InputContext.anchorPosition === 0
    }

    function requestClose(serial) {
        DBus.SessionBus.asyncCall({
            service: "local.deck.PlasmaKeyboard", path: "/Pads",
            iface: "local.deck.PlasmaKeyboard", member: "CloseOnEmpty",
            signature: "(i)", arguments: [new DBus.int32(serial)]
        })
    }

    function eraseOnce(owner) {
        if (gamePanel) {
            gamePanel.key(Qt.Key_Backspace, "")
            return true
        }
        refreshEditor()
        const atStart = atUnselectedStart()
        const surrounding = InputContext.surroundingText
        const initiallyEmpty = atStart && !surrounding.length
        // Wayland reports the result after the key event, often after X is
        // released. Let the editor perform the deletion (including selection
        // and grapheme handling) and dismiss only after it reports empty.
        const physical = owner === eraseButton && eraseSerial > 0
        const ambiguous = physical && atStart && surrounding === "\n"
        if (physical && !(InputContext.inputMethodHints & (Qt.ImhHiddenText | Qt.ImhSensitiveData)))
            watchForEmpty(eraseSerial, initiallyEmpty)
        // The first Wayland snapshot can be blank even in a populated field.
        // Sending Backspace lets the editor handle the press and publish its state.
        InputContext.inputEngine.virtualKeyClick(Qt.Key_Backspace, "", Qt.NoModifier)
        return !ambiguous
    }

    function startErase(owner, serial) {
        stopErase()
        eraseSerial = serial
        if (eraseOnce(owner)) {
            eraseOwner = owner
            eraseTimer.interval = 450
            eraseTimer.start()
        }
    }

    function eraseHeld() {
        if (!eraseOwner || !(held & eraseOwner) || !layout.visible || Date.now() - lastControllerFrame > 350)
            return false
        if (eraseOwner === eraseButton)
            return true
        const key = eraseOwner === 1 ? leftKey : rightKey
        return isBackspace(key)
    }

    function isBackspace(key) {
        return !!key && key.keyType === QtVirtualKeyboard.KeyType.BackspaceKey
    }

    property Timer eraseTimer: Timer {
        repeat: false
        onTriggered: {
            if (!selector.eraseHeld() || !selector.eraseOnce(selector.eraseOwner)) {
                selector.stopErase()
                return
            }
            interval = 75
            restart()
        }
    }
    property Timer emptyCheckTimer: Timer {
        interval: 25
        repeat: true
        onTriggered: {
            const now = Date.now()
            if (!selector.layout.visible || now > selector.emptyCheckDeadline
                    || selector.emptyCheckInputItem !== InputContext.inputItem) {
                selector.cancelEmptyCheck()
                return
            }
            selector.refreshEditor()
            const text = InputContext.surroundingText
            if (!selector.atUnselectedStart() || (text !== "" && text !== "\n"))
                return
            if (now < selector.confirmEmptyAfter)
                return
            const serial = selector.emptyCheckSerial
            if (!text.length && !selector.confirmEmptyAfter) {
                // A known nonempty field reported empty after our Backspace.
                selector.finishEmptyCheck(serial)
            } else {
                // A cold Qt field can report "" with text still present.
                // ProseMirror reports "\n" for an empty paragraph. Ask without
                // sending navigation keys, which a chat can interpret as history.
                selector.confirmEmpty(serial, text === "\n")
            }
        }
    }
    property Connections editorFocus: Connections {
        target: InputContext
        function onInputItemChanged() { selector.resetController() }
        function onLocaleChanged() { selector.resetController() }
    }
    property Connections layoutVisibility: Connections {
        target: selector.layout
        function onWidthChanged() { selector.resetPointers() }
        function onHeightChanged() { selector.resetPointers() }
        function onVisibleChanged() {
            if (!selector.layout.visible)
                selector.resetController()
        }
    }

    function updateFrame(lx, ly, rx, ry, touches, pressed, heldMask, leftForce, rightForce, serial) {
        if (serial === 0)
            resetController()
        if (!layout.visible || layout.width <= 0 || layout.height <= 0)
            return
        lastControllerFrame = Date.now()
        // The gaming touchscreen sends negative serials and uses exact coordinates.
        const continuing = serial > 0 ? contacts : 0
        contacts = Number(touches)
        held = Number(heldMask)
        leftPressure = Number(leftForce) / 31
        rightPressure = Number(rightForce) / 31
        if (contacts & 1)
            leftPosition = stablePadPosition(0, lx, ly, (continuing & 1) ? leftPosition : null)
        if (contacts & 2)
            rightPosition = stablePadPosition(1, rx, ry, (continuing & 2) ? rightPosition : null)
        const cancelMenu = (Number(pressed) & eraseButton) && (leftHold.opened || rightHold.opened)
        if (cancelMenu)
            cancelHolds()
        trackHold(leftHold, 1, leftPosition)
        trackHold(rightHold, 2, rightPosition)
        const nextLeft = (contacts & 1) ? keyAt(layout, leftPosition.x, leftPosition.y) : null
        const nextRight = (contacts & 2) ? keyAt(layout, rightPosition.x, rightPosition.y) : null
        const moved = ((nextLeft && nextLeft !== leftKey) ? 1 : 0)
                    | ((nextRight && nextRight !== rightKey) ? 2 : 0)
        leftKey = nextLeft
        rightKey = nextRight
        if (eraseOwner && !eraseHeld())
            stopErase()
        const selectable = (leftKey ? 1 : 0) | (rightKey ? 2 : 0)
        const clicked = Number(pressed) & selectable
        if (clicked || (Number(pressed) & eraseButton))
            cancelEmptyCheck()
        const pressureTick = (Number(pressed) >> 2) & selectable
        const hovered = moved & ~held & ~clicked & ~pressureTick
        // Switching language or hiding the panel can unload this layout during activation.
        if (serial > 0 && (clicked || hovered || pressureTick)) {
            const cues = hovered | (pressureTick << 2)
            if (gamePanel)
                gamePanel.feedback(Number(serial), clicked, cues)
            else
                DBus.SessionBus.asyncCall({
                    service: "local.deck.PlasmaKeyboard", path: "/Pads",
                    iface: "local.deck.PlasmaKeyboard", member: "Feedback",
                    signature: "(iii)",
                    arguments: [new DBus.int32(serial), new DBus.int32(clicked), new DBus.int32(cues)]
                })
        }
        const alternateSerial = (Number(pressed) & 32) ? Number(serial) : 0
        if (clicked & 1) {
            leftFeedback.pulse()
            pressKey(leftKey, 1, leftHold, leftPosition, alternateSerial)
        }
        if (clicked & 2) {
            rightFeedback.pulse()
            pressKey(rightKey, 2, rightHold, rightPosition, alternateSerial)
        }
        if ((Number(pressed) & eraseButton) && !cancelMenu)
            startErase(eraseButton, Number(serial))
    }

    // Plasma's SignalWatcher subscribes to the whole interface. Dispatch its
    // low-rate notifications here so the palette and word row do not receive
    // (and log an unhandled signal for) every high-rate trackpad frame.
    property DBus.SignalWatcher input: DBus.SignalWatcher {
        busType: DBus.BusType.Session
        service: selector.gamePanel ? "local.deck.DecktilGaming" : "local.deck.PlasmaKeyboard"
        path: "/Pads"
        iface: "local.deck.PlasmaKeyboard"
        function dbusCodexPanelLimitChanged() {
            if (!selector.gamePanel && selector.padPalette)
                Qt.callLater(selector.padPalette.refreshPanelLimit)
        }
        function dbusPersonalChanged() {
            if (!selector.gamePanel)
                selector.personalChanged()
        }
        function dbusCancelRepeat() {
            if (!selector.gamePanel) {
                selector.stopErase()
                selector.cancelEmptyCheck()
                selector.cancelHolds()
                selector.repeatCancelled()
            }
        }
        function dbusFrame(lx, ly, rx, ry, touches, pressed, held, leftForce, rightForce, serial) {
            if (!selector.gamePanel)
                selector.updateFrame(lx, ly, rx, ry, touches, pressed, held, leftForce, rightForce, serial)
        }
    }

    // The controller remains usable in layouts without Decktil's theme object.
    readonly property var padPalette: layout?.deckAppearance?.palette ?? null
    readonly property color leftAccent: padPalette?.leftPad ?? "#52c9ff"
    readonly property color rightAccent: padPalette?.rightPad ?? "#ffbb59"

    function contrastInk(accent) {
        // Without a palette both fallback colours are light.
        const light = padPalette?.luminance ? padPalette.luminance(accent) : 1
        return light < 0.179 ? "#ffffff" : light < 0.24 ? "#000000" : "#101725"
    }

    // Keep the feedback outside KeyboardLayout's rows and native touch hit-test tree.
    property Item feedbackLayer: Item {
        id: feedbackSurface
        // Position beside the outer Loader: Qt checks its children on touch.
        // Explicit dimensions also follow the loader while it changes parents.
        readonly property Item host: {
            for (let item = selector.layout.parent; item; item = item.parent)
                if (item.objectName === "keyboardLayoutLoader")
                    return item
            return selector.layout
        }
        parent: host.parent
        x: host.x
        y: host.y
        width: host.width
        height: host.height
        z: 10
        enabled: false
        visible: parent !== null && selector.layout.visible && selector.contacts !== 0
        readonly property bool splitLabels: leftFeedback.showLabel && rightFeedback.showLabel
            && Math.abs(leftFeedback.labelY - rightFeedback.labelY) < leftFeedback.labelHeight + 4
            && leftFeedback.idealX < rightFeedback.idealX + rightFeedback.labelWidth + 4
            && rightFeedback.idealX < leftFeedback.idealX + leftFeedback.labelWidth + 4
        readonly property real midpoint: (leftFeedback.position.x + rightFeedback.position.x) / 2

        FingerFeedback {
            id: leftFeedback
            isLeft: true
            active: (selector.contacts & 1) !== 0
            held: (selector.held & 1) !== 0
            pressure: selector.leftPressure
            selectedKey: selector.leftKey
            position: selector.leftPosition
            label: leftHold.opened ? "" : selector.keyLabel(selector.leftKey)
            accent: selector.leftAccent
            splitLabels: feedbackSurface.splitLabels
            midpoint: feedbackSurface.midpoint
        }
        FingerFeedback {
            id: rightFeedback
            isLeft: false
            active: (selector.contacts & 2) !== 0
            held: (selector.held & 2) !== 0
            pressure: selector.rightPressure
            selectedKey: selector.rightKey
            position: selector.rightPosition
            label: rightHold.opened ? "" : selector.keyLabel(selector.rightKey)
            accent: selector.rightAccent
            splitLabels: feedbackSurface.splitLabels
            midpoint: feedbackSurface.midpoint
        }
        DeckHold {
            id: leftHold
            property int inputSerial: 0
            objectName: "deckLeftAlternates"
            layout: selector.layout
            leftHand: true
            accent: selector.leftAccent
            selectedInk: selector.contrastInk(accent)
            corner: selector.padPalette?.radius ?? 9
            panelColor: selector.layout?.deckAppearance?.popupColor ?? "#dc212837"
            textColor: selector.layout?.deckAppearance?.textColor ?? "white"
            onTapped: key => selector.activate(key)
            onChosen: (key, symbol) => selector.chooseAlternate(key, symbol, 1, leftHold.inputSerial)
        }
        DeckHold {
            id: rightHold
            property int inputSerial: 0
            objectName: "deckRightAlternates"
            layout: selector.layout
            leftHand: false
            accent: selector.rightAccent
            selectedInk: selector.contrastInk(accent)
            corner: selector.padPalette?.radius ?? 9
            panelColor: selector.layout?.deckAppearance?.popupColor ?? "#dc212837"
            textColor: selector.layout?.deckAppearance?.textColor ?? "white"
            onTapped: key => selector.activate(key)
            onChosen: (key, symbol) => selector.chooseAlternate(key, symbol, 2, rightHold.inputSerial)
        }
    }

    component FingerFeedback: Item {
        id: finger
        required property bool isLeft
        required property bool active
        required property bool held
        required property real pressure
        required property Item selectedKey
        property Item confirmedKey: null
        readonly property bool confirmed: held && confirmedKey !== null && confirmedKey === selectedKey
        onSelectedKeyChanged: confirmedKey = null
        required property point position
        required property string label
        required property color accent
        readonly property color ink: selector.contrastInk(accent)
        required property bool splitLabels
        required property real midpoint
        anchors.fill: parent
        visible: active
        readonly property bool showLabel: active && label.length > 0
        readonly property int labelHeight: Math.round(Math.max(31, Math.min(44, height * 0.18)))
        readonly property real hintSpace: alternate.visible ? alternate.implicitWidth + 5 : 0
        readonly property real labelWidth: Math.min(width / 2 - 8,
            Math.max(labelHeight, caption.implicitWidth + 20) + hintSpace)
        readonly property real idealX: boundX(position.x - labelWidth / 2)
        // Anchor the label to the row, outside the selected key. Crossing
        // the top edge of the layout flips it below the same key.
        readonly property real labelY: {
            if (!selectedKey || !parent) return 0
            const top = selectedKey.mapToItem(finger, 0, 0).y
            const clearance = ring.height / 2 + 3
            const above = Math.min(top - 2, position.y - clearance) - labelHeight
            const below = Math.max(top + selectedKey.height + 2, position.y + clearance)
            const other = isLeft ? selector.rightKey : selector.leftKey
            if (above >= 2) {
                if (!other || other === selectedKey || below + labelHeight > height - 2)
                    return above
                const corner = other.mapToItem(finger, 0, 0)
                if (corner.x >= idealX + labelWidth || corner.x + other.width <= idealX
                        || corner.y >= above + labelHeight || corner.y + other.height <= above)
                    return above
            }
            return Math.min(height - labelHeight - 2, below)
        }

        function boundX(x) {
            return Math.max(2, Math.min(width - labelWidth - 2, x))
        }
        function pulse() {
            confirmedKey = selectedKey
            clickPulse.restart()
        }

        Rectangle {
            // Distinct ring diameters keep both pads visible at the exact same point.
            id: ring
            objectName: finger.isLeft ? "deckLeftCursor" : "deckRightCursor"
            z: 1
            width: finger.isLeft ? 27 : 21
            height: width
            x: Math.max(0, Math.min(parent.width - width, finger.position.x - width / 2))
            y: Math.max(0, Math.min(parent.height - height, finger.position.y - height / 2))
            radius: width / 2
            // A clear centre leaves the letter or alternate symbol visible.
            // Pressure thickens the rim without moving the point of aim.
            color: "transparent"
            border.width: finger.confirmed ? 4 : 2 + Math.round(2 * finger.pressure)
            border.color: finger.confirmed ? finger.ink : finger.accent
            Rectangle {
                anchors.fill: parent
                anchors.margins: -1
                radius: width / 2
                color: "transparent"
                border.width: 1
                border.color: finger.confirmed ? finger.accent : finger.ink
                opacity: finger.confirmed ? 1 : 0.72
            }
            NumberAnimation {
                id: clickPulse
                target: ring
                property: "scale"
                from: 0.8
                to: 1
                duration: 80
            }
        }
        Rectangle {
            objectName: finger.isLeft ? "deckLeftHint" : "deckRightHint"
            visible: finger.showLabel
            width: finger.labelWidth
            height: finger.labelHeight
            x: finger.splitLabels ? finger.boundX(finger.isLeft ? finger.midpoint - width - 3
                                                               : finger.midpoint + 3) : finger.idealX
            y: finger.labelY
            color: finger.confirmed ? finger.ink : finger.accent
            radius: Math.round(height * 0.30)
            border.width: finger.confirmed ? 2 : 1
            border.color: finger.confirmed ? finger.accent
                : Qt.rgba(finger.ink.r, finger.ink.g, finger.ink.b, 0.28)
            Text {
                id: caption
                objectName: finger.isLeft ? "deckLeftCaption" : "deckRightCaption"
                anchors.verticalCenter: parent.verticalCenter
                x: 6
                width: parent.width - 12 - finger.hintSpace
                horizontalAlignment: Text.AlignHCenter
                elide: Text.ElideRight
                text: finger.label
                color: finger.confirmed ? finger.accent : finger.ink
                font.pixelSize: Math.round(finger.labelHeight * (text.length === 1 ? 0.69 : 0.48))
                font.weight: Font.DemiBold
                textFormat: Text.PlainText
            }
            Text {
                // Mirror the long-press symbol here as well: a ring at the
                // exact pad coordinates can cross the corner of the key.
                id: alternate
                objectName: finger.isLeft ? "deckLeftAlternateHint" : "deckRightAlternateHint"
                text: finger.selectedKey?.deckHasAlternates ? finger.selectedKey.smallText : ""
                visible: text.length > 0 && (selector.padPalette?.showHints ?? true)
                anchors.top: parent.top
                anchors.right: parent.right
                anchors.topMargin: 4
                anchors.rightMargin: 7
                color: caption.color
                font.pixelSize: Math.round(finger.labelHeight * 0.38 * (selector.padPalette?.hintSize ?? 100) / 100)
                font.weight: Font.DemiBold
                textFormat: Text.PlainText
            }
        }
    }

    component KeyMarker: Rectangle {
        required property color accent
        required property bool confirmed
        visible: parent !== null
        enabled: false
        anchors.fill: parent
        radius: Math.min(height / 2, width / 2, selector.padPalette?.radius ?? 6)
        color: Qt.rgba(accent.r, accent.g, accent.b, confirmed ? 0.20 : 0.10)
        border.width: confirmed ? 3 : 2
        border.color: accent
        // An opposing hairline keeps the rim visible on matching key colours.
        Rectangle {
            anchors.fill: parent
            anchors.margins: -1
            radius: parent.radius + 1
            color: "transparent"
            border.width: 1
            border.color: selector.contrastInk(parent.accent)
            opacity: 0.40
        }
    }

    property Rectangle leftMarker: KeyMarker {
        parent: selector.leftKey
        anchors.margins: 2
        z: 50
        accent: selector.leftAccent
        confirmed: leftFeedback.confirmed
    }
    property Rectangle rightMarker: KeyMarker {
        parent: selector.rightKey
        anchors.margins: selector.leftKey === parent ? 5 : 2
        z: 51
        accent: selector.rightAccent
        confirmed: rightFeedback.confirmed
    }
}
