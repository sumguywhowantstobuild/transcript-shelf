"""What the end of a test that uses Qt does with the Qt objects it left behind (see ``conftest.pytest_runtest_teardown``)."""

import gc
import sys

QT_FIXTURES = ("qtbot", "qapp")  # every test that makes a widget asks for one of these, directly or through a fixture


def uses_qt(item) -> bool:
    """Whether this test asked for Qt (so the sweep after it is worth its cost), in a process where Qt is running."""
    widgets = sys.modules.get("PySide6.QtWidgets")
    if widgets is None or widgets.QApplication.instance() is None:
        return False
    names = getattr(item, "fixturenames", ())
    return any(name in names for name in QT_FIXTURES)


def finish_qt_objects() -> None:
    """Delete what was left for later and free what is caught in reference cycles, now, between tests, on the main thread.

    pytest-qt closes a test's widgets and asks for their deletion (``deleteLater``), but nothing delivers that until some
    later event loop, and a widget caught in a reference cycle is otherwise freed by Python's garbage collector whenever it
    next runs: once that was inside Qt's own event pump at the start of a teardown, and the worker died with
    "Fatal Python error: Aborted". Doing both at points where no Qt event is being handled makes that moment less likely;
    the collector can still run inside a test's own waits.
    """
    widgets = sys.modules.get("PySide6.QtWidgets")
    if widgets is None or widgets.QApplication.instance() is None:
        return  # this test (and every one before it in this process) used no Qt
    from PySide6.QtCore import QCoreApplication, QEvent

    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    gc.collect()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)  # anything the collection itself left for later
