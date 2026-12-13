"""Запуск настоящего onetv_dl против заглушки в отдельном процессе.

    python tests/harness.py cli СЦЕНАРИЙ [параметры командной строки]
    python tests/harness.py gui СЦЕНАРИЙ full|stop

Окружение (все необязательные):
    OUTDIR       папка назначения (иначе временная)
    STUB_PORT    порт заглушки (для докачки — тот же URL в двух запусках)
    SLOW_WINDOW, HEAD_MIN_SECONDS, WATCH_AFTER, WATCH_MIN_REF, LOOKAHEAD_PER_THREAD,
    WARMUP       ужатые пороги регулятора, чтобы тест укладывался в секунды
    FORCE_COPY=1 считать папку назначения другим диском (стадия копирования)
    SUBS=1       сайт отдаёт субтитры, качаем их

В конце печатает строку «HARNESS {json}»: код возврата, файлы, совпадение видео.
"""

import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import scenarios  # noqa: E402
from stub import Stub, expected_video  # noqa: E402

from onetv_dl import adaptive, cli  # noqa: E402
from onetv_dl.extractor import FirstTVPageIE  # noqa: E402

mode, name, *rest = sys.argv[1:]
stub = Stub(int(os.environ.get('STUB_PORT', 0)))
getattr(scenarios, name)(stub)
if os.environ.get('SUBS') == '1':
    stub.subs = True


class StubPageIE(FirstTVPageIE):   # имя класса важно: из него yt-dlp делает ключ экстрактора
    _VALID_URL = r'http://127\.0\.0\.1:\d+/(?P<path>[^?#]+)'

    def _download_json(self, url, *a, **kw):
        return super()._download_json(url.replace('https://www.1tv.ru', stub.base), *a, **kw)


cli.FirstTVPageIE = StubPageIE
_build = cli.build_params
# Сегменты заглушки — не настоящее видео, перепаковка ffmpeg их не примет.
cli.build_params = lambda *a, **kw: {**_build(*a, **kw), 'fixup': 'never'}
if os.environ.get('FORCE_COPY') == '1':
    cli._same_disk = lambda a, b: False

for key in ('SLOW_WINDOW', 'HEAD_MIN_SECONDS', 'WATCH_AFTER', 'WATCH_MIN_REF', 'LOOKAHEAD_PER_THREAD'):
    if os.environ.get(key):
        setattr(adaptive, key, float(os.environ[key]))
_init = adaptive.AdaptiveConcurrency.__init__


def _init_fast(self, *a, **kw):
    if os.environ.get('SLOW_WINDOW'):
        kw['slow_window'] = float(os.environ['SLOW_WINDOW'])
    if os.environ.get('WARMUP'):
        kw['warmup'] = float(os.environ['WARMUP'])
    _init(self, *a, **kw)


adaptive.AdaptiveConcurrency.__init__ = _init_fast

outdir = Path(os.environ.get('OUTDIR') or tempfile.mkdtemp(prefix='out-'))
outdir.mkdir(parents=True, exist_ok=True)
t0 = time.monotonic()
result = {}

if mode == 'cli':
    argv = [stub.url, '-o', str(outdir), *rest]
    if os.environ.get('SUBS') != '1':
        argv.append('--no-subs')
    try:
        result['rc'] = cli.main(argv)
    except SystemExit as e:
        result['rc'] = e.code
    except BaseException as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        result['rc'] = f'uncaught {type(e).__name__}'
else:
    import tkinter as tk

    from onetv_dl import gui
    gui.URL_RE = re.compile(r'^\s*http://127\.0\.0\.1:\d+/\S+\s*$')
    action = rest[0]
    root = tk.Tk()
    app = gui.App(root)
    app.folder.set(str(outdir))
    app.url.set(stub.url)
    seen = {'preview': None, 'stages': set()}

    def step():
        el = time.monotonic() - t0
        st = app.stage_label.cget('text')
        if st:
            seen['stages'].add(st)
        if app.preview and not seen['preview']:
            seen['preview'] = app.preview_label.cget('text')
        if not app.worker and seen['preview']:
            app.start()
        elif app.worker and action == 'stop' and el > 4 and not app.cancel.is_set():
            app.stop()
        elif app.worker and not app.worker.is_alive() and st in ('Готово', 'Не удалось скачать', 'Остановлено'):
            result.update(rc=0, state=st, detail=app.detail_label.cget('text'), preview=seen['preview'],
                          stages=sorted(seen['stages']), result=str(app.result) if app.result else None)
            root.destroy()
            return
        if el > 25:
            result.update(rc='timeout', state=st)
            root.destroy()
            return
        root.after(100, step)

    root.after(100, step)
    root.mainloop()

files = {p.name: p.stat().st_size for p in sorted(outdir.iterdir())} if outdir.exists() else {}
videos = [p for p in outdir.glob('*.mp4')]
result.update(
    time=round(time.monotonic() - t0, 1),
    files=files,
    integrity=all(p.read_bytes() == expected_video() for p in videos) if videos else None,
    seg_requests=stub.seg_requests(),
    seg5_requests=stub.counts.get('/seg/5.ts', 0),
    outdir=str(outdir),
)
print('HARNESS ' + json.dumps(result, ensure_ascii=False), flush=True)
