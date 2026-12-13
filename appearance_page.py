"""Decktil's palette editor and on-device preview. Editing never sends keyboard input."""
import colorsys
import math
import random
import re
from functools import lru_cache

import cairo
import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, Gtk, Pango, PangoCairo

from src import appearance


COPY = {
    "title": ("Оформление", "Appearance"),
    "themes": ("Темы", "Themes"),
    "colors": ("Цвета", "Colors"),
    "keys": ("Клавиши", "Keys"),
    "library": ("Мои темы", "My themes"),
    "number_row": ("Ряд цифр", "Number row"),
    "showHints": ("Символы на клавишах", "Key hints"),
    "default": ("Системная", "System"),
    "midnight": ("Полночь", "Midnight"),
    "aurora": ("Сияние", "Aurora"),
    "iris": ("Ирис", "Iris"),
    "carbon": ("Графит", "Graphite"),
    "matcha": ("Матча", "Matcha"),
    "lagoon": ("Лагуна", "Lagoon"),
    "ember": ("Угли", "Ember"),
    "porcelain": ("Фарфор", "Porcelain"),
    "custom": ("Своя", "Custom"),
    "direction": ("Градиент", "Gradient"),
    "vertical": ("Сверху вниз", "Top to bottom"),
    "horizontal": ("Слева направо", "Left to right"),
    "flow": ("По всей ширине", "Across all keys"),
    "backgroundStart": ("Фон · начало", "Background · start"),
    "backgroundEnd": ("Фон · конец", "Background · end"),
    "keyStart": ("Клавиши · начало", "Keys · start"),
    "keyEnd": ("Клавиши · конец", "Keys · end"),
    "text": ("Надписи", "Labels"),
    "accent": ("Акцент", "Accent"),
    "leftPad": ("Левый трекпад", "Left trackpad"),
    "rightPad": ("Правый трекпад", "Right trackpad"),
    "radius": ("Скругление", "Corners"),
    "depth": ("Объём", "Depth"),
    "labelSize": ("Буквы", "Letter size"),
    "hintSize": ("Символы", "Hint size"),
    "contrast": ("Подобрать цвет надписей", "Match label contrast"),
    "preview": ("Попробуйте нажать на клавиши", "Try pressing the keys"),
    "language": ("Сменить язык в примере", "Switch the preview language"),
    "compare": ("Сравнить", "Compare"),
    "hold": ("Удерживайте, чтобы увидеть текущую тему", "Hold to preview the applied theme"),
    "shuffle": ("Смешать цвета", "Shuffle colors"),
    "undo": ("Отменить изменения", "Discard changes"),
    "apply": ("Применить", "Apply"),
    "saved": ("Применено", "Applied"),
    "save_error": ("Не удалось сохранить изменения", "Could not save changes"),
    "back": ("Назад", "Back"),
    "save_copy": ("Сохранить тему", "Save theme"),
    "placeholder": ("Название новой темы", "New theme name"),
    "empty": ("Сохраните цвета и форму клавиш, чтобы вернуться к ним в любой момент.",
              "Save your colors and key style to use them again later."),
    "remove": ("Удалить", "Delete"),
    "confirm": ("Удалить «{}»?", "Delete “{}”?"),
    "cancel": ("Отмена", "Cancel"),
    "name": ("Используйте буквы, цифры, пробелы, дефис, точку или подчёркивание.",
             "Use letters, numbers, spaces, hyphens, periods or underscores."),
    "duplicate": ("Такая тема уже есть. Выберите другое название.", "That name is already in use."),
    "limit": ("Сохранено 12 тем. Удалите одну, чтобы добавить новую.",
              "You have 12 themes. Delete one to make room."),
    "missing": ("Эта тема уже удалена.", "That theme has already been removed."),
    "low": ("Усилить контраст", "Increase contrast"),
    "defaults": ("Сбросить", "Reset"),
}
ORDER = ("aurora", "midnight", "iris", "carbon", "ember", "lagoon", "matcha", "porcelain", "default", "custom")
COLORS = appearance.COLORS

TILE_CSS = b"""
.deck-studio button { border-radius: 10px; }
.deck-studio button.tool { padding: 4px 10px; min-height: 30px; }
.deck-studio button.suggested-action { font-weight: bold; min-width: 102px; padding: 2px 16px; }
.deck-studio button.theme-card, .deck-studio button.section {
  background-image: none; background-color: transparent; color: @theme_fg_color;
  box-shadow: none; border: 1px solid transparent; text-shadow: none; }
.deck-studio button.theme-card { padding: 5px; border-radius: 13px;
  border-color: alpha(@theme_fg_color,.12); background-color: alpha(@theme_base_color,.42); }
.deck-studio button.theme-card label { font-weight: 500; }
.deck-studio button.theme-card:hover, .deck-studio button.section:hover {
  background-color: alpha(@theme_selected_bg_color,.09); }
.deck-studio button.theme-card:checked {
  border-color: @theme_selected_bg_color; background-color: alpha(@theme_selected_bg_color,.10);
  box-shadow: inset 0 0 0 1px @theme_selected_bg_color; }
.deck-studio .sections { background-color: alpha(@theme_fg_color,.075); padding: 4px; border-radius: 12px; }
.deck-studio button.section { padding: 3px 8px; min-height: 26px; border-radius: 9px; }
.deck-studio button.section:checked {
  background-color: @theme_base_color; font-weight: bold; color: @theme_text_color;
  border-color: alpha(@theme_fg_color,.08); box-shadow: 0 1px 3px alpha(black,.12); }
.deck-studio button.color { padding: 3px 4px; min-width: 48px; min-height: 25px; }
.deck-studio entry.hex { font-family: monospace; font-size: 14px; padding: 0 7px; min-height: 30px; }
.deck-studio .quiet { opacity: .78; }
.deck-studio .notice { font-size: 13px; font-weight: bold; }
.deck-studio scale { padding: 8px; }
.deck-studio scale slider { min-width: 17px; min-height: 17px; }
.deck-studio scale trough { min-height: 5px; }
.deck-studio entry { min-height: 32px; border-radius: 9px; }
"""
_provider = None


def styled(widget, name):
    widget.get_style_context().add_class(name)
    return widget


def rgba(value):
    colour = Gdk.RGBA()
    if not colour.parse(value):
        raise ValueError(value)
    return colour


def html_colour(colour):
    return "#" + "".join(f"{round(255 * channel):02X}" for channel in (colour.red, colour.green, colour.blue))


@lru_cache(maxsize=256)
def rgb(value):
    return tuple(int(value[i:i+2], 16) / 255 for i in (1, 3, 5))


def mix(a, b, fraction):
    return tuple(x * (1 - fraction) + y * fraction for x, y in zip(a, b))


def luminance(color):
    def linear(c):
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
    return sum(k * linear(v) for k, v in zip((.2126, .7152, .0722), color))


def contrast(a, b):
    first, second = luminance(a), luminance(b)
    return (max(first, second) + .05) / (min(first, second) + .05)


def contrast_ink(surface):
    return (0, 0, 0) if luminance(surface) > .179 else (1, 1, 1)


def new_palette(light):
    """Choose neighbouring hues and keep accent keys distinct from the legends."""
    hue = random.random()
    end = hue + random.choice((-.21, -.12, .10, .19))
    def shade(h, l, s):
        return "#" + "".join(f"{round(v * 255):02X}" for v in colorsys.hls_to_rgb(h % 1, l, s))
    palette = dict(preset="custom", direction="flow",
                   backgroundStart=shade(hue, .87 if light else .11, .46),
                   backgroundEnd=shade(end, .76 if light else .15, .51),
                   keyStart=shade(hue, .97 if light else .23, .42),
                   keyEnd=shade(end, .87 if light else .26, .47),
                   accent=shade(end + .32, .32 if light else .72, .84),
                   text=shade(hue, .11 if light else .97, .45))
    return palette


def rounded_path(cr, x, y, w, h, radius):
    radius = max(0, min(radius, w / 2, h / 2))
    cr.new_sub_path()
    for cx, cy, angle in ((x+w-radius, y+radius, -90), (x+w-radius, y+h-radius, 0),
                          (x+radius, y+h-radius, 90), (x+radius, y+radius, 180)):
        cr.arc(cx, cy, radius, math.radians(angle), math.radians(angle+90))
    cr.close_path()


def fill(cr, rect, color):
    rounded_path(cr, *rect)
    cr.set_source_rgb(*color)
    cr.fill()


def gradient(cr, rect, start, end, direction, width):
    x, y, w, h, _ = rect
    if direction == "flow":
        g = cairo.LinearGradient(0, 0, width, 0)
    elif direction == "horizontal":
        g = cairo.LinearGradient(x, y, x+w, y)
    else:
        g = cairo.LinearGradient(x, y, x, y+h)
    g.add_color_stop_rgb(0, *start)
    g.add_color_stop_rgb(1, *end)
    rounded_path(cr, *rect)
    cr.set_source(g)
    cr.fill()


def label(text, align=0):
    return Gtk.Label(label=text, xalign=align)


def radio(first, title, style):
    button = Gtk.RadioButton.new_from_widget(first)
    button.set_mode(False)
    button.get_accessible().set_name(title)
    return styled(button, style)


class AppearancePage(Gtk.Box):
    def __init__(self, lang, draft, custom, back, *, number_row=None, session=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        self.lang, self.draft, self.custom = lang, draft, custom
        self.session = {} if session is None else session
        self.saved = self.session.setdefault("saved", appearance.load())
        self.saved_style = self.session.setdefault("saved_style", appearance.load_style())
        self.style = self.session.setdefault("style", self.saved_style.copy())
        self.saved_number_row = self.session.setdefault("saved_row", appearance.number_row_visible())
        self.session.setdefault("preview_lang", lang)
        self.updating = True
        self.comparing = False
        self.pressed = None
        self.preview_keys = []
        self.pickers, self.values, self.sliders = {}, {}, {}
        global _provider
        if _provider is None:
            _provider = Gtk.CssProvider()
            _provider.load_from_data(TILE_CSS)
            Gtk.StyleContext.add_provider_for_screen(self.get_screen(), _provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        styled(self, "deck-studio")
        heading = Gtk.Box(spacing=8)
        heading.add(self.tool("back", lambda *_: back(), "go-previous-symbolic", icon_only=True))
        heading.pack_start(styled(label(self.t("title")), "deck-heading"), True, True, 0)
        self.layout_switch = self.tool("language", self.swap_language)
        heading.add(self.layout_switch)
        heading.add(self.tool("shuffle", self.shuffle, "media-playlist-shuffle-symbolic"))
        self.compare = self.tool("compare", lambda *_: None, "view-reveal-symbolic")
        self.compare.set_tooltip_text(self.t("hold"))
        self.compare.connect("pressed", self.compare_theme, True)
        self.compare.connect("released", self.compare_theme, False)
        self.compare.connect("leave", self.compare_theme, False)
        heading.add(self.compare)
        self.revert = self.tool("undo", self.reset, "edit-undo-symbolic", icon_only=True)
        heading.add(self.revert)
        self.apply = styled(self.tool("apply", self.commit), "suggested-action")
        heading.add(self.apply)
        self.add(heading)
        self.preview = Gtk.DrawingArea()
        monitor = self.get_display().get_primary_monitor() or self.get_display().get_monitor(0)
        compact = monitor and monitor.get_workarea().height < 710
        self.preview.set_size_request(-1, 178 if compact else 208)
        self.preview.get_accessible().set_name(self.t("preview"))
        self.preview.connect("draw", self.draw_preview)
        self.preview.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                                | Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK)
        for signal in ("button-press-event", "button-release-event", "leave-notify-event", "motion-notify-event"):
            self.preview.connect(signal, self.try_key)
        self.add(self.preview)
        nav = styled(Gtk.Box(homogeneous=True, spacing=4), "sections")
        self.tabs = {}
        self.stack = Gtk.Stack(homogeneous=False)
        self.stack.set_transition_type(Gtk.StackTransitionType.NONE)
        self.number_row = Gtk.CheckButton.new_with_label(self.t("number_row"))
        self.number_row.set_active(self.saved_number_row if number_row is None else number_row)
        self.number_row.connect("toggled", lambda *_: self.sync())
        self.add(nav)
        self.add(self.stack)
        for key, page in (("themes", self.gallery()), ("colors", self.color_page()),
                          ("keys", self.key_page()), ("library", self.library_page())):
            tab = radio(self.tabs.get("themes"), self.t(key), "section")
            tab.add(label(self.t(key), .5))
            nav.add(tab)
            self.tabs[key] = tab
            self.stack.add_named(page, key)
            tab.connect("toggled", self.changed_tab, key)
        self.message = styled(label(""), "notice")
        self.message.set_line_wrap(True)
        self.message.set_no_show_all(True)
        self.add(self.message)
        self.show_all()
        self.open_tab(self.session.get("tab", "themes"))
        self.sync()

    def t(self, key):
        return COPY[key][self.lang]

    def tool(self, key, action, icon=None, *, icon_only=False):
        button = styled(Gtk.Button(), "tool")
        if not icon_only:
            button.set_label(self.t(key))
        if icon:
            button.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
            button.set_always_show_image(True)
        button.get_accessible().set_name(self.t(key))
        button.set_tooltip_text(self.t(key))
        button.connect("clicked", action)
        return button

    def notice(self, message):
        self.message.set_text(message)
        self.message.show()

    def changed_tab(self, button, name):
        if button.get_active():
            self.session["tab"] = name
            self.stack.set_visible_child_name(name)
            self.message.hide()
            self.preview.queue_draw()

    def open_tab(self, name):
        self.tabs[name].set_active(True)
        self.changed_tab(self.tabs[name], name)

    def gallery(self):
        gallery = Gtk.Grid(column_spacing=10, row_spacing=9, column_homogeneous=True)
        self.theme_buttons = {}
        for i, name in enumerate(ORDER):
            button = radio(self.theme_buttons.get(ORDER[0]), self.t(name), "theme-card")
            content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            swatch = Gtk.DrawingArea()
            swatch.set_size_request(76, 51)
            swatch.connect("draw", self.draw_swatch, name, button)
            content.add(swatch)
            content.add(label(self.t(name), .5))
            button.add(content)
            button.connect("toggled", self.choose_theme, name)
            if name == "custom":
                # GTK also emits clicked on the radio that lost selection.
                button.connect("clicked", self.open_custom_colors)
            gallery.attach(button, i % 5, i // 5, 1, 1)
            self.theme_buttons[name] = button
        return gallery

    def color_row(self, key):
        row = Gtk.Box(spacing=9)
        title = label(self.t(key))
        picker = styled(Gtk.ColorButton(), "color")
        picker.set_title(self.t(key))
        picker.set_use_alpha(False)
        title.set_mnemonic_widget(picker)
        picker.get_accessible().set_name(self.t(key))
        value = styled(Gtk.Entry(), "hex")
        value.set_width_chars(8)
        value.set_max_width_chars(8)
        value.set_max_length(7)
        value.set_alignment(.5)
        value.get_accessible().set_name(self.t(key) + " · HEX")
        value.connect("changed", self.type_color, key)
        value.connect("activate", lambda *_: self.sync())
        value.connect("focus-out-event", self.finish_color, key)
        picker.connect("color-set", self.pick, key)
        self.pickers[key], self.values[key] = picker, value
        row.pack_start(title, True, True, 0)
        row.add(value)
        row.add(picker)
        return row

    def color_page(self):
        grid = Gtk.Grid(row_spacing=9, column_spacing=32, column_homogeneous=True)
        for i, key in enumerate(COLORS):
            grid.attach(self.color_row(key), i % 2, i // 2, 1, 1)
        self.direction = Gtk.ComboBoxText()
        for choice in appearance.DIRECTIONS:
            self.direction.append(choice, self.t(choice))
        self.direction.connect("changed", self.choose_direction)
        self.direction.get_accessible().set_name(self.t("direction"))
        row = Gtk.Box(spacing=9)
        row.pack_start(label(self.t("direction")), True, True, 0)
        row.add(self.direction)
        grid.attach(row, 0, 3, 1, 1)
        self.contrast = self.tool("contrast", lambda *_: self.edit("text", appearance.readable_ink(self.preview_palette())))
        grid.attach(self.contrast, 1, 3, 1, 1)
        return grid

    def key_page(self):
        grid = Gtk.Grid(row_spacing=10, column_spacing=28, column_homogeneous=True)
        for i, (key, bounds) in enumerate(appearance.STYLE_LIMITS.items()):
            row = Gtk.Box(spacing=4)
            title = label(self.t(key))
            title.set_width_chars(11)
            row.add(title)
            slider = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, *bounds, 1)
            slider.set_draw_value(False)
            slider.set_size_request(85, 34)
            slider.get_accessible().set_name(self.t(key))
            title.set_mnemonic_widget(slider)
            slider.connect("value-changed", self.slide, key)
            row.pack_start(slider, True, True, 0)
            readout = styled(label("", 1), "quiet")
            readout.set_width_chars(6)
            row.add(readout)
            self.values[key], self.sliders[key] = readout, slider
            grid.attach(row, i % 2, i // 2, 1, 1)
        grid.attach(self.color_row("leftPad"), 0, 2, 1, 1)
        grid.attach(self.color_row("rightPad"), 1, 2, 1, 1)
        self.hints = Gtk.CheckButton.new_with_label(self.t("showHints"))
        self.hints.connect("toggled", self.toggle_hints)
        grid.attach(self.hints, 0, 3, 1, 1)
        extras = Gtk.Box(spacing=6)
        extras.pack_start(self.number_row, True, True, 0)
        extras.add(self.tool("defaults", self.default_style))
        grid.attach(extras, 1, 3, 1, 1)
        return grid

    def library_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        actions = Gtk.Box(spacing=9)
        self.entry = Gtk.Entry()
        self.entry.set_max_length(appearance.MAX_THEME_NAME)
        self.entry.set_placeholder_text(self.t("placeholder"))
        self.entry.get_accessible().set_name(self.t("placeholder"))
        self.entry.set_text(self.session.get("name", ""))
        self.entry.connect("changed", lambda w: self.session.update(name=w.get_text()))
        self.entry.connect("activate", self.archive)
        actions.pack_start(self.entry, True, True, 0)
        actions.add(self.tool("save_copy", self.archive, "list-add-symbolic"))
        self.capacity = styled(label(""), "quiet")
        actions.add(self.capacity)
        page.add(actions)
        self.library = Gtk.Grid(column_spacing=14, row_spacing=7, column_homogeneous=True)
        page.add(self.library)
        self.rebuild_library()
        return page

    def rebuild_library(self):
        themes = appearance.list_themes()
        for child in self.library.get_children():
            child.destroy()
        self.capacity.set_text(f"{len(themes)} / {appearance.MAX_THEMES}")
        if not themes:
            note = styled(label(self.t("empty"), .5), "quiet")
            note.set_line_wrap(True)
            note.set_margin_top(27)
            self.library.attach(note, 0, 0, 2, 1)
        for i, (name, theme) in enumerate(themes.items()):
            box = Gtk.Box(spacing=5)
            button = styled(Gtk.Button(), "theme-card")
            content = Gtk.Box(spacing=9)
            picture = Gtk.DrawingArea()
            picture.set_size_request(80, 32)
            picture.connect("draw", self.draw_swatch, theme["palette"], None)
            content.add(picture)
            title = label(name)
            title.set_ellipsize(Pango.EllipsizeMode.END)
            title.set_max_width_chars(20)
            content.pack_start(title, True, True, 0)
            button.add(content)
            button.set_tooltip_text(name)
            button.get_accessible().set_name(name)
            button.connect("clicked", self.recall, theme)
            box.pack_start(button, True, True, 0)
            remove = self.tool("remove", lambda _, title=name: self.remove_theme(title),
                               "user-trash-symbolic", icon_only=True)
            remove.get_accessible().set_name(self.t("remove") + " " + name)
            box.add(remove)
            self.library.attach(box, i % 2, i // 2, 1, 1)
        self.library.show_all()

    def archive(self, *_):
        name = self.entry.get_text().strip()
        if not name:
            taken = {name.casefold() for name in appearance.list_themes()}
            prefix = self.t(self.draft["preset"])
            name = next(f"{prefix} {i}" for i in range(1, appearance.MAX_THEMES + 2)
                        if f"{prefix} {i}".casefold() not in taken)
        try:
            appearance.save_theme(name, self.preview_palette(), self.style)
        except (OSError, ValueError) as error:
            self.notice(self.t(str(error) if str(error) in COPY else "save_error"))
            return
        self.entry.set_text("")
        self.message.hide()
        self.rebuild_library()

    def recall(self, _, snapshot):
        self.draft.update(snapshot["palette"])
        self.custom.update(self.draft)
        self.style.update(snapshot["style"])
        self.sync()

    def remove_theme(self, name):
        dialog = Gtk.MessageDialog(transient_for=self.get_toplevel(), modal=True,
                                   message_type=Gtk.MessageType.QUESTION,
                                   text=self.t("confirm").format(name))
        dialog.add_button(self.t("cancel"), Gtk.ResponseType.CANCEL)
        answer = dialog.add_button(self.t("remove"), Gtk.ResponseType.ACCEPT)
        styled(answer, "destructive-action")
        dialog.set_default_response(Gtk.ResponseType.CANCEL)
        approved = dialog.run() == Gtk.ResponseType.ACCEPT
        dialog.destroy()
        if approved:
            try:
                appearance.delete_theme(name)
                self.message.hide()
            except (OSError, ValueError) as error:
                self.notice(self.t(str(error) if str(error) in COPY else "save_error"))
            self.rebuild_library()

    def open_custom_colors(self, button):
        if not self.updating and button.get_active():
            self.open_tab("colors")

    def choose_theme(self, button, preset):
        if self.updating or not button.get_active():
            return
        if preset == "custom":
            values = self.custom or self.preview_palette()
        else:
            values = appearance.PRESETS[preset]
        self.draft.update(values, preset=preset)
        self.sync()

    def shuffle(self, *_):
        previous = self.preview_palette()
        self.draft.update(new_palette(luminance(rgb(previous["keyStart"])) > .36))
        self.custom.update(self.draft)
        self.sync()

    def edit(self, key, value):
        if self.draft["preset"] == "default":
            self.draft.update(self.preview_palette())
        self.draft.update({key: value, "preset": "custom"})
        self.custom.update(self.draft)
        self.sync()

    def choose_direction(self, combo):
        if not self.updating and combo.get_active_id() in appearance.DIRECTIONS:
            self.edit("direction", combo.get_active_id())

    def pick(self, picker, key):
        color = html_colour(picker.get_rgba())
        if key in self.style:
            self.style[key] = color
            self.sync()
        else:
            self.edit(key, color)

    def toggle_hints(self, toggle):
        if not self.updating:
            self.style["showHints"] = toggle.get_active()
            self.sync()

    def slide(self, slider, key):
        if not self.updating:
            self.style[key] = round(slider.get_value())
            self.sync()

    def type_color(self, entry, key):
        if self.updating or not re.fullmatch(r"#?[a-fA-F0-9]{6}", entry.get_text()):
            return
        value = "#" + entry.get_text().lstrip("#").upper()
        if key in self.style:
            self.style[key] = value
            self.sync()
        else:
            self.edit(key, value)

    def finish_color(self, entry, event, key):
        # Discard an incomplete hex edit without disturbing the other controls.
        value = self.style[key] if key in self.style else self.preview_palette()[key]
        if entry.get_text() != value:
            self.updating = True
            entry.set_text(value)
            self.updating = False
        return False

    def compare_theme(self, _, active):
        self.comparing = active
        self.preview.queue_draw()

    def swap_language(self, *_):
        self.session["preview_lang"] = 1 - self.session["preview_lang"]
        self.sync()

    def default_style(self, *_):
        self.style.update(appearance.STYLE_DEFAULTS)
        self.number_row.set_active(True)
        self.sync()

    def reset(self, *_):
        self.saved = self.session["saved"] = appearance.load()
        self.saved_style = self.session["saved_style"] = appearance.load_style()
        self.saved_number_row = self.session["saved_row"] = appearance.number_row_visible()
        self.draft.update(self.saved)
        self.style.update(self.saved_style)
        self.custom.clear()
        self.custom.update(appearance.load_custom() or {})
        self.number_row.set_active(self.saved_number_row)
        self.sync()

    def sync(self):
        self.updating = True
        try:
            self.theme_buttons[self.draft["preset"]].set_active(True)
            self.layout_switch.set_label(("РУС", "ENG")[self.session["preview_lang"]])
            self.direction.set_active_id(self.draft["direction"])
            self.hints.set_active(self.style["showHints"])
            self.sliders["hintSize"].set_sensitive(self.style["showHints"])
            palette = self.preview_palette()
            for key, picker in self.pickers.items():
                value = self.style[key] if key in self.style else palette[key]
                picker.set_rgba(rgba(value))
                if not self.values[key].has_focus():
                    self.values[key].set_text(value)
            for key, slider in self.sliders.items():
                value = self.style[key]
                slider.set_value(value)
                self.values[key].set_text(str(value) + (" px" if key == "radius" else "%"))
        finally:
            self.updating = False
        self.message.hide()
        self.apply.set_label(self.t("apply"))
        dirty = (self.draft != self.saved or self.style != self.saved_style
                 or self.number_row.get_active() != self.saved_number_row)
        self.apply.set_sensitive(dirty)
        self.revert.set_sensitive(dirty)
        self.compare.set_sensitive(dirty)
        self.comparing = False
        key_a, key_b = rgb(palette["keyStart"]), rgb(palette["keyEnd"])
        worst = min(contrast(rgb(palette["text"]), mix(key_a, key_b, pos/32)) for pos in range(33))
        self.contrast.set_label(self.t("low" if worst < 4.5 else "contrast") + f"  ·  {worst:.1f}∶1")
        self.queue_draw()

    def commit(self, *_):
        try:
            show = self.number_row.get_active()
            changed = {k: v for k, v in self.style.items() if self.saved_style[k] != v}
            options = {"number_row": show if show != self.saved_number_row else None, "style": changed}
            if self.draft == self.saved:
                appearance.save(**options)
            else:
                appearance.save(self.draft, **options)
        except (OSError, ValueError) as error:
            self.notice(f"{self.t('save_error')} — {error}")
            return
        self.reset()
        self.apply.set_label(self.t("saved"))

    def palette_for(self, preset):
        if preset == "custom":
            return self.custom or self.preview_palette()
        palette = dict(appearance.PRESETS[preset])
        if preset == "default":
            style = self.get_style_context()
            for key, name in (("backgroundStart", "theme_bg_color"), ("backgroundEnd", "theme_bg_color"),
                              ("keyStart", "theme_base_color"), ("keyEnd", "theme_base_color"),
                              ("text", "theme_fg_color"), ("accent", "theme_selected_bg_color")):
                found, system_colour = style.lookup_color(name)
                if found:
                    palette[key] = html_colour(system_colour)
        return palette

    def preview_palette(self):
        if self.draft["preset"] == "default":
            return self.palette_for("default")
        return self.draft

    def draw_swatch(self, widget, cr, name, button):
        width, height = widget.get_allocated_width(), widget.get_allocated_height()
        palette = name if isinstance(name, dict) else self.palette_for(name)
        a, b, first, last, ink, accent = [rgb(palette[key]) for key in COLORS]
        direction = palette["direction"]
        gradient(cr, (0, 0, width, height, 8), a, b, direction, width)
        cr.save()
        rounded_path(cr, 0, 0, width, height, 8)
        cr.clip()
        # The thumbnail samples the actual gradients and the return-key color.
        gap = max(2, height * .07)
        w = (width - gap * 7) / 6
        h = (height - gap * 4) / 3
        for row in range(3):
            y = gap + row * (h + gap)
            x = gap + ((w + gap) * .5 if row == 1 else 0)
            for units in ((1, 1, 1, 1, 1, 1), (1, 1, 1, 1, 1), (1, 3, 2))[row]:
                span = units * (w + gap) - gap
                rect = (x, y, span, h, 3)
                if units == 2:
                    fill(cr, rect, accent)
                else:
                    gradient(cr, rect, first, last, direction, width)
                    rounded_path(cr, *rect)
                    cr.set_source_rgba(*ink, .15)
                    cr.set_line_width(.8)
                    cr.stroke()
                x += span + gap
        cr.restore()
        if button and button.get_active():
            x, y = width - 13, 13
            cr.arc(x, y, 10, 0, 2*math.pi)
            cr.set_source_rgb(*accent)
            cr.fill_preserve()
            cr.set_source_rgba(*contrast_ink(accent), .3)
            cr.set_line_width(1)
            cr.stroke()
            cr.move_to(x-4, y)
            cr.line_to(x-1, y+3)
            cr.line_to(x+4, y-3)
            cr.set_source_rgb(*contrast_ink(accent))
            cr.set_line_width(2)
            cr.stroke()
        return False

    def try_key(self, widget, event):
        pressed = None
        if event.type == Gdk.EventType.BUTTON_PRESS or (
                event.type == Gdk.EventType.MOTION_NOTIFY and event.state & Gdk.ModifierType.BUTTON1_MASK):
            pressed = next((idx for idx, (x, y, w, h) in enumerate(self.preview_keys)
                            if x <= event.x < x+w and y <= event.y < y+h), None)
        if self.pressed != pressed:
            self.pressed = pressed
            self.preview.queue_draw()
        return True

    def draw_preview(self, widget, cr):
        width, height = widget.get_allocated_width(), widget.get_allocated_height()
        if width < 120 or height < 85:
            return False
        if self.comparing:
            palette = self.palette_for("default") if self.saved["preset"] == "default" else self.saved
            style = self.saved_style
        else:
            palette, style = self.preview_palette(), self.style
        bg_a, bg_b, first, last, ink, accent = [rgb(palette[key]) for key in COLORS]
        direction = palette["direction"]
        gradient(cr, (0, 0, width, height, 14), bg_a, bg_b, direction, width)
        ru = self.session["preview_lang"] == 0
        digits = self.saved_number_row if self.comparing else self.number_row.get_active()
        rows = [("йцукенгшщзх", "[]{}ё<>/\\|="), ("фывапролджэ", "@#₽_&-+();—"),
                ("⇧ячсмитьбю⌫", " *\"':!?ъ«» ")] if ru else [
                    ("qwertyuiop", "[]{}<>/\\|="), ("asdfghjkl", "@#$_&-+()"), ("⇧zxcvbnm⌫", " *\"':;!? ")]
        if digits:
            rows.insert(0, ("1234567890", '!"№;%:?*()' if ru else "!@#$%^&*()"))
        else:
            rows[0] = (rows[0][0], "1234ё67890=" if ru else "1234567890")
        padding, gap = 7, 4
        step = (height - 2 * padding + gap) / (len(rows) + 1.74)
        key_h = step - gap
        space = width - padding * 2
        scale = min(1, key_h / 36)
        radius = style["radius"] * scale
        self.preview_keys.clear()
        layout = widget.create_pango_layout("")
        font = widget.get_pango_context().get_font_description().copy()

        def text(value, x, y, size, color, bold=False):
            font.set_absolute_size(round(size) * Pango.SCALE)
            font.set_weight(Pango.Weight.SEMIBOLD if bold else Pango.Weight.MEDIUM)
            layout.set_font_description(font)
            layout.set_text(value, -1)
            tw, th = layout.get_pixel_size()
            cr.move_to(round(x-tw/2), round(y-th/2))
            cr.set_source_rgb(*color)
            PangoCairo.show_layout(cr, layout)

        def key(x, y, w, h, value, kind="", hint=""):
            pressed = self.pressed == len(self.preview_keys)
            self.preview_keys.append((x, y, w, h))
            lift = 0 if pressed or kind == "word" else round(style["depth"] * .03 * scale)
            a, b, foreground = first, last, ink
            if kind == "enter":
                a = b = accent
                foreground = contrast_ink(accent)
            elif kind == "word":
                a, b = mix(first, bg_a, .56), mix(last, bg_a, .56)
            elif value.isdigit() and not pressed:
                a, b = mix(first, accent, .12), mix(last, accent, .12)
            elif kind == "fn":
                a, b = mix(first, accent, .16), mix(last, accent, .16)
            if pressed:
                a, b = mix(a, accent, .30), mix(b, accent, .30)
            if lift:
                fill(cr, (x, y, w, h, radius), mix(b, (0, 0, 0), .32))
            gradient(cr, (x, y, w, h-lift, radius), a, b, direction, width)
            if pressed or (style["depth"] and kind != "word"):
                rounded_path(cr, x+.5, y+.5, w-1, h-lift-1, radius)
                cr.set_source_rgba(*(accent if pressed else (1, 1, 1)), 1 if pressed else .14)
                cr.set_line_width(2 if pressed else .75)
                cr.stroke()
            size = 13 if kind == "word" else 12 if kind == "space" or len(value) > 1 else 16
            size = max(9, min(size * style["labelSize"] / 100, h * .8, (w-4) / (.7 * len(value))))
            text(value, x+w/2, y+(h-lift)/2, size, foreground, bold=value.isdigit())
            if kind == "space":
                fill(cr, (x+w*.35, y+h-lift-4, w*.3, 1.6, 1), accent)
            if hint.strip() and style["showHints"]:
                text(hint, x+w-9, y+min(9, h*.30), min(h*.51, 12*style["hintSize"]/100), mix(ink, accent, .35), True)
            if self.session["tab"] == "keys" and value in ("в", "д", "d", "k"):
                pad = rgb(style["leftPad" if value in ("в", "d") else "rightPad"])
                rounded_path(cr, x, y, w, h, radius)
                cr.set_line_width(2)
                cr.set_source_rgb(*pad)
                cr.stroke()

        y = padding
        segment = (space + gap) / 3
        words = ("привет", "приятно", "пример") if ru else ("hello", "help", "here")
        for i, word in enumerate(words):
            key(padding+i*segment, y, segment-gap, step*.74-gap, word, "word")
        y += step * .74
        for letters, hints in rows:
            cell = (space + gap) / (10 if not ru and "⇧" not in letters else len(letters))
            x = padding + (space + gap - len(letters)*cell)/2
            for i, ch in enumerate(letters):
                key(x, y, cell-gap, key_h, ch, "fn" if ch in "⇧⌫" else "", hints[i])
                x += cell
            y += step
        bottom = (("&123", 1.45, "fn"), ("◎", 1, "fn"), (",", 1, ""), ("русский" if ru else "English", 3, "space"),
                  (".", 1, ""), ("Вставить" if ru else "Paste", 1.32, "fn"), ("⌨", 1, "fn"), ("↵", 1.45, "enter"))
        unit = (space+gap) / sum(n for _, n, _ in bottom)
        x = padding
        for value, units, kind in bottom:
            key(x, y, unit*units-gap, key_h, value, kind, "," if value == "." else "")
            x += unit*units
        return False
