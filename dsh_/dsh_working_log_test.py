"""Тесты живого журнала работающих карточек: файл `<сессия>.md`, частота, стойкость к сбою хоста.

Хост подменён — `dsh_session_dialog` из этого слоя; сеть не поднимается, пишется только
в `tmp_path`. Проверяется решение: что попадает в файл, когда карточку не трогать,
что происходит, когда хост на одной карточке молчит.
"""
import os
import time

import pytest

from dsh_ import dsh_working_log
from dsh_.dsh_working_log import dsh_working_log_link, dsh_working_log_write

DIALOG = [{'role': 'user', 'text': 'найди ошибки', 'time': 1_700_000_000_000},
          {'role': 'assistant', 'text': 'ошибок нет', 'time': None}]
ROW = {'session': 's-1', 'title': 'Разбор логов', 'motor': 2,
       'model': {'provider': 'gx10-1', 'model': 'Qwen'}}


@pytest.fixture
def dialog(monkeypatch):
    """ДIALOG по умолчанию; счётчик вызовов и подмену ответов вешают сами тесты."""
    box = {'rows': DIALOG, 'calls': [], 'fail': False}

    def fake(session, count, *, base=None):
        box['calls'].append((session, count, base))
        if box['fail']:
            raise RuntimeError('хост молчит')
        return box['rows']

    monkeypatch.setattr(dsh_working_log, 'dsh_session_dialog', fake)
    return box


def test_link_is_an_osc8_file_link():
    """Видимый текст — OSC 8 ссылкой на `file://`; без обрезаемого хвоста."""
    assert dsh_working_log_link('/tmp/a.md', 'Разбор') == '\x1b]8;;file:///tmp/a.md\x1b\\Разбор\x1b]8;;\x1b\\'


def test_write_makes_markdown_and_returns_paths(tmp_path, dialog):
    """Файл карточки: шапка с мотором и моделью, промпт `▶`, ответ `◀`, путь — наружу."""
    paths = dsh_working_log_write([ROW], str(tmp_path / 'logs'), base='http://host')
    path = paths['s-1']
    assert path == os.path.join(str(tmp_path / 'logs'), 's-1.md')
    text = open(path, encoding='utf-8').read()
    assert text.startswith('# Разбор логов')
    assert 'сессия: `s-1`' in text and 'мотор: 2 · модель: gx10-1/Qwen' in text
    assert '▶ промпт' in text and 'найди ошибки' in text
    assert '◀ ответ' in text and 'ошибок нет' in text
    assert '—' in text          # нет времени у реплики — прочерк вместо часов
    assert dialog['calls'] == [('s-1', dsh_working_log.DSH_WORKING_LOG_COUNT, 'http://host')]
    # временный файл атомарной записи не остаётся
    assert [entry.name for entry in (tmp_path / 'logs').iterdir()] == ['s-1.md']


def test_clock_shows_time_and_a_dash_without_it(tmp_path, dialog):
    """Часы реплики — из миллисекунд; без времени — прочерк."""
    path = dsh_working_log_write([ROW], str(tmp_path))['s-1']
    text = open(path, encoding='utf-8').read()
    expected = time.strftime('%d.%m %H:%M', time.localtime(1_700_000_000_000 / 1000))
    assert f'▶ промпт · {expected}' in text
    assert '◀ ответ · —' in text


def test_dialog_collapse_keeps_the_file_usable(tmp_path, dialog):
    """Пустой диалог — заглушка: файл есть, читать его есть с чего."""
    dialog['rows'] = []
    path = dsh_working_log_write([ROW], str(tmp_path))['s-1']
    assert 'сообщений пока нет' in open(path, encoding='utf-8').read()


def test_sparse_row_falls_back_to_session_and_dashes(tmp_path, dialog):
    """Ни заголовка, ни мотора, ни модели — сессия и прочерки, файл не ломается."""
    path = dsh_working_log_write([{'session': 's-9'}], str(tmp_path))['s-9']
    text = open(path, encoding='utf-8').read()
    assert text.startswith('# s-9')
    assert 'мотор: — · модель: ?/?' in text


def test_rows_without_a_sane_session_are_skipped(tmp_path, dialog):
    """Без сессии и с `/` внутри — не карточка: ни файла, ни пути в ответе."""
    rows = [{'session': ''}, {'session': None}, {'session': 'a/b'}, {}]
    assert dsh_working_log_write(rows, str(tmp_path)) == {}
    assert list(tmp_path.iterdir()) == []


def test_fresh_file_is_not_refetched(tmp_path, dialog):
    """Не чаще `DSH_WORKING_LOG_REFRESH` секунд на карточку: второй проход — без запроса."""
    paths = dsh_working_log_write([ROW], str(tmp_path))
    assert len(dialog['calls']) == 1
    assert dsh_working_log_write([ROW], str(tmp_path)) == paths   # путь отдаётся и для свежего
    assert len(dialog['calls']) == 1
    # срок вышел — файл освежается
    old = time.time() - dsh_working_log.DSH_WORKING_LOG_REFRESH - 10
    os.utime(paths['s-1'], (old, old))
    dsh_working_log_write([ROW], str(tmp_path))
    assert len(dialog['calls']) == 2


def test_host_failure_keeps_previous_file(tmp_path, dialog):
    """Сбой хоста на карточке — файл остаётся прежним, путь всё равно отдаётся."""
    path = dsh_working_log_write([ROW], str(tmp_path))['s-1']
    before = open(path, encoding='utf-8').read()
    old = time.time() - dsh_working_log.DSH_WORKING_LOG_REFRESH - 10
    os.utime(path, (old, old))
    dialog['fail'] = True
    assert dsh_working_log_write([ROW], str(tmp_path)) == {'s-1': path}
    assert open(path, encoding='utf-8').read() == before


def test_first_failure_still_lists_the_path(tmp_path, dialog):
    """Хост не ответил и на первой попытке: файл не создан, но путь в ответе есть."""
    dialog['fail'] = True
    paths = dsh_working_log_write([ROW], str(tmp_path))
    assert set(paths) == {'s-1'}
    assert not os.path.exists(paths['s-1'])
