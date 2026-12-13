"""Окно программы против заглушки: предпросмотр, загрузка, остановка.

Нужен графический сеанс; без него тесты пропускаются.
"""

import pytest
from conftest import has_display

pytest.importorskip('tkinter')
pytestmark = pytest.mark.skipif(not has_display(), reason='нет графического сеанса')


def test_window_downloads(sandbox):
    run = sandbox.run('gui', 'paced', 'full')
    r = run.result
    assert r.get('state') == 'Готово', run
    assert 'Тестовый выпуск' in (r.get('preview') or ''), run
    assert 'Загрузка' in r.get('stages', []), run
    assert r['integrity'] is True, run
    assert r['result'] and r['result'].endswith('Тестовый_выпуск_1080p.mp4'), run


def test_window_stop_keeps_partial(sandbox):
    run = sandbox.run('gui', 'paced', 'stop')
    r = run.result
    assert r.get('state') == 'Остановлено', run
    assert not r['files'], run
    assert len(list(sandbox.cache.glob('*'))) == 1, 'временные файлы для докачки должны остаться'
