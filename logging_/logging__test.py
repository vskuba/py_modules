"""Тесты `logging_/logging_.py`: метка trace_id, обрезка, инициализация файла, хуки httpx.

Офлайн и герметично: конфиг подменён, файл журнала — только в `tmp_path`, сеть не
нужна — хуки проверяются на живых объектах `httpx.Request`/`httpx.Response` без
транспорта. Root-логгер после каждого теста возвращается к исходному состоянию.
"""
import asyncio
import json
import logging
import sys
import time
import uuid
from logging.handlers import RotatingFileHandler
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import logging_` спотыкается
# о соседний `logging_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx
import pytest

import logging_.logging_ as lg


@pytest.fixture()
def root_logger_restored():
    """Вернуть root-логгер к прежнему виду: init добавляет обработчики и меняет уровень."""
    root = logging.getLogger()
    saved_handlers = root.handlers[:]
    saved_level = root.level
    yield root
    for handler in root.handlers[:]:
        if handler not in saved_handlers:
            handler.close()
            root.removeHandler(handler)
    root.setLevel(saved_level)


@pytest.fixture()
def tmp_log_dir(tmp_path, monkeypatch):
    """`config_get` подменён: `logging_init` обязан писать только в tmp_path."""
    monkeypatch.setattr(lg, 'config_get', lambda key, default='': {
        'data_dir': str(tmp_path / 'data'),
        'log_dir': 'log',
    }.get(key, default))
    return tmp_path


@pytest.fixture()
def fixed_trace_id(monkeypatch):
    """Метка фиксирована: её генератор — отдельный тест, здесь сверяем перенос в запись."""
    monkeypatch.setattr(lg, 'trace_id', 'trace-fixed')


# ————— logger_info / trace_id —————

def test_logger_info_truncates_long_message_and_tags_trace_id(caplog, fixed_trace_id):
    """Сообщение длиннее 50 000 символов обрезается, метка лежит в той же записи."""
    caplog.set_level(logging.INFO)
    lg.logger_info('a' * 60000)
    [record] = caplog.records
    assert len(record.getMessage()) == 50000
    assert record.trace_id == 'trace-fixed'


def test_logger_info_extra_fields_land_on_record(caplog, fixed_trace_id):
    """`**kwargs` уходят в запись целыми значениями, текст сообщения не тронут."""
    caplog.set_level(logging.INFO)
    lg.logger_info('запрос', status=200, body={'ok': True})
    [record] = caplog.records
    assert record.getMessage() == 'запрос'
    assert record.status == 200
    assert record.body == {'ok': True}


def test_logger_reset_trace_id_makes_new_uuid4(monkeypatch, caplog):
    """Сброс ставит новый uuid4, и `logger_info` сразу пишет под ним."""
    monkeypatch.setattr(lg, 'trace_id', 'trace-old')
    caplog.set_level(logging.INFO)
    lg.logger_reset_trace_id()
    assert lg.trace_id != 'trace-old'
    assert uuid.UUID(lg.trace_id).version == 4
    lg.logger_info('после сброса')
    assert caplog.records[-1].trace_id == lg.trace_id


# ————— logger_exception —————

def test_logger_exception_uses_current_exception(caplog, fixed_trace_id):
    """Вызов из-под except: запись ERROR с тем самым исключением и extra-полем."""
    caplog.set_level(logging.INFO)
    err = ValueError('точная причина')
    try:
        raise err
    except ValueError:
        lg.logger_exception('упало', where='тут')
    [record] = caplog.records
    assert record.levelname == 'ERROR'
    assert record.exc_info[1] is err
    assert record.where == 'тут'


def test_logger_exception_uses_explicit_exc_from_gather(caplog, fixed_trace_id):
    """Исключение можно передать явно — например приехавшее из `asyncio.gather`."""
    caplog.set_level(logging.INFO)
    err = RuntimeError('из gather')
    lg.logger_exception('задача упала', exc=err)
    [record] = caplog.records
    assert record.exc_info[1] is err


def test_logger_exception_outside_except_has_no_traceback(caplog, fixed_trace_id):
    """Вне except вызов законен и пишется без трейсбека: в выводе нет стека."""
    caplog.set_level(logging.INFO)
    lg.logger_exception('просто строка')
    [record] = caplog.records
    assert record.levelname == 'ERROR'
    assert not record.exc_info or record.exc_info[0] is None
    assert 'Traceback' not in caplog.text


# ————— _logging_filename_get / logging_init —————

def test_logging_filename_get_joins_config_and_creates_dir(tmp_log_dir):
    """Файл собирается из data_dir/log_dir, каталог по пути создаётся заранее."""
    filename = lg._logging_filename_get()
    assert filename == str(tmp_log_dir / 'data' / 'log' / 'app.log')
    assert (tmp_log_dir / 'data' / 'log').is_dir()


def test_logging_init_writes_json_with_severity_trace_and_extra(tmp_log_dir, root_logger_restored,
                                                                fixed_trace_id):
    """Файловый дубль — JSON-строки: severity вместо levelname, метка и extra-поля внутри."""
    lg.logging_init()
    lg.logger_info('привет', field='значение')
    for handler in logging.getLogger().handlers:
        handler.flush()
    lines = (tmp_log_dir / 'data' / 'log' / 'app.log').read_text(encoding='utf-8').splitlines()
    record = json.loads(lines[-1])
    assert record['message'] == 'привет'
    assert record['severity'] == 'INFO'
    assert record['field'] == 'значение'
    assert record['trace_id'] == 'trace-fixed'
    assert 'timestamp' in record
    assert 'значение' in lines[-1]  # json_ensure_ascii=False: кириллица в файл уходит как есть


def test_logging_init_keeps_flat_copy_in_stdout_without_extra(tmp_log_dir, root_logger_restored,
                                                             capsys):
    """Плоский дубль в stdout: сообщение видно, extra-поля — только в файле."""
    lg.logging_init()
    lg.logger_info('плоско видно', hidden='только в файле')
    out = capsys.readouterr().out
    assert 'плоско видно' in out
    assert 'только в файле' not in out


def test_logging_init_mutes_httpx_and_sets_library_levels(tmp_log_dir, root_logger_restored):
    """httpx/httpcore — WARNING: на INFO их строка несёт адрес, а у Telegram токен в пути."""
    lg.logging_init()
    assert logging.getLogger('httpx').level == logging.WARNING
    assert logging.getLogger('httpcore').level == logging.WARNING
    assert logging.getLogger('urllib3').level == logging.INFO
    assert logging.getLogger().level == logging.INFO


def test_logging_init_adds_handlers_on_second_call(tmp_log_dir, root_logger_restored):
    """Задокументированное поведение: обработчики добавляются, а не заменяются."""
    lg.logging_init()
    lg.logging_init()
    assert sum(isinstance(h, RotatingFileHandler)
               for h in logging.getLogger().handlers) == 2


def test_logging_init_rotates_file_at_10mb_with_seven_backups(tmp_log_dir, root_logger_restored):
    """Ротация файла: 10 МБ на кусок, семь запасных — как обещано в докстринге."""
    lg.logging_init()
    handler = [h for h in logging.getLogger().handlers if isinstance(h, RotatingFileHandler)][-1]
    assert handler.maxBytes == 10 * 1024 * 1024
    assert handler.backupCount == 7
    assert handler.baseFilename == str(tmp_log_dir / 'data' / 'log' / 'app.log')


# ————— хуки httpx (без сети, на живых объектах httpx) —————

def test_log_request_body_stamps_datetime_and_logs_request(caplog, fixed_trace_id):
    """Хук метит запрос текущим временем и пишет метод, адрес, тело и заголовки."""
    caplog.set_level(logging.INFO)
    request = httpx.Request('POST', 'https://example.com/bot123/send', json={'k': 'v'})
    asyncio.run(lg.log_request_body(request))
    assert abs(int(request.headers['Datetime']) - time.time()) < 5
    [record] = caplog.records
    assert 'POST https://example.com/bot123/send' in record.getMessage()
    assert '"k"' in record.body and '"v"' in record.body
    assert 'datetime' in {k.lower() for k in record.headers}


def test_log_response_body_logs_status_body_and_duration(caplog, fixed_trace_id):
    """Ответ 200: галочка, статус, тело и длительность по заголовку Datetime запроса."""
    caplog.set_level(logging.INFO)
    request = httpx.Request('GET', 'https://example.com/x')
    request.headers['Datetime'] = str(int(time.time()) - 2)
    response = httpx.Response(200, request=request, content=b'ok')
    asyncio.run(lg.log_response_body(response))
    [record] = caplog.records
    assert '✅ HTTP Response: 200' in record.getMessage()
    assert 'время запроса' in record.getMessage()
    assert 1.5 < record.duration < 3
    assert record.body == 'ok'


def test_log_response_body_without_datetime_hook_has_no_duration(caplog, fixed_trace_id):
    """Без парного `log_request_body` длительности нет; статус ≠ 200 — предупреждающая иконка."""
    caplog.set_level(logging.INFO)
    request = httpx.Request('GET', 'https://example.com/x')
    response = httpx.Response(500, request=request, content=b'boom')
    asyncio.run(lg.log_response_body(response))
    [record] = caplog.records
    assert '⚠️' in record.getMessage()
    assert 'время запроса' not in record.getMessage()
    assert record.duration is None


def _pydantic_request(messages):
    return httpx.Request('POST', 'https://api.example/v1',
                         headers={'user-agent': 'pydantic-ai/0.4'},
                         content=json.dumps({'messages': messages}).encode())


def test_log_response_body_pydantic_ai_logs_dialog_and_tokens(caplog, fixed_trace_id):
    """Запрос от pydantic-ai: в журнал ложится переписка ролями и счётчик total_tokens."""
    caplog.set_level(logging.INFO)
    request = _pydantic_request([
        {'role': 'user', 'content': 'привет'},
        {'role': 'tool', 'content': '42'},
        {'role': 'assistant', 'content': '', 'tool_calls': [
            {'function': {'name': 'get_x', 'arguments': '{"q": 1}'}}]},
    ])
    response = httpx.Response(200, request=request, content=json.dumps({
        'choices': [{'message': {'role': 'assistant', 'content': 'готово'}}],
        'usage': {'total_tokens': 17}}).encode())
    asyncio.run(lg.log_response_body(response))
    # Записи: сначала строка об ответе, затем запись с диалогом.
    assert len(caplog.records) == 2
    text = caplog.records[1].getMessage()
    assert 'total_tokens: 17' in text
    assert '👤: привет' in text
    assert '🔧: 42' in text
    assert '🔧 get_x -> ({"q": 1})' in text
    assert '🧠: готово' in text


@pytest.mark.xfail(strict=True, reason='BUG: заголовок «Текущая история общения» склеивается '
                                       'литералом с переводом строки до вызова — целиком '
                                       'становится разделителем join и в начало записи не попадает')
def test_pydantic_dialog_message_opens_with_history_title(caplog, fixed_trace_id):
    """Диалог обязан начинаться заголовком; сейчас он тонет между репликами (см. reason)."""
    caplog.set_level(logging.INFO)
    request = _pydantic_request([{'role': 'user', 'content': 'раз'},
                                 {'role': 'assistant', 'content': 'два'}])
    response = httpx.Response(200, request=request, content=b'{}')
    asyncio.run(lg.log_response_body(response))
    text = caplog.records[-1].getMessage()
    assert text.startswith('👤-🧠')
    assert '👤: раз' in text and '🧠: два' in text


def test_log_response_body_pydantic_ai_non_json_response_keeps_dialog(caplog, fixed_trace_id):
    """Ответ не JSON (шлюз/сеть): без падения, диалог остаётся репликами из запроса."""
    caplog.set_level(logging.INFO)
    request = _pydantic_request([{'role': 'user', 'content': 'раз'}])
    response = httpx.Response(502, request=request, content=b'<html>bad gateway</html>')
    asyncio.run(lg.log_response_body(response))
    assert len(caplog.records) == 2
    assert '👤: раз' in caplog.records[1].getMessage()


def test_log_response_body_plain_user_agent_no_dialog(caplog, fixed_trace_id):
    """Обычный клиент (не LLM): одна запись об ответе, диалога в журнале нет."""
    caplog.set_level(logging.INFO)
    request = httpx.Request('GET', 'https://example.com/x', headers={'user-agent': 'curl/8'})
    response = httpx.Response(200, request=request, content=b'ok')
    asyncio.run(lg.log_response_body(response))
    assert len(caplog.records) == 1
    assert 'HTTP Response: 200' in caplog.records[0].getMessage()
