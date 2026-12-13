"""Локальная заглушка «1tv + CDN» для тестов.

Отдаёт страницу выпуска, video_materials.json, HLS (master + media) из N_SEG
сегментов и субтитры. Поведение отдельных запросов меняет сценарий
(tests/scenarios.py): hook(handler, path, n) получает каждый запрос и номер
этого запроса к данному пути; если вернул True — запрос обработан им.
"""

import json
import random
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

N_SEG = 20
SEG_SIZE = 256 * 1024
VIDEO_ID = 123
VTT = 'WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nПривет\n'


def seg_bytes(i):
    r = random.Random(i)
    head = b'\x47' + f'SEG{i:05d}'.encode()
    return head + r.randbytes(SEG_SIZE - len(head))


def expected_video():
    return b''.join(seg_bytes(i) for i in range(N_SEG))


class Stub:
    def __init__(self, port=0):
        self.title = 'Тестовый выпуск'
        self.subs = False
        self.hook = None
        self.materials = None      # подменить ответ API целиком (объект или строка)
        self.page = None           # подменить страницу
        self.counts = {}
        self.lock = threading.Lock()
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *a):
                pass

            def do_GET(self):
                path = urlparse(self.path).path
                with stub.lock:
                    n = stub.counts[path] = stub.counts.get(path, 0) + 1
                try:
                    if stub.hook and stub.hook(self, path, n):
                        return
                    stub.default(self, path)
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
        self.server.daemon_threads = True
        self.server.handle_error = lambda *a: None
        self.base = f'http://127.0.0.1:{self.server.server_address[1]}'
        self.url = self.base + '/page/test'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    # --- ответы по умолчанию ----------------------------------------------------

    @staticmethod
    def send(h, body, ctype, code=200):
        if isinstance(body, str):
            body = body.encode()
        h.send_response(code)
        h.send_header('Content-Type', ctype)
        h.send_header('Content-Length', str(len(body)))
        h.end_headers()
        h.wfile.write(body)
        return True

    @staticmethod
    def serve_rate(h, body, rate, chunk=8192):
        """Отдаёт тело со скоростью rate байт/с (None — сразу)."""
        h.send_response(200)
        h.send_header('Content-Type', 'video/mp2t')
        h.send_header('Content-Length', str(len(body)))
        h.end_headers()
        for i in range(0, len(body), chunk):
            h.wfile.write(body[i:i + chunk])
            h.wfile.flush()
            if rate:
                time.sleep(len(body[i:i + chunk]) / rate)
        return True

    def materials_json(self):
        return [{
            'uid': VIDEO_ID, 'title': self.title, 'duration': 200,
            'sources': [{'type': 'application/x-mpegURL', 'src': self.base + '/master.m3u8'}],
            'sources_subtitles': ({'src': self.base + '/subs.vtt', 'track': 'ru', 'label': 'Русский'}
                                  if self.subs else {}),
        }]

    def default(self, h, path):
        if path.startswith('/page/'):
            page = self.page or ('<html><head><meta property="og:title" content="Тестовый выпуск">'
                                 f'<meta property="ya:ovs:content_id" content="{VIDEO_ID}:12"></head>'
                                 '<body>x</body></html>')
            return self.send(h, page, 'text/html; charset=utf-8')
        if path == '/video_materials.json':
            body = self.materials if self.materials is not None else self.materials_json()
            if not isinstance(body, str):
                body = json.dumps(body, ensure_ascii=False)
            return self.send(h, body, 'application/json')
        if path == '/master.m3u8':
            return self.send(h, '#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1920x1080\n'
                                '/media1080.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=1280x720\n'
                                '/media1080.m3u8\n', 'application/vnd.apple.mpegurl')
        if path == '/media1080.m3u8':
            lines = ['#EXTM3U', '#EXT-X-VERSION:3', '#EXT-X-TARGETDURATION:10',
                     '#EXT-X-MEDIA-SEQUENCE:0', '#EXT-X-PLAYLIST-TYPE:VOD']
            for i in range(N_SEG):
                lines += ['#EXTINF:10.0,', f'/seg/{i}.ts']
            lines.append('#EXT-X-ENDLIST')
            return self.send(h, '\n'.join(lines) + '\n', 'application/vnd.apple.mpegurl')
        if path.startswith('/seg/'):
            return self.serve_rate(h, seg_bytes(segment(path)), None)
        if path == '/subs.vtt':
            return self.send(h, VTT, 'text/vtt; charset=utf-8')
        return self.send(h, 'not found', 'text/plain', 404)

    def seg_requests(self):
        return sum(v for k, v in self.counts.items() if k.startswith('/seg/'))


def segment(path):
    """/seg/7.ts → 7."""
    return int(path.rsplit('/', 1)[1].split('.')[0])
