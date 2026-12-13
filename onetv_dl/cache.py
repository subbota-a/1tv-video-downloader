"""Папка временных файлов загрузки.

Фрагменты, .part, .ytdl и перепаковка живут не в папке назначения, а в
постоянном кэше на диске компьютера:

    Linux:   ~/.cache/onetv-dl/<ключ>/        ($XDG_CACHE_HOME, если задан)
    Windows: %LOCALAPPDATA%\\onetv-dl\\<ключ>\\
    macOS:   ~/Library/Caches/onetv-dl/<ключ>/

Ключ — первые 16 символов SHA-256 от «нормализованная ссылка + качество», так
что повторный запуск с той же ссылкой находит свои файлы без запросов к сайту.
В папке лежит info.json: какое видео и в каком фактическом качестве там
качается. Если при повторном запуске они не совпали (например, при «best» сайт
стал отдавать другое качество), папка очищается.
"""

import contextlib
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

APP = 'onetv-dl'
INFO = 'info.json'
ABANDONED_AFTER_DAYS = 14


def base_dir():
    if sys.platform == 'win32':
        root = os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local'
    elif sys.platform == 'darwin':
        root = Path.home() / 'Library' / 'Caches'
    else:
        root = os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache'
    return Path(root) / APP


def normalize_url(url):
    """Одна и та же страница → одна строка: без схемы, www., ?query, #якоря и / в конце."""
    parts = urlsplit(url.strip())
    host = parts.netloc
    if host.startswith('www.'):
        host = host[4:]
    return (host + parts.path).rstrip('/')


def key(url, quality):
    return hashlib.sha256(f'{normalize_url(url)}|{quality}'.encode()).hexdigest()[:16]


def job_dir(url, quality):
    return base_dir() / key(url, quality)


def read_info(directory):
    try:
        with open(directory / INFO, encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def prepare(directory, url, video_id, quality_label, title):
    """Создаёт папку; если в ней лежит другое видео или качество — очищает.
    Возвращает текст предупреждения или None."""
    note = None
    old = read_info(directory)
    if old and (str(old.get('id')) != str(video_id) or old.get('quality') != quality_label):
        note = (f'Во временной папке лежала загрузка другого видео или качества '
                f'({old.get("quality")}), начинаю заново.')
        shutil.rmtree(directory, ignore_errors=True)
    directory.mkdir(parents=True, exist_ok=True)
    info = {'url': url, 'id': video_id, 'quality': quality_label, 'title': title,
            'started': old.get('started') if not note and old else time.strftime('%Y-%m-%d %H:%M')}
    with open(directory / INFO, 'w', encoding='utf-8') as f:
        json.dump(info, f, ensure_ascii=False, indent=1)
    return note


def size_of(directory):
    total = 0
    for p in Path(directory).rglob('*'):
        with contextlib.suppress(OSError):
            if p.is_file():
                total += p.stat().st_size
    return total


def last_change(directory):
    newest = 0.0
    for p in [Path(directory), *Path(directory).rglob('*')]:
        with contextlib.suppress(OSError):
            newest = max(newest, p.stat().st_mtime)
    return newest


def jobs():
    """Все папки загрузок в кэше: (путь, info, размер, дней без изменений)."""
    root = base_dir()
    if not root.is_dir():
        return []
    result = []
    now = time.time()
    for d in sorted(root.iterdir()):
        if d.is_dir():
            result.append((d, read_info(d), size_of(d), (now - last_change(d)) / 86400))
    return result


def describe(info, directory):
    title = info.get('title') or info.get('url') or directory.name
    quality = info.get('quality')
    return f'«{title}»' + (f' ({quality})' if quality else '')


def remove(directory):
    shutil.rmtree(directory, ignore_errors=True)
    return not Path(directory).exists()
