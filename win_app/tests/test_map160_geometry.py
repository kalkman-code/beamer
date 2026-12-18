"""Rendered task-home and compact Overview geometry, including static text."""
import json
import os
import platform
from pathlib import Path, PureWindowsPath
import tempfile
import unittest
from unittest.mock import patch
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget
from core import protocol
import qt_geometry_collector
import test_qtport_pages as fixture
import test_map160 as acceptance
import tokens
import widgets


class PageMapGeometry(unittest.TestCase):
    setUpClass = classmethod(fixture.QtPortPages.setUpClass.__func__)
    setUp = acceptance.PageMap.setUp
    dispose = fixture.QtPortPages.dispose
    scroll_to_control = acceptance.PageMap.scroll_to_control
    click = acceptance.PageMap.click
    back_in_settings = acceptance.PageMap.back_in_settings
    assert_control_in_view = acceptance.PageMap.assert_control_in_view

    def test_missing_peer_display_size_choice_stays_inside_its_row(self):
        window = self.window
        window.resize(900, 640)
        fixture.settle(self.app)
        acceptance.PageMap.test_shared_map_size_destination_uses_local_map_and_back_restores_selection(self)
        choice = window.display_size_machine
        row = window.settings_destinations['crossing', 'map/display-size'][0]
        self.assertEqual(choice.currentIndex(), -1)
        self.assertTrue(row.isAncestorOf(choice))
        failures = []
        for delay in (0, 16, 32, 100):
            if delay:
                QTest.qWait(delay)
                fixture.settle(self.app)
            ancestors = []
            parent = choice.parentWidget()
            while parent is not None:
                origin = choice.mapTo(parent, QPoint())
                ancestors.append(dict(kind=type(parent).__name__, geometry=parent.geometry().getRect(),
                                      minimum=parent.minimumSize().toTuple(), maximum=parent.maximumSize().toTuple(),
                                      hint=parent.sizeHint().toTuple(), choice_x=origin.x()))
                if origin.x() < 0 or origin.x() + choice.width() > parent.width():
                    failures.append((delay, ancestors[-1]))
                if parent is window:
                    break
                parent = parent.parentWidget()
            print(json.dumps(dict(check='missing-peer-display-size', delay=delay,
                                  geometry=choice.geometry().getRect(), minimum=choice.minimumSize().toTuple(),
                                  maximum=choice.maximumSize().toTuple(), hint=choice.sizeHint().toTuple(),
                                  minimum_hint=choice.minimumSizeHint().toTuple(), ancestors=ancestors)), flush=True)
            self.assertTrue(choice.isVisibleTo(row))
            self.assertEqual(choice.currentIndex(), -1)
            image = window.grab()
            self.assertFalse(image.isNull())
            output = os.environ.get('BEAMER_MAP160_EVIDENCE')
            if output:
                self.assertTrue(image.save(str(Path(output) / f'missing-peer-{delay}ms.png')))
        self.assertEqual(failures, [], json.dumps(failures))

    def test_geometry_collector_refuses_relative_path_and_resolves_absolute_path(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            marker = root / 'executed.txt'
            script = root / 'collector.py'
            script.write_text(
                f"from pathlib import Path\n"
                f"Path({str(marker)!r}).write_text('ran', encoding='utf-8')\n"
                f"MARKER = 'loaded'\n",
                encoding='utf-8',
            )
            nested = root / 'sub'
            nested.mkdir()
            non_python = root / 'collector.txt'
            non_python.write_text('not python\n', encoding='utf-8')
            symlink = root / 'collector_link.py'

            previous_cwd = os.getcwd()
            try:
                os.chdir(root)
                for bad_path in ('collector.py', './collector.py', f'../{root.name}/collector.py', '~/collector.py', '   '):
                    with self.subTest(bad_path=bad_path), patch.dict(
                        os.environ,
                        {'BEAMER_QT_GEOMETRY_COLLECTOR': bad_path, 'BEAMER_MAP160_EVIDENCE': str(root)},
                        clear=False,
                    ):
                        with self.assertRaises(ValueError):
                            self.test_rendered_pages_and_contexts()
                self.assertFalse(marker.exists())
            finally:
                os.chdir(previous_cwd)

            with self.assertRaises(ValueError):
                qt_geometry_collector.load_collector('map160_geometry_collector', str(root))
            with self.assertRaises(FileNotFoundError):
                qt_geometry_collector.load_collector('map160_geometry_collector', str(root / 'missing.py'))
            with self.assertRaises(ValueError):
                qt_geometry_collector.load_collector('map160_geometry_collector', str(non_python))

            resolved_from_dotdot = qt_geometry_collector.load_collector(
                'map160_geometry_collector_dotdot',
                str(nested / '..' / 'collector.py'),
            )
            self.assertEqual(resolved_from_dotdot.MARKER, 'loaded')
            self.assertEqual(Path(resolved_from_dotdot.__file__), script.resolve())
            self.assertTrue(marker.exists())

            try:
                symlink.symlink_to(script)
            except OSError:
                if os.name != 'nt':
                    raise
            else:
                resolved_from_link = qt_geometry_collector.load_collector(
                    'map160_geometry_collector_link',
                    str(symlink),
                )
                self.assertEqual(Path(resolved_from_link.__file__), script.resolve())

            for bad_windows in (
                'collector.py',
                r'.\collector.py',
                r'..\collector.py',
                'C:collector.py',
                r'\Scripts\collector.py',
                '/Scripts/collector.py',
            ):
                with self.subTest(bad_windows=bad_windows):
                    with self.assertRaises(ValueError):
                        qt_geometry_collector.validate_absolute_path(bad_windows, path_cls=PureWindowsPath)
            for good_windows in (
                r'C:\Users\example\tools\ui_geometry_beamer_qt.py',
                'C:/Users/example/tools/ui_geometry_beamer_qt.py',
                r'\\server\share\ui_geometry_beamer_qt.py',
            ):
                with self.subTest(good_windows=good_windows):
                    self.assertEqual(
                        qt_geometry_collector.validate_absolute_path(good_windows, path_cls=PureWindowsPath),
                        PureWindowsPath(good_windows),
                    )

    def test_rendered_pages_and_contexts(self):
        collector_path = os.environ.get('BEAMER_QT_GEOMETRY_COLLECTOR')
        if not collector_path:
            self.skipTest('Standalone geometry collector supplied by the job runner')
        collector = qt_geometry_collector.load_collector('map160_geometry_collector', collector_path)
        output = Path(os.environ['BEAMER_MAP160_EVIDENCE'])
        coverage = dict(excluded=[], measurements=[])
        scenes = []
        window = self.window
        for appearance in ('light', 'dark'):
            window._apply_appearance(appearance)
            for width in (640, 1100, 1440):
                window.resize(width, 660)
                for page in (*[key for key in window._page_indexes if key != 'parity'], 'parity'):
                    window._select_page(page)
                    fixture.settle(self.app)
                    if page == 'overview' and width == 1100:
                        # 2fb0cdbf9 hides response history until a connected computer has measurements.
                        peer = window._peer_entries[0]
                        window._response_peer_id = protocol.read_id(peer['id'])
                        for sample in (12, 17, 14):
                            window.overview_page.refresh(measurement=True, response=(peer['name'], sample, True))
                        fixture.settle(self.app)
                    scene = collector.collect_scene(window, page, f'{page}/{appearance}/{width}', tokens, widgets, coverage)
                    from grouped_settings import OptionRow
                    for index, row in enumerate(window.stack.currentWidget().findChildren(OptionRow)):
                        if not row.isVisibleTo(window.stack.currentWidget()) or row.property('grouped') != 'card':
                            continue
                        if row.title.text() and row.description.text():
                            diagnostics = []
                            records = collector.text_records(row.reading.parentWidget(), row, diagnostics)
                            reading = [record for record, item in zip(records, diagnostics)
                                       if item['kind'] == 'label' and item['text'] in (row.title.text(), row.description.text())]
                            for record in reading:
                                record['group'] = 'option-reading'
                            scene['containers'].append(dict(id=f'option-reading:{index}',
                                rect=[0, 0, row.width(), row.height()], minInset=16, texts=reading))
                    if page == 'overview':
                        root = window.overview_page
                        from test_ovr3_overview import OverviewOVR3
                        scene['containers'].extend(OverviewOVR3.scene(self, collector, root, scene['id'])['containers'])
                        if width == 1100:
                            self.assertTrue(root.history.visibleRegion().contains(root.history.rect()), appearance)
                            self.assertTrue(window.grab().save(str(output / f'overview-{appearance}-1100.png')))
                    scenes.append(scene)
                for page, state in (('crossing', 'extras'), ('computers', 'sharing')):
                    window._select_page(page)
                    if page == 'crossing':
                        window.crossing_page.show_extras(True)
                    fixture.settle(self.app)
                    scenes.append(collector.collect_scene(window, page, f'{page}-{state}/{appearance}/{width}', tokens, widgets, coverage))
        manifest = dict(version=1, source=dict(sha=os.environ.get('MAP160_SOURCE_SHA', '0' * 40),
                        platform=platform.system() + '-Qt-offscreen', units='dp'),
                        expectedScenes=[scene['id'] for scene in scenes], scenes=scenes)
        (output / 'geometry.json').write_text(json.dumps(manifest, indent=2))
        (output / 'coverage.json').write_text(json.dumps(coverage, indent=2))
        self.assertEqual(len(scenes), 78)
