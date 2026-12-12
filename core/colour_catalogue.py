"""Ten flat colour packs, using values understood by existing linked machines."""

from functools import lru_cache
import math

from core import custom_colours
from core.i18n import N_


def _new(name, *stops):
    return custom_colours.make(stops), name


_PACKS = (
    ("spectrum", N_("Spectrum"), (
        ("colourful", N_("Colour wheel")), ("oil_slick", N_("Oil slick")),
        ("aurora", N_("Aurora")), ("contrast", N_("Yellow, blue and white")),
        ("ink_splat_sunday_print", N_("Printing inks")),
        _new(N_("Red and sea green"), "#ec294b", "#126b57"),
        _new(N_("Violet and lime"), "#501a8c", "#c4ef32"),
        ("ocean", N_("Ocean")),
        _new(N_("Pink and midnight"), "#f6a2b8", "#102232"),
        _new(N_("Jade and gold"), "#006451", "#efbc3c"),
    )),
    ("neon", N_("Neon"), (
        ("citron", N_("Citron")), ("laser", N_("Laser green")),
        ("electric", N_("Electric blue")), ("fuchsia", N_("Fuchsia")),
        ("ultraviolet", N_("Ultraviolet")),
        _new(N_("Scarlet"), "#ff2010"), _new(N_("Hot orange"), "#ff9000"),
        _new(N_("Acid yellow"), "#fff500"), _new(N_("Deep violet"), "#6b00ff"),
        _new(N_("Pool blue"), "#00ffff"),
    )),
    ("essentials", N_("Essentials"), (
        ("signal", N_("Signal blue")), ("pipe_pop_sunday_print", N_("Grass green")),
        ("linked_portals", N_("Azure")), ("ko_burst_sunday_print", N_("Sunburst")),
        ("mono", N_("White")),
        _new(N_("Crimson"), "#b51736"), _new(N_("Purple"), "#782f9e"),
        _new(N_("Golden yellow"), "#e8cb18"), _new(N_("Charcoal"), "#282c32"),
        _new(N_("Deep teal"), "#14685e"),
    )),
    ("pastels", N_("Pastels"), (
        ("bubble_print", N_("Duck egg, lilac and cream")),
        ("soap_bubble", N_("Pastel rainbow")), ("pearl", N_("Pearl")),
        ("mono_silver", N_("Silver")), ("opal", N_("Opal")),
        _new(N_("Apricot"), "#ffbd8a", "#ffd6b1"),
        _new(N_("Pistachio"), "#b7d681", "#dceca9"),
        _new(N_("Rosewater"), "#ed9bad", "#ffd3df"),
        _new(N_("Powder blue"), "#9cc9ee", "#c7e6ff"),
        _new(N_("Lavender"), "#b39add", "#dbbff5"),
    )),
    ("garden", N_("Garden"), (
        ("sea_glass", N_("Sea glass")), ("moss", N_("Moss")),
        ("plum", N_("Plum")), ("flax", N_("Flax")), ("ruby", N_("Ruby")),
        _new(N_("Iris"), "#392c95", "#7b65cf"),
        _new(N_("Marigold"), "#e79416", "#ffc954"),
        _new(N_("Pine"), "#153f32", "#356b48"),
        _new(N_("Cornflower"), "#2578bd", "#74b0d9"),
        _new(N_("Terracotta"), "#9c4029", "#d27850"),
    )),
    ("heritage", N_("Heritage"), (
        ("vellum", N_("Vellum")), ("carbon_copy", N_("Carbon blue")),
        ("madder", N_("Madder")), ("woad", N_("Woad")), ("saffron", N_("Saffron")),
        _new(N_("Bottle green"), "#184a3e", "#386353"),
        _new(N_("Burgundy"), "#651a32", "#8d3949"),
        _new(N_("Ochre"), "#b7aa27", "#dfd45b"),
        _new(N_("Slate"), "#3b464e", "#667078"),
        _new(N_("Cream"), "#fff1d0", "#e7d8ac"),
    )),
    ("coast", N_("Coast"), (
        ("arc", N_("Ice blue")), ("cobalt", N_("Cobalt")), ("tide", N_("Tide")),
        ("mono_warm", N_("Warm grey")), ("swirl_gate_sunday_print", N_("Spring green")),
        _new(N_("Coral reef"), "#ff715e", "#ecaa81"),
        _new(N_("Ocean trench"), "#07334c", "#075666"),
        _new(N_("Sunlit sand"), "#e5c767", "#fff0a3"),
        _new(N_("Purple shells"), "#75478b", "#ba7ba6"),
        _new(N_("Seaweed"), "#466324", "#7c8c3d"),
    )),
    ("firelight", N_("Firelight"), (
        ("ember", N_("Ember")), ("forge", N_("Molten metal")),
        ("sparkler_gold", N_("Sparkler gold")), ("sodium", N_("Sodium")),
        ("mono_graphite", N_("Graphite")),
        _new(N_("Blue flame"), "#13387c", "#49b6dc"),
        ("sunset", N_("Sunset")),
        _new(N_("Copper patina"), "#1e776d", "#86bca2"),
        _new(N_("Red coal"), "#720c15", "#c7291d"),
        _new(N_("Lemon flame"), "#e6ef41", "#a9b920"),
    )),
    ("after_dark", N_("After dark"), (
        ("magnesium", N_("Lilac light")), ("ion_drive", N_("Violet flare")),
        ("mono_ink", N_("Ink")), ("storm", N_("Storm")),
        ("trapdoor_sunday_print", N_("Copper and smoke")),
        _new(N_("Midnight rose"), "#6e143d", "#ba3b69"),
        _new(N_("Deep lagoon"), "#004e4d", "#14847c"),
        _new(N_("Amber lantern"), "#c47719", "#ffd367"),
        _new(N_("Moonlit blue"), "#253b81", "#647fd5"),
        _new(N_("Night fern"), "#45622c", "#95af52"),
    )),
    ("earth", N_("Earth"), (
        ("marbled", N_("Marbled earth")), ("smoke_ink", N_("Smoke and peach")),
        ("elastic", N_("Caramel")), ("phosphor", N_("Fresh fern")),
        _new(N_("Clay"), "#b34d38", "#e58b6b"),
        _new(N_("Heather"), "#5d396d", "#a4749f"),
        _new(N_("River stone"), "#425e72", "#789ba8"),
        _new(N_("Peat"), "#29251b", "#51452d"),
        _new(N_("Harvest"), "#b8b046", "#e5d98c"),
        _new(N_("Chalk"), "#f1eee0", "#d3ceba"),
    )),
)


def packs():
    """Return immutable (key, translation-marked title, choices) packs."""
    return _PACKS


@lru_cache(maxsize=1)
def _legacy():
    # effects imports colour catalogues from native pickers; keep this dependency lazy.
    import tokens
    from core import effects
    values = dict(tokens.PALETTES)
    values.update({key: tuple(item[1]) for key, item in effects._load()[1].items()})
    return values


_ALIASES = {
    "ko_burst_halftone": "ko_burst_sunday_print", "ko_burst_felt_tip": "ko_burst_sunday_print",
    "pipe_pop_halftone": "pipe_pop_sunday_print", "pipe_pop_felt_tip": "pipe_pop_sunday_print",
    "swirl_gate_halftone": "swirl_gate_sunday_print", "swirl_gate_felt_tip": "swirl_gate_sunday_print",
    "alloy": "storm", "static": "storm",
    "trapdoor_halftone": "trapdoor_sunday_print", "trapdoor_felt_tip": "trapdoor_sunday_print",
    "solar_arc": "ion_drive", "prismatic": "ion_drive",
}


def migrate(value):
    """Replace only duplicate built-in identifiers, preserving the exact ordered stops."""
    # Config loading also runs when optional effect modules are unavailable.
    return _ALIASES.get(value, value)


def palette(value):
    """Resolve current choices, historical aliases and custom values to immutable hex stops."""
    parsed = custom_colours.parse(value)
    if parsed is not None:
        return tuple(parsed["stops"])
    if value in _legacy():
        return _legacy()[value]
    raise ValueError("Unknown colour choice")


def colour_role(moment, style, crossing_style="glow"):
    if moment == "shake":
        reason = {"standard": N_("Standard has no artwork to colour."),
                  "cloud-dust": N_("Cloud dust uses built-in smoke and amber particles."),
                  "firefly-flick": N_("Firefly flick uses built-in amber and warm white particles.")}
        return False, reason.get(style, reason["standard"])
    resolved = crossing_style if moment == "switch" and style == "match" else style
    if resolved == "two_portals":
        return False, N_("Built-in blue departure and orange arrival. Custom colours do not apply.")
    if moment == "switch" and resolved == "locator":
        return True, N_("Colours the ring around the arriving pointer.")
    if resolved == "glow":
        return True, (N_("Colours the arrival band around the pointer.") if moment == "switch" else
                      N_("Colours the departure band as pressure builds."))
    if resolved == "beam":
        return True, N_("Colours the light along the crossing edge and its arrival flash.")
    fixed = {
        "ko_burst": N_("Knock-out burst uses built-in red, orange and yellow artwork."),
        "bubble": N_("Bubble uses a built-in teal sphere and pastel highlights."),
        "pipe_pop": N_("Pipe pop uses a built-in green pipe and cream highlights."),
        "swirl_gate": N_("Swirl gate uses a built-in green vortex."),
        "rocket_spark": N_("Rocket uses built-in smoke, orange heat and a white glint."),
        "rocket": N_("Rocket uses built-in smoke, orange heat and a white glint."),
        "rocket_blast": N_("Rocket uses built-in smoke, orange heat and a white glint."),
        "ink-splat": N_("Ink splat uses built-in cyan, magenta, yellow and ink."),
        "lightning_hop": N_("Lightning hop uses built-in blue lightning and dark scorch marks."),
        "slingshot": N_("Slingshot uses built-in wood and elastic colours."),
        "trapdoor": N_("Trapdoor uses built-in wood, steel and dark hatch colours."),
        "charge_orb": N_("Charge orb uses built-in violet, pink and white energy."),
    }
    if resolved in fixed:
        return False, fixed[resolved]
    if resolved == "shadow_handoff":
        return True, N_("Colours the outline of the pointer shadow.")
    if resolved == "circuit_run":
        return True, N_("Colours the circuit filament and its arrival point.")
    if resolved == "home_fold":
        return True, N_("Colours the folded marker beside the arriving pointer.")
    if resolved == "key_imprint":
        return True, N_("Colours the key imprint beside the arriving pointer.")
    return True, (N_("Colours the selected animation around the arriving pointer.") if moment == "switch"
                  else N_("Colours the selected animation at the departure edge and arrival."))


def _lab(rgb):
    linear = [c / 12.92 if c <= .04045 else ((c + .055) / 1.055) ** 2.4 for c in rgb]
    r, g, b = linear
    xyz = ((.4124564*r + .3575761*g + .1804375*b) / .95047,
           .2126729*r + .7151522*g + .0721750*b,
           (.0193339*r + .1191920*g + .9503041*b) / 1.08883)
    x, y, z = (v ** (1/3) if v > (6/29)**3 else v / (3*(6/29)**2) + 4/29 for v in xyz)
    return 116*y - 16, 500*(x-y), 200*(y-z)


@lru_cache(maxsize=512)
def _samples(stops):
    canonical = custom_colours.parse(custom_colours.make(stops))["stops"]
    rgb = [tuple(int(colour[i:i+2], 16) / 255 for i in (1, 3, 5)) for colour in canonical]
    result = []
    for index in range(17):
        at = index / 16 * (len(rgb)-1)
        first = min(int(at), len(rgb)-1)
        second = min(first+1, len(rgb)-1)
        amount = at-first
        result.append(_lab(tuple(a+(b-a)*amount for a, b in zip(rgb[first], rgb[second]))))
    return tuple(result)


def distance(first_stops, second_stops):
    """RMS CIELAB Delta E76 over 17 equally spaced samples of each sRGB gradient (D65)."""
    first, second = _samples(tuple(first_stops)), _samples(tuple(second_stops))
    return math.sqrt(sum(sum((a-b)**2 for a, b in zip(left, right))
                         for left, right in zip(first, second)) / len(first))
