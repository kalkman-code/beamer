"""The shared Qt desktop comparison, with fixed headings and a wrapping document."""

from PySide6.QtCore import Qt, QEvent, QTimer, QPoint
from PySide6.QtWidgets import QHBoxLayout, QScrollArea, QSizePolicy, QVBoxLayout, QWidget

from core import support_matrix
from core.i18n import N_, tr
import theme
import tokens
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


# The table and the notes under it read as one column, on the page title's left edge.
PARITY_WIDTH = tokens.READING_WIDTH + 32


def _columns(width):
    width -= 2 * round(tokens.CARD_PADDING)
    compact = width < 420
    answer = width / 4 if compact else max(76, min(112, width * .14))
    return compact, 0 if compact else width - 4 * answer, answer


class ColumnHeader(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setProperty("vernier", "module")
        self.setFixedHeight(48)
        self.feature = widgets.label(tr("Feature"), "note")
        self.feature.setParent(self)
        self.systems = []
        for system in support_matrix.SYSTEMS:
            label = widgets.label(tr(system), "note", wrap=True)
            label.setParent(self)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            self.systems.append(label)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if getattr(self, 'grouped', False):
            answer = self.width() / 4
            self.feature.hide()
            for index, label in enumerate(self.systems):
                label.setGeometry(round(index * answer + 4), 4, max(1, round(answer - 8)), 40)
            return
        compact, feature, answer = _columns(self.width())
        inset = round(tokens.CARD_PADDING)
        self.feature.setVisible(not compact)
        self.feature.setGeometry(inset, 8, max(0, round(feature)), 32)
        for index, label in enumerate(self.systems):
            label.setGeometry(inset + round(feature + index * answer + 4), 4, round(answer - 8), 40)


class Comparison(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setProperty("vernier", "module")
        self.sections, self.rows = [], []
        for title, indices in SECTIONS:
            heading = widgets.label(tr(title), "body")
            heading.setParent(self)
            heading.setFont(theme.font(theme.TYPE["body"], 700))
            rule = widgets.rule(False)
            rule.setParent(self)
            rows = []
            for index in indices:
                row = matrix_row(index)
                if row is None:
                    continue
                title, states = row
                feature = widgets.label(tr(title), "note", wrap=True)
                feature.setParent(self)
                answers = []
                for system, state in zip(support_matrix.SYSTEMS, states):
                    answer = widgets.label(tr(support_matrix.LABELS[state]), "small", wrap=True)
                    answer.setParent(self)
                    answer.setAlignment(Qt.AlignmentFlag.AlignCenter)
                    answer.setFont(theme.font(theme.TYPE["small"], 600))
                    answer.setAccessibleName(f"{tr(title)}, {tr(system)}: {answer.text()}")
                    answers.append(answer)
                rows.append((feature, answers))
            self.sections.append((heading, rule, rows))
            self.rows.extend(rows)

    def grouped(self):
        from grouped_settings import SectionPanel, OptionRow
        self.setProperty('vernier', 'plain')
        self.setMinimumHeight(0)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(round(tokens.GROUPED['section_gap']))
        self.grouped_panels = []
        self.rows = []
        for heading, rule, rows in self.sections:
            heading.hide()
            rule.hide()
            panel = SectionPanel(heading.text())
            for feature, answers in rows:
                feature.hide()
                values = QWidget()
                values.setProperty('vernier', 'plain')
                line = QHBoxLayout(values)
                line.setContentsMargins(0, 0, 0, 0)
                line.setSpacing(0)
                for answer in answers:
                    answer.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                    line.addWidget(answer, 1)
                row = panel.add(OptionRow(feature.text(), content=values))
                self.rows.append((row.title, answers))
            layout.addWidget(panel)
            self.grouped_panels.append(panel)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, 'grouped_panels'):
            return
        compact, feature_width, answer_width = _columns(self.width())
        inset = round(tokens.CARD_PADDING)
        content_width = self.width() - 2 * inset
        y = 0
        for heading, rule, rows in self.sections:
            y += 8 if y else 12
            heading.setGeometry(inset, y, max(0, content_width), 24)
            y += 30
            rule.setGeometry(inset, y, max(0, content_width), 1)
            y += 5
            for feature, answers in rows:
                width = max(1, content_width if compact else round(feature_width))
                label_height = feature.heightForWidth(width)
                answer_height = max(24, *(answer.heightForWidth(max(1, round(answer_width - 4))) for answer in answers))
                height = max(label_height, answer_height) + 12
                feature.setGeometry(inset, y + 6, width, label_height)
                answer_y = y + label_height + 10 if compact else y + (height - answer_height) // 2
                for index, answer in enumerate(answers):
                    answer.setGeometry(inset + round(feature_width + index * answer_width + 2), answer_y,
                                       max(1, round(answer_width - 4)), answer_height)
                y += label_height + answer_height + 16 if compact else height
        self.setMinimumHeight(y + 10)


class SupportPage(QWidget):
    PARITY_WIDTH = PARITY_WIDTH

    def __init__(self, back, parent=None):
        super().__init__(parent)
        self._refitting = False
        self._refit_timer = QTimer(self)
        self._refit_timer.setSingleShot(True)
        self._refit_timer.timeout.connect(self._align_header)
        self.setProperty("vernier", "plain")
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.column = QWidget()
        self.column.setMaximumWidth(round(tokens.PAGE_CONTENT_MAX))
        outer.addWidget(self.column, 1)
        layout = QVBoxLayout(self.column)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(12)
        title_row = QHBoxLayout()
        title = widgets.label(tr("What works where"), "heading", wrap=True)
        self.title = title
        title.setFont(theme.font(theme.HEADING, 700))
        title_row.addWidget(title, 1)
        self.back = widgets.ActionButton(tr("Back to Beamer"))
        self.back.clicked.connect(back)
        title_row.addWidget(self.back)
        layout.addLayout(title_row)
        layout.addWidget(widgets.label(tr("Compare desktop operating systems and the features they support."), "note", wrap=True))
        self.header = ColumnHeader()
        layout.addWidget(self.header, 0, Qt.AlignmentFlag.AlignLeft)
        self.scroll = QScrollArea()
        self.scroll.setAccessibleName(tr("What works where"))
        # Every settings page keeps its scroll bar quiet until the reader scrolls or points at it.
        from list_rows import QuietScrollBar
        self.scroll.setVerticalScrollBar(QuietScrollBar(self.scroll))
        self.scroll.verticalScrollBar().setFixedWidth(16)
        self.scroll.verticalScrollBar().setAccessibleName(tr("What works where"))
        self.scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        document = QWidget()
        document.setMaximumWidth(PARITY_WIDTH)
        column = QVBoxLayout(document)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(12)
        self.comparison = Comparison()
        self.comparison.setMaximumWidth(PARITY_WIDTH)
        column.addWidget(self.comparison)
        self.platform_notes = QWidget()
        platform_layout = QVBoxLayout(self.platform_notes)
        platform_layout.setContentsMargins(0, 0, 0, 0)
        platform_layout.setSpacing(12)
        platform_layout.addWidget(widgets.label(tr("Platform-specific features"), "body", wrap=True))
        for note in support_matrix.PLATFORM_FEATURES:
            platform_layout.addWidget(widgets.label(tr(note), "note", wrap=True))
        column.addWidget(self.platform_notes)
        self.requirements_notes = QWidget()
        requirements_layout = QVBoxLayout(self.requirements_notes)
        requirements_layout.setContentsMargins(0, 0, 0, 0)
        requirements_layout.setSpacing(12)
        requirements_layout.addWidget(widgets.label(tr("Requirements and limits"), "body", wrap=True))
        for note in support_matrix.DEVICE_ONLY:
            requirements_layout.addWidget(widgets.label(tr(note), "note", wrap=True))
        column.addWidget(self.requirements_notes)
        self.scroll.setWidget(document)
        layout.addWidget(self.scroll, 1)
        self.scroll.verticalScrollBar().rangeChanged.connect(self._align_header)

    def _align_header(self, *_):
        if self._refitting:
            return
        self._refit_timer.stop()
        self._refitting = True
        try:
            if getattr(self, '_grouped', False) and hasattr(self, 'header_host'):
                # The scroll document has no ColumnFit; nested grouped rows need the
                # same actual-width floors as normal settings pages before alignment.
                widgets.fit_height_for_width(self.scroll.widget())
                values = self.comparison.rows[0][1][0].parentWidget()
                self.header.setFixedWidth(max(1, values.width()))
                x = values.mapTo(self.column, QPoint()).x() - self.header_host.mapTo(self.column, QPoint()).x()
                self.header.move(x, 0)
            else:
                self.header.setFixedWidth(min(self.scroll.viewport().width(), PARITY_WIDTH))
        finally:
            self._refitting = False

    def grouped(self):
        from grouped_settings import SectionPanel, OptionRow
        self._grouped = True
        self.title.setFont(theme.font(tokens.TYPE['page_title'], 600))
        self.header.grouped = True
        self.header.setProperty('vernier', 'plain')
        self.layout().setContentsMargins(28, 0, 28, 0)
        self.layout().insertStretch(0, 0)
        self.layout().addStretch(0)
        self.column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.column.layout().setContentsMargins(0, 26, 0, 16)
        layout = self.column.layout()
        title_row = layout.takeAt(0).layout()
        title_row.setParent(None)
        subtitle = widgets.take_widget(layout)
        page_header = QWidget()
        page_header.setProperty('vernier', 'plain')
        page_heading = QVBoxLayout(page_header)
        page_heading.setContentsMargins(0, 0, 0, 0)
        page_heading.setSpacing(round(tokens.GROUPED['subtitle_gap']))
        page_heading.addLayout(title_row)
        page_heading.addWidget(subtitle)
        layout.insertWidget(0, page_header)
        layout.setSpacing(round(tokens.GROUPED['section_gap']))
        index = layout.indexOf(self.header)
        layout.removeWidget(self.header)
        header_host = QWidget()
        self.header_host = header_host
        header_host.setProperty('vernier', 'module')
        header_host.setFixedHeight(self.header.height())
        self.header.setParent(header_host)
        self.header.show()
        layout.insertWidget(index, header_host)
        document = self.scroll.widget()
        document.setMaximumWidth(16777215)
        self.comparison.setMaximumWidth(16777215)
        layout = document.layout()
        self.comparison.grouped()
        self.grouped_panels = list(self.comparison.grouped_panels)
        for title, root in ((tr('Platform-specific features'), self.platform_notes),
                            (tr('Requirements and limits'), self.requirements_notes)):
            index = layout.indexOf(root)
            layout.removeWidget(root)
            root.setProperty('vernier', 'plain')
            root.layout().itemAt(0).widget().hide()
            panel = SectionPanel(title)
            panel.add(OptionRow(content=root))
            layout.insertWidget(index, panel)
            self.grouped_panels.append(panel)
        # A measured ancestor floor can contain a paragraph's LayoutRequest.
        for container in (document, *document.findChildren(QWidget)):
            if container.layout() is not None:
                container.installEventFilter(self)
        self.scroll.viewport().installEventFilter(self)
        self._align_header()

    @theme.qt_override
    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Type.LayoutRequest
                or (watched in (self.comparison, self.scroll.viewport()) and event.type() == QEvent.Type.Resize)):
            self._refit_timer.start(0)
        return super().eventFilter(watched, event)

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._align_header()
