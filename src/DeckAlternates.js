.pragma library

// The digit row follows Shift+1…0 on a Russian or US hardware keyboard.
// Related symbols stay together, with opening and closing brackets opposite.
var englishDigits = ["!", "@", "#№", "$€£₽", "%", "^~", "&", "*×÷", "([{<", ")]}>"]
var russianDigits = ["!", "\"«»@", "№#", ";", "%", ":", "?&", "*×÷", "([{<", ")]}>"]
var digits = "1234567890"
var englishTop = "qwertyuiop"
var russianTop = "йцукенгшщз"

// First character = printed hint and stationary hold. Keep the same groups
// in both languages, with a slot for ё and ъ on the Russian keyboard.
// Do not append Plasma's native accent lists to these curated menus.
var preferred = {
    ".": ",?!…:;",
    "й": "[({", "ц": "])}", "у": "{[(", "к": "}])", "е": "ё", "н": "<", "г": ">",
    "ш": "/\\", "щ": "\\/", "з": "|~`", "х": "=+",
    "ф": "@", "ы": "#№", "в": "₽$€£", "а": "_-", "п": "&%", "р": "-–—",
    "о": "+=", "л": "([{", "д": ")]}", "ж": ";:", "э": "—–-",
    "я": "*×•", "ч": "\"«»", "с": "'`’", "м": ":;", "и": "!?", "т": "?!",
    "ь": "ъ", "б": "«“", "ю": "»”",

    "q": "[({", "w": "])}", "e": "{[(", "r": "}])", "t": "<", "y": ">",
    "u": "/\\", "i": "\\/", "o": "|~`", "p": "=+",
    "a": "@", "s": "#№", "d": "$€₽£", "f": "_-", "g": "&%", "h": "-–—",
    "j": "+=", "k": "([{", "l": ")]}",
    "z": "*×•", "x": "\"«»", "c": "'`’", "v": ":;", "b": ";:", "n": "!?", "m": "?!"
}

function digitKeys(digit, russian) {
    const index = digits.indexOf(digit)
    if (digit.length !== 1 || index < 0)
        return []
    return [digit, ...Array.from((russian ? russianDigits : englishDigits)[index])]
}

function keys(text, original, showNumberRow) {
    if (text.length !== 1)
        return original || []
    const russianIndex = russianTop.indexOf(text)
    const column = russianIndex >= 0 ? russianIndex : englishTop.indexOf(text)
    const digit = column >= 0 ? digits[column] : ""
    // Qt removes the base letter and uses its index as the default selection.
    const result = new Set([text])
    if (text === "е")
        result.add("ё")
    if (digit && !showNumberRow) {
        for (const symbol of digitKeys(digit, russianIndex >= 0))
            result.add(symbol)
    }
    for (const symbol of preferred[text] || original || []) {
        if (symbol)
            result.add(symbol)
    }
    return result.size > 1 ? Array.from(result) : []
}

function hint(text, alternatives, uppercase) {
    for (const symbol of alternatives) {
        if (symbol !== text)
            return uppercase ? symbol.toUpperCase() : symbol
    }
    return ""
}
