"""Synchronous reference indexes for the original Qt prediction and cache cases.

Production keyboards load their dictionaries in DeckWorker.mjs. Keep the
reference model independent of that worker, but share the storage primitives.
"""
import gzip
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import sys
import zlib
from unittest.mock import patch


WORDS_HEADER = ".pragma library\n// Completion index with one-letter buckets\n"
SPELLING_HEADER = ".pragma library\n// Spelling index with word ranks\n"
NEXT_HEADER = ".pragma library\n// Next-word index with suffix contexts\n"


def load_keyboard(directory):
    source = Path(__file__).resolve().parents[1] / "src" / "keyboard.py"
    spec = importlib.util.spec_from_file_location("decktil_layout", source)
    keyboard = importlib.util.module_from_spec(spec)
    with patch.dict(os.environ, XDG_RUNTIME_DIR=directory):
        spec.loader.exec_module(keyboard)
    return keyboard


def cache_header(header, compressed):
    # Published archives normalize every file timestamp. Identify the bytes
    # used to build the index even when upgrading or restoring such archives.
    return header + "// Source SHA-256: " + hashlib.sha256(compressed).hexdigest() + "\n"


def write_predictions(keyboard, index, model):
    try:
        compressed = model.read_bytes()
        header = cache_header(NEXT_HEADER, compressed)
        if keyboard.current_index(index, header):
            return
        with gzip.open(io.BytesIO(compressed), "rt", encoding="utf-8") as stream:
            data = json.load(stream)
        if not isinstance(data, dict) or data.get("format") != 1:
            raise ValueError("unsupported prediction model")
        source = []
        for key in ("bigram", "trigram", "suffix"):
            table = data.get(key, {} if key == "suffix" else None)
            if not isinstance(table, dict):
                raise ValueError(f"missing {key} predictions")
            source.append("var " + key + " = " + json.dumps(table, ensure_ascii=False, separators=(",", ":")))
    except (OSError, EOFError, ValueError, zlib.error) as error:
        print(f"Next-word suggestions unavailable for {model.name}: {error}", file=sys.stderr)
        keyboard.write_layout(index, NEXT_HEADER + "var bigram = {}\nvar trigram = {}\nvar suffix = {}\n")
        return
    keyboard.write_index(index, header, "\n".join(source) + "\n")


def write_completions(keyboard, index, dictionary, spelling_index=None):
    try:
        compressed = dictionary.read_bytes()
        header = cache_header(WORDS_HEADER, compressed)
        spelling_header = cache_header(SPELLING_HEADER, compressed)
        if keyboard.current_index(index, header) and (spelling_index is None or keyboard.current_index(spelling_index, spelling_header)):
            return
        buckets = {}
        initial = {}
        spelling = {}
        with gzip.open(io.BytesIO(compressed), "rt", encoding="utf-8") as words:
            for rank, line in enumerate(words, 1):
                word = line.strip()
                if not word:
                    continue
                buckets.setdefault(word[:2], []).append(word)
                # A short frequency list supplies both literal suggestions and the
                # Russian inflection engine. Avoid subtitle fragments beginning with
                # a soft/hard sign or ы. Attested ы headwords are picked below.
                if len(word) > 1 and word[0] not in "ьъы":
                    first = initial.setdefault(word[0], [])
                    if len(first) < 64:
                        first.append(word)
                if spelling_index is not None:
                    spelling.setdefault(word[:2], {})[word[2:]] = rank
    except (OSError, EOFError, UnicodeError, zlib.error) as error:
        print(f"Word completions unavailable for {dictionary.name}: {error}", file=sys.stderr)
        keyboard.write_layout(index, WORDS_HEADER + "var words = {}\n")
        if spelling_index is not None:
            keyboard.write_layout(spelling_index, SPELLING_HEADER + "var spelling = {}\n")
        return
    for word in reversed(keyboard.FIRST_LETTER_PICKS):
        if word in buckets.get(word[:2], ()):
            first = initial.setdefault(word[0], [])
            if word in first:
                first.remove(word)
            first.insert(0, word)
            del first[64:]
    buckets.update(initial)
    keyboard.write_index(index, header, "var words = " +
                 json.dumps(buckets, ensure_ascii=False, separators=(",", ":")) + "\n")
    if spelling_index is not None:
        keyboard.write_index(spelling_index, spelling_header, "var spelling = " +
                     json.dumps(spelling, ensure_ascii=False, separators=(",", ":")) + "\n")


def write_morphology(keyboard, index, dictionary):
    empty = ".pragma library\nvar model = null\n"
    if dictionary is None:
        keyboard.write_layout(index, empty)
        return
    try:
        compressed = dictionary.read_bytes()
        header = cache_header(".pragma library\n", compressed)
        if keyboard.current_index(index, header):
            return
        with gzip.open(io.BytesIO(compressed), "rt", encoding="utf-8") as stream:
            data = json.load(stream)
        if not isinstance(data, dict) or data.get("format") != 1 or not isinstance(data.get("families"), list):
            raise ValueError("unsupported Russian morphology format")
        families = data["families"]
        by_word = {}
        for family_id, (lemma, _, forms) in enumerate(families):
            # One spelling can have several readings in the same family.
            surfaces = {form[0] for form in forms}
            surfaces.add(lemma)
            for word in sorted(surfaces):
                by_word.setdefault(word, []).append(family_id)
        companions = data.get("companions", {})
        if not isinstance(companions, dict):
            raise ValueError("invalid Russian adjective and noun combinations")
        payload = json.dumps({"families": families, "byWord": by_word, "companions": companions},
                             ensure_ascii=False, separators=(",", ":"))
    except (OSError, EOFError, TypeError, IndexError, ValueError, zlib.error) as error:
        print(f"Russian inflection suggestions unavailable: {error}", file=sys.stderr)
        keyboard.write_layout(index, empty)
        return
    keyboard.write_index(index, header, "var model = JSON.parse(" + json.dumps(payload, ensure_ascii=False) + ")\n")
