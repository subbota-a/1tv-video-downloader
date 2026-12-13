"""Окно программы (tkinter): ссылка, папка, «Скачать» и прогресс; остальное — в «Дополнительно».

Загрузка идёт в отдельном потоке тем же кодом, что и в командной строке
(cli.download_one). Поток не трогает виджеты: всё, что надо показать, он кладёт
в очередь, а окно разбирает её по таймеру.
"""

import contextlib
import io
import os
import queue
import re
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import adaptive, awake, cache, cli, settings
from .icon import photo
from .progress import Reporter, duration, gb

APP_TITLE = 'Golos Download — загрузка видео с 1tv.ru'
URL_RE = re.compile(r'^\s*https?://(?:www\.)?1tv\.ru/\S+\s*$')
QUALITIES = [('Лучшее', 'best'), ('1080p', '1080'), ('720p', '720'), ('480p', '480'), ('360p', '360')]
THREADS = ['Автоподбор', '1', '2', '4', '8', '16', '32']
STAGES = {'download': 'Загрузка', 'http': 'Загрузка', 'merge': 'Склейка фрагментов',
          'remux': 'Перепаковка в MP4', 'copy': 'Копирование в папку'}
STOP_WAIT = 15          # секунд ждать остановки при закрытии окна
PREVIEW_DELAY = 600     # мс после ввода ссылки до запроса к сайту
LOG_LINES = 2000


class GuiReporter(Reporter):
    """Вместо печати в консоль — события для окна."""

    def __init__(self, events):
        super().__init__(io.StringIO())
        self.tty = False
        self.events = events
        self._last = None

    def message(self, text):
        text = str(text).strip('\n')
        if text:
            self.events.put(('log', text))

    def show_status(self, stage, line, fraction):
        self._last = (stage, line)
        self.events.put(('status', stage, line, fraction))

    def finish_line(self):
        with self.lock:
            if self._last:
                self.events.put(('stage_done', *self._last))
            self._last = None
            self._key = None
            self._shown = ''


def _detail(line):
    """«[загрузка] скачано … | 11,8 МБ/с | …» → «скачано … · 11,8 МБ/с · …»."""
    return re.sub(r'^\[[^\]]+\]\s*', '', line).replace(' | ', '  ·  ')


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = settings.load()
        self.events = queue.Queue()
        self.worker = None
        self.cancel = None
        self.preview_job = None
        self.preview_for = None
        self.preview = None        # сведения о выпуске по текущей ссылке
        self.result = None
        self.closing = False

        root.title(APP_TITLE)
        with contextlib.suppress(Exception):
            self._icon = photo(root, 32)
            root.iconphoto(True, self._icon)
        style = ttk.Style(root)
        if sys.platform.startswith('linux') and 'clam' in style.theme_names():
            style.theme_use('clam')
            style.configure('TProgressbar', background='#2563af', lightcolor='#4f86c6',
                            darkcolor='#1d4f8c', bordercolor='#9a9a9a')
        self.title_font = tkfont.nametofont('TkDefaultFont').copy()
        self.title_font.configure(weight='bold')
        style.configure('Title.TLabel', font=self.title_font)
        style.configure('Hint.TLabel', foreground='#666666')
        style.configure('Error.TLabel', foreground='#b3261e')
        style.configure('Ok.TLabel', foreground='#1e7b34')

        self._build()
        root.minsize(560, 0)
        # Размер окна — по содержимому (оно растёт, когда раскрывают «Дополнительно»
        # или журнал), запоминаем только положение на экране.
        position = str(self.cfg.get('geometry') or '')
        if re.fullmatch(r'[+-]\d+[+-]\d+', position):
            with contextlib.suppress(tk.TclError):
                root.geometry(position)
        self.frame.bind('<Configure>', self._rewrap)
        root.protocol('WM_DELETE_WINDOW', self.on_close)
        root.after(150, self._pump)
        self._refresh_temp_size()

    # --- построение окна ----------------------------------------------------------

    def _build(self):
        f = ttk.Frame(self.root, padding=(16, 14, 16, 14))
        f.pack(fill='both', expand=True)
        f.columnconfigure(0, weight=1)
        self.frame = f
        row = 0

        ttk.Label(f, text='Ссылка на выпуск').grid(row=row, column=0, sticky='w')
        row += 1
        self.url = tk.StringVar()
        line = ttk.Frame(f)
        line.grid(row=row, column=0, sticky='ew', pady=(2, 0))
        line.columnconfigure(0, weight=1)
        self.url_entry = ttk.Entry(line, textvariable=self.url, width=72)
        self.url_entry.grid(row=0, column=0, sticky='ew')
        self.paste_btn = ttk.Button(line, text='Вставить', command=self.paste_url)
        self.paste_btn.grid(row=0, column=1, padx=(6, 0))
        self.url.trace_add('write', lambda *a: self._schedule_preview())
        row += 1
        self.preview_label = ttk.Label(f, text='Скопируйте ссылку на страницу выпуска с сайта 1tv.ru '
                                               'и вставьте сюда.', style='Hint.TLabel', wraplength=580)
        self.preview_label.grid(row=row, column=0, sticky='w', pady=(4, 10))
        row += 1

        ttk.Label(f, text='Сохранить в папку').grid(row=row, column=0, sticky='w')
        row += 1
        self.folder = tk.StringVar(value=self.cfg.get('output_dir') or str(settings.videos_dir()))
        line = ttk.Frame(f)
        line.grid(row=row, column=0, sticky='ew', pady=(2, 10))
        line.columnconfigure(0, weight=1)
        self.folder_entry = ttk.Entry(line, textvariable=self.folder)
        self.folder_entry.grid(row=0, column=0, sticky='ew')
        self.browse_btn = ttk.Button(line, text='Обзор…', command=self.browse)
        self.browse_btn.grid(row=0, column=1, padx=(6, 0))
        row += 1

        self.adv_btn = ttk.Button(f, style='Toolbutton', command=self.toggle_advanced)
        self.adv_btn.grid(row=row, column=0, sticky='w')
        row += 1
        self.adv = ttk.Frame(f, padding=(12, 6, 0, 4))
        self.adv_row = row
        self._build_advanced(self.adv)
        row += 1

        line = ttk.Frame(f)
        line.grid(row=row, column=0, sticky='ew', pady=(12, 8))
        line.columnconfigure(0, weight=1)
        self.go_btn = ttk.Button(line, text='Скачать', command=self.start_or_stop, width=14)
        self.go_btn.grid(row=0, column=1, sticky='e')
        row += 1

        ttk.Separator(f).grid(row=row, column=0, sticky='ew', pady=(0, 8))
        row += 1
        self.stage_label = ttk.Label(f, text='', style='Title.TLabel')
        self.stage_label.grid(row=row, column=0, sticky='w')
        row += 1
        self.bar = ttk.Progressbar(f, maximum=1000)
        self.bar.grid(row=row, column=0, sticky='ew', pady=(4, 2))
        row += 1
        self.detail_label = ttk.Label(f, text='Готово к загрузке.', style='Hint.TLabel', wraplength=580)
        self.detail_label.grid(row=row, column=0, sticky='w')
        row += 1

        line = ttk.Frame(f)
        line.grid(row=row, column=0, sticky='ew', pady=(8, 0))
        line.columnconfigure(1, weight=1)
        self.open_btn = ttk.Button(line, text='Открыть папку', command=self.open_result_folder)
        self.log_btn = ttk.Button(line, text='Журнал ▸', style='Toolbutton', command=self.toggle_log)
        self.log_btn.grid(row=0, column=2, sticky='e')
        row += 1

        self.log_frame = ttk.Frame(f)
        self.log_row = row
        self.log = tk.Text(self.log_frame, height=10, wrap='word', state='disabled',
                           font='TkFixedFont', relief='flat', borderwidth=1)
        scroll = ttk.Scrollbar(self.log_frame, command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set)
        self.log.pack(side='left', fill='both', expand=True)
        scroll.pack(side='right', fill='y')
        f.rowconfigure(row, weight=1)

        self._show_advanced(self.cfg.get('advanced_open'))

    def _build_advanced(self, a):
        a.columnconfigure(1, weight=1)
        ttk.Label(a, text='Имя файла').grid(row=0, column=0, sticky='w', padx=(0, 10))
        line = ttk.Frame(a)
        line.grid(row=0, column=1, sticky='ew')
        line.columnconfigure(0, weight=1)
        self.name = tk.StringVar()
        self.name_entry = ttk.Entry(line, textvariable=self.name)
        self.name_entry.grid(row=0, column=0, sticky='ew')
        self.suffix_label = ttk.Label(line, text='_1080p.mp4', style='Hint.TLabel')
        self.suffix_label.grid(row=0, column=1, padx=(4, 0))
        self.name_hint = ttk.Label(a, text='Если не заполнено — название выпуска с сайта.',
                                   style='Hint.TLabel', wraplength=480)
        self.name_hint.grid(row=1, column=1, sticky='w', pady=(2, 8))

        ttk.Label(a, text='Качество').grid(row=2, column=0, sticky='w', padx=(0, 10))
        labels = [q[0] for q in QUALITIES]
        current = next((q[0] for q in QUALITIES if q[1] == self.cfg.get('quality')), labels[0])
        self.quality = tk.StringVar(value=current)
        self.quality_box = ttk.Combobox(a, textvariable=self.quality, values=labels,
                                        state='readonly', width=14)
        self.quality_box.grid(row=2, column=1, sticky='w', pady=2)
        self.quality_box.bind('<<ComboboxSelected>>', lambda e: self._schedule_preview(now=True))

        ttk.Label(a, text='Потоки').grid(row=3, column=0, sticky='w', padx=(0, 10))
        threads = str(self.cfg.get('threads') or 'auto')
        self.threads = tk.StringVar(value=threads if threads in THREADS else THREADS[0])
        self.threads_box = ttk.Combobox(a, textvariable=self.threads, values=THREADS,
                                        state='readonly', width=14)
        self.threads_box.grid(row=3, column=1, sticky='w', pady=2)

        self.subs = tk.BooleanVar(value=bool(self.cfg.get('subtitles', True)))
        self.subs_chk = ttk.Checkbutton(a, text='Скачать субтитры (.srt), если есть', variable=self.subs)
        self.subs_chk.grid(row=4, column=0, columnspan=2, sticky='w', pady=(8, 2))
        self.open_after = tk.BooleanVar(value=bool(self.cfg.get('open_folder')))
        ttk.Checkbutton(a, text='Открыть папку, когда загрузка закончится',
                        variable=self.open_after).grid(row=5, column=0, columnspan=2, sticky='w', pady=2)

        self.clean_btn = ttk.Button(a, text='Удалить временные файлы', command=self.clean_temp)
        self.clean_btn.grid(row=6, column=0, columnspan=2, sticky='w', pady=(10, 0))
        ttk.Label(a, text=f'Недокачанные загрузки хранятся в {cache.base_dir()}',
                  style='Hint.TLabel', wraplength=520).grid(row=7, column=0, columnspan=2,
                                                            sticky='w', pady=(2, 0))

    def _rewrap(self, event):
        width = max(300, event.width - 40)
        for label in (self.preview_label, self.detail_label):
            label.configure(wraplength=width)
        self.name_hint.configure(wraplength=max(250, width - 150))

    # --- мелкие действия ----------------------------------------------------------

    def _show_advanced(self, show):
        self.adv_open = bool(show)
        if self.adv_open:
            self.adv.grid(row=self.adv_row, column=0, sticky='ew')
        else:
            self.adv.grid_remove()
        self.adv_btn.configure(text=('▾ ' if self.adv_open else '▸ ') + 'Дополнительно')

    def toggle_advanced(self):
        self._show_advanced(not self.adv_open)

    def toggle_log(self):
        if self.log_frame.winfo_ismapped():
            self.log_frame.grid_remove()
            self.log_btn.configure(text='Журнал ▸')
        else:
            self.log_frame.grid(row=self.log_row, column=0, sticky='nsew', pady=(6, 0))
            self.log_btn.configure(text='Журнал ▾')

    def add_log(self, text):
        self.log.configure(state='normal')
        self.log.insert('end', text + '\n')
        lines = int(self.log.index('end-1c').split('.')[0])
        if lines > LOG_LINES:
            self.log.delete('1.0', f'{lines - LOG_LINES}.0')
        self.log.see('end')
        self.log.configure(state='disabled')

    def paste_url(self):
        with contextlib.suppress(tk.TclError):
            text = self.root.clipboard_get().strip()
            if text:
                self.url.set(text)

    def browse(self):
        start = self.folder.get().strip() or str(settings.videos_dir())
        chosen = filedialog.askdirectory(parent=self.root, initialdir=start if Path(start).is_dir() else None,
                                         title='Куда сохранять видео')
        if chosen:
            self.folder.set(str(Path(chosen)))

    def open_result_folder(self):
        if self.result:
            settings.open_folder(Path(self.result).parent)

    def _quality_key(self):
        return dict(QUALITIES).get(self.quality.get(), 'best')

    def _refresh_temp_size(self):
        def work():
            with contextlib.suppress(Exception):
                total = sum(size for _, _, size, _ in cache.jobs())
                self.events.put(('temp_size', total))
        threading.Thread(target=work, daemon=True).start()

    def clean_temp(self):
        if self.worker and self.worker.is_alive():
            return
        if not messagebox.askyesno(APP_TITLE, 'Удалить временные файлы всех незаконченных загрузок? '
                                   'Их нельзя будет продолжить — только скачать заново.', parent=self.root):
            return
        removed = 0
        for directory, info, size, _ in cache.jobs():
            if cache.remove(directory):
                removed += size
                self.add_log(f'Удалены временные файлы {cache.describe(info, directory)}: {gb(size)}')
        self.detail_label.configure(text=f'Удалено временных файлов: {gb(removed)}.', style='Hint.TLabel')
        self._refresh_temp_size()

    # --- предпросмотр выпуска -------------------------------------------------------

    def _schedule_preview(self, now=False):
        if self.preview_job:
            self.root.after_cancel(self.preview_job)
            self.preview_job = None
        url = self.url.get().strip()
        self.preview = None
        if not url:
            self.preview_label.configure(text='Скопируйте ссылку на страницу выпуска с сайта 1tv.ru '
                                              'и вставьте сюда.', style='Hint.TLabel')
            return
        if not URL_RE.match(url):
            self.preview_label.configure(text='Это не похоже на ссылку на 1tv.ru '
                                              '(нужна ссылка вида https://www.1tv.ru/shows/...).',
                                         style='Error.TLabel')
            return
        self.preview_label.configure(text='Узнаю, что за выпуск…', style='Hint.TLabel')
        self.preview_job = self.root.after(0 if now else PREVIEW_DELAY, self._start_preview)

    def _start_preview(self):
        self.preview_job = None
        key = (self.url.get().strip(), self._quality_key())
        self.preview_for = key

        def work():
            try:
                self.events.put(('preview', key, cli.probe_info(*key)))
            except Exception as e:  # noqa: BLE001
                failure = cli.describe_error(e) if not isinstance(e, cli.Failure) else e
                self.events.put(('preview_error', key, str(failure)))
        threading.Thread(target=work, daemon=True).start()

    def _show_preview(self, info):
        self.preview = info
        parts = [info['title']]
        if info.get('duration'):
            parts.append(duration(info['duration']))
        q = info['quality'] + (f', ~{gb(info["size"])}' if info.get('size') else '')
        parts.append(q)
        self.preview_label.configure(text='  ·  '.join(parts), style='Hint.TLabel')
        self.suffix_label.configure(text=f'_{info["quality"]}.{info["ext"]}')
        self.name_hint.configure(text=f'Если не заполнено: {info["filename"]}')

    # --- загрузка -----------------------------------------------------------------

    def _inputs(self, enabled):
        state = '!disabled' if enabled else 'disabled'
        for w in (self.url_entry, self.paste_btn, self.folder_entry, self.browse_btn, self.name_entry,
                  self.subs_chk, self.clean_btn):
            w.state([state])
        for box in (self.quality_box, self.threads_box):
            box.state(['readonly'] if enabled else ['disabled'])

    def _save_settings(self):
        self.cfg.update({
            'output_dir': self.folder.get().strip() or None,
            'quality': self._quality_key(),
            'threads': self.threads.get() if self.threads.get() != THREADS[0] else 'auto',
            'subtitles': bool(self.subs.get()),
            'open_folder': bool(self.open_after.get()),
            'advanced_open': self.adv_open,
            'geometry': '+%d+%d' % (self.root.winfo_x(), self.root.winfo_y()),
        })
        settings.save(self.cfg)

    def start_or_stop(self):
        if self.worker and self.worker.is_alive():
            self.stop()
        else:
            self.start()

    def start(self):
        url = self.url.get().strip()
        if not URL_RE.match(url):
            messagebox.showwarning(APP_TITLE, 'Вставьте ссылку на страницу выпуска с сайта 1tv.ru.',
                                   parent=self.root)
            return
        folder = Path(self.folder.get().strip() or settings.videos_dir()).expanduser()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            messagebox.showerror(APP_TITLE, f'Не могу создать папку «{folder}»: {e.strerror or e}',
                                 parent=self.root)
            return
        name = self.name.get().strip() or None
        threads = None if self.threads.get() == THREADS[0] else int(self.threads.get())
        try:
            args = cli.make_args(url, output_dir=folder, name=name, quality=self._quality_key(),
                                 no_subs=not self.subs.get(), threads=threads)
        except SystemExit:
            messagebox.showerror(APP_TITLE, 'Неверные параметры загрузки.', parent=self.root)
            return
        self._save_settings()

        self.result = None
        self.open_btn.grid_remove()
        self.cancel = threading.Event()
        self.bar.configure(mode='indeterminate')
        self.bar.start(15)
        self.stage_label.configure(text='Подготовка')
        self.detail_label.configure(text='Запрашиваю сведения о выпуске…', style='Hint.TLabel')
        self.add_log(f'--- {time.strftime("%H:%M:%S")}  {url}')
        self._inputs(False)
        self.go_btn.configure(text='Остановить')
        self.worker = threading.Thread(target=self._run, args=(url, args, self.cancel), daemon=True)
        self.worker.start()

    def _run(self, url, args, cancel):
        reporter = GuiReporter(self.events)
        try:
            ffmpeg, controller, threads, notes = cli.setup_engine(
                args, lambda msg: reporter.message(f'[потоки] {msg}'))
            for note in notes:
                reporter.message(note)
            with awake.keep_awake():
                path = cli.download_one(url, args, ffmpeg, controller, threads, reporter, cancel)
            self.events.put(('done', path, reporter.last_failure))
        except cli.Cancelled:
            self.events.put(('cancelled',))
        except Exception as e:  # noqa: BLE001
            self.events.put(('done', None, str(cli.describe_error(e))))

    def stop(self):
        if not self.cancel or self.cancel.is_set():
            return
        self.cancel.set()
        controller = adaptive.current()
        if controller is not None:
            controller.stop(wait=False)
        self.go_btn.state(['disabled'])
        self.stage_label.configure(text='Останавливаю…')
        self.detail_label.configure(text='Дожидаюсь, пока потоки закончат текущие запросы. '
                                         'Скачанное сохранится.', style='Hint.TLabel')

    def _finish(self):
        self.bar.stop()
        self.bar.configure(mode='determinate')
        self._inputs(True)
        self.go_btn.state(['!disabled'])
        self.go_btn.configure(text='Скачать')
        self._refresh_temp_size()

    # --- события из потоков -------------------------------------------------------

    def _pump(self):
        try:
            while True:
                self._handle(self.events.get_nowait())
        except queue.Empty:
            pass
        if not self.closing:
            self.root.after(150, self._pump)

    def _handle(self, ev):
        kind = ev[0]
        if kind == 'log':
            self.add_log(ev[1])
        elif kind == 'status':
            _, stage, line, fraction = ev
            if self.cancel and self.cancel.is_set():
                return
            self.stage_label.configure(text=STAGES.get(stage, 'Загрузка'))
            if fraction is None:
                if str(self.bar.cget('mode')) != 'indeterminate':
                    self.bar.configure(mode='indeterminate')
                    self.bar.start(15)
            else:
                if str(self.bar.cget('mode')) != 'determinate':
                    self.bar.stop()
                    self.bar.configure(mode='determinate')
                self.bar['value'] = round(fraction * 1000)
            self.detail_label.configure(text=_detail(line), style='Hint.TLabel')
        elif kind == 'stage_done':
            self.add_log(ev[2])
        elif kind == 'done':
            _, path, failure = ev
            self._finish()
            if path:
                self.result = path
                self.bar['value'] = 1000
                self.stage_label.configure(text='Готово')
                self.detail_label.configure(text=str(path), style='Ok.TLabel')
                self.open_btn.grid(row=0, column=0, sticky='w')
                if self.open_after.get():
                    self.open_result_folder()
            else:
                self.bar['value'] = 0
                self.stage_label.configure(text='Не удалось скачать')
                self.detail_label.configure(text=failure or 'Подробности — в журнале.', style='Error.TLabel')
                if not self.log_frame.winfo_ismapped():
                    self.toggle_log()
        elif kind == 'cancelled':
            self._finish()
            self.bar['value'] = 0
            self.stage_label.configure(text='Остановлено')
            self.detail_label.configure(text='Нажмите «Скачать» с той же ссылкой — загрузка продолжится '
                                             'с места остановки.', style='Hint.TLabel')
        elif kind == 'preview':
            if ev[1] == self.preview_for and ev[1][0] == self.url.get().strip():
                self._show_preview(ev[2])
        elif kind == 'preview_error':
            if ev[1] == self.preview_for and ev[1][0] == self.url.get().strip():
                self.preview_label.configure(text=ev[2], style='Error.TLabel')
        elif kind == 'temp_size':
            size = ev[1]
            self.clean_btn.configure(text='Удалить временные файлы' + (f' ({gb(size)})' if size else ''))

    # --- закрытие -----------------------------------------------------------------

    def on_close(self):
        self._save_settings()
        if not (self.worker and self.worker.is_alive()):
            self.root.destroy()
            return
        if not messagebox.askyesno(APP_TITLE, 'Загрузка ещё идёт. Остановить и закрыть программу?\n\n'
                                   'Скачанное сохранится: в следующий раз с той же ссылкой загрузка '
                                   'продолжится с места остановки.', parent=self.root):
            return
        self.closing = True
        self.stop()
        deadline = time.monotonic() + STOP_WAIT

        def wait():
            if not self.worker.is_alive():
                self.root.destroy()
            elif time.monotonic() > deadline:
                os._exit(0)   # какое-то соединение не отпускает — выходим принудительно
            else:
                with contextlib.suppress(queue.Empty):
                    while True:
                        self._handle(self.events.get_nowait())
                self.root.after(200, wait)
        self.root.after(200, wait)


def main():
    if sys.platform == 'win32':
        with contextlib.suppress(Exception):
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)   # чёткий текст на мониторах с масштабом
    root = tk.Tk(className='GolosDownload')   # имя класса окна — для StartupWMClass в .desktop
    App(root)
    with contextlib.suppress(KeyboardInterrupt):   # Ctrl+C в терминале, откуда запущено окно
        root.mainloop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
