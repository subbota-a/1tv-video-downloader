"""Динамический подбор числа параллельных потоков и сторожа для фрагментной
загрузки yt-dlp.

Подбор числа потоков
--------------------
yt-dlp задаёт размер пула потоков один раз при старте загрузки. Поэтому пул
создаётся с запасом (максимум потоков), а каждую загрузку фрагмента мы
пропускаем через «шлюз» с изменяемым лимитом. Лимит подбирает регулятор,
который периодически меряет суммарную скорость (байты, реально пришедшие из
сети):

1. Разгон: лимит удваивается, пока это даёт прирост скорости больше 10 %.
   Как только прироста нет, возвращаемся к лучшему значению.
2. Удержание: держим лимит и копим среднюю скорость.
3. Проба: время от времени пробуем лимит на ~25 % больше или меньше.
   Стало быстрее — остаёмся, медленнее — откатываемся и в следующий раз
   пробуем в другую сторону. При равной скорости предпочитаем меньше потоков.

Ошибки и повторы (429/5xx, обрывы, таймауты): одна-две за замер — лимит
уменьшается на один поток, три и больше — вдвое. Резкое падение скорости само
по себе лимит не меняет: обычно это не число потоков, а сервер или сеть
(см. сторож общей скорости).

Забег вперёд
------------
Фрагменты склеиваются строго по порядку. Чтобы при одном застрявшем фрагменте
остальные потоки не скачали вперёд всё видео кусками, поток не берёт фрагмент,
который дальше склеенного больше чем на 3 фрагмента на поток.

Сторожа
-------
* Медленный поток: скорость каждого потока меряется окнами по 15 секунд; поток
  медленнее 512 Б/с обрывается, и фрагмент качается заново новым соединением.
  Полностью молчащее соединение отваливается по таймауту сокета.
* Голова очереди: фрагмент, которого ждёт склейка, качается заметно дольше
  обычного (больше минуты и в 4 раза дольше типичного фрагмента) — его
  соединение обрывается и он качается заново.
* Общая скорость: если она больше минуты держится ниже 30 % от обычной для
  этой загрузки, попытка перезапускается со свежими ссылками (балансировщик
  1tv часто выдаёт другой сервер). Скачанное сохраняется. Не больше 3 раз.
Если один фрагмент оборвали 5 раз подряд, загрузка завершается ошибкой, и
внешний повтор перезапускает её с новыми ссылками.

Чтобы видеть скорость потока всегда, чтение ответа в потоках фрагментов
переключено на read1 («отдай то, что уже пришло»): иначе yt-dlp читает блоками
до 4 МБ, и на «струйке» одно чтение ждёт заполнения блока часами, ничего не
сообщая.

Недокачанный фрагмент всегда качается с нуля: узлы CDN 1tv по-разному (а часто
никак) поддерживают запросы с Range (одни отвечают 400, другие 416), а фрагмент
весит всего ~10 МБ. Докачка всего видео от этого не страдает: склеенная часть
(.part) и готовые фрагменты остаются на диске.
"""

import collections
import contextlib
import os
import re
import statistics
import threading
import time

_RAMP_GAIN = 1.10     # прирост, при котором разгон продолжается
_PROBE_GAIN = 1.05    # прирост, при котором проба принимается
_PROBE_LOSS = 0.97    # ниже этого проба считается неудачной
_COLLAPSE = 0.55      # такое падение скорости в удержании считаем внешним
_PROBE_EVERY = 3      # периодов удержания между пробами
_ERROR_COOLDOWN = 3   # периодов без проб после ошибки
_MANY_ERRORS = 3      # столько ошибок за замер — лимит вдвое
_MIN_DECISION_SPEED = 64 * 1024  # байт/с: ниже замер недостоверен, решений не принимаем

MIN_THREAD_SPEED = 512   # байт/с: поток медленнее этого считается зависшим
SLOW_WINDOW = 15.0       # секунд: окно замера скорости одного потока
SLOW_RETRIES = 5         # сколько раз подряд фрагмент можно оборвать

LOOKAHEAD_PER_THREAD = 3   # на сколько фрагментов на поток можно уйти вперёд склейки
LOOKAHEAD_MIN = 4
HEAD_MIN_SECONDS = 60.0    # голову очереди не трогаем раньше
HEAD_FACTOR = 4.0          # ...и пока она не качается в столько раз дольше типичного
WATCH_RATIO = 0.30         # общая скорость ниже этой доли от обычной — плохо
WATCH_AFTER = 60.0         # секунд плохой скорости до перезапуска
WATCH_MIN_REF = 1024 * 1024  # обычная скорость ниже 1 МБ/с — сторож не работает
WATCH_RESTARTS = 3         # перезапусков из-за скорости на одно видео


def mb(n):
    """Байты/с → «11,8 МБ/с», меньше мегабайта — «350 КБ/с»."""
    if n < 2**20:
        return f'{n / 1024:.0f} КБ/с'
    return f'{n / 2**20:.1f}'.replace('.', ',') + ' МБ/с'


class Stopped(Exception):
    """Загрузка остановлена: оставшиеся фрагменты не скачиваются."""


class SlowFragment(Exception):
    """Соединение фрагмента надо оборвать и начать заново."""


class Stats:
    """Счётчики текущей попытки: их пишут патчи yt-dlp, читает вывод прогресса."""

    def __init__(self):
        self.lock = threading.Lock()
        self.total = 0           # фрагментов в видео
        self.merged = 0          # склеено (номер последнего склеенного)
        self.merged_bytes = 0    # размер склеенной части
        self.done_base = 0       # склеено на момент старта попытки
        self.done = set()        # скачанные в этой попытке (включая найденные на диске)
        self._sizes = [0, 0]     # сумма и число размеров скачанных фрагментов
        self.durations = collections.deque(maxlen=20)  # сколько качаются фрагменты, с
        self.net_bytes = 0       # пришло из сети в этой попытке

    def begin(self, total, merged, merged_bytes):
        with self.lock:
            self.total = total or 0
            self.merged = self.done_base = merged or 0
            self.merged_bytes = merged_bytes or 0

    @property
    def done_count(self):
        return min(self.total, self.done_base + len(self.done)) if self.total else len(self.done)

    def avg_size(self):
        total, n = self._sizes
        if n:
            return total / n
        if self.merged:
            return self.merged_bytes / self.merged
        return None

    def typical_duration(self):
        if len(self.durations) < 3:
            return None
        return statistics.median(self.durations)

    def add_done(self, index, size):
        with self.lock:
            if index is not None and index not in self.done:
                self.done.add(index)
                if size:
                    self._sizes[0] += size
                    self._sizes[1] += 1

    def add_merged(self, index, nbytes):
        with self.lock:
            if index is not None:
                self.merged = max(self.merged, index)
            self.merged_bytes += nbytes


class AdaptiveConcurrency:
    def __init__(self, start=4, minimum=1, maximum=32, warmup=5.0, window=15.0,
                 min_thread_speed=MIN_THREAD_SPEED, slow_window=SLOW_WINDOW, log=None):
        self.minimum = max(1, minimum)
        self.maximum = max(self.minimum, maximum)
        self.limit = self._clamp(start)
        self.warmup = warmup      # секунд после смены лимита, которые не измеряем
        self.window = window      # длительность замера суммарной скорости
        self.min_thread_speed = min_thread_speed
        self.slow_window = slow_window
        self._log = log or (lambda msg: None)

        self._cond = threading.Condition()
        self._active = 0
        self._stopped = False
        self._inflight = {}       # id потока -> состояние текущего фрагмента
        self._thread = None
        self.stats = Stats()
        self.restart_reason = None
        self.new_download()
        self._reset_measurements()

        self._mode = 'ramp'
        self._best_tp = 0.0
        self._best_n = self.limit
        self._direction = 1
        self._probe_from = None
        self._probe_base = None

    def new_download(self):
        """Перед новым видео: забываем «обычную» скорость и счётчик перезапусков."""
        self._ref_tp = 0.0
        self.restarts = 0

    def _reset_measurements(self):
        self._errors = 0
        self._base_tp = None
        self._hold_periods = 0
        self._low_since = None
        self._watch_gave_up = False

    # --- шлюз для рабочих потоков -------------------------------------------------

    def _lookahead(self):
        return max(LOOKAHEAD_MIN, LOOKAHEAD_PER_THREAD * self.limit)

    def _too_far(self, index):
        stats = self.stats
        return bool(index and stats.total and index > stats.merged + self._lookahead())

    @contextlib.contextmanager
    def slot(self, index=None):
        with self._cond:
            while (self._active >= self.limit or self._too_far(index)) and not self._stopped:
                self._cond.wait(0.5)
            if self._stopped:
                raise Stopped()
            self._active += 1
        try:
            yield
        finally:
            with self._cond:
                self._active -= 1
                self._cond.notify_all()

    # --- сигналы от загрузчика ----------------------------------------------------

    def report_error(self):
        self._errors += 1

    def fragment_done(self, index, size):
        self.stats.add_done(index, size)

    def fragment_merged(self, index, nbytes):
        self.stats.add_merged(index, nbytes)
        with self._cond:
            self._cond.notify_all()

    @property
    def stopped(self):
        return self._stopped

    def is_fragment_thread(self):
        return threading.get_ident() in self._inflight

    # --- контроль отдельных фрагментов --------------------------------------------

    def run_fragment(self, download, index):
        """Качает фрагмент через шлюз; плохое соединение переподключает."""
        for attempt in range(1, SLOW_RETRIES + 1):
            with self.slot(index):
                key = threading.get_ident()
                now = time.monotonic()
                state = {'index': index, 'start': now, 'window_start': now,
                         'window_bytes': 0, 'last': 0, 'net': 0}
                self._inflight[key] = state
                try:
                    result = download()
                    if state['net']:
                        self.stats.durations.append(time.monotonic() - state['start'])
                    return result
                except SlowFragment as e:
                    self._log(f'фрагмент {index}: {e}, переподключаюсь ({attempt} из {SLOW_RETRIES})')
                finally:
                    self._inflight.pop(key, None)
        from yt_dlp.utils import DownloadError
        raise DownloadError(
            f'фрагмент {index} пришлось оборвать {SLOW_RETRIES} раз подряд, перезапускаю загрузку')

    def fragment_progress(self, status):
        """Progress-хук загрузчика фрагмента; вызывается в потоке этого фрагмента."""
        if self._stopped:
            raise Stopped()
        if status.get('status') != 'downloading':
            return
        state = self._inflight.get(threading.get_ident())
        if not state:
            return
        downloaded = status.get('downloaded_bytes') or 0
        delta = downloaded - state['last']
        if delta > 0:
            state['net'] += delta
            with self.stats.lock:
                self.stats.net_bytes += delta
        state['last'] = downloaded

        now = time.monotonic()
        self._check_head(state, now)
        elapsed = now - state['window_start']
        if elapsed < self.slow_window:
            return
        speed = (downloaded - state['window_bytes']) / elapsed
        if speed < self.min_thread_speed:
            raise SlowFragment(f'{speed:.0f} Б/с за последние {elapsed:.0f} с')
        state['window_start'], state['window_bytes'] = now, downloaded

    def _check_head(self, state, now):
        """Фрагмент, которого ждёт склейка, не должен качаться в разы дольше обычного."""
        stats = self.stats
        if state['index'] != stats.merged + 1:
            return
        typical = stats.typical_duration()
        elapsed = now - state['start']
        if typical is None or elapsed < max(HEAD_MIN_SECONDS, HEAD_FACTOR * typical):
            return
        raise SlowFragment(f'склейка ждёт его уже {elapsed:.0f} с, '
                           f'обычно фрагмент качается {typical:.0f} с')

    # --- жизненный цикл -----------------------------------------------------------

    def start(self):
        """Запускает регулятор. Выученный лимит потоков сохраняется между
        попытками, а замеры и счётчики начинаются заново."""
        self._stopped = False
        self.restart_reason = None
        self.stats = Stats()
        self._reset_measurements()
        if self._mode == 'probe':
            self._mode = 'hold'
        self._thread = threading.Thread(target=self._run, name='adaptive-concurrency', daemon=True)
        self._thread.start()

    def stop(self, wait=True):
        with self._cond:
            self._stopped = True
            self._cond.notify_all()
        if wait and self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)

    # --- регулятор ----------------------------------------------------------------

    def _clamp(self, n):
        return max(self.minimum, min(self.maximum, int(n)))

    def _set_limit(self, n, reason):
        n = self._clamp(n)
        if n != self.limit:
            self._log(f'потоков: {self.limit} → {n} ({reason})')
            with self._cond:
                self.limit = n
                self._cond.notify_all()

    def _run(self):
        while not self._stopped:
            # Ждём, пока прогреются соединения после смены лимита.
            if not self._sleep(self.warmup):
                return
            stats = self.stats
            start_bytes, start_time, start_errors = stats.net_bytes, time.monotonic(), self._errors
            if not self._sleep(self.window):
                return
            elapsed = time.monotonic() - start_time
            tp = (stats.net_bytes - start_bytes) / elapsed
            downloading = stats.total and stats.done_count < stats.total

            if downloading and self._watch(tp, start_time):
                return
            errors = self._errors - start_errors
            if errors:
                self._on_errors(errors)
                continue
            if downloading and tp >= _MIN_DECISION_SPEED:
                self._decide(tp)

    def _sleep(self, seconds):
        deadline = time.monotonic() + seconds
        while not self._stopped:
            left = deadline - time.monotonic()
            if left <= 0:
                return True
            time.sleep(min(left, 0.25))
        return False

    def _watch(self, tp, window_start):
        """Сторож общей скорости. Возвращает True, если попытка перезапускается."""
        ref = self._ref_tp
        if ref < WATCH_MIN_REF or tp >= ref * WATCH_RATIO:
            self._low_since = None
            return False
        if self._low_since is None:
            self._low_since = window_start
        low_for = time.monotonic() - self._low_since
        if low_for < WATCH_AFTER:
            return False
        if self.restarts >= WATCH_RESTARTS:
            if not self._watch_gave_up:
                self._watch_gave_up = True
                self._log(f'скорость всё ещё низкая ({mb(tp)}), но перезапуски не помогли '
                          f'({WATCH_RESTARTS}), продолжаю как есть')
            return False
        self.restarts += 1
        self.restart_reason = (
            f'Скорость уже {low_for:.0f} с держится на {mb(tp)} — ниже 30 % от обычной '
            f'для этой загрузки ({mb(ref)}), и число потоков не помогает. Перезапускаю '
            f'загрузку со свежими ссылками (перезапуск {self.restarts} из {WATCH_RESTARTS}), '
            'скачанное сохраняется.')
        self.stop(wait=False)
        return True

    def _on_errors(self, errors):
        self._mode = 'hold'
        self._base_tp = None
        self._hold_periods = -_ERROR_COOLDOWN
        self._direction = -1
        if errors >= _MANY_ERRORS:
            self._set_limit(self.limit // 2, f'ошибок загрузки за замер: {errors}, снижаю нагрузку вдвое')
        else:
            self._set_limit(self.limit - 1, f'ошибок загрузки за замер: {errors}, на поток меньше')

    def _decide(self, tp):
        n = self.limit
        speed = mb(tp)

        if self._mode == 'ramp':
            if tp > self._best_tp * _RAMP_GAIN:
                self._best_tp, self._best_n = tp, n
                if n >= self.maximum:
                    self._enter_hold(tp)
                else:
                    self._set_limit(n * 2, f'разгон, {speed}')
            else:
                self._enter_hold(self._best_tp)
                self._set_limit(self._best_n, f'прироста нет ({speed}), лучшее значение')
            return

        if self._mode == 'probe':
            base = self._probe_base
            if tp > base * _PROBE_GAIN:
                # Удачно: остаёмся и скоро пробуем дальше в ту же сторону.
                self._log(f'потоков: {n} — быстрее ({speed})')
                self._enter_hold(tp)
                self._hold_periods = _PROBE_EVERY - 1
            elif self._direction < 0 and tp >= base * _PROBE_LOSS:
                # Скорость та же при меньшем числе потоков — оставляем меньше.
                self._enter_hold(tp)
            else:
                self._enter_hold(base)
                self._direction = -self._direction
                self._set_limit(self._probe_from, f'проба не дала прироста ({speed})')
            return

        # Удержание.
        if self._base_tp and tp < self._base_tp * _COLLAPSE:
            # Резкое падение при том же числе потоков — дело в сервере или сети.
            # Метаться с разгоном бесполезно: держим лимит, следит сторож скорости.
            self._log(f'скорость упала до {speed} (было {mb(self._base_tp)}), '
                      'число потоков не трогаю')
            self._enter_hold(tp)
            return
        self._base_tp = tp if self._base_tp is None else 0.5 * self._base_tp + 0.5 * tp
        self._ref_tp = max(self._ref_tp, self._base_tp)
        self._hold_periods += 1
        if self._hold_periods >= _PROBE_EVERY:
            self._probe(n)

    def _enter_hold(self, tp):
        self._mode = 'hold'
        self._base_tp = tp
        self._hold_periods = 0
        self._ref_tp = max(self._ref_tp, tp)

    def _probe(self, n):
        step = max(1, n // 4)
        candidate = self._clamp(n + step * self._direction)
        if candidate == n:
            self._direction = -self._direction
            candidate = self._clamp(n + step * self._direction)
            if candidate == n:
                self._hold_periods = 0
                return
        self._mode = 'probe'
        self._probe_from, self._probe_base = n, self._base_tp
        self._set_limit(candidate, 'проба')


# --- встраивание в yt-dlp -------------------------------------------------------

_current = None   # регулятор текущей загрузки (патчи ставятся один раз на процесс)
_installed = False
_FRAG_INDEX_RE = re.compile(r'-Frag(\d+)$')


def activate(controller):
    """Делает регулятор текущим для всех загрузок фрагментов (None — отключить)."""
    global _current
    _current = controller


def current():
    return _current


def is_installed():
    return _installed


def _frag_index(name):
    match = _FRAG_INDEX_RE.search(str(name or ''))
    return int(match.group(1)) if match else None


def _discard_partial_fragment(fd, ctx):
    """Удаляет недокачанный кусок фрагмента, чтобы не слать Range-запрос."""
    try:
        fragment = '%s-Frag%d' % (ctx['tmpfilename'], ctx['fragment_index'])
        partial = fd.temp_name(fragment)
    except (KeyError, TypeError):
        return
    if partial != fragment:  # готовый фрагмент (без .part) не трогаем
        with contextlib.suppress(FileNotFoundError):
            os.remove(partial)


def install():
    """Встраивает регулятор в yt-dlp. Возвращает False, если внутренности yt-dlp
    изменились и встроиться не удалось (тогда загрузка идёт без регулятора)."""
    global _installed
    if _installed:
        return True
    try:
        from yt_dlp.downloader.common import FileDownloader
        from yt_dlp.downloader.fragment import FragmentFD
        original_download = FragmentFD._download_fragment
        original_write_ytdl = FragmentFD._write_ytdl_file
        original_start = FragmentFD._start_frag_download
        original_append = FragmentFD._append_fragment
        original_retry = FileDownloader.report_retry
    except (ImportError, AttributeError):
        return False

    def _download_fragment(self, ctx, *args, **kwargs):
        controller = _current
        if controller is None:
            return original_download(self, ctx, *args, **kwargs)
        dl = ctx.get('dl')
        if dl is not None and not getattr(dl, '_onetv_hooked', False):
            dl._onetv_hooked = True
            dl.add_progress_hook(_fragment_progress)

        def attempt():
            _discard_partial_fragment(self, ctx)
            return original_download(self, ctx, *args, **kwargs)

        index = ctx.get('fragment_index')
        ok = controller.run_fragment(attempt, index)
        if ok:
            size = None
            with contextlib.suppress(OSError, TypeError):
                size = os.path.getsize(ctx.get('fragment_filename_sanitized'))
            controller.fragment_done(index, size)
        return ok

    def _start_frag_download(self, ctx, *args, **kwargs):
        result = original_start(self, ctx, *args, **kwargs)
        controller = _current
        if controller is not None:
            controller.stats.begin(ctx.get('total_frags'), ctx.get('fragment_index'),
                                   ctx.get('complete_frags_downloaded_bytes'))
        return result

    def _append_fragment(self, ctx, frag_content, *args, **kwargs):
        index = _frag_index(ctx.get('fragment_filename_sanitized'))
        result = original_append(self, ctx, frag_content, *args, **kwargs)
        controller = _current
        if controller is not None:
            controller.fragment_merged(index, len(frag_content or b''))
        return result

    def report_retry(self, err, count, retries, *args, **kwargs):
        # Вызывается на каждом повторе: и фрагментов, и внутренних HTTP-повторов.
        controller = _current
        if controller is not None:
            if controller.stopped:
                raise Stopped()
            controller.report_error()
        try:
            return original_retry(self, err, count, retries, *args, **kwargs)
        except BaseException:
            # Фрагмент окончательно не скачался: попытка всё равно провалится,
            # поэтому сразу останавливаем очередь, не докачивая остальное.
            if controller is not None and isinstance(self, FragmentFD) and count > retries:
                controller.stop(wait=False)
            raise

    def _write_ytdl_file(self, ctx):
        # Гонка в yt-dlp: в многопоточном режиме номер склеенного фрагмента берётся
        # из общего ctx['fragment_index'], который параллельно увеличивают рабочие
        # потоки. Прерывание сразу после такой записи даёт при докачке дыру.
        # Настоящий номер берём из имени склеиваемого файла (…-FragN).
        index = _frag_index(ctx.get('fragment_filename_sanitized'))
        if index is not None:
            ctx = {**ctx, 'fragment_index': index}
        return original_write_ytdl(self, ctx)

    FragmentFD._download_fragment = _download_fragment
    FragmentFD._start_frag_download = _start_frag_download
    FragmentFD._append_fragment = _append_fragment
    FragmentFD._write_ytdl_file = _write_ytdl_file
    FileDownloader.report_retry = report_retry
    _install_read1()
    _installed = True
    return True


def _fragment_progress(status):
    controller = _current
    if controller is not None:
        controller.fragment_progress(status)


def _install_read1():
    """В потоках фрагментов читает ответ через read1 (urllib3), чтобы progress-хук
    вызывался после каждой порции данных, а не после заполнения большого блока."""
    try:
        from yt_dlp.networking._requests import RequestsResponseAdapter
        original_real_read = RequestsResponseAdapter._real_read
    except (ImportError, AttributeError):
        return  # без requests контроль «струйки» грубее, но остальное работает

    def _real_read(self, amt=None):
        controller = _current
        if (amt is not None and controller is not None and controller.is_fragment_thread()
                and hasattr(self.fp, 'read1')):
            return self.fp.read1(amt, decode_content=True)
        return original_real_read(self, amt)

    RequestsResponseAdapter._real_read = _real_read
