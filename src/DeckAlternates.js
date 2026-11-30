.pragma library

// The digit row follows Shift+1…0 on a Russian or US hardware keyboard.
// Related symbols stay together, with opening and closing brackets opposite.
var englishDigits = ["!", "@", "#№", "$€£₽", "%‰", "^~", "&", "*×÷", "([{<", ")]}>"]
var russianDigits = ["!", "\"«»@", "№#", ";", "%‰", ":", "?&", "*×÷", "([{<", ")]}>"]
var digits = "1234567890"
var englishTop = "qwertyuiop"
var russianTop = "йцукенгшщз"

// Each letter has a stationary hold choice. Adjacent keys carry matching
// brackets, comparisons and quotation marks for typing with two thumbs.
var preferred = {
    ".": ",?!…:;",
    "й": "`~", "ц": "@", "у": "#№", "к": "$€£¥", "е": "ё",
    "н": "^↑↓", "г": "_-", "ш": "[{(", "щ": "]})", "з": "=≠≈", "х": "×*+=",
    "ф": "&§", "ы": "%‰", "в": "\\|", "а": "*×", "п": "+±", "р": "₽$€£",
    "о": "°", "л": "<≤←", "д": ">≥→", "ж": ":;", "э": "'\"’",
    "я": "!¡", "ч": "?¿", "с": "©®", "м": "—–-_", "и": "/\\|",
    "т": "•·✓™", "ь": "ъ", "б": "«“‘", "ю": "»”’",

    "q": "`~", "w": "@&", "e": "éè", "u": "ü", "i": "í", "o": "ö", "p": "%‰¶",
    "a": "á", "s": "ß", "d": "ď", "f": "#№§", "g": "ğ",
    "h": "[{<≤←", "j": "]}>≥→", "k": "“‘«", "l": "”’»'\"",
    "z": "ž", "x": "×*+=", "c": "ç", "v": "/\\|", "b": "•·✓", "n": "ñ", "m": "—–-_"
}

// Keep the installed layout's diacritics first (including those on r, t and
// y). These marks are also available when Qt supplies no native variants.
var extra = { "r": "®", "t": "™", "y": "¥", "c": "©", "d": "°", "x": "±≠≈" }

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
    const result = [text]
    // Qt removes the base letter and uses its index as the default selection.
    // Keep ё first in either layout since it has no separate key.
    if (text === "е")
        result.push("ё")
    if (digit && !showNumberRow)
        result.push(...digitKeys(digit, russianIndex >= 0))
    for (const collection of [preferred[text] || "", original || [], extra[text] || ""]) {
        for (const symbol of collection) {
            if (symbol && symbol !== digit && !result.includes(symbol))
                result.push(symbol)
        }
    }
    return result.length > 1 ? result : []
}

function hint(text, alternatives, uppercase) {
    for (const symbol of alternatives) {
        if (symbol !== text)
            return uppercase ? symbol.toUpperCase() : symbol
    }
    return ""
}
