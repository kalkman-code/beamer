"""Complete Xbox 360 input reports; a neutral report releases every control."""

from dataclasses import dataclass


FIELDS = ('buttons', 'lx', 'ly', 'rx', 'ry', 'lt', 'rt')
BUTTON_MASK = 0xF7FF


@dataclass(frozen=True)
class Report:
    buttons: int = 0
    lx: int = 0
    ly: int = 0
    rx: int = 0
    ry: int = 0
    lt: int = 0
    rt: int = 0

    def as_dict(self):
        return {name: getattr(self, name) for name in FIELDS}

    @property
    def neutral(self):
        return not any(self.as_dict().values())


def read_report(data):
    if not isinstance(data, dict):
        return None
    for name in FIELDS:
        value = data.get(name)
        low, high = ((0, BUTTON_MASK) if name == 'buttons' else
                     (0, 255) if name in ('lt', 'rt') else (-32768, 32767))
        if type(value) is not int or not low <= value <= high:
            return None
    if data['buttons'] & ~BUTTON_MASK:
        return None
    return Report(**{name: data[name] for name in FIELDS})
