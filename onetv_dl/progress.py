"""Вывод прогресса по стадиям: загрузка, склейка, перепаковка, копирование.

Строка состояния перерисовывается раз в секунду. Скорость и «осталось»
считаются по скользящему окну 30 секунд: мгновенная скорость прыгает от
фрагмента к фрагменту, а средняя за весь прогон слишком долго не замечает
перемен. Когда стадия сменяется, её последняя строка остаётся на экране.
"""

import collections
import contextlib
import os
import shutil
import sys
import threading
import time

RATE_WINDOW = 30.0
PIPE_EVERY = 30.0     # если вывод не в терминал — строка раз в столько секунд


def gb(n):
    """Размер: «6,2 ГБ», а меньше гигабайта — «350 МБ»."""
    if n < 2**30:
        return f'{n / 2**20:.0f} МБ'
    return f'{n / 2**30:.1f}'.replace('.', ',') + ' ГБ'


def speed(n):
    if n < 2**20:
        return f'{n / 1024:.0f} КБ/с'
    return f'{n / 2**20:.1f}'.replace('.', ',') + ' МБ/с'


def duration(seconds):
    seconds = int(max(0, seconds))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f'{h}:{m:02d}:{s:02d}' if h else f'{m}:{s:02d}'


class Rate:
    """Скорость роста счётчика за последние RATE_WINDOW секунд."""

    def __init__(self, window=RATE_WINDOW):
        self.window = window
        self.samples = collections.deque()

    def add(self, value, now=None):
        now = time.monotonic() if now is None else now
        self.samples.append((now, value))
        while len(self.samples) > 2 and now - self.samples[1][0] >= self.window:
            self.samples.popleft()

    def get(self):
        if len(self.samples) < 2:
            return None
        (t0, v0), (t1, v1) = self.samples[0], self.samples[-1]
        if t1 - t0 < 2:
            return None
        return max(0.0, (v1 - v0) / (t1 - t0))


def eta(remaining, rate):
    if remaining is None or not rate:
        return '—'
    return '~' + duration(remaining / rate)


class Reporter:
    """Рисует строку состояния текущей стадии и печатает сообщения над ней."""

    def __init__(self, stream=None):
        self.stream = stream or sys.stdout
        self.tty = self.stream.isatty()
        self.lock = threading.RLock()
        self.controller = None     # регулятор (счётчики фрагментов)
        self.http = None           # последний статус yt-dlp, если видео не фрагментами
        self.stage = None          # явная стадия: ('remux', src, tmp) / ('copy', ...)
        self.last_failure = None   # текст последней ошибки попытки
        self._shown = ''           # что сейчас нарисовано в строке состояния
        self._key = None           # стадия, к которой относится нарисованная строка
        self._rate = Rate()
        self._render = None
        self._last_pipe = 0.0
        self._printed = ''         # последняя строка состояния, напечатанная без терминала
        self._thread = None
        self._running = False

    # --- сообщения ----------------------------------------------------------------

    def message(self, text):
        with self.lock:
            self._clear()
            print(text, file=self.stream, flush=True)
            if self.tty:
                self._draw(self._shown)

    def _clear(self):
        if self.tty and self._shown:
            self.stream.write('\r' + ' ' * len(self._shown) + '\r')

    def _draw(self, line, force=False):
        if not line:
            return
        if self.tty:
            width = shutil.get_terminal_size((120, 20)).columns - 1
            line = line[:width]
            pad = max(0, len(self._shown) - len(line))
            self.stream.write('\r' + line + ' ' * pad + ('\b' * pad))
            self.stream.flush()
            self._shown = line
        else:
            now = time.monotonic()
            if force or now - self._last_pipe >= PIPE_EVERY:
                self._last_pipe = now
                self._printed = line
                print(line, file=self.stream, flush=True)
            self._shown = line

    def finish_line(self):
        """Оставляет текущую строку состояния на экране и переходит на новую."""
        with self.lock:
            if self._shown:
                if self.tty:
                    self.stream.write('\n')
                elif self._shown != self._printed:
                    print(self._shown, file=self.stream)
                self.stream.flush()
            self._shown = ''
            self._key = None

    # --- цикл ---------------------------------------------------------------------

    def start(self, controller):
        self.controller = controller
        self.http = None
        self.stage = None
        self._running = True
        self._thread = threading.Thread(target=self._loop, name='progress', daemon=True)
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=2)
        self.tick()
        self.finish_line()

    def _loop(self):
        while self._running:
            with contextlib.suppress(Exception):   # вывод не должен ронять загрузку
                self.tick()
            time.sleep(1)

    def tick(self):
        with self.lock:
            key, value, render = self._current()
            if key != self._key:
                if self._key is not None:
                    # Последняя строка стадии — с итоговыми цифрами.
                    with contextlib.suppress(Exception):
                        self.show_status(self._key, *self._render(self._rate.get()))
                    self.finish_line()
                self._key = key
                self._rate = Rate()
            if key is None:
                return
            self._render = render
            self._rate.add(value)
            self.show_status(key, *render(self._rate.get()))

    def show_status(self, stage, line, fraction):
        """Текущее состояние стадии: строка и доля готовности (0..1 или None).
        Окно переопределяет этот метод, консоль рисует строку."""
        self._draw(line)

    def _current(self):
        """(стадия, значение счётчика для скорости, функция отрисовки)."""
        stage = self.stage
        if stage and stage[0] == 'remux':
            return self._remux(*stage[1:])
        if stage and stage[0] == 'copy':
            return self._copy(*stage[1:])
        c = self.controller
        stats = c.stats if c is not None else None
        if stats and stats.total:
            if stats.done_count < stats.total:
                return self._download(c, stats)
            if stats.merged < stats.total:
                return self._merge(stats)
            return None, 0, None
        if self.http:
            return self._http(self.http)
        return None, 0, None

    def _download(self, c, stats):
        def render(rate):
            avg = stats.avg_size()
            total = f'~{gb(avg * stats.total)}' if avg else '?'
            got = gb(avg * stats.done_count) if avg else '?'
            left = (stats.total - stats.done_count) * avg if avg else None
            return (f'[загрузка] скачано {stats.done_count}/{stats.total} фрагм. ({got} из {total})'
                    f' | склеено {stats.merged} | {speed(rate) if rate is not None else "— МБ/с"}'
                    f' | осталось {eta(left, rate)} | потоков: {c.limit}',
                    stats.done_count / stats.total)
        return 'download', stats.net_bytes, render

    def _merge(self, stats):
        def render(rate):
            avg = stats.avg_size()
            total = avg * stats.total if avg else None
            left = max(0, total - stats.merged_bytes) if total else None
            return (f'[склейка] склеено {stats.merged}/{stats.total} фрагм.'
                    f' ({gb(stats.merged_bytes)} из {gb(total) if total else "?"})'
                    f' | {speed(rate) if rate is not None else "— МБ/с"} | осталось {eta(left, rate)}',
                    stats.merged / stats.total)
        return 'merge', stats.merged_bytes, render

    def _remux(self, src, tmp):
        total = _size(src)
        done = total or 0 if tmp is None else _size(tmp) or 0   # tmp=None — перепаковка закончена

        def render(rate):
            left = max(0, total - done) if total else None
            return (f'[перепаковка] {gb(done)} из {gb(total) if total else "?"}'
                    f' | {speed(rate) if rate is not None else "— МБ/с"} | осталось {eta(left, rate)}',
                    min(1.0, done / total) if total else None)
        return 'remux', done, render

    def _copy(self, progress):
        done, total = progress['done'], progress['total']

        def render(rate):
            return (f'[копирование] {gb(done)} из {gb(total)}'
                    f' | {speed(rate) if rate is not None else "— МБ/с"}'
                    f' | осталось {eta(total - done, rate)}',
                    done / total if total else None)
        return 'copy', done, render

    def _http(self, status):
        done = status.get('downloaded_bytes') or 0
        total = status.get('total_bytes') or status.get('total_bytes_estimate')

        def render(rate):
            left = max(0, total - done) if total else None
            return (f'[загрузка] {gb(done)} из {gb(total) if total else "?"}'
                    f' | {speed(rate) if rate is not None else "— МБ/с"} | осталось {eta(left, rate)}',
                    min(1.0, done / total) if total else None)
        return 'http', done, render


def _size(path):
    try:
        return os.path.getsize(path)
    except (OSError, TypeError):
        return None


class YdlLogger:
    """Сообщения yt-dlp: показываем только важное, остальное — с --verbose."""

    NOISE = ('has already been downloaded', 'ffprobe not found', 'Unable to extract metadata')

    def __init__(self, reporter, verbose=False):
        self.reporter = reporter
        self.verbose = verbose

    def debug(self, msg):
        if self.verbose:
            if not msg.startswith('[debug] '):
                self.reporter.message(msg)
            return
        low = msg.lower()
        if ('error' in low or 'retry' in low) and not any(n in msg for n in self.NOISE):
            self.reporter.message(msg)

    info = debug

    def warning(self, msg):
        if self.verbose or not any(n in msg for n in self.NOISE):
            self.reporter.message(f'Внимание: {msg}')

    def error(self, msg):
        # Ошибки мы перехватываем и объясняем сами (cli.describe_error).
        if self.verbose:
            self.reporter.message(msg)
