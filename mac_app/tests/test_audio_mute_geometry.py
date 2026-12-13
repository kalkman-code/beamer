"""Render Audio geometry and switch states in an unordered synthetic AppKit window."""

import copy
import json
import os
from pathlib import Path
import unittest


class AudioMuteGeometryTests(unittest.TestCase):
    def test_audio_text_and_mute_states(self):
        from mac_app.tests import design_offscreen as fixture
        from core import audio_product
        from core.tests.audio_page_fixture import AudioFixture
        import tokens
        import widgets

        AppKit = fixture.AppKit
        control = fixture.offscreen_control_window(paired=True, cleanup=self.addCleanup)
        self.addCleanup(control.window.close)
        self.addCleanup(control.previews.stop)
        self.addCleanup(control.appearance_watch.stop)
        if hasattr(control, 'tile_hover'):
            self.addCleanup(control.tile_hover.stop)
        control._select_page('audio')
        page = control.audio_page
        settings = copy.deepcopy(control.settings_store.current())
        settings['audio_follow'] = audio_product.desktop_preferences(None)
        page._settings = lambda: copy.deepcopy(settings)
        page._save = lambda raw: settings.update(audio_follow=copy.deepcopy(raw))
        page._service = page.automatic.service = AudioFixture()
        page.open_more()

        def walk(view):
            if view.isHiddenOrHasHiddenAncestor():
                return
            yield view
            for child in view.subviews():
                yield from walk(child)

        def rect(view, owner, text=False):
            aligned = view.alignmentRectForFrame_(view.frame()) if text else view.bounds()
            result = (view.superview() if text else view).convertRect_toView_(aligned, owner)
            return [float(result.origin.x), float(result.origin.y),
                    float(result.size.width), float(result.size.height)]

        def texts(owner):
            return [dict(id=f'{index}:{view.stringValue()}', rect=rect(view, owner, True))
                    for index, view in enumerate(walk(owner))
                    if isinstance(view, AppKit.NSTextField) and not view.isEditable()
                    and str(view.stringValue()).strip()]

        # Evidence files require an explicit output folder. Every assertion runs either way.
        destination = Path(os.environ['Q13_EVIDENCE']) if os.environ.get('Q13_EVIDENCE') else None
        if destination is not None:
            destination.mkdir(parents=True, exist_ok=True)
        scenes, expected = [], []
        for appearance in ('light', 'dark'):
            control._apply_appearance(appearance)
            for width in (640, 900):
                control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
                for incoming, outgoing in ((False, False), (True, False), (True, True), (False, True)):
                    page.refresh()
                    for field, desired in (('toggle', incoming), ('mic', outgoing)):
                        switch = getattr(page.automatic, field)
                        if switch.value != desired:
                            self.assertTrue(switch.view.accessibilityPerformPress())
                        self.assertEqual(switch.value, desired)
                    fixture.settle(control.window)
                    self.assertFalse(control.window.isVisible())
                    document = control.pages['audio'].documentView()
                    scene_id = f'audio/{appearance}/{width}/incoming-{incoming}/outgoing-{outgoing}'
                    expected.append(scene_id)
                    containers = [dict(id='page', rect=rect(document, document),
                                       minInset=float(tokens.CARD_PADDING), texts=texts(document))]
                    # Grouped section headings sit outside cards. Measure them against the
                    # page gutter; the cards themselves retain their own existing inset.
                    for index, view in enumerate(walk(document)):
                        if widgets.is_card(view):
                            records = texts(view)
                            if records:
                                containers.append(dict(id=f'card:{index}', rect=rect(view, view),
                                                       minInset=float(tokens.CARD_PADDING), texts=records))
                    self.assertTrue(any('Hear the computer you control' in item['id']
                                        for item in containers[0]['texts']))
                    self.assertTrue(any('Use my microphone there' in item['id']
                                        for item in containers[0]['texts']))
                    for field in ('toggle', 'mic'):
                        switch = getattr(page.automatic, field)
                        self.assertFalse(switch.view.isHiddenOrHasHiddenAncestor())
                        self.assertGreater(switch.view.frame().size.width, 0)
                    scenes.append(dict(id=scene_id, containers=containers))
                    if destination is not None and appearance == 'light' and width == 640:
                        (destination / f'mac-incoming-{incoming}-outgoing-{outgoing}.png').write_bytes(
                            fixture.capture(control.window.contentView()))
        self.assertEqual(len(scenes), 16)
        if destination is None:
            return
        manifest = dict(version=1, source=dict(sha=os.environ.get('Q13_SOURCE_SHA', 'unknown'),
                        platform='macOS-AppKit', units='pt'), expectedScenes=expected, scenes=scenes)
        (destination / 'geometry.json').write_text(json.dumps(manifest, indent=2) + '\n')
        (destination / 'coverage.json').write_text(json.dumps(dict(
            scenes=len(scenes), fixtures='synthetic paired computers; unordered window',
            actions='accessibilityPerformPress through each real switch',
            text='All visible read-only NSTextField alignment rectangles in the page and each card',
            exclusions=['Editable and custom-drawn text', 'Occlusion and glyph truncation',
                        'Hardware audio quality', 'TG1 simulator recording']), indent=2) + '\n')
