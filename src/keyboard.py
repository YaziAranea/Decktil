#!/usr/bin/python3
"""Give Plasma's own RU/EN layouts a controller input delegate for this process."""
import os
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import stat
import sys
import tempfile
import zlib

SYSTEM = Path("/usr/share/plasma/keyboard/layouts")
DELEGATE = Path(__file__).resolve().with_name("DeckSelector.qml")
KEYBOARD = "/usr/bin/plasma-keyboard"
layout_root = Path(os.environ["XDG_RUNTIME_DIR"]) / "deck-plasma-keyboard" / "layouts"


def trackpad_scale():
    userdata = Path.home() / ".steam/steam/userdata"
    # Steam may replace account files while the keyboard starts. The scale
    # is optional: a stale or unreadable profile must not disable the layout.
    configs = []
    for config in userdata.glob("*/config/localconfig.vdf"):
        try:
            info = config.stat()
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode):
            configs.append((info.st_mtime_ns, config))
    for _, config in sorted(configs, reverse=True):
        try:
            with config.open(errors="replace") as stream:
                for line in stream:
                    value = re.search(r'"keyboard_trackpad_typing_scale"\s+"([\d.]+)"', line)
                    if value:
                        try:
                            return min(4.0, max(0.1, float(value[1])))
                        except ValueError:
                            continue
        except OSError:
            continue
    return 1.0


def write_layout(path, body):
    encoded = body.encode("utf-8")
    if not path.is_symlink() and path.is_file() and path.read_bytes() == encoded:
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            file.write(encoded)
            file.flush()
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


WORDS_HEADER = ".pragma library\n// Completion index with one-letter buckets\n"
SPELLING_HEADER = ".pragma library\n// Spelling index with word ranks\n"
NEXT_HEADER = ".pragma library\n// Next-word index with suffix contexts\n"
# Only the small first-letter buckets use these everyday conversation choices.
# The full two-letter buckets retain corpus order for longer prefixes and spelling.
FIRST_LETTER_PICKS = (
    "привет пока почему спасибо сейчас сегодня да давай для можно мне могу "
    "буду будет был хорошо хочу хочешь фото файл фильм йогурт йога йод "
    "ёлка ёжик ёмкость щас щётка щенок юг юмор юрист ыкать ыканье "
    "hello how have yes you your please people play do did don't just job join "
    "x-ray xbox xylophone zero zone zoom"
).split()


def cache_header(header, compressed):
    # Published archives normalize every file timestamp. Identify the bytes
    # used to build the index even when upgrading or restoring such archives.
    return header + "// Source SHA-256: " + hashlib.sha256(compressed).hexdigest() + "\n"


def write_index(path, header, body):
    checksum = hashlib.sha256(body.encode("utf-8")).hexdigest()
    write_layout(path, header + "// Index SHA-256: " + checksum + "\n" + body)


def current_index(path, header):
    if path.is_symlink() or not path.is_file():
        return False
    marker = header.encode()
    with path.open("rb") as stream:
        if stream.read(len(marker)) != marker:
            return False
        checksum = stream.readline(96)
        digest = hashlib.sha256(stream.read()).hexdigest().encode("ascii")
        return checksum == b"// Index SHA-256: " + digest + b"\n"


def write_predictions(index, model):
    try:
        compressed = model.read_bytes()
        header = cache_header(NEXT_HEADER, compressed)
        if current_index(index, header):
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
        # The keyboard and its ordinary prefix completions remain usable.
        print(f"Next-word suggestions unavailable for {model.name}: {error}", file=sys.stderr)
        write_layout(index, NEXT_HEADER + "var bigram = {}\nvar trigram = {}\nvar suffix = {}\n")
        return
    write_index(index, header, "\n".join(source) + "\n")


def write_completions(index, dictionary, spelling_index=None):
    try:
        compressed = dictionary.read_bytes()
        header = cache_header(WORDS_HEADER, compressed)
        spelling_header = cache_header(SPELLING_HEADER, compressed)
        if current_index(index, header) and (spelling_index is None or current_index(spelling_index, spelling_header)):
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
        write_layout(index, WORDS_HEADER + "var words = {}\n")
        if spelling_index is not None:
            write_layout(spelling_index, SPELLING_HEADER + "var spelling = {}\n")
        return
    for word in reversed(FIRST_LETTER_PICKS):
        if word in buckets.get(word[:2], ()):
            first = initial.setdefault(word[0], [])
            if word in first:
                first.remove(word)
            first.insert(0, word)
            del first[64:]
    buckets.update(initial)
    write_index(index, header, "var words = " +
                 json.dumps(buckets, ensure_ascii=False, separators=(",", ":")) + "\n")
    if spelling_index is not None:
        write_index(spelling_index, spelling_header, "var spelling = " +
                     json.dumps(spelling, ensure_ascii=False, separators=(",", ":")) + "\n")


def write_morphology(index, dictionary):
    empty = ".pragma library\nvar model = null\n"
    if dictionary is None:
        write_layout(index, empty)
        return
    try:
        compressed = dictionary.read_bytes()
        header = cache_header(".pragma library\n", compressed)
        if current_index(index, header):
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
        write_layout(index, empty)
        return
    # A single JSON string avoids compiling hundreds of thousands of QML
    # JavaScript array and object literals when the Russian layout opens.
    write_index(index, header, "var model = JSON.parse(" + json.dumps(payload, ensure_ascii=False) + ")\n")


def add_alternate_keys(layout):
    """Extend plain letter and period keys in the local copy of a Plasma layout."""
    def extend(match):
        block = match[0]
        if not re.search(r'''(?m)^\s*text:\s*["'][a-zа-яё.]["']\s*$''', block, re.IGNORECASE):
            return block
        indent = match["indent"] + "    "
        inherited = re.search(r"(?m)^[ \t]*alternativeKeys:[ \t]*(.+)$", block)
        value = inherited[1] if inherited else "[]"
        block = re.sub(r"(?m)^[ \t]*(?:alternativeKeys|smallText|smallTextVisible):[^\n]*\n", "", block)
        additions = (
            "readonly property bool deckHasAlternates: true",
            f"alternativeKeys: Alternates.keys(text, {value}, deckLayout.deckAppearance.palette.showNumberRow)",
            "smallText: Alternates.hint(text, alternativeKeys, uppercased)",
            "smallTextVisible: false",
            "DeckKeyHint { hintPalette: deckLayout.deckAppearance.palette }",
        )
        start, rest = block.split("\n", 1)
        return start + "\n" + "".join(indent + line + "\n" for line in additions) + rest

    layout = re.sub(r"(?ms)^(?P<indent>[ \t]*)Key[ \t]*\{.*?^(?P=indent)\}", extend, layout)
    return layout.replace("import QtQuick\n", 'import QtQuick\nimport "DeckAlternates.js" as Alternates\n', 1)


def add_paste_key(content, indent, name):
    paste = "DeckPasteKey { controller: deckLayout.deckSelector }"
    hide = re.compile(r"(?m)^([ \t]*)HideKeyboardKey[ \t]*\{")
    if not hide.search(content):
        row = indent + "    "
        return "\n".join([content, row + "KeyboardRow {", row + "    FillerKey {}",
                          row + "    " + paste,
                          row + "    HideKeyboardKey { visible: true; Layout.fillWidth: false; weight: deckLayout.deckSelector.pasteKeyWidth }",
                          row + "}"])

    if name in {"digits.qml", "numbers.qml", "dialpad.qml"}:
        # These Plasma layouts centre a square keypad. Reserve one side column
        # for Paste and keep the digit positions aligned between its four rows.
        def extend_column(match):
            column = match[0]
            if not hide.search(column):
                return column
            width = r"(?m)^([ \t]*Layout.preferredWidth: (?:parent\.)?height)$"
            column, count = re.subn(width, r"\1 + deckLayout.deckSelector.pasteKeyWidth", column, count=1)
            if not count:
                return hide.sub(lambda m: m[1] + paste + "\n" + m[0], column)

            def extend_row(row):
                extra = paste if hide.search(row[0]) else (
                    "FillerKey { Layout.fillWidth: false; weight: deckLayout.deckSelector.pasteKeyWidth }")
                return row["body"] + row["indent"] + "    " + extra + "\n" + row["indent"] + "}"

            return re.sub(r"(?ms)^(?P<body>(?P<indent>[ \t]*)KeyboardRow \{.*?)^(?P=indent)\}", extend_row, column)

        content = re.sub(r"(?ms)^(?P<indent>[ \t]*)KeyboardColumn \{.*?^(?P=indent)\}", extend_column, content)
        if paste in content:
            return content

    return hide.sub(lambda m: m[1] + paste + "\n" + m[0], content)


def generate_layouts(*, gaming=False):
    layout_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    # All layout pages share one QML singleton, including when changing languages.
    style = layout_root / "DecktilStyle"
    style.mkdir(exist_ok=True)
    write_layout(style / "DeckPalette.qml", DELEGATE.with_name("DeckPalette.qml").read_text())
    write_layout(style / "qmldir", "singleton Palette 1.0 DeckPalette.qml\n")
    scale = trackpad_scale()
    for language in SYSTEM.iterdir():
        dest = layout_root / language.name
        if language.name not in {"ru_RU", "en_US", "fallback"}:
            if not dest.exists():
                dest.symlink_to(language, target_is_directory=True)
            continue
        dest.mkdir(exist_ok=True)
        local_delegate = dest / "DeckSelector.qml"
        if gaming:
            write_layout(local_delegate, DELEGATE.read_text())
        elif not local_delegate.exists():
            local_delegate.symlink_to(DELEGATE)
        # QML resolves relative JS imports against the component's real path.
        components = ("DeckAlternates.js", "DeckHold.qml", "DeckKeyHint.qml", "DeckAppearance.qml", "DeckPasteKey.qml",
                      "DeckPrediction.js", "DeckGrammar.js", "DeckNumberRow.qml")
        if gaming:
            components += ("DeckGameWordRow.qml",)
        else:
            components += ("DeckWordRow.qml", "DeckPersonal.qml", "DeckLearning.js")
        for component in components:
            write_layout(dest / component, DELEGATE.with_name(component).read_text())
        # SteamOS resolves en_US/main.fallback in the fallback layout directory.
        if not gaming or (language / "main.qml").is_file():
            code = "ru" if language.name == "ru_RU" else "en"
            dictionary = DELEGATE.parent / "words" / f"{code}.txt.gz"
            write_predictions(dest / "DeckNext.js", dictionary.parent / f"{code}-next.json.gz")
            write_completions(dest / "DeckWords.js", dictionary, None if gaming else dest / "DeckSpelling.js")
            write_morphology(dest / "DeckMorphData.js", dictionary.parent / "ru-morph.json.gz" if code == "ru" else None)
        for source in language.iterdir():
            target = dest / source.name
            if source.suffix != ".qml":
                if not target.exists():
                    target.symlink_to(source)
                continue
            body = source.read_text()
            if gaming:
                # An external overlay cannot focus a Qt editor. Let the game
                # panel own Shift and bind the native key labels to that state.
                body = re.sub(r"(?m)^(\s*)Key \{", r"\1Key {\n\1    uppercased: decktilGamePanel.shifted && !noModifier", body)
                body = re.sub(r"(?m)^(\s*)ShiftKey \{", r"\1ShiftKey {\n\1    enabled: true", body)
            # Each page gets its own delegate so symbol and locale changes drop old keys.
            game_host = "; gamePanel: decktilGamePanel" if gaming else ""
            additions = [
                "id: deckLayout",
                "property QtObject deckAppearance: DeckAppearance { layout: deckLayout; desktopMode: "
                + ("false" if gaming else "true") + " }",
                f"property QtObject deckSelector: DeckSelector {{ layout: deckLayout; typingScale: {scale}{game_host} }}",
            ]
            if source.name == "main.qml":
                body = add_alternate_keys(body)
                suggestions = ("DeckGameWordRow { host: decktilGamePanel }" if gaming else
                               "DeckWordRow { controller: deckLayout.deckSelector }")
                russian = "true" if language.name == "ru_RU" else "false"
                additions.append(suggestions)
                additions.append(f"DeckNumberRow {{ russian: {russian}; deckPalette: deckLayout.deckAppearance.palette }}")

            def extend_page(match):
                indent = match["indent"]
                lines = "".join("\n" + indent + "    " + line for line in additions)
                content = add_paste_key(match["content"], indent, source.name)
                return f"{indent}KeyboardLayout {{{lines}{content}\n{indent}}}"

            body = re.sub(r"(?ms)^(?P<indent>[ \t]*)KeyboardLayout \{(?P<content>.*?)\n(?P=indent)\}", extend_page, body)
            write_layout(target, body)


if __name__ == "__main__":
    try:
        generate_layouts()
    except OSError as error:
        print(f"Controller layouts unavailable: {error}", file=sys.stderr)
    else:
        os.environ["PLASMA_KEYBOARD_USE_QT_LAYOUTS"] = "1"
        os.environ["QT_VIRTUALKEYBOARD_LAYOUT_PATH"] = str(layout_root)
    os.execv(KEYBOARD, [KEYBOARD])
