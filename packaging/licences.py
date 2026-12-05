"""The open-source licence texts that go into the installer, and the notices that name them.

Run from ``build.ps1`` on the built program folder (``build\\dist\\TranscriptShelf``):

    licences.py collect <bundle> [--inno <Inno Setup folder>]   account for every file, write licences\\ and the notices
    licences.py verify <bundle> [--installer]                  check what collect wrote is all there
    licences.py qt-check <bundle> --work <folder>             the Qt libraries are separate files, and a copy is loaded
    licences.py check-sources                                  every vendored text still answers at its address, unchanged, and the Qt source addresses answer 200

The program folder is read file by file. Every file must belong to a component named in ``COMPONENTS`` (its licence text
goes to ``licences\\<key>\\``), every component must still have a file in the folder (a text for something that is gone would
be a stale promise), and no file may belong to two components. A file nobody accounts for stops the build and is named: a new
library, a changed file name after an update, or a copy that PyInstaller found on the build machine. Package metadata alone is
not trusted for this (it misses native libraries and the code vendored inside them), so the list is made from the files.

Where the texts come from: the installed package (a wheel's own licence file, its hash recorded here), Python's own install
(``LICENSE.txt``), the bundle itself (the IBM Plex font licence), Inno Setup's install (``license.txt``), this repository
(``LICENSE``), or ``packaging/licence_texts/`` for what no installed file carries (Qt's own and its third-party texts, Python's
incorporated-software page, libyaml, Mesa, LLVM). Each of those has the address it was fetched from and its SHA-256 in
``VENDORED``; ``check-sources`` fetches them again and compares. Nothing is fetched while building.
"""

import argparse
import base64
import ctypes
import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

NOTICES_NAME = "THIRD-PARTY-NOTICES.txt"
LICENCES_DIR = "licences"
HERE = Path(__file__).resolve().parent
TEXTS_DIR = HERE / "licence_texts"
BUNDLE_PYSIDE = "_internal/PySide6"
BUNDLE_SHIBOKEN = "_internal/shiboken6"


class LicenceError(Exception):
    """A check failed. The message is a plain sentence that says what to do."""


@dataclass(frozen=True)
class Text:
    """One licence text and where it is read from.

    kind: ``dist`` (``<distribution>:<file inside its dist-info>``), ``python`` (a file in Python's install folder), ``inno`` (a
    file in Inno Setup's install folder), ``bundle`` (a file inside the built folder), ``repo`` (a file of this repository),
    ``vendored`` (a path under ``packaging/licence_texts``) or ``statement`` (the words themselves, for a project whose
    licence is a dedication with no text file).
    name: the file name inside ``licences\\<key>\\``.
    sha256: for ``dist``, the hash of the text in the pinned package (a package that changes its text stops the build).
    between: two markers; only the part of the source from the first to the second is written (an excerpt).
    """

    kind: str
    ref: str
    name: str
    sha256: str = ""
    between: tuple[str, str] | None = None


@dataclass(frozen=True)
class Component:
    """One piece of software in the program folder (or in the installer) and the licence it is under."""

    key: str  # the folder name under licences\
    name: str
    version: str
    licence: str
    texts: tuple[Text, ...]
    files: tuple[str, ...] = ()  # patterns on bundle-relative paths: * stays in a folder, ** crosses folders
    modules: tuple[str, ...] = ()  # top-level Python module names inside the executables' archive
    stdlib: bool = False  # the Python standard library's modules
    installer_only: bool = False  # in the installer and the uninstaller, not in the program folder
    dists: tuple[str, ...] = ()  # installed distributions whose version must be ``version``
    markers: tuple[tuple[str, bytes], ...] = ()  # (file, bytes it must contain): the file says what the notice says
    where: str = ""
    note: str = ""


@dataclass(frozen=True)
class Sources:
    """Where ``default_reader`` finds what it reads."""

    repo_root: Path
    bundle: Path
    python_home: Path
    inno_dir: Path | None
    texts_dir: Path = TEXTS_DIR
    distribution: Callable[[str], importlib.metadata.Distribution] = field(default=importlib.metadata.distribution)


# ---- the texts kept in this repository ------------------------------------------------------------------------------------
# (path under packaging/licence_texts, the address it was fetched from, SHA-256). Qt 6.12.0, Python 3.14.10, libyaml 0.2.5,
# Mesa 11.2.2 and LLVM 3.6.2 are the versions the shipped files report (see ``COMPONENTS``); a moved pin means fetching these
# again (``check-sources`` says which row changed).
VENDORED: tuple[tuple[str, str, str], ...] = (
    ("qt/LGPL-3.0-only.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/LICENSES/LGPL-3.0-only.txt", "da7eabb7bafdf7d3ae5e9f223aa5bdc1eece45ac569dc21b3b037520b4464768"),
    ("qt/GPL-3.0-only.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/LICENSES/GPL-3.0-only.txt", "8ceb4b9ee5adedde47b31e975c1d90c73ad27b6b165a1dcd80c7c545eb65b903"),
    ("qt/third-party/spdx-Apache-2.0.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/LICENSES/Apache-2.0.txt", "e3ba223bb1423f0aad8c3dfce0fe3148db48926d41e6fbc3afbbf5ff9e1c89cb"),
    ("qt/third-party/spdx-CC0-1.0.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/LICENSES/CC0-1.0.txt", "a2010f343487d3f7618affe54f789f5487602331c0a8d03f49e9a7c547cf0499"),
    ("qt/third-party/spdx-Unicode-3.0.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/LICENSES/Unicode-3.0.txt", "80bb6294022d8764adb36a9d65ebb6bd94efb1865918a71e31e6c247607d7634"),
    ("qt/third-party/spdx-LicenseRef-Lcs-Telegraphics.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/LICENSES/LicenseRef-Lcs-Telegraphics.txt", "c10225ebbd5191bfdd761b0d7752c785f2453ab665d6c454473fb12d254668aa"),
    ("qt/third-party/spdx-LicenseRef-SHA1-Public-Domain.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/LICENSES/LicenseRef-SHA1-Public-Domain.txt", "65d86b8ec6b1cd8b8f6e64fd8710274ba00d6a3c520e00dfdcd1c3d2071f3305"),
    ("qt/third-party/emoji-segmenter-qt_attribution.json", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/emoji-segmenter/qt_attribution.json", "9a980fc0f9e478d2a7e9a571d4cd234c259aaf8e2ea3fb60a0a7cf02cc3c3700"),
    ("qt/third-party/md4-qt_attribution.json", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/md4/qt_attribution.json", "34bda63a2fcc23c83f2e5364ccd394553b4baa505b1f79ded9cc2161c56a9b4c"),
    ("qt/third-party/md5-qt_attribution.json", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/md5/qt_attribution.json", "20b0f1b17ccd1bd5e8d763b1cdca4b095b8f0c037644b5ee18154536b7d8425e"),
    ("qt/third-party/sha1-qt_attribution.json", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/sha1/qt_attribution.json", "53cab2c771f7f7ffbf6a58ff759e5846b746e91d98dfe467d5145edf8cd7d306"),
    ("qt/third-party/siphash-qt_attribution.json", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/siphash/qt_attribution.json", "8614947dfc0ca1d21aad2f88b4400598262ab8c08aa87c4f7acc0c2de6e5619e"),
    ("qt/third-party/wintab-qt_attribution.json", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/wintab/qt_attribution.json", "b879ea91b719531d45e1cfe33d2241d060a9260200bd91a09ada074b16063f9c"),
    ("qt/third-party/tl-expected-qt_attribution.json", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/corelib/global/qt_attribution.json", "64698063a65a1502b986bd61163b5eb9c6bde87f93feb28e4eab43ff07a4f10a"),
    ("qt/third-party/mimetypes-tika-qt_attribution.json", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/corelib/mimetypes/3rdparty/qt_attribution.json", "329652c93e6b47663115543cfd746cb56b96a98d774d540d58e64614bd9739eb"),
    ("qt/third-party/unicode-ucd-cldr-qt_attribution.json", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/corelib/text/qt_attribution.json", "4e23736600be956e4214849ad8baaa955441656db7324713fab6353c1163b4f5"),
    ("qt/third-party/D3D12MemoryAllocator-LICENSE.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/D3D12MemoryAllocator/LICENSE.txt", "5478a2f36b736e13dd3250b9c71a4ab521bc327fb9d112a92c647bf3e69ddb68"),
    ("qt/third-party/VulkanMemoryAllocator-LICENSE.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/VulkanMemoryAllocator/LICENSE.txt", "846d97c8b74ccaa92b9ad031140a04363b3b3985f318094552f297b8bda1c68e"),
    ("qt/third-party/blake2-COPYING", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/blake2/COPYING", "4103f471877ed0bae500752c5fcd7ecca409d4a4a8dc2ad40437daba60f1a2bc"),
    ("qt/third-party/double-conversion-LICENSE", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/double-conversion/LICENSE", "4af93c12062c58058378de2397dc1c92bbff9ddfb1d583a01c84127557ce97ca"),
    ("qt/third-party/easing-LICENSE", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/easing/LICENSE", "92fac99458f1754b73edf50f9c9983e0efaa06ad96e2afd5e538c79f45b4b191"),
    ("qt/third-party/freetype-LICENSE.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/freetype/LICENSE.txt", "bf543cdda11864477b8d2ca2aa9afc2aaa8f9133461b4d962ed6ec73646256a1"),
    ("qt/third-party/freetype-zlib-ZLIB-LICENSE.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/freetype/ZLIB-LICENSE.txt", "2b1f5d615382a151af3eb71462ad17d89e2efee8fa7664058d35d3d9237ebb19"),
    ("qt/third-party/freetype-bdf-BDF-LICENSE.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/freetype/BDF-LICENSE.txt", "e4e792f29e66750f2e410fd7b50a567652c180f6ee15e1a4dfa0bb5cde524537"),
    ("qt/third-party/freetype-pcf-PCF-LICENSE.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/freetype/PCF-LICENSE.txt", "6938597bfdeca0db191a8f9ede52eaf2482c2c71a0094c084747a1235f9958fe"),
    ("qt/third-party/harfbuzz-COPYING", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/harfbuzz-ng/COPYING", "ba8f810f2455c2f08e2d56bb49b72f37fcf68f1f4fade38977cfd7372050ad64"),
    ("qt/third-party/icc-LICENSE.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/icc/LICENSE.txt", "9e34ff47b3a44814e183342e7e198d127a6740e29d20e8381fba7688dafc79dd"),
    ("qt/third-party/libjpeg-LICENSE", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/libjpeg/LICENSE", "ba6bceebcba0fdd35488477c2cca8c4632ce82c74dbfbc87d886ce6fc4433579"),
    ("qt/third-party/libjpeg-ijg-ijg-license.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/libjpeg/ijg-license.txt", "1cb448f5e2e6d3aca60943f4eee1a04675628dc0266a074a42bc1560ebc28d61"),
    ("qt/third-party/libpng-LICENSE", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/libpng/LICENSE", "bdb0a645ea18c60507d0368379b1ac5474b92255fcc2d115e07486a7672ba526"),
    ("qt/third-party/libpsl-publicsuffix-PSL-LICENSE.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/libpsl/PSL-LICENSE.txt", "3f3d9e0024b1921b067d6f7f88deb4a60cbe7a78e76c64e3f1d7fc3b779b9d04"),
    ("qt/third-party/libpsl-chromium-LICENSE.chromium", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/libpsl/src/LICENSE.chromium", "1d7f52747a9169751cdf2641a8299c0098e9ecdf9429296ffd55bdb14c9ed5b3"),
    ("qt/third-party/md4c-LICENSE.md", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/md4c/LICENSE.md", "d30937367d5413e7eaa218b1640b8946ff76fd34d97152f6979fd96169d5d0fc"),
    ("qt/third-party/pcre2-LICENCE.md", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/pcre2/LICENCE.md", "197d8a73ffee0d6b09adba2f9c677b5f5aede24edf89258a68e48248d010d811"),
    ("qt/third-party/pcre2-sljit-LICENSE-SLJIT", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/pcre2/LICENSE-SLJIT", "5f216505c0f6ea3273caec89e766eef93cdeb7bbb0c429f9360116d7c938feeb"),
    ("qt/third-party/pixman-LICENSE", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/pixman/LICENSE", "942c4f2a80394d3f53599b8382e9f27349b95c45d92b69b84f26d404f4dd74a5"),
    ("qt/third-party/rfc6234-LICENSE", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/rfc6234/LICENSE", "7ccebd514aaabc86192f957d773cebf06577c12fe9f25ecd419c6cac5da7a14c"),
    ("qt/third-party/sha3-cc0-CC0_LICENSE", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/sha3/CC0_LICENSE", "1f2786e2c5befeb4dcba6638db6528bf96ef5d2cf24bc85ab5a81ef00abef59d"),
    ("qt/third-party/sha3-brg-BRG_ENDIAN_LICENSE", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/sha3/BRG_ENDIAN_LICENSE", "2fed6f252ca4a7e813811de3cd3cd08183edd4138bdee909410ef6eee394e82c"),
    ("qt/third-party/tinycbor-LICENSE", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/tinycbor/LICENSE", "3c6ba0b5bfa7830505301ffb336a17b0748e0d61c4d34216e9dc98f10e40395e"),
    ("qt/third-party/zlib-LICENSE", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/3rdparty/zlib/LICENSE", "d7e3139972874dc8abdbbfce27ec1e6f942b28279dd7d27453630a8b4610e080"),
    ("qt/third-party/gui-qimagetransform-LICENSE.QIMAGETRANSFORM.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/gui/painting/LICENSE.QIMAGETRANSFORM.txt", "46b3cbfa2f2946b93291506351e9be1dd0a28d2a53260f5aa488abd36fbeca9d"),
    ("qt/third-party/gui-xconsortium-LICENSE.XCONSORTIUM.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/gui/painting/LICENSE.XCONSORTIUM.txt", "a216b01291eb38fc1af93cfccf1fc67b48d9923612e517c2a695e95b3f03c22c"),
    ("qt/third-party/gui-minienginemipmap-LICENSE.MiniEngine.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/gui/rhi/LICENSE.MiniEngine.txt", "cf248820bf1178370bb4f1670a59f8748d46bc96d0f64080cd631511c6046409"),
    ("qt/third-party/gui-aglfn-LICENSE.AGLFN.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/gui/text/LICENSE.AGLFN.txt", "40818155548ff41c67d3a40edf355e9658992b292c227f4c1147425cedc746c6"),
    ("qt/third-party/gui-xsvg-LICENSE.XSVG.txt", "https://raw.githubusercontent.com/qt/qtbase/v6.12.0/src/gui/util/LICENSE.XSVG.txt", "3a946598a9f674d44df764279ca0b85b5d6faba08f3bc75d8e0fcf6cd729a9bd"),
    ("qt/third-party/libtiff-COPYRIGHT", "https://raw.githubusercontent.com/qt/qtimageformats/v6.12.0/src/3rdparty/libtiff/COPYRIGHT", "fbd6fed7938541d2c809c0826225fc85e551fdbfa8732b10f0c87e0847acafd7"),
    ("qt/third-party/libwebp-COPYING", "https://raw.githubusercontent.com/qt/qtimageformats/v6.12.0/src/3rdparty/libwebp/COPYING", "5aec868f669e384a22372a4e8a1a6cd7d44c64cd451f960ca69cc170d1e13acf"),
    ("python/license.rst", "https://raw.githubusercontent.com/python/cpython/v3.14.10/Doc/license.rst", "8a7329b25131f64b2bea284155f0824876b1af9f4a2f970e6335751d97dfa6dd"),
    ("libyaml/License", "https://raw.githubusercontent.com/yaml/libyaml/0.2.5/License", "c40112449f254b9753045925248313e9270efa36d226b22d82d4cc6c43c57f29"),
    ("mesa/license.html", "https://gitlab.freedesktop.org/mesa/mesa/-/raw/mesa-11.2.2/docs/license.html", "288ddfae338be168ef2492c21de42ee2f5c8ebc5a734b4e58b37007141bc2d6d"),
    ("llvm/LICENSE.TXT", "https://raw.githubusercontent.com/llvm/llvm-project/llvmorg-3.6.2/llvm/LICENSE.TXT", "e3bc36440fc927c62d5cc24efeefe225a14d4e34ffeb0c92e430625cce9ee444"),
)

_QT_THIRD_PARTY = tuple(Text("vendored", row[0], "third-party/" + row[0].rpartition("/")[2])
                        for row in VENDORED if row[0].startswith("qt/third-party/"))

# Python's own LICENSE.txt holds several licences one after the other; each component takes its part.
_PY_MICROSOFT = ("Additional Conditions for this Windows binary build", 'This program, "bzip2"')
_PY_BZIP2 = ('This program, "bzip2"', "libffi - Copyright")
_PY_LIBFFI = ("libffi - Copyright", "BSD License")
_PY_ZSTD = ("BSD License", "Apache License")
_PY_APACHE = ("Apache License", "This software is copyrighted by the Regents")

_PYTHON_FILES = ("_internal/python314.dll", "_internal/python3.dll", "_internal/base_library.zip", "_internal/_ctypes.pyd",
                 "_internal/_hashlib.pyd", "_internal/_queue.pyd", "_internal/_socket.pyd", "_internal/_sqlite3.pyd",
                 "_internal/_ssl.pyd", "_internal/_uuid.pyd", "_internal/_wmi.pyd", "_internal/select.pyd",
                 "_internal/unicodedata.pyd")

COMPONENTS: tuple[Component, ...] = (
    Component(
        key="transcript-shelf", name="Transcript Shelf (this program)", version="", licence="MIT",
        files=("_internal/transcript_shelf/data/*", "_internal/transcript_shelf/engine/*", "_internal/transcript_shelf/phone/*",
               "_internal/transcript_shelf/scaffold/*", "_internal/transcript_shelf/engine_helper.py"),
        modules=("transcript_shelf", "cli_entry", "__main__"),
        texts=(Text("repo", "LICENSE", "LICENSE.txt"),),
        note="The program's own licence: the MIT licence asks for its notice to travel with every copy."),
    Component(
        key="ibm-plex", name="IBM Plex Sans and IBM Plex Mono (the program's fonts)", version="", licence="OFL-1.1",
        files=("_internal/transcript_shelf/fonts/*",),
        texts=(Text("bundle", "_internal/transcript_shelf/fonts/OFL.txt", "OFL.txt"),),
        where="https://github.com/IBM/plex",
        note="The SIL Open Font Licence text is the one that sits beside the fonts in the program folder."),
    Component(
        key="pyinstaller", name="PyInstaller (its bootloader inside both programs, and its run-time hooks)",
        version="6.22.3", licence="GPL-2.0-or-later with the Bootloader exception; Apache-2.0 for the run-time hooks",
        files=("TranscriptShelf.exe", "tshelf.exe"), modules=("pyi_rth_*", "pyimod*", "pyiboot*", "_pyi_rth_utils"),
        dists=("pyinstaller",),
        texts=(Text("dist", "pyinstaller:licenses/COPYING.txt", "COPYING.txt",
                    sha256="0598064c7d2718e38d7914a7d08343b2fa008e3bea9ebba2aa7a6ffa5900dd64"),
               Text("vendored", "qt/third-party/spdx-Apache-2.0.txt", "Apache-2.0.txt")),
        where="https://pyinstaller.org/",
        note="The bootloader exception lets the programs carry the bootloader without any condition on them."),
    Component(
        key="python", name="Python", version="3.14", licence="PSF-2.0", stdlib=True, files=_PYTHON_FILES,
        texts=(Text("python", "LICENSE.txt", "LICENSE.txt"), Text("vendored", "python/license.rst", "incorporated-software.rst")),
        where="https://www.python.org/",
        note="The interpreter, the standard library and the extension modules of the Windows build of Python. "
             "incorporated-software.rst is Python's own page of licences for code built into it (zlib, mimalloc, "
             "the Unicode data, the hash and random-number code, and others)."),
    Component(
        key="openssl", name="OpenSSL 3 (libssl and libcrypto, as built into Python's Windows installer)", version="", licence="Apache-2.0",
        files=("_internal/libcrypto-3.dll", "_internal/libssl-3.dll"),
        texts=(Text("python", "LICENSE.txt", "LICENSE.txt", between=_PY_APACHE),), where="https://www.openssl.org/"),
    Component(
        key="libffi", name="libffi", version="", licence="MIT", files=("_internal/libffi-8.dll",),
        texts=(Text("python", "LICENSE.txt", "LICENSE.txt", between=_PY_LIBFFI),), where="https://sourceware.org/libffi/"),
    Component(
        key="bzip2", name="bzip2 (inside _bz2.pyd)", version="1.0.8", licence="bzip2 licence (BSD-style)", files=("_internal/_bz2.pyd",),
        texts=(Text("python", "LICENSE.txt", "LICENSE.txt", between=_PY_BZIP2),), where="https://sourceware.org/bzip2/"),
    Component(
        key="zstd", name="Zstandard (inside _zstd.pyd)", version="", licence="BSD-3-Clause", files=("_internal/_zstd.pyd",),
        texts=(Text("python", "LICENSE.txt", "LICENSE.txt", between=_PY_ZSTD),), where="https://facebook.github.io/zstd/"),
    Component(
        key="liblzma", name="liblzma from XZ Utils (inside _lzma.pyd)", version="", licence="public domain", files=("_internal/_lzma.pyd",),
        texts=(Text("statement", "liblzma, the library of XZ Utils, is in the public domain: its authors have given up all "
                                 "rights to it. See https://tukaani.org/xz/ (the COPYING file there).", "NOTICE.txt"),),
        where="https://tukaani.org/xz/"),
    Component(
        key="libmpdec", name="libmpdec (inside _decimal.pyd)", version="", licence="BSD-2-Clause", files=("_internal/_decimal.pyd",),
        texts=(Text("vendored", "python/license.rst", "LICENSE.txt",
                    between=("libmpdec\n--------", "W3C C14N test suite\n-----")),),
        where="https://www.bytereef.org/mpdecimal/"),
    Component(
        key="sqlite", name="SQLite (sqlite3.dll)", version="", licence="public domain", files=("_internal/sqlite3.dll",),
        texts=(Text("statement", "SQLite is in the public domain: its authors have given up all rights to it. "
                                 "See https://sqlite.org/copyright.html.", "NOTICE.txt"),),
        where="https://sqlite.org/"),
    Component(
        key="msvc-runtime", name="Microsoft Visual C++ runtime (VCRUNTIME140 and MSVCP140 files)", version="",
        licence="Microsoft Distributable Code terms",
        files=("_internal/VCRUNTIME140*.dll", f"{BUNDLE_PYSIDE}/VCRUNTIME140*.dll", f"{BUNDLE_PYSIDE}/MSVCP140*.dll",
               f"{BUNDLE_SHIBOKEN}/VCRUNTIME140*.dll", f"{BUNDLE_SHIBOKEN}/MSVCP140*.dll"),
        texts=(Text("python", "LICENSE.txt", "terms-as-python-states-them.txt", between=_PY_MICROSOFT),
               Text("statement", "These are Microsoft's redistributable Visual C++ runtime files, copied unchanged from "
                                 "Python's Windows build and from the PySide6 and shiboken6 wheels. Microsoft's terms for "
                                 "redistributing them are in the Distributable Code section of the licence terms of "
                                 "Visual Studio (https://learn.microsoft.com/en-us/visualstudio/releases/2022/redistribution); "
                                 "terms-as-python-states-them.txt is how the Python project states what applies when "
                                 "they travel in a Windows build.", "NOTICE.txt")),
        where="https://learn.microsoft.com/en-us/visualstudio/releases/2022/redistribution"),
    Component(
        key="qt-pyside6", name="Qt and PySide6 (with shiboken6)", version="6.12.0", licence="LGPL-3.0-only",
        files=(f"{BUNDLE_PYSIDE}/Qt6*.dll", f"{BUNDLE_PYSIDE}/Qt*.pyd", f"{BUNDLE_PYSIDE}/pyside6.abi3.dll",
               f"{BUNDLE_PYSIDE}/plugins/**", f"{BUNDLE_PYSIDE}/translations/*.qm", f"{BUNDLE_SHIBOKEN}/Shiboken.pyd",
               f"{BUNDLE_SHIBOKEN}/shiboken6.abi3.dll", f"{BUNDLE_PYSIDE}/*.py", f"{BUNDLE_SHIBOKEN}/*.py"),
        # No modules: the spec collects PySide6's and shiboken6's Python files as plain files (the two .py files above), so
        # either name in the executables' archive is a change to stop on, not something to account for.
        dists=("PySide6-Essentials", "shiboken6"),
        texts=(Text("vendored", "qt/LGPL-3.0-only.txt", "LGPL-3.0-only.txt"),
               Text("vendored", "qt/GPL-3.0-only.txt", "GPL-3.0-only.txt"), *_QT_THIRD_PARTY),
        where="https://www.qt.io/",
        note="Qt's own third-party code (pcre2, zlib, FreeType, HarfBuzz, libpng, libjpeg, libtiff, libwebp and others) keeps "
             "its own licences; their texts are in the third-party folder."),
    Component(
        key="mesa-llvmpipe", name="Mesa 11.2.2 and LLVM 3.6.2 (opengl32sw.dll, Qt's software OpenGL)", version="",
        licence="MIT (Mesa); University of Illinois/NCSA Open Source License (LLVM 3.6.2)",
        files=(f"{BUNDLE_PYSIDE}/opengl32sw.dll",),
        markers=((f"{BUNDLE_PYSIDE}/opengl32sw.dll", b"Mesa 11.2.2"), (f"{BUNDLE_PYSIDE}/opengl32sw.dll", b"LLVM 3.6.2")),
        texts=(Text("vendored", "mesa/license.html", "Mesa-license.html"), Text("vendored", "llvm/LICENSE.TXT", "LLVM-LICENSE.TXT")),
        where="https://www.mesa3d.org/"),
    Component(
        key="pyyaml", name="PyYAML (with libyaml, built into its _yaml module)", version="6.0.4", licence="MIT",
        files=("_internal/yaml/_yaml.*.pyd",), modules=("yaml",), dists=("PyYAML",),
        texts=(Text("dist", "PyYAML:licenses/LICENSE", "LICENSE",
                    sha256="8d3928f9dc4490fd635707cb88eb26bd764102a7282954307d3e5167a577e8a4"),
               Text("vendored", "libyaml/License", "libyaml-License")),
        where="https://pyyaml.org/"),
    Component(
        key="inno-setup", name="Inno Setup (the installer, and the uninstaller it puts in the program folder)", version="7.1",
        licence="Inno Setup License", installer_only=True,
        texts=(Text("inno", "license.txt", "license.txt"),), where="https://jrsoftware.org/isinfo.php",
        note="The setup programs are Inno Setup's own, unmodified. Its licence asks that its copyright notice and web "
             "addresses stay in what is distributed in binary form (they stay in the setup programs) and that a modified "
             "version be marked as such (this one is not modified)."),
)

# What the person downloads or installs themselves: named, never shipped. Each licence is the one read at the project's own
# source (PyPI's metadata for the two Python packages, the model's card, the winget manifest for the program that package
# installs, the LICENSE file of each project); none is verified further than that.
_NOT_SHIPPED = (
    ("faster-whisper (the speech engine's program, MIT) and CTranslate2 (the library it runs on, MIT)",
     "faster-whisper and CTranslate2 are the two packages Transcript Shelf's engine setup installs on purpose, with the "
     "packages they need (named in the engine's pinned list, requirements-engine.txt, in the program folder). "
     "faster-whisper is under the MIT licence and CTranslate2 is under the MIT licence; every other package keeps its own "
     "licence file in the engine folder it is installed into."),
    ("The speech model",
     "The Whisper model (Systran's faster-whisper-small) is downloaded from Hugging Face; its model card gives the MIT licence. "
     "The engine's own Python (a standalone Python from python-build-standalone) is under the PSF licence, and, for a "
     "graphics card, NVIDIA's cuBLAS libraries come with NVIDIA's own licence file, kept with them."),
    ("FFmpeg (and FFprobe)",
     "FFmpeg is installed by you through winget (the Gyan.FFmpeg package). That package lists the licence GPL-3.0; "
     "FFmpeg's own legal page is https://www.ffmpeg.org/legal.html."),
    ("yt-dlp",
     "yt-dlp is downloaded by Transcript Shelf's setup from the project's releases and checked against its published sums. "
     "It is released into the public domain under the Unlicense (https://github.com/yt-dlp/yt-dlp/blob/master/LICENSE)."),
    ("Git",
     "Git is installed by you through winget (the Git.Git package, Git for Windows). That package lists the licence "
     "GPL-2.0 (https://github.com/git-for-windows/build-extra/blob/HEAD/LICENSE.txt)."),
    ("Deno",
     "Deno is installed by you through winget (the DenoLand.Deno package). It is under the MIT licence "
     "(https://github.com/denoland/deno/blob/HEAD/LICENSE.md)."),
)


# ---- reading texts ------------------------------------------------------------------------------------------------------

def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _pattern(glob: str) -> re.Pattern[str]:
    """A bundle path pattern: ``*`` and ``?`` stay inside one folder, ``**`` crosses folders; capitals are ignored."""
    out = []
    index = 0
    while index < len(glob):
        if glob.startswith("**", index):
            out.append(".*")
            index += 2
        elif glob[index] == "*":
            out.append("[^/]*")
            index += 1
        elif glob[index] == "?":
            out.append("[^/]")
            index += 1
        else:
            out.append(re.escape(glob[index]))
            index += 1
    return re.compile("".join(out), re.IGNORECASE)


def _trim(data: bytes) -> bytes:
    """An excerpt without the separator lines (dashes, equals signs) it ends on."""
    lines = data.rstrip().splitlines()
    while lines and not lines[-1].strip(b" \t-=*#"):
        lines.pop()
    return b"\n".join(lines).rstrip() + b"\n"


def excerpt(data: bytes, between: tuple[str, str], what: str) -> bytes:
    """The part of ``data`` from the first marker up to (not including) the second."""
    start_marker, end_marker = (marker.encode("utf-8") for marker in between)
    start = data.find(start_marker)
    if start < 0:
        raise LicenceError(f"the licence text for {what} cannot be cut out: the marker {between[0]!r} is not in its source any more; "
                           "read the source and update the markers in packaging/licences.py")
    end = data.find(end_marker, start + len(start_marker))
    if end < 0:
        raise LicenceError(f"the licence text for {what} cannot be cut out: the marker {between[1]!r} is not in its source any more; "
                           "read the source and update the markers in packaging/licences.py")
    return _trim(data[start:end])


def default_reader(sources: Sources) -> Callable[[Text], bytes]:
    """The reader ``collect`` uses: each text from its own source, with the hash checks."""
    recorded = {row[0]: row[2] for row in VENDORED}

    def read_file(path: Path, what: str) -> bytes:
        try:
            return path.read_bytes()
        except OSError as error:
            raise LicenceError(f"the licence text {what} cannot be read ({path}): {error.strerror or error}") from error

    def read(text: Text) -> bytes:
        kind = text.kind
        if kind == "vendored":
            data = read_file(sources.texts_dir / text.ref, text.ref)
            if text.ref not in recorded:
                raise LicenceError(f"the licence text {text.ref} has no recorded address and hash in packaging/licences.py")
            if _digest(data) != recorded[text.ref]:
                raise LicenceError(f"the licence text {text.ref} changed since it was fetched (packaging/licence_texts); "
                                   "fetch it again from its address and update its hash")
            return data
        if kind == "repo":
            return read_file(sources.repo_root / text.ref, text.ref)
        if kind == "bundle":
            return read_file(sources.bundle / text.ref, text.ref)
        if kind == "python":
            return read_file(sources.python_home / text.ref, f"Python's {text.ref}")
        if kind == "inno":
            if sources.inno_dir is None:
                raise LicenceError("Inno Setup's licence text is needed for the installer: pass the folder of the Inno Setup "
                                   "that compiles it (--inno <folder>)")
            return read_file(sources.inno_dir / text.ref, f"Inno Setup's {text.ref}")
        if kind == "dist":
            name, _, inner = text.ref.partition(":")
            try:
                dist = sources.distribution(name)
            except importlib.metadata.PackageNotFoundError as error:
                raise LicenceError(f"{name} is not installed, so its licence text cannot be read; run this from the build "
                                   "environment") from error
            entry = next((item for item in (dist.files or ()) if str(item).replace("\\", "/").endswith(f".dist-info/{inner}")), None)
            if entry is None:
                raise LicenceError(f"{name} has no file {inner} in its metadata: read its licence by hand and update the "
                                   "entry in packaging/licences.py")
            data = read_file(Path(str(dist.locate_file(entry))), f"{name}:{inner}")
            if text.sha256 and _digest(data) != text.sha256:
                raise LicenceError(f"the licence text {inner} of {name} changed from the one recorded in packaging/licences.py; "
                                   "read it, then record its new hash")
            return data
        if kind == "statement":
            return text.ref.encode("utf-8") + b"\n"
        raise LicenceError(f"unknown kind of licence text: {kind}")

    return read


# ---- the inventory --------------------------------------------------------------------------------------------------------

def _walk(bundle: Path) -> list[str]:
    if not bundle.is_dir():
        raise LicenceError(f"the program folder {bundle} does not exist")
    found = []
    for path in sorted(bundle.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(bundle).as_posix()
        if rel == NOTICES_NAME or rel.startswith(LICENCES_DIR + "/"):
            continue  # what this tool writes is not part of what it accounts for
        found.append(rel)
    return found


def account_for(bundle: Path, components: Sequence[Component] = COMPONENTS) -> dict[str, list[str]]:
    """Which files each component owns. Stops, naming them, on a file nobody owns, a file two components own, and a
    component with no file left in the folder."""
    patterns = [(component, [_pattern(glob) for glob in component.files]) for component in components if component.files]
    owners: dict[str, list[Component]] = {}
    unknown = []
    for rel in _walk(Path(bundle)):
        claimed = [component for component, regexes in patterns if any(regex.fullmatch(rel) for regex in regexes)]
        if not claimed:
            unknown.append(rel)
        else:
            owners[rel] = claimed
    problems = []
    if unknown:
        problems.append("These files in the program folder belong to no component in packaging/licences.py, so no licence "
                        "text would ship for them: " + ", ".join(unknown) + ". Find what each one is (a new library, a changed "
                        "name after an update, a copy found on the build machine), read its licence, and add or change the "
                        "component.")
    for rel, claimed in owners.items():
        if len(claimed) > 1:
            problems.append(f"{rel} is claimed by {' and '.join(component.name for component in claimed)}: "
                            "give it to one component in packaging/licences.py.")
    found: dict[str, list[str]] = {}
    for rel, claimed in owners.items():
        found.setdefault(claimed[0].key, []).append(rel)
    for component in components:
        if component.files and component.key not in found:
            problems.append(f"{component.name} has no file in the program folder any more: its licence text would be a stale "
                            "promise. Remove it from packaging/licences.py (or find out why the file left the build).")
    if problems:
        raise LicenceError(" ".join(problems))
    return {key: sorted(files) for key, files in found.items()}


def account_for_modules(names: Iterable[str], components: Sequence[Component], stdlib: Iterable[str]) -> dict[str, list[str]]:
    """Which component each top-level Python module inside the executables' archive belongs to. Stops, naming them, on a
    module nobody owns."""
    standard = set(stdlib)
    found: dict[str, set[str]] = {}
    unknown = set()
    for name in names:
        top = name.split(".")[0]
        owner = next((component.key for component in components
                      if any(_pattern(glob).fullmatch(top) for glob in component.modules)), None)
        if owner is None and top in standard:
            owner = next((component.key for component in components if component.stdlib), None)
        if owner is None:
            unknown.add(top)
        else:
            found.setdefault(owner, set()).add(top)
    if unknown:
        raise LicenceError("These Python modules in the programs belong to no component in packaging/licences.py: "
                           + ", ".join(sorted(unknown)) + ". Find which package each comes from, read its licence, and add "
                           "or change the component.")
    return {key: sorted(tops) for key, tops in found.items()}


def check_versions(components: Sequence[Component], installed: Callable[[str], str | None]) -> None:
    """The installed distributions are the versions the notices were written for."""
    problems = []
    for component in components:
        for dist in component.dists:
            have = installed(dist)
            if have is None:
                problems.append(f"{dist} is not installed here, so its version cannot be checked against the notices.")
            elif have != component.version:
                problems.append(f"{dist} is {have}, but packaging/licences.py describes {component.name} {component.version}: "
                                f"read what changed in {have} (its files, its licences, where its source is offered), "
                                "fetch the texts again, and update the version and the texts there.")
    if problems:
        raise LicenceError(" ".join(problems))


def vendored_python_version(rows: Sequence[tuple[str, str, str]]) -> str:
    """The Python version the vendored incorporated-software page was fetched for (from its address)."""
    for destination, url, _ in rows:
        match = re.search(r"/cpython/v(\d+\.\d+\.\d+)/", url) if destination == "python/license.rst" else None
        if match:
            return match.group(1)
    raise LicenceError("there is no Python page among the vendored texts, so the Python version cannot be checked")


def check_python_version(python_version: str, rows: Sequence[tuple[str, str, str]] = VENDORED) -> None:
    """The build's Python is the version whose licence page is vendored: a newer patch release would otherwise ship a page
    for another version under its own number."""
    pinned = vendored_python_version(rows)
    if python_version != pinned:
        raise LicenceError(f"The build Python is {python_version}, but the Python licence page in packaging/licence_texts is "
                           f"the one for {pinned}: fetch the page for {python_version} again (the Python row of VENDORED in "
                           "packaging/licences.py), read what changed, and update its address and hash.")


def _installed_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def check_markers(bundle: Path, components: Sequence[Component] = COMPONENTS) -> None:
    """Each file that carries a marker still says what the notice says it is (a library of the same name from another
    release would otherwise keep the old notice)."""
    problems = []
    for component in components:
        for rel, marker in component.markers:
            path = Path(bundle) / rel
            if not path.is_file() or marker not in path.read_bytes():
                problems.append(f"{rel} no longer contains {marker.decode('latin-1')!r}, which the notice for {component.name} "
                                "relies on: find out what the file is now and update packaging/licences.py.")
    if problems:
        raise LicenceError(" ".join(problems))


# ---- writing --------------------------------------------------------------------------------------------------------------

def _used(components: Sequence[Component], files: dict, modules: dict, installer: bool) -> list[Component]:
    return [component for component in components
            if component.key in files or component.key in modules or (component.installer_only and installer)]


def source_addresses(version: str) -> tuple[str, str, str]:
    """Where the matching source of Qt and PySide6 ``version`` is offered: the notices print these, and ``check-sources``
    requests the same three."""
    series = ".".join(version.split(".")[:2])
    return (f"https://code.qt.io/cgit/pyside/pyside-setup.git/tag/?h=v{version}",
            f"https://download.qt.io/archive/qt/{series}/{version}/single/qt-everywhere-src-{version}.tar.xz",
            f"https://github.com/qt/qtbase/tree/v{version}")


def _qt_block(component: Component) -> str:
    version = component.version
    pyside, qt_all, qt_base = source_addresses(version)
    return (
        f"Qt {version} and PySide6 {version} are used under the GNU Lesser General Public License version 3 (LGPL-3.0-only). "
        "That licence builds on the GNU General Public License version 3, so both texts are in licences\\qt-pyside6\\. "
        "They are the libraries as the Qt Company publishes them on PyPI (the PySide6-Essentials and shiboken6 wheels), "
        "unmodified.\n\n"
        "You can replace them. Every Qt, PySide6 and shiboken6 library is a separate file in the program folder, in "
        "_internal\\PySide6 and _internal\\shiboken6, and is never packed inside TranscriptShelf.exe or tshelf.exe. "
        "PySide6's and shiboken6's own Python files are there too, as plain .py files, and are never packed into the "
        "programs either. Close Transcript Shelf, replace one of those files with a changed build of the same Qt version, "
        "and the program loads your file.\n\n"
        "The matching source code for the versions in this program:\n"
        f"  PySide6 and shiboken6 {version}: {pyside}\n"
        f"  Qt {version} (all modules): {qt_all}\n"
        f"  Qt's base module on its own: {qt_base}")


def render_notices(components: Sequence[Component], python_version: str, installer: bool) -> str:
    """THIRD-PARTY-NOTICES.txt: what is in the program, under which licence, and where each text is."""
    parts = [
        "THIRD-PARTY NOTICES\n===================\n\n"
        "Transcript Shelf includes the open-source software below. Each licence text is in the licences folder next to this "
        "file, in a folder named for the component; the lines under each name say which one.\n"]
    for component in components:
        if component.installer_only and not installer:
            continue
        version = python_version if component.key == "python" and python_version else component.version
        title = f"{component.name}, version {version}" if version else component.name
        lines = [title, "-" * len(title), f"Licence: {component.licence}"]
        if component.files:
            lines.append("Files: " + ", ".join(glob.replace("/", "\\") for glob in component.files))
        if component.where:
            lines.append(f"Project: {component.where}")
        folder = f"licences\\{component.key}\\"
        loose = [text.name for text in component.texts if "/" not in text.name]
        lines.append("Texts: " + ", ".join(folder + name for name in loose))
        grouped: dict[str, list[str]] = {}
        for text in component.texts:
            if "/" in text.name:
                inside, _, name = text.name.rpartition("/")
                grouped.setdefault(inside, []).append(name)
        for inside, names in grouped.items():
            lines.append(f"Texts in {folder}{inside.replace('/', chr(92))}\\: " + ", ".join(names))
        if component.note:
            lines.append(component.note)
        if component.key == "qt-pyside6":
            lines.append("")
            lines.append(_qt_block(component))
        parts.append("\n".join(lines) + "\n")
    parts.append(
        "NOT PART OF THE INSTALLER\n=========================\n\n"
        "The programs below are not in the installer. Transcript Shelf downloads them for you when you set it up, or asks "
        "you to install them, and each one is under its own licence. They are named here so you know what they are and under "
        "what terms you receive them.\n")
    for title, words in _NOT_SHIPPED:
        parts.append(f"{title}\n{words}\n")
    return "\n".join(parts).replace("\r\n", "\n")


def collect(bundle: Path, components: Sequence[Component] = COMPONENTS, reader: Callable[[Text], bytes] | None = None,
            modules: Iterable[str] = (), installer: bool = True, stdlib: Iterable[str] = (), python_version: str = "",
            sources: Sources | None = None) -> list[str]:
    """Account for every file, then write ``licences\\`` and the notices into the folder. Reads every text before writing
    any, so a failure leaves neither. Returns the paths written (relative to the folder)."""
    bundle = Path(bundle)
    if python_version:
        check_python_version(python_version, VENDORED)
    for old in (bundle / LICENCES_DIR, bundle / NOTICES_NAME):
        if old.is_dir():
            shutil.rmtree(old)
        elif old.exists():
            old.unlink()
    files = account_for(bundle, components)
    in_modules = account_for_modules(modules, components, stdlib)
    if reader is None:
        reader = default_reader(sources or Sources(HERE.parent, bundle, Path(sys.base_prefix), None))
    used = _used(components, files, in_modules, installer)
    read: dict[str, bytes] = {}
    for component in used:
        for text in component.texts:
            data = reader(text)
            if text.between:
                data = excerpt(data, text.between, component.name)
            if not data.strip():
                raise LicenceError(f"the licence text {text.name} for {component.name} is empty")
            read[f"{LICENCES_DIR}/{component.key}/{text.name}"] = data
    notices = render_notices(used, python_version, installer).encode("utf-8")
    for rel, data in read.items():
        target = bundle / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (bundle / NOTICES_NAME).write_bytes(notices)
    return list(read)


def verify(bundle: Path, components: Sequence[Component] = COMPONENTS, installer: bool = True) -> None:
    """What ``collect`` wrote is all there, and the folder holds nothing it does not account for."""
    bundle = Path(bundle)
    files = account_for(bundle, components)
    problems = []
    notices = bundle / NOTICES_NAME
    notice_text = notices.read_text(encoding="utf-8") if notices.is_file() else ""
    if not notice_text.strip():
        problems.append(f"{NOTICES_NAME} is missing or empty in {bundle}.")
    for component in components:
        if component.installer_only and not installer:
            continue
        for text in component.texts:
            path = bundle / LICENCES_DIR / component.key / text.name
            if not path.is_file() or not path.read_bytes().strip():
                problems.append(f"The licence text licences/{component.key}/{text.name} for {component.name} is missing or empty.")
        if notice_text and component.name not in notice_text:
            problems.append(f"{NOTICES_NAME} does not name {component.name}.")
    if problems:
        raise LicenceError(" ".join(problems))


# ---- the Python parts inside the executables (the build environment's PyInstaller reads them) ------------------------------

def _archive(exe: Path):
    from PyInstaller.archive.readers import CArchiveReader

    return CArchiveReader(str(exe))


def embedded_names(bundle: Path) -> dict[str, list[str]]:
    """The names of what is inside each executable's own archive (its scripts and the Python archive), by executable."""
    try:
        return {exe: sorted(_archive(Path(bundle) / exe).toc) for exe in ("TranscriptShelf.exe", "tshelf.exe")}
    except ModuleNotFoundError as error:
        raise LicenceError("PyInstaller is needed to read the executables' archives: run this from the build environment "
                           "(build.ps1 does)") from error


def pyz_modules(bundle: Path) -> list[str]:
    """Every module name in the two executables' Python archives, and the names of their start-up scripts."""
    names: set[str] = set()
    try:
        for exe in ("TranscriptShelf.exe", "tshelf.exe"):
            reader = _archive(Path(bundle) / exe)
            names.update(name for name, entry in reader.toc.items() if entry[4] in ("m", "s"))  # modules and scripts
            names.update(reader.open_embedded_archive("PYZ.pyz").toc)
    except ModuleNotFoundError as error:
        raise LicenceError("PyInstaller is needed to read the executables' archives: run this from the build environment "
                           "(build.ps1 does)") from error
    names.discard("PYZ.pyz")
    return sorted(names)


# ---- the Qt libraries stay replaceable files ------------------------------------------------------------------------------

QT_REQUIRED = (f"{BUNDLE_PYSIDE}/Qt6Core.dll", f"{BUNDLE_PYSIDE}/Qt6Gui.dll", f"{BUNDLE_PYSIDE}/Qt6Widgets.dll",
               f"{BUNDLE_PYSIDE}/plugins/platforms/qwindows.dll", f"{BUNDLE_PYSIDE}/__init__.py",
               f"{BUNDLE_SHIBOKEN}/__init__.py")


def qt_replaceable(bundle: Path, embedded: dict[str, list[str]], modules: Iterable[str] = ()) -> list[str]:
    """Every library under ``_internal\\PySide6`` and ``_internal\\shiboken6`` is a file on disk, the ones the program cannot
    start without (and the two packages' ``__init__.py``) are there, neither executable's archive holds a Qt, PySide6 or
    shiboken6 library, and the Python archive holds no PySide6 or shiboken6 module (the LGPL asks that the person can replace
    them). Returns the library files found."""
    bundle = Path(bundle)
    on_disk = _walk(bundle)
    libraries = sorted(path for path in on_disk
                       if path.lower().startswith((BUNDLE_PYSIDE.lower() + "/", BUNDLE_SHIBOKEN.lower() + "/"))
                       and path.lower().endswith((".dll", ".pyd")))
    if not any(Path(path).name.lower().startswith("qt6") for path in libraries):
        raise LicenceError(f"There is no Qt library under {BUNDLE_PYSIDE} in the program folder, so nothing can be checked.")
    problems = [f"{rel} is not a file in the program folder." for rel in QT_REQUIRED if rel not in on_disk]
    packed_modules = sorted(name for name in modules if name.split(".")[0] in ("PySide6", "shiboken6"))
    if packed_modules:
        problems.append(f"{', '.join(packed_modules)} are inside the executables' archive: PySide6's and shiboken6's Python "
                        "files must be plain files in the program folder (module_collection_mode in the spec).")
    for exe, names in embedded.items():
        # A library is a .dll or .pyd (PyInstaller's run-time hook script pyi_rth_pyside6 is python code, not a library).
        packed = [name for name in names
                  if name.lower().endswith((".dll", ".pyd")) or name.lower().rpartition("/")[2].startswith("qt6")]
        if packed:
            problems.append(f"{exe} holds {', '.join(packed)} inside itself: the Qt libraries must stay separate files.")
    if problems:
        raise LicenceError(" ".join(problems))
    return libraries


def wheel_copy(dist_name: str, relpath: str) -> bytes:
    """A file of an installed wheel, checked against the hash in the wheel's own RECORD."""
    try:
        dist = importlib.metadata.distribution(dist_name)
    except importlib.metadata.PackageNotFoundError as error:
        raise LicenceError(f"{dist_name} is not installed, so its Qt library cannot be used for the swap check") from error
    entry = next((item for item in (dist.files or ()) if str(item).replace("\\", "/") == relpath), None)
    if entry is None:
        raise LicenceError(f"{dist_name} has no file {relpath} in its RECORD")
    data = Path(str(dist.locate_file(entry))).read_bytes()
    if entry.hash is None or base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode() != entry.hash.value:
        raise LicenceError(f"{relpath} is not the file the {dist_name} wheel installed (its hash does not match the RECORD)")
    return data


def qt_matches_wheels(bundle: Path, distribution: Callable[[str], importlib.metadata.Distribution] = importlib.metadata.distribution
                      ) -> int:
    """Every file under ``_internal\\PySide6`` and ``_internal\\shiboken6`` is byte for byte the file the PySide6-Essentials or
    shiboken6 wheel installed (hashes from the wheels' own RECORD): the notices say the libraries are unmodified, as the Qt
    Company publishes them, and this is what makes that true of the build. Returns how many files were compared."""
    records: dict[str, str] = {}
    for name in ("PySide6-Essentials", "shiboken6"):
        try:
            dist = distribution(name)
        except importlib.metadata.PackageNotFoundError as error:
            raise LicenceError(f"{name} is not installed, so the bundle's Qt files cannot be compared with its wheel") from error
        for entry in dist.files or ():
            if entry.hash is not None and entry.hash.mode == "sha256":
                records[str(entry).replace("\\", "/").lower()] = entry.hash.value
    problems = []
    checked = 0
    for rel in _walk(Path(bundle)):
        lowered = rel.lower()
        if not lowered.startswith((BUNDLE_PYSIDE.lower() + "/", BUNDLE_SHIBOKEN.lower() + "/")):
            continue
        checked += 1
        want = records.get(lowered.removeprefix("_internal/"))
        have = base64.urlsafe_b64encode(hashlib.sha256((Path(bundle) / rel).read_bytes()).digest()).rstrip(b"=").decode()
        if want is None:
            problems.append(f"{rel} is in no wheel of PySide6 or shiboken6")
        elif want != have:
            problems.append(f"{rel} is not the file the wheel installed")
    if not checked:
        raise LicenceError(f"There is no file under {BUNDLE_PYSIDE} in the program folder, so nothing can be compared.")
    if problems:
        raise LicenceError("; ".join(problems) + ". The notices say these libraries are unmodified: find out what changed them "
                           "(PyInstaller, a hook, a copy from another folder) or change the notice.")
    return checked


def copy_internal(internal: Path, work: Path) -> Path:
    """A fresh copy of the library folder under ``work``; returns its path."""
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    target = work / "_internal"
    shutil.copytree(internal, target)
    return target


def probe(internal: str) -> None:
    """Runs inside the child process of ``run_probe``: loads the folder's own Qt, draws a widget, prints one JSON line."""
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    sys.path.insert(0, internal)
    for folder in ("PySide6", "shiboken6", ""):
        os.add_dll_directory(os.path.join(internal, folder))
    from PySide6 import QtCore, QtGui, QtWidgets  # noqa: F401

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetModuleHandleW.restype = ctypes.c_void_p
    kernel32.GetModuleFileNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint]
    loaded = {}
    for name in ("Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll"):
        buffer = ctypes.create_unicode_buffer(1024)
        kernel32.GetModuleFileNameW(kernel32.GetModuleHandleW(name), buffer, 1024)
        loaded[name] = buffer.value
    application = QtWidgets.QApplication([])
    label = QtWidgets.QLabel("probe")
    label.resize(120, 40)
    image = label.grab().toImage()
    print(json.dumps({"qt": QtCore.qVersion(), "loaded": loaded, "grab": [image.width(), image.height()],
                      "platform": application.platformName()}))


def run_probe(python: str, internal: Path, work: Path) -> dict:
    """Start the folder's Qt in a child process (no site folder, no user settings, nothing but the system folder on PATH) and
    return what it reports. A start that fails raises."""
    root = os.environ.get("SystemRoot", r"C:\Windows")
    env = {"SystemRoot": root, "PATH": os.path.join(root, "System32"), "TEMP": str(work), "TMP": str(work),
           "QT_QPA_PLATFORM": "offscreen"}
    ran = subprocess.run([python, "-I", "-S", str(Path(__file__).resolve()), "qt-probe", str(Path(internal).resolve())],
                         cwd=work, env=env,
                         capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=180)
    lines = [line for line in ran.stdout.splitlines() if line.startswith("{")]
    if ran.returncode != 0 or not lines:
        reason = (ran.stderr.strip().splitlines() or ["no message"])[-1][:300]
        raise LicenceError(f"the program did not start with the folder's Qt libraries (exit code {ran.returncode}): {reason}")
    return json.loads(lines[-1])


def _loaded_inside(result: dict, work: Path, what: str) -> None:
    for name, path in result["loaded"].items():
        if not path or not Path(path).resolve().is_relative_to(work.resolve()):
            raise LicenceError(f"{what}: {name} was loaded from {path or 'nowhere'}, outside the folder under test, "
                               "so the check proves nothing about the program's own library")


def qt_swap_check(internal: Path, work: Path, python: str = sys.executable, dll: str = "Qt6Core.dll") -> list[str]:
    """On a copy of the library folder: it starts with its own Qt; with one Qt library overwritten by something that is not a
    library it stops; and with the same version's file from the PySide6 wheel in its place it starts again, loading that
    very file. The first two steps show the third is not satisfied by some other copy of the library."""
    work = Path(work).resolve()
    copy = copy_internal(Path(internal), work)  # the bundle's own PySide6 python files come with it (plain files)
    target = copy / "PySide6" / dll
    report = []
    first = run_probe(python, copy, work)
    _loaded_inside(first, work, "with its own libraries")
    report.append(f"starts with its own {dll} (Qt {first['qt']}, a widget drawn)")
    target.write_bytes(b"MU not a library")
    try:
        run_probe(python, copy, work)
    except LicenceError as stopped:
        report.append(f"a {dll} that is not a library stops it ({str(stopped).rpartition(': ')[2][:80]}): stopped")
    else:
        raise LicenceError(f"the program still started with a broken {dll}, so the check does not load that file")
    original = wheel_copy("PySide6-Essentials", f"PySide6/{dll}")
    target.write_bytes(original)
    second = run_probe(python, copy, work)
    _loaded_inside(second, work, f"with the wheel's {dll}")
    if second["qt"] != first["qt"] or Path(second["loaded"][dll]).read_bytes() != original:
        raise LicenceError(f"the wheel's {dll} was not the file the program loaded")
    report.append(f"the wheel's {dll} is loaded ({second['loaded'][dll]}), Qt {second['qt']}")
    return report


# ---- the vendored texts, checked at their addresses --------------------------------------------------------------------------

def check_sources(rows: Sequence[tuple[str, str, str]], opener: Callable[[str], bytes]) -> int:
    """Fetch every address again; each must answer with the bytes whose hash is recorded. Returns how many were read."""
    if not rows:
        raise LicenceError("there is nothing to check: the list of vendored texts is empty")
    problems = []
    for destination, url, digest in rows:
        try:
            data = opener(url)
        except Exception as error:  # noqa: BLE001 - any failure to read is a failure of the check, named by its address
            problems.append(f"{url} did not answer: {error}")
            continue
        if _digest(data) != digest:
            problems.append(f"{url} changed: it no longer holds the text recorded for {destination}.")
    if problems:
        raise LicenceError(" ".join(problems))
    return len(rows)


def check_addresses(urls: Sequence[str], status: Callable[[str], int]) -> int:
    """Each address answers 200 (the source offer in the notices must point somewhere). Returns how many were requested."""
    if not urls:
        raise LicenceError("there is nothing to check: no addresses were given")
    problems = []
    for url in urls:
        try:
            code = status(url)
        except Exception as error:  # noqa: BLE001 - any failure to ask is a failure of the check, named by its address
            problems.append(f"{url} did not answer: {error}")
            continue
        if code != 200:
            problems.append(f"{url} answered {code}, not 200.")
    if problems:
        raise LicenceError(" ".join(problems))
    return len(urls)


def _open_url(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "licence-source-check"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def _head_status(url: str) -> int:
    """The status of a HEAD request (the Qt source archive is hundreds of megabytes: it is asked about, never fetched)."""
    request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "licence-source-check"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.status


# ---- the command ----------------------------------------------------------------------------------------------------------

def _run(args: argparse.Namespace) -> None:
    bundle = Path(args.bundle).resolve() if hasattr(args, "bundle") else None
    if args.command == "collect":
        inno = Path(args.inno) if args.inno else None
        account_for(bundle, COMPONENTS)  # first, so a file nobody owns is named before anything else can stop the run
        check_versions(COMPONENTS, _installed_version)
        check_markers(bundle, COMPONENTS)
        modules = pyz_modules(bundle)
        sources = Sources(HERE.parent, bundle, Path(sys.base_prefix), inno)
        written = collect(bundle, COMPONENTS, modules=modules, installer=inno is not None, stdlib=sys.stdlib_module_names,
                          python_version=".".join(str(part) for part in sys.version_info[:3]), sources=sources)
        verify(bundle, COMPONENTS, installer=inno is not None)
        print(f"{len(written)} licence texts written for {len(account_for(bundle, COMPONENTS))} components, "
              f"{len(modules)} Python modules accounted for; notices in {NOTICES_NAME}")
    elif args.command == "verify":
        verify(bundle, COMPONENTS, installer=args.installer)
        print("every licence text is in place")
    elif args.command == "qt-check":
        libraries = qt_replaceable(bundle, embedded_names(bundle), modules=pyz_modules(bundle))
        print(f"{len(libraries)} Qt and PySide6 libraries are separate files; none is inside an executable, and "
              "PySide6's Python files are plain files too")
        print(f"{qt_matches_wheels(bundle)} files under PySide6 and shiboken6 are byte for byte the wheels' own")
        for line in qt_swap_check(bundle / "_internal", Path(args.work).resolve(), python=sys.executable):
            print(line)
    elif args.command == "qt-probe":
        probe(args.internal)
    elif args.command == "check-sources":
        print(f"{check_sources(VENDORED, _open_url)} vendored texts answer, unchanged")
        qt = next(component for component in COMPONENTS if component.key == "qt-pyside6")
        print(f"{check_addresses(source_addresses(qt.version), _head_status)} Qt and PySide6 source addresses answer 200")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="licences.py", description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    collect_parser = commands.add_parser("collect")
    collect_parser.add_argument("bundle")
    collect_parser.add_argument("--inno", help="the folder of the Inno Setup that compiles the installer")
    verify_parser = commands.add_parser("verify")
    verify_parser.add_argument("bundle")
    verify_parser.add_argument("--installer", action="store_true")
    qt_parser = commands.add_parser("qt-check")
    qt_parser.add_argument("bundle")
    qt_parser.add_argument("--work", required=True)
    probe_parser = commands.add_parser("qt-probe")
    probe_parser.add_argument("internal")
    commands.add_parser("check-sources")
    args = parser.parse_args(argv)
    try:
        _run(args)
    except LicenceError as error:
        print(f"licences: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
