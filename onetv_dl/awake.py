"""Не даёт компьютеру заснуть, пока идёт загрузка.

Экран при этом может погаснуть и заблокироваться — загрузке это не мешает.

* Windows: SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED) — действует,
  пока жив вызвавший поток или пока флаг не снят.
* Linux: блокировка systemd-logind («systemd-inhibit … sleep infinity»); её
  учитывают KDE, GNOME и прочие окружения. Без systemd — ничего не делаем.
* macOS: caffeinate -i.
"""

import contextlib
import os
import shutil
import subprocess
import sys

WHY = 'Идёт загрузка видео'

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


@contextlib.contextmanager
def keep_awake(app='GolosDownload'):
    stop = _start(app)
    try:
        yield
    finally:
        with contextlib.suppress(Exception):
            stop()


def _start(app):
    with contextlib.suppress(Exception):
        if sys.platform == 'win32':
            import ctypes
            set_state = ctypes.windll.kernel32.SetThreadExecutionState
            if set_state(_ES_CONTINUOUS | _ES_SYSTEM_REQUIRED):
                return lambda: set_state(_ES_CONTINUOUS)
        elif sys.platform == 'darwin':
            if shutil.which('caffeinate'):
                return _process(['caffeinate', '-i', '-w', str(os.getpid())])
        elif shutil.which('systemd-inhibit'):
            return _process(['systemd-inhibit', '--what=sleep:idle', f'--who={app}',
                             f'--why={WHY}', '--mode=block', 'sleep', 'infinity'])
    return lambda: None


def _process(cmd):
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)

    def stop():
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
    return stop
