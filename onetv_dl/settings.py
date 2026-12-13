"""Настройки окна: где они лежат на каждой ОС и папка «Видео» по умолчанию.

    Windows: %APPDATA%\\GolosDownload\\settings.json
    Linux:   ~/.config/golosdownload/settings.json   ($XDG_CONFIG_HOME, если задан)
    macOS:   ~/Library/Application Support/GolosDownload/settings.json
"""

import contextlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

DEFAULTS = {
    'output_dir': None,        # None — системная папка «Видео»
    'quality': 'best',
    'threads': 'auto',
    'subtitles': True,
    'open_folder': False,
    'advanced_open': False,
    'geometry': None,
}


def config_dir():
    if sys.platform == 'win32':
        root = os.environ.get('APPDATA') or Path.home() / 'AppData' / 'Roaming'
        return Path(root) / 'GolosDownload'
    if sys.platform == 'darwin':
        return Path.home() / 'Library' / 'Application Support' / 'GolosDownload'
    return Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'golosdownload'


def settings_file():
    return config_dir() / 'settings.json'


def load():
    data = dict(DEFAULTS)
    with contextlib.suppress(OSError, ValueError):
        with open(settings_file(), encoding='utf-8') as f:
            saved = json.load(f)
        if isinstance(saved, dict):
            data.update({k: v for k, v in saved.items() if k in DEFAULTS})
    return data


def save(data):
    path = settings_file()
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.tmp')
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump({k: data.get(k) for k in DEFAULTS}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)


def videos_dir():
    """Системная папка «Видео» (учитывает перенос в OneDrive или на другой диск)."""
    with contextlib.suppress(Exception):
        if sys.platform == 'win32':
            path = _windows_known_folder('{18989B1D-99B5-455B-841C-AB7C74E4DDFC}')  # FOLDERID_Videos
            if path:
                return Path(path)
        elif sys.platform != 'darwin' and shutil.which('xdg-user-dir'):
            out = subprocess.run(['xdg-user-dir', 'VIDEOS'], capture_output=True, text=True,
                                 timeout=5).stdout.strip()
            if out and Path(out).is_dir() and Path(out) != Path.home():
                return Path(out)
    for name in ('Videos', 'Movies', 'Видео'):
        candidate = Path.home() / name
        if candidate.is_dir():
            return candidate
    return Path.home()


def _windows_known_folder(guid):
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [('Data1', wintypes.DWORD), ('Data2', wintypes.WORD),
                    ('Data3', wintypes.WORD), ('Data4', ctypes.c_ubyte * 8)]

    import uuid
    u = uuid.UUID(guid)
    g = GUID(u.time_low, u.time_mid, u.time_hi_version,
             (ctypes.c_ubyte * 8)(*u.bytes[8:]))
    out = ctypes.c_wchar_p()
    if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(g), 0, None, ctypes.byref(out)) != 0:
        return None
    try:
        return out.value
    finally:
        ctypes.windll.ole32.CoTaskMemFree(out)


def open_folder(path):
    """Открывает папку в файловом менеджере."""
    path = str(path)
    with contextlib.suppress(Exception):
        if sys.platform == 'win32':
            os.startfile(path)  # noqa: S606
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', path])
        else:
            subprocess.Popen(['xdg-open', path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
