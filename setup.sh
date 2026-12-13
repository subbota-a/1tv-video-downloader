#!/usr/bin/env bash
# Создаёт виртуальное окружение .venv и ставит зависимости из requirements.txt.
# Повторный запуск обновляет зависимости.
set -euo pipefail
cd "$(dirname "$0")"

PYTHON="${PYTHON:-}"
if [ -z "$PYTHON" ]; then
    for candidate in python3 python; do
        if command -v "$candidate" >/dev/null 2>&1; then PYTHON="$candidate"; break; fi
    done
fi
if [ -z "$PYTHON" ]; then
    echo "Не найден Python 3. Установите Python 3.10 или новее." >&2
    exit 1
fi
if ! "$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
    echo "Нужен Python 3.10 или новее, найден: $("$PYTHON" --version 2>&1)" >&2
    exit 1
fi

if [ ! -x .venv/bin/python ]; then
    echo "Создаю виртуальное окружение .venv ..."
    "$PYTHON" -m venv .venv
fi
echo "Устанавливаю зависимости ..."
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install --upgrade -r requirements.txt
if ! .venv/bin/python -c 'import tkinter' 2>/dev/null; then
    echo
    echo "Внимание: в этом Python нет tkinter — окно программы не запустится"
    echo "(командная строка работает). Установите пакет и запустите setup.sh ещё раз:"
    echo "  Fedora:         sudo dnf install python3-tkinter"
    echo "  Debian/Ubuntu:  sudo apt install python3-tk"
fi
echo
echo "Готово. Окно программы: ./golosdownload.sh"
echo "Командная строка:       ./download.sh \"ссылка на выпуск\""
