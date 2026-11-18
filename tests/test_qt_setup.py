"""Proves the window toolkit installs and runs headless, so CI can test the window (Task 6) without a screen."""

import os


def test_qt_runs_offscreen(qtbot):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QLabel

    assert os.environ["QT_QPA_PLATFORM"] == "offscreen"  # set by conftest before Qt is imported
    assert QApplication.instance().platformName() == "offscreen"
    label = QLabel()
    qtbot.addWidget(label)
    label.setTextFormat(Qt.TextFormat.PlainText)  # outside text is always plain (the plan's rule)
    label.setText("<b>not bold</b>")
    label.show()
    assert label.isVisible()
    assert label.textFormat() == Qt.TextFormat.PlainText
    assert label.text() == "<b>not bold</b>"
