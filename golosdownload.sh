#!/usr/bin/env bash
# Запускает окно программы из виртуального окружения.
DIR="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
if [ ! -x "$DIR/.venv/bin/python" ]; then
    echo "Окружение не создано. Сначала запустите $DIR/setup.sh" >&2
    exit 1
fi
exec "$DIR/.venv/bin/python" "$DIR/golosdownload.pyw" "$@"
