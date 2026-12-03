"""Draws the program's icon file (``.ico``) from the app mark (``study_transcriber.mark``): one PNG entry per size,
16 to 256 px, the small ones the hand-drawn tiles. Both programs (PyInstaller's ``icon=``) and the installer (Inno Setup's
``SetupIconFile``) take this one file, so they can never show different marks.

An icon file is a 6-byte header, a 16-byte entry per picture and the pictures; Windows Vista and later read PNG
pictures at every size. Written here in a few lines rather than with an image library, so the build gains no package.

Run by ``build.ps1`` from the build environment, before PyInstaller: ``python app_icon.py <file>``. Prints the file."""

import os
import struct
import sys
from pathlib import Path

HEADER = struct.Struct("<HHH")  # reserved 0, type 1 (icon), count
ENTRY = struct.Struct("<BBBBHHII")  # width, height (0 means 256), colours, reserved, planes, bits, length, offset


def _png(image) -> bytes:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice

    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "PNG"):
        raise OSError("could not encode the icon's picture as PNG")
    buffer.close()
    return bytes(data)


def ico_bytes() -> bytes:
    """The icon file's bytes: the tile at every size of ``mark.ICON_SIZES``, smallest first."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtGui import QGuiApplication, QImage

    from study_transcriber import mark

    app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841 - painting needs one
    pictures = [(size, _png(mark.tile_image(size).convertToFormat(QImage.Format.Format_ARGB32)))
                for size in mark.ICON_SIZES]
    offset = HEADER.size + ENTRY.size * len(pictures)
    head = [HEADER.pack(0, 1, len(pictures))]
    for size, png in pictures:
        side = 0 if size == 256 else size
        head.append(ENTRY.pack(side, side, 0, 0, 1, 32, len(png), offset))
        offset += len(png)
    return b"".join(head) + b"".join(png for _, png in pictures)


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: app_icon.py <file.ico>", file=sys.stderr)
        return 2
    target = Path(argv[0]).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(ico_bytes())
    print(target)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
