// Installed as an ES module in the private layout directory. Only this
// background engine builds the full indices or searches for spelling edits.
import { choices } from "./DeckPrediction.mjs"
import { source, picks, phrases, inflections, spellCheck } from "./DeckData.mjs"

function parse(text) {
    if (!text) return {}
    try {
        const data = JSON.parse(text)
        if (data && data.format === 1)
            return data
    } catch (error) {
        // A missing model does not disable the other dictionaries.
    }
    return {}
}

function indexWords() {
    const words = Object.create(null)
    const initial = Object.create(null)
    const spelling = spellCheck ? Object.create(null) : null
    const lines = source.split("\n")
    for (let i = 0; i < lines.length; ++i) {
        const word = lines[i].trim()
        if (!word) continue
        const bucket = word.slice(0, 2)
        if (!words[bucket]) words[bucket] = []
        words[bucket].push(word)
        const first = word[0]
        if (word.length > 1 && !"ьъы".includes(first)) {
            if (!initial[first]) initial[first] = []
            if (initial[first].length < 64) initial[first].push(word)
        }
        if (spelling) {
            if (!spelling[bucket]) spelling[bucket] = Object.create(null)
            spelling[bucket][word.slice(2)] = i + 1
        }
    }
    Object.assign(words, initial)
    for (let i = picks.length - 1; i >= 0; --i) {
        const word = picks[i]
        const group = words[word.slice(0, 2)]
        if (!group || !group.includes(word)) continue
        const first = word[0]
        const list = words[first] || []
        const previous = list.indexOf(word)
        if (previous >= 0) list.splice(previous, 1)
        list.unshift(word)
        words[first] = list.slice(0, 64)
    }
    return {words, spelling}
}

function indexMorphology() {
    const model = parse(inflections)
    if (!Array.isArray(model.families)) return null
    const byWord = Object.create(null)
    for (let i = 0; i < model.families.length; ++i) {
        const family = model.families[i]
        if (!Array.isArray(family) || !Array.isArray(family[2])) return null
        const add = surface => {
            const ids = byWord[surface] || (byWord[surface] = [])
            if (ids[ids.length - 1] !== i) ids.push(i)
        }
        add(family[0])
        for (const form of family[2]) {
            if (!Array.isArray(form) || typeof form[0] !== "string") return null
            add(form[0])
        }
    }
    model.byWord = byWord
    return model
}

const dictionary = indexWords()
const next = parse(phrases)
const morphology = indexMorphology()
WorkerScript.onMessage = function(message) {
    // Always answer so that one unusable model cannot block later requests.
    try {
        const result = choices(message.context, dictionary.words, next.bigram || {}, next.trigram || {},
                               message.personal, dictionary.spelling, morphology, next.suffix || {}, message.atEnd)
        WorkerScript.sendMessage(result)
    } catch (error) {
        WorkerScript.sendMessage(null)
    }
}
