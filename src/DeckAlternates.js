.pragma library

// The digit row follows Shift+1…0 on a Russian or US hardware keyboard.
// Related symbols stay together, with opening and closing brackets opposite.
var englishDigits = ["!", "@", "#№", "$€£₽", "%‰", "^~", "&", "*×÷", "([{<", ")]}>"]
var russianDigits = ["!", "\"«»@", "№#", ";", "%‰", ":", "?&", "*×÷", "([{<", ")]}>"]
var digits = "1234567890"
var englishTop = "qwertyuiop"
var russianTop = "йцукенгшщз"

// Keep related letters under their base letter. Prefer a few useful families
// of punctuation over an unrelated secondary symbol on every letter.
var preferred = {
    ".": "?!…:;",
    "е": "ё", "ь": "ъ", "р": "₽$€£",
    "ж": ":;", "э": "'\"’", "б": "«“‘", "ю": "»”’",
    "м": "—–-_", "и": "/\\|", "х": "×*+=",
    "a": "á", "c": "ç", "d": "ď", "e": "éè", "g": "ğ", "i": "í",
    "n": "ñ", "o": "ö", "s": "ß", "u": "ü", "z": "ž",
    "k": "“‘«", "l": "”’»'\"", "m": "—–-_", "v": "/\\|", "x": "×*+="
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
    const result = [text]
    // Qt removes the base letter and uses its index as the default selection.
    // Keep ё first in either layout since it has no separate key.
    if (text === "е")
        result.push("ё")
    if (digit && !showNumberRow)
        result.push(...digitKeys(digit, russianIndex >= 0))
    for (const collection of [preferred[text] || "", original || []]) {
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
