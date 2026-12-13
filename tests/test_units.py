"""Быстрые проверки без сети и заглушки."""

import struct

from onetv_dl import cache, cli, icon, progress, settings


def test_same_page_same_cache_key():
    a = 'https://www.1tv.ru/shows/golos/vypusk-1/?utm=x#top'
    b = 'http://1tv.ru/shows/golos/vypusk-1'
    assert cache.normalize_url(a) == cache.normalize_url(b) == '1tv.ru/shows/golos/vypusk-1'
    assert cache.key(a, 'best') == cache.key(b, 'best')
    assert cache.key(a, 'best') != cache.key(a, '720')


def test_cache_in_xdg_dir(sandbox):
    assert cache.base_dir() == sandbox.cache


def test_site_filename():
    assert cli.site_filename('Поединки. Голос. Дети — выпуск от\xa004.12.2026', 'x') == \
        'Поединки_Голос_Дети_выпуск_от_04_12_2026'
    assert cli.site_filename('a__b  c-d', 'x') == 'a_b_c-d'
    assert cli.site_filename('!!!', 'запас') == 'запас'


def test_formats():
    assert progress.gb(350 * 2**20) == '350 МБ'
    assert progress.gb(int(6.2 * 2**30)) == '6,2 ГБ'
    assert progress.speed(512 * 1024) == '512 КБ/с'
    assert progress.speed(int(2.5 * 2**20)) == '2,5 МБ/с'
    assert progress.duration(65) == '1:05'
    assert progress.duration(6343) == '1:45:43'
    assert progress.eta(None, 10) == '—'
    assert progress.eta(100, 10) == '~0:10'


def test_rate_window():
    r = progress.Rate(window=10)
    r.add(0, now=0)
    assert r.get() is None
    for t in range(1, 31):
        r.add(t * 100, now=t)
    assert abs(r.get() - 100) < 1e-9


def test_settings_roundtrip(sandbox):
    assert settings.settings_file().is_relative_to(sandbox.path)
    cfg = settings.load()
    assert cfg['quality'] == 'best'
    cfg['quality'] = '720'
    settings.save(cfg)
    assert settings.load()['quality'] == '720'


def test_icon_files():
    png = icon.png_bytes(64)
    assert png.startswith(b'\x89PNG\r\n\x1a\n')
    ico = icon.ico_bytes()
    reserved, kind, count = struct.unpack('<HHH', ico[:6])
    assert (reserved, kind, count) == (0, 1, 4)
