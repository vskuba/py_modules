"""Тесты заставы `journal_catch`: выбор кадра, контекст, круг и установка — офлайн.

Никакой базы: `write` — собирающий замыкающий объект. Проверяется решение, а не
обвязка: какой кадр трассировки покажется в строке журнала, что считает
исключением, и ставится ли обработчик ровно один раз.
"""
import logging
import sys
from pathlib import Path
from traceback import FrameSummary

# pytest подсовывает в sys.path каталог этого файла; разворачиваем пути так же,
# как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import journal_.journal_catch as mod
from journal_.journal_catch import (JournalCatch, journal_catch_context,
                                    journal_catch_failed, journal_catch_install,
                                    journal_catch_remove, journal_catch_traceback)

LAYER_FILE = '/home/proj/py_modules/mysql_/mysql_.py'          # общий слой
PROJECT_FILE = '/home/proj/shop/services/sync.py'              # код проекта
LIB_FILE = '/usr/lib/python3.11/site-packages/pymysql/err.py'  # чужая библиотека


@pytest.fixture(autouse=True)
def _no_handler_left():
    """Обработчик процесса — глобальный: тестируем став и снимаем за собой."""
    journal_catch_remove()
    yield
    journal_catch_remove()


def _rec(msg='boom', name='app.module', exc_info=None, sinfo=None,
         level=logging.ERROR, pathname='/srv/project/app/module.py'):
    return logging.LogRecord(name, level, pathname, 11, msg, None, exc_info,
                             func='do_work', sinfo=sinfo)


def _raise_here():
    raise ValueError('inner boom')


def _exc_info():
    try:
        _raise_here()
    except ValueError:
        return sys.exc_info()


# ————— что считается исключением —————

def test_placeholder_exc_info_is_not_a_failure():
    """`logger_exception` вне except даёт `(None, None, None)` — это не ошибка."""
    assert not journal_catch_failed(_rec(exc_info=(None, None, None)))
    assert not journal_catch_failed(_rec())


def test_real_exception_is_a_failure():
    assert journal_catch_failed(_rec(exc_info=_exc_info()))


# ————— трассировка —————

def test_traceback_formatting_keeps_the_exception():
    text = journal_catch_traceback(_rec(exc_info=_exc_info()))
    assert 'ValueError' in text and 'inner boom' in text and '_raise_here' in text


def test_placeholder_exc_info_gives_no_none_traceback():
    """Иначе в журнал легла бы строка `NoneType: None` вместо пустоты."""
    assert journal_catch_traceback(_rec(exc_info=(None, None, None))) == ''


def test_stack_info_is_kept_when_no_exception():
    assert journal_catch_traceback(_rec(sinfo='Stack (most recent call last):\n  x')) == \
        'Stack (most recent call last):\n  x'
    assert journal_catch_traceback(_rec()) == ''


# ————— выбор кадра: проект → слой → библиотека —————

def test_frame_empty_frames_is_none():
    assert mod._frame([]) is None


def test_frame_last_own_wins_over_trailing_library():
    """Последний кадр — `pymysql/err.py`, показать надо строку проекта, что её позвала."""
    frames = [FrameSummary(PROJECT_FILE, 42, 'sync_users'),
              FrameSummary(LIB_FILE, 154, 'raise_mysql_exception')]
    assert mod._frame(frames).filename == PROJECT_FILE


def test_frame_prefers_project_over_layer():
    """Кадр общего слоя (`mysql_.py execute`) одинаков у всех запросов — не показ."""
    frames = [FrameSummary(LAYER_FILE, 111, 'execute'),
              FrameSummary(PROJECT_FILE, 20, 'sync_users')]
    assert mod._frame(frames).filename == PROJECT_FILE
    # порядок внутри «своего» берётся последний, даже если слой стоит позже проекта
    assert mod._frame(list(reversed(frames))).filename == PROJECT_FILE


def test_frame_falls_back_to_layer_then_foreign():
    """Своего нет — берём слой; и только совсем чужое — последний кадр как есть."""
    layer = [FrameSummary(LAYER_FILE, 111, 'execute'),
             FrameSummary('/x/py_modules/logging_/logging_.py', 49, 'logger_exception')]
    assert mod._frame(layer).filename.endswith('logging_.py')
    foreign = [FrameSummary(LIB_FILE, 1, 'a'), FrameSummary('/dist-packages/z.py', 2, 'b')]
    assert mod._frame(foreign).filename == '/dist-packages/z.py'


# ————— контекст —————

def test_context_without_exception_uses_record_fields():
    context = journal_catch_context(_rec())
    assert context['module'] == 'module'
    assert context['func'] == 'do_work'
    assert context['line'] == 11
    assert context['file'] == '/srv/project/app/module.py'
    assert 'trace_id' not in context


def test_context_with_exception_points_at_raise_site():
    """Место берётся из трассировки: поля записи показали бы обёртку, а не провал."""
    context = journal_catch_context(_rec(exc_info=_exc_info()))
    assert Path(context['file']).name == Path(__file__).name
    assert context['func'] == '_raise_here'


def test_context_prefers_project_frame_from_real_traceback():
    """Кадры из живого трассировочного списка: строка проекта важнее кадра теста."""
    try:
        exec(compile('raise ValueError("deep")', PROJECT_FILE, 'exec'), {})
    except ValueError:
        info = sys.exc_info()
    context = journal_catch_context(_rec(exc_info=info))
    assert context['file'] == PROJECT_FILE
    assert context['line'] == 1


def test_context_carries_trace_id_as_text():
    record = _rec()
    record.trace_id = 7
    assert journal_catch_context(record)['trace_id'] == '7'


# ————— emit —————

def test_emit_calls_write_with_full_row():
    rows = []
    handler = JournalCatch('воркер', lambda **kw: rows.append(kw))
    handler.emit(_rec(name='app.sync'))

    [row] = rows
    assert row['source'] == 'воркер'
    assert row['message'] == 'boom'
    assert row['level'] == 'ERROR'
    assert row['logger_name'] == 'app.sync'
    assert row['traceback_text'] == ''
    assert row['context']['func'] == 'do_work'


def test_emit_skips_logger_by_prefix():
    rows = []
    handler = JournalCatch('с', lambda **kw: rows.append(kw), skip=('app.journal',))
    handler.emit(_rec(name='app.journal.writer'))
    handler.emit(_rec(name='app.sync'))
    assert [one['logger_name'] for one in rows] == ['app.sync']


def test_handle_without_logger_does_not_filter_by_level():
    """Фильтр по уровню — не в `emit`: прогоняя запись мимо логгера, обработчик пишет."""
    rows = []
    handler = JournalCatch('с', lambda **kw: rows.append(kw))
    handler.handle(_rec(msg='meh', level=logging.WARNING))
    assert [one['message'] for one in rows] == ['meh']


def test_warning_through_logger_never_reaches_journal():
    """Через настоящий логгер уровень фильтруется: WARNING — не ошибка, строк нет."""
    rows = []
    logger = logging.getLogger('journal_test_levels')
    handler = JournalCatch('с', lambda **kw: rows.append(kw))
    logger.propagate = False
    logger.addHandler(handler)
    try:
        logger.warning('странно, но работаем')
        logger.error('bang')
    finally:
        logger.removeHandler(handler)
    assert [one['message'] for one in rows] == ['bang']


def test_emit_never_raises_out():
    """Записывающий код не должен падать из-за недоступного журнала."""
    def bad_write(**kw):
        raise RuntimeError('base down')

    handler = JournalCatch('с', bad_write)
    handler.emit(_rec())  # handleError печатает в stderr, но не бросает наружу


def test_emit_reentrancy_guard_breaks_the_circle():
    """Неудача записи, пожаловавшаяся в тот же логгер, не зовёт write второй раз."""
    calls = []
    handler = JournalCatch('с', lambda **kw: calls.append(kw))

    def write_and_log(**kw):
        calls.append('write')
        handler.emit(_rec(msg='inner'))  # та же запись изнутри записи

    handler.write = write_and_log
    handler.emit(_rec(msg='outer'))
    assert calls == ['write']
    assert not getattr(mod._busy, 'flag', False)


# ————— установка и снятие —————

def test_install_adds_root_and_detached_only_once():
    root = logging.getLogger()
    detached = logging.getLogger('uvicorn.error')
    connected = logging.getLogger('rq.worker')
    saved = (detached.propagate, connected.propagate)
    try:
        detached.propagate, connected.propagate = False, True
        handler = journal_catch_install('сервер', write=lambda **kw: None)
        assert handler is not None
        assert handler in root.handlers
        assert handler in detached.handlers
        assert handler not in connected.handlers  # до корня доходит сам — не задвоить

        assert journal_catch_install('сервер', write=lambda **kw: None) is None
        assert root.handlers.count(handler) == 1
    finally:
        journal_catch_remove()
        detached.propagate, connected.propagate = saved

    assert handler not in root.handlers
    assert handler not in detached.handlers


def test_remove_without_install_is_silent():
    journal_catch_remove()


def test_end_to_end_error_lands_in_journal_once():
    """Через настоящий логгер: `error` — одна строка журнала, `warning` — ни одной."""
    rows = []
    journal_catch_install('тест', write=lambda **kw: rows.append(kw))

    logging.getLogger('app.sync').error('boom %s', 'end')
    logging.getLogger('app.sync').warning('странно, но работаем')

    assert [one['message'] for one in rows] == ['boom end']
    assert rows[0]['level'] == 'ERROR'
    assert rows[0]['source'] == 'тест'
