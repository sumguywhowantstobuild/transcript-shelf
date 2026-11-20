import gc
import weakref
from types import SimpleNamespace

import shiboken6
from PySide6.QtWidgets import QWidget
from qt_teardown import finish_qt_objects, uses_qt


class _Cycle:
    pass


def test_the_end_of_a_test_deletes_what_was_left_for_later_and_frees_cycles(qapp):
    left = QWidget()
    left.deleteLater()
    caught = _Cycle()
    caught.me = caught
    gone = weakref.ref(caught)
    gc.disable()
    try:
        del caught
        assert shiboken6.isValid(left) and gone() is not None  # nothing delivers either on its own
        finish_qt_objects()
        assert not shiboken6.isValid(left) and gone() is None
    finally:
        gc.enable()


def test_only_a_test_that_asked_for_qt_gets_the_sweep(qapp):
    assert uses_qt(SimpleNamespace(fixturenames=["tmp_path", "qtbot"]))
    assert uses_qt(SimpleNamespace(fixturenames=["qapp"]))
    assert not uses_qt(SimpleNamespace(fixturenames=["tmp_path", "monkeypatch"]))


def test_the_sweep_wraps_pytest_qts_teardown_from_outside(request):
    # pluggy calls hook implementations from the end of this list to the start, and a wrapper called first is outermost:
    # so the sweep before pytest-qt's first event pump needs the conftest wrapper after pytest-qt's in the list.
    impls = request.config.pluginmanager.hook.pytest_runtest_teardown.get_hookimpls()
    names = [impl.plugin_name for impl in impls]
    ours = next(i for i, impl in enumerate(impls) if impl.plugin_name.endswith("conftest.py"))
    qt = next(i for i, name in enumerate(names) if name == "pytest-qt")
    assert impls[ours].wrapper and impls[ours].tryfirst and ours > qt, names
