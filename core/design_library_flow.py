"""Offline Design actions shared by the native sheets; persistence belongs to the host."""

from core import design_presets as presets
from core.i18n import N_, tr

NOTICE = N_("Designs use built-in animations. Applying one changes style, colours, timing, size and arrival animation, and turns off shuffle. Animation switches, reduced motion, frame rate and permissions stay here. Design sharing still applies. Older computers may keep unsupported choices.")
FOLLOW_NOTICE = N_("Choose None in Match design with before applying or undoing a design. You can still save and import designs.")


SETTING_NAMES = {
    "glow_style": N_("glow style"), "glow_colour": N_("glow colour"), "effect_length": N_("effect length"),
    "effect_size": N_("effect size"), "effect_pace": N_("effect pace"),
    "effect_size_fraction": N_("effect size fraction"), "shortcut_arrival_style": N_("shortcut arrival style"),
    "shortcut_colour": N_("shortcut colour"), "surprise_style": N_("surprise style"),
    "surprise_colour": N_("surprise colour"), "surprise_size": N_("surprise size"),
    "surprise_length": N_("surprise length"),
}


class Flow:
    def __init__(self, directory, read, commit, locked, palette):
        self.library = presets.Library(directory)
        self.read = lambda: {"shortcut_colour": "match", "surprise_style": False,
                            "surprise_colour": False, "surprise_size": False,
                            "surprise_length": False, **read()}
        self.commit, self.locked = commit, locked
        self.palette = palette
        self.snapshot = None
        self.active = self.library.active()
        self.previous_active = None

    def save(self, name, author=None):
        values = self.read()
        value = presets.from_settings(values, name, author or None, palette=self.palette(values.get("glow_colour", "colourful")))
        source = self.active
        if source is None:
            source = next((entry["preset"] for entry in self.library.list()
                           if presets.settings_values(entry["preset"]) == presets.settings_values(value)), None)
        if source:
            for key in ("author", "licence"):
                if key in source:
                    value[key] = source[key]
        return self.library.save(value)

    def changes(self, value):
        current = self.read()
        def display(key, item):
            from core import effects
            return f"{effects.format_pace(item)}×" if key == "effect_pace" and effects.valid_effect_pace(item) else item

        return "\n".join(f"{tr(SETTING_NAMES[key])}: {display(key, current.get(key))} → {display(key, new)}"
                         for key, new in presets.settings_values(value).items())

    def apply(self, value):
        if self.locked():
            raise ValueError(tr(FOLLOW_NOTICE))
        updated, snapshot = presets.apply(value, self.read())
        previous = self.active
        self.library.set_active(value)
        if not self.commit(updated):
            self.library.set_active(previous)
            raise ValueError(tr("Design could not be saved. Your previous choices are retained."))
        self.previous_active = previous
        self.snapshot, self.active = snapshot, value

    def undo(self):
        if self.locked():
            raise ValueError(tr(FOLLOW_NOTICE))
        if self.snapshot is not None:
            self.library.set_active(self.previous_active)
            if not self.commit(presets.undo(self.read(), self.snapshot)):
                self.library.set_active(self.active)
                raise ValueError(tr("Undo could not be saved. Try again."))
            self.snapshot, self.active = None, self.previous_active
            self.previous_active = None

    def is_active(self, value):
        expected = presets.settings_values(value)
        return all(self.read().get(key) == item for key, item in expected.items())

    def delete(self, entry):
        if self.is_active(entry["preset"]):
            self.apply(presets.from_settings({"glow_colour": "custom:0:#5fd4f4"}, "Built-in Glow"))
        self.library.delete(entry["id"])
