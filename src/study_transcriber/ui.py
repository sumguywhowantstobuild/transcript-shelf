"""The one way outside text reaches a widget: as the exact characters, never as markup Qt might draw or fetch
(a title such as ``<img src="\\\\host\\share\\p.png">`` would otherwise make Qt look for a network file)."""

import html

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractButton, QLabel, QLineEdit, QTextEdit


def plain(widget: QLabel | QLineEdit | QAbstractButton | QTextEdit, text: str) -> None:
    """Set ``text`` on a label (as plain text, whatever format it had), a field, a button or the Read panel's text view
    (which ``setPlainText`` fills with the characters, never reading them as markup)."""
    if isinstance(widget, QTextEdit):
        widget.setPlainText(text)
        return
    if isinstance(widget, QLabel):
        widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setText(text)


def tip(widget, text: str) -> None:
    """Set a tooltip that shows the exact characters. A tooltip is rich text when it looks like markup, so the
    text is escaped and kept in a paragraph that keeps its spaces and line breaks."""
    widget.setToolTip("<p style='white-space:pre-wrap'>" + html.escape(text) + "</p>")
