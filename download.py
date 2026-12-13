"""Точка входа: python download.py URL [URL ...]  (подробнее: --help)."""
import sys

from onetv_dl.cli import main

if __name__ == '__main__':
    sys.exit(main())
