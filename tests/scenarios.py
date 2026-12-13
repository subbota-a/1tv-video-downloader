"""Сценарии поведения заглушки: что ломается и как. Имя сценария → настройка Stub."""

import time

from stub import N_SEG, Stub, seg_bytes, segment


def _seg_hook(fn):
    """hook только для сегментов: fn(h, i, n) → True, если обработал."""
    def hook(h, path, n):
        if path.startswith('/seg/'):
            return fn(h, segment(path), n)
        return False
    return hook


def ok(stub):
    pass


def paced(stub):
    # Все сегменты по 150 КБ/с — загрузка идёт несколько секунд, видно прогресс.
    stub.hook = _seg_hook(lambda h, i, n: Stub.serve_rate(h, seg_bytes(i), 150 * 1024))


def subs(stub):
    stub.subs = True


def title_symbols(stub):
    stub.title = 'Поединки. Команда Аиды: выпуск от 04.12.2026 (финал) — 2/3'


def trickle_1bps(stub):
    # Сегмент 5 при первом запросе: 100 КБ быстро, затем 1 байт в секунду.
    def fn(h, i, n):
        if i != 5 or n != 1:
            return False
        body = seg_bytes(5)
        h.send_response(200)
        h.send_header('Content-Type', 'video/mp2t')
        h.send_header('Content-Length', str(len(body)))
        h.end_headers()
        h.wfile.write(body[:100 * 1024])
        h.wfile.flush()
        for k in range(100 * 1024, len(body)):
            time.sleep(1)
            h.wfile.write(body[k:k + 1])
            h.wfile.flush()
        return True
    stub.hook = _seg_hook(fn)


def stall(stub):
    # Сегмент 5 при первом запросе отдаёт половину и замолкает.
    def fn(h, i, n):
        if i != 5 or n != 1:
            return False
        body = seg_bytes(5)
        h.send_response(200)
        h.send_header('Content-Type', 'video/mp2t')
        h.send_header('Content-Length', str(len(body)))
        h.end_headers()
        h.wfile.write(body[:len(body) // 2])
        h.wfile.flush()
        time.sleep(60)
        return True
    stub.hook = _seg_hook(fn)


def burst503(stub):
    # Первые три запроса сегмента 5 — 503.
    stub.hook = _seg_hook(lambda h, i, n: Stub.send(h, 'busy', 'text/plain', 503)
                          if i == 5 and n <= 3 else False)


def frag404(stub):
    # Сегмента 5 нет совсем.
    stub.hook = _seg_hook(lambda h, i, n: Stub.send(h, 'no', 'text/plain', 404) if i == 5 else False)


def head_stuck(stub):
    # Сегмент 3 при первом запросе идёт 3 КБ/с (выше порога 512 Б/с), остальные — 300 КБ/с.
    stub.hook = _seg_hook(lambda h, i, n: Stub.serve_rate(
        h, seg_bytes(i), 3 * 1024 if (i == 3 and n == 1) else 300 * 1024, 1024))


def slowdown(stub):
    # Сегменты 0–7 по 200 КБ/с, дальше по 5 КБ/с: общая скорость падает в разы.
    stub.hook = _seg_hook(lambda h, i, n: Stub.serve_rate(
        h, seg_bytes(i), 200 * 1024 if i < 8 else 5 * 1024, 1024))


# --- сломанные ответы сайта -------------------------------------------------------

def api_html(stub):
    stub.materials = '<html>Сервис недоступен</html>'


def api_dict(stub):
    stub.materials = {'error': 'oops'}


def api_list_of_str(stub):
    stub.materials = ['a', 'b']


def api_no_sources(stub):
    m = stub.materials_json()
    m[0]['sources'] = []
    stub.materials = m


def page_without_id(stub):
    stub.page = '<html><head><title>Нет видео</title></head><body>пусто</body></html>'


def wrong_uid(stub):
    # На странице только запасной "uid", а API возвращает другой ролик.
    stub.page = '<html><body><script>{"uid":999}</script></body></html>'


assert N_SEG >= 10
