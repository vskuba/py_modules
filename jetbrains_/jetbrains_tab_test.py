"""Тесты `jetbrains_tab`: сравнение заголовков, разбор ответов, выбор IDE — офлайн, без IDE.

HTTP-слой плагина подставной (`_jetbrains_tab_get` / `urllib.request.urlopen`): живые порты
63342+ не опрашиваются вовсе. Проверяется реальная логика — нормализация заголовков со
значками Claude Code, сравнение вокруг «…» (шапка сокращает посередине), порядок обхода IDE
(сначала строго по папке), коды возврата CLI.
"""
import runpy
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

import jetbrains_.jetbrains_tab as tab_mod
from jetbrains_.jetbrains_tab import (
    JETBRAINS_TAB_PORT,
    JETBRAINS_TAB_PORTS,
    _jetbrains_tab_get,
    _jetbrains_tab_match,
    _jetbrains_tab_norm,
    _jetbrains_tab_ports,
    jetbrains_tab_attach,
    jetbrains_tab_new,
    jetbrains_tab_select,
)


# ————— нормализация заголовка —————

def test_norm_strips_spinner_and_icons():
    """Значки Claude Code в начале (✳, крутилка Брайля) и пробелы снимаются."""
    assert _jetbrains_tab_norm('✳ Claude Code') == 'Claude Code'
    assert _jetbrains_tab_norm('⠂ Проект') == 'Проект'
    assert _jetbrains_tab_norm('✳⠂⠐ x') == 'x'
    assert _jetbrains_tab_norm('*** goal') == 'goal'


def test_norm_keeps_leading_digits_and_trims_spaces():
    """Цифра — знак алфавитно-цифровой, её не снимать; пробелы по краям — снять."""
    assert _jetbrains_tab_norm('123 step') == '123 step'
    assert _jetbrains_tab_norm('  spaced  ') == 'spaced'


def test_norm_empty_and_icon_only():
    """Пусто, None и сплошные значки — пустая строка, без исключения."""
    assert _jetbrains_tab_norm('') == ''
    assert _jetbrains_tab_norm(None) == ''
    assert _jetbrains_tab_norm('✳✳ ✳') == ''


# ————— сравнение заголовков —————

def test_match_equal_titles_and_refuses_empty():
    """Ровное совпадение — истина; пустая любая сторона — ложь."""
    assert _jetbrains_tab_match('Claude Code', 'Claude Code') is True
    assert _jetbrains_tab_match('', 'x') is False
    assert _jetbrains_tab_match('x', '') is False
    assert _jetbrains_tab_match('', '') is False


def test_match_prefix_without_ellipsis_is_not_enough():
    """Без «…» совпадение только полное: усечённый без многоточия заголовок — не вкладка."""
    assert _jetbrains_tab_match('Claude', 'Claude Code') is False
    assert _jetbrains_tab_match('Claude Code', 'Claude') is False


def test_match_ellipsis_covers_middle_cut():
    """Шапка режет посередине: «начало…конец» ловит полный заголовок."""
    assert _jetbrains_tab_match('Площадки для…ажа IT-проектов',
                                'Площадки для продвижения и багажа IT-проектов') is True


def test_match_ellipsis_needs_both_ends():
    """Одной стороны многоточия мало — не та вкладка."""
    assert _jetbrains_tab_match('Площадки для…хвосты', 'Площадки для других дел') is False
    assert _jetbrains_tab_match('плохой…ачало IT-проектов', 'другое начало IT-проектов') is False


def test_match_ellipsis_short_anchors_rejected():
    """Слишком короткие якоря (менее 6 знаков вместе) не имеют права совпадать со всем подряд."""
    assert _jetbrains_tab_match('ab…cd', 'abcd') is False
    assert _jetbrains_tab_match('abc…d', 'abcd') is False


# ————— разбор списка вкладок —————

def test_list_parses_rows_per_port(monkeypatch):
    """Строка `проект\\tзаголовок` — словарь; порт строки — порт, с которого она пришла."""
    def fake_get(port, path):
        return 'alpha\tClaude Code\nalpha\trunner\n' if port == JETBRAINS_TAB_PORT else ''
    monkeypatch.setattr(tab_mod, '_jetbrains_tab_get', fake_get)
    assert tab_mod.jetbrains_tab_list() == [
        {'port': JETBRAINS_TAB_PORT, 'project': 'alpha', 'title': 'Claude Code'},
        {'port': JETBRAINS_TAB_PORT, 'project': 'alpha', 'title': 'runner'},
    ]


def test_list_line_without_tab_keeps_project_only(monkeypatch):
    """Строка без таба — проект с пустым заголовком, парсер не осыпается."""
    monkeypatch.setattr(tab_mod, '_jetbrains_tab_get', lambda port, path: 'solo' if port == JETBRAINS_TAB_PORT else '')
    [row] = tab_mod.jetbrains_tab_list()
    assert row == {'port': JETBRAINS_TAB_PORT, 'project': 'solo', 'title': ''}


def test_list_scans_every_candidate_port_once(monkeypatch):
    """Обход — все порты по порядку, ровно по одному запросу на порт, адрес — /list."""
    calls = []
    monkeypatch.setattr(tab_mod, '_jetbrains_tab_get',
                        lambda port, path: calls.append((port, path)) or '')
    assert tab_mod.jetbrains_tab_list() == []
    assert [port for port, _ in calls] == list(_jetbrains_tab_ports())
    assert all(path == '/api/claude-tab/list' for _, path in calls)


def test_ports_are_consecutive_range():
    """Порты — подряд от первого, ровно `JETBRAINS_TAB_PORTS` штук: 63342, 63343, …"""
    ports = list(_jetbrains_tab_ports())
    assert ports[0] == JETBRAINS_TAB_PORT
    assert len(ports) == JETBRAINS_TAB_PORTS
    assert ports == list(range(JETBRAINS_TAB_PORT, JETBRAINS_TAB_PORT + JETBRAINS_TAB_PORTS))


# ————— выбор вкладки —————

def _tabs(monkeypatch, tabs):
    monkeypatch.setattr(tab_mod, 'jetbrains_tab_list', lambda: list(tabs))


def test_select_sends_raw_title_of_found_tab(monkeypatch):
    """Совпадение по нормализованному, плагину уходит точное имя вкладки (со значком), URL-экранированное."""
    _tabs(monkeypatch, [{'port': 63345, 'project': 'p', 'title': '✳ Claude Code'}])
    calls = []

    def fake_get(port, path):
        calls.append((port, path))
        return 'selected p'
    monkeypatch.setattr(tab_mod, '_jetbrains_tab_get', fake_get)
    assert jetbrains_tab_select('Claude Code') == 'p'
    [(port, path)] = calls
    assert port == 63345
    assert path == '/api/claude-tab?' + urllib.parse.urlencode({'title': '✳ Claude Code'})


def test_select_matches_ellipsis_title(monkeypatch):
    """Полный заголовок из CLI находит вкладку с усечённой шапкой."""
    _tabs(monkeypatch, [{'port': 63343, 'project': 'spot', 'title': 'Площадки для…ажа IT-проектов'}])
    monkeypatch.setattr(tab_mod, '_jetbrains_tab_get', lambda port, path: 'selected spot')
    assert jetbrains_tab_select('Площадки для продвижения и багажа IT-проектов') == 'spot'


def test_select_prefers_project_of_session(monkeypatch):
    """Среди одинаковых «Claude Code» первой зовётся вкладка проекта сессии; её мёртвый порт — затем остальные."""
    _tabs(monkeypatch, [{'port': 63342, 'project': 'a', 'title': 'Claude Code'},
                        {'port': 63343, 'project': 'b', 'title': 'Claude Code'}])
    calls = []

    def fake_get(port, path):
        calls.append(port)
        return '' if port == 63343 else 'selected a'  # вкладка b мертва — берём a
    monkeypatch.setattr(tab_mod, '_jetbrains_tab_get', fake_get)
    assert jetbrains_tab_select('Claude Code', project='b') == 'a'
    assert calls == [63343, 63342]


def test_select_without_project_keeps_list_order(monkeypatch):
    """Проект не задан — порядок списка, первый отклик выигрывает."""
    _tabs(monkeypatch, [{'port': 63342, 'project': 'a', 'title': 'Claude Code'},
                        {'port': 63343, 'project': 'b', 'title': 'Claude Code'}])
    monkeypatch.setattr(tab_mod, '_jetbrains_tab_get', lambda port, path: 'selected a')
    assert jetbrains_tab_select('Claude Code') == 'a'


def test_select_skips_refused_and_goes_to_next(monkeypatch):
    """«selected» только с префиксом ответа: отказ одного плагина — попытка следующей вкладки."""
    _tabs(monkeypatch, [{'port': 63342, 'project': 'p1', 'title': 'Claude Code'},
                        {'port': 63343, 'project': 'p2', 'title': 'Claude Code'}])
    monkeypatch.setattr(tab_mod, '_jetbrains_tab_get',
                        lambda port, path: 'not found' if port == 63342 else 'selected p2')
    assert jetbrains_tab_select('Claude Code') == 'p2'


def test_select_no_match_asks_nothing_but_list(monkeypatch):
    """Нет совпадений — пусто и ни одного select-запроса: IDE не дёргаются зря."""
    _tabs(monkeypatch, [{'port': 63342, 'project': 'other', 'title': 'runner'}])
    calls = []
    monkeypatch.setattr(tab_mod, '_jetbrains_tab_get', lambda port, path: calls.append(path) or '')
    assert jetbrains_tab_select('Claude Code') == ''
    assert calls == []


# ————— открытие вкладки: new / attach —————

def _recorder(monkeypatch, answer):
    calls = []

    def fake_get(port, path):
        calls.append((port, path))
        return answer(port, path)
    monkeypatch.setattr(tab_mod, '_jetbrains_tab_get', fake_get)
    return calls


def _strict_of(path):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)['strict'][0]


def test_new_strict_hit_skips_non_strict_round(monkeypatch):
    """IDE узнала папку (strict) — второй круг не нужен; ответ «opened <проект>» — результат."""
    calls = _recorder(monkeypatch, lambda port, path: 'opened P' if port == JETBRAINS_TAB_PORT + 1 else '')
    assert jetbrains_tab_new('/tmp/proj') == 'P'
    assert len(calls) == 2 and all(_strict_of(path) == '1' for _, path in calls)


def test_new_falls_back_to_any_alive_ide(monkeypatch):
    """Ни одна IDE папку не узнала — вкладка в первой живой: сначала все strict, потом non-strict."""
    def answer(port, path):
        if _strict_of(path) == '0' and port == JETBRAINS_TAB_PORT + 2:
            return 'opened projX'
        return ''
    calls = _recorder(monkeypatch, answer)
    assert jetbrains_tab_new('/tmp/proj') == 'projX'
    strict_flags = [_strict_of(path) for _, path in calls]
    assert strict_flags[:JETBRAINS_TAB_PORTS] == ['1'] * JETBRAINS_TAB_PORTS  # сначала строгий круг
    assert strict_flags[JETBRAINS_TAB_PORTS] == '0'
    assert calls[-1][0] == JETBRAINS_TAB_PORT + 2  # дальше non-strict уже не пошли


def test_attach_sends_cwd_and_session_strict_first(monkeypatch):
    """Запрос attach несёт папку, сессию tmux и strict=1 в экранированном виде."""
    calls = _recorder(monkeypatch, lambda port, path: 'opened P')
    assert jetbrains_tab_attach('/tmp/proj', 'shop') == 'P'
    [(_, path)] = calls
    assert path.startswith('/api/claude-tab/attach?')
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
    assert query == {'cwd': ['/tmp/proj'], 'session': ['shop'], 'strict': ['1']}


def test_attach_strict_only_never_opens_foreign_ide(monkeypatch):
    """strict_only: только строгий круг, чужая IDE вкладаку не получает; не вышло — пусто."""
    calls = _recorder(monkeypatch, lambda port, path: '')
    assert jetbrains_tab_attach('/tmp/proj', 'shop', strict_only=True) == ''
    assert len(calls) == JETBRAINS_TAB_PORTS
    assert all(_strict_of(path) == '1' for _, path in calls)


def test_open_returns_empty_when_all_answers_negative(monkeypatch):
    """Ни одного «opened» — пусто (старый плагин без /attach отвечает мимо)."""
    _recorder(monkeypatch, lambda port, path: 'failed')
    assert jetbrains_tab_new('/tmp/proj') == ''


# ————— http-слой —————

class _Response:
    """Ответ встроенного сервера IDE: контекстный менеджер с байтовым телом."""

    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def read(self):
        return self._body


@pytest.mark.parametrize('boom', [urllib.error.URLError('refused'), OSError('down'), ValueError('bad')])
def test_get_swallows_any_transport_failure(monkeypatch, boom):
    """Мёртвый порт, refused, битый адрес — пустой ответ вместо исключения (у IDE нет вкладки)."""
    def raise_(*_args, **_kwargs):
        raise boom
    monkeypatch.setattr(urllib.request, 'urlopen', raise_)
    assert _jetbrains_tab_get(63342, '/api/claude-tab/list') == ''


def test_get_returns_body_and_replaces_undecodable(monkeypatch):
    """Тело — текстом; битые байты utf-8 — replacement-символом, не падением."""
    monkeypatch.setattr(urllib.request, 'urlopen',
                        lambda url, timeout=None: _Response(b'hello'))
    assert _jetbrains_tab_get(63342, '/x') == 'hello'
    monkeypatch.setattr(urllib.request, 'urlopen',
                        lambda url, timeout=None: _Response(b'caf\xe9'))
    out = _jetbrains_tab_get(63342, '/x')
    assert out.startswith('caf') and len(out) == 4


# ————— CLI —————

def _run_cli(monkeypatch, capsys, fake_urlopen, *args):
    """Тот же прогон, что `python -m jetbrains_.jetbrains_tab`, но с подменённым urlopen."""
    monkeypatch.setattr(urllib.request, 'urlopen', fake_urlopen)
    monkeypatch.setattr(sys, 'argv', ['jetbrains_tab', *args])
    with pytest.raises(SystemExit) as caught:
        runpy.run_path(str(Path(__file__).with_name('jetbrains_tab.py')), run_name='__main__')
    return caught.value.code, capsys.readouterr().out


def _ide(list_by_port, select_answer=''):
    """IDE-подделка: /list по портам, select — общий ответ; прочие порты — мёртвые."""
    def fake(url, timeout=None):
        parts = urllib.parse.urlsplit(url)
        assert parts.hostname == '127.0.0.1'
        if parts.path == '/api/claude-tab/list':
            if parts.port in list_by_port:
                return _Response(list_by_port[parts.port])
        elif parts.path == '/api/claude-tab' and select_answer:
            return _Response(select_answer)
        raise urllib.error.URLError('connection refused')
    return fake


def test_cli_list_prints_rows_and_exits_zero(monkeypatch, capsys):
    code, out = _run_cli(monkeypatch, capsys,
                         _ide({JETBRAINS_TAB_PORT: b'alpha\tClaude Code\n'}), 'list')
    assert code == 0
    assert 'alpha' in out and 'Claude Code' in out


def test_cli_select_found_prints_project_and_exits_zero(monkeypatch, capsys):
    code, out = _run_cli(monkeypatch, capsys,
                         _ide({JETBRAINS_TAB_PORT: b'alpha\tClaude Code\n'}, b'selected alpha'),
                         'select', 'Claude Code')
    assert (code, out.strip()) == (0, 'alpha')


def test_cli_select_missing_tab_exits_one(monkeypatch, capsys):
    code, out = _run_cli(monkeypatch, capsys,
                         _ide({JETBRAINS_TAB_PORT: b'alpha\trunner\n'}), 'select', 'Claude Code')
    assert code == 1
    assert 'вкладки нет' in out


def test_cli_new_exits_one_without_alive_ide(monkeypatch, capsys):
    code, out = _run_cli(monkeypatch, capsys, _ide({}), 'new', '/tmp/proj')
    assert code == 1
    assert 'ни одной IDE' in out


def test_cli_without_args_prints_help_and_exits_two(monkeypatch, capsys):
    code, out = _run_cli(monkeypatch, capsys, _ide({}))
    assert code == 2
    assert 'usage' in out.lower() or 'PYTHONPATH' in out
