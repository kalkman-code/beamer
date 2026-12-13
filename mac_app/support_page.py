"""The Mac comparison layout. Support claims remain in core.support_matrix."""

import math

import AppKit
import macos_compat
import objc

from core import support_matrix
from core.i18n import N_, tr
import theme
import widgets


SECTIONS = (
    (N_("Computers"), (0, 5, 6, 7)),
    (N_("Crossing"), (2, 3, 4, 9, 13, 14, 15)),
    (N_("Keyboard and mouse"), (1, 8, 10, 11, 12, 16, 17, 18, 19, 20)),
    (N_("Gestures"), (21, 22, 23)),
    (N_("Clipboard and files"), (24, 25, 26, 27)),
    (N_("Design"), (28, 29)),
    (N_("Audio"), (30, 31)),
    (N_("App and connection"), (32, 33, 34, 35, 36)),
)


def matrix_row(index):
    """The comparison row at this index, or None while its feature is off (feature_flags.BEAM_ENABLED)."""
    title, states = support_matrix.MATRIX[index]
    return (title, states) if support_matrix.is_shown(title) else None


class _ComparisonView(AppKit.NSView):
    owner = None

    def isFlipped(self):
        return True

    def setFrameSize_(self, size):
        changed = size.width != self.bounds().size.width
        objc.super(_ComparisonView, self).setFrameSize_(size)
        if changed:
            self.setNeedsLayout_(True)

    def layout(self):
        if self.owner is not None and not self.isHiddenOrHasHiddenAncestor():
            self.owner.arrange(self.bounds().size.width)
        objc.super(_ComparisonView, self).layout()


def _label(parent, text, *, weight=400, ink="ink", wrap=True, centre=False, size=None):
    label = widgets.Label(text, size or theme.TYPE["note"], weight, ink=ink, wrap=wrap,
                          align=AppKit.NSTextAlignmentCenter if centre else None).view
    label.setTranslatesAutoresizingMaskIntoConstraints_(True)
    parent.addSubview_(label)
    return label


def _height(label, width):
    rect = label.attributedStringValue().boundingRectWithSize_options_(
        (max(1, width - 4), 10000), AppKit.NSStringDrawingUsesLineFragmentOrigin)
    return math.ceil(rect.size.height) + 2


def _columns(width):
    # At compact widths each feature sits above its four answers. The same four
    # column positions are used by the fixed header and every row.
    compact = width < 420
    feature_needed = math.ceil(max(widgets.attributed(tr(title), theme.TYPE['note']).size().width
                                   for title, _states in support_matrix.MATRIX)) + 28
    answer = width / 4 if compact else max(76, min(112, width * .14, (width - feature_needed) / 4))
    feature = 0 if compact else width - 4 * answer
    return compact, feature, answer


class ColumnHeader:
    def __init__(self):
        self.view = widgets.box("panel", cls=_ComparisonView)
        self.view.owner = self
        self.feature = _label(self.view, tr("Feature"), weight=600)
        self.systems = [_label(self.view, tr(system), weight=600, centre=True)
                        for system in support_matrix.SYSTEMS]
        self.height = self.view.heightAnchor().constraintEqualToConstant_(48)
        self.height.setActive_(True)

    def arrange(self, width):
        compact, feature, answer = _columns(width)
        inset = 0
        if getattr(self, 'grouped', False):
            compact, feature, answer, inset = True, 0, max(1, width - 32) / 4, 16
        self.feature.setHidden_(compact)
        self.feature.setFrame_(((12, 14), (max(0, feature - 24), 24)))
        for index, label in enumerate(self.systems):
            label.setFrame_(((inset + feature + index * answer + 4, 8), (answer - 8, 36)))


class Comparison:
    def __init__(self):
        self.view = widgets.box("panel", cls=_ComparisonView)
        self.view.owner = self
        self.height = self.view.heightAnchor().constraintEqualToConstant_(1)
        self.height.setActive_(True)
        self.sections = []
        self.rows = []
        inks = {support_matrix.YES: "ink", support_matrix.LIMITED: "ink_2",
                support_matrix.NO: "ink_3", support_matrix.NATIVE: "ink"}
        for title, indices in SECTIONS:
            heading = _label(self.view, tr(title), weight=700)
            heading.setAccessibilityRole_(macos_compat.heading_role(AppKit))
            rule = widgets.hairline()
            rule.setTranslatesAutoresizingMaskIntoConstraints_(True)
            self.view.addSubview_(rule)
            rows = []
            for index in indices:
                row = matrix_row(index)
                if row is None:
                    continue
                title, states = row
                feature = _label(self.view, tr(title))
                answers = [_label(self.view, tr(support_matrix.LABELS[state]), weight=600,
                                  ink=inks[state], centre=True,
                                  size=theme.TYPE["small"]) for state in states]
                for system, answer in zip(support_matrix.SYSTEMS, answers):
                    answer.setAccessibilityLabel_(f"{tr(title)}, {tr(system)}: {answer.stringValue()}")
                rows.append((feature, answers))
            self.sections.append((heading, rule, rows))
            self.rows.extend(rows)

    def grouped(self):
        from grouped_settings import SectionPanel, OptionRow
        from row_controls import detach
        self.legacy_view = self.view
        self.view = widgets.stack(spacing=30)
        self.grouped_panels = []
        self.rows = []
        for heading, _rule, rows in self.sections:
            panel = SectionPanel(str(heading.stringValue()))
            for feature, answers in rows:
                values = widgets.stack(False, spacing=0)
                values.setDistribution_(AppKit.NSStackViewDistributionFillEqually)
                for answer in answers:
                    detach(answer)
                    answer.setTranslatesAutoresizingMaskIntoConstraints_(False)
                    values.addArrangedSubview_(answer)
                row = panel.add(OptionRow(str(feature.stringValue()), content=values, wrap_title=True))
                self.rows.append((row.title.view, answers))
                yield
            widgets.add(self.view, panel.view)
            self.grouped_panels.append(panel)

    def arrange(self, width):
        if hasattr(self, 'grouped_panels'):
            return
        if width <= 0:
            return
        compact, feature_width, answer_width = _columns(width)
        y = 0
        for heading, rule, rows in self.sections:
            y += 20 if y else 12
            heading.setFrame_(((12, y), (max(0, width - 24), 20)))
            y += 26
            rule.setFrame_(((12, y), (max(0, width - 24), 1)))
            y += 5
            for feature, answers in rows:
                label_width = width - 24 if compact else feature_width - 24
                label_height = _height(feature, label_width)
                answer_height = max(20, *(_height(answer, answer_width - 4) for answer in answers))
                row_height = max(answer_height, label_height) + 12
                feature.setFrame_(((12, y + 6), (max(0, label_width), label_height)))
                answer_y = y + label_height + 10 if compact else y + (row_height - answer_height) / 2
                for index, answer in enumerate(answers):
                    answer.setFrame_(((feature_width + index * answer_width + 2, answer_y),
                                      (max(0, answer_width - 4), answer_height)))
                y += label_height + answer_height + 22 if compact else row_height
        height = y + 12
        if abs(self.height.constant() - height) > .5:
            self.height.setConstant_(height)
