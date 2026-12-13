"""Командная строка загрузчика видео с 1tv.ru."""

import argparse
import contextlib
import errno
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import yt_dlp
from yt_dlp.utils import ExtractorError, PostProcessingError, YoutubeDLError, prepend_extension

from . import adaptive, awake, cache
from .extractor import FirstTVPageIE
from .progress import Reporter, YdlLogger, duration, gb

QUALITIES = {'best': None, '1080': 1080, '720': 720, '480': 480, '360': 360}
FALLBACK_THREADS = 8       # если встроиться в yt-dlp не удалось
FORCE_EXIT_AFTER = 15      # секунд после Ctrl+C до принудительного выхода
COPY_CHUNK = 4 * 2**20
COPY_SYNC_EVERY = 32 * 2**20   # сбрасывать копию на носитель каждые столько байт
CACHE_NAME = 'video'           # имя видео внутри временной папки

# Строка прогресса самого yt-dlp — только если встроиться в него не удалось.
PROGRESS_TEMPLATE = (
    '[download] %(progress._percent_str)s из ~%(progress._total_bytes_estimate_str)s'
    ' | %(progress._speed_str)s | осталось %(progress._eta_str)s'
    ' | фрагмент %(progress.fragment_index)s/%(progress.fragment_count)s'
    ' | потоков: %(progress.threads|—)s')


class Failure(Exception):
    """Ошибка с понятным сообщением; retryable — имеет ли смысл повтор."""

    def __init__(self, message, retryable, pause=None):
        super().__init__(message)
        self.retryable = retryable
        self.pause = pause      # своя пауза перед повтором (секунд)


class Cancelled(Exception):
    """Пользователь остановил загрузку (кнопка в окне)."""


# --- аргументы ----------------------------------------------------------------

def parse_args(argv):
    p = argparse.ArgumentParser(
        prog='download',
        description='Скачивает видео со страниц 1tv.ru (Первый канал). '
                    'Прерванная загрузка продолжается с места остановки при повторном запуске.')
    p.add_argument('urls', nargs='*', metavar='URL', help='ссылка на страницу выпуска (можно несколько)')
    p.add_argument('-n', '--name', metavar='ИМЯ',
                   help='имя файла без расширения вместо названия выпуска; используется как есть, '
                        'к нему добавляется только качество (ИМЯ_1080p.mp4). Только с одной ссылкой')
    p.add_argument('-q', '--quality', choices=QUALITIES, default='best',
                   help='максимальное качество (по умолчанию best — лучшее из доступного)')
    p.add_argument('-o', '--output-dir', type=Path, default=Path('.'),
                   help='папка для сохранения (по умолчанию текущая)')
    p.add_argument('--no-subs', action='store_true', help='не скачивать субтитры')
    p.add_argument('-t', '--threads', type=int, metavar='N',
                   help='фиксированное число потоков (отключает автоподбор)')
    p.add_argument('--max-threads', type=int, default=32, metavar='N',
                   help='верхняя граница автоподбора потоков (по умолчанию 32)')
    p.add_argument('--start-threads', type=int, default=4, metavar='N',
                   help='с какого числа потоков начинать автоподбор (по умолчанию 4)')
    p.add_argument('--measure-window', type=float, default=15.0, metavar='SEC',
                   help='длительность замера скорости при автоподборе, секунд (по умолчанию 15; '
                        'плюс 5 с прогрева после каждой смены числа потоков)')
    p.add_argument('--attempts', type=int, default=10, metavar='N',
                   help='сколько раз перезапускать загрузку после сбоя (по умолчанию 10)')
    p.add_argument('--ffmpeg', metavar='PATH', help='путь к ffmpeg (по умолчанию — из пакета imageio-ffmpeg)')
    p.add_argument('--clean', action='store_true',
                   help=f'удалить все временные файлы незаконченных загрузок (папка {cache.base_dir()})')
    p.add_argument('-v', '--verbose', action='store_true', help='показывать все сообщения yt-dlp')
    args = p.parse_args(argv)
    if not args.urls and not args.clean:
        p.error('укажите ссылку на выпуск')
    if args.measure_window < 3:
        p.error('--measure-window должно быть не меньше 3 секунд')
    for name in ('threads', 'max_threads', 'start_threads', 'attempts'):
        value = getattr(args, name)
        if value is not None and value < 1:
            p.error(f'--{name.replace("_", "-")} должно быть не меньше 1')
    if args.name is not None:
        if len(args.urls) != 1:
            p.error('-n/--name можно указать только вместе с одной ссылкой')
        if not args.name:
            p.error('-n/--name: пустое имя')
    return args


# --- ffmpeg -------------------------------------------------------------------

def _ffmpeg_works(path):
    try:
        return subprocess.run([path, '-version'], capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def find_ffmpeg(explicit):
    if explicit:
        if _ffmpeg_works(explicit):
            return explicit
        print(f'Внимание: ffmpeg по пути «{explicit}» не запускается.', file=sys.stderr)
        return None
    candidates = []
    try:
        import imageio_ffmpeg
        candidates.append(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        pass
    candidates.append(shutil.which('ffmpeg'))
    return next((c for c in candidates if c and _ffmpeg_works(c)), None)


# --- имена файлов -------------------------------------------------------------

_NOT_NAME_CHARS = re.compile(r'(?:[^\w-]|_)+')


def site_filename(title, fallback):
    """Название с сайта → имя файла: всё, кроме букв, цифр и «-», заменяется на «_»."""
    name = _NOT_NAME_CHARS.sub('_', title or '').strip('_')
    return name or fallback


def quality_label(info):
    height = info.get('height')
    if height:
        return f'{height}p'
    return site_filename(str(info.get('format_note') or info.get('format_id') or ''), 'video')


def check_creatable(directory, filename):
    """Проверяет, что файл с таким именем можно создать; имя не меняет."""
    bad = next((s for s in (os.sep, os.altsep) if s and s in filename), None)
    if bad:
        raise Failure(f'Не могу создать файл с именем «{filename}»: символ «{bad}» недопустим в имени файла',
                      retryable=False)
    probe = directory / f'{filename}.onetv-check'
    try:
        with open(probe, 'x'):
            pass
    except FileExistsError:
        pass
    except OSError as e:
        raise Failure(f'Не могу создать файл с именем «{filename}» в папке «{directory}»: '
                      f'{e.strerror or e}', retryable=False) from e
    with contextlib.suppress(OSError):
        os.remove(probe)


# --- параметры yt-dlp ---------------------------------------------------------

def _backoff(n):
    """Пауза перед повтором. Спим сами, по кусочку, чтобы Ctrl+C и остановка
    очереди не ждали окончания паузы (до 30 с) в каждом потоке."""
    deadline = time.monotonic() + min(30, 2 ** n)
    while (left := deadline - time.monotonic()) > 0:
        controller = adaptive.current()
        if controller is not None and controller.stopped:
            raise adaptive.Stopped()
        time.sleep(min(left, 0.25))
    return 0


def format_selector(quality):
    height = QUALITIES[quality]
    if height is None:
        return 'b/bv*+ba'
    return f'b[height<={height}]/bv*[height<={height}]+ba/b'


def build_params(args, ffmpeg, controller, threads, home='.', outtmpl='%(id)s.%(ext)s',
                 reporter=None, probe=False):
    installed = adaptive.is_installed()

    def progress_hook(status):
        status['threads'] = controller.limit if installed else threads
        filename = str(status.get('filename') or '')
        if (installed and reporter is not None and not status.get('fragment_count')
                and not filename.endswith(('.vtt', '.srt'))):
            reporter.http = status   # видео одним файлом, не фрагментами

    def postprocessor_hook(status):
        if reporter is None or status.get('postprocessor') != 'FixupM3u8':
            return
        if status.get('status') == 'started':
            src = (status.get('info_dict') or {}).get('filepath')
            if src:
                reporter.stage = ('remux', src, prepend_extension(src, 'temp'))
        else:
            stage = reporter.stage
            if stage and stage[0] == 'remux':
                reporter.stage = ('remux', stage[1], None)   # готово: показать итог
                reporter.tick()
            reporter.stage = None

    params = {
        'format': format_selector(args.quality),
        'paths': {'home': str(home)},
        'outtmpl': outtmpl,
        'windowsfilenames': False,      # имена готовим сами (см. site_filename / -n)
        'continuedl': True,             # докачка из .part/.ytdl
        'concurrent_fragment_downloads': threads,
        'retries': 5,                   # HTTP-повторы внутри одного запроса
        'fragment_retries': 10,
        'extractor_retries': 3,
        'retry_sleep_functions': {'http': _backoff, 'fragment': _backoff, 'extractor': _backoff},
        'file_access_retries': 5,
        'skip_unavailable_fragments': False,  # лучше перезапуск, чем видео с дырой
        'socket_timeout': adaptive.SLOW_WINDOW,  # молчащее соединение — не дольше окна замера
        'progress_hooks': [progress_hook],
        'postprocessor_hooks': [postprocessor_hook],
        'writesubtitles': not args.no_subs,
        'subtitleslangs': ['all'],
        'postprocessors': [],
    }
    if reporter is not None and installed:
        params.update({'noprogress': True, 'logger': YdlLogger(reporter, args.verbose)})
    else:
        params['progress_template'] = {'download': PROGRESS_TEMPLATE}
    if ffmpeg:
        params['ffmpeg_location'] = ffmpeg
        if not args.no_subs:
            params['postprocessors'].append(
                {'key': 'FFmpegSubtitlesConvertor', 'format': 'srt', 'when': 'before_dl'})
    if probe:
        params.update({'quiet': True, 'no_warnings': True, 'noprogress': True,
                       'writesubtitles': False, 'postprocessors': []})
        params['logger'] = _SilentLogger()   # ошибки предпросмотра объясняет вызывающий
    return params


class _SilentLogger:
    def debug(self, msg):
        pass

    info = warning = error = debug


# --- разбор ошибок ------------------------------------------------------------

_NO_RETRY_ERRNO = {
    errno.ENOSPC: 'на диске закончилось место',
    errno.EACCES: 'нет прав на запись',
    errno.EPERM: 'нет прав на запись',
    errno.EROFS: 'диск доступен только для чтения',
    errno.EFBIG: 'файл слишком большой для этой файловой системы (например, FAT32 — не больше 4 ГБ)',
}
if hasattr(errno, 'EDQUOT'):
    _NO_RETRY_ERRNO[errno.EDQUOT] = 'превышена дисковая квота'
_WIN_SHARING_VIOLATION = 32


def _exception_chain(exc):
    seen, stack = [], [exc]
    while stack and len(seen) < 20:
        e = stack.pop()
        if e is None or any(e is s for s in seen):
            continue
        seen.append(e)
        exc_info = getattr(e, 'exc_info', None)
        if isinstance(exc_info, tuple) and len(exc_info) > 1:
            stack.append(exc_info[1])
        stack.extend([getattr(e, 'cause', None), e.__cause__, e.__context__])
    return [e for e in seen if isinstance(e, BaseException)]


def _clean(message):
    message = re.sub(r'\x1b\[[0-9;]*m', '', str(message)).strip()
    return re.sub(r'^ERROR:\s*', '', message) or 'неизвестная ошибка'


def describe_error(exc):
    """Возвращает Failure с понятным сообщением и признаком «повторять ли»."""
    chain = _exception_chain(exc)
    for e in chain:
        if isinstance(e, Failure):
            return e
        if isinstance(e, PostProcessingError):
            return Failure(f'Видео скачано, но ffmpeg не смог его обработать: {_clean(e.msg)}. '
                           'Повтор загрузки не поможет; попробуйте запустить setup ещё раз '
                           'или указать другой ffmpeg через --ffmpeg.', retryable=False)
        if isinstance(e, ExtractorError) and e.expected:
            return Failure(_clean(e.orig_msg or e.msg), retryable=False)
    for e in chain:
        if isinstance(e, OSError) and e.errno in _NO_RETRY_ERRNO:
            where = f' ({e.filename})' if e.filename else ''
            return Failure(f'Не удалось записать файл: {_NO_RETRY_ERRNO[e.errno]}{where}.', retryable=False)
        if isinstance(e, OSError) and getattr(e, 'winerror', None) == _WIN_SHARING_VIOLATION:
            return Failure('Файл занят другой программой (плеер, антивирус?). Повторю попытку.',
                           retryable=True)
    if any(isinstance(e, adaptive.Stopped) for e in chain):
        return Failure('Фрагмент не скачался, загрузка остановлена.', retryable=True)
    message = getattr(exc, 'msg', None) or str(exc)
    return Failure(f'Загрузка прервалась: {_clean(message)}', retryable=True)


# --- место на диске и копирование -------------------------------------------

def estimate_size(info):
    size = info.get('filesize') or info.get('filesize_approx')
    if not size and info.get('tbr') and info.get('duration'):
        size = info['tbr'] * 1000 / 8 * info['duration']
    return int(size) if size else None


def _same_disk(a, b):
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return False


def check_space(job, dest_dir, size):
    """Хватит ли места: во временной папке ~2× видео (склейка + перепаковка),
    в папке назначения на другом диске — ещё 1×."""
    if not size:
        return
    need_tmp = max(0, 2 * size - cache.size_of(job)) * 1.03 + 200 * 2**20
    free_tmp = shutil.disk_usage(job).free
    if free_tmp < need_tmp:
        raise Failure(f'Не хватает места для временных файлов: в «{job}» нужно ~{gb(need_tmp)}, '
                      f'свободно {gb(free_tmp)}.', retryable=False)
    if not _same_disk(job, dest_dir):
        need_dest = size * 1.02 + 50 * 2**20
        free_dest = shutil.disk_usage(dest_dir).free
        if free_dest < need_dest:
            raise Failure(f'Не хватает места в папке «{dest_dir}»: нужно ~{gb(need_dest)}, '
                          f'свободно {gb(free_dest)}.', retryable=False)


def _fsync_dir(directory):
    if os.name != 'posix':
        return
    with contextlib.suppress(OSError):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def deliver(src, dest, reporter=None, cancel=None):
    """Переносит готовый файл из временной папки. На тот же диск — переименованием,
    на другой — копированием с прогрессом и сбросом на носитель (fsync), чтобы
    «готово» значило «файл действительно записан» (флешку можно извлекать)."""
    if _same_disk(src, dest.parent):
        os.replace(src, dest)
        return
    tmp = dest.with_name(dest.name + '.copying')
    progress = {'done': 0, 'total': os.path.getsize(src)}
    if reporter is not None:
        reporter.stage = ('copy', progress)
    try:
        with open(src, 'rb') as fi, open(tmp, 'wb') as fo:
            unsynced = 0
            while chunk := fi.read(COPY_CHUNK):
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                fo.write(chunk)
                unsynced += len(chunk)
                if unsynced >= COPY_SYNC_EVERY:
                    # Без этого запись уходит в кэш памяти, прогресс врёт,
                    # а в конце всё «зависает» на сбросе гигабайт на флешку.
                    fo.flush()
                    os.fsync(fo.fileno())
                    unsynced = 0
                progress['done'] += len(chunk)
            fo.flush()
            os.fsync(fo.fileno())
        os.replace(tmp, dest)
        _fsync_dir(dest.parent)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        raise
    finally:
        if reporter is not None:
            reporter.tick()
            reporter.stage = None
            reporter.finish_line()
    with contextlib.suppress(OSError):
        os.remove(src)


# --- загрузка -----------------------------------------------------------------

def _probe(url, args, ffmpeg, controller, threads):
    with yt_dlp.YoutubeDL(build_params(args, ffmpeg, controller, threads, probe=True)) as ydl:
        ydl.add_info_extractor(FirstTVPageIE())
        return ydl.extract_info(url, download=False, ie_key=FirstTVPageIE.ie_key())


def _subtitle_files(job):
    for p in sorted(Path(job).glob(f'{CACHE_NAME}.*')):
        if p.suffix in ('.srt', '.vtt') and p.is_file():
            yield p


def _attempt(url, args, ffmpeg, controller, threads, reporter, first, started, cancel=None):
    """Одна попытка. Возвращает путь к готовому видео."""
    try:
        info = _probe(url, args, ffmpeg, controller, threads)
        base = args.name if args.name is not None else site_filename(info.get('title'), info['id'])
        label = quality_label(info)
        filename = f'{base}_{label}'
        ext = info.get('ext') or 'mp4'
        check_creatable(args.output_dir, f'{filename}.{ext}')
        dest = args.output_dir / f'{filename}.{ext}'
        if dest.exists():
            reporter.message(f'Уже скачано: {dest}')
            return dest

        job = cache.job_dir(url, args.quality)
        note = cache.prepare(job, url, info['id'], label, info.get('title'))
        size = estimate_size(info)
        if first:
            reporter.message(f'Выпуск: {info.get("title") or info["id"]}')
            reporter.message(f'Качество: {label}' + (f', ~{gb(size)}' if size else ''))
            reporter.message(f'Файл: {dest}')
            reporter.message(f'Временные файлы: {job}')
        if note:
            reporter.message(note)
        check_space(job, args.output_dir, size)

        if cancel is not None and cancel.is_set():
            raise Cancelled()
        controller.start()
        adaptive.activate(controller)
        reporter.start(controller)
        if cancel is not None and cancel.is_set():
            controller.stop(wait=False)   # остановили, пока шла подготовка
        try:
            params = build_params(args, ffmpeg, controller, threads, home=job,
                                  outtmpl=f'{CACHE_NAME}.%(ext)s', reporter=reporter)
            with yt_dlp.YoutubeDL(params) as ydl:
                ydl.add_info_extractor(FirstTVPageIE())
                result = ydl.extract_info(url, download=True, ie_key=FirstTVPageIE.ie_key())
        finally:
            adaptive.activate(None)
            controller.stop()
            reporter.stop()

        video = Path(((result or {}).get('requested_downloads') or [{}])[0].get('filepath')
                     or job / f'{CACHE_NAME}.{ext}')
        if not video.is_file():
            raise Failure(f'yt-dlp закончил работу, но готового файла нет ({video}).', retryable=True)
        final_size = video.stat().st_size
        for sub in _subtitle_files(job):
            # video.ru.srt → <имя>.ru.srt
            deliver(sub, args.output_dir / (filename + sub.name[len(CACHE_NAME):]))
        final = dest.with_suffix(video.suffix)
        deliver(video, final, reporter, cancel)
        cache.remove(job)
        reporter.message(f'[готово] {final} ({gb(final_size)}) '
                         f'за {duration(time.monotonic() - started)}')
        return final
    except (YoutubeDLError, OSError, adaptive.Stopped) as e:
        if controller.restart_reason:
            raise Failure(controller.restart_reason, retryable=True, pause=2) from e
        raise describe_error(e) from e


def download_one(url, args, ffmpeg, controller, threads, reporter, cancel=None):
    """Качает одно видео с повторами. Возвращает путь к файлу или None.
    cancel — threading.Event: если он взведён, бросается Cancelled."""
    controller.new_download()
    started = time.monotonic()
    for attempt in range(1, args.attempts + 1):
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        try:
            return _attempt(url, args, ffmpeg, controller, threads, reporter,
                            attempt == 1, started, cancel)
        except Failure as failure:
            if cancel is not None and cancel.is_set():
                raise Cancelled() from failure
            reporter.last_failure = str(failure)
            reporter.message(f'\n{failure}')
            if not failure.retryable:
                return None
            if attempt == args.attempts:
                reporter.message(f'Попытки закончились ({args.attempts}).')
                return None
            pause = failure.pause if failure.pause is not None else min(60, 5 * 2 ** (attempt - 1))
            reporter.message(f'Повтор через {pause} с (попытка {attempt + 1} из {args.attempts}), '
                             'продолжу с места остановки...')
            if cancel is not None:
                if cancel.wait(pause):
                    raise Cancelled() from failure
            else:
                time.sleep(pause)
    return None


def make_args(url=None, **overrides):
    """Параметры по умолчанию (как у командной строки) с заменами — для окна."""
    args = parse_args([url or 'https://www.1tv.ru/'])
    for key, value in overrides.items():
        if not hasattr(args, key):
            raise AttributeError(key)
        setattr(args, key, value)
    return args


def probe_info(url, quality='best'):
    """Быстрый запрос к сайту: что за выпуск. Для предпросмотра в окне."""
    args = make_args(url, quality=quality)
    try:
        info = _probe(url, args, None, None, 1)
    except (YoutubeDLError, OSError) as e:
        raise describe_error(e) from e
    return {
        'title': info.get('title') or str(info.get('id')),
        'duration': info.get('duration'),
        'quality': quality_label(info),
        'size': estimate_size(info),
        'filename': site_filename(info.get('title'), str(info.get('id'))),
        'ext': info.get('ext') or 'mp4',
    }


def setup_engine(args, log):
    """ffmpeg, регулятор потоков и размер пула. Возвращает (ffmpeg, controller, threads, предупреждения)."""
    notes = []
    ffmpeg = find_ffmpeg(args.ffmpeg)
    if not ffmpeg:
        notes.append('Внимание: ffmpeg не найден. Видео останется в контейнере MPEG-TS (с расширением .mp4), '
                     'субтитры сохранятся в формате .vtt. Запустите setup ещё раз, чтобы это исправить.')
    if adaptive.install():
        threads = args.threads or args.max_threads
        if args.threads:
            controller = adaptive.AdaptiveConcurrency(
                start=args.threads, minimum=args.threads, maximum=args.threads, log=log)
        else:
            controller = adaptive.AdaptiveConcurrency(
                start=args.start_threads, maximum=args.max_threads, window=args.measure_window, log=log)
    else:
        threads = args.threads or FALLBACK_THREADS
        notes.append('[потоки] не удалось встроиться в эту версию yt-dlp: автоподбор потоков, сторожа '
                     f'и подробный прогресс отключены, работаю с {threads} потоками')
        controller = adaptive.AdaptiveConcurrency(start=threads, minimum=threads, maximum=threads)
    return ffmpeg, controller, threads, notes


# --- Ctrl+C -------------------------------------------------------------------

_interrupts = 0


def _force_exit(message):
    print(f'\n{message} Загрузка продолжится с места остановки при следующем запуске.',
          file=sys.stderr, flush=True)
    os._exit(130)


def _on_interrupt(signum, frame):
    global _interrupts
    _interrupts += 1
    if _interrupts > 1:
        _force_exit('Повторный Ctrl+C: выхожу немедленно.')
    controller = adaptive.current()
    if controller:
        controller.stop(wait=False)
    # Если какое-то соединение не отпускает (yt-dlp ждёт все начатые потоки),
    # не держим пользователя: через несколько секунд выходим принудительно.
    timer = threading.Timer(FORCE_EXIT_AFTER, _force_exit,
                            args=(f'Не удалось остановиться за {FORCE_EXIT_AFTER} с: выхожу принудительно.',))
    timer.daemon = True
    timer.start()
    raise KeyboardInterrupt


def clean_cache(everything, reporter):
    """Удаляет временные файлы: все (--clean) или брошенные больше 14 дней назад."""
    removed = 0
    for directory, info, size, idle_days in cache.jobs():
        if not everything and idle_days < cache.ABANDONED_AFTER_DAYS:
            continue
        what = cache.describe(info, directory)
        if cache.remove(directory):
            removed += 1
            why = '' if everything else f', не менялась {idle_days:.0f} дн.'
            reporter.message(f'Удалены временные файлы {what}: {gb(size)}{why}')
        else:
            reporter.message(f'Не удалось удалить {directory}')
    if everything and not removed:
        reporter.message(f'Временных файлов нет ({cache.base_dir()}).')


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    reporter = Reporter()
    with contextlib.suppress(OSError):
        clean_cache(args.clean, reporter)
    if not args.urls:
        return 0
    try:
        args.output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f'Не могу создать папку «{args.output_dir}»: {e.strerror or e}', file=sys.stderr)
        return 1

    ffmpeg, controller, threads, notes = setup_engine(
        args, lambda msg: reporter.message(f'[потоки] {msg}'))
    for note in notes:
        print(note, file=sys.stderr)

    signal.signal(signal.SIGINT, _on_interrupt)
    failed = []
    try:
        with awake.keep_awake():
            for url in args.urls:
                if not download_one(url, args, ffmpeg, controller, threads, reporter):
                    failed.append(url)
    except KeyboardInterrupt:
        reporter.finish_line()
        print('\nОстановлено. Запустите ту же команду ещё раз — загрузка продолжится с места остановки.',
              file=sys.stderr)
        return 130

    if failed:
        print('\nНе удалось скачать:', *failed, sep='\n  ', file=sys.stderr)
        return 1
    return 0
