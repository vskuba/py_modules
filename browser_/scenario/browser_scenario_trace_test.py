"""Тесты разборщика прогона `browser_scenario_trace` — офлайн, базы нет.

База подменена в обоих местах, где модуль к ней ходит; проверяется разбор
JSON-колонок и человекочитаемые строки трассы — то, ради чего модуль и заведён:
прочитать прогон глазами, не разбирая `extract` ручным urldecode.
"""
import asyncio
import json

import pytest

import browser_.scenario.browser_scenario_trace as trace
import mysql_.mysql_ as mysql_mod


class _Db:
    """Фиктивная связь: помнит запрос, отвечает одной строкой."""

    def __init__(self, row=None):
        self.queries = []
        self.row = row

    async def execute(self, query, params=()):
        self.queries.append((query, tuple(params)))

    async def fetchone(self):
        return self.row

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


# ————— чистые разборщики —————

def test_json_column_arrives_either_way():
    """Колонка бывает строкой, структурой или пустотой — разбор не падает ни на виде."""
    assert trace._json_load('[1, 2]', []) == [1, 2]
    assert trace._json_load({'a': 1}, {}) == {'a': 1}
    assert trace._json_load(None, []) == []
    assert trace._json_load('', {}) == {}
    assert trace._json_load('не json', []) == []


def test_short_caps_with_the_ellipsis():
    assert trace._short('ровно_кап', 10) == 'ровно_кап'
    assert trace._short('абвгдежзик', 4) == 'абвг…'


def test_oneline_keeps_only_the_first_line():
    """Call log Playwright — десятки строк: в трассу идёт первая, она и есть суть."""
    assert trace._oneline('Timeout 30000ms exceeded\nCall log:\n  - navigating') == \
        'Timeout 30000ms exceeded'
    assert trace._oneline('   \n ') == ''
    assert trace._oneline('x' * 201) == 'x' * 200 + '…'


def test_body_fields_decode_the_shapes_a_form_can_send():
    """POST-страница — это urlencoded, JSON или мусор: каждый вид читается собой."""
    assert trace._body_fields('') == {}
    assert trace._body_fields('phone=%2B38097%20337&x=') == {
        'phone': '+38097 337', 'x': ''}
    assert trace._body_fields('{"id": 7, "ok": true}') == {'id': '7', 'ok': 'True'}
    assert trace._body_fields('{битый') == {'<json>': '{битый'}
    assert trace._body_fields('&') == {'<body>': '&'}


# ————— строки трассы —————

def _row(**kw):
    row = {'id': 7, 'scenario_name': 'заказ', 'status': 'ok', 'step_no': 0,
           'duration_ms': 1234, 'created_at': '2025-06-12 10:47:56', 'error': ''}
    row.update(kw)

    return row


def test_trace_text_header_and_step_marks():
    """Заголовок отвечает на «что, итог, где встало»; шаг помечен ok или !! и живёт своей строкой."""
    got = {'run': _row(), 'trace': [
        {'index': 1, 'action': 'goto', 'target': 'https://x', 'ok': True, 'value': '', 'ms': 5},
        {'index': 2, 'action': 'click', 'target': '.go', 'ok': True, 'value': 'уехало', 'ms': 40},
    ], 'extract': {}}
    lines = trace.browser_scenario_trace_text(got)

    assert lines[0] == 'прогон 7  «заказ»  ok  шаг 0  1234 мс  2025-06-12 10:47:56'
    assert lines[1] == 'ok   1  goto https://x  [5 мс]'
    assert lines[2] == 'ok   2  click .go  → уехало  [40 мс]'


def test_trace_text_shows_the_failure_at_the_head_and_the_step():
    """Отказ виден дважды: итогом в заголовке и на шаге, где всё встало."""
    got = {'run': _row(status='error', step_no=2, error='нет x\nCall log:\n  ...'),
           'trace': [{'index': 1, 'action': 'fill', 'target': '.f', 'ok': True, 'ms': 1},
                     {'index': 2, 'action': 'click', 'target': '.go', 'ok': False,
                      'error': 'Timeout 30000ms exceeded\nCall log:', 'ms': 30000}],
           'extract': {}}
    lines = trace.browser_scenario_trace_text(got)

    assert lines[1] == 'ОШИБКА: нет x'
    assert lines[3] == '!!   2  click .go  [30000 мс] — Timeout 30000ms exceeded'


def test_trace_text_decodes_the_network_extract():
    """`net_dump` в журнале — процентное месиво; в трассе оно читается полями формы."""
    got = {'run': _row(), 'trace': [], 'extract': {'сеть': [
        {'status': 200, 'method': 'POST', 'url': 'https://x/order?a=1',
         'body': 'phone=%2B38097&x='},
    ]}}
    lines = trace.browser_scenario_trace_text(got)

    assert lines[1] == 'СЕТЬ «сеть»:'
    assert lines[2] == '  200  POST https://x/order?a=1'
    assert lines[3] == '      phone = +38097'
    assert lines[4] == '      x = '


def test_trace_text_prints_collected_values_as_one_line():
    """Собранное обычно — одна строка на имя; список без url — тоже одна строка."""
    got = {'run': _row(), 'trace': [],
           'extract': {'title': 'Привет', 'rows': [{'a': 1}]}}
    lines = trace.browser_scenario_trace_text(got)

    assert lines[1] == 'СОБРАНО «title»: Привет'
    assert lines[2] == "СОБРАНО «rows»: [{'a': 1}]"


# ————— выборка прогона —————

def test_trace_takes_the_last_run_of_the_scenario(monkeypatch):
    """Без номера берут последний прогон сценария — лимитом в одну строку."""
    seen = {}

    async def runs(scenario_id=0, limit=0, **kw):
        seen.update(scenario_id=scenario_id, limit=limit)

        return [{'id': 5, 'trace': '[{"index": 1}]', 'extract': None}]

    monkeypatch.setattr(trace, 'browser_scenario_runs', runs)
    got = asyncio.run(trace.browser_scenario_trace(scenario_id=3))

    assert seen == {'scenario_id': 3, 'limit': 1}
    assert got['run']['id'] == 5 and got['trace'] == [{'index': 1}]
    assert got['extract'] == {}, 'пустая колонка — пустой словарь, не падение'


def test_trace_by_number_asks_the_base_once(monkeypatch):
    """Старый прогон — строкой по номеру: он мог уже не влезать ни в какой лимит."""
    db = _Db({'id': 42, 'trace': 'битый json', 'extract': '{"a": 1}'})
    monkeypatch.setattr(mysql_mod, 'mysql_get_db_async', lambda: db)
    got = asyncio.run(trace.browser_scenario_trace(run_id=42))

    assert 'WHERE r.id = %s' in db.queries[0][0] and db.queries[0][1] == (42,)
    assert got['trace'] == [] and got['extract'] == {'a': 1}


def test_trace_without_the_run_raises(monkeypatch):
    async def none(scenario_id=0, limit=0, **kw):
        return []

    monkeypatch.setattr(trace, 'browser_scenario_runs', none)
    with pytest.raises(KeyError, match='сценария 3'):
        asyncio.run(trace.browser_scenario_trace(scenario_id=3))

    monkeypatch.setattr(mysql_mod, 'mysql_get_db_async', lambda: _Db(None))
    with pytest.raises(KeyError, match='прогона 9'):
        asyncio.run(trace.browser_scenario_trace(run_id=9))
