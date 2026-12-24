"""Native menu choices, with a typed editor for the 1,440 local-time choices."""

from functools import lru_cache
from math import ceil

import AppKit
import objc
import widgets
import theme
from core.i18n import tr
from dropdown_choices import is_time_choices, parse_time


class _ChoiceCell(AppKit.NSPopUpButtonCell):
    # A disabled popup dims whatever title it is given, so the selected item's ink_2 title
    # (InlineChoice.refresh) still drew at 1.7:1 in Light. Drawn here as styled it reads 9:1.
    def drawTitle_withFrame_inView_(self, title, frame, view):
        item = self.selectedItem()
        styled = item.attributedTitle() if item is not None and not self.isEnabled() else None
        if not styled or not styled.length():
            return objc.super(_ChoiceCell, self).drawTitle_withFrame_inView_(title, frame, view)
        height = styled.size().height
        y = frame.origin.y + max(0.0, (frame.size.height - height) / 2)
        styled.drawInRect_(((frame.origin.x, y), (frame.size.width, height)))
        return frame


DISABLED_INK = "ink_2"
DISABLED_COLOUR = AppKit.NSColor.colorWithName_dynamicProvider_(
    None, lambda _appearance: theme.colour(DISABLED_INK))


def _disabled_title(title):
    styled = widgets.attributed(title, theme.TYPE["small"], 600).mutableCopy()
    styled.addAttribute_value_range_(AppKit.NSForegroundColorAttributeName, DISABLED_COLOUR,
                                     (0, styled.length()))
    return styled


class ChoiceState(AppKit.NSPopUpButton):
    presentation_ref = None
    # A widgets.MenuChoice sized to its longest title, as a weak reference, to measure it again
    # in a new face.
    refit_ref = None

    @classmethod
    def cellClass(cls):
        return _ChoiceCell
    # A class default, not getattr(..., False): a missing name on an AppKit object makes PyObjC
    # search every method of NSPopUpButton, about 1 ms of CPU per call, on every popup each
    # second the Settings window is open.
    presentation_suspended = False

    @objc.python_method
    def refresh_presentation(self):
        if self.presentation_suspended:
            return
        view = self.presentation_ref() if self.presentation_ref else None
        if view is not None:
            view.refresh()

    @objc.python_method
    def refresh_fonts(self):
        # A disabled choice draws its selected item's styled title, and InlineChoice measures its
        # width in the face of the day; both are rebuilt only when the choice changes, so a font
        # switch left them in the old face (#82). Forget the signature to rebuild them now.
        menu = self.refit_ref() if self.refit_ref is not None else None
        if menu is not None:
            menu.refit()
        view = self.presentation_ref() if self.presentation_ref else None
        if view is not None and not self.presentation_suspended:
            view._signature = None
            view.refresh()

    def selectItemAtIndex_(self, index):
        objc.super(ChoiceState, self).selectItemAtIndex_(index)
        self.refresh_presentation()

    def addItemWithTitle_(self, title):
        objc.super(ChoiceState, self).addItemWithTitle_(title)
        self.refresh_presentation()

    def addItemsWithTitles_(self, titles):
        objc.super(ChoiceState, self).addItemsWithTitles_(titles)
        self.refresh_presentation()

    def removeAllItems(self):
        objc.super(ChoiceState, self).removeAllItems()
        self.refresh_presentation()

    def setEnabled_(self, enabled):
        objc.super(ChoiceState, self).setEnabled_(enabled)
        self.refresh_presentation()

    def setAccessibilityLabel_(self, label):
        objc.super(ChoiceState, self).setAccessibilityLabel_(label)
        self.refresh_presentation()


def choice_state():
    return ChoiceState.alloc().initWithFrame_pullsDown_(((0, 0), (0, 0)), False)


# A pop-up whose widest title fits in this many points keeps every title whole, even when the
# column is narrower (the page scrolls sideways, as it already does in longer languages).
MENU_FLOOR = 200


@lru_cache(maxsize=None)
def _chrome(_face, _size):
    """The insets and arrows of a pop-up in this face, not a guess: 40 left 'Português (Brasil)'
    seven points short of its title. Measuring it takes AppKit 1 ms, and every pop-up has the same."""
    state = choice_state()
    state.setFont_(theme.font(theme.TYPE["small"], 600))
    state.cell().setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
    return max(40, ceil(400 - state.cell().drawingRectForBounds_(((0, 0), (400, 28))).size.width))


class InlineChoice(AppKit.NSStackView):
    def initWithState_(self, state):
        self = objc.super(InlineChoice, self).init()
        if self is None:
            return None
        self.state = state
        self.choice_popup = state
        self.setTranslatesAutoresizingMaskIntoConstraints_(False)
        self.setOrientation_(AppKit.NSUserInterfaceLayoutOrientationVertical)
        self.setAlignment_(AppKit.NSLayoutAttributeLeading)
        self.setSpacing_(6)
        # A stack hugs at low priority by default, so in a taller row it stretched and left its
        # menu pinned to the top instead of centred beside the row's title.
        self.setHuggingPriority_forOrientation_(AppKit.NSLayoutPriorityDefaultHigh,
                                                AppKit.NSLayoutConstraintOrientationVertical)
        self.explanation = widgets.note(reading=False)
        self.options = widgets.stack(spacing=6)
        self.options.setHidden_(True)
        self._signature = None
        self._natural_width = 80
        self.grouped_limit = None
        self.retained = []
        self.minimum_width = self.widthAnchor().constraintGreaterThanOrEqualToConstant_(80)
        self.minimum_width.setPriority_(750)
        self.minimum_width.setActive_(True)
        self.preferred_width = self.widthAnchor().constraintGreaterThanOrEqualToConstant_(80)
        # The native menu keeps full titles; its face must fit the allocated column.
        self.preferred_width.setPriority_(490)
        self.preferred_width.setActive_(True)
        state.setTranslatesAutoresizingMaskIntoConstraints_(False)
        state.setFont_(theme.font(theme.TYPE["small"], 600))
        state.cell().setLineBreakMode_(AppKit.NSLineBreakByTruncatingTail)
        state.menu().setAutoenablesItems_(False)
        widgets.squeeze(state)
        for view in (state, self.explanation.view, self.options):
            widgets.add(self, view)
        # The row is taller than the menu, and the stack asks for its top and its bottom edge
        # equally (750), so AppKit put the menu at either end or between, differently run to run.
        centred = state.centerYAnchor().constraintEqualToAnchor_(self.centerYAnchor())
        centred.setPriority_(751)
        centred.setActive_(True)
        state.presentation_ref = objc.WeakRef(self)
        self.refresh()
        return self

    def layout(self):
        objc.super(InlineChoice, self).layout()
        self.refresh()

    @objc.python_method
    def _title_floor(self):
        # Whole titles up to MENU_FLOOR; a longer one (a window title) still yields to the column.
        return self._natural_width if self._natural_width <= MENU_FLOOR else 0

    @objc.python_method
    def refresh(self):
        state = self.state
        signature = (state.accessibilityLabel(), state.isEnabled(), state.indexOfSelectedItem(),
                     tuple((item.title(), item.isEnabled(), item.toolTip()) for item in state.itemArray()))
        changed = signature != self._signature
        if changed:
            title = state.titleOfSelectedItem() or tr("No choices available")
            time_choices = is_time_choices([(i, title) for i, (title, *_rest) in enumerate(signature[3])])
            titles = [title] if time_choices else [item[0] for item in signature[3]] or [title]
            face = theme.font(theme.TYPE["small"], 600)
            chrome = _chrome(str(face.fontName()), face.pointSize())
            self._natural_width = max(80, ceil(max(widgets.text_width(
                word, theme.TYPE["small"], 600) for word in titles) + chrome))
        # Window titles can span thousands of points; the full value remains in the menu and tooltip.
        # In a scrolling column the face is bounded by what that column shows (361543489), so a long
        # title can never widen the page. With no column to measure, keep the 160/320 caps.
        # MERGE25c kept only the caps, and a 300 pt column then scrolled sideways.
        grouped = None
        ancestor = self.superview()
        while ancestor is not None:
            metadata = vars(ancestor) if type(ancestor).__hasdict__ else {}
            if metadata.get('list_row_owner') is not None:
                grouped = metadata['list_row_owner'].body
                break
            ancestor = ancestor.superview()
        if self.grouped_limit is not None and self.grouped_limit.secondItem() != grouped:
            self.grouped_limit.setActive_(False)
            self.grouped_limit = None
        if grouped is not None:
            if self.grouped_limit is None:
                self.grouped_limit = self.widthAnchor().constraintLessThanOrEqualToAnchor_(grouped.widthAnchor())
                # Just below minimum_width (750), so the title floor below holds against the row.
                self.grouped_limit.setPriority_(740)
            self.grouped_limit.setActive_(True)
            # The row can reflow after this callback; a live bound avoids keeping its transient width.
            # The floor (see MENU_FLOOR) keeps a short title whole when the row is narrower than it.
            minimum, preferred = self._title_floor(), self._natural_width
        elif self.enclosingScrollView() is None:
            minimum, preferred = min(self._natural_width, 160), min(self._natural_width, 320)
        else:
            reference = ancestor = self.superview() or self
            while ancestor is not None:
                metadata = vars(ancestor) if type(ancestor).__hasdict__ else {}
                if metadata.get('field_owner') is not None or metadata.get('property_owner') is not None:
                    reference = ancestor
                    break
                ancestor = ancestor.superview()
            # A pill's old width feeds back into its minimum while its scroll document reflows.
            # Floored at the widest title up to MENU_FLOOR: in a compact language (zh_Hans) nothing
            # else widens the page at 300% in a 640 pt window, so the column shrank to the window and
            # truncated 'Português (Brasil)' and 'Beamer (Vernier)'; longer languages already scroll
            # sideways there. Window titles past the floor still give way to the column.
            minimum = preferred = max(widgets.available_column_width(reference, self._natural_width),
                                      self._title_floor())
        if self.minimum_width.constant() != minimum:
            self.minimum_width.setConstant_(minimum)
        if self.preferred_width.constant() != preferred:
            self.preferred_width.setConstant_(preferred)
        if signature == self._signature:
            return
        self._signature = signature
        _label, enabled, _selected, items = signature
        title = state.titleOfSelectedItem() or tr("No choices available")
        # A popup draws its selected item's title, so the disabled ink goes on that item. Only while
        # disabled: a disabled popup cannot open, so its menu never shows the styled row.
        for item in state.itemArray():
            item.setAttributedTitle_(None)
        selected = state.selectedItem()
        if selected is not None and not enabled:
            selected.setAttributedTitle_(_disabled_title(title))
        state.setToolTip_(title)
        state.setAccessibilityValue_(title)
        state.setHidden_(time_choices)
        self.options.setHidden_(not time_choices)
        self.explanation.view.setHidden_(True)
        for child in list(self.options.arrangedSubviews()):
            self.options.removeArrangedSubview_(child)
            child.removeFromSuperview()
        self.retained = []
        if time_choices:
            box, self.time_field = widgets.field(mono=False)
            self.time_field.setStringValue_(state.titleOfSelectedItem() or "00:00")
            self.time_field.setAccessibilityLabel_(tr("Local time (HH:MM)"))
            self.time_field.setEnabled_(enabled)
            widgets.add(self.options, box)
            button = widgets.action_button(tr("Set local time"), self.apply_time)
            button.set_enabled(enabled)
            widgets.add(self.options, button.view)
            self.retained.append(button)

    @objc.python_method
    def choose(self, index):
        if (not self.state.isEnabled() or index < 0 or index >= self.state.numberOfItems()
                or not self.state.itemAtIndex_(index).isEnabled()):
            return
        self.state.selectItemAtIndex_(index)
        if self.state.action() is not None:
            self.state.sendAction_to_(self.state.action(), self.state.target())

    @objc.python_method
    def apply_time(self):
        try:
            index = parse_time(str(self.time_field.stringValue()))
        except ValueError as error:
            self.explanation.set(text=tr(str(error)), ink="fault")
            self.explanation.view.setHidden_(False)
            return
        self.explanation.set(ink="ink_2")
        self.explanation.view.setHidden_(True)
        self.choose(index)

    @objc.python_method
    def accessory(self, width):
        self.widthAnchor().constraintEqualToConstant_(width).setActive_(True)
        self.layoutSubtreeIfNeeded()
        self.setFrame_(((0, 0), (width, max(30, self.fittingSize().height))))
        return self
