"""Shared navigation over the saved identifiers in the colour catalogue."""

from core.i18n import N_


def entries(groups):
    choices = [(value, name) for _group, items in groups for value, name in items]
    # Older installs can still save the original Mono palette, outside today's Mono family.
    if "mono" not in dict(choices):
        choices.append(("mono", N_("Mono")))
    return choices


def step(values, current, direction):
    values = tuple(values)
    if not values:
        return None
    try:
        index = values.index(current)
    except ValueError:
        return values[0 if direction > 0 else -1]
    return values[(index + direction) % len(values)]
