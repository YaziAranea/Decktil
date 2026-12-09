// Loaded by the desktop input bridge for the lifetime of its Desktop Mode session.
function watch(window) {
    if (String(window.resourceClass).toLowerCase() !== "steam" ||
        String(window.resourceName).toLowerCase() !== "steamwebhelper")
        return;
    function suppressKeyboard() {
        if (window.caption !== "Steam Input On-screen Keyboard" &&
            window.caption !== "Экранная клавиатура системы ввода Steam")
            return;
        // Steam may map its own keyboard before the bridge receives the
        // controller focus change that unloads this script in Big Picture.
        const foreground = workspace.activeWindow;
        const owner = window.transientFor;
        if ([foreground, owner].some(w => w && w.fullScreen &&
                String(w.resourceClass).toLowerCase() === "steam"))
            return;
        // Steam maps this utility above the editor. Hide it in the compositor
        // before the first paint, even if Steam is still processing the close.
        window.opacity = 0;
        window.keepAbove = false;
        window.keepBelow = true;
        window.skipsCloseAnimation = true;
        // Let Steam handle steam://close/keyboard and restore its input context.
    }
    window.captionChanged.connect(suppressKeyboard);
    suppressKeyboard();
}

workspace.windowAdded.connect(watch);
workspace.windowList().forEach(watch);

// Only Codex/ChatGPT gets a smaller panel on short displays. KWin's normal
// input-panel logic continues to place and restore the native app window.
const codexSizing = new QTimer();
codexSizing.interval = 250;
let lastCodexLimit = null;

function codexApp(w) {
    return w && ["chatgpt", "codex", "com.openai.chatgpt"].includes(String(w.resourceClass).toLowerCase());
}

function publishCodexLimit() {
    const w = workspace.activeWindow;
    if (!codexApp(w))
        return;
    let limit = 0;
    const panel = workspace.windowList().find(other => other.inputMethod && !other.hidden && other.height > 0);
    if (w.output && (!panel || panel.output === w.output) &&
            w.normalWindow && !w.fullScreen && !w.transientFor && !w.minimized) {
        const area = workspace.clientArea(KWin.MaximizeArea, w);
        const screen = w.output.geometry;
        const minimum = Number(w.minSize.height);
        // Use compositor logical coordinates; account for a top panel and
        // the minimum height enforced by the Codex client.
        if (minimum > 0)
            limit = Math.floor(screen.y + screen.height - area.y - minimum);
    }
    if (limit !== lastCodexLimit) {
        lastCodexLimit = limit;
        callDBus("local.deck.PlasmaKeyboard", "/Pads", "local.deck.PlasmaKeyboard", "SetCodexPanelLimit",
                 String(w.internalId), Math.max(0, limit));
    }
}

// The empty-field check needs only the focused window's identity. Codex
// represents an empty composer as a single trailing paragraph marker.
function focusWindow(w) {
    const codex = !!codexApp(w);
    callDBus("local.deck.PlasmaKeyboard", "/Pads", "local.deck.PlasmaKeyboard", "FocusWindow",
             w ? String(w.internalId) : "", w ? Number(w.pid) : 0, codex);
    lastCodexLimit = null;
    if (codex) {
        publishCodexLimit();
        codexSizing.start();
    } else {
        codexSizing.stop();
    }
}
codexSizing.timeout.connect(publishCodexLimit);
workspace.windowActivated.connect(focusWindow);
focusWindow(workspace.activeWindow);
