"""Every Python override of a Qt virtual method in win_app keeps its exceptions inside.

Under PySide 6.12 an exception that escapes an override stays pending, and Shiboken then drops a
reference to the next Python override it looks up; one loss frees that function and a later call
crashes the process. theme.qt_override logs the exception and returns the base class's result.
"""

import ast
import gc
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shiboken6
from PySide6 import QtCore, QtGui, QtNetwork, QtWidgets
from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QVBoxLayout, QWidget

import theme

APP = Path(__file__).resolve().parents[1]
GUARDS = {'theme.qt_override', 'qt_override'}
# Qt methods that C++ never calls through Python: Python code calls them directly, so an
# exception there reaches its Python caller instead of staying pending.
PLAIN = {
    'setText': (QtWidgets.QLabel, QtWidgets.QAbstractButton), 'clear': (QtWidgets.QLabel,),
    'setWordWrap': (QtWidgets.QLabel,), 'setTextFormat': (QtWidgets.QLabel,), 'setIndent': (QtWidgets.QLabel,),
    'setMargin': (QtWidgets.QLabel,), 'setPixmap': (QtWidgets.QLabel,), 'setFlat': (QtWidgets.QPushButton,),
    'setContentsMargins': (QtWidgets.QLayout, QtWidgets.QWidget),
    'ensureWidgetVisible': (QtWidgets.QScrollArea,), 'start': (QtCore.QTimer,), 'stop': (QtCore.QTimer,),
    'close': (QtWidgets.QWidget,),
    # Non-virtual QSpinBox setters FittedSpinBox shadows to refit; only Python calls them.
    'setRange': (QtWidgets.QSpinBox,), 'setMinimum': (QtWidgets.QSpinBox,), 'setMaximum': (QtWidgets.QSpinBox,),
    'setPrefix': (QtWidgets.QSpinBox,), 'setSuffix': (QtWidgets.QSpinBox,),
}


def _qt_class(name):
    for module in (QtCore, QtGui, QtWidgets, QtNetwork):
        value = getattr(module, name, None)
        if isinstance(value, type) and issubclass(value, shiboken6.Shiboken.Object):
            return value
    return None


def overrides():
    """(file, line, class, method, Qt classes defining it, decorators) for each win_app method
    that overrides a name its class inherits from a Qt class, local base classes resolved by name."""
    classes = {}
    for path in sorted(APP.glob('*.py')):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'), str(path))):
            if isinstance(node, ast.ClassDef):
                bases = [base.id if isinstance(base, ast.Name) else base.attr
                         for base in node.bases if isinstance(base, (ast.Name, ast.Attribute))]
                classes.setdefault(node.name, []).append((path.name, node, bases))

    def qt_bases(name, seen):
        if name in seen:
            return set()
        found = _qt_class(name)
        result = {found} if found is not None else set()
        if name in classes:
            for _file, _node, bases in classes[name]:
                for base in bases:
                    result |= qt_bases(base, seen | {name})
        return result

    found = []
    for name, entries in classes.items():
        for file, node, bases in entries:
            qt = set().union(*(qt_bases(base, {name}) for base in bases)) if bases else set()
            for method in node.body:
                if not isinstance(method, ast.FunctionDef) or method.name.startswith('__'):
                    continue
                owners = [klass for klass in qt if hasattr(klass, method.name)]
                if owners:
                    found.append((file, method.lineno, name, method.name, owners,
                                  {ast.unparse(decorator) for decorator in method.decorator_list}))
    return found


def plain(method, owners):
    return all(any(issubclass(owner, base) for base in PLAIN.get(method, ())) for owner in owners)


class OverrideInventory(unittest.TestCase):
    def test_every_qt_virtual_override_is_guarded(self):
        found = overrides()
        virtual = [row for row in found if not plain(row[3], row[4])]
        # The scan must keep seeing the app's overrides; an empty scan would pass vacuously.
        self.assertGreater(len(virtual), 300)
        unguarded = [f'{file}:{line} {cls}.{method}' for file, line, cls, method, _owners, decorators in virtual
                     if not decorators & GUARDS]
        self.assertEqual(unguarded, [], 'Decorate these with @theme.qt_override, or list a method '
                         'C++ never calls in PLAIN:\n' + '\n'.join(unguarded))

    def test_plain_names_are_not_guarded_by_mistake(self):
        # A guard on a plain method would swallow an error its Python caller should see.
        guarded = [f'{file}:{line} {cls}.{method}' for file, line, cls, method, owners, decorators in overrides()
                   if plain(method, owners) and decorators & GUARDS]
        self.assertEqual(guarded, [])


class GuardedOverrides(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_raising_overrides_answer_with_the_base_and_lose_no_reference(self):
        class Raiser(QFrame):
            @theme.qt_override
            def eventFilter(self, watched, event):
                if event.type() == QEvent.Type.PaletteChange:
                    raise RuntimeError('synthetic filter failure')
                return False

            @theme.qt_override
            def resizeEvent(self, event):
                raise RuntimeError('synthetic resize failure')

            @theme.qt_override
            def sizeHint(self):
                raise RuntimeError('synthetic size failure')

        seen = []

        class Witness(QFrame):
            @theme.qt_override
            def eventFilter(self, watched, event):
                if event.type() == QEvent.Type.PaletteChange:
                    seen.append(watched)
                return False

        functions = [vars(Raiser)[name] for name in ('eventFilter', 'resizeEvent', 'sizeHint')]
        functions.append(vars(Witness)['eventFilter'])
        references = [sys.getrefcount(function) for function in functions]
        root = QWidget()
        root.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        column = QVBoxLayout(root)
        target = QLabel('Synthetic target')
        raiser = Raiser()
        column.addWidget(target)
        column.addWidget(raiser)
        target.installEventFilter(raiser)
        root.show()
        self.app.processEvents()
        rounds = 200
        try:
            with self.assertLogs('beamer.qt_override', 'ERROR') as logs:
                for index in range(rounds):
                    # A fresh filter has no cached override, so Shiboken looks it up during the same
                    # palette change, straight after the raiser: the case that lost a reference.
                    witness = Witness(root)
                    target.installEventFilter(witness)
                    target.installEventFilter(raiser)
                    shade = 20 + index % 200
                    target.setPalette(QPalette(QColor(shade, 0, 0)))
                    root.setPalette(QPalette(QColor(shade, shade, shade)))
                    raiser.resize(raiser.width() + 1 + index % 3, raiser.height())
                    self.app.processEvents()
                    self.assertEqual(target.palette().color(QPalette.ColorRole.Window), QColor(shade, 0, 0))
                    target.removeEventFilter(witness)
                    shiboken6.delete(witness)
                self.assertEqual(raiser.sizeHint(), QFrame.sizeHint(raiser))
            output = logs.output
            # A captured record keeps its traceback, whose frames hold the override functions.
            del logs
            gc.collect()
            # The raiser answered False, so Qt went on to the next filter every time.
            self.assertGreaterEqual(seen.count(target), rounds)
            self.assertGreaterEqual(sum('synthetic filter failure' in line for line in output), rounds)
            self.assertGreaterEqual(sum('synthetic resize failure' in line for line in output), rounds)
            self.assertTrue(any('synthetic size failure' in line for line in output))
            self.assertTrue(all('Traceback' in line for line in output))
            self.assertEqual([sys.getrefcount(function) for function in functions], references)
        finally:
            shiboken6.delete(root)
        self.app.processEvents()

    def test_base_failure_still_returns_a_value_of_the_expected_type(self):
        class Gone(QWidget):
            @theme.qt_override
            def sizeHint(self):
                raise RuntimeError('synthetic size failure')

            @theme.qt_override
            def eventFilter(self, watched, event):
                raise RuntimeError('synthetic filter failure')

        # A deleted C++ object makes the base call fail as well.
        widget, watched = Gone(), QWidget()
        shiboken6.delete(widget)
        with self.assertLogs('beamer.qt_override', 'ERROR') as logs:
            self.assertEqual(widget.sizeHint(), QSize())
            self.assertIs(widget.eventFilter(watched, QEvent(QEvent.Type.None_)), False)
        self.assertEqual(sum('also failed' in line for line in logs.output), 2)
        shiboken6.delete(watched)


if __name__ == '__main__':
    unittest.main()
