"""Тесты `uvicorn_sweep`: ведомость находок живой страницы — офлайн, без браузера.

Зеркало и `web_drive` подставлены: проверяется ровно решение обхода — чем
«находка» и чем «цела»: зависшая «Загрузка…», пустая вкладка, JS-ошибка,
битый ресурс, упавший модуль (только `page-error`), недоработанный обход —
и что отказ страницы становится находкой, а не роняет обход.
"""
import contextlib
import json
import sys

import pytest

import uvicorn_.uvicorn_mirror as mirror_mod
import uvicorn_.uvicorn_sweep as sweep
import web_.web_drive as web_drive
from uvicorn_.uvicorn_sweep import (UVICORN_SWEEP_BUDGET_MS, UVICORN_SWEEP_LOADING,
                                    UVICORN_SWEEP_SKIP, uvicorn_sweep, uvicorn_sweep_page)

HEALTHY = {'value': {'tabs': [{'tab': 'list', 'chars': 400}], 'errors': [],
                    'broken': []}}


def _mirror(monkeypatch, url='http://127.0.0.1:9/p', fault=None, seen=None):
    """Зеркало подставлено: отдаёт адрес копии или отказывается его открыть."""
    @contextlib.contextmanager
    def fake(page, base, user, password):
        seen.append((page, base, user, password))
        if fault:
            raise fault
        yield url
    monkeypatch.setattr(mirror_mod, 'uvicorn_mirror', fake)
    return seen


def _drive(monkeypatch, got=HEALTHY, seen=None):
    """Браузер подставлен: отвечает ведомостью, записав адрес, скрипт и доводы."""
    def fake(url, script, **kw):
        seen.append((url, script, kw))
        return got
    monkeypatch.setattr(web_drive, 'web_drive_eval', fake)
    return seen


# ————— решение «что finding, а что нет» —————

def test_uvicorn_sweep_intact_page_gets_no_marks():
    """Вкладка с текстом, без ошибок и битых ресурсов — страница цела."""
    assert sweep._sweep_marks(HEALTHY) == []


def test_uvicorn_sweep_stalled_tab_is_a_finding():
    """«Загрузка…» не ушла — находка, даже когда знаков на вкладке достаточно."""
    got = {'value': {'tabs': [{'tab': 'stat', 'loading': True, 'chars': 500}]}}
    assert sweep._sweep_marks(got) == [f'stat: ЗАСТЫЛО на «{UVICORN_SWEEP_LOADING}»']


def test_uvicorn_sweep_empty_tab_and_no_tabs():
    """Короче 20 знаков — «ПУСТО»; без вкладок меряется вся страница — «(одна)»."""
    got = {'value': {'tabs': [{'tab': 'list', 'chars': 19}]}}
    assert sweep._sweep_marks(got) == ['list: ПУСТО']
    got = {'value': {'tabs': [{'tab': '', 'chars': 5}]}}
    assert sweep._sweep_marks(got) == ['(одна): ПУСТО']
    # Честное «Карточек нет» (13 знаков) пустотой не считается лишь на пороге;
    # сам порог — 20, его и сверяем на границе:
    got = {'value': {'tabs': [{'tab': 'x', 'chars': 20}]}}
    assert sweep._sweep_marks(got) == []


def test_uvicorn_sweep_js_errors_and_broken_resources():
    """Ошибка JS и битый ответ ручки — находки словами, с адресом как есть."""
    got = {'value': {'tabs': [{'tab': 'a', 'chars': 100}],
                     'errors': ['boom is not defined'],
                     'broken': ['/api/reports']}}
    assert sweep._sweep_marks(got) == ['JS: boom is not defined',
                                       'не загрузилось: /api/reports']


def test_uvicorn_sweep_crash_only_by_page_error_level():
    """Модуль, упавший при разборе, — в консоли с уровнем `page-error`; `error`
    — это битые ресурсы, по нему обход ругался бы на каждой странице."""
    got = {'value': {'tabs': [{'tab': '', 'chars': 100}]},
           'console': [{'level': 'page-error',
                        'text': 'TypeError: x is undefined\n    at app.js:7'}]}
    assert sweep._sweep_marks(got) == ['МОДУЛЬ УПАЛ: TypeError: x is undefined']
    got = {'value': {'tabs': [{'tab': '', 'chars': 100}]},
           'console': [{'level': 'error', 'text': 'Failed to load resource'}]}
    assert sweep._sweep_marks(got) == []


def test_uvicorn_sweep_undeveloped_run_is_itself_a_finding():
    """`value` не словарь — скрипт не доработал: молчание — не «цела»."""
    assert sweep._sweep_marks({'value': None, 'where': 'wait_ms'}) == \
        ['обход не доработал (wait_ms)']
    assert sweep._sweep_marks({}) == ['обход не доработал']


def test_uvicorn_sweep_short_keeps_first_line():
    """В находку идёт первая строка: стек и адрес — дальше, их никто не читает."""
    assert sweep._sweep_short('суть\n    at a.js:1') == 'суть'
    assert len(sweep._sweep_short('д' * 200)) == 120


# ————— одна страница —————

def test_uvicorn_sweep_page_drives_script_with_skips_and_budget(monkeypatch):
    """Обход: скрипт со своими таймингами, зеркала — адрес копии, бюджет — не «как-нибудь»."""
    seen_page, seen_drive = [], []
    _mirror(monkeypatch, url='http://127.0.0.1:9/admin/x', seen=seen_page)
    _drive(monkeypatch, seen=seen_drive)
    marks = uvicorn_sweep_page('/admin/x', 'http://p:1', 'u', 'p',
                               size=(1000, 800), skip=('/node/list',))
    assert marks == []
    assert seen_page == [('/admin/x', 'http://p:1', 'u', 'p')]
    [(url, script, kw)] = seen_drive
    assert url == 'http://127.0.0.1:9/admin/x'
    assert kw == {'size': (1000, 800), 'wait_ms': UVICORN_SWEEP_BUDGET_MS}
    assert json.dumps(UVICORN_SWEEP_LOADING) in script       # подпись с многоточием
    assert json.dumps(list(UVICORN_SWEEP_SKIP) + ['/node/list']) in script


def test_uvicorn_sweep_page_failure_becomes_a_mark(monkeypatch):
    """Зеркало не поднялось — находка «не открылась», а не исключение: остальные
    страницы обхода это не прячет."""
    _mirror(monkeypatch, fault=RuntimeError('chromedriver умер'), seen=[])
    assert uvicorn_sweep_page('/x') == ['не открылась: chromedriver умер']


@pytest.mark.xfail(strict=True,
                   reason='BUG: у отказа с пустым сообщением `str(fault).splitlines()[0]` — '
                          'IndexError: обход падает на странице вместо находки «не открылась», '
                          'а `uvicorn_sweep` тут уже не под try')
def test_uvicorn_sweep_page_failure_without_message_stays_a_mark(monkeypatch):
    """Отказ без текста — всё равно находка, а не падение всего обхода."""
    _mirror(monkeypatch, fault=ConnectionError(''), seen=[])
    assert uvicorn_sweep_page('/x') == ['не открылась: ']


# ————— обход списка и CLI —————

def test_uvicorn_sweep_counts_pages_with_findings(monkeypatch):
    """Ведомость: у каждой страницы свой список, `bad` — сколько с находками."""
    calls = []
    def fake_page(page, *a):
        calls.append(page)
        return {'/a': [], '/b': ['bad'], '/c': []}[page]
    monkeypatch.setattr(sweep, 'uvicorn_sweep_page', fake_page)
    got = uvicorn_sweep(['/a', '/b', '/c'])
    assert got == {'pages': {'/a': [], '/b': ['bad'], '/c': []}, 'bad': 1}
    assert calls == ['/a', '/b', '/c']


def test_uvicorn_sweep_main_ledger_and_exit_code(monkeypatch, capsys):
    """CLI: ✓/✗ по страницам, итог «N из M», код 1 — есть находки."""
    def fake(pages, base='', size=(1700, 900), skip=()):
        return {'pages': {'/a': [], '/b': ['JS: boom']}, 'bad': 1}
    monkeypatch.setattr(sweep, 'uvicorn_sweep', fake)
    monkeypatch.setattr(sys, 'argv', ['uvicorn_sweep', '/a', '/b',
                                      '--size', '1024x768', '--skip', '/node/list'])
    assert sweep._sweep_main() == 1
    out = capsys.readouterr().out
    assert '✓ /a' in out and '✗ /b  JS: boom' in out
    assert 'страниц с находками: 1 из 2' in out


def test_uvicorn_sweep_main_passes_size_and_skips(monkeypatch):
    """`--size ШxВ` и повторяемый `--skip` доезжают доводами, а не строками."""
    seen = {}
    def fake(pages, base='', size=(1700, 900), skip=()):
        seen.update(pages=pages, size=size, skip=skip)
        return {'pages': {'/a': []}, 'bad': 0}
    monkeypatch.setattr(sweep, 'uvicorn_sweep', fake)
    monkeypatch.setattr(sys, 'argv', ['uvicorn_sweep', '/a', '--size', '1024x768',
                                      '--skip', '/node/list'])
    assert sweep._sweep_main() == 0
    assert seen == {'pages': ['/a'], 'size': (1024, 768), 'skip': ('/node/list',)}
