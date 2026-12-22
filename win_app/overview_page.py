"""Connection health, the active profile and everyday switches."""

from PySide6.QtCore import QEvent, QObject, QPointF, QRect, QRectF, QSize, Qt, QSignalBlocker
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (QApplication, QBoxLayout, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLineEdit, QMenu, QPushButton,
                               QSizePolicy, QStyleOptionViewItem, QVBoxLayout, QWidget)
from core import (crossing_state, node_mode, node_overview, overview,
                  peerlist, profiles, protocol)
from core.i18n import tr
import theme
import tokens
import widgets
from grouped_settings import OptionRow, SectionPanel

ROW_HEIGHT = 34
# Extend the hover fill into the card inset while keeping its words aligned with the other readouts.
LINK_OVERHANG = tokens.LINK_PADDING[0] - 2
CARD_INSET = max(round(tokens.CARD_PADDING), 8)
# Where a card's words start once a link's fill hangs into its inset; every card keeps its words here.
WORDS_INSET = CARD_INSET - LINK_OVERHANG + tokens.LINK_PADDING[0]
ATTENTION_MAX = 320
NARROW_WIDTH = 550
PANEL_GAP = 8
RESPONSE_CARD_GAP = 12
HISTORY_AXIS_SPACE = 19
HISTORY_MIN_HEIGHT = 90
HISTORY_MAX_HEIGHT = 160
HISTORY_HEIGHT_DIVISOR = 4
CAPTION_ROUNDING = 2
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
        self.compact = False
        self.narrow = False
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
        self.panel = QWidget()
        self.panel.setProperty('vernier', 'plain')
        sections = QVBoxLayout(self.panel)
        sections.setContentsMargins(0, 0, 0, 0)
        sections.setSpacing(PANEL_GAP)
        self.fields = QWidget()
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
        self.connection_details = QWidget()
        self.connection_details.setProperty('vernier', 'plain')
        detail_rows = QVBoxLayout(self.connection_details)
        detail_rows.setContentsMargins(0, 0, 0, 0)
        detail_rows.addWidget(self.fields)
        self._build_node(detail_rows)
        self.connection_details.installEventFilter(self)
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
        theme.keep_text_style(title, lambda: f"font-size: {theme.text_px(tokens.TYPE['option'])}px")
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
        for key, caption, _kind in rows:
            control = widgets.Switch('')
            control.setObjectName('overview-control-' + key)
            control.setAccessibleName(tr(caption))
            control.setTristate(False)
            control.toggled.connect(lambda on, key=key: self.change(key, bool(on)))
            control.setFixedWidth(control.minimumSizeHint().width())
            row = card.add(OptionRow(tr(caption), control, tr(overview.QUICK_HELP[key])))
            row.setObjectName('overview-row-' + key)
            self.controls[key], self.captions[key] = control, row.title
            self.rows[key], self.reasons[key] = row, row.description
        return card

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
        self.node_error = _wrapped('')
        self.node_error.setProperty('vernier', 'note-amber')
        self.node_error.hide()
        column.addWidget(self.node_error)
        layout.addWidget(node)

    def change_node(self, enabled):
        session = getattr(self.owner, 'node_session', None)
        self.node_error.hide()
        try:
            if node_overview.change(session, self._node_state, enabled):
                self.refresh()
                self.owner._restart_for_node_mode()
                return
        except (OSError, ValueError, RuntimeError):
            self.node_error.setText(tr('The change could not be saved. Try again here.'))
            self.node_error.show()
        self.refresh()

    def refresh_node(self, settings, peer_id):
        self._node_peer = peer_id or next((peer['id'] for peer in peerlist.desktops(settings.get('peers', []))), None)
        session = getattr(self.owner, 'node_session', None)
        try:
            state = node_overview.snapshot(session, settings, self._node_peer)
        except (OSError, ValueError, RuntimeError):
            state = node_overview.SwitchState(tr('Node mode'), tr('Unavailable'))
        self._node_state = state
        caption = self.owner._shown(state.caption)
        if self.node_switch.text() != caption:
            self.node_switch.setText(caption)
        if self.node_switch.isChecked() != state.checked:
            self.node_switch.setChecked(state.checked)
        if self.node_switch.isEnabled() != state.enabled:
            self.node_switch.setEnabled(state.enabled)
        if state.manage:
            policy_label = overview.node_policy_label(
                dict(settings, hide_addresses=self.owner._hide_addresses()), self._node_peer)
            if self.node_policy.full_text != policy_label:
                self.node_policy.set_full_text(policy_label)
        if self.node_policy.isHidden() == state.manage:
            self.node_policy.setVisible(state.manage)
        status = self.owner._shown(state.status)
        if self.node_status.text() != status:
            self.node_status.setText(status)
        self.attention_link.setEnabled(not state.checked)
        self.pair.setEnabled(not state.checked)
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
        self.compact = compact
        self.narrow = width < NARROW_WIDTH
        gap = PANEL_GAP + round(max(0, min(40, (height - 800) * 40 / 496)))
        self.panel.layout().setSpacing(gap)
        self.quick_grid.setVerticalSpacing(gap)
        if not self._section_keys:
            self._section_keys = (1, ('quick',))
            self._fit_quick_cards(('quick',), 1)
        node_compact = minimum_height and self._node_state.checked and not self._error_group
        for key in overview.QUICK_HELP:
            self.rows[key].setVisible(not node_compact)
        self._fit_connection(width)
        if minimum_height:
            self.connection_metrics.hide()
        if layout_changed:
            widgets.retire_fit_minima(self.panel)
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

    @theme.qt_override
    def eventFilter(self, watched, event):
        if watched is self.connection_details and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self._fit_fields(watched.width())
        return False

    def _fit_fields(self, width):
        columns, _ = overview.field_capacity(width, 720)
        fields = self._field_data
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
        if self.fields.isHidden() == bool(keys):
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
            elif key in ('send', 'receive'):
                if owner.set_clipboard_settings(**{key + '_enabled': value}) is False:
                    raise ValueError(tr('The clipboard setting could not be saved. Try again.'))
                # The page may still hold the config object a save replaced; give it the live one.
                owner.clipboard_privacy.refresh(owner._config)
        except (OSError, ValueError, RuntimeError) as exc:
            self.error = tr(str(exc)) if str(exc).strip() else failed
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
        reason = self._attention_reason
        # Reclaim the small gaps between profile controls before splitting the padded warning.
        self.profile_controls.setSpacing(4 if reason and width < NARROW_WIDTH else 6)
        profile_width = 0 if profile.isHidden() else self.profile_controls.sizeHint().width()
        if not reason:
            self.attention.hide()
            self.profile_manage.setMinimumHeight(28)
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
        vertical_padding = margins.top() + margins.bottom()
        label_height = max(words.heightForWidth(max(1, label_width)),
                           chevron.sizeHint().height() if full else 0) + vertical_padding
        label_margins = words.contentsMargins()
        single_line_height = max(
            words.fontMetrics().height() + 2 * words.margin() + label_margins.top() + label_margins.bottom(),
            chevron.sizeHint().height() if full else 0,
        ) + vertical_padding
        # Keep the adjacent profile action level with a padded one-line link. A long translated
        # warning can still wrap independently.
        self.profile_manage.setMinimumHeight(max(28, single_line_height))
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
        if label.text() != text:
            label.setText(text)
        if label.accessibleName() != text:
            label.setAccessibleName(text)
        if label.toolTip() != text:
            label.setToolTip(text)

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
        self.endpoint.setVisible(bool(self.endpoint.text())
                                 and width >= overview.CONNECTION_ADDRESS_WIDTH
                                 and self.endpoint.sizeHint().width() <= endpoint_room)

    def _set_switch(self, key, value, available):
        control = self.controls[key]
        with QSignalBlocker(control):
            control.setChecked(bool(value))
        control.setEnabled(bool(available))

    def _switch(self, key, value, available, reason=''):
        self._set_switch(key, value, available)
        text = reason or (tr(overview.QUICK_HELP[key]) if available else tr('Settings are unavailable. Try again.'))
        self.reasons[key].setText(text)
        self.controls[key].setAccessibleDescription(text)
        self.controls[key].setToolTip(text)

    def refresh(self, *, measurement=False, refit=True, response=None):
        owner = self.owner
        config = owner._config
        settings = owner._window_settings()
        available = config is not None
        grants = owner._grants_in() and not getattr(owner, '_input_controller_blocked', False)
        input_warning = '' if grants else tr('Fix input permissions in Readiness')
        self._switch('crossing', not owner.sender.crossing_paused, available and grants,
                     input_warning)
        self._switch('send', config.clipboard_send_enabled if config else False, available)
        self._switch('receive', config.clipboard_receive_enabled if config else False, available)
        self._refresh_profile(settings)
        audio = getattr(owner, 'audio_page', None)
        warning = ''
        audio_state = {}
        if audio is not None:
            from core.audio_page_model import audio_page_model
            service = getattr(audio, '_service', None)
            raw, active_peer, sound, *_ = audio_page_model(settings, service)
            if sound.action in ('fix', 'update', 'ask', 'choose', 'resume') or (active_peer and raw['hear_controlled']):
                warning = sound.message
            elif service is not None:
                audio_state = service.snapshot(discover=False)
        self.text(self.audio_status, warning)
        self.audio_status.setAccessibleDescription(self.audio_status.text())
        self.audio_status.setVisible(bool(warning))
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
        files = getattr(owner, 'files', None)
        input_status = owner._drive_status() if hasattr(owner, 'sender') and hasattr(owner, 'server') else ''
        self._field_data = tuple(overview.live_fields(settings, card, input_status=input_status,
            audio_state=audio_state, transfers=files.snapshot() if files is not None else None))
        self.refresh_node(settings, card['peer_id'])
        if self.connection_details.isVisible():
            self._fit_fields(self.connection_details.width())
        if refit and all(self._fit_size):
            self.fit(*self._fit_size)
