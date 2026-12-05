"""Тесты сторожа `http_watch`: точка пути, строка-проба, отказ как часть ответа — офлайн.

сеть подставная: `urllib.request.urlopen` меняется на заглушку, живых запросов нет.
CLI прогоняется в процессе через `runpy` с тем же mock'ом — разбор аргументов,
`--format` и коды возврата проверяются по-настоящему.
"""
import json
import runpy
import sys
import urllib.error
import urllib.request

import pytest

from http_.http_watch import HTTP_WATCH_TIMEOUT, _dig, _probe, http_watch


# ————— заглушка сети —————

class _Resp:
    """Ответ-подделка: контент битами, контекст-менеджер как у urlopen."""

    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _fake_urlopen(payload=b'{}', exc=None, capture=None):
    """urlopen-подделка: отдаёт `payload` или бросает `exc`; в `capture` кладёт (req, timeout)."""
    def fake(req, timeout=None):
        if capture is not None:
            capture.append((req, timeout))
        if exc is not None:
            raise exc
        return _Resp(payload)
    return fake


def _run_cli(monkeypatch, capsys, argv, payload=b'{}', exc=None):
    """CLI модуля в этом процессе: argv, mock-сеть; возвращает (код выхода, stdout)."""
    capture = []
    monkeypatch.setattr(sys, 'argv', ['http_.http_watch', *argv])
    # модуль уже импортирован в шапке файла — убрать из sys.modules, иначе runpy предупреждает
    monkeypatch.delitem(sys.modules, 'http_.http_watch', raising=False)
    monkeypatch.setattr(urllib.request, 'urlopen', _fake_urlopen(payload, exc, capture))
    with pytest.raises(SystemExit) as ei:
        runpy.run_module('http_.http_watch', run_name='__main__')
    return ei.value.code, capsys.readouterr().out, capture


# ————— точка пути (_dig) —————

def test_dig_nested_dict_path():
    """`data.intent.status` — спуск по вложенным словарям до значения."""
    body = {'data': {'intent': {'status': 'paid'}}}
    assert _dig(body, 'data.intent.status') == 'paid'


def test_dig_list_index_including_negative():
    """Индекс списка числом: `items.0.state` и `items.-1.state` (с конца)."""
    body = {'items': [{'state': 'new'}, {'state': 'done'}]}
    assert _dig(body, 'items.0.state') == 'new'
    assert _dig(body, 'items.-1.state') == 'done'


def test_dig_index_out_of_range_is_none_not_exception():
    """Индекс за краем списка — None, а не IndexError: отказ не должен ронять круг сторожа."""
    assert _dig({'items': [1, 2]}, 'items.5') is None
    assert _dig({'items': [1, 2]}, 'items.-5') is None
    assert _dig([], '0') is None


def test_dig_non_numeric_key_on_list_is_none():
    """Не-число там, где список, — None вместо ValueError от int()."""
    assert _dig({'items': [{'state': 'new'}]}, 'items.name') is None


def test_dig_missing_key_is_none():
    """Поля нет — None; пустая строка и None как field — весь ответ целиком."""
    assert _dig({'a': 1}, 'b') is None
    assert _dig({'a': 1}, 'a.b') is None       # спуск сквозь скаляр
    assert _dig({'a': 1}, '') == {'a': 1}
    assert _dig({'a': 1}, None) == {'a': 1}


def test_dig_numeric_key_of_dict_is_not_list_index():
    """Словарь — не список: ключ `0` как строка ищется как строка, int-ключ не находится."""
    assert _dig({'0': 'zero'}, '0') == 'zero'
    assert _dig({0: 'zero'}, '0') is None


# ————— строка-проба (_probe) —————

def test_probe_without_field_is_plain_command():
    """Без field проба — просто модуль с URL и `--format value`."""
    assert _probe('https://x.example/api', None) == \
        'python -m http_.http_watch https://x.example/api --format value'


def test_probe_with_field_carries_the_flag():
    """С полем проба повторяет его дословно — сторож исполняет строку как есть."""
    assert _probe('https://x.example/api', 'data.intent.status') == (
        'python -m http_.http_watch https://x.example/api '
        '--field data.intent.status --format value')


# ————— проба значения (http_watch) —————

def test_watch_success_returns_value_and_probe(monkeypatch):
    """Удачный ответ: значение по пути, проба, без поля 'error'; timeout — по умолчанию."""
    capture = []
    monkeypatch.setattr(urllib.request, 'urlopen', _fake_urlopen(
        json.dumps({'data': {'status': 'paid'}}).encode(), capture=capture))
    out = http_watch('https://x.example/api', 'data.status')
    assert out == {'value_of': 'paid',
                   'probe': 'python -m http_.http_watch https://x.example/api '
                            '--field data.status --format value'}
    [(req, timeout)] = capture
    assert req.full_url == 'https://x.example/api'
    assert timeout == HTTP_WATCH_TIMEOUT
    assert req.headers['Accept'] == 'application/json'


def test_watch_custom_headers_are_merged(monkeypatch):
    """Свои заголовки доезжают до запроса рядом с accept по умолчанию."""
    capture = []
    monkeypatch.setattr(urllib.request, 'urlopen', _fake_urlopen(b'{}', capture=capture))
    http_watch('https://x.example/api', headers={'x-api-key': 'k-777'})
    [(req, _)] = capture
    assert req.headers['X-api-key'] == 'k-777'
    assert req.headers['Accept'] == 'application/json'


def test_watch_http_error_reports_status_code(monkeypatch):
    """HTTP 4xx/5xx — отказ словами 'HTTP <код>', а не 'не дозвонились': HTTPError — наследник URLError."""
    exc = urllib.error.HTTPError('https://x.example/api', 404, 'Not Found', {}, None)
    monkeypatch.setattr(urllib.request, 'urlopen', _fake_urlopen(exc=exc))
    out = http_watch('https://x.example/api', 'status')
    assert out['value_of'] is None
    assert out['error'] == 'HTTP 404'
    assert 'probe' in out


def test_watch_url_error_says_unreachable(monkeypatch):
    """Сеть/ DNS — 'не дозвонились', значение None, проба на месте."""
    monkeypatch.setattr(urllib.request, 'urlopen',
                        _fake_urlopen(exc=urllib.error.URLError('refused')))
    out = http_watch('https://x.example/api')
    assert out['value_of'] is None
    assert out['error'].startswith('не дозвонились')
    assert out['probe'].endswith('--format value')


def test_watch_timeout_and_oserror_reported_not_raised(monkeypatch):
    """Таймаут — часть ответа: круг сторожа не обрывается трейсбеком."""
    monkeypatch.setattr(urllib.request, 'urlopen', _fake_urlopen(exc=TimeoutError()))
    out = http_watch('https://x.example/api')
    assert out['value_of'] is None and 'error' in out


def test_watch_non_json_body_says_not_json(monkeypatch):
    """HTML вместо JSON — 'ответ не JSON', а не трейсбек от json.loads."""
    monkeypatch.setattr(urllib.request, 'urlopen', _fake_urlopen(b'<html>oops</html>'))
    out = http_watch('https://x.example/api', 'status')
    assert out['value_of'] is None
    assert out['error'].startswith('ответ не JSON')


@pytest.mark.xfail(strict=True,
                   reason='BUG: докстринг обещает "отсутствие поля" таким же отказом '
                          '(value_of: None плюс error), но ветка успеха не кладёт error — '
                          'пропавшее поле неотличимо от null-значения и на CLI даёт код 0')
def test_watch_missing_field_is_error_as_docstring_promises(monkeypatch):
    """Докстринг: «сеть, таймаут, не-JSON в теле и отсутствие поля выглядят одинаково»."""
    monkeypatch.setattr(urllib.request, 'urlopen',
                        _fake_urlopen(json.dumps({'status': 'paid'}).encode()))
    out = http_watch('https://x.example/api', 'gone.away')
    assert out['value_of'] is None
    assert 'error' in out


# ————— CLI —————

def test_cli_json_format_prints_whole_result(monkeypatch, capsys):
    """`--format json` (по умолчанию) — весь ответ со значением и пробой, код 0."""
    code, out, _ = _run_cli(monkeypatch, capsys,
                            ['https://x.example/api', '--field', 'status'],
                            payload=json.dumps({'status': 'paid'}).encode())
    assert code == 0
    printed = json.loads(out)
    assert printed['value_of'] == 'paid'
    assert printed['probe'].startswith('python -m http_.http_watch ')


def test_cli_value_format_prints_only_value(monkeypatch, capsys):
    """`--format value` — одно значение строкой, без JSON-обёртки: так пробует сторож."""
    code, out, _ = _run_cli(monkeypatch, capsys,
                            ['https://x.example/api', '--field', 'status',
                             '--format', 'value'],
                            payload=json.dumps({'status': 'paid'}).encode())
    assert code == 0
    assert out.strip() == 'paid'


def test_cli_expect_zero_on_match_one_on_mismatch(monkeypatch, capsys):
    """`--expect`: код 0 — значение совпало, 1 — нет; сравнение по str() от значения."""
    payload = json.dumps({'status': 'paid'}).encode()
    code_ok, _, _ = _run_cli(monkeypatch, capsys,
                             ['https://x.example/api', '--field', 'status',
                              '--expect', 'paid'], payload=payload)
    assert code_ok == 0
    code_bad, _, _ = _run_cli(monkeypatch, capsys,
                              ['https://x.example/api', '--field', 'status',
                               '--expect', 'pending'], payload=payload)
    assert code_bad == 1


def test_cli_exits_one_when_probe_errors(monkeypatch, capsys):
    """Без --expect отказ сети — код 1: сторож видит, что проба не удалась."""
    code, out, _ = _run_cli(monkeypatch, capsys, ['https://x.example/api'],
                            exc=urllib.error.URLError('refused'))
    assert code == 1
    assert json.loads(out)['value_of'] is None


def test_cli_header_flag_reaches_request(monkeypatch, capsys):
    """`--header КЛЮЧ=значение` доходит до запроса; `--timeout` — до urlopen."""
    code, _, capture = _run_cli(monkeypatch, capsys,
                                ['https://x.example/api', '--header', 'x-api-key=k-1',
                                 '--timeout', '3'],
                                payload=b'{}')
    assert code == 0
    [(req, timeout)] = capture
    assert req.headers['X-api-key'] == 'k-1'
    assert timeout == 3.0
