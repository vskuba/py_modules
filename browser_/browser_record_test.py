"""Тесты записи действий — офлайн: чистка шага, склейка, лимит, ответы эндпоинтов.

Браузера нет: шаги приходят готовыми словарями прямо в `_step_add` и `_step_clean`,
а сессия подменена словарём пула. Проверяется то, что решает вид будущего
сценария, — какие шаги доживают до прогона и в каком порядке.
"""
import asyncio
import shutil
import subprocess
import time

import pytest
from fastapi import HTTPException

import browser_.browser_record as record_mod
from browser_.browser_record import (
    BROWSER_RECORD_JS,
    BROWSER_RECORD_KEY_LIMIT,
    BROWSER_RECORD_SELECTOR_LIMIT,
    BROWSER_RECORD_VALUE_LIMIT,
    BROWSER_RECORD_SECRET_VALUE,
    _emit,
    _record_info,
    _step_add,
    _step_clean,
)
from browser_.scenario.browser_scenario import BROWSER_SCENARIO_STEP_LIMIT

NODE = shutil.which('node')


def _record(steps=None, start_url='https://site.test/a', name='проход', started_at=None):
    """Запись в том виде, в котором её держит сессия пула."""
    return {'name': name,
            'started_at': time.time() if started_at is None else started_at,
            'start_url': start_url,
            'steps': [] if steps is None else steps,
            'limit_hit': False}


def _clicks(count, selector='#x'):
    return [{'action': 'click', 'selector': selector} for _ in range(count)]


def _fill(selector, value):
    return {'action': 'fill', 'selector': selector, 'value': value}


# ── чистка шага ─────────────────────────────────────────────────────────────


def test_clean_keeps_only_known_actions():
    assert _step_clean({'action': 'click', 'selector': '#go'}) == {'action': 'click', 'selector': '#go'}
    assert _step_clean({'action': 'hover', 'selector': '#go'}) is None
    assert _step_clean({'action': ''}) is None
    assert _step_clean({}) is None


def test_clean_goto_needs_url_and_cuts_it_to_1000():
    assert _step_clean({'action': 'goto', 'url': '   '}) is None
    assert _step_clean({'action': 'goto', 'url': '  https://site.test/a  '}) == {
        'action': 'goto', 'url': 'https://site.test/a'}
    assert len(_step_clean({'action': 'goto', 'url': 'h' * 2000})['url']) == 1000


def test_clean_press_needs_key_and_cuts_it():
    assert _step_clean({'action': 'press', 'key': ''}) is None
    assert _step_clean({'action': 'press', 'key': ' Enter '}) == {'action': 'press', 'key': 'Enter'}
    assert len(_step_clean({'action': 'press', 'key': 'k' * 90})['key']) == BROWSER_RECORD_KEY_LIMIT


def test_clean_needs_selector_and_ignores_value_of_click():
    assert _step_clean({'action': 'click', 'selector': '  '}) is None
    assert _step_clean({'action': 'click', 'selector': 'a', 'value': 'мусор'}) == {
        'action': 'click', 'selector': 'a'}
    long = _step_clean({'action': 'click', 'selector': 's' * 900})
    assert len(long['selector']) == BROWSER_RECORD_SELECTOR_LIMIT


def test_clean_drops_cleared_field_but_keeps_zero():
    # Очистка поля приходит пустой строкой; ноль — настоящее значение выбора.
    assert _step_clean(_fill('#q', '')) is None
    assert _step_clean(_fill('#q', '   ')) is None
    assert _step_clean({'action': 'select', 'selector': '#s', 'value': '0'})['value'] == '0'
    assert _step_clean({'action': 'select', 'selector': '#s', 'value': ''}) is None


def test_clean_cuts_value_to_limit():
    assert len(_step_clean(_fill('#q', 'v' * 5000))['value']) == BROWSER_RECORD_VALUE_LIMIT


# ── склейка шагов ───────────────────────────────────────────────────────────


def test_add_merges_repeated_fill_of_same_field():
    record = _record()

    _step_add(record, _fill('#q', 'аб'))
    _step_add(record, _fill('#q', 'абвг'))
    _step_add(record, _fill('#other', 'x'))

    assert [step['value'] for step in record['steps']] == ['абвг', 'x']


def test_add_merges_only_neighbouring_fill():
    record = _record()

    _step_add(record, _fill('#q', 'а'))
    _step_add(record, {'action': 'click', 'selector': '#go'})
    _step_add(record, _fill('#q', 'б'))

    assert [step['action'] for step in record['steps']] == ['fill', 'click', 'fill']


def test_add_keyboard_click_replaces_enter_press():
    # Enter в форме: приходит клавиша и клик по кнопке — остаётся клик.
    record = _record(steps=[{'action': 'press', 'key': 'Enter'}])

    _step_add(record, {'action': 'click', 'selector': '#submit', 'detail': 0})

    assert record['steps'] == [{'action': 'click', 'selector': '#submit'}]


def test_add_mouse_click_keeps_enter_press():
    record = _record(steps=[{'action': 'press', 'key': 'Enter'}])

    _step_add(record, {'action': 'click', 'selector': '#submit', 'detail': 1})

    assert [step['action'] for step in record['steps']] == ['press', 'click']


def test_add_keyboard_click_after_other_key_is_plain_step():
    record = _record(steps=[{'action': 'press', 'key': 'Tab'}])

    _step_add(record, {'action': 'click', 'selector': '#go', 'detail': 0})

    assert [step['action'] for step in record['steps']] == ['press', 'click']


def test_add_marks_limit_hit_and_stops_appending():
    record = _record(steps=_clicks(BROWSER_SCENARIO_STEP_LIMIT))

    _step_add(record, {'action': 'click', 'selector': '#y'})

    assert record['limit_hit'] is True
    assert len(record['steps']) == BROWSER_SCENARIO_STEP_LIMIT
    assert record['steps'][-1]['selector'] == '#x'


def test_add_merges_before_hitting_limit():
    # Последнее поле правят и на исходе лимита — итоговое значение терять нельзя.
    record = _record(steps=_clicks(BROWSER_SCENARIO_STEP_LIMIT - 1))
    _step_add(record, _fill('#q', 'а'))
    assert record['limit_hit'] is False

    _step_add(record, _fill('#q', 'аб'))

    assert record['limit_hit'] is False
    assert record['steps'][-1] == {'action': 'fill', 'selector': '#q', 'value': 'аб'}
    assert len(record['steps']) == BROWSER_SCENARIO_STEP_LIMIT


def test_add_junk_leaves_steps_untouched():
    record = _record(steps=_clicks(1, selector='#a'))

    _step_add(record, {'action': 'scroll'})
    _step_add(record, _fill('#q', ''))

    assert len(record['steps']) == 1


# ── отчёт о записи ──────────────────────────────────────────────────────────


def test_info_prepends_goto_only_for_http_start():
    record = _record(steps=_clicks(1, selector='#a'))

    assert _record_info(record, steps=True)['steps'] == [
        {'action': 'goto', 'url': 'https://site.test/a'},
        {'action': 'click', 'selector': '#a'}]

    blank = _record(start_url='about:blank', steps=_clicks(1, selector='#a'))
    assert [step['action'] for step in _record_info(blank, steps=True)['steps']] == ['click']


def test_info_does_not_prepend_goto_twice():
    record = _record(steps=[{'action': 'goto', 'url': 'https://other.test/b'}])

    assert _record_info(record, steps=True)['steps'] == [{'action': 'goto', 'url': 'https://other.test/b'}]


def test_info_counts_steps_and_rounds_duration():
    record = _record(steps=_clicks(1, selector='#a'), started_at=time.time() - 12.4)

    info = _record_info(record)

    assert info['name'] == 'проход'
    assert info['start_url'] == 'https://site.test/a'
    assert info['step_count'] == 1
    assert info['limit_hit'] is False
    assert info['duration_sec'] == 12
    assert 'steps' not in info


def test_info_reports_limit_hit():
    record = _record()
    record['limit_hit'] = True

    assert _record_info(record)['limit_hit'] is True


# ── события со страницы ─────────────────────────────────────────────────────


def test_emit_without_session_is_silent(monkeypatch):
    monkeypatch.setattr(record_mod, 'browser_pool_session_get', lambda sid: None)

    _emit('s1', _fill('#q', 'а'))


def test_emit_ignores_non_dict_step(monkeypatch):
    record = _record()
    monkeypatch.setattr(record_mod, 'browser_pool_session_get', lambda sid: {'record': record})

    _emit('s1', 'не словарь')
    _emit('s1', None)

    assert record['steps'] == []


def test_emit_without_record_skips_silently(monkeypatch):
    monkeypatch.setattr(record_mod, 'browser_pool_session_get', lambda sid: {'session_id': 's1'})

    _emit('s1', _fill('#q', 'а'))


def test_emit_adds_step_to_live_record(monkeypatch):
    record = _record()
    monkeypatch.setattr(record_mod, 'browser_pool_session_get', lambda sid: {'record': record})

    _emit('s1', _fill('#q', 'а'))

    assert record['steps'] == [{'action': 'fill', 'selector': '#q', 'value': 'а'}]


def test_goto_from_address_bar_recorded_only_while_recording(monkeypatch):
    record = _record()
    sessions = {'s1': {'record': record}, 's2': {}, 's3': None}
    monkeypatch.setattr(record_mod, 'browser_pool_session_get', lambda sid: sessions.get(sid))

    record_mod.browser_record_goto('s1', 'https://site.test/b')
    record_mod.browser_record_goto('s2', 'https://site.test/c')
    record_mod.browser_record_goto('s3', 'https://site.test/d')

    assert record['steps'] == [{'action': 'goto', 'url': 'https://site.test/b'}]


# ── эндпоинты ───────────────────────────────────────────────────────────────


class _Page:
    url = 'https://site.test/start'


def _entry(entry, monkeypatch):
    """Подмена сессии пула и установки слушателей — запись без браузера."""
    monkeypatch.setattr(record_mod, 'browser_pool_session_get', lambda sid: entry)

    async def _install(target):
        target['installed'] = target.get('installed', 0) + 1

    monkeypatch.setattr(record_mod, '_listeners_install', _install)
    return entry


def test_start_requires_known_session(monkeypatch):
    _entry(None, monkeypatch)
    data = record_mod.BrowserRecordStart(name='проход')

    with pytest.raises(HTTPException) as caught:
        asyncio.run(record_mod.browser_record_start_post('s1', data))

    assert caught.value.status_code == 404


def test_start_creates_record_from_page_address(monkeypatch):
    entry = _entry({'session_id': 's1', 'page': _Page()}, monkeypatch)

    answer = asyncio.run(record_mod.browser_record_start_post(
        's1', record_mod.BrowserRecordStart(name='проход')))

    assert answer['record']['name'] == 'проход'
    assert answer['record']['start_url'] == 'https://site.test/start'
    assert answer['record']['step_count'] == 0
    assert entry['record']['steps'] == []
    assert entry['installed'] == 1


def test_start_reports_listener_failure_as_502(monkeypatch):
    entry = _entry({'session_id': 's1', 'page': _Page()}, monkeypatch)

    async def _boom(target):
        raise RuntimeError('страница закрыта')

    monkeypatch.setattr(record_mod, '_listeners_install', _boom)

    with pytest.raises(HTTPException) as caught:
        asyncio.run(record_mod.browser_record_start_post('s1', record_mod.BrowserRecordStart()))

    assert caught.value.status_code == 502
    assert 'record' not in entry


def test_stop_without_record_is_conflict(monkeypatch):
    _entry({'session_id': 's1'}, monkeypatch)

    with pytest.raises(HTTPException) as caught:
        asyncio.run(record_mod.browser_record_stop_post('s1'))

    assert caught.value.status_code == 409


def test_stop_hands_out_steps_with_start_goto(monkeypatch):
    record = _record(steps=_clicks(1, selector='#a'))
    entry = _entry({'session_id': 's1', 'page': _Page(), 'record': record}, monkeypatch)

    answer = asyncio.run(record_mod.browser_record_stop_post('s1'))

    assert [step['action'] for step in answer['record']['steps']] == ['goto', 'click']
    assert 'record' not in entry


def test_get_shows_state_and_stays_empty_without_record(monkeypatch):
    _entry({'session_id': 's1', 'record': _record(steps=_clicks(1))}, monkeypatch)
    assert asyncio.run(record_mod.browser_record_get('s1'))['record']['step_count'] == 1

    _entry({'session_id': 's1'}, monkeypatch)
    assert asyncio.run(record_mod.browser_record_get('s1')) == {'record': None}


# ── скрипт страницы ─────────────────────────────────────────────────────────


def test_record_js_has_placeholders_substituted():
    # Осталась бы метка на месте — пароль уходил бы в сценарий открытым текстом.
    assert '__SELECTOR_ONE__' not in BROWSER_RECORD_JS
    assert '__SECRET__' not in BROWSER_RECORD_JS
    assert BROWSER_RECORD_SECRET_VALUE in BROWSER_RECORD_JS
    assert 'querySelectorAll' in BROWSER_RECORD_JS


@pytest.mark.skipif(not NODE, reason='нужен node, чтобы разобрать скрипт страницы')
def test_record_js_parses(tmp_path):
    script = tmp_path / 'record.js'
    script.write_text(BROWSER_RECORD_JS, encoding='utf-8')

    done = subprocess.run([NODE, '--check', str(script)], capture_output=True, text=True)

    assert done.returncode == 0, done.stderr
