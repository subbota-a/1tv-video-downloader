"""Загрузка против заглушки: обычный путь, докачка, сбои CDN и сайта, сторожа."""

import pytest
from conftest import free_port

VIDEO = 'Тестовый_выпуск_1080p.mp4'


def done_ok(run, name=VIDEO):
    assert run.result.get('rc') == 0, run
    assert name in run.result['files'], run
    assert run.result['integrity'] is True, run
    assert 'Traceback' not in run.output, run


def test_ok(sandbox):
    run = sandbox.run('cli', 'ok')
    done_ok(run)
    assert '[готово]' in run.output
    assert not list(sandbox.cache.glob('*')), 'временная папка должна удаляться после успеха'


def test_already_downloaded(sandbox):
    done_ok(sandbox.run('cli', 'ok'))
    run = sandbox.run('cli', 'ok')
    assert 'Уже скачано' in run.output, run
    assert run.result['seg_requests'] == 0, run


def test_resume_after_interrupt(sandbox):
    env = {'STUB_PORT': str(free_port())}
    first = sandbox.run('cli', 'paced', env_extra=env, interrupt_after=5)
    assert first.rc != 0 or first.result.get('rc') == 130, first
    jobs = list(sandbox.cache.glob('*'))
    assert len(jobs) == 1 and (jobs[0] / 'info.json').exists(), first
    assert not first.result['files'], 'до окончания в папке назначения ничего не появляется'
    second = sandbox.run('cli', 'paced', env_extra=env)
    done_ok(second)
    assert second.result['seg_requests'] < 20, 'докачка не должна качать всё заново'
    assert not list(sandbox.cache.glob('*'))


def test_ctrl_c_is_quick(sandbox):
    # Сегмент 5 отвечает 404 — потоки сидят в паузах между повторами; Ctrl+C не должен их ждать.
    run = sandbox.run('cli', 'frag404', interrupt_after=8)
    assert run.result.get('rc') == 130, run
    assert run.elapsed < 8 + 4, run
    assert 'KILLED' not in run.output


def test_trickle_reconnects(sandbox):
    run = sandbox.run('cli', 'trickle_1bps')
    done_ok(run)
    assert 'переподключаюсь' in run.output, run


def test_stalled_connection_recovers(sandbox):
    run = sandbox.run('cli', 'stall')
    done_ok(run)
    assert run.result['seg5_requests'] >= 2, run


def test_http_503_retried(sandbox):
    run = sandbox.run('cli', 'burst503')
    done_ok(run)
    assert run.result['seg5_requests'] >= 4, run


def test_head_of_queue_watchdog(sandbox):
    run = sandbox.run('cli', 'head_stuck', '-t', '2', env_extra={'HEAD_MIN_SECONDS': '4'})
    done_ok(run)
    assert 'склейка ждёт его' in run.output, run


def test_overall_speed_watchdog(sandbox):
    env = {'WATCH_AFTER': '4', 'WATCH_MIN_REF': '100000', 'WARMUP': '1'}
    run = sandbox.run('cli', 'slowdown', '--start-threads', '4', '--max-threads', '4',
                      '--measure-window', '3', env_extra=env, interrupt_after=22)
    assert 'Перезапускаю загрузку со свежими ссылками' in run.output, run
    assert 'Traceback' not in run.output, run


def test_copy_to_other_disk_with_subtitles(sandbox):
    run = sandbox.run('cli', 'ok', env_extra={'FORCE_COPY': '1', 'SUBS': '1'})
    done_ok(run)
    assert '[копирование]' in run.output, run
    assert any(name.endswith('.ru.srt') or name.endswith('.ru.vtt') for name in run.result['files']), run
    assert not any(name.endswith('.copying') for name in run.result['files'])


def test_site_title_to_filename(sandbox):
    done_ok(sandbox.run('cli', 'title_symbols'),
            'Поединки_Команда_Аиды_выпуск_от_04_12_2026_финал_2_3_1080p.mp4')


def test_custom_name_used_as_is(sandbox):
    done_ok(sandbox.run('cli', 'ok', '-n', 'Мой выпуск, №1'), 'Мой выпуск, №1_1080p.mp4')


def test_bad_custom_name_refused(sandbox):
    run = sandbox.run('cli', 'ok', '-n', 'плохое/имя')
    assert run.result.get('rc') == 1, run
    assert 'символ «/» недопустим' in run.output, run
    assert run.result['seg_requests'] == 0


@pytest.mark.parametrize('scenario, message', [
    ('api_html', ''),
    ('api_dict', 'формат'),
    ('api_list_of_str', 'данных о видео'),
    ('api_no_sources', 'видеопоток'),
    ('page_without_id', 'не найдено видео'),
    ('wrong_uid', 'однозначно'),
])
def test_broken_site_answers(sandbox, scenario, message):
    run = sandbox.run('cli', scenario, '--attempts', '2')
    assert run.result.get('rc') == 1, run
    assert 'Traceback' not in run.output, run
    assert message.lower() in run.output.lower(), run
    assert not run.result['files']
