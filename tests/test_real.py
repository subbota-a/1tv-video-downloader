"""Проверки на настоящем 1tv.ru: не изменился ли сайт. Видео не качают — только
сведения о выпуске (несколько небольших запросов). Выключены по умолчанию:

    .venv/bin/python -m pytest tests --real      (или ONETV_REAL=1)
"""

import pytest

from onetv_dl import cli

pytestmark = pytest.mark.real

EPISODE = ('https://www.1tv.ru/shows/golos-deti-13/vypuski/'
           'poedinki-komanda-aidy-garifullinoy-i-alekseya-vorobeva-golos-deti-vypusk-ot-04-12-2026')


def test_episode_preview():
    info = cli.probe_info(EPISODE)
    assert 'Голос' in info['title']
    assert info['duration'] and info['duration'] > 3600
    assert info['quality'] == '1080p'
    assert info['size'] and info['size'] > 3 * 2**30


def test_not_a_video_page():
    with pytest.raises(cli.Failure) as e:
        cli.probe_info('https://www.1tv.ru/shows/net-takogo-vypuska-12345')
    assert not e.value.retryable
