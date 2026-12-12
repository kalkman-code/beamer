"""Export the current Grouped layout's real text/card contract, without desktop input."""
import json
import os
from pathlib import Path
import unittest

from mac_app.tests import design_offscreen as fixture
from tools.onerow_mac_inventory import sections
from mac_app.tests.test_complayout import click
import tokens

AppKit = fixture.AppKit


def walk(view):
    if view.isHiddenOrHasHiddenAncestor():
        return
    yield view
    for child in view.subviews():
        yield from walk(child)


def rectangle(view, container, text=False):
    rect = (view.superview().convertRect_toView_(view.alignmentRectForFrame_(view.frame()), container)
            if text else view.convertRect_toView_(view.bounds(), container))
    return [float(rect.origin.x), float(rect.origin.y), float(rect.size.width), float(rect.size.height)]


def texts(root, container):
    return [dict(id=f'{index}:{view.stringValue()}', rect=rectangle(view, container, True))
            for index, view in enumerate(walk(root))
            if isinstance(view, AppKit.NSTextField) and not view.isEditable()
            and str(view.stringValue()).strip()]


class CurrentGroupedGeometry(unittest.TestCase):
    def test_all_pages_export_static_text_cards_and_heading_alignment(self):
        control = fixture.offscreen_control_window(paired=True, cleanup=self.addCleanup)
        for action in (control.window.close, control.previews.stop, control.appearance_watch.stop):
            self.addCleanup(action)
        # Evidence files require an explicit output folder.
        # Every page is still opened and checked without saving evidence files.
        output = Path(os.environ['Q03_EVIDENCE_DIR']) if os.environ.get('Q03_EVIDENCE_DIR') else None
        widgets = fixture.kvm_bridge_app.widgets
        scenes, expected, coverage = [], [], []
        for appearance in ('light', 'dark'):
            control._apply_appearance(appearance)
            for width in (640, 900, 1800):
                control.window.setFrame_display_(((100000, 100000), (width, 860)), False)
                for page in control.pages:
                    scene = f'{page}/{appearance}/{width}'
                    expected.append(scene)
                    if page == 'parity':
                        click(control.sidebar.rows['app'][1])
                        fixture.settle(control.window)
                        control.parity_button.view.scrollRectToVisible_(control.parity_button.view.bounds())
                        fixture.settle(control.window)
                        click(control.parity_button.view)
                    else:
                        click(control.sidebar.rows[page][1])
                    fixture.settle(control.window)
                    self.assertEqual(control.page, page)
                    self.assertFalse(control.window.isVisible())
                    document = control.pages[page].documentView()
                    roots = [document]
                    for key, host in (('crossing', control.crossing_stage_host),
                                      ('design', control.design_stage_host), ('parity', control.parity_header)):
                        if (page == key and host.superview() == control.page_host
                                and not host.isHiddenOrHasHiddenAncestor()):
                            roots.append(host)
                    containers = []
                    owners = list(sections(control, page))
                    if page == 'crossing':
                        owners.extend(control.crossing_page.sections.values())
                    elif page == 'features':
                        owners.extend(control.input_panels.values())
                    heading_views = set()
                    for index, section in enumerate(owners):
                        if section.view.isHiddenOrHasHiddenAncestor():
                            continue
                        # Grouped section headings sit outside the painted card, at the page edge.
                        labels = []
                        for name in ('title', 'summary'):
                            label = getattr(section, name, None) or getattr(getattr(section, 'row', None), name, None)
                            view = getattr(label, 'view', None)
                            if (view is not None and view.superview() is not None
                                    and view.isDescendantOf_(section.view)
                                    and not view.isHiddenOrHasHiddenAncestor() and str(view.stringValue()).strip()):
                                labels.append(dict(id=name, rect=rectangle(view, section.view, True)))
                                if name == 'title':
                                    heading_views.add(view)
                        if labels:
                            containers.append(dict(id=f'heading:{index}', rect=rectangle(section.view, section.view),
                                                   minInset=0, texts=labels))
                    text_count, alignment_groups = 0, 0
                    for root_index, root in enumerate(roots):
                        for index, view in enumerate(walk(root)):
                            if not widgets.is_card(view) and type(view).__name__ not in ('_MachineRowView', '_FamilyCard'):
                                continue
                            records = texts(view, view)
                            if records:
                                containers.append(dict(id=f'card:{root_index}:{index}', rect=rectangle(view, view),
                                                       minInset=tokens.CARD_PADDING, texts=records))
                        records = texts(root, root)
                        heading_rects = [rectangle(view, root, True) for view in heading_views
                                         if view.isDescendantOf_(root)]
                        for record in records:
                            if record['rect'] in heading_rects:
                                record['group'] = 'section-headings'
                        self.assertTrue(records, f'{scene}: root{root_index}')
                        text_count += len(records)
                        alignment_groups += len(heading_rects) > 1
                        # Plain pinned hosts own containment; their painted cards retain16pt.
                        containers.append(dict(id=f'page-root:{root_index}', rect=rectangle(root, root),
                                               minInset=tokens.CARD_PADDING if root is document else 0,
                                               texts=records))
                    scenes.append(dict(id=scene, containers=containers))
                    if heading_views:
                        # A pinned panel must share the scrolling sections' leading edge too.
                        containers.append(dict(id='shared-heading-edges',
                            rect=rectangle(control.page_host, control.page_host), minInset=0,
                            texts=[dict(id=f'heading:{index}', rect=rectangle(view, control.page_host, True),
                                        group='section-headings') for index, view in enumerate(heading_views)]))
                    coverage.append(dict(scene=scene, containers=len(containers), texts=text_count,
                                         pinned_roots=len(roots) - 1,
                                         heading_labels=len(heading_views),
                                         heading_alignment_groups=alignment_groups,
                                         shared_heading_group=len(heading_views) > 1))
                    if output is not None:
                        (output / f'{page}-{appearance}-{width}.png').write_bytes(
                            fixture.capture(control.window.contentView()))
        self.assertEqual(len(scenes), len(expected))
        if output is None:
            return
        (output / 'geometry.json').write_text(json.dumps(dict(version=1,
            source=dict(sha=os.environ['Q03_SOURCE_SHA'], platform='macOS-AppKit', units='pt'),
            expectedScenes=expected, scenes=scenes), indent=2))
        (output / 'coverage.json').write_text(json.dumps(dict(records=coverage,
            exclusions=['closed disclosure bodies', 'custom-drawn text', 'editable text',
                        'occlusion', 'installed build', 'physical display timing']), indent=2))
