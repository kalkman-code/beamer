"""The bounded transfer diagram shared by the two native painters."""
import math

from tokens import CARD_PADDING, CONTROL_EDGE_CLEARANCE

PAIR_WIDTH = 348


def pair_geometry(width, labels, caption, measure):
    """Measure wrapped native text; only shrink the chips when their group cannot fit."""
    width = min(float(PAIR_WIDTH), max(1.0, width))
    gap, chevron, icon, padding = 8.0, 32.0, 20.0, CARD_PADDING / 2
    machine_width = max(1.0, (width - chevron - 2 * gap) / 2)
    label_width = max(1.0, machine_width - 2 * padding - icon - gap)
    text_heights = [math.ceil(measure(label, label_width, True)) for label in labels]
    caption_height = math.ceil(measure(caption, width, False))
    machine_height = max(48.0, max(text_heights) + 2 * padding)
    top = caption_height + CONTROL_EDGE_CLEARANCE
    machines, icons, text = [], [], []
    for x, height in zip((0.0, machine_width + chevron + 2 * gap), text_heights):
        machines.append((x, top, machine_width, machine_height))
        icons.append((x + padding, top + (machine_height - icon) / 2, icon, icon))
        text.append((x + padding + icon + gap, top + (machine_height - height) / 2, label_width, height))
    return dict(caption=(0.0, 0.0, width, caption_height), machines=machines, icons=icons,
                labels=text, chevron=(machine_width + gap, top + (machine_height - chevron) / 2, chevron, chevron),
                height=max(96.0, top + machine_height + CONTROL_EDGE_CLEARANCE))
