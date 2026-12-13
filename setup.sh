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
echo
echo "Готово. Запуск: ./download.sh \"ссылка на выпуск\""
