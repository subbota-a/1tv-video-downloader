"""python -m onetv_dl — окно; python -m onetv_dl ССЫЛКА [параметры] — командная строка."""
import sys

if len(sys.argv) > 1:
    from .cli import main
else:
    from .gui import main

sys.exit(main())
