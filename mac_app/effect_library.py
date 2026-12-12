"""The native family-card picker for the top-level Design page."""

import math
import time

import AppKit
import objc

from core.i18n import tr
from core import design_browser, effect_gallery
import theme
import widgets
from frame_clock import FrameClock, PREVIEW_MAX_RATE

_CATEGORIES = ("All", "Favourites", "Light & Optics", "Portals & Energy",
               "Physical & Craft", "Comic & Arcade")
_SHORT_CATEGORIES = ("All", "Stars", "Light", "Energy", "Craft", "Arcade")
# How close, in points, the pointer comes to a family card before it plays.
NEAR = 24


from colour_choice import PaletteChoice


class _FamilySearchDelegate(AppKit.NSObject):
    owner = None

    def controlTextDidChange_(self, _notification):
        self.owner.refresh()


class _GalleryGrid(AppKit.NSView):
    owner = None

    def layout(self):
        objc.super(_GalleryGrid, self).layout()
        if self.owner is not None:
            self.owner.arrange(self.bounds().size.width)


class _CategoryRow(AppKit.NSView):
    owner = None

    def layout(self):
        objc.super(_CategoryRow, self).layout()
        if self.owner is not None:
            self.owner.arrange_categories(self.bounds().size.width)


class _Star(widgets.Pressable):
    starred = False

    def drawRect_(self, _rect):
        width, height = self.bounds().size
        path = AppKit.NSBezierPath.bezierPath()
        for index in range(10):
            angle = math.pi / 2 + index * math.pi / 5
            radius = 8 if index % 2 == 0 else 3.7
            point = (width / 2 + math.cos(angle) * radius,
                     height / 2 + math.sin(angle) * radius)
            (path.moveToPoint_ if index == 0 else path.lineToPoint_)(point)
        path.closePath()
        theme.colour("signal" if self.starred else "ink_2").set()
        path.setLineWidth_(1.5)
        if self.starred:
            path.fill()
        path.stroke()


class _FeaturedStrip(AppKit.NSView):
    """The quick-pick tiles in rows that wrap to the width offered, so nothing scrolls sideways."""
    PITCH = 94

    def isFlipped(self):
        return True

    def layout(self):
        objc.super(_FeaturedStrip, self).layout()
        width = self.bounds().size.width
        tiles = [view for view in self.subviews() if not view.isHidden()]
        columns = max(1, int((width + 8) // self.PITCH)) if width > 0 else max(1, len(tiles))
        for index, view in enumerate(tiles):
            view.setFrameOrigin_(((index % columns) * self.PITCH, (index // columns) * 86))
        rows = max(1, -(-len(tiles) // columns))
        if self.rows_height.constant() != rows * 86 - 8:
            self.rows_height.setConstant_(rows * 86 - 8)


class _FamilyCard(AppKit.NSView):
    def hitTest_(self, point):
        hit = objc.super(_FamilyCard, self).hitTest_(point)
        if hit is None:
            return None
        for control in (self.star_button, self.tier_control):
            if hit is control or hit.isDescendantOf_(control):
                return hit
        return self.choose_button


class EffectLibrary:
    """Category chips, searchable family cards and direct intensity choices."""

    def __init__(self, groups, on_change=None, on_audition=None, preview_factory=None,
                 browser_state=None, on_browser_change=None, on_shuffle=None, all_styles_label=None,
                 featured_recent=()):
        self.on_change = on_change
        self.on_audition = on_audition
        # Set, the app shows the full catalogue itself in place of the deck instead of opening it here.
        self.on_catalogue = None
        self.enabled = True
        self._value = None
        self.preview_value = None
        self.entries = []
        self.groups = []
        self.favourites = design_browser.family_names(groups, browser_state) if browser_state is not None else set()
        self.on_browser_change = on_browser_change
        self.on_shuffle = on_shuffle
        self.all_styles_label = all_styles_label
        self.featured_recent = tuple(featured_recent)
        self._saved_favourites = browser_state["favourites"] if browser_state is not None else []
        self._seen_styles = set(browser_state.get("seen_styles", ())) if browser_state is not None else set()
        self.expanded = browser_state["expanded"] if browser_state is not None else True
        self.preview_factory = preview_factory
        self.family_cards = {}
        self.visible_families = []
        self._category = browser_state["category"] if browser_state is not None else "All"
        self.clock = None
        self.active = False
        self.view = widgets.stack(spacing=10)
        self.view.setIdentifier_("design-family-picker")
        self.featured_strip = _FeaturedStrip.alloc().init()
        self.featured_strip.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.featured_strip.rows_height = self.featured_strip.heightAnchor().constraintEqualToConstant_(78)
        self.featured_strip.rows_height.setActive_(True)
        self.featured_scroll = self.featured_strip
        widgets.add(self.view, self.featured_scroll)
        self.featured_intensity_row = widgets.stack(spacing=8)
        widgets.add(self.view, self.featured_intensity_row)
        self.featured_intensity_row.setHidden_(True)
        self.featured_intensity = None
        self._featured_intensity_family = None
        self.featured_buttons = {}
        self.featured_previews = {}
        self.disclosure = widgets.action_button(self._disclosure_title(),
                                               self.toggle_expanded)
        self.disclosure.view.setAccessibilityExpanded_(self.expanded)
        self.disclosure.view.setHidden_(not self.expanded)
        widgets.add(self.view, self.disclosure.view, full_width=False)
        self.content = widgets.stack(spacing=10)
        widgets.add(self.view, self.content)
        self.content.setHidden_(not self.expanded)
        self.category_bar = _CategoryRow.alloc().init()
        self.category_bar.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.category_bar.owner = self
        widgets.size(self.category_bar, height=32)
        self.category_buttons = {}
        for category in _CATEGORIES:
            button = widgets.pressable(lambda category=category: self._set_filter(category),
                                       "ground", radius=theme.RADIUS["button"], role=AppKit.NSAccessibilityRadioButtonRole)
            button.setTranslatesAutoresizingMaskIntoConstraints_(True)
            button.setAccessibilityLabel_(tr(category))
            button.setToolTip_(tr(category))
            label = widgets.Label(tr(category), theme.TYPE["small"], 500,
                                  align=AppKit.NSTextAlignmentCenter)
            label.view.setTranslatesAutoresizingMaskIntoConstraints_(True)
            button.addSubview_(label.view)
            self.category_bar.addSubview_(button)
            self.category_buttons[category] = (button, label)
        widgets.add(self.content, self.category_bar)
        field, self.search = widgets.field(mono=False)
        self.search.setPlaceholderString_(tr("Find an animation"))
        self.search.setAccessibilityLabel_(tr("Search designs"))
        self.search_delegate = _FamilySearchDelegate.alloc().init()
        self.search_delegate.owner = self
        self.search.setDelegate_(self.search_delegate)
        widgets.add(self.content, field)
        self.cards = _GalleryGrid.alloc().init()
        self.cards.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.cards.owner = self
        self.cards_height = self.cards.heightAnchor().constraintEqualToConstant_(0)
        self.cards_height.setActive_(True)
        widgets.add(self.content, self.cards)
        self.empty = widgets.note(tr("No designs found. Try another search or category."))
        widgets.add(self.content, self.empty.view)
        self.set_groups(groups)

    def set_groups(self, groups):
        self.groups = [(str(name), tuple(styles)) for name, styles in groups]
        self.entries = [entry for _name, styles in self.groups for entry in styles]
        for child in list(self.cards.subviews()):
            child.removeFromSuperview()
        self.family_cards = {name: self._make_card(name, styles) for name, styles in self.groups if styles}
        self.refresh()

    def _refresh_featured(self):
        window = self.view.window()
        responder = window.firstResponder() if window is not None else None
        restore_focus = getattr(self, "_restore_featured_focus", None)
        if restore_focus is None:
            for key, button in self.featured_buttons.items():
                view = button.view if hasattr(button, "view") else button
                if responder is view or (isinstance(responder, AppKit.NSView)
                                         and responder.isDescendantOf_(view)):
                    restore_focus = key
                    break
        for button in self.featured_buttons.values():
            view = button.view if hasattr(button, "view") else button
            view.removeFromSuperview()
        self.featured_buttons = {}
        entries = design_browser.featured_styles(
            self.groups, self._value, self.favourites, self.featured_recent, limit=5)
        for index, (key, name, detail) in enumerate(entries):
            is_new = key in self.featured_recent and key not in self._seen_styles
            tile_detail = f"{tr('New')} · {detail}" if is_new and detail else tr("New") if is_new else detail
            tile_name = name.replace(" ", "\n", 1) if len(name) > 12 and " " in name else name
            tile_copy = f"{tile_name}\n{tr('New')}" if is_new else tile_name
            button = widgets.pressable(lambda key=key: self._select_featured(key), "panel", radius=6,
                                       role=AppKit.NSAccessibilityRadioButtonRole)
            widgets.size(button, width=86, height=78)
            picture = self.featured_previews.get(key)
            if picture is None and self.preview_factory is not None:
                picture = self.preview_factory(lambda key=key: key)
                picture.setAccessibilityElement_(False)
                self.featured_previews[key] = picture
            if picture is not None:
                button.addSubview_(picture)
                widgets.pin(picture, button, insets=(3, 4, 47, 4))
            label = widgets.Label(tile_copy, theme.TYPE["small"], 500,
                                  align=AppKit.NSTextAlignmentCenter, wrap=True)
            label.view.setAccessibilityElement_(False)
            button.addSubview_(label.view)
            widgets.pin(label.view, button, insets=(31 if picture is not None else 4, 4, 4, 4))
            button.setAccessibilityLabel_(f"{name}, {tr('New')}" if is_new else name)
            button.setAccessibilityHelp_(tile_detail)
            button.setAccessibilityValue_(int(key == self._value))
            widgets.paint(button, "panel", "signal" if key == self._value else "rule", theme.RADIUS["field"])
            button.layer().setBorderWidth_(2 if key == self._value else 1)
            self.featured_strip.addSubview_(button)
            self.featured_buttons[key] = button
        all_styles_text = self.all_styles_label or tr("All styles")
        all_styles = widgets.action_button(all_styles_text.replace(" ", "\n", 1),
                                           self.open_catalogue)
        widgets.size(all_styles.view, width=86, height=78)
        all_styles.view.setAccessibilityLabel_(all_styles_text)
        offset = len(entries)
        if self.on_shuffle is not None:
            shuffle = widgets.action_button(tr("Shuffle"), self._show_shuffle_menu)
            shuffle.set_enabled(self.enabled)
            widgets.size(shuffle.view, width=86, height=78)
            shuffle.view.setToolTip_(tr("Choose Favourites, All styles, or Off."))
            shuffle.view.setAccessibilityHelp_(tr("Choose Favourites, All styles, or Off."))
            self.featured_strip.addSubview_(shuffle.view)
            self.featured_buttons["__shuffle__"] = shuffle
            offset += 1
        self.featured_strip.addSubview_(all_styles.view)
        self.featured_buttons["__all__"] = all_styles
        self.featured_strip.setNeedsLayout_(True)
        self.featured_scroll.setHidden_(not bool(entries) or self.expanded)
        self._refresh_featured_intensity()
        if restore_focus and window is not None:
            target = self.featured_buttons.get(restore_focus)
            if target is not None:
                target_view = target.view if hasattr(target, "view") else target
                window.makeFirstResponder_(target_view)

    def _select_featured(self, key):
        self._restore_featured_focus = key
        try:
            self._choose(key)
        finally:
            self._restore_featured_focus = None

    def _refresh_featured_intensity(self):
        selected = next(((family, styles) for family, styles in self.groups
                         if any(key == self._value for key, _name, _detail in styles)), None)
        if self.expanded or selected is None:
            self.featured_intensity_row.setHidden_(True)
            return
        family, styles = selected
        tiers = tuple(detail for _key, _name, detail in styles)
        if tiers != tuple(tr(name) for name in ("Quiet", "Medium", "Showpiece")):
            self.featured_intensity_row.setHidden_(True)
            return
        if self._featured_intensity_family != family:
            if self.featured_intensity is not None:
                self._featured_intensity_host.removeFromSuperview()
            self._featured_intensity_family = family
            self.featured_intensity = widgets.Segmented(
                [(key, detail) for key, _name, detail in styles], columns=3, on_change=self._choose)
            self._featured_intensity_host = widgets.field_row(tr("Intensity"), self.featured_intensity.view)[0]
            widgets.add(self.featured_intensity_row, self._featured_intensity_host)
        self.featured_intensity.value = self._value
        self.featured_intensity_row.setHidden_(False)

    def _show_shuffle_menu(self):
        menu = AppKit.NSMenu.alloc().initWithTitle_(tr("Shuffle"))
        styles = design_browser.playlist_styles(self.groups, self.favourites)
        targets = []
        choices = [(tr("Favourites"), "favourites"), (tr("All styles"), "all"), (tr("Off"), "off")]
        for title, mode in choices:
            item = menu.addItemWithTitle_action_keyEquivalent_(title, "fire:", "")
            target = widgets.callback_target(lambda mode=mode: self._choose_shuffle(mode))
            item.setTarget_(target)
            item.setEnabled_(bool(styles) if mode == "favourites" else True)
            targets.append(target)
        self._shuffle_menu_targets = targets
        self._shuffle_menu = menu
        menu.popUpMenuPositioningItem_atLocation_inView_(None, (0, 0), self.featured_buttons["__shuffle__"].view)

    def _choose_shuffle(self, mode):
        if self.on_shuffle is None or not self.enabled:
            return
        styles = design_browser.playlist_styles(self.groups, self.favourites)
        value = styles if mode == "favourites" else None if mode == "all" else []
        if mode != "favourites" or styles:
            self.on_shuffle(value)

    def _set_filter(self, value):
        self._category = value
        self.refresh()
        self._save_browser()

    def open_catalogue(self):
        if self.on_catalogue is not None:
            self.on_catalogue(self)
        else:
            self.toggle_expanded()

    def toggle_expanded(self):
        self.expanded = not self.expanded
        self.content.setHidden_(not self.expanded)
        self.disclosure.view.setHidden_(not self.expanded)
        self._refresh_featured()
        self.disclosure.set_title(self._disclosure_title())
        self.disclosure.view.setAccessibilityExpanded_(self.expanded)
        if not self.expanded:
            self.cancel()
        self.set_active(self.active)
        self._save_browser()

    def _disclosure_title(self):
        if self.expanded:
            return tr("Hide styles") if self.all_styles_label else tr("Hide effects")
        return self.all_styles_label or tr("Show effects")

    def _save_browser(self):
        if self.on_browser_change is not None:
            state = design_browser.snapshot(self.groups, self._category, self.favourites, self.expanded,
                                            self._saved_favourites, self._seen_styles)
            self._saved_favourites = state["favourites"]
            self._seen_styles = set(state["seen_styles"])
            self.on_browser_change(state)

    def _make_card(self, name, styles):
        card = widgets.card(radius=theme.RADIUS["field"], cls=_FamilyCard)
        card.setTranslatesAutoresizingMaskIntoConstraints_(True)
        body = widgets.stack(spacing=6)
        card.addSubview_(body)
        widgets.pin(body, card)
        choose = widgets.pressable(lambda: self._choose(self._representative(styles)), "panel")
        choose.setAccessibilityLabel_(tr("Choose {name}").format(name=name))
        choose.setAccessibilityRole_(AppKit.NSAccessibilityRadioButtonRole)
        picture = None
        if self.preview_factory is not None:
            picture = self.preview_factory(lambda: self._representative(styles))
            for constraint in list(picture.constraints()):
                if constraint.firstAttribute() == AppKit.NSLayoutAttributeWidth:
                    constraint.setActive_(False)
            choose.addSubview_(picture)
            widgets.pin(picture, choose)
        widgets.size(choose, height=110)
        body.addArrangedSubview_(choose)
        choose.widthAnchor().constraintEqualToAnchor_(body.widthAnchor()).setActive_(True)
        title_row = widgets.stack(False, spacing=4)
        title = widgets.Label(name, theme.TYPE["body"], 600, wrap=True)
        title.view.setAlignment_(AppKit.NSTextAlignmentCenter)
        title_row.addArrangedSubview_(title.view)
        favourite_label = widgets.Label(tr("Favourite"), theme.TYPE["small"], ink="ink_3")
        title_row.addArrangedSubview_(favourite_label.view)
        favourite = widgets.pressable(lambda: self.toggle_favourite(name), cls=_Star)
        favourite.setAccessibilityRole_(AppKit.NSAccessibilityCheckBoxRole)
        widgets.size(favourite, 30, 30)
        widgets.add(title_row, favourite, full_width=False)
        body.addArrangedSubview_(title_row)
        title_row.widthAnchor().constraintEqualToAnchor_constant_(card.widthAnchor(), -16).setActive_(True)
        meta = widgets.Label(tr("3 intensities" if len(styles) == 3 else "Signature effect"),
                             theme.TYPE["small"], ink="ink_2", wrap=True)
        body.addArrangedSubview_(meta.view)
        meta.view.widthAnchor().constraintEqualToAnchor_constant_(card.widthAnchor(), -16).setActive_(True)
        is_tiered = tuple(detail for _key, _label, detail in styles) == tuple(
            tr(tier) for tier in ("Quiet", "Medium", "Showpiece"))
        tiers = widgets.Segmented([(key, detail if is_tiered else label) for key, label, detail in styles],
                                  columns=len(styles), on_change=self._choose)
        tiers.view.setAccessibilityLabel_(tr("{name} intensity" if is_tiered else "{name} effects").format(name=name))
        widgets.add(body, tiers.view)
        tiers.preference.setPriority_(AppKit.NSLayoutPriorityRequired)
        spacer = widgets.box()
        rest = spacer.heightAnchor().constraintEqualToConstant_(0)
        rest.setPriority_(1)
        rest.setActive_(True)
        widgets.add(body, spacer)
        card.choose_button = choose
        card.star_button = favourite
        card.tier_control = tiers.view
        self.cards.addSubview_(card)
        return dict(view=card, choose=choose, preview=picture, favourite=favourite, favourite_label=favourite_label,
                    tiers=tiers, title=title, meta=meta, styles=styles)

    def _representative(self, styles):
        return next((key for key, _name, _detail in styles if key == self._value), styles[0][0])

    def refresh(self):
        from pages import filter_family_cards
        records = tuple((name, self._family_category(name), styles) for name, styles in self.groups)
        self.visible_families = [name for name, _category, _styles in filter_family_cards(
            records, self._category, self.search.stringValue(), self.favourites)]
        focus = self.view.window().firstResponder() if self.view.window() else None
        for name, item in self.family_cards.items():
            visible = name in self.visible_families
            selected = any(key == self._value for key, _label, _detail in item["styles"])
            item["view"].setHidden_(not visible)
            widgets.paint(item["view"], "panel", "signal" if selected else "rule", theme.RADIUS["field"])
            item["view"].layer().setBorderWidth_(2 if selected else 1)
            item["choose"].setAccessibilityValue_(int(selected))
            item["tiers"].view.setHidden_(not selected or len(item["styles"]) == 1)
            item["tiers"].value = self._value if selected else None
            star = item["favourite"]
            star.starred = name in self.favourites
            star.setAccessibilityValue_(int(star.starred))
            star.setAccessibilityLabel_(tr("Remove {name} from favourites" if star.starred
                                           else "Add {name} to favourites").format(name=name))
            star.setNeedsDisplay_(True)
            if not visible and focus is not None and focus.isKindOfClass_(AppKit.NSView) and focus.isDescendantOf_(item["view"]):
                self.view.window().makeFirstResponder_(self.category_buttons[self._category][0])
        self.empty.view.setHidden_(bool(self.visible_families))
        self._refresh_featured()
        self.arrange(self.cards.bounds().size.width)
        self.arrange_categories(self.category_bar.bounds().size.width)

    def arrange(self, width):
        if width <= 0:
            return
        self.columns = 4 if width >= 1100 else 3 if width >= 480 else 2 if width >= 360 else 1
        cell_width = max(1, (width - 12 * (self.columns - 1)) / self.columns)
        rows = []
        for names in effect_gallery.balanced_rows(self.visible_families, self.columns):
            height = 0
            for name in names:
                item = self.family_cards[name]
                inner_width = cell_width - 2 * theme.tokens.CARD_PADDING
                item["title"].view.setPreferredMaxLayoutWidth_(max(1, inner_width - 38))
                item["meta"].view.setPreferredMaxLayoutWidth_(max(1, inner_width))
                item["tiers"].set_cap(max(1, min(360, inner_width)))
                item["tiers"].set_available_width(inner_width)
                item["view"].setFrameSize_((cell_width, 200))
                height = max(height, item["view"].fittingSize().height)
            rows.append((names, height))
        height = sum(row[1] for row in rows) + max(0, len(rows) - 1) * 12
        if self.cards_height.constant() != height:
            self.cards_height.setConstant_(height)
        top = height
        for names, row_height in rows:
            top -= row_height
            for column, name in enumerate(names):
                self.family_cards[name]["view"].setFrame_(
                    ((column * (cell_width + 12), top), (cell_width, row_height)))
            top -= 12

    def arrange_categories(self, width):
        if width <= 0:
            return
        full_widths = [widgets.attributed(tr(name), theme.TYPE["small"]).size().width + 20 for name in _CATEGORIES]
        short = sum(full_widths) + 5 * 4 > width
        labels = _SHORT_CATEGORIES if short else _CATEGORIES
        widths = [widgets.attributed(tr(name), theme.TYPE["small"]).size().width + (12 if short else 20) for name in labels]
        factor = min(1, max(0, width - 20) / sum(widths))
        left = 0
        for category, title, room in zip(_CATEGORIES, labels, widths):
            button, label = self.category_buttons[category]
            label.set(tr(title), ink="ground" if category == self._category else "ink_2")
            room *= factor
            button.setFrame_(((left, 0), (room, 32)))
            label.view.setFrame_(((0, 7), (room, 18)))
            widgets.paint(button, "ink" if category == self._category else "ground", radius=theme.RADIUS["button"])
            button.setAccessibilityValue_(int(category == self._category))
            left += room + 4

    def set_active(self, active):
        from core import design_policy
        import effects_overlay
        import previews
        self.active = bool(active)
        running = self.active and self.expanded and previews.on_screen(self.view) and not effects_overlay.reduce_motion()
        if running and self.clock is None:
            self.clock = FrameClock(self.view, self._tick, PREVIEW_MAX_RATE)
            self.clock.start()
        elif not running and self.clock is not None:
            self.clock.stop()
            self.clock = None
        if not running:
            for item in self.family_cards.values():
                if item["preview"] is not None:
                    item["preview"].playing_since = None
                    lease = getattr(item["preview"], "surface_lease", None)
                    if lease is not None:
                        design_policy.SURFACES.release(lease)
                        item["preview"].surface_lease = None

    def _tick(self):
        from core import design_policy
        import previews
        self.set_active(self.active)
        if self.clock is None:
            return
        now = time.monotonic()
        pointer = AppKit.NSEvent.mouseLocation()
        for item in self.family_cards.values():
            picture = item["preview"]
            if picture is not None and previews.on_screen(picture) and not self._plays(item, pointer):
                # Every other card holds its still: thirty playing at once made the page lag.
                if picture.playing_since is not None:
                    picture.playing_since = None
                    picture.setNeedsDisplay_(True)
            elif picture is not None and previews.on_screen(picture):
                if picture.playing_since is None:
                    picture.playing_since = now
                    picture.gallery_next_at = 0
                    budget = getattr(picture, "frame_budget", None)
                    if budget is not None:
                        budget.reset()
                budget = getattr(picture, "frame_budget", None)
                rate = budget.rate if budget is not None else PREVIEW_MAX_RATE
                if rate and now >= getattr(picture, "gallery_next_at", 0):
                    picture.gallery_next_at = now + 1 / rate
                    picture.setNeedsDisplay_(True)
            elif picture is not None:
                picture.playing_since = None
                lease = getattr(picture, "surface_lease", None)
                if lease is not None:
                    design_policy.SURFACES.release(lease)
                    picture.surface_lease = None

    def _plays(self, item, pointer):
        """Whether a family card plays: it holds the chosen effect, or the pointer is within NEAR
        points of it (`pointer` in screen coordinates)."""
        if any(key == self._value for key, _name, _detail in item["styles"]):
            return True
        card = item["view"]
        window = card.window()
        if window is None:
            return False
        inside = window.convertPointFromScreen_(pointer)
        local = card.convertPoint_fromView_(inside, None)
        return AppKit.NSPointInRect(local, AppKit.NSInsetRect(card.bounds(), -NEAR, -NEAR))

    @staticmethod
    def _family_category(name):
        from pages import family_category
        return family_category(name)

    def _choose(self, value):
        if not self.enabled:
            return
        self.value = value
        if value in self.featured_recent and value not in self._seen_styles:
            self._seen_styles.add(value)
            self._save_browser()
            self._refresh_featured()
        if self.on_change is not None:
            self.on_change(value)

    def toggle_favourite(self, name):
        if name in self.favourites:
            self.favourites.remove(name)
        else:
            self.favourites.add(name)
        self.refresh()
        self._save_browser()

    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, value):
        if value == self._value:
            return
        self.cancel()
        self._value = value
        self.preview_value = None
        self.refresh()

    def audition(self, value):
        self.preview_value = value
        if self.on_audition is not None:
            self.on_audition(value)

    def cancel(self):
        if self.preview_value is not None:
            self.preview_value = None
            if self.on_audition is not None:
                self.on_audition(None)

    def set_enabled(self, enabled):
        self.enabled = bool(enabled)
        if not self.enabled:
            self.cancel()
        self.search.setEnabled_(bool(enabled))
        for button, _label in self.category_buttons.values():
            button.enabled = bool(enabled)
        for item in self.family_cards.values():
            item["choose"].enabled = item["favourite"].enabled = bool(enabled)
            item["tiers"].set_enabled(enabled)
        shuffle = self.featured_buttons.get("__shuffle__")
        if shuffle is not None:
            shuffle.set_enabled(enabled)

    def set_detail(self, value, detail):
        self.entries = [(key, title, detail if key == value else old)
                        for key, title, old in self.entries]
