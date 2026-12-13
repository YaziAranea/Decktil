import QtQml
import "../src/DeckPrediction.js" as Prediction
import "../src/DeckLearning.js" as Learning

QtObject {
    function same(actual, expected, description) {
        if (JSON.stringify(actual) !== JSON.stringify(expected))
            throw new Error(description + ": " + JSON.stringify(actual))
    }

    function run() {
        const en = {
            words: { h: ["hello", "how", "have"], t: ["the", "to", "that"],
                     he: ["help", "hello", "healthy"], th: ["the", "thing", "think"] },
            bigram: { hello: ["there", "how", "i"], how: ["have", "are", "is"],
                      "don't": ["know", "think"], "ok": ["i'm", "i"] },
            trigram: { "hello how": ["are", "have"], "i don't": ["think", "know"] }
        }
        const ru = {
            words: { "п": ["привет", "пока", "почему"], "д": ["да", "давай", "для"],
                     "пр": ["привет", "право"] },
            bigram: { "привет": ["как", "ты", "что"], "как": ["он", "ты", "дела"] },
            trigram: { "привет как": ["дела", "ты"] }
        }
        function choices(input, lang) {
            const pos = input.indexOf("|")
            const ctx = Prediction.context(input.replace("|", ""), pos, lang)
            const data = lang === "ru_RU" ? ru : en
            return Prediction.suggestions(ctx, data.words, data.bigram, data.trigram)
        }
        function apply(input, lang, word) {
            const pos = input.indexOf("|")
            const text = input.replace("|", "")
            const ctx = Prediction.context(text, pos, lang)
            const inserted = Prediction.insertion(ctx, word, Prediction.canAppendSpace(text, pos))
            return text.slice(0, pos) + inserted + "|" + text.slice(pos)
        }
        function train(seed, events, locale) {
            let text = seed
            const state = Learning.start(text, text.length)
            for (const edit of events) {
                const erase = edit === "<"
                const inserted = Array.isArray(edit) ? edit[0] : (erase ? "" : edit)
                Learning.queue(state, inserted, Array.isArray(edit) ? edit[1] : "", erase)
                text = erase ? text.slice(0, -1) : text + inserted
            }
            return Learning.confirm(state, text, text.length, locale || "en_US")
        }
        try {
            const library = Prediction.context("Library", 7, "en_US")
            const vocabulary = { li: ["library"] }
            const phrases = { library: ["card", "books"] }
            function pickList(ctx, atEnd) {
                return Prediction.choices(ctx, vocabulary, phrases, {}, [], null, null, {}, atEnd)
            }
            same(pickList(library, true), {words: ["card", "books"], continuation: true},
                 "known whole word offers a continuation before Space")
            same(Prediction.choiceEdit(library, "card", true, true),
                 {text: " card ", replaceFrom: 0, replaceLength: 0}, "keep the completed word")
            same(Prediction.choiceEdit(library, "card", false, true), null, "cancel after cursor move")
            same(pickList(library, false).words, [], "no continuation in the middle of a sentence")
            same(pickList(Prediction.context("lib", 3, "en_US"), true),
                 {words: ["library"], continuation: false}, "a prefix still completes first")
            same(pickList(Prediction.context("libraryz", 8, "en_US"), true).words, [], "unknown word")
            same(pickList(Prediction.context("x.library", 9, "en_US"), true).words, [], "domain")
            same(pickList(null, true).words, [], "blocked field")
            const russian = Prediction.context("мой словарь", 11, "ru_RU")
            same(Prediction.choices(russian, {"сл": ["словарь"]}, {}, {"мой словарь": ["работает"]},
                                    [], null, null, {}, true),
                 {words: ["работает"], continuation: true}, "Russian trigram before Space")
            same(train("", Array.from("library").concat([[" card ", "card"]])),
                 [{word: "library", previous: []}, {word: "card", previous: ["library"]}],
                 "learn the typed word and the continuation once")
            same(train("library", [[" card ", "card"]]), [{word: "card", previous: []}],
                 "do not learn editor text that preceded a continuation")
            same(train("pasted word", [" "]), [], "a separator never learns clipboard or existing text")
            same(train("pre", Array.from("fix ")), [], "ignore partial words started outside Decktil")
            same(train("", Array.from("visit.tld someone@example.org ")), [], "exclude URLs and addresses")
            same(train("", Array.from("chat <<<<<")), [],
                 "never learn a word deleted before the first acknowledgement")
            same(train("", Array.from("hi word <<<<<longer ")), [
                {word: "hi", previous: []}, {word: "longer", previous: ["hi"]}
            ], "a rewritten word preserves the previous confirmed word")
            same(train("", Array.from("мой код,<<<<дом "), "ru_RU"), [
                {word: "мой", previous: []}, {word: "дом", previous: ["мой"]}
            ], "erased punctuation does not commit a deleted Russian word")
            same(train("", Array.from("nice loott< ")), [
                {word: "nice", previous: []}, {word: "loot", previous: ["nice"]}
            ], "coalesced native events, backspace correction and phrase")
            same(train("", ["м", "о", ["гу ", "могу"], "я", " "], "ru_RU"), [
                {word: "могу", previous: []}, {word: "я", previous: ["могу"]}
            ], "explicit completion learned once with automatic separator")
            same(train("", Array.from("go now. yes ")), [
                {word: "go", previous: []}, {word: "now", previous: ["go"]},
                {word: "yes", previous: []}
            ], "sentence ending resets expression context")
            same(train("", Array.from("«микроплагин»"), "ru_RU"), [
                {word: "микроплагин", previous: []}
            ], "closing punctuation confirms a manually typed word immediately")
            same(train("", Array.from("store,plugin!again?")), [
                {word: "store", previous: []}, {word: "plugin", previous: ["store"]},
                {word: "again", previous: []}
            ], "punctuation finalizes once and resets context at sentence boundaries")
            same(train("", Array.from("a.b https://some.org?x=test,private ")), [],
                 "URL and attached fragments never become training samples")
            same(train("", Array.from("dashboard.")), [], "a trailing dot can still form an address")
            const ending = Learning.start("", 0)
            for (const ch of "dekk")
                Learning.queue(ending, ch, "", false)
            same(Learning.finish(ending, "dekk", 4, "en_US"), [], "Enter skips unacknowledged events")
            same(Learning.confirm(ending, "dekk", 4, "en_US"), [], "manual final word acknowledged")
            same(Learning.finish(ending, "dekkard", 4, "en_US"), [], "Enter before an existing suffix")
            same(Learning.finish(ending, "dekk.net", 4, "en_US"), [], "Enter inside an existing address")
            same(Learning.finish(ending, "edit", 4, "en_US"), [], "Enter skips replaced text")
            same(Learning.finish(ending, "dekk\n", 4, "en_US"), [{word:"dekk", previous:[]}],
                 "Enter finalizes the last word beside a rich-text trailing break")
            same(Learning.finish(ending, "dekk\n", 4, "en_US"), [], "Enter cannot count the same word twice")
            const mismatch = Learning.start("", 0)
            Learning.queue(mismatch, "x", "", false)
            same(Learning.confirm(mismatch, "y", 1, "en_US"), null, "editor rejected key")
            same(Learning.confirm(mismatch, "x", 1, "en_US"), [], "editor acknowledged key")
            Learning.queue(mismatch, " ", "", false)
            same(Learning.confirm(mismatch, "z ", 2, "en_US"), null, "edited word must still match")
            same(Prediction.suggestions(Prediction.context("HE",2,"en_US"), en.words, {}, {},
                                        ["herring", "hello"]), ["HERRING", "HELLO", "HELP"],
                 "personal completions promoted, capitalized and deduplicated")
            same(choices("привет |", "ru_RU"), ["как", "ты", "что"], "Russian next word")
            same(choices("hello how |", "en_US"), ["are", "have"], "complete phrase outranks isolated word")
            same(choices("hello how i|", "en_US"), ["is"], "less specific context after first letter")
            same(choices("П|", "ru_RU"), ["Привет", "Пока", "Почему"], "first Russian letter")
            same(choices("H|", "en_US"), ["Hello", "How", "Have"], "first English letter")
            same(choices("привет как д|", "ru_RU"), ["дела", "да", "давай"], "one-letter phrase before dictionary")
            same(choices("hello t|", "en_US"), ["there", "the", "to"], "second English word, one letter")
            same(Prediction.suggestions(Prediction.context("h", 1, "en_US"), en.words, {}, {},
                                        ["herring", "hello"]), ["herring", "hello", "how"],
                 "personal completions are promoted from the first letter")
            same(choices("hello th|", "en_US"), ["there", "the", "thing"], "context before frequency")
            same(choices("X he| right", "en_US"), ["help", "hello", "healthy"], "dictionary fallback")
            same(choices("HE|", "en_US"), ["HELP", "HELLO", "HEALTHY"], "preserve caps")
            same(choices("ok |", "en_US"), ["I'm", "I"], "English pronoun")
            same(choices("I don’t |", "en_US"), ["think", "know"], "typographic apostrophe")
            same(choices("zeppelin |", "en_US"), ["and", "in", "for"], "unknown word still offers continuations")
            same(choices("термобокс |", "ru_RU"), ["и", "в", "на"], "unknown Russian continuation")
            same(choices("Сегодня. |", "ru_RU"), ["Я", "Это", "Мы"], "start a new sentence")
            same(choices("Ready?!» |", "en_US"), ["I", "The", "We"], "quoted sentence ending")
            same(choices("example.com. |", "en_US"), [], "do not reuse a URL as sentence context")
            same(choices("someone@example.org |", "en_US"), [], "no fallback for an address")
            const backoff = { "ed": ["the", "it"], "pped": ["with", "i"] }
            const rare = Prediction.context("unzipped ", 9, "en_US")
            same(Prediction.suggestions(rare, {}, {}, {}, [], null, null, backoff),
                 ["with", "I"], "prefer the more specific ending on an unseen word")
            same(Prediction.suggestions(rare, {}, {unzipped:["files"]}, {}, [], null, null, backoff),
                 ["files"], "observed phrase before endings")
            for (const example of [["веб-", "веб-хук", "ru_RU"], ["plug-", "plug-in", "en_US"]]) {
                const [prefix, word, lang] = example
                const words = {}
                words[prefix.slice(0, 2)] = [word]
                same(Prediction.suggestions(Prediction.context(prefix, prefix.length, lang),
                                            words, {}, {}), [word], "compound at a hyphen")
            }
            same(choices("hello, how |", "en_US"), ["are", "have"], "conversational comma")
            same(choices("hello. how |", "en_US"), ["have", "are", "is"], "sentence boundary")
            for (const input of ["|", "абв|", "foo@h|", "example.h|", "he|.example", "h|ello", "foo@he|", "example.he|", "9he|", "_he|", "яhe|",
                                 "he|llo", "he|世", "hell|2", "I don|’t", "hello |word", "hello\n|"])
                same(choices(input, "en_US"), [], "protected position " + input)
            same(apply("H|", "en_US", "Hello"), "Hello |", "complete and append one space")
            same(apply("left h| right", "en_US", "hello"), "left hello| right", "complete one letter in the middle")
            same(apply("П|!", "ru_RU", "Привет"), "Привет|!", "complete beside punctuation")
            same(apply("hello |", "en_US", "how"), "hello how |", "space at document end")
            same(apply("привет |, друг", "ru_RU", "как"), "привет как|, друг", "preserve punctuation")
            same(apply("hello | world", "en_US", "how"), "hello how| world", "preserve adjacent space")
            same(apply("left he| right", "en_US", "hello"), "left hello| right", "preserve surrounding text")
            same(apply("hello |\n", "en_US", "how"), "hello how |\n", "preserve trailing line break")
            same(choices("hello how |\n", "en_US"), ["are", "have"], "rich text chaining")
            same(apply("hello how |\n", "en_US", "are"), "hello how are |\n", "keep one separator")
            same(Prediction.canAppendSpace("я \n\n", 2), true, "Codex trailing paragraph breaks")
            same(Prediction.canAppendSpace("я \nдальше", 2), false, "text beyond a true newline")
            same(apply("hello how |\n\n", "en_US", "are"), "hello how are |\n\n", "keep both line breaks")
            same(apply("hello |\nnext", "en_US", "how"), "hello how|\nnext", "leave internal newline alone")
            same(apply("я |\n\n", "ru_RU", "могу").replace("|", "п|"), "я могу п|\n\n", "manual typing after choice")
            same(Prediction.fieldBlocked(Qt.ImhNoPredictiveText, "", "", 3, 3), false, "normal Plasma hint")
            for (const hint of [Qt.ImhHiddenText, Qt.ImhSensitiveData, Qt.ImhDigitsOnly,
                                 Qt.ImhEmailCharactersOnly, Qt.ImhUrlCharactersOnly])
                same(Prediction.fieldBlocked(hint, "", "", 2, 2), true, "protected hint")
            same(Prediction.fieldBlocked(0, "x", "", 2, 2), true, "selection")
            same(Prediction.fieldBlocked(0, "", "", 3, 2), true, "selection range")
            same(Prediction.fieldBlocked(0, "", "x", 2, 2), true, "preedit")
            const addressHints = Qt.ImhUrlCharactersOnly | Qt.ImhNoPredictiveText | Qt.ImhNoAutoUppercase
            for (const text of ["п", "при", "hello how ", "Steam Deck 2 п"]) {
                const pos = text.length
                same(Prediction.plainSearch(addressHints, "", "", pos, pos, text), true, "address bar search")
                same(Prediction.fieldBlocked(addressHints, "", "", pos, pos), true, "no personal search history")
            }
            for (const text of ["example.org", "a@b", "https://example.org/при", "host/path", "foo?bar", "token=abc"])
                same(Prediction.plainSearch(addressHints, "", "", text.length, text.length, text),
                     false, "address or parameter")
            for (const hint of [Qt.ImhHiddenText, Qt.ImhSensitiveData, Qt.ImhEmailCharactersOnly, Qt.ImhDigitsOnly])
                same(Prediction.plainSearch(addressHints | hint, "", "", 3, 3, "при"), false, "protected search")
            same(Prediction.plainSearch(addressHints, "и", "", 3, 2, "при"), false, "selected search")
            same(Prediction.plainSearch(addressHints, "", "и", 3, 3, "при"), false, "search preedit")
            same(Prediction.plainSearch(addressHints, "", "", 2, 2, "при"), false, "inside search word")
        } catch (error) {
            console.error(error.message)
            Qt.exit(1)
            return
        }
        Qt.exit(0)
    }
    Component.onCompleted: Qt.callLater(run)
}
