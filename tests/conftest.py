"""Общие помощники тестов.

Сценарии против заглушки запускаются в отдельном процессе (tests/harness.py):
так у каждого теста свои патчи yt-dlp и свой Ctrl+C. Кэш и настройки уходят во
временную папку теста — ~/.cache и ~/.config пользователя не трогаются.
Каждый запуск ограничен по времени: по истечении — Ctrl+C, через 5 с — kill.
"""

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parent
sys.path.insert(0, str(TESTS))
sys.path.insert(0, str(TESTS.parent))

LIMIT = 28   # секунд на один запуск: правило «тестовый прогон не дольше 30 с»

# Ужатые пороги: окно медленного потока, прогрев регулятора и т. п.
FAST = {'SLOW_WINDOW': '5'}


def pytest_addoption(parser):
    parser.addoption('--real', action='store_true', help='тесты против настоящего 1tv.ru')


def pytest_configure(config):
    config.addinivalue_line('markers', 'real: тест против настоящего 1tv.ru')


def pytest_collection_modifyitems(config, items):
    if config.getoption('--real') or os.environ.get('ONETV_REAL') == '1':
        return
    skip = pytest.mark.skip(reason='тест против настоящего 1tv.ru: --real или ONETV_REAL=1')
    for item in items:
        if 'real' in item.keywords:
            item.add_marker(skip)


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class Run:
    def __init__(self, rc, output, result, elapsed):
        self.rc = rc                 # код возврата процесса
        self.output = output         # весь вывод (\r → \n)
        self.result = result         # словарь из строки HARNESS (или {})
        self.elapsed = elapsed

    def __repr__(self):
        return f'<Run rc={self.rc} result={self.result}>\n{self.output[-3000:]}'


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    env = dict(os.environ)
    env.update({
        'XDG_CACHE_HOME': str(tmp_path / 'cache'),
        'XDG_CONFIG_HOME': str(tmp_path / 'config'),
        'LOCALAPPDATA': str(tmp_path / 'cache'),
        'APPDATA': str(tmp_path / 'config'),
        'OUTDIR': str(tmp_path / 'out'),
        'PYTHONUNBUFFERED': '1',
    })
    for key in ('XDG_CACHE_HOME', 'XDG_CONFIG_HOME', 'LOCALAPPDATA', 'APPDATA'):
        monkeypatch.setenv(key, env[key])

    class Sandbox:
        path = tmp_path
        out = tmp_path / 'out'
        cache = tmp_path / 'cache' / 'onetv-dl'

        def run(self, mode, scenario, *args, env_extra=None, interrupt_after=None, limit=LIMIT):
            e = {**env, **FAST, **(env_extra or {})}
            cmd = [sys.executable, str(TESTS / 'harness.py'), mode, scenario, *args]
            t0 = time.monotonic()
            proc = subprocess.Popen(cmd, env=e, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            wait = interrupt_after if interrupt_after is not None else limit
            try:
                out, _ = proc.communicate(timeout=wait)
            except subprocess.TimeoutExpired:
                proc.send_signal(signal.SIGINT)
                try:
                    out, _ = proc.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    out, _ = proc.communicate()
                    out += b'\n!!! KILLED: did not stop 5 s after Ctrl+C'
                if interrupt_after is None:
                    out += b'\n!!! TIMEOUT'
            text = out.decode('utf-8', 'replace').replace('\r', '\n')
            result = {}
            for line in text.splitlines():
                if line.startswith('HARNESS '):
                    result = json.loads(line[len('HARNESS '):])
            return Run(proc.returncode, text, result, time.monotonic() - t0)

    return Sandbox()


def has_display():
    if sys.platform in ('win32', 'darwin'):
        return True
    return bool(os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY'))
