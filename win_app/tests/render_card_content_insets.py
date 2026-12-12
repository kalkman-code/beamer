"""Compare the complete before/after page inventory without opening a window."""
import hashlib
import json
import os
from pathlib import Path
import re

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtWidgets import QApplication


def render(root):
    app = QApplication.instance() or QApplication([])
    pattern = re.compile(r'^(mac|qt)-(.+?)-(main|arranging|vm-screen|additional)-(light|dark)-(640|900|1300)-(page|viewport)\.png$')
    groups, inventory = {}, []
    before, after = root / 'before', root / 'after'
    before_names = {path.name for path in before.glob('*.png')}
    after_names = {path.name for path in after.glob('*.png')}
    if before_names != after_names:
        raise RuntimeError(f'Render inventories differ: {sorted(before_names ^ after_names)}')
    for name in sorted(after_names):
        match = pattern.fullmatch(name)
        if match is None:
            raise RuntimeError(f'Unrecognised render: {name}')
        platform, page, state, appearance, width, kind = match.groups()
        key = platform, page, state, kind
        groups.setdefault(key, {})[appearance, int(width)] = name
        for stage in (before, after):
            image = QImage(str(stage / name))
            if image.isNull():
                raise RuntimeError(f'Unreadable image: {stage / name}')
            inventory.append(dict(file=str((stage / name).relative_to(root)), width=image.width(), height=image.height(),
                                  sha256=hashlib.sha256((stage / name).read_bytes()).hexdigest()))
    output = root / 'contact-sheets'
    output.mkdir(exist_ok=True)
    sheets = []
    for (platform, page, state, kind), cells in groups.items():
        if len(cells) != 6:
            raise RuntimeError(f'Incomplete width/appearance matrix: {platform}/{page}/{state}/{kind}')
        scaled, row_heights = {}, []
        for appearance in ('light', 'dark'):
            height = 0
            for width in (640, 900, 1300):
                for stage in ('before', 'after'):
                    source = QImage(str(root / stage / cells[appearance, width]))
                    thumbnail = source.scaledToWidth(300, Qt.TransformationMode.SmoothTransformation)
                    scaled[appearance, width, stage] = thumbnail
                    height = max(height, thumbnail.height())
            row_heights.append(height + 36)
        sheet = QImage(6 * 312 + 12, sum(row_heights) + 50, QImage.Format.Format_ARGB32_Premultiplied)
        sheet.fill(QColor('#242424'))
        painter = QPainter(sheet)
        painter.setPen(QColor('white'))
        painter.setFont(QFont('Helvetica', 11))
        painter.drawText(12, 22, f'{platform} / {page} / {state} / {kind} — 05-11-2026')
        y = 42
        for row, appearance in enumerate(('light', 'dark')):
            for index, (width, stage) in enumerate((width, stage) for width in (640, 900, 1300) for stage in ('before', 'after')):
                x = 12 + index * 312
                painter.drawText(x, y + 16, f'{width} / {appearance} / {stage}')
                painter.drawImage(x, y + 26, scaled[appearance, width, stage])
            y += row_heights[row]
        painter.end()
        destination = output / f'{platform}-{page}-{state}-{kind}.png'
        if not sheet.save(str(destination)):
            raise RuntimeError(f'Could not save {destination}')
        sheets.append(dict(file=str(destination.relative_to(root)), width=sheet.width(), height=sheet.height(),
                           sha256=hashlib.sha256(destination.read_bytes()).hexdigest()))
    manifest = dict(images=inventory, contact_sheets=sheets)
    (root / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    print(json.dumps(dict(images=len(inventory), contact_sheets=len(sheets), root=str(root))))
    return app


if __name__ == '__main__':
    render(Path(os.environ['LEFTINSET_COMPARE']))
