#!/usr/bin/env bash
# Запускает загрузчик из виртуального окружения. Пример: ./download.sh "https://www.1tv.ru/shows/..."
set -euo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"
if [ ! -x "$DIR/.venv/bin/python" ]; then
    echo "Окружение не создано. Сначала запустите $DIR/setup.sh" >&2
    exit 1
fi
exec "$DIR/.venv/bin/python" "$DIR/download.py" "$@"
