"""Each page's most-changed settings, grouped by page, each with its own quick control and a way in."""

from PySide6.QtCore import QEvent, QObject, QPointF, QRect, QRectF, QSize, Qt, QSignalBlocker
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QApplication, QBoxLayout, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLineEdit, QMenu, QPushButton,
                               QSizePolicy, QStyleOptionViewItem, QVBoxLayout, QWidget)
from core import (crossing_state, feature_flags, node_mode, node_overview, overview,
                  peerlist, profiles, protocol)
from core.i18n import N_, tr, trn
import platform_parts
import theme
import tokens
import widgets
from grouped_settings import OptionRow, SectionPanel

ROW_HEIGHT = 34
# How far a link's fill reaches into its row's leading inset. Two pixels of the inset stay clear,
# so a fill never meets the row's border.
LINK_OVERHANG = 6
CARD_INSET = max(round(tokens.CARD_PADDING), 8)
# Where a card's words start once a link's fill hangs into its inset; every card keeps its words here.
WORDS_INSET = CARD_INSET - LINK_OVERHANG + tokens.STATE_PADDING[0]
ATTENTION_MAX = 320
NARROW_WIDTH = 550
PANEL_GAP = 8
RESPONSE_CARD_GAP = 12
HISTORY_AXIS_SPACE = 19
HISTORY_MIN_HEIGHT = 90
HISTORY_MAX_HEIGHT = 160
HISTORY_HEIGHT_DIVISOR = 4
NODE_TO_COMPUTERS_GAP = 12
CAPTION_ROUNDING = 2
PAIRED_MENUS = {'output': 'audio'}
# Summary fields whose words a quick section already shows, by the section that shows them.
REPEATED_BY = {'audio': 'audio', 'phones': 'mobile'}
# Narrowest summary card that keeps a title and a short value on one line each.
FIELD_WIDTH = 218


def _balanced_columns(count, columns, width):
    """Lay summary cards out without a part-filled last row where the width allows it."""
    across = min(4, max(1, int(width // FIELD_WIDTH)))
    if count <= across:
        return max(1, count)
    for candidate in range(min(columns, across), 1, -1):
        if count % candidate == 0:
            return candidate
    return 1


class _ResponsivePair(widgets.SideBySide):
    """Two rows beside each other while both hold their caption on one line beside their control;
    stacked otherwise, so a caption never wraps to keep a partner beside it."""

    def __init__(self, first, second, *, natural, threshold, gap=PANEL_GAP):
        super().__init__(first, second, gap=gap)
        self.natural = natural
        self.threshold = threshold

    def needed(self):
        # Every two-up group shares the centre gutter. Stack when either half cannot fit.
        return max(self.threshold, 2 * max(self.natural(self.first), self.natural(self.second)) + self.gap)

    @theme.qt_override
    def heightForWidth(self, width):
        if self.second.isHidden():
            return self._height(self.first, width)
        if width < self.needed():
            return sum(self._height(row, width) for row in (self.first, self.second)) + self.gap
        room = width - self.gap
        return max(self._height(self.first, room // 2), self._height(self.second, (room + 1) // 2))

    def refit(self):
        self._fit_direction()
        self.updateGeometry()

    @staticmethod
    def _height(row, width):
        return max(row.minimumHeight(), row.heightForWidth(width) if row.hasHeightForWidth() else row.sizeHint().height())


def history_height_for_width(width):
    """Scale the Response time plot height about 1:4 with width, clamped to 90..160 px."""
    return max(HISTORY_MIN_HEIGHT, min(HISTORY_MAX_HEIGHT, round(max(0, width) / HISTORY_HEIGHT_DIVISOR)))


class History(QWidget):
    def __init__(self):
        super().__init__()
        self.samples = []
        self.ages = []
        self.setFixedHeight(HISTORY_MIN_HEIGHT)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(tr('Response history'))

    @theme.qt_override
    def paintEvent(self, _event):
        if not self.samples:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = theme.font(theme.TYPE['small'])
        painter.setFont(font)
        metrics = QFontMetrics(font)
        ticks = overview.latency_scale(self.samples)
        caption = tr('{value} ms').format(value=f'{ticks[-1]:g}')
        left = metrics.horizontalAdvance(caption) + 9
        chart = QRectF(left, 10, max(1, self.width() - left - 12),
                       max(1, self.height() - HISTORY_AXIS_SPACE - metrics.height()))
        for index, tick in enumerate(ticks):
            y = chart.bottom() - index * chart.height() / (len(ticks) - 1)
            painter.setPen(QColor(theme.colour('edge')))
            painter.drawLine(QPointF(chart.left(), y), QPointF(chart.right(), y))
            if chart.height() >= 85 or index % 2 == 0:
                painter.setPen(QColor(theme.colour('ink_2')))
                painter.drawText(QRectF(0, y - metrics.height() / 2, left - 6, metrics.height()),
                                 Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                                 tr('{value} ms').format(value=f'{tick:g}'))
        labels = overview.latency_axis_labels()
        for index, label in enumerate(labels):
            x = chart.left() + index * chart.width() / (len(labels) - 1)
            painter.setPen(QColor(theme.colour('edge')))
            painter.drawLine(QPointF(x, chart.top()), QPointF(x, chart.bottom()))
            if self.width() < 300 and index not in (0, len(labels) - 1):
                continue
            width = metrics.horizontalAdvance(label) + 2
            dx = 0 if index == 0 else -width if index == len(labels) - 1 else -width / 2
            painter.setPen(QColor(theme.colour('ink_2')))
            painter.drawText(QRectF(x + dx, chart.bottom() + 4, width, metrics.height()),
                             Qt.AlignmentFlag.AlignCenter, label)
        values = self.samples

        def position(value):
            return chart.bottom() - value / ticks[-1] * chart.height()

        average = position(sum(values) / len(values))
        painter.setPen(QPen(QColor(theme.colour('ink_3')), 1, Qt.PenStyle.DashLine))
        painter.drawLine(QPointF(chart.left(), average), QPointF(chart.right(), average))
        points = QPolygonF([QPointF(chart.right() - chart.width() * age / overview.LATENCY_SECONDS,
                                   position(value)) for value, age in zip(values, self.ages)])
        colour = QColor(theme.colour('signal'))
        painter.setPen(QPen(colour, 2))
        if len(points) > 1:
            painter.drawPolyline(points)
        painter.setBrush(colour)
        painter.drawEllipse(points[-1], 2.5, 2.5)


class _Link(widgets.HighlightButton):
    """A way into a page or setting: a fill while the pointer is over it."""

    def __init__(self):
        super().__init__()
        self.setProperty('overview_link', True)

    @theme.qt_override
    def hideEvent(self, event):
        self.set_hovered(False)
        super().hideEvent(event)


class _OverviewChoice(QComboBox):
    @theme.qt_override
    def sizeHint(self):
        # QComboBox's own hint falls short of the style sheet's padding and arrow box, so a menu
        # with free row width still elided its value. Ask for the longest item whole instead.
        hint = super().sizeHint()
        captions = [self.itemText(index) for index in range(self.count())]
        # The paint elides on the text's fractional advance; the measure rounds it to whole pixels.
        whole = widgets.combo_caption_width(self, captions) + CAPTION_ROUNDING
        hint.setWidth(min(self.maximumWidth(), max(hint.width(), whole)))
        return hint

    @theme.qt_override
    def showPopup(self):
        # Qt estimates the popup from the closed field's chrome. The popup delegate has its own
        # checkmark gutter and row padding, and needs the text width to size that row.
        view = self.view()
        option = QStyleOptionViewItem()
        view.initViewItemOption(option)
        model, column, root = self.model(), self.modelColumn(), self.rootModelIndex()
        metrics = self.fontMetrics()
        widest = 0
        for row in range(self.count()):
            title = self.itemText(row)
            text_width = max(metrics.horizontalAdvance(title), metrics.boundingRect(title).right() + 1)
            option.rect = QRect(0, 0, text_width, metrics.height())
            index = model.index(row, column, root)
            widest = max(widest, view.itemDelegate().sizeHint(option, index).width())
        margins = view.contentsMargins()
        width = widest + margins.left() + margins.right() + tokens.STATE_PADDING[0]
        view.setMinimumWidth(min(width, self.screen().availableGeometry().width()))
        super().showPopup()

    @theme.qt_override
    def paintEvent(self, event):
        if not widgets.paint_elided_choice(self):
            super().paintEvent(event)


class _Indent(QWidget):
    """Holds one label `inset` px in from its column and shows only while the label does, so an
    empty label adds no spacing to its column."""

    def __init__(self, label, inset):
        super().__init__()
        self.setProperty('vernier', 'plain')
        line = QHBoxLayout(self)
        line.setContentsMargins(inset, 0, 0, 0)
        line.setSpacing(0)
        line.addWidget(label)
        line.addStretch()
        self.label = label
        widgets.set_visible(self, not label.isHidden())
        label.installEventFilter(self)

    @theme.qt_override
    def eventFilter(self, watched, event):
        if watched is self.label:
            if event.type() == QEvent.Type.ParentChange and self.label.parentWidget() is not self:
                # Moved to a row of its own: this holder is left empty for good.
                self.label.removeEventFilter(self)
                self.hide()
            elif event.type() in (QEvent.Type.ShowToParent, QEvent.Type.HideToParent):
                self.setVisible(event.type() == QEvent.Type.ShowToParent)
        return False


def _indent(layout, label, inset):
    index = layout.indexOf(label)
    layout.removeWidget(label)
    holder = _Indent(label, inset)
    layout.insertWidget(index, holder)
    return holder


# With "settings" on the end a link no longer fits beside its setting, so the cards grow past the
# window and the input menu drops to its own line. The tooltip keeps the full wording.
SHORT_LINKS = {
    'crossing': N_('Open Crossing'),
    'input': N_('Open Keys & mouse'),
    'animation': N_('Open Design'),
    'shuffle': N_('Open Design'),
    'send': N_('Open Transfers'),
    'receive': N_('Open Transfers'),
    'files': N_('Open Transfers'),
}


class _QuickCaption(QWidget):
    """Keep the setting and its link on one line when both fit."""

    def __init__(self, title, link, inset):
        super().__init__()
        self.title = title
        self.link = link
        self.setProperty('vernier', 'plain')
        self.line = QBoxLayout(QBoxLayout.Direction.TopToBottom, self)
        self.line.setContentsMargins(0, 0, 0, 0)
        self.line.setSpacing(0)
        caption = _Indent(title, inset)
        caption.layout().setAlignment(title, Qt.AlignmentFlag.AlignVCenter)
        self.line.addWidget(caption, 1)
        self.line.addWidget(link, 0, Qt.AlignmentFlag.AlignLeft)
        self.inset = inset

    def stacked_width(self):
        """The room the wider of the two needs, with the link under the setting."""
        words = self.title.fontMetrics().horizontalAdvance(self.title.text()) + 1
        return max(words + self.inset, self.link.sizeHint().width())

    @theme.qt_override
    def sizeHint(self):
        # The row keeps its control beside the pair whenever the link can go under the setting.
        return QSize(self.stacked_width(), super().sizeHint().height())

    def _arrange(self, width):
        words = self.title.fontMetrics().horizontalAdvance(self.title.text()) + 1
        needed = words + self.inset + self.link.sizeHint().width()
        direction = (QBoxLayout.Direction.LeftToRight if width >= needed
                     else QBoxLayout.Direction.TopToBottom)
        if self.line.direction() != direction:
            self.line.setDirection(direction)

    @theme.qt_override
    def resizeEvent(self, event):
        self._arrange(event.size().width())
        super().resizeEvent(event)

    @theme.qt_override
    def event(self, event):
        # A new caption ("On · Paused") can change what fits without changing the width.
        if event.type() == QEvent.Type.LayoutRequest:
            self._arrange(self.width())
        return super().event(event)


def _hang(row, link):
    """Let a link's fill use the row's leading inset, so its words keep the inset's position, and
    line the description up with the words rather than with the fill's edge."""
    margins = row.line.contentsMargins()
    edge = max(0, margins.left() - LINK_OVERHANG)
    row.line.setContentsMargins(edge, margins.top(), margins.right(), margins.bottom())
    row.line.setAlignment(row.reading, Qt.AlignmentFlag.AlignVCenter)
    words = link.content.contentsMargins().left()
    _indent(row.reading, row.description, words)
    return edge + words


def _wrapped(text, role='body'):
    label = widgets.label(text, role, wrap=True)
    label.setMinimumWidth(0)
    label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
    return label


class OverviewPage(QObject):
    def __init__(self, owner, layout):
        super().__init__(owner)
        self.owner = owner
        self.rows, self.values, self.controls, self.links, self.reasons = {}, {}, {}, {}, {}
        self.groups, self.headings, self.captions = {}, {}, {}
        self.pairs = {}
        self.menu_widths = {}
        self.compact = False
        self.narrow = False
        self._audio_available = False
        self._fit_size = (0, 0)
        self._section_keys = ()
        self._field_keys = ()
        self._field_data = ()
        self.peer_id = None
        self.latency = overview.LatencyLog()
        self._sample_identity = None
        self.error = ''
        self._error_group = None
        self._attention_reason = ''
        self._attention_is_input = False
        self._audio_reason = ('', '', False)
        layout.setSpacing(overview.SECTION_GAP)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setContentsMargins(0, round(tokens.CARD_PADDING), 0, 0)
        layout.parentWidget().setProperty('grouped_page', True)
        layout.parentWidget().setProperty('overview_page', True)
        layout.parentWidget().setProperty('content_max', 16777215)
        layout.parentWidget().overview_controller = self
        self.layout = layout
        self.attention_link, self.attention_text, self.attention_chevron = self.text_link('', 'readiness')
        self.attention_link.setObjectName('overview-readiness')
        self.attention_link.setProperty('overview_attention', True)
        self.attention = self.attention_link
        self.rows['readiness'] = self.attention_link
        self.attention.hide()
        self.header = widgets.take_widget(layout)
        self.owner.page_subtitles['overview'].hide()
        header_line = self.header.layout()
        # The page title is twice the profile label's size; 8 px pressed the two together.
        header_line.setSpacing(12)
        self.groups['profile'] = self._profile()
        header_line.addWidget(self.groups['profile'], 1, Qt.AlignmentFlag.AlignVCenter)
        header_line.addWidget(self.attention, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.header)
        self._build_node(layout)
        self.panel = QWidget()
        self.panel.setProperty('vernier', 'plain')
        sections = QVBoxLayout(self.panel)
        # Add only the gap beyond page spacing between the Node and Computers cards.
        sections.setContentsMargins(0, NODE_TO_COMPUTERS_GAP - overview.SECTION_GAP, 0, 0)
        sections.setSpacing(PANEL_GAP)
        self.fields = QWidget(self.panel)
        self.field_grid = QGridLayout(self.fields)
        self.field_grid.setContentsMargins(0, 0, 0, 0)
        self.field_grid.setSpacing(8)
        self.live_fields = {}
        self.quick = QWidget(self.panel)
        self.quick_grid = QGridLayout(self.quick)
        self.quick_grid.setContentsMargins(0, 0, 0, 0)
        self.quick_grid.setHorizontalSpacing(PANEL_GAP)
        for group, name, rows in overview.GROUPS:
            card = self._connection(group) if group == 'computers' else self._group(group, name, rows)
            card.setParent(self.panel if group == 'computers' else self.quick)
            if group != 'computers':
                # The grid allocates equal columns. Each card wraps its own content to fit.
                policy = card.sizePolicy()
                policy.setHorizontalPolicy(QSizePolicy.Policy.Ignored)
                card.setSizePolicy(policy)
                card.layout().setAlignment(Qt.AlignmentFlag(0))
                card.layout().setStretchFactor(card.body, 1)
            self.groups[group] = card
        self.connection = self.groups['computers']
        self.audio_status = _wrapped('', 'note')
        self.audio_status.setObjectName('overview-audio-status')
        inset = round(tokens.CARD_PADDING)
        self.audio_status.setContentsMargins(inset, 0, inset, 0)
        self.audio_status.hide()
        sections.addWidget(self.connection)
        sections.addWidget(self.audio_status)
        sections.addSpacing(RESPONSE_CARD_GAP - PANEL_GAP)
        sections.addWidget(self.fields)
        sections.addWidget(self.quick)
        # Spare page height stays below the cards: handed to the grids it stretched one-row
        # cards to twice their content with empty space under the control.
        for part in (self.fields, self.quick):
            part.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        sections.addStretch(1)
        layout.addWidget(self.panel)
        self.message = _wrapped('')
        self.message.setMinimumHeight(0)
        inset = round(tokens.GROUPED['option_inset'])
        self.message.setContentsMargins(inset, 0, inset, round(tokens.GROUPED['option_padding_win']))
        layout.addWidget(self.message)
        self.groups['mobile'].setVisible(feature_flags.PHONE_FEATURES)
        self.groups['audio'].hide()
        for key in PAIRED_MENUS:
            self.rows[key].installEventFilter(self)

    @theme.qt_override
    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.Resize:
            for key in PAIRED_MENUS:
                if watched is self.rows[key]:
                    self._constrain_menu(key, event.size().width())
        return super().eventFilter(watched, event)

    # Building

    def _profile(self):
        section = QWidget()
        section.setProperty('vernier', 'plain')
        section.setObjectName('overview-group-profile')
        body = QVBoxLayout(section)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        row = QWidget()
        row.setProperty('balanced_value_well', True)
        row.setProperty('vernier', 'plain')
        row.setObjectName('overview-row-profile')
        actions = QHBoxLayout(row)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(6)
        actions.addStretch(1)
        line = self.profile_controls = QHBoxLayout()
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(6)
        words = QVBoxLayout()
        words.setContentsMargins(0, 0, 0, 0)
        words.setSpacing(0)
        title = widgets.label(tr('Profile'), 'grouped-section')
        title.setStyleSheet(f"font-size: {tokens.TYPE['option']}px")
        title.setObjectName('overview-heading-profile')
        self.headings['profile'] = title
        words.addWidget(title)
        self.profile_scope = widgets.label(tr('All settings'), 'note')
        words.addWidget(self.profile_scope)
        line.addLayout(words)
        choice = _OverviewChoice()
        choice.setObjectName('overview-control-profile')
        choice.setAccessibleName(tr('Profile'))
        choice.setAccessibleDescription(tr('Applies to all settings'))
        choice.setMinimumWidth(96)
        choice.setMaximumWidth(160)
        choice.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        choice.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        choice.activated.connect(lambda index: self.change('profile', choice.itemData(index)))
        self.controls['profile'] = choice
        line.addWidget(choice)
        self.profile_manage = widgets.ActionButton(tr('Manage profiles'))
        self.profile_manage.setProperty('vernier', 'small')
        self.profile_manage.setObjectName('overview-profile-manage')
        theme.keep_width_floor(self.profile_manage, lambda: self.profile_manage.sizeHint().width())
        self.profile_manage.clicked.connect(self._show_profile_menu)
        # The profile controls end on the page's right edge, as the Node and Computers controls
        # below do; a trailing stretch left them stranded halfway across a wide header.
        line.addWidget(self.profile_manage, 0, Qt.AlignmentFlag.AlignVCenter)
        actions.addLayout(line)
        self.rows['profile'] = row
        body.addWidget(row)
        self.profile_name_row = QWidget()
        self.profile_name_row.setObjectName('overview-profile-name-row')
        self.profile_name_row.setProperty('vernier', 'plain')
        name_line = QHBoxLayout(self.profile_name_row)
        name_line.setContentsMargins(0, 2, 0, 2)
        self.profile_name = QLineEdit()
        self.profile_name.setObjectName('overview-profile-name')
        self.profile_name.setAccessibleName(tr('Profile name'))
        self.profile_name.setMaxLength(32)
        self.profile_name.returnPressed.connect(self._save_profile_name)
        name_label = _wrapped(tr('Profile name'))
        name_label.setBuddy(self.profile_name)
        name_line.addWidget(name_label)
        name_line.addWidget(self.profile_name, 1)
        self.profile_save = widgets.ActionButton(tr('Create profile'))
        self.profile_save.clicked.connect(self._save_profile_name)
        name_line.addWidget(self.profile_save)
        cancel = widgets.ActionButton(tr('Cancel'))
        cancel.clicked.connect(self.profile_name_row.hide)
        name_line.addWidget(cancel)
        self.profile_name_row.hide()
        body.addWidget(self.profile_name_row)
        self.profile_note = _wrapped('')
        self.profile_note.setProperty('vernier', 'note-amber')
        self.profile_note.hide()
        body.addWidget(self.profile_note)
        return section

    def text_link(self, caption, key):
        button = _Link()
        button.setMinimumHeight(30)
        line = button.content
        words = _wrapped(caption)
        # One line whenever the row holds it; the words wrap only when the row is truly full.
        words.one_line_hint = True
        words.setFont(theme.font(theme.TYPE['body'], 600))
        words.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
        words.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        line.addWidget(words)
        arrow = widgets.label('›', 'overview-chevron')
        arrow.setFont(theme.font(theme.TYPE['body'] + 3, 700))
        arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
        arrow.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        arrow.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        line.addWidget(arrow)
        button.setAccessibleName(caption + ' ›')
        button.setAccessibleDescription(tr('Open this setting'))
        button.clicked.connect(lambda: self.open_key(key))
        return button, words, arrow

    def _card(self, group, name):
        card = SectionPanel(tr(name), compact=True)
        card.setObjectName('overview-group-' + group)
        card.title.setObjectName('overview-heading-' + group)
        self.headings[group] = card.title
        return card

    def _group(self, group, name, rows):
        card = self._card(group, name)
        paired = overview.PAIRED_ROWS.get(group, ())
        pending = []
        for key, caption, kind in rows:
            actions = QWidget()
            actions.setProperty('vernier', 'plain')
            line = QHBoxLayout(actions)
            line.setContentsMargins(0, 0, 0, 0)
            line.setSpacing(4)
            if kind == 'link':
                control = None
            elif kind == 'switch':
                control = widgets.Switch('')
                control.setTristate(False)
                control.toggled.connect(lambda on, key=key: self.change(key, bool(on)))
                control.setFixedWidth(control.minimumSizeHint().width())
                control.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
                line.addWidget(control)
            else:
                if kind == 'menu':
                    control = _OverviewChoice()
                    control.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
                    control.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
                    control.setMaximumWidth(160 if key in PAIRED_MENUS else 280)
                    control.currentIndexChanged.connect(
                        lambda index, key=key: self.change(key, self.controls[key].itemData(index)))
                else:
                    value = _wrapped('')
                    value.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
                    self.values['mobile'] = value
                    control = widgets.ActionButton(tr('Pair a phone'))
                    control.clicked.connect(lambda: self.change('phones', True))
                line.addWidget(control)
            if control is not None:
                control.setObjectName('overview-control-' + key)
                control.setAccessibleName(tr(caption))
                control.setAccessibleDescription(tr('This computer'))
            explicit_link = (SHORT_LINKS.get(key) or overview.QUICK_LINKS.get(key)) if control is not None else None
            link, words, _ = self.text_link(tr(explicit_link or caption), key)
            if not explicit_link and key in PAIRED_MENUS:
                # The caption needs its full width to stay on one line with the chevron.
                words.setWordWrap(False)
            link.setObjectName('overview-link-' + key)
            if key in SHORT_LINKS:
                link.setToolTip(tr(overview.QUICK_LINKS[key]))
            title = _wrapped(tr(caption), 'grouped-option') if explicit_link else words
            if explicit_link:
                title.setWordWrap(True)
                title.one_line_hint = True
                title.setFont(theme.font(theme.TYPE['body'], 600))
            caption_block = (_QuickCaption(title, link, link.content.contentsMargins().left())
                             if explicit_link else link if control is None else None)
            row = OptionRow(control=actions if control is not None else None, row_height=ROW_HEIGHT, padding=0,
                            child=control is None,
                            reading_minimum=54, inline_spacing=4,
                            stacked_spacing=0 if key in PAIRED_MENUS else None,
                            compact=True, caption=caption_block)
            words_inset = _hang(row, link)
            if control is None:
                row.reading.setAlignment(link, Qt.AlignmentFlag.AlignLeft)
            elif not explicit_link:
                row.reading.insertWidget(0, link, 0, Qt.AlignmentFlag.AlignLeft)
            row.setObjectName('overview-row-' + key)
            if isinstance(control, QComboBox) and not explicit_link:
                words.setBuddy(control)
            if key in paired:
                pending.append(row)
                if key == paired[-1]:
                    threshold = 350 if group == 'design' else 310
                    pair = _ResponsivePair(*pending, natural=self._natural_width, threshold=threshold)
                    if group == 'audio':
                        # A stacked output menu must not stretch the routing row beside it.
                        for audio_row in pending:
                            pair.layout().setAlignment(audio_row, Qt.AlignmentFlag.AlignTop)
                    self.pairs[group] = pair
                    card.body.addWidget(pair)
                    card.rows.extend(pending)
            else:
                card.add(row)
            if key == 'phones':
                row.reading.addWidget(_Indent(self.values['mobile'], link.content.contentsMargins().left()))
            self.captions[key] = title
            self.rows[key], self.links[key], self.reasons[key] = row, link, row.description
            if control is not None:
                self.controls[key] = control
        if group == 'audio':
            reason = OptionRow(content=self.reasons['audio'], padding=2)
            # The warning's words line up with the captions above it. The holder is reached through
            # the label, not itemAt(): a layout item's wrapper outlives the item Qt frees later,
            # and Shiboken then hands that stale wrapper back for a new object at the same address.
            holder = self.reasons['audio'].parentWidget().layout()
            margins = holder.contentsMargins()
            holder.setContentsMargins(words_inset, margins.top(), margins.right(), margins.bottom())
            card.add(reason)
        return card

    def _natural_width(self, row):
        """The width a row needs for its caption on one line beside its control."""
        key = next(key for key, value in self.rows.items() if value is row)
        margins = row.line.contentsMargins()
        control = self.controls[key]
        control_width = self.menu_widths.get(key) or control.sizeHint().width()
        caption = row.caption.stacked_width() if row.caption is not None else self.links[key].sizeHint().width()
        return margins.left() + margins.right() + row.inline_spacing + caption + control_width

    def _connection(self, group):
        card = QFrame()
        card.setProperty('vernier', 'module')
        card.setProperty('balanced_value_well', True)
        card.setObjectName('overview-group-' + group)
        column = QVBoxLayout(card)
        # The link's fill hangs into the card's inset; every other part keeps its words on the
        # link's words.
        words_inset = WORDS_INSET - (CARD_INSET - LINK_OVERHANG)
        column.setContentsMargins(CARD_INSET - LINK_OVERHANG, round(tokens.GROUPED["title_gap"]), CARD_INSET, 4)
        column.setSpacing(2)
        title = _wrapped(tr('Response time'), 'heading')
        title.setFont(theme.font(theme.TYPE['body'], 600))
        title.setObjectName('overview-heading-' + group)
        card.title = title
        self.headings[group] = title
        column.addWidget(_Indent(title, words_inset))
        column.addSpacing(4)
        status_panel = QWidget()
        status_panel.setProperty('vernier', 'plain')
        inner = QVBoxLayout(status_panel)
        inner.setContentsMargins(words_inset, 0, 0, 0)
        inner.setSpacing(0)
        self.identity = widgets.ElidingLabel()
        self.identity.setProperty('vernier', 'body')
        self.identity.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.identity.setProperty('overview_caption', True)
        identity_line = QHBoxLayout()
        identity_line.setContentsMargins(0, 0, 0, 0)
        identity_line.setSpacing(8)
        identity_line.addWidget(self.identity, 1)
        self.endpoint = widgets.ElidingLabel()
        self.endpoint.setFont(theme.font(theme.TYPE['body']))
        identity_line.addWidget(self.endpoint)
        inner.addLayout(identity_line)
        self.connection_status = QWidget()
        self.connection_status.setProperty('vernier', 'plain')
        status_line = QHBoxLayout(self.connection_status)
        status_line.setContentsMargins(0, 0, 0, 0)
        status_line.setSpacing(6)
        self.delay = widgets.ElidingLabel(tr('Not measured'))
        self.delay.setProperty('vernier', 'body')
        self.delay.setFont(theme.font(theme.TYPE['body'], 600))
        theme.keep_width_floor(self.delay, lambda: self.delay.fontMetrics().horizontalAdvance(tr('Not measured')) + 2)
        self.delay.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Preferred)
        status_line.addWidget(self.delay)
        inner.addWidget(self.connection_status)
        metrics = QWidget()
        metrics.setProperty('vernier', 'plain')
        fields_line = QHBoxLayout(metrics)
        fields_line.setContentsMargins(0, 0, 0, 0)
        fields_line.setSpacing(12)
        self.latency_fields = {}
        for key in overview.LATENCY_FIELDS:
            field = widgets.label('', 'body')
            field.setObjectName('overview-latency-' + key)
            fields_line.addWidget(field)
            self.latency_fields[key] = field
            field.hide()
        fields_line.addStretch()
        metrics.hide()
        status_line.addWidget(metrics, 1)
        self.connection_metrics = metrics
        self.connection_link, self.connection_words, _ = self.text_link(tr('Connection details'), 'connection')
        self.connection_link.setObjectName('overview-computers-connection')
        actions = QWidget()
        actions.setProperty('vernier', 'plain')
        line = QHBoxLayout(actions)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(8)
        self.pair = widgets.ActionButton(tr('Pair another computer'))
        self.pair.setObjectName('overview-control-pair')
        self.pair.clicked.connect(lambda: self.open('computers', 'pairing'))
        # As tall as every other button; the row's spare height stretched it to 46 px.
        self.pair.setSizePolicy(self.pair.sizePolicy().horizontalPolicy(), QSizePolicy.Policy.Fixed)
        line.addWidget(self.pair, 0, Qt.AlignmentFlag.AlignVCenter)
        action_row = OptionRow(control=actions, row_height=ROW_HEIGHT, padding=0,
                               reading_minimum=40, compact=True)
        action_row.setProperty('vernier', 'plain')
        action_row.setProperty('grouped', None)
        action_row.line.setContentsMargins(0, 0, 0, 0)
        action_row.reading.insertWidget(0, self.connection_link, 0, Qt.AlignmentFlag.AlignLeft)
        action_row.line.setAlignment(action_row.reading, Qt.AlignmentFlag.AlignVCenter)
        action_row.setObjectName('overview-row-computers')
        self.history = History()
        self.history.setObjectName('overview-latency-chart')
        self.history.setMinimumWidth(overview.LATENCY_GRAPH_MIN)
        self.history.hide()
        column.addWidget(action_row)
        column.addWidget(status_panel)
        chart = QHBoxLayout()
        chart.setContentsMargins(words_inset, 0, WORDS_INSET - CARD_INSET, 0)
        chart.addWidget(self.history)
        column.addLayout(chart)
        card.rows = [action_row]
        self.rows['computers'] = action_row
        self.values['computers'] = self.identity
        self.links['computers'] = self.connection_link
        return card

    def _build_node(self, layout):
        node = self.node_card = QFrame()
        node.setProperty('vernier', 'module')
        node.setProperty('balanced_value_well', True)
        column = QVBoxLayout(node)
        column.setContentsMargins(WORDS_INSET, 4, CARD_INSET, 4)
        column.setSpacing(2)
        row = QHBoxLayout()
        row.setSpacing(12)
        self.node_switch = widgets.Switch(tr('Node mode'))
        self.node_switch.setObjectName('overview-control-node')
        self.node_switch.setEnabled(False)
        self.node_switch.clicked.connect(self.change_node)
        row.addWidget(self.node_switch, 1)
        self.node_policy = widgets.ElidingActionButton(tr('Manage selected computer'))
        self.node_policy.setObjectName('overview-node-policy')
        self.node_policy.setMaximumWidth(16777215)
        self.node_policy.clicked.connect(lambda: self.owner._open_node_parent_policy(self._node_peer))
        # Nothing to manage until the first refresh loads the Node state and its computer.
        self._node_peer = None
        self._node_state = node_overview.SwitchState(tr('Node mode'))
        self.node_policy.setVisible(False)
        row.addWidget(self.node_policy)
        column.addLayout(row)
        self.node_status = _wrapped('', 'note')
        self.node_status.setMaximumWidth(node.maximumWidth())
        column.addWidget(self.node_status)
        layout.addWidget(node)

    def change_node(self, enabled):
        session = getattr(self.owner, 'node_session', None)
        try:
            if node_overview.change(session, self._node_state, enabled):
                self.refresh()
                self.owner._restart_for_node_mode()
                return
        except (OSError, ValueError, RuntimeError):
            self.error = tr('The change could not be saved. Try again here.')
            self._error_group = None
            # A Node fault belongs with the page.
            self.layout.addWidget(self.message)
        self.refresh()

    def refresh_node(self, settings, peer_id):
        self._node_peer = peer_id or next((peer['id'] for peer in peerlist.desktops(settings.get('peers', []))), None)
        session = getattr(self.owner, 'node_session', None)
        try:
            state = node_overview.snapshot(session, settings, self._node_peer)
        except (OSError, ValueError, RuntimeError):
            state = node_overview.SwitchState(tr('Node mode'), tr('Unavailable'))
        self._node_state = state
        self.node_switch.setText(self.owner._shown(state.caption))
        self.node_switch.setChecked(state.checked)
        self.node_switch.setEnabled(state.enabled)
        if state.manage:
            self.node_policy.set_full_text(overview.node_policy_label(
                dict(settings, hide_addresses=self.owner._hide_addresses()), self._node_peer))
        self.node_policy.setVisible(state.manage)
        self.node_status.setText(self.owner._shown(state.status))
        for link in self.links.values():
            link.setEnabled(not state.checked)
        self.attention_link.setEnabled(not state.checked)
        self.pair.setEnabled(not state.checked)
        self.controls['phones'].setEnabled(not state.checked)
        if state.checked:
            for control in self.controls.values():
                control.setEnabled(False)

    def record_response(self, response, *, measurement=True):
        _, milliseconds, connected = response
        peer = getattr(self.owner, '_response_peer_id', None)
        if peer != self._sample_identity or not connected:
            self.latency.clear()
            self._sample_identity = peer
        if measurement and milliseconds is not None and connected:
            self.latency.append(float(milliseconds))

    def fit(self, width, height):
        self._fit_size = (width, height)
        self._show_attention()
        minimum_height = self.owner.height() <= self.owner.minimumHeight() and self.owner._ui_zoom <= 1
        compact = minimum_height or height < overview.COMPACT_HEIGHT
        layout_changed = compact != self.compact
        narrow_changed = (width < NARROW_WIDTH) != self.narrow
        self.compact = compact
        self.narrow = width < NARROW_WIDTH
        # Narrow cards need the full row for the caption and translated menu values.
        reading_column = self.narrow or 1050 <= height < 1500
        columns = 1 if reading_column else overview.section_columns(width, compact=True)
        input_choice = self.controls['input']
        input_caption = self.rows['input'].caption
        # A card must hold the wider of the setting and its menu; the menu may sit under the setting.
        input_column = (max(input_caption.stacked_width(), input_choice.minimumWidth())
                        + 2 * round(tokens.CARD_PADDING))
        columns = min(columns, max(1, (width + PANEL_GAP) // (input_column + PANEL_GAP)))
        base_gap = PANEL_GAP // 2 if columns > 1 and height < 800 else PANEL_GAP
        vertical_gap = base_gap + round(max(0, min(40, (height - 800) * 40 / 496)))
        self.panel.layout().setSpacing(max(PANEL_GAP, vertical_gap))
        self.field_grid.setVerticalSpacing(vertical_gap)
        # One short column closes its cards up, so the Audio card still starts above the fold.
        self.quick_grid.setVerticalSpacing(3 if columns == 1 and height < 800
                                           else max(base_gap, vertical_gap - 2))
        # Keep the compact Node session focused on the connection; desktop settings can scroll.
        context_only = minimum_height and self._node_state.checked
        keys = tuple(key for key in self.groups if key not in ('profile', 'computers')
                     and (key == self._error_group or not context_only)
                     and (key != 'mobile' or feature_flags.PHONE_FEATURES)
                     and (key != 'audio' or self._audio_available))
        cards_changed = (columns, keys) != self._section_keys
        if cards_changed:
            self._section_keys = (columns, keys)
            self._fit_quick_cards(keys, columns)
        self._fit_fields(width, height)
        self._fit_connection(width)
        # The input menu's place depends on the face too, which can change at the same width.
        self.rows['input'].reflow()
        if minimum_height:
            self.connection_metrics.hide()
        if layout_changed:
            widgets.retire_fit_minima(self.panel)
        if layout_changed or narrow_changed or cards_changed:
            self._show_audio_reason(*self._audio_reason)
        self.layout.invalidate()
        if not self.history.samples:
            return
        chart_width = max(overview.LATENCY_GRAPH_MIN, width - 2 * WORDS_INSET)
        desired = history_height_for_width(chart_width)
        if self.history.height() != desired:
            self.history.setFixedHeight(desired)

    def tab_layout(self):
        # Only the quick cards and the header's actions can change tab order.
        return self._section_keys, self.groups['profile'].parentWidget(), self.attention.parentWidget()

    def tab_child_order(self):
        return {self.quick: tuple(self.groups[key] for key in self._section_keys[1])}

    def _fit_quick_cards(self, keys, columns):
        for key, card in self.groups.items():
            if key in ('profile', 'computers'):
                continue
            self.quick_grid.removeWidget(card)
            card.setVisible(key in keys)
        for index in range(max(columns, self.quick_grid.columnCount())):
            self.quick_grid.setColumnStretch(index, int(index < columns))
        for index, key in enumerate(keys):
            row, column = divmod(index, columns)
            span = overview.section_span(index, len(keys), columns)
            self.quick_grid.addWidget(self.groups[key], row, column, 1, span)
        self.quick.setVisible(bool(keys))

    @staticmethod
    def _grid(layout, widgets_by_key, keys, columns):
        for key, widget in widgets_by_key.items():
            layout.removeWidget(widget)
            widget.setVisible(key in keys)
        for column in range(layout.columnCount()):
            layout.setColumnStretch(column, 0)
        for index, key in enumerate(keys):
            layout.addWidget(widgets_by_key[key], index // columns, index % columns)
        for column in range(columns):
            layout.setColumnStretch(column, 1)

    def _fit_fields(self, width, height):
        columns, count = overview.field_capacity(width, height)
        # A fact shows once: a summary card for a section already on screen repeated its words
        # (the paired-phone count under Mobile, the audio warning under Audio).
        shown = set(self._section_keys[1]) if self._section_keys else set()
        fields = [field for field in self._field_data if REPEATED_BY.get(field[0]) not in shown][:count]
        columns = _balanced_columns(len(fields), columns, width)
        keys = tuple(key for key, _, _ in fields)
        for key, title, value in fields:
            if key not in self.live_fields:
                card = QFrame(self.fields)
                card.setProperty('vernier', 'module')
                card.setObjectName('overview-field-' + key)
                stack = QVBoxLayout(card)
                stack.setContentsMargins(round(tokens.CARD_PADDING), 7,
                                          round(tokens.CARD_PADDING), 7)
                stack.setSpacing(3)
                stack.addWidget(widgets.label(title, 'note', wrap=True))
                card.value = widgets.ElidingLabel()
                card.value.setProperty('vernier', 'body')
                stack.addWidget(card.value)
                self.live_fields[key] = card
            self.text(self.live_fields[key].value, value)
        if (columns, keys) != self._field_keys:
            self._field_keys = (columns, keys)
            self._grid(self.field_grid, self.live_fields, keys, columns)
        self.fields.setVisible(bool(keys))

    # Actions

    def _profile_menu(self):
        choice = self.controls['profile']
        active = choice.currentData()
        menu = QMenu(self.profile_manage)
        menu.addAction(tr('New profile…'), lambda: self._ask_profile_name())
        rename = menu.addAction(tr('Rename “{name}”…').format(name=choice.currentText()),
                                lambda: self._ask_profile_name(active))
        rename.setEnabled(any(entry['id'] == active for entry in profiles.profile_list(self.owner._profile_settings())))
        delete = menu.addMenu(tr('Delete…'))
        for index in range(choice.count()):
            key = choice.itemData(index)
            if key != active:
                delete.addAction(choice.itemText(index),
                                 lambda key=key: self._profile_change(crossing_state.remove_profile, key))
        delete.menuAction().setEnabled(bool(delete.actions()))
        return menu

    def _show_profile_menu(self):
        self.set_profile_error('')
        menu = self._profile_menu()
        menu.aboutToHide.connect(menu.deleteLater)
        menu.popup(self.profile_manage.mapToGlobal(self.profile_manage.rect().bottomLeft()))

    def _ask_profile_name(self, profile_id=None):
        self._profile_naming = profile_id
        held = next((item for item in profiles.profile_list(self.owner._profile_settings())
                     if item['id'] == profile_id), None)
        self.profile_name.setText(held['name'] if held else '')
        self.profile_save.setText(tr('Create profile') if profile_id is None else tr('Save'))
        self.profile_name_row.show()
        self.profile_name.setFocus()
        self.profile_name.selectAll()

    def _save_profile_name(self):
        name = self.profile_name.text()
        profile_id = self._profile_naming
        if profile_id is None:
            saved = self._profile_change(crossing_state.new_profile, name)
        else:
            saved = self._profile_change(crossing_state.rename_profile, profile_id, name)
        if saved:
            self.profile_name_row.hide()

    def _profile_change(self, event, *args):
        if node_mode.runtime_role(self.owner._profile_settings()) != 'full':
            return False
        self.set_profile_error('')
        saved = self.owner._profile_event(event, *args)
        if not saved and not self.profile_note.text():
            self.set_profile_error(tr('The setting could not be saved. Try again.'))
        self.refresh()
        return saved

    def set_profile_error(self, message):
        self.profile_note.setText(message)
        self.profile_note.setVisible(bool(message))

    def open_key(self, key):
        if key == 'connection':
            self.open('computers', 'connection')
            return
        self.open(*overview.DESTINATIONS[key])

    def open(self, page, section=None):
        defaults = {'crossing': 'map', 'features': 'input-mode', 'design': 'on-screen',
                    'transfers': 'clipboard', 'audio': 'routing-status', 'computers': 'paired',
                    'mobile': 'phones', 'readiness': 'permissions', 'app': 'this-window', 'advanced': 'connection'}
        context = {'peer': protocol.id_text(self.peer_id)} if page == 'computers' and section == 'connection' and self.peer_id else {}
        if page == 'design' and section in ('on-screen', 'shuffle'):
            context['moment'] = 'crossing'
        self.owner.settings_filter.navigate(page, section or defaults.get(page), **context)

    def change(self, key, value):
        if key == 'profile':
            if value:
                self._profile_change(crossing_state.switch_profile, value)
            return
        owner = self.owner
        self.message.setText('')
        self.error = ''
        self._error_group = None
        failed = tr('The setting could not be saved. Try again.')
        try:
            if key == 'crossing':
                if value != (not owner.sender.crossing_paused):
                    owner.toggle_pause()
            elif key == 'input':
                owner._set_input_mode(value)
                # The page's own choice shows only what it set itself; keep it on the saved mode.
                owner.input_mode_choice.set_value(owner._config.input_mode)
                if owner._config.input_mode != value:
                    raise ValueError(tr('The input setting could not be saved. Try again.'))
            elif key in ('animation', 'shuffle', 'files'):
                toggle = {'animation': owner.glow_toggle, 'shuffle': owner.shuffle_styles_toggle,
                          'files': getattr(getattr(owner, 'files_page', None), 'receive', None)}[key]
                if value != toggle.isChecked():
                    toggle.click()
                config = owner._config
                actual = (config.edge_glow if key == 'animation' else config.files_receive if key == 'files'
                          else any((config.surprise_style, config.surprise_colour, config.surprise_size, config.surprise_length)))
                if actual != value:
                    raise ValueError(tr('The animation setting could not be saved. Try again.') if key == 'animation' else failed)
            elif key in ('send', 'receive'):
                if owner.set_clipboard_settings(**{key + '_enabled': value}) is False:
                    raise ValueError(tr('The clipboard setting could not be saved. Try again.'))
                # The page may still hold the config object a save replaced; give it the live one.
                owner.clipboard_privacy.refresh(owner._config)
            elif key in ('audio', 'output'):
                owner.audio_page._change(**{'hear_controlled' if key == 'audio' else 'output': value})
                if not owner.audio_page.feedback.isHidden():
                    self.error = owner.audio_page.feedback.text()
            elif key == 'phones':
                owner._pair_mobile()
                return
            elif key == 'appearance':
                owner._appearance_chosen(value)
                if owner._config is not None and owner._config.appearance != value:
                    raise ValueError(failed)
        except (OSError, ValueError, RuntimeError) as exc:
            self.error = tr(str(exc))
        if self.error:
            self._error_group = next(group for group, _, rows in overview.GROUPS
                                     if any(row_key == key for row_key, _, _ in rows))
            self.rows[key].body.addWidget(widgets.detach_widget(self.message))
        self.refresh()
        if self.error:
            self.owner.stack.currentWidget().ensureWidgetVisible(self.message)

    # State

    def _refresh_profile(self, settings):
        full = node_mode.runtime_role(settings) == 'full'
        self.groups['profile'].setVisible(full)
        if not full:
            self.profile_name_row.hide()
            self.set_profile_error('')
        choices, active = overview.profile_choices(settings)
        control = self.controls['profile']
        with QSignalBlocker(control):
            if [(control.itemData(index), control.itemText(index)) for index in range(control.count())] != choices:
                control.clear()
                for key, label in choices:
                    control.addItem(label, key)
            control.setCurrentIndex(control.findData(active))
        control.setToolTip(control.currentText())
        # The choice keeps room for its widest name instead of being squeezed to the layout minimum.
        theme.keep_width_floor(control, lambda control=control: min(
            control.maximumWidth(), max(96, control.sizeHint().width())))
        self._show_attention()
        enabled = full and self.owner._config is not None and bool(choices)
        control.setEnabled(enabled)
        self.profile_manage.setEnabled(enabled)

    def _show_attention(self):
        header = self.header.layout()
        gap = header.spacing()
        width = self._fit_size[0] or self.header.width()
        header_room = width - header.itemAt(0).sizeHint().width() - gap
        profile = self.groups['profile']
        actions = self.rows['profile'].layout()
        # Keeps a paired alert's well off the column edge; its text already sits inside the well's
        # own padding. 2 px lets the input-permissions alert pair with Manage profiles at 640 px.
        end_inset = tokens.STATE_PADDING[0] // 4
        profile_width = 0 if profile.isHidden() else self.profile_controls.sizeHint().width()
        reason = self._attention_reason
        if not reason:
            self.attention.hide()
            actions.setContentsMargins(0, 0, 0, 0)
            self._place_profile(profile_width > header_room)
            return

        profile_space = profile_width + actions.spacing() + end_inset if profile_width else 0
        words, chevron = self.attention_text, self.attention_chevron
        content = self.attention.content
        advance = words.fontMetrics().horizontalAdvance
        chevron_width = chevron.sizeHint().width() + content.spacing()
        margins = content.contentsMargins()
        padding = margins.left() + margins.right() + words.sizeHint().width() - advance(words.text())
        profile_room = width - profile_space if profile_width else 0
        reason_width = padding + advance(reason) + chevron_width
        # Keep the permissions reason and its destination together across header layouts.
        full = self._attention_is_input or reason_width <= min(ATTENTION_MAX, max(header_room, profile_room))
        caption = reason if full else tr('Fix in Readiness')
        natural_width = min(ATTENTION_MAX, reason_width) if full else padding + advance(caption)
        paired = profile_width > 0 and natural_width <= profile_room
        if profile_width and not paired and natural_width <= profile_room + end_inset - 1:
            # Windows text metrics can leave the pair a pixel short at 640 px. The end inset gives way
            # first and still keeps 1 px between the alert's well and the column edge.
            end_inset = 1
            profile_space = profile_width + actions.spacing() + end_inset
            profile_room = width - profile_space
            paired = True
        warning_width = max(1, min(natural_width, profile_room if paired else header_room))
        below = profile_width > 0 and profile_space + warning_width > header_room
        if words.text() != caption:
            words.setText(caption)
        chevron.setVisible(full)
        label_width = warning_width - margins.left() - margins.right() - (chevron_width if full else 0)
        label_height = words.heightForWidth(max(1, label_width)) + margins.top() + margins.bottom()
        self.attention.setFixedSize(warning_width, max(label_height, self.profile_manage.sizeHint().height()))
        self.attention.setAccessibleName(reason + ' ›')
        self.attention.setToolTip(reason)
        was_focused = self.attention.hasFocus()
        self._place_profile(below)
        actions.setContentsMargins(0, 0, end_inset if paired else 0, 0)
        target = actions if paired else header
        if target.indexOf(self.attention) < 0:
            target.addWidget(widgets.detach_widget(self.attention), 0, Qt.AlignmentFlag.AlignVCenter)
        self.attention.show()
        if was_focused and not self.attention.hasFocus():
            self.attention.setFocus(Qt.FocusReason.OtherFocusReason)

    def _place_profile(self, below):
        profile = self.groups['profile']
        header = self.header.layout()
        if below == (profile.parentWidget() is not self.header):
            return
        # Take it out of its current row first: Qt's implicit move deletes the old layout item
        # without telling PySide, leaving a wrapper at a freed address.
        widgets.detach_widget(profile)
        if below:
            self.layout.insertWidget(self.layout.indexOf(self.header) + 1, profile)
        else:
            header.insertWidget(1, profile, 1, Qt.AlignmentFlag.AlignVCenter)

    def text(self, label, text):
        text = self.owner._shown(text)
        label.setText(text)
        label.setAccessibleName(text)
        label.setToolTip(text)

    def _reason(self, key, reason, *, inline=True, display=None):
        label = self.reasons[key]
        label.setText(reason if display is None else display)
        label.setVisible(bool(reason) and inline)
        self.controls[key].setAccessibleDescription(reason or tr('This computer'))

    def _fit_connection(self, width=None):
        width = self.panel.width() if width is None else width
        self.pair.setText(tr('Pair a computer') if self.narrow else tr('Pair another computer'))
        self.connection.setToolTip('\n'.join(filter(None, (self.identity.text(), self.endpoint.text(), self.delay.text()))))
        self.rows['computers'].reflow()
        margins = self.connection.layout().contentsMargins()
        room = width - margins.left() - margins.right()
        self._fit_latency_fields(width=width, room=room)

    def _fit_latency_fields(self, *, width=None, room=None):
        width = self.panel.width() if width is None else width
        room = self.connection_status.width() if room is None else room
        gap = self.connection_metrics.layout().spacing()
        widths = {key: field.sizeHint().width() + gap for key, field in self.latency_fields.items()
                  if field.text()}
        visible = overview.visible_latency_fields(room - self.delay.sizeHint().width(), widths)
        for key, field in self.latency_fields.items():
            field.setVisible(key in visible)
        self.connection_metrics.setVisible(bool(visible))
        endpoint_room = room - overview.CONNECTION_IDENTITY_ROOM
        field_keys = self._field_keys[1] if self._field_keys else ()
        self.endpoint.setVisible('address' not in field_keys and bool(self.endpoint.text())
                                 and width >= overview.CONNECTION_ADDRESS_WIDTH
                                 and self.endpoint.sizeHint().width() <= endpoint_room)

    def _show_audio_reason(self, status, detail, warning):
        self._audio_reason = status, detail, warning
        # Keep a short phrase on the final line when the Audio card cannot fit the whole warning.
        words = detail.rsplit(' ', 3)
        display = words[0] + ' ' + '\u00a0'.join(words[1:]) if len(words) == 4 else detail
        # On a short or single-column page the Audio card can start below the fold.
        show_status = bool(status) and not warning and self.controls['audio'].isChecked() and (
            self.compact or self.narrow)
        self._reason('audio', status, inline=warning or not (self.compact or show_status), display=display)
        self.text(self.audio_status, status if show_status else '')
        self.audio_status.setAccessibleDescription(status if show_status else '')
        self.audio_status.setVisible(show_status)
        self.reasons['audio'].setAccessibleName(status)
        self.rows['audio'].setToolTip(status)
        self.controls['audio'].setToolTip(status)

    def _constrain_menu(self, key, row_width):
        row = self.rows[key]
        margins = row.line.contentsMargins()
        # The menu takes what the caption leaves on its line; it elides only when the row is full.
        reading = max(row._reading_minimum, row.reading.minimumSize().width(), self.links[key].sizeHint().width())
        room = row_width - margins.left() - margins.right() - reading - row.inline_spacing
        control = self.controls[key]
        width = min(self.menu_widths.get(key, 160), max(66, room))
        if width != control.maximumWidth():
            control.setMaximumWidth(width)
            row.reflow()

    def _set_switch(self, key, value, available):
        control = self.controls[key]
        with QSignalBlocker(control):
            control.setChecked(bool(value))
        control.setEnabled(bool(available))

    def _switch(self, key, value, available, reason='', *, inline=True):
        self._set_switch(key, value, available)
        self._reason(key, '' if available else reason, inline=inline)

    def _menu(self, key, choices, value, available, reason=''):
        control = self.controls[key]
        with QSignalBlocker(control):
            if [(control.itemData(index), control.itemText(index)) for index in range(control.count())] != choices:
                control.clear()
                for data, title in choices:
                    control.addItem(title, data)
            control.setCurrentIndex(max(0, control.findData(value)))
        if key == 'input':
            width = max(96, widgets.combo_caption_width(control, (title for _, title in choices)))
            control.setMinimumWidth(width)
            control.setToolTip(control.currentText())
        if key in PAIRED_MENUS:
            title = control.currentText()
            control.setToolTip(title)
            caption = self.captions[key].text()
            name = tr('{name}, {choice}').format(name=caption, choice=title) if title else caption
            if control.accessibleName() != name:
                control.setAccessibleName(name)
            captions = (label for _, label in choices) if key == 'output' else (title,)
            widest = widgets.combo_caption_width(control, captions)
            width = max(66, min(280, widest + CAPTION_ROUNDING))
            # Long device names have a full tooltip and popup row. The empty choice is the
            # actual instruction, so give its translation space even when it exceeds the cap.
            if not value:
                width = max(width, widgets.combo_caption_width(control, (title,)) + CAPTION_ROUNDING)
            self.menu_widths[key] = width
            self.pairs[PAIRED_MENUS[key]].refit()
            self._constrain_menu(key, self.rows[key].width())
        control.setEnabled(bool(available) and bool(choices))
        self._reason(key, '' if available else reason)

    def refresh(self, *, measurement=False, refit=True, response=None):
        owner = self.owner
        config = owner._config
        settings = owner._window_settings()
        available = config is not None
        grants = owner._grants_in() and not getattr(owner, '_input_controller_blocked', False)
        input_warning = '' if grants else tr('Fix input permissions in Readiness')
        self._switch('crossing', not owner.sender.crossing_paused, available and grants,
                     input_warning, inline=False)
        self.controls['crossing'].setToolTip(input_warning or tr(overview.QUICK_HELP['crossing']))
        self._switch('send', config.clipboard_send_enabled if config else False, available)
        self._switch('receive', config.clipboard_receive_enabled if config else False, available)
        files = getattr(getattr(owner, 'files_page', None), 'receive', None)
        if files is not None:
            self._switch('files', files.isChecked(), available and files.isEnabled(), files.toolTip() or tr('Unavailable'))
        self.rows['files'].setVisible(files is not None)
        modes = [(mode, tr(name)) for mode, name in overview.INPUT_MODES]
        self._menu('input', modes, config.input_mode if config else settings.get('input_mode', 'both'), available)
        if platform_parts.WAYLAND:
            self.controls['input'].setEnabled(False)
            input_note = tr('Wayland captures keyboard and mouse together. The saved input mode is retained.')
            self._reason('input', input_note, inline=not self.compact)
            self.controls['input'].setToolTip(input_note)
        self._menu('appearance', [(mode, tr(name)) for mode, name in overview.APPEARANCES],
                   settings.get('appearance', 'system'), True)
        self._refresh_profile(settings)
        audio = getattr(owner, 'audio_page', None)
        audio_state = {}
        if audio is not None:
            from core.audio_page_model import HEAR, audio_page_model, chooser_items
            service = getattr(audio, '_service', None)
            raw, _peer, sound, _mic, _prompt, _incoming = audio_page_model(settings, service)
            audio_state = service.snapshot(discover=False) if service is not None else {}
            self._set_switch('audio', raw['hear_controlled'], service is not None)
            self.captions['audio'].setText(tr(HEAR))
            self._show_audio_reason(sound.message, sound.message, sound.action == 'fix')
            choices = chooser_items(audio_state, raw, audio._platform)['output']
            self._menu('output', choices, raw['output'], service is not None)
        phones = [entry for entry in settings.get('peers', []) if entry.get('platform') in ('ios', 'android')]
        self.values['mobile'].setText(trn('{count} paired phone', '{count} paired phones', len(phones)).format(count=len(phones)))
        self.controls['phones'].setText(tr('Pair another phone') if phones else tr('Pair a phone'))
        desktops = peerlist.desktops(settings.get('peers', []))
        firewall = getattr(owner, '_firewall_status', None) is not None and getattr(owner, '_firewall_tone', 'note') != 'note'
        self._attention_reason = input_warning or (
            owner.firewall_note.text() if firewall and hasattr(owner, 'firewall_note') else '')
        self._attention_is_input = not grants
        self._show_attention()
        self.message.setText(self.error)
        self.message.setVisible(bool(self.error))
        self.message.setAccessibleName(self.message.text())
        if response is None:
            response = owner._refresh_response_time()
        label, milliseconds, connected = response
        peer = getattr(owner, '_response_peer_id', None)
        self.record_response(response, measurement=measurement)
        self.peer_id = peer
        samples, ages = self.latency.recent()
        link = owner.sender.links._link(peer) if peer is not None else None
        endpoint = getattr(link, 'dialled', None) if link is not None and link.live() else None
        card = overview.connection(dict(settings, hide_addresses=owner._hide_addresses()),
                                   response,
                                   protocol.id_text(peer) if peer is not None else None,
                                   tr('Connected'), samples, endpoint=endpoint)
        self.text(self.identity, card['identity'])
        self.delay.setText(card['timing'])
        self.delay.setAccessibleName(tr('Response time') + ': ' + self.delay.text())
        self.history.samples = card['samples']
        self.history.ages = (ages or [0]) if card['samples'] else []
        self.history.setVisible(bool(card['samples']))
        if not card['samples']:
            self.latency.clear()
        self.history.setAccessibleName(' · '.join((tr('Response history'), *card['fields'].values())))
        self.history.update()
        self.text(self.endpoint, card['endpoint'])
        for key, field in self.latency_fields.items():
            self.text(field, card['fields'].get(key, ''))
        title = tr('Connection details') if desktops else tr('Pair a computer')
        self.connection_words.setText(title)
        self.connection_link.setAccessibleName(title + ' ›')
        self.connection_link.setToolTip(title + ' ›')
        self.pair.setVisible(bool(desktops))
        self._audio_available = audio is not None
        files = getattr(owner, 'files', None)
        input_status = owner._drive_status() if hasattr(owner, 'sender') and hasattr(owner, 'server') else ''
        self._field_data = tuple(overview.live_fields(settings, card, input_status=input_status,
            audio_state=audio_state, transfers=files.snapshot() if files is not None else None))
        self.refresh_node(settings, card['peer_id'])
        if refit and all(self._fit_size):
            self.fit(*self._fit_size)
