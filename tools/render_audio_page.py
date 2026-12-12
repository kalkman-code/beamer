"""Render one synthetic Audio page scene and print its geometry as JSON.

Use the Qt test environment with a temporary home. The Mac scene is a layout
illustration drawn with Qt. Run each scene in a separate invocation.
"""

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'win_app'), str(ROOT)]

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractButton, QApplication, QComboBox, QLabel, QStyle,
                               QStyleOptionButton, QStyleOptionComboBox, QVBoxLayout, QWidget)

from audio_page import AudioPage
from core.audio_approval import ApprovalState
from core.audio_page_model import audio_page_model, chooser_items, HEAR, MIC, MUTE_SPEAKERS
from core.tests.audio_page_fixture import AudioFixture, PEER, route
import motion
import theme
import widgets


STATES = (
    'no-pair', 'paired-idle', 'sound-off', 'first-crossing', 'incoming-approval',
    'waiting', 'confirming', 'declined', 'dismissed', 'revoked', 'ready',
    'manual_only', 'unsupported', 'connecting', 'sound-live', 'both-live',
    'controlled-live', 'local-output', 'local-mic-permission', 'remote-virtual-mic',
    'local-virtual-mic', 'paused', 'more', 'saved-device',
)


def configure(name, fixture):
    status = fixture.fixture_model
    fixture.settings['audio_follow']['mic_enabled'] = name in (
        'both-live', 'remote-virtual-mic', 'local-mic-permission')
    if name == 'no-pair':
        fixture.settings['peers'] = []
    elif name == 'sound-off':
        fixture.settings['audio_follow']['hear_controlled'] = False
    elif name == 'first-crossing':
        fixture.offer = (PEER, object())
        status.update(peer=PEER, role='controller')
    elif name == 'incoming-approval':
        fixture.states[PEER] = ApprovalState('incoming', request='their-request')
    elif name in ('waiting', 'confirming', 'declined', 'dismissed', 'revoked', 'ready', 'manual_only', 'unsupported'):
        status.update(peer=PEER, state=name, role='controller')
    elif name == 'connecting':
        fixture.active(sound=route('starting'), mic=route('muted', 'muted', 'local'))
    elif name == 'sound-live':
        fixture.active()
    elif name == 'both-live':
        fixture.active(mic=route())
    elif name == 'controlled-live':
        fixture.active(role='controlled', mic=route(), virtual_mic_name='Beamer Virtual Microphone')
    elif name == 'local-output':
        fixture.active(sound=route('blocked', 'output_missing', 'local'))
        fixture.fix['sound'] = dict(action='open_url', label='Open Sound Settings',
                                    message='Connect speakers or headphones.')
    elif name == 'local-mic-permission':
        fixture.active(mic=route('blocked', 'mic_permission_required', 'local'))
        fixture.fix['mic'] = dict(action='request_permission', label='Allow microphone',
                                  message='Allow Beamer to use your microphone.')
    elif name == 'remote-virtual-mic':
        fixture.active(mic=route('blocked', 'virtual_mic_missing', 'remote'))
    elif name == 'local-virtual-mic':
        fixture.active(role='controlled', mic=route('blocked', 'virtual_mic_missing', 'local'))
        fixture.fix['mic'] = dict(action='open_url', label='Get BlackHole',
                                  message='This computer needs a virtual microphone.')
    elif name == 'paused':
        fixture.active(sound=route('paused', 'paused', 'local'), mic=route('paused', 'paused', 'remote'))
    elif name == 'saved-device':
        fixture.settings['audio_follow'].update(output='unplugged', mic_input='removed', capture_app='gone')


def qt_rect(widget, item):
    point = item.mapTo(widget, QPoint())
    return [point.x(), point.y(), item.width(), item.height()]

def qt_texts(widget, owner, *, group=None):
    rows = []
    candidates = owner.findChildren(QWidget)
    for control in candidates:
        if not control.isVisibleTo(owner):
            continue
        alignment = None
        if isinstance(control, QLabel):
            text = control.text()
            rect = control.contentsRect()
            alignment = group
        elif isinstance(control, QComboBox):
            text = control.currentText()
            option = QStyleOptionComboBox()
            control.initStyleOption(option)
            rect = control.style().subControlRect(QStyle.ComplexControl.CC_ComboBox, option,
                                                   QStyle.SubControl.SC_ComboBoxEditField, control)
        elif isinstance(control, QAbstractButton):
            text = control.text()
            rect = control.contentsRect()
            if isinstance(control, widgets.ActionButton) and text:
                option = QStyleOptionButton()
                control.initStyleOption(option)
                rect = control.style().subElementRect(QStyle.SubElement.SE_PushButtonContents,
                                                       option, control)
                assert control.height() >= control.heightForWidth(control.width()), text
        else:
            continue
        if not text.strip():
            continue
        origin = control.mapTo(widget, rect.topLeft())
        record = dict(id=f'{text} ({len(rows)})',
                      rect=[origin.x(), origin.y(), rect.width(), rect.height()])
        if alignment:
            record['group'] = alignment
        rows.append(record)
    return rows

def qt_scene(name, contrast, width, fixture, app, out):
    root = QWidget()
    root.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
    root.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
    root.setProperty('vernier', 'settings')
    layout = QVBoxLayout(root)
    layout.setContentsMargins(20, 18, 20, 18)
    layout.setSpacing(18)
    heading = widgets.label('Audio', 'title')
    heading.setFont(theme.font(26, 600))
    layout.addWidget(heading)
    page = AudioPage(lambda: fixture.settings, fixture.save, 'windows', service=fixture)
    page.add_media_link(widgets.ActionButton('Route media keys'))
    layout.addWidget(page)
    layout.addStretch(1)
    root.setFixedWidth(width)
    root.resize(width, 670 if name in ('more', 'saved-device') else 465)
    root.show()
    if name in ('more', 'saved-device'):
        page.more.set_open(True)
    for _ in range(5):
        app.processEvents()
    ident = f'{name}-{contrast}-{width}'
    panel = page.automatic
    visible = [row for row in panel.rows if not row.isHidden()]
    assert panel.help.isHidden(), ident
    assert visible[-1].property('grouped') == 'audio-row-last', ident
    assert panel.height() - visible[-1].geometry().bottom() <= 2, ident
    for row in visible[2:]:
        assert row.description.text().strip(), ident
        buttons = [button for button in row.buttons if not button.isHidden()]
        for button in buttons:
            origin = button.mapTo(row, QPoint())
            assert row.height() - (origin.y() + button.height()) >= 11, (ident, button.text())
            assert origin.y() >= 11, (ident, button.text())
            assert button.width() >= button.sizeHint().width(), (ident, button.text())
    if name == 'first-crossing':
        assert visible[2:] == [panel.prompt, panel.routes['mic']], ident
        assert panel.prompt.action_bar.geometry().left() > panel.prompt.description.geometry().right(), ident
        first, second = panel.prompt.buttons
        assert first.geometry().right() < second.geometry().left(), ident
        assert first.y() == second.y(), ident
    if name == 'incoming-approval':
        assert visible[2:] == [panel.routes['mic'], panel.incoming], ident
        row = panel.incoming
        description = row.description
        padding = row.layout().contentsMargins()
        assert description.y() >= padding.top(), ident
        assert description.height() >= description.heightForWidth(description.width()), ident
        assert row.height() - row.action_bar.geometry().bottom() - 1 >= padding.bottom(), ident
    assert root.grab().save(str(out / f'qt-{ident}.png')), ident
    containers = [dict(id='page', rect=[0, 0, root.width(), root.height()], minInset=16,
                       texts=qt_texts(root, root))]
    containers.append(dict(id='audio-controls', rect=qt_rect(root, page.automatic), minInset=16,
                           texts=qt_texts(root, page.automatic, group='Audio reading column')))
    if name in ('more', 'saved-device'):
        containers.append(dict(id='more', rect=qt_rect(root, page.more), minInset=16,
                               texts=qt_texts(root, page.more)))
        containers.append(dict(id='preferences', rect=qt_rect(root, page.preferences), minInset=16,
                               texts=qt_texts(root, page.preferences, group='Preferences labels')))
    root.close()
    root.deleteLater()
    return dict(id=ident, containers=containers)

def mac_mock(name, contrast, fixture, out):
    dark = contrast == 'dark'
    palette = (('#1e2023', '#282b30', '#eef0f3', '#b6bbc5', '#40444c', '#2481f5') if dark else
               ('#f4f5f7', '#ffffff', '#22242a', '#595d66', '#dcdfe4', '#0877eb'))
    background, panel, ink, secondary, rule, accent = map(QColor, palette)
    prefs, _, sound, mic, offer, incoming = audio_page_model(fixture.settings, fixture)
    width = 660
    block_x, block_w = 20, width - 40
    content_x = 36
    y = 75
    more = name in ('more', 'saved-device')
    pixmap = QPixmap(width, 545 if more else 425)
    pixmap.fill(background)
    painter = QPainter(pixmap)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rects = []

        def label(text, x, top, height, *, bold=False, size=13, colour=ink, width=580, single_line=False):
            font = QFont('Helvetica Neue', size)
            if bold:
                font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.setPen(colour)
            metrics = QFontMetrics(font)
            layout = Qt.TextFlag.TextSingleLine if single_line else Qt.TextFlag.TextWordWrap
            horizontal = Qt.AlignmentFlag.AlignHCenter if single_line else Qt.AlignmentFlag.AlignLeft
            painted = metrics.boundingRect(0, 0, width, height, layout, text)
            assert painted.height() <= height and painted.width() <= width, (name, text, painted)
            painter.drawText(x, top, width, height, horizontal | Qt.AlignmentFlag.AlignVCenter | layout, text)
            origin = x + (width - painted.width()) / 2 if single_line else x
            rects.append(dict(id=f'{text} ({len(rects)})',
                              rect=[origin, top, painted.width(), painted.height()]))

        def box(x, top, w, h, fill, border, radius=8):
            painter.setPen(border)
            painter.setBrush(fill)
            painter.drawRoundedRect(x, top, w, h, radius, radius)

        def toggle(on, top):
            fill = accent if on else rule
            x = 580
            box(x, top, 40, 23, fill, fill, 11)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor('white'))
            painter.drawEllipse(x + (21 if on else 3), top + 3, 17, 17)

        def button_width(text):
            metrics = QFontMetrics(QFont('Helvetica Neue', 12))
            return max(68, max(metrics.horizontalAdvance(text), metrics.boundingRect(text).width()) + 24)

        def button(text, x, top):
            w = button_width(text)
            box(x, top, w, 24, background, rule, 6)
            label(text, x + 11, top, 24, size=12, width=w - 22, single_line=True)

        def prompt_row(message, titles, top):
            right = block_x + block_w - 16
            left = right - sum(map(button_width, titles)) - 8
            label(message, content_x, top, 36, bold=True, width=left - content_x - 8)
            button(titles[0], left, top + 6)
            button(titles[1], right - button_width(titles[1]), top + 6)

        label('Audio', block_x, 20, 42, bold=True, size=25)
        lines = [mic] if offer or incoming else [sound, mic]
        incoming_padding = 11
        extra = (36 if offer else 0) + (36 + 22 + 2 * incoming_padding if incoming else 0)
        audio_h = 100 + sum(36 + 30 * bool(line.action) + 22 * bool(line.detail) for line in lines) + extra
        box(block_x, y, block_w, audio_h, panel, rule)
        for text, checked in ((HEAR, prefs['hear_controlled']), (MIC, prefs['mic_enabled'])):
            label(text, content_x, y + 4, 42, bold=True)
            toggle(checked, y + 13)
            y += 48
            painter.setPen(rule)
            painter.drawLine(content_x, y, block_x + block_w - 16, y)
        if offer:
            prompt_row(offer[1], ('Turn on', 'Not now'), y)
            y += 36
        for line in lines:
            label(line.message, content_x, y + 3, 34, colour=secondary)
            y += 36
            if line.detail:
                label(line.detail, content_x, y - 2, 22, colour=secondary, size=12)
                y += 22
            if line.action:
                button(line.label, content_x, y)
                y += 30
        if incoming:
            y += incoming_padding
            prompt_row(incoming[2], ('Allow audio', 'Decline'), y)
            label('Your sound can play on the other computer while it controls this one.',
                  content_x, y + 36, 22, colour=secondary, size=12)
        y = 75 + audio_h + 18
        box(block_x, y, block_w, 245 if more else 39, panel, rule)
        label('More', content_x, y, 40, bold=True)
        if more:
            y += 42
            menus = chooser_items(fixture.devices, prefs, 'macos')
            for field, title in (('output', 'Output device'), ('mic_input', 'Microphone'), ('capture_app', 'App to share')):
                label(title, content_x, y, 36, bold=True)
                box(390, y + 6, 230, 25, background, rule, 5)
                label(dict(menus[field])[prefs[field]], 402, y + 6, 25, size=12, width=210)
                y += 37
            label(MUTE_SPEAKERS, content_x, y, 48, bold=True, width=520)
            toggle(prefs['mute_local_speaker'], y + 12)
            label('Route media keys', content_x, y + 47, 37, colour=accent)
    finally:
        painter.end()
    ident = f'{name}-{contrast}-660'
    assert pixmap.save(str(out / f'mac-mock-{ident}.png')), ident
    panel_texts = [dict(record) for record in rects if 75 <= record['rect'][1] < 75 + audio_h]
    return dict(id=ident, containers=[
        dict(id='mock-page', rect=[0, 0, width, pixmap.height()], minInset=16, texts=rects),
        dict(id='mock-audio-controls', rect=[block_x, 75, block_w, audio_h], minInset=16,
             texts=panel_texts)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('state', choices=STATES)
    parser.add_argument('appearance', choices=('light', 'dark'))
    parser.add_argument('width', type=int, choices=(460, 660, 720),
                        help='460 or 720 for Qt, 660 for the Mac illustration')
    parser.add_argument('output', type=Path)
    args = parser.parse_args()

    os.environ['QT_QPA_PLATFORM'] = 'offscreen'
    app = QApplication([])
    app.setApplicationName('Beamer Audio render')
    theme.init_fonts()
    app.setFont(theme.font(theme.TYPE['body']))
    motion.reduced = lambda: True
    theme.set_dark(args.appearance == 'dark')
    app.setStyleSheet(theme.stylesheet())
    fixture = AudioFixture()
    configure(args.state, fixture)
    args.output.mkdir(parents=True, exist_ok=True)
    if args.width == 660:
        scene = mac_mock(args.state, args.appearance, fixture, args.output)
    else:
        scene = qt_scene(args.state, args.appearance, args.width, fixture, app, args.output)
    print(json.dumps(scene, ensure_ascii=False))


if __name__ == '__main__':
    main()
