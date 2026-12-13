"""Regenerating a keyboard layout must use the model from the current installation."""
import contextlib
import gzip
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

if __package__:
    from . import reference_index as reference
else:
    import reference_index as reference


class PredictionCacheTests(unittest.TestCase):
    def test_worker_recovers_from_transient_read_failure_and_uses_one_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            keyboard = reference.load_keyboard(directory)
            for name in ("DeckPrediction.js", "DeckGrammar.js", "DeckWorker.js"):
                (root / name).write_bytes(keyboard.DELEGATE.with_name(name).read_bytes())
            keyboard.DELEGATE = root / "DeckSelector.qml"
            words = root / "words"
            words.mkdir()
            source = words / "en.txt.gz"
            source.write_bytes(gzip.compress(b"quartz\n"))
            (words / "en-next.json.gz").write_bytes(gzip.compress(b'{"format":1}'))
            original = Path.read_bytes
            reads = []

            def temporary_failure(path):
                if path == source:
                    reads.append(path)
                    if len(reads) != 2:
                        raise OSError("temporarily unavailable")
                return original(path)

            with patch.object(Path, "read_bytes", temporary_failure), contextlib.redirect_stderr(io.StringIO()):
                keyboard.write_worker(root, "en", False)
                self.assertNotIn("quartz", (root / "DeckData.mjs").read_text())
                keyboard.write_worker(root, "en", False)
            self.assertEqual(len(reads), 2)
            for index in ("DeckData.mjs", "DeckQuick.js"):
                self.assertIn("quartz", (root / index).read_text())
            with patch.object(keyboard, "dictionary_text", side_effect=AssertionError("cache missed")):
                keyboard.write_worker(root, "en", False)

    def test_word_list_failure_keeps_keys_usable_and_recovers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            keyboard = reference.load_keyboard(directory)
            source = root / "en.txt.gz"
            index, spelling = root / "DeckWords.js", root / "DeckSpelling.js"
            for payload in (None, b"broken", gzip.compress(b"hello\n")[:-4], gzip.compress(b"\xff")):
                with self.subTest(payload=payload):
                    if payload is not None:
                        source.write_bytes(payload)
                    with contextlib.redirect_stderr(io.StringIO()):
                        reference.write_completions(keyboard, index, source, spelling)
                    self.assertIn("var words = {}", index.read_text())
                    self.assertIn("var spelling = {}", spelling.read_text())
            source.write_bytes(gzip.compress(b"hello\n"))
            reference.write_completions(keyboard, index, source, spelling)
            self.assertIn("hello", index.read_text())
            self.assertIn('"llo":1', spelling.read_text())

    def test_worker_refreshes_both_indexes_with_unchanged_archive_timestamp(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            keyboard = reference.load_keyboard(directory)
            for name in ("DeckPrediction.js", "DeckGrammar.js", "DeckWorker.js"):
                (root / name).write_bytes(keyboard.DELEGATE.with_name(name).read_bytes())
            keyboard.DELEGATE = root / "DeckSelector.qml"
            words = root / "words"
            words.mkdir()
            (words / "en-next.json.gz").write_bytes(gzip.compress(b'{"format":1,"bigram":{},"trigram":{}}'))
            source = words / "en.txt.gz"
            for word, other in (("quartz", "quarts"), ("quarts", "quartz")):
                source.write_bytes(gzip.compress((word + "\n").encode(), mtime=0))
                os.utime(source, ns=(0, 0))
                keyboard.write_worker(root, "en", False)
                for name in ("DeckData.mjs", "DeckQuick.js"):
                    data = (root / name).read_text()
                    self.assertIn(word, data)
                    self.assertNotIn(other, data)

    def test_distinct_models_with_same_archive_timestamp(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            keyboard = reference.load_keyboard(directory)
            dictionary, phrases, morphology = (root / name for name in ("words.gz", "next.gz", "morph.gz"))
            indexes = [root / name for name in ("words.js", "spelling.js", "next.js", "morph.js")]
            for letter in ("a", "b"):
                models = [
                    (dictionary, "de" + letter + "ck"),
                    (phrases, json.dumps({"format": 1, "bigram": {"deck": [letter]}, "trigram": {}})),
                    (morphology, json.dumps({"format": 1, "families": [[letter, "NOUN", []]]})),
                ]
                for path, content in models:
                    path.write_bytes(gzip.compress(content.encode(), mtime=0))
                    os.utime(path, ns=(0, 0))
                reference.write_completions(keyboard, indexes[0], dictionary, indexes[1])
                reference.write_predictions(keyboard, indexes[2], phrases)
                reference.write_morphology(keyboard, indexes[3], morphology)
                self.assertIn("de" + letter + "ck", indexes[0].read_text())
                self.assertIn(letter + "ck", indexes[1].read_text())
                self.assertIn('["' + letter + '"]', indexes[2].read_text())
                payload = indexes[3].read_text().split("JSON.parse(", 1)[1].rstrip().removesuffix(")")
                self.assertEqual(json.loads(json.loads(payload))["families"][0][0], letter)

    def test_corrupt_generated_data_is_rebuilt_from_a_healthy_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            keyboard = reference.load_keyboard(directory)
            dictionary = root / "words.gz"
            dictionary.write_bytes(gzip.compress(b"hello\nhey\n"))
            index, spelling = root / "words.js", root / "spelling.js"
            reference.write_completions(keyboard, index, dictionary, spelling)
            original = index.read_bytes()
            for damaged in (original.split(b"var words")[0], original.replace(b"hello", b"hellx"),
                            b"\xff", spelling.read_bytes()):
                with self.subTest(damaged=damaged[:32]):
                    index.write_bytes(damaged)
                    reference.write_completions(keyboard, index, dictionary, spelling)
                    self.assertEqual(index.read_bytes(), original)

    def test_only_alphabet_and_period_keys_gain_the_alternates_menu(self):
        with tempfile.TemporaryDirectory() as directory:
            keyboard = reference.load_keyboard(directory)
            layout = '''import QtQuick
KeyboardLayout {
    KeyboardRow {
        Key {
            id: referenceKey
            text: "е"
            alternativeKeys: "её"
        }
        Key {
            text: "."
            alternativeKeys: "!.?"
            smallText: "!?"
            smallTextVisible: true
        }
        Key {
            text: ","
            smallText: "⚙"
            smallTextVisible: keyboard.isFunctionPopupListAvailable()
        }
        BackspaceKey {
        }
    }
}'''
            result = keyboard.add_alternate_keys(layout)
            self.assertEqual(result.count("DeckKeyHint {"), 2)
            self.assertEqual(result.count("smallTextVisible: false"), 2)
            self.assertIn('Alternates.keys(text, "её", deckLayout.deckAppearance.palette.showNumberRow)', result)
            self.assertIn('Alternates.keys(text, "!.?", deckLayout.deckAppearance.palette.showNumberRow)', result)
            self.assertIn("id: referenceKey", result)
            self.assertIn("smallTextVisible: keyboard.isFunctionPopupListAvailable()", result)

    def test_paste_stays_next_to_hide_on_each_page_and_preserves_suggestions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            keyboard = reference.load_keyboard(directory)
            keyboard.SYSTEM = root / "system"
            language = keyboard.SYSTEM / "fallback"
            language.mkdir(parents=True)
            page = "KeyboardLayout {\n    KeyboardRow {\n        HideKeyboardKey {}\n    }\n}\n"
            (language / "main.qml").write_text(page)
            (language / "digitless.qml").write_text("KeyboardLayout {\n    KeyboardRow {}\n}\n")
            (language / "symbols.qml").write_text("".join(
                "Component {\n" + page + "}\n" for _ in range(2)))
            for gaming in (False, True):
                with self.subTest(gaming=gaming):
                    keyboard.layout_root = root / ("game" if gaming else "desktop")
                    with patch.object(keyboard, "trackpad_scale", return_value=1):
                        keyboard.generate_layouts(gaming=gaming)
                    output = keyboard.layout_root / language.name
                    for component in ("DeckPasteKey.qml", "DeckSuggestions.qml", "DeckQuick.js",
                                      "DeckData.mjs", "DeckWorker.mjs"):
                        self.assertTrue((output / component).is_file(), component)
                    for name, pages in (("main.qml", 1), ("digitless.qml", 1), ("symbols.qml", 2)):
                        body = (output / name).read_text()
                        self.assertEqual(body.count("DeckPasteKey {"), pages)
                        self.assertEqual(body.count("HideKeyboardKey {"), pages)
                        self.assertRegex(body, r"DeckPasteKey \{[^}]*\}\s+HideKeyboardKey \{")
                        self.assertEqual(body.count("DeckNumberRow {"), int(name == "main.qml"))
                    suggestions = "DeckGameWordRow" if gaming else "DeckWordRow"
                    main = (output / "main.qml").read_text()
                    self.assertLess(main.index(suggestions + " {"), main.index("DeckNumberRow {"))
                    self.assertLess(main.index("DeckNumberRow {"), main.index("KeyboardRow {"))

    def test_morphology_cache_and_language_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            keyboard = reference.load_keyboard(directory)
            source, index = root / "ru-morph.json.gz", root / "DeckMorphData.js"
            def build(families, stamp):
                source.write_bytes(gzip.compress(json.dumps({"format": 1, "families": families}).encode()))
                os.utime(source, ns=(stamp, stamp))
                reference.write_morphology(keyboard, index, source)
                payload = index.read_text().split("JSON.parse(", 1)[1].rstrip().removesuffix(")")
                return json.loads(json.loads(payload))

            forms = [["графа", "NOUN", [["графы", 2, 2, 1], ["графы", 1, 0, 2]]],
                     ["граф", "NOUN", [["графы", 1, 0, 2]]]]
            self.assertEqual(build(forms, 2_000_000_000)["byWord"]["графы"], [0, 1])
            with patch.object(gzip, "open", side_effect=AssertionError("cache missed")):
                reference.write_morphology(keyboard, index, source)
            self.assertEqual(build(forms[:1], 1_000_000_000)["byWord"]["графы"], [0])
            source.write_bytes(b"broken")
            with contextlib.redirect_stderr(io.StringIO()):
                reference.write_morphology(keyboard, index, source)
            self.assertIn("var model = null", index.read_text())
            source.unlink()
            reference.write_morphology(keyboard, index, None)  # English and fallback layouts
            self.assertIn("var model = null", index.read_text())

    def test_replacing_dictionary_with_older_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            keyboard = reference.load_keyboard(directory)
            source, index = root / "ru.txt.gz", root / "DeckWords.js"
            for stamp, words in [(2_000_000_000, ["слово"]), (1_000_000_000, ["слово", "сленг"])]:
                source.write_bytes(gzip.compress(("\n".join(words) + "\n").encode()))
                os.utime(source, ns=(stamp, stamp))
                reference.write_completions(keyboard, index, source)
                self.assertEqual(json.loads(index.read_text().split(" = ", 1)[1]), {"с": words, "сл": words})
            with patch.object(gzip, "open", side_effect=AssertionError("cache was not reused")):
                reference.write_completions(keyboard, index, source)

    def test_legacy_index_replaced_despite_unchanged_dictionary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            keyboard = reference.load_keyboard(directory)
            dictionary, index = root / "en.txt.gz", root / "DeckWords.js"
            dictionary.write_bytes(gzip.compress(b"him\nhere\nhello\nhow\nhave\n"))
            index.write_text('.pragma library\nvar words = {"he":["here","hello"]}\n')
            stamp = dictionary.stat().st_mtime_ns
            os.utime(index, ns=(stamp, stamp))
            reference.write_completions(keyboard, index, dictionary)
            words = json.loads(index.read_text().split(" = ", 1)[1])
            self.assertEqual(words["h"][:3], ["hello", "how", "have"])
            self.assertEqual(words["he"], ["here", "hello"])
            self.assertEqual(len(words["h"]), len(set(words["h"])))

    def test_add_spelling_index_to_previous_install_then_roll_back(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            keyboard = reference.load_keyboard(directory)
            source, index, spelling = root / "ru.txt.gz", root / "DeckWords.js", root / "DeckSpelling.js"
            source.write_bytes(gzip.compress("дом\nда\nдомик\nслово\n".encode()))
            os.utime(source, ns=(2_000_000_000, 2_000_000_000))
            reference.write_completions(keyboard, index, source)
            # The old prefix cache is already up to date. The new spelling cache must be built.
            reference.write_completions(keyboard, index, source, spelling)
            self.assertEqual(json.loads(spelling.read_text().split(" = ", 1)[1]),
                             {"до": {"м": 1, "мик": 3}, "да": {"": 2}, "сл": {"ово": 4}})
            with patch.object(gzip, "open", side_effect=AssertionError("reopened dictionary")):
                reference.write_completions(keyboard, index, source, spelling)

            source.write_bytes(gzip.compress("домик\nдом\n".encode()))
            os.utime(source, ns=(1_000_000_000, 1_000_000_000))
            reference.write_completions(keyboard, index, source, spelling)
            self.assertEqual(json.loads(spelling.read_text().split(" = ", 1)[1]),
                             {"до": {"мик": 1, "м": 2}})
            self.assertEqual(json.loads(index.read_text().split(" = ", 1)[1]), {"д": ["домик", "дом"], "до": ["домик", "дом"]})

    def test_replacement_and_missing_model(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            keyboard = reference.load_keyboard(directory)
            model, index = root / "ru-next.json.gz", root / "DeckNext.js"

            def generate(word, stamp, suffix=None):
                data = {"format": 1, "bigram": {"доброе": [word]}, "trigram": {}}
                if suffix is not None:
                    data["suffix"] = suffix
                model.write_bytes(gzip.compress(json.dumps(data, ensure_ascii=False).encode()))
                os.utime(model, ns=(stamp, stamp))
                reference.write_predictions(keyboard, index, model)

            # Old installations can have a valid timestamp and no suffix export.
            index.write_text(".pragma library\nvar bigram = {}\nvar trigram = {}\n")
            os.utime(index, ns=(2_000_000_000, 2_000_000_000))
            generate("утро", 2_000_000_000)
            self.assertIn('"доброе":["утро"]', index.read_text())
            self.assertIn("var suffix = {}", index.read_text())
            generate("дело", 1_000_000_000, suffix={"ого": ["дня"]})
            self.assertIn('var suffix = {"ого":["дня"]}', index.read_text())
            self.assertIn('"доброе":["дело"]', index.read_text())
            self.assertNotIn("утро", index.read_text())
            with patch.object(gzip, "open", side_effect=AssertionError("cache was not reused")):
                reference.write_predictions(keyboard, index, model)
            model.unlink()
            with contextlib.redirect_stderr(io.StringIO()):
                reference.write_predictions(keyboard, index, model)
            self.assertIn("var bigram = {}", index.read_text())
            self.assertIn("var trigram = {}", index.read_text())
            self.assertIn("var suffix = {}", index.read_text())
