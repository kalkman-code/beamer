"""Native catalogue navigation, with audition separate from the saved selection."""
import math
import time

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, QTimer, Qt
from PySide6.QtGui import QColor, QCursor, QPainter, QPainterPath, QPen, QTextLayout, QTextOption
from PySide6.QtWidgets import (QAbstractItemView, QDialog, QFrame, QGridLayout, QHBoxLayout,
                               QApplication, QLineEdit, QMenu, QPushButton, QScrollArea, QSizePolicy,
                               QStyle, QStyledItemDelegate, QStyleOptionButton, QStyleOptionViewItem, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget, QSlider)

from core import alpha as core_alpha
from core import design_browser, design_policy, effects, effect_gallery
from core.i18n import N_, tr
import theme
import tokens
import widgets
import highlight_style
from frame_clock import PREVIEW_MAX_RATE, frame_interval_ms, frame_timer, start_paced
from effect_overlay import system_reduced_motion
from effect_previews import on_screen
from colour_choice import PaletteChoice

ALPHA_ROLE = Qt.ItemDataRole.UserRole + 2
# How close, in px, the pointer comes to a family card before it plays.
NEAR = 24
POINTER_WATCH_RATE = 10
FAMILY_CATEGORIES = ("All", "Favourites", "Light & Optics", "Portals & Energy",
                     "Physical & Craft", "Comic & Arcade")
_SHORT_CATEGORIES = ("All", "Stars", "Light", "Energy", "Craft", "Arcade")
def family_category(name, entries=()):
    return effect_gallery.family_type(name, entries) or tr("More")


def filter_family_groups(groups, category="All", query="", favourites=()):
    query = query.casefold().strip()
    favourites = set(favourites)
    return tuple((name, entries) for name, entries in groups
                 if (category == "All" or
                     category == "Favourites" and name in favourites or
                     category == family_category(name, entries))
                 and (not query or query in name.casefold() or
                      any(query in f"{effect} {detail}".casefold() for _key, effect, detail in entries)))


def _tile_text(button, text):
    button.ensurePolished()
    style = QStyleOptionButton()
    button.initStyleOption(style)
    room = button.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, style, button).width()
    layout = QTextLayout(text, button.font())
    option = QTextOption()
    option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    layout.setTextOption(option)
    layout.beginLayout()
    lines = []
    while (line := layout.createLine()).isValid():
        line.setLineWidth(max(1, room))
        lines.append(text[line.textStart():line.textStart() + line.textLength()].strip())
    layout.endLayout()
    return "\n".join(lines)


class _StarButton(QPushButton):
    SIZE = 30

    def __init__(self, family):
        super().__init__()
        self.family = family
        self.setCheckable(True)
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setStyleSheet("background: transparent; border: 0; padding: 0;")
        self.toggled.connect(self._describe)
        self._describe(False)

    def _describe(self, checked):
        text = (tr("Remove {family} from favourites") if checked else
                tr("Add {family} to favourites")).format(family=self.family)
        self.setAccessibleName(text)
        self.setToolTip(text)

    @theme.qt_override
    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        state = "focus" if widgets.focus_ring_visible(self) else "hover" if self.underMouse() else None
        highlight_style.paint_rect(painter, self.rect(), state, radius=5,
                                   fill=theme.colour("well") if state == "hover" else False,
                                   outline="signal" if state == "focus" else "edge")
        colour = QColor(theme.colour("signal" if self.isChecked() else "ink_2"))
        painter.setPen(QPen(colour, 1.4))
        path = QPainterPath()
        centre = QPointF(self.width() / 2, self.height() / 2)
        for index in range(10):
            angle = -math.pi / 2 + index * math.pi / 5
            radius = 8 if index % 2 == 0 else 3.7
            point = QPointF(centre.x() + math.cos(angle) * radius,
                            centre.y() + math.sin(angle) * radius)
            (path.moveTo if index == 0 else path.lineTo)(point)
        path.closeSubpath()
        painter.setBrush(colour if self.isChecked() else Qt.BrushStyle.NoBrush)
        painter.drawPath(path)


class _FamilyButton(QPushButton):
    CAPTION_INSET = 15
    COMPACT_PREVIEW_WIDTH = 32
    COMPACT_CAPTION_GAP = 5
    COMPACT_RING_INSET = 12
    COMPACT_CAPTION_END = _StarButton.SIZE + COMPACT_RING_INSET + COMPACT_CAPTION_GAP
    COMPACT_ROW_HEIGHT = _StarButton.SIZE + 2 * (tokens.STATE_PADDING[1] + 3)

    def __init__(self, family, entries, preview, owner):
        super().__init__()
        self.owner = owner
        self.family = family
        self.setCheckable(True)
        self.setAccessibleName(tr("Select {family}").format(family=family))
        self.setStyleSheet("background: transparent; border: 0; padding: 0;")
        self.compact = owner.compact_cards
        self.setMinimumHeight(self.COMPACT_ROW_HEIGHT if self.compact else 126)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        layout = QHBoxLayout(self) if self.compact else QVBoxLayout(self)
        layout.setContentsMargins(1, 1, 1, 1)
        layout.setSpacing(0)
        self.preview = preview
        self.outline = _FamilyOutline(self)
        self.toggled.connect(lambda _checked: self.outline.update())
        if preview is not None:
            if self.compact:
                preview.setFixedSize(self.COMPACT_PREVIEW_WIDTH, 34)
            else:
                preview.setFixedHeight(140)
            preview.setAccessibleName(tr("Preview of {family}").format(family=family))
            layout.addWidget(preview)
        caption = self.caption = QWidget()
        caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        caption.setProperty("vernier", "plain")
        caption_layout = QVBoxLayout(caption)
        if self.compact:
            vertical = tokens.STATE_PADDING[1] + 2
            caption_layout.setContentsMargins(self.COMPACT_CAPTION_GAP, vertical,
                                              self.COMPACT_CAPTION_END, vertical)
        else:
            caption_layout.setContentsMargins(self.CAPTION_INSET, 6, self.CAPTION_INSET, 36)
        # A family with one effect has no variant selector, so the selected heading shows the
        # effect's own name and the tile must say the same.
        # Entry names arrive already translated.
        self.title = widgets.label(entries[0][1] if len(entries) == 1 else family,
                                   "tile-name", wrap=True)
        self.title.setProperty("compact", True)
        caption_layout.addWidget(self.title)
        self.title.ensurePolished()
        self.title.setMinimumHeight(self.title.fontMetrics().height())
        self.title.installEventFilter(self)
        if self.compact:
            caption_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        else:
            caption_layout.addStretch(1)
        self.metadata = widgets.label("", "small", wrap=True)
        self.metadata.hide()
        layout.addWidget(caption)

    _CAPTION_EVENTS = (QEvent.Type.FontChange, QEvent.Type.StyleChange, QEvent.Type.Polish)

    @theme.qt_override
    def eventFilter(self, watched, event):
        if event.type() in self._CAPTION_EVENTS and watched is self.title:
            floor = watched.fontMetrics().height()
            if watched.minimumHeight() != floor:
                watched.setMinimumHeight(floor)
        return False

    def refresh_fonts(self):
        self.title.setMinimumHeight(self.title.fontMetrics().height())

    @theme.qt_override
    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Up, Qt.Key.Key_Right, Qt.Key.Key_Down):
            delta = -1 if event.key() in (Qt.Key.Key_Left, Qt.Key.Key_Up) else 1
            self.owner._focus_neighbour(self.family, delta)
            event.accept()
            return
        super().keyPressEvent(event)

    @theme.qt_override
    def hasHeightForWidth(self):
        return True

    @theme.qt_override
    def heightForWidth(self, width):
        # The preview height follows the width, so the layout cannot report it: give the
        # caption its own band under the art instead of letting the two overlap.
        caption = self.caption.layout()
        if self.compact:
            preview_width = self.COMPACT_PREVIEW_WIDTH if self.preview else 0
            return max(self.COMPACT_ROW_HEIGHT,
                       caption.totalHeightForWidth(max(1, width - preview_width - 2)) + 2)
        art = 0 if self.preview is None else min(140, max(56, round((width - 2) * 2 / 3)))
        caption_height = max(caption.minimumSize().height(),
                             caption.totalHeightForWidth(max(1, width - 2)))
        return max(126, art + caption_height + 2)

    @theme.qt_override
    def sizeHint(self):
        return QSize(210, self.heightForWidth(210))

    @theme.qt_override
    def minimumSizeHint(self):
        return QSize(0, self.minimumHeight())

    @theme.qt_override
    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.preview is not None and not self.compact:
            height = min(140, max(56, round((self.width() - 2) * 2 / 3)))
            if self.preview.height() != height:
                self.preview.setFixedHeight(height)
        self.outline.setGeometry(self.rect())
        self.outline.raise_()

    @theme.qt_override
    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.outline.update()

    @theme.qt_override
    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.outline.update()

    @theme.qt_override
    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(theme.colour("rule")), 1))
        painter.setBrush(QColor(theme.colour("panel")))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 6, 6)
        state = highlight_style.control_state(self)
        if state in ("pressed", "hover"):
            highlight_style.paint_rect(painter, self.rect(), state, radius=6)


class _FamilyOutline(QWidget):
    """Selected is the signal ring and keyboard focus the ink ring, outside it, on top of the
    preview. The two never share a colour, so a focused tile never reads as a second selection."""

    def __init__(self, tile):
        super().__init__(tile)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setProperty("vernier", "plain")

    @theme.qt_override
    def paintEvent(self, _event):
        tile = self.parentWidget()
        selected = tile.isChecked()
        focused = widgets.focus_ring_visible(tile)
        if not selected and not focused:
            return
        painter = QPainter(self)
        if focused:
            highlight_style.paint_rect(painter, self.rect(), "focus", fill=False, radius=6)
        if selected:
            highlight_style.paint_rect(painter, self.rect(), "selected", fill=False, radius=6, extra=2)

class _EffectTree(QTreeWidget):
    @theme.qt_override
    def wheelEvent(self, event):
        if self.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff:
            event.ignore()
            return
        bar = self.verticalScrollBar()
        delta = event.angleDelta().y()
        if ((delta > 0 and bar.value() == bar.minimum())
                or (delta < 0 and bar.value() == bar.maximum())):
            event.ignore()
        else:
            super().wheelEvent(event)


class _AlphaRows(QStyledItemDelegate):
    def mark(self, option, index):
        if not index.data(ALPHA_ROLE):
            return None
        self.initStyleOption(option, index)
        style = option.widget.style() if option.widget is not None else None
        text = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, option, option.widget) if style else option.rect
        size = widgets.alpha_size()
        right = option.rect.right() - 6
        if text.left() + option.fontMetrics.horizontalAdvance(option.text) + 8 + size.width() <= right:
            return "badge", QRectF(right - size.width(), option.rect.center().y() - size.height() / 2 + .5,
                                   size.width(), size.height())
        return "ring", QRectF(right - 7, option.rect.center().y() - 3, 7, 7)

    @theme.qt_override
    def paint(self, painter, option, index):
        mark = self.mark(QStyleOptionViewItem(option), index)
        if mark is None:
            return super().paint(painter, option, index)
        kind, box = mark
        option.rect.setRight(int(box.left()) - 6)
        super().paint(painter, option, index)
        if kind == "badge":
            widgets.paint_alpha(painter, box)
        else:
            widgets.paint_alpha_ring(painter, box.center())


class EffectLibrary(QObject):
    def __init__(self, groups, value, *, on_change, on_audition, preview_factory=None,
                 browser_state=None, on_browser_change=None, on_shuffle=None, all_styles_label=None,
                 featured_recent=(), favourites=None, on_favourites_change=None, compact_cards=False):
        groups = effect_gallery.groups(groups)
        view = QWidget()
        view.setProperty("vernier", "plain")
        super().__init__(view)
        self.view = view
        self.compact_cards = compact_cards
        self.value = value
        self._enabled = True
        self._on_change, self._on_audition = on_change, on_audition
        self._on_browser_change = on_browser_change
        self._on_shuffle = on_shuffle
        self._all_styles_label = all_styles_label
        self._featured_recent = tuple(featured_recent)
        self._saved_favourites = browser_state["favourites"] if browser_state is not None else []
        self._seen_styles = set(browser_state.get("seen_styles", ())) if browser_state is not None else set()
        self.expanded = True if preview_factory is not None else browser_state["expanded"] if browser_state is not None else True
        self._on_favourites_change = on_favourites_change
        self._independent_catalogue = preview_factory is not None
        self._hover_scrolling = False
        self._hovered_item = None
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(100)
        self._hover_timer.timeout.connect(self._preview_hover)
        outer = QVBoxLayout(self.view)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(8)
        self.disclosure = QPushButton(self._disclosure_title())
        self.disclosure.setCheckable(True)
        self.disclosure.setChecked(self.expanded)
        outer.addWidget(self.disclosure, 0, Qt.AlignmentFlag.AlignLeft)
        self.disclosure.setVisible(self.expanded)
        self.content = QWidget()
        self.content.setProperty("vernier", "plain")
        outer.addWidget(self.content)
        self.content.setVisible(self.expanded)
        body = QVBoxLayout(self.content)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(8)
        body.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.heading = widgets.with_alpha(widgets.label(tr("Effects"), "key"), "design-effect-library")
        body.addWidget(self.heading)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("Find an effect…"))
        self.search.setAccessibleName(tr("Search effects"))
        self.search.setClearButtonEnabled(True)
        self._style_search()
        # The search box names the face in its own style sheet; theme.refresh_fonts calls this on
        # a live switch, or it kept the old face until a fresh start (windows-82).
        self.search.refresh_fonts = self._style_search
        body.addWidget(self.search)
        self.list = _EffectTree()
        self.list.setColumnCount(1)
        self.list.setHeaderHidden(True)
        self.list.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.list.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.list.setWordWrap(True)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.list.setIndentation(14)
        self.list.setObjectName("effect_library")
        self.list.setAccessibleName(tr("Effects"))
        self.list.setAccessibleDescription(tr("Up and Down browse groups and effects. Left and Right collapse or expand groups. Enter or Space selects an effect or toggles a group. Escape restores the saved effect."))
        self.list.setMouseTracking(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded if preview_factory else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setItemDelegate(_AlphaRows(self.list))
        self.list.setMinimumWidth(0)
        self.list.setMinimumHeight(0)
        body.addWidget(self.list, 1 if preview_factory else 0)
        self._family_sections = effect_gallery.sections(groups)
        self._family_groups = [family for _section, families in self._family_sections for family in families]
        self.preview_factory = preview_factory
        self._favourites = design_browser.family_names(groups, browser_state) if browser_state is not None else set()
        if favourites is not None:
            self._favourites = {family for family, entries in groups
                                if effect_gallery.family_id(entries[0][0]) in favourites}
        self.featured_scroll = QScrollArea()
        self.featured_scroll.setAccessibleName(tr("Featured effects"))
        self.featured_scroll.setProperty("vernier", "plain")
        self.featured_scroll.setWidgetResizable(False)
        self.featured_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.featured_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.featured_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.featured_strip = QWidget()
        self.featured_strip.setProperty("vernier", "plain")
        self.featured_layout = QHBoxLayout(self.featured_strip)
        self.featured_layout.setContentsMargins(0, 0, 0, 0)
        self.featured_layout.setSpacing(8)
        self.featured_scroll.setWidget(self.featured_strip)
        outer.insertWidget(0, self.featured_scroll)
        self.featured_intensity = QWidget()
        self.featured_intensity.setProperty("vernier", "plain")
        intensity_layout = QHBoxLayout(self.featured_intensity)
        intensity_layout.setContentsMargins(0, 0, 0, 0)
        intensity_layout.setSpacing(8)
        intensity_layout.addWidget(widgets.label(tr("Intensity"), "note"))
        self._featured_intensity_family = None
        self._featured_intensity_choice = None
        self.featured_intensity.hide()
        outer.insertWidget(1, self.featured_intensity)
        self._featured_previews = {}
        self.featured_buttons = {}
        self._category = browser_state["category"] if browser_state is not None else "All"
        if self._category not in (FAMILY_CATEGORIES[:2] if preview_factory else FAMILY_CATEGORIES):
            self._category = "All"
        if preview_factory is not None and favourites is not None and not self._favourites:
            self._category = "All"
        self._family_cards = {}
        self._family_headings = {}
        self._family_tiers = {}
        self._family_buttons = {}
        self._family_entries = dict(self._family_groups)
        self._intensity_families = {family for family, entries in self._family_groups
                                   if (effect_gallery.adjustment(entries) == "slider" if preview_factory else
                                       tuple(detail for _key, _name, detail in entries) ==
                                       tuple(tr(name) for name in ("Quiet", "Medium", "Showpiece")))}
        self._adjustments = {}
        self._tier_buttons = {}
        self._family_layout_key = None
        self._category_compact = None
        self._gallery_visible = set()
        self._gallery_timer = frame_timer(self, self._gallery_tick, max_rate=PREVIEW_MAX_RATE)
        # Before any event filter is installed: hiding the bars below sends a Hide event, and the
        # filter stops the showcase.
        self._items = {}
        self._groups = []
        self.group_previews, self.group_views, self._group_captions = {}, {}, {}
        self._showcase_group = None
        self._showcase_timer = frame_timer(self, self._showcase_tick, max_rate=PREVIEW_MAX_RATE)
        self.category_bar = QWidget()
        self.category_bar.setProperty("vernier", "plain")
        self.category_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        category_layout = QHBoxLayout(self.category_bar)
        category_layout.setContentsMargins(0, 0, 0, 0)
        category_layout.setSpacing(4)
        self.category_buttons = {}
        for category in FAMILY_CATEGORIES[:2] if preview_factory else FAMILY_CATEGORIES:
            button = QPushButton(tr(category).replace("&", "&&"))
            button.setProperty("vernier", "choice")
            button.setCheckable(True)
            button.setChecked(category == self._category)
            button.setMinimumWidth(0)
            button.setMinimumHeight(widgets.MIN_TARGET)
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.setAccessibleName(tr(category))
            button.setToolTip(tr(category))
            button.setStyleSheet("border-radius: 15px; padding: 5px 7px;")
            button.clicked.connect(lambda _checked=False, item=category: self._set_category(item))
            category_layout.addWidget(button)
            self.category_buttons[category] = button
        body.insertWidget(body.indexOf(self.search), self.category_bar)
        self.family_area = QWidget()
        self.family_area.setProperty("vernier", "plain")
        self.family_grid = QGridLayout(self.family_area)
        self.family_grid.setContentsMargins(0, 0, 0, 0)
        self.family_grid.setSpacing(8)
        if compact_cards:
            self.family_grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        for title, _families in self._family_sections:
            label = widgets.label(tr(title), "small")
            label.setFont(theme.font(theme.TYPE["small"], 600))
            label.setAccessibleName(tr(title))
            label.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            label.setProperty("gallery_heading", True)
            self._family_headings[title] = label
            self.family_grid.addWidget(label, 0, 0)
        for family, entries in self._family_groups if preview_factory else ():
            card = QFrame(self.family_area)
            card.setProperty("vernier", "plain")
            card.setProperty("design_family", True)
            card.setMinimumWidth(0)
            card.setMinimumHeight(_FamilyButton.COMPACT_ROW_HEIGHT if compact_cards else 126)
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(0, 0, 0, 0)
            card_layout.setSpacing(6)
            preview = preview_factory(effect_gallery.representative(entries, value)) if entries else None
            choose = _FamilyButton(family, entries, preview, self)
            choose.setProperty("effect_id", effect_gallery.representative(entries, value))
            choose.installEventFilter(self)
            choose.clicked.connect(lambda _checked=False, name=family: self._select_family(name))
            self._family_buttons[family] = choose
            tile = QWidget()
            tile.setProperty("vernier", "plain")
            tile.setMinimumHeight(_FamilyButton.COMPACT_ROW_HEIGHT if compact_cards else 126)
            tile.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            tile_layout = QGridLayout(tile)
            tile_layout.setContentsMargins(0, 0, 0, 0)
            tile_layout.addWidget(choose, 0, 0)
            favourite = _StarButton(family)
            favourite.clicked.connect(lambda checked, name=family: self._toggle_favourite(name, checked))
            star_layout = QHBoxLayout()
            star_layout.setContentsMargins(*(0, 0, _FamilyButton.COMPACT_RING_INSET, 0)
                                           if compact_cards else (0, 0, 12, 6))
            star_layout.addStretch(1)
            star_layout.addWidget(favourite, alignment=(Qt.AlignmentFlag.AlignVCenter if compact_cards
                                                        else Qt.AlignmentFlag.AlignBottom))
            tile_layout.addLayout(star_layout, 0, 0)
            card_layout.addWidget(tile)
            intensity = family in self._intensity_families
            choices = widgets.Choice([(key, detail if intensity else name) for key, name, detail in entries],
                                     columns=len(entries), current=value, on_change=self._select_card_effect)
            tiers = choices.view
            tiers.setParent(self.family_area)
            tiers.hide()
            tiers.setAccessibleName((tr("{family} intensity") if family in self._intensity_families
                                     else tr("{family} effects")).format(family=family))
            for key, name, detail in entries:
                button = choices._buttons[key]
                button.setToolTip(name if intensity else f"{name}\n{detail}")
                button.setAccessibleDescription(detail)
                button.setAccessibleName(tr("{family}: {intensity}, {effect}").format(
                    family=family, intensity=detail, effect=name) if intensity else name)
                button.installEventFilter(self)
                button.setProperty("effect_id", key)
                self._tier_buttons[key] = button
                if key == value:
                    button.setChecked(True)
            if intensity:
                slider_row = QWidget(self.family_area)
                slider_row.setProperty("vernier", "plain")
                slider_layout = QVBoxLayout(slider_row)
                slider_layout.setContentsMargins(0, 0, 0, 0)
                slider_layout.setSpacing(4)
                slider = QSlider(Qt.Orientation.Horizontal)
                slider.setRange(0, len(entries) - 1)
                slider.setTickInterval(1)
                slider.setTickPosition(QSlider.TickPosition.TicksBelow)
                name = tr("{family} intensity").format(family=family)
                label = widgets.label(name, "key", wrap=True)
                label.setBuddy(slider)
                slider.setAccessibleName(name)
                slider.setMaximumWidth(340)
                readout = widgets.label("", "small", wrap=True)
                slider.valueChanged.connect(lambda at, items=entries: self._select_card_effect(items[at][0]))
                value_row = QHBoxLayout()
                value_row.setSpacing(12)
                value_row.addWidget(label)
                value_row.addWidget(readout)
                value_row.addStretch(1)
                slider_layout.addLayout(value_row)
                slider_layout.addWidget(slider)
                self._adjustments[family] = (slider_row, slider, readout)
                tiers.hide()
            else:
                self._adjustments[family] = (tiers, None, None)
            self._family_tiers[family] = tiers
            self._family_cards[family] = (card, favourite, preview)
        self.category_bar.installEventFilter(self)
        self.family_area.installEventFilter(self)
        self._layout_family_cards()
        self._layout_category_buttons()
        self._refresh_featured()
        body.addWidget(self.family_area)
        if preview_factory:
            self.disclosure.hide()
            self.heading.hide()
            self.search.hide()
        self.list.setVisible(not bool(preview_factory))
        self.category_bar.setVisible(bool(preview_factory))
        self.family_area.setVisible(bool(preview_factory))
        self._search_expansions = None
        for family, entries in self._family_groups:
            group = QTreeWidgetItem(self.list, [family])
            group.setFont(0, theme.font(theme.TYPE["body"], 700))
            group.setExpanded(False)
            self._groups.append(group)
            for key, name, detail in entries:
                item = QTreeWidgetItem(group, [f"{name}\n{detail}" if preview_factory else name])
                item.setData(0, Qt.ItemDataRole.UserRole, key)
                item.setData(0, Qt.ItemDataRole.AccessibleDescriptionRole, f"{family}. {detail}")
                item.setData(0, Qt.ItemDataRole.UserRole + 1, f"{family} {name} {detail}".casefold())
                item.setToolTip(0, f"{family} · {detail}")
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                if core_alpha.ACTIVE and key in core_alpha.EFFECTS:
                    item.setData(0, ALPHA_ROLE, core_alpha.EFFECTS[key])
                    item.setData(0, Qt.ItemDataRole.AccessibleTextRole, core_alpha.titled(name))
                    item.setToolTip(0, core_alpha.titled(f"{family} · {detail}"))
                self._items[key] = item
            if preview_factory and entries:
                section, _favourite, picture = self._family_cards[family]
                self.group_previews[group] = picture
                self.group_views[group] = section
        self.empty = widgets.label(tr("No effects found. Try another search."), "note", wrap=True)
        body.addWidget(self.empty)
        self.empty.hide()
        if preview_factory is None and value in self._items:
            self._items[value].parent().setExpanded(True)
        self.set_value(value)
        self.search.textChanged.connect(self._filter)
        self.search.installEventFilter(self)
        self.list.installEventFilter(self)
        self.list.viewport().installEventFilter(self)
        self.view.installEventFilter(self)
        self.list.itemEntered.connect(self._hovered)
        self.list.currentItemChanged.connect(self._focused)
        self.list.itemClicked.connect(lambda item, _column: self._commit(item))
        self.list.itemCollapsed.connect(lambda _item: self._cancel_hover())
        self.list.itemCollapsed.connect(self._fit_height)
        self.list.itemExpanded.connect(self._fit_height)
        self._fit_height()
        self.list.verticalScrollBar().valueChanged.connect(self._release_hidden_previews)
        self.disclosure.toggled.connect(self._set_expanded)
        if self._independent_catalogue:
            self._apply_family_filter()

    def _style_search(self):
        self.search.setStyleSheet(
            f'font-family: "{theme.sans()}"; font-size: {theme.text_px(theme.TYPE["body"])}px;')
        for group in getattr(self, "_groups", ()):  # An item's own font is no widget's, so no switch reaches it.
            group.setFont(0, theme.font(theme.TYPE["body"], 700))
        if getattr(self, "featured_buttons", None):
            self._refresh_featured()  # Its tiles are a fixed size, with words broken to fit them.

    def _set_expanded(self, expanded):
        if self._independent_catalogue:
            self.expanded = True
            self.content.show()
            self.disclosure.hide()
            return
        self.expanded = expanded
        self.content.setVisible(expanded)
        self.disclosure.setVisible(expanded)
        self.disclosure.setText(self._disclosure_title())
        self._refresh_featured()
        if not expanded:
            self._cancel_hover()
            self._stop_gallery()
        elif self._independent_catalogue and self.view.isVisible():
            self._gallery_tick()
            self._gallery_timer.start()
        self._save_browser()

    def _disclosure_title(self):
        if self.expanded:
            return tr("Hide styles") if self._all_styles_label else tr("Hide effects")
        return self._all_styles_label or tr("Show effects")

    def _save_browser(self):
        if self._on_browser_change is not None:
            state = design_browser.snapshot(self._family_groups, self._category, self._favourites, self.expanded,
                                            self._saved_favourites, self._seen_styles)
            self._saved_favourites = state["favourites"]
            self._seen_styles = set(state["seen_styles"])
            self._on_browser_change(state)

    def _set_category(self, category):
        self._category = category
        for name, button in self.category_buttons.items():
            button.setChecked(name == category)
        self._apply_family_filter()
        self._save_browser()

    def _layout_family_cards(self):
        width = self.family_area.width()
        visible = {name for name, _entries in filter_family_groups(
            self._family_groups, self._category, self.search.text(), self._favourites)}
        word_width = max((button.title.fontMetrics().horizontalAdvance(word)
                          for name, button in self._family_buttons.items() if name in visible
                          for word in button.title.text().split()), default=0)
        # A caption can wrap between words. Keep each column wide enough for its
        # longest word plus the caption's horizontal inset, border and grid gap.
        compact_insets = (_FamilyButton.COMPACT_PREVIEW_WIDTH + _FamilyButton.COMPACT_CAPTION_GAP
                          + _FamilyButton.COMPACT_CAPTION_END + 10)
        column_pitch = (max(140, word_width + compact_insets) if self.compact_cards
                        else max(168, word_width + 2 * _FamilyButton.CAPTION_INSET + 10))
        columns = max(1, min(7, (width + 8) // column_pitch))
        selected = next((family for family, entries in self._family_groups
                         if any(key == self.value for key, *_ in entries)), None)
        key = (columns, tuple(name for name in self._family_cards if name in visible), selected)
        if key == self._family_layout_key:
            return
        self._family_layout_key = key
        for card, _favourite, _preview in self._family_cards.values():
            self.family_grid.removeWidget(card)
        for heading in self._family_headings.values():
            self.family_grid.removeWidget(heading)
        for adjustment, _slider, _readout in self._adjustments.values():
            self.family_grid.removeWidget(adjustment)
            adjustment.hide()
        for column in range(7):
            self.family_grid.setColumnStretch(column, int(column < columns))
        row = 0
        self._family_grid_positions = {}
        for title, families in self._family_sections:
            names = [name for name, _entries in families if name in visible and name in self._family_cards]
            heading = self._family_headings[title]
            heading.setVisible(bool(names))
            if not names:
                continue
            self.family_grid.addWidget(heading, row, 0, 1, columns)
            row += 1
            cards = [(name, self._family_cards[name][0]) for name in names]
            for start in range(0, len(cards), columns):
                chunk = cards[start:start + columns]
                for index, (name, card) in enumerate(chunk):
                    self.family_grid.addWidget(card, row, index)
                    self._family_grid_positions[name] = (row, index)
                row += 1
                if selected in names and any(name == selected for name, _card in chunk):
                    adjustment = self._adjustments[selected][0]
                    if len(self._family_entries[selected]) > 1:
                        self.family_grid.addWidget(adjustment, row, 0, 1, columns)
                        adjustment.show()
                        row += 1

    def _layout_category_buttons(self):
        buttons = tuple(self.category_buttons.values())
        gap = self.category_bar.layout().spacing() * (len(buttons) - 1)
        full_width = sum(button.fontMetrics().horizontalAdvance(tr(name)) + 20
                         for name, button in self.category_buttons.items()) + gap
        compact = self.category_bar.width() < full_width
        if compact == self._category_compact:
            return
        self._category_compact = compact
        for index, (name, button) in enumerate(self.category_buttons.items()):
            label = tr(_SHORT_CATEGORIES[index] if compact and not self._independent_catalogue else name)
            button.setText(label.replace("&", "&&"))
            stretch = (1 if len(buttons) == 2 and self.preview_factory is not None
                       else max(1, button.fontMetrics().horizontalAdvance(label) + 20))
            self.category_bar.layout().setStretch(index, stretch)

    def _focus_neighbour(self, family, delta):
        visible = [name for name, (card, _favourite, _preview) in self._family_cards.items()
                   if not card.isHidden()]
        if family in visible:
            self._family_buttons[visible[(visible.index(family) + delta) % len(visible)]].setFocus()

    def _toggle_favourite(self, family, checked):
        if checked:
            self._favourites.add(family)
        else:
            self._favourites.discard(family)
        self._apply_family_filter()
        self._refresh_featured()
        self._save_browser()
        if self._on_favourites_change is not None:
            self._on_favourites_change([effect_gallery.family_id(entries[0][0])
                                       for name, entries in self._family_groups if name in self._favourites])

    def set_favourites(self, favourites):
        self._favourites = {family for family, entries in self._family_groups
                            if effect_gallery.family_id(entries[0][0]) in favourites}
        self._apply_family_filter()

    def _refresh_featured(self):
        if not hasattr(self, "featured_layout"):
            return
        if self._independent_catalogue:
            self.featured_scroll.hide()
            self.featured_intensity.hide()
            return
        restore_focus = getattr(self, "_restore_featured_focus", None)
        if restore_focus is None and QApplication.focusWidget() in self.featured_buttons.values():
            restore_focus = next((key for key, button in self.featured_buttons.items()
                                  if button is QApplication.focusWidget()), None)
        while self.featured_layout.count():
            widget = widgets.take_widget(self.featured_layout)
            if widget is not None:
                for key, button in self.featured_buttons.items():
                    picture = self._featured_previews.get(key)
                    if button is widget and picture is not None and picture.parentWidget() is button:
                        button.layout().removeWidget(picture)
                        picture.setParent(None)
                widget.deleteLater()
        self.featured_buttons = {}
        from core import design_browser
        entries = design_browser.featured_styles(
            self._family_groups, self.value, self._favourites, self._featured_recent, limit=5)
        # A picture over three lines of words.
        tile = QSize(theme.widen_with_text(86), 78 + 3 * (theme.grow_with_text(16) - 16))
        for key, name, detail in entries:
            is_new = key in self._featured_recent and key not in self._seen_styles
            tile_detail = f"{tr('New')} · {detail}" if is_new and detail else tr("New") if is_new else detail
            tile_name = name.replace(" ", "\n", 1) if len(name) > 12 and " " in name else name
            tile_copy = f"{tile_name}\n{tr('New')}" if is_new else tile_name
            button = QPushButton()
            button.setProperty("vernier", "choice")
            button.setCheckable(True)
            button.setChecked(key == self.value)
            button.setFixedSize(tile)
            tile_layout = QVBoxLayout(button)
            tile_layout.setContentsMargins(3, 2, 3, 2)
            tile_layout.setSpacing(0)
            picture = self._featured_previews.get(key)
            if picture is None and self.preview_factory is not None:
                picture = self.preview_factory(key)
                picture.setFixedHeight(28)
                self._featured_previews[key] = picture
            if picture is not None:
                picture.setParent(button)
                tile_layout.addWidget(picture)
            label = widgets.label(tile_copy, "small", wrap=True)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            tile_layout.addWidget(label, 1)
            button.setAccessibleName(f"{name}, {tr('New')}" if is_new else name)
            button.setAccessibleDescription(tile_detail)
            button.clicked.connect(lambda _checked=False, selected=key: self._select_featured(selected))
            self.featured_layout.addWidget(button)
            self.featured_buttons[key] = button
        all_styles_text = self._all_styles_label or tr("All styles")
        all_styles = QPushButton()
        all_styles.setProperty("vernier", "choice")
        all_styles.setFixedSize(tile)
        all_styles.setText(_tile_text(all_styles, all_styles_text))
        all_styles.setAccessibleName(all_styles_text)
        all_styles.clicked.connect(self._open_full_catalogue)
        if self._on_shuffle is not None:
            shuffle = QPushButton()
            shuffle.setEnabled(self._enabled)
            shuffle.setProperty("vernier", "choice")
            shuffle.setFixedSize(tile)
            shuffle.setText(_tile_text(shuffle, tr("Shuffle")))
            shuffle.setAccessibleName(tr("Shuffle"))
            shuffle.setAccessibleDescription(tr("Choose Favourites, All styles, or Off."))
            shuffle.setToolTip(tr("Choose Favourites, All styles, or Off."))
            shuffle.clicked.connect(self._show_shuffle_menu)
            self.featured_layout.addWidget(shuffle)
            self.featured_buttons["__shuffle__"] = shuffle
        self.featured_layout.addWidget(all_styles)
        self.featured_buttons["__all__"] = all_styles
        self.featured_strip.setFixedSize(self.featured_layout.sizeHint())
        self.featured_scroll.setFixedHeight(tile.height() + 8)
        self.featured_scroll.setVisible(bool(entries) and not self.expanded)
        self._refresh_featured_intensity()
        if restore_focus in self.featured_buttons:
            self.featured_buttons[restore_focus].setFocus(Qt.FocusReason.OtherFocusReason)

    def _select_featured(self, key):
        self._restore_featured_focus = key
        try:
            self._select_card_effect(key)
        finally:
            self._restore_featured_focus = None

    def _refresh_featured_intensity(self):
        selected = next(((family, styles) for family, styles in self._family_groups
                         if any(key == self.value for key, _name, _detail in styles)), None)
        if self.expanded or selected is None:
            self.featured_intensity.hide()
            return
        family, styles = selected
        if family not in self._intensity_families:
            self.featured_intensity.hide()
            return
        if self._featured_intensity_family != family:
            if self._featured_intensity_choice is not None:
                widgets.detach_widget(self._featured_intensity_choice.view).setParent(None)
            self._featured_intensity_family = family
            choices = [(key, detail) for key, _name, detail in styles]
            self._featured_intensity_choice = widgets.Choice(
                choices, columns=3, current=self.value, on_change=self._select_card_effect,
                parent=self.featured_intensity)
            self.featured_intensity.layout().addWidget(self._featured_intensity_choice.view, 1)
            self._featured_intensity_choice.view.setAccessibleName(
                tr("{family} intensity").format(family=family))
        self._featured_intensity_choice.set_value(self.value)
        self.featured_intensity.show()

    def _show_shuffle_menu(self):
        with widgets.transient(QMenu(self.featured_buttons["__shuffle__"])) as menu:
            styles = design_browser.playlist_styles(self._family_groups, self._favourites)
            for title, mode in ((tr("Favourites"), "favourites"), (tr("All styles"), "all"), (tr("Off"), "off")):
                action = menu.addAction(title)
                action.setEnabled(bool(styles) if mode == "favourites" else True)
                action.triggered.connect(lambda _checked=False, mode=mode: self._choose_shuffle(mode))
            menu.exec(self.featured_buttons["__shuffle__"].mapToGlobal(
                self.featured_buttons["__shuffle__"].rect().bottomLeft()))

    def _choose_shuffle(self, mode):
        if self._on_shuffle is None or not self._enabled:
            return
        styles = design_browser.playlist_styles(self._family_groups, self._favourites)
        value = styles if mode == "favourites" else None if mode == "all" else []
        if mode != "favourites" or styles:
            self._on_shuffle(value)

    def _open_full_catalogue(self):
        if not self.expanded:
            self.disclosure.setChecked(True)

    def reveal_for_search(self):
        # Navigation must not overwrite the user's saved category or expansion preference.
        callback, self._on_browser_change = self._on_browser_change, None
        try:
            self.search.clear()
            self._set_category(N_('All'))
            self._open_full_catalogue()
        finally:
            self._on_browser_change = callback

    def _select_card_effect(self, effect):
        if not self._enabled:
            self.set_value(self.value)
            self._on_audition(effect)
            return
        self.set_value(effect)
        self._mark_seen(effect)
        self._on_audition(None)
        self._on_change()

    def _select_family(self, family):
        entries = self._family_entries[family]
        effect = effect_gallery.representative(entries, self.value)
        self._select_card_effect(effect)

    def _apply_family_filter(self):
        visible = {name for name, _entries in filter_family_groups(
            self._family_groups, self._category, self.search.text(), self._favourites)}
        for name, (card, favourite, _preview) in self._family_cards.items():
            card.setVisible(name in visible)
            favourite.setChecked(name in self._favourites)
        self._layout_family_cards()
        self.empty.setVisible(not bool(visible))
        self._gallery_tick()

    def _gallery_tick(self):
        if not self._independent_catalogue:
            return
        reduced = system_reduced_motion()
        rates = []
        pointer = QCursor.pos()
        for family, (card, _favourite, picture) in self._family_cards.items():
            if picture is None:
                continue
            if not on_screen(picture):
                self._gallery_visible.discard(picture)
                picture.playing_since = None
                picture._image = None
                design_policy.SURFACES.release(picture)
                continue
            # Every other card holds its still: thirty playing at once made the page lag.
            near = card.rect().adjusted(-NEAR, -NEAR, NEAR, NEAR).contains(card.mapFromGlobal(pointer))
            if reduced or not near:
                if picture in self._gallery_visible:
                    self._gallery_visible.discard(picture)
                    picture.playing_since = None
                    picture.update()
                continue
            if picture not in self._gallery_visible:
                self._gallery_visible.add(picture)
                picture._frame_budget.reset()
                picture.playing_since = time.monotonic()
            if picture._frame_budget.rate:
                rates.append(picture._frame_budget.rate)
                picture.update()
        # With every card still, the tick only watches for the pointer coming near.
        rate = min(rates) if rates else POINTER_WATCH_RATE
        self._gallery_timer.setInterval(frame_interval_ms(self.view, rate))

    def _stop_gallery(self):
        self._gallery_timer.stop()
        self._gallery_visible.clear()
        for _card, _favourite, picture in self._family_cards.values():
            if picture is not None:
                picture.playing_since = None
                picture._image = None
                design_policy.SURFACES.release(picture)

    def _fit_height(self, *_ignored):
        if self._independent_catalogue:
            return
        self.list.ensurePolished()
        self.list.doItemsLayout()
        rows = []
        for group in self._groups:
            if not group.isHidden():
                rows.append(group)
                if group.isExpanded():
                    rows.extend(group.child(index) for index in range(group.childCount())
                                if not group.child(index).isHidden())
        height = sum(self.list.visualItemRect(item).height() for item in rows)
        self.list.setFixedHeight(height + 2 * self.list.frameWidth())
        self.list.setVisible(bool(rows))

    def _cancel_hover(self):
        self._hover_timer.stop()
        self._hovered_item = None
        self.stop_showcase()
        self._on_audition(None)

    def _hovered(self, item, _column):
        if self._hover_scrolling:
            return
        if item not in self.group_previews and not self._effect_visible(item):
            self._cancel_hover()
            return
        self._hovered_item = item
        self._hover_timer.start()

    def _preview_hover(self):
        item = self._hovered_item
        if item in self.group_previews or self._effect_visible(item):
            self._focused(item, None)

    def _release_hidden_previews(self, *_args):
        for picture in self.group_previews.values():
            if not on_screen(picture):
                picture._image = None
                design_policy.SURFACES.release(picture)

    @staticmethod
    def _effect_visible(item):
        if item is None or item.parent() is None:
            return False
        while item is not None:
            if item.isHidden():
                return False
            parent = item.parent()
            if parent is not None and not parent.isExpanded():
                return False
            item = parent
        return True

    def _focused(self, item, _previous):
        self._hover_timer.stop()
        if item is not None:
            if item in self.group_previews:
                self._on_audition(None)
                self._showcase(item)
                return
            self.stop_showcase()
            self._on_audition(item.data(0, Qt.ItemDataRole.UserRole) if self._effect_visible(item) else None)
            page = self.view.parentWidget()
            while page is not None and not isinstance(page, QScrollArea):
                page = page.parentWidget()
            rect = self.list.visualItemRect(item)
            if page is not None and not rect.isEmpty():
                point = self.list.viewport().mapTo(page.widget(), rect.center())
                page.ensureVisible(0, point.y(), 0, rect.height() // 2 + 4)

    def _showcase(self, group):
        if self._independent_catalogue:
            return
        if group is self._showcase_group and self._showcase_timer.isActive():
            return
        self.stop_showcase()
        picture = self.group_previews.get(group)
        if picture is None or group.isHidden() or system_reduced_motion():
            return
        picture._frame_budget.reset()
        self._showcase_group = group
        self._showcase_started = time.monotonic()
        picture.playing_since = self._showcase_started
        start_paced(self._showcase_timer, picture, PREVIEW_MAX_RATE)
        self._showcase_tick()

    def _showcase_tick(self):
        group = self._showcase_group
        picture = self.group_previews.get(group)
        if picture is None or not picture._frame_budget.rate or not on_screen(picture) or system_reduced_motion():
            self.stop_showcase()
            return
        interval = frame_interval_ms(picture, picture._frame_budget.rate)
        if self._showcase_timer.interval() != interval:
            self._showcase_timer.setInterval(interval)
        entries = [group.child(i) for i in range(group.childCount()) if not group.child(i).isHidden()]
        if not entries:
            self.stop_showcase()
            return
        elapsed = time.monotonic() - self._showcase_started
        entry = entries[int(elapsed / effects.PREVIEW_LOOP_S) % len(entries)]
        key = entry.data(0, Qt.ItemDataRole.UserRole)
        if picture.effect_id != key:
            picture.set_effect(key, picture.crossing_style, picture.switching)
            picture.playing_since = time.monotonic()
        self._group_captions[group].setText(entry.text(0).split("\n")[0])
        picture.update()

    def stop_showcase(self):
        self._showcase_timer.stop()
        picture = self.group_previews.get(self._showcase_group)
        self._showcase_group = None
        if picture is not None:
            picture.playing_since = None
            picture.update()

    def _commit(self, item):
        if self._enabled and self._effect_visible(item):
            effect = item.data(0, Qt.ItemDataRole.UserRole)
            self.set_value(effect)
            self._mark_seen(effect)
            self._on_audition(None)
            self._on_change()

    def _mark_seen(self, effect):
        if effect in self._featured_recent and effect not in self._seen_styles:
            self._seen_styles.add(effect)
            self._save_browser()
            self._refresh_featured()

    def set_value(self, value):
        self._hover_timer.stop()
        self._hovered_item = None
        self.value = value
        blocked = self.list.blockSignals(True)
        for key, item in self._items.items():
            if key == value:
                item.setCheckState(0, Qt.CheckState.Checked)
            else:
                item.setData(0, Qt.ItemDataRole.CheckStateRole, None)
        expanded = [(group, group.isExpanded()) for group in self._groups]
        current = self._items.get(value)
        if current is not None and not current.parent().isExpanded():
            current = current.parent()
        self.list.setCurrentItem(current)
        # Qt may scroll a new current child into view by expanding its parents. A reflected
        # setting must not undo the user's disclosure choices.
        for group, was_expanded in expanded:
            group.setExpanded(was_expanded)
        self.list.blockSignals(blocked)
        for family, (card, _favourite, preview) in self._family_cards.items():
            entries = self._family_entries[family]
            selected = any(key == value for key, _name, _detail in entries)
            self._family_buttons[family].setChecked(selected)
            selected_detail = next((detail for key, _name, detail in entries if key == value), "")
            self._family_buttons[family].metadata.clear()
            representative = effect_gallery.representative(entries, value)
            self._family_buttons[family].setProperty("effect_id", representative)
            self._family_buttons[family].setAccessibleDescription(
                next(detail for key, _name, detail in entries if key == representative))
            adjustment, slider, readout = self._adjustments[family]
            if slider is not None and selected:
                blocked = slider.blockSignals(True)
                slider.setValue(next(index for index, entry in enumerate(entries) if entry[0] == value))
                slider.blockSignals(blocked)
                readout.setText(next(name for key, name, _detail in entries if key == value))
                slider.setAccessibleDescription(readout.text())
            if selected and preview is not None:
                preview.set_effect(value, preview.crossing_style, preview.switching)
            for button in card.findChildren(QPushButton):
                effect = button.property("effect_id")
                if effect is not None:
                    button.setChecked(effect == value)
        self._refresh_featured()
        self._layout_family_cards()
        for key, button in self._tier_buttons.items():
            button.setChecked(key == value)
        self._fit_height()

    def set_detail(self, key, detail):
        item = self._items.get(key)
        if item is not None:
            if self.group_previews:
                item.setText(0, f"{item.text(0).split(chr(10))[0]}\n{detail}")
            item.setToolTip(0, detail)
            item.setData(0, Qt.ItemDataRole.AccessibleDescriptionRole, detail)
            item.setData(0, Qt.ItemDataRole.UserRole + 1,
                         f"{item.parent().text(0)} {item.text(0)} {detail}".casefold())
            family = item.parent().text(0)
            entries = tuple((effect, name, detail if effect == key else previous)
                            for effect, name, previous in self._family_entries[family])
            self._family_entries[family] = entries
            self._family_groups = [(name, entries if name == family else values)
                                   for name, values in self._family_groups]
            button = self._tier_buttons.get(key)
            if button is not None:
                name = next(name for effect, name, _detail in entries if effect == key)
                intensity = family in self._intensity_families
                if intensity:
                    button.setText(detail)
                    button.setAccessibleName(tr("{family}: {intensity}, {effect}").format(
                        family=family, intensity=detail, effect=name))
                button.setToolTip(name if intensity else f"{name}\n{detail}")
                button.setAccessibleDescription(detail)
                if key == effect_gallery.representative(entries, self.value):
                    self._family_buttons[family].setAccessibleDescription(detail)
                self._family_tiers[family].refresh_metrics()

    def set_enabled(self, enabled):
        self._enabled = bool(enabled)
        for adjustment, _slider, _readout in self._adjustments.values():
            adjustment.setEnabled(enabled)
        shuffle = self.featured_buttons.get("__shuffle__")
        if shuffle is not None:
            shuffle.setEnabled(enabled)
        self.list.setAccessibleDescription(
            tr("Preview only while following another computer's design.") if not enabled else
            tr("Up and Down browse groups and effects. Left and Right collapse or expand groups. Enter or Space selects an effect or toggles a group. Escape restores the saved effect."))

    def visible_values(self):
        if not self._independent_catalogue:
            return [key for _family, entries in filter_family_groups(
                self._family_groups, query=self.search.text()) for key, _name, _detail in entries]
        visible_families = {name for name, (card, _favourite, _preview) in self._family_cards.items()
                            if not card.isHidden()}
        return [key for family, entries in self._family_groups if family in visible_families
                for key, _name, _detail in entries]

    def _filter(self, text):
        self._hover_timer.stop()
        self.stop_showcase()
        query = text.casefold()
        if query and self._search_expansions is None:
            self._search_expansions = [(group, group.isExpanded()) for group in self._groups]
        for item in self._items.values():
            item.setHidden(query not in item.data(0, Qt.ItemDataRole.UserRole + 1))
        for group in self._groups:
            matches = any(not group.child(index).isHidden() for index in range(group.childCount()))
            group.setHidden(not matches)
            if query and matches:
                group.setExpanded(True)
        if not query and self._search_expansions is not None:
            for group, expanded in self._search_expansions:
                group.setExpanded(expanded)
            self._search_expansions = None
        if self._independent_catalogue:
            self._apply_family_filter()
        self.empty.setVisible(not self.visible_values())
        self._fit_height()
        self._on_audition(None)

    @theme.qt_override
    def eventFilter(self, watched, event):
        if watched is self.view:
            if event.type() == QEvent.Type.Show and self._independent_catalogue and self.expanded:
                self._gallery_tick()
                self._gallery_timer.start()
            elif event.type() == QEvent.Type.Hide:
                self._stop_gallery()
        if event.type() == QEvent.Type.Resize:
            if watched is self.family_area:
                self._layout_family_cards()
            elif watched is self.category_bar:
                self._layout_category_buttons()
        effect_id = watched.property("effect_id") if hasattr(watched, "property") else None
        if effect_id is not None and event.type() == QEvent.Type.Enter:
            self._on_audition(effect_id)
        if watched is self.list.viewport() and event.type() == QEvent.Type.Resize:
            if event.size().width() != event.oldSize().width():
                self._fit_height()
        if event.type() == QEvent.Type.Wheel:
            self._hover_scrolling = True
            self._cancel_hover()
        elif event.type() == QEvent.Type.MouseMove:
            self._hover_scrolling = False
        if event.type() == QEvent.Type.Enter:
            group = next((group for group, section in self.group_views.items() if section is watched), None)
            if group is not None:
                self._hovered(group, 0)
        if event.type() == QEvent.Type.Hide:
            self.stop_showcase()
            self._release_hidden_previews()
        if event.type() == QEvent.Type.KeyPress:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space) and watched is self.list:
                item = self.list.currentItem()
                if item is not None and item.parent() is None:
                    item.setExpanded(not item.isExpanded())
                else:
                    self._commit(item)
                return True
            if event.key() == Qt.Key.Key_Escape:
                self._cancel_hover()
                self.set_value(self.value)
                if self.group_previews and isinstance(self.view.window(), QDialog):
                    self.view.window().close()
                return True
            if event.key() == Qt.Key.Key_Down and watched is self.search:
                if self._independent_catalogue:
                    button = next((self._family_buttons[family]
                                   for family, (card, _favourite, _preview) in self._family_cards.items()
                                   if not card.isHidden()), None)
                    if button is not None:
                        button.setFocus()
                    return True
                item = next((group for group in self._groups if not group.isHidden()), None)
                self.list.setFocus()
                self.list.setCurrentItem(item)
                return True
        if event.type() in (QEvent.Type.Leave, QEvent.Type.FocusOut, QEvent.Type.Hide):
            self._cancel_hover()
        elif event.type() == QEvent.Type.FocusIn and watched is self.list:
            self._focused(self.list.currentItem(), None)
        return False
