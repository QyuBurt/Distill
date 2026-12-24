"""Use PyInstaller's Qt discovery, scoped to Distill's QML imports and dependencies.

Filtering before binary dependency analysis avoids dragging in WebEngine and
the 3D and Charts libraries through unrelated QML plugins.
"""
from pathlib import PurePath

from PyInstaller.utils.hooks.qt import add_qt6_dependencies, pyside6_library_info

hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
qml_binaries, qml_data = pyside6_library_info.collect_qtqml_files()
modules = {"QtQml", "QtQml/Models", "QtQml/WorkerScript", "QtQuick", "QtMultimedia"}


def needed(pair):
    destination = PurePath(pair[1]).as_posix()
    return destination.split("/qml/")[-1] in modules


binaries += list(filter(needed, qml_binaries))
datas += list(filter(needed, qml_data))
