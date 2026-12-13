#!/usr/bin/env python3
"""Собирает папку для установки: только то, что нужно для работы программы.

    python3 make_distr.py            → ./distr
    python3 make_distr.py ПАПКА      → в указанную папку

Без git, виртуального окружения и прочего. Папку потом можно скопировать на
машину с Windows или Linux (например, в «C:\\Program Files\\GolosDownload» или
/opt/GolosDownload) и там один раз запустить setup.bat / setup.sh.
"""

import datetime
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
MARKER = '.golosdownload-distr'   # чтобы случайно не стереть чужую папку при пересборке

FILES = [
    'golosdownload.pyw',      # окно
    'GolosDownload.bat',      # запуск окна на Windows
    'golosdownload.sh',       # запуск окна на Linux
    'golosdownload.desktop',  # заготовка ярлыка для Linux
    'setup.bat', 'setup.sh', 'requirements.txt',
    'download.py', 'download.bat', 'download.sh',   # командная строка
    'README.md',
]


def version():
    try:
        out = subprocess.run(['git', 'describe', '--always', '--dirty'], cwd=ROOT,
                             capture_output=True, text=True, timeout=10)
        rev = out.stdout.strip() if out.returncode == 0 else ''
    except OSError:
        rev = ''
    return f'{rev or "без git"}  собрано {datetime.datetime.now():%Y-%m-%d %H:%M}\n'


def main(argv):
    target = Path(argv[0]).expanduser().resolve() if argv else ROOT / 'distr'
    if target == ROOT or target in ROOT.parents:
        sys.exit(f'Неподходящая папка: {target}')
    if target.exists() and any(target.iterdir()):
        if not (target / MARKER).exists():
            sys.exit(f'Папка {target} не пуста и не похожа на прошлую сборку — не трогаю её.')
        shutil.rmtree(target)
    target.mkdir(parents=True, exist_ok=True)

    for name in FILES:
        shutil.copy2(ROOT / name, target / name)
    shutil.copytree(ROOT / 'onetv_dl', target / 'onetv_dl',
                    ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))

    sys.path.insert(0, str(ROOT))
    from onetv_dl import icon
    (target / 'golosdownload.png').write_bytes(icon.png_bytes(256))
    (target / 'golosdownload.ico').write_bytes(icon.ico_bytes())
    (target / 'VERSION').write_text(version(), encoding='utf-8')
    (target / MARKER).write_text('Папка собрана make_distr.py; при пересборке она стирается.\n',
                                 encoding='utf-8')

    print(f'Готово: {target}')
    for p in sorted(target.rglob('*')):
        if p.is_file():
            print('  ', p.relative_to(target))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
