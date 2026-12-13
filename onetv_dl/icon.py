"""Значок программы, нарисованный кодом: синий скруглённый квадрат со стрелкой вниз.

Без внешних файлов и библиотек: из него получаются значок окна (tkinter),
PNG для .desktop и ICO для ярлыка Windows (PNG внутри ICO, Windows Vista+).
"""

import struct
import zlib

BG = (37, 99, 175)
FG = (255, 255, 255)
_SS = 4  # подвыборок на пиксель по каждой оси (сглаживание)


def _inside_bg(x, y):
    r = 0.2
    cx = min(max(x, r), 1 - r)
    cy = min(max(y, r), 1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def _inside_arrow(x, y):
    if abs(x - 0.5) <= 0.08 and 0.18 <= y <= 0.5:          # стержень
        return True
    if 0.42 <= y <= 0.68 and abs(x - 0.5) <= 0.27 * (0.68 - y) / 0.26:  # наконечник
        return True
    return 0.76 <= y <= 0.84 and abs(x - 0.5) <= 0.29        # «полка»


def pixels(size):
    """Строки пикселей (r, g, b, a)."""
    rows = []
    n = _SS * _SS
    for py in range(size):
        row = []
        for px in range(size):
            bg = fg = 0
            for sy in range(_SS):
                for sx in range(_SS):
                    x = (px + (sx + 0.5) / _SS) / size
                    y = (py + (sy + 0.5) / _SS) / size
                    if _inside_bg(x, y):
                        bg += 1
                        if _inside_arrow(x, y):
                            fg += 1
            if not bg:
                row.append((0, 0, 0, 0))
                continue
            t = fg / bg
            color = tuple(round(BG[i] + (FG[i] - BG[i]) * t) for i in range(3))
            row.append((*color, round(255 * bg / n)))
        rows.append(row)
    return rows


def png_bytes(size):
    raw = b''.join(b'\x00' + bytes(c for p in row for c in p) for row in pixels(size))

    def chunk(kind, data):
        return (struct.pack('>I', len(data)) + kind + data
                + struct.pack('>I', zlib.crc32(kind + data) & 0xFFFFFFFF))
    return (b'\x89PNG\r\n\x1a\n'
            + chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 6, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b''))


def ico_bytes(sizes=(16, 32, 48, 256)):
    images = [png_bytes(s) for s in sizes]
    header = struct.pack('<HHH', 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = b''
    for s, data in zip(sizes, images):
        entries += struct.pack('<BBBBHHII', s % 256, s % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return header + entries + b''.join(images)


def photo(master, size=32):
    """tkinter.PhotoImage со значком (прозрачные пиксели — через фон окна не нужны)."""
    import tkinter as tk
    img = tk.PhotoImage(master=master, width=size, height=size)
    for y, row in enumerate(pixels(size)):
        for x, (r, g, b, a) in enumerate(row):
            if a >= 128:
                img.put(f'#{r:02x}{g:02x}{b:02x}', (x, y))
    return img
