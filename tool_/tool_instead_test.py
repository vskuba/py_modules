"""Тесты `tool_instead`: приметы, границы namespace, отбор кандидатов, отчёт — офлайн.

Опись подставная, живой `tool_catalog` не сканируется вовсе: находки детерминированные,
прогон — доли секунды, без дерева репозитория. А вот сведение слов живое: `_kinship` и
`_tokens` из `tool_find` работают как есть — на подделанной описи проверяется именно их
связка с приметами, а не мок.
"""
import io
import sys

import tool_.tool_instead as instead
from tool_.tool_instead import TOOL_INSTEAD_LIMIT, TOOL_INSTEAD_MARKS, tool_instead, tool_instead_format, tool_instead_marks


# ————— срабатывание примет —————

def test_empty_code_finds_nothing():
    """Пустой текст (и None) — пусто, и опись ради этого не зовётся."""
    for code in ('', '   \n\t ', None):
        assert tool_instead(code) == []


def test_mark_fires_and_names_candidates(monkeypatch):
    """`mysqldump … | gzip` — примета дампа, кандидат из `mysql_/` назван по пути и имени."""
    _catalog(monkeypatch, [_func('mysql_/mysql_dump.py', 'mysql_dump_run', 'Дамп: выгрузка таблиц на диск.')])
    found = tool_instead('mysqldump prod | gzip > /tmp/d.gz')
    assert [one['mark'] for one in found] == ['дамп выгрузка таблиц']
    [hit] = found
    assert hit['line'] == 'mysqldump prod | gzip > /tmp/d.gz'
    assert hit['tools'][0]['where'] == 'mysql_/mysql_dump.py'
    assert hit['tools'][0]['name'] == 'mysql_dump_run'


def test_namespace_border_holds_candidates(monkeypatch):
    """Слово «таблиц» из приметы дампа не выводит за `mysql_/sql_`: adb-таймлайн — не дампер."""
    adb = _func('adb_/adb_burst_timeline.py', 'adb_burst_timeline', 'Разложить серию кадров в таблицу метрик')
    _catalog(monkeypatch, [adb])
    assert tool_instead('mysqldump prod | gzip') == []          # одна чужая строка — выдача пуста

    _catalog(monkeypatch, [adb, _func('mysql_/mysql_dump.py', 'mysql_dump_run', 'Дамп: выгрузка таблиц.')])
    found = tool_instead('mysqldump prod | gzip')
    assert [t['where'] for hit in found for t in hit['tools']] == ['mysql_/mysql_dump.py']


def test_topic_rows_are_not_candidates(monkeypatch):
    """Тема из `docs/` с теми же словами — не функция: в выдаче её нет."""
    _catalog(monkeypatch, [{'kind': 'topic', 'where': 'docs/web_shot.md', 'name': 'web_shot.md',
                            'summary': 'страница скрипт снимок вход'}])
    assert tool_instead('page.goto(url)') == []


def test_unmarked_code_gets_nothing(monkeypatch):
    """Код без примет — пусто, каким бы полным ни был каталог."""
    _catalog(monkeypatch, [_func('mysql_/mysql_dump.py', 'mysql_dump_run', 'Дамп: выгрузка таблиц.')])
    assert tool_instead('echo hello') == []


def test_first_match_line_reported_stripped(monkeypatch):
    """Строка — первое вхождение приметы, обрезанная по краям; повтор той же приметы не дублирует."""
    _catalog(monkeypatch, [_func('mysql_/mysql_dump.py', 'mysql_dump_run', 'Дамп: выгрузка таблиц.')])
    found = tool_instead('mysqldump a | gzip\n  mysqldump b | gzip\n')
    assert [hit['line'] for hit in found] == ['mysqldump a | gzip']


def test_long_line_truncated_with_ellipsis(monkeypatch):
    """Длинная строка режется на 100 знаков с многоточием — отчёт не должен распухать."""
    _catalog(monkeypatch, [_func('http_/http_client.py', 'http_client_request',
                                 'Общий транспорт: соединения переиспользует.')])
    [hit] = tool_instead('curl -X POST ' + 'x' * 150)
    assert hit['line'].startswith('curl -X POST')
    assert hit['line'].endswith('…') and len(hit['line']) == 101


def test_two_marks_reported_in_mark_order(monkeypatch):
    """Две приметы — две находки в порядке списка примет, а не строк кода."""
    _catalog(monkeypatch, [
        _func('ssh_/ssh_x.py', 'ssh_x_run', 'Скрипт на удалённом хосте в контейнере.'),
        _func('mysql_/mysql_dump.py', 'mysql_dump_run', 'Дамп: выгрузка таблиц.'),
    ])
    found = tool_instead('ssh host bash -s << "EOF"\nmysqldump db | gzip\n')
    assert [hit['mark'] for hit in found] == ['дамп выгрузка таблиц', 'скрипт на удалённом хосте контейнере']


# ————— отбор кандидатов внутри приметы —————

def test_pick_ranks_by_words_then_path():
    """Вес — число совпавших слов; при равном весе порядок задаёт путь; темы не считаются."""
    rows = [
        _func('web_/b_hi.py', 'web_b', 'страница скрипт снимок'),
        _func('web_/a_hi.py', 'web_a', 'скрипт страница вход'),
        _func('web_/c_1.py', 'web_c1', 'страница'),
        _func('web_/c_2.py', 'web_c2', 'вход'),
        _func('web_/c_3.py', 'web_c3', 'снимок'),
        {'kind': 'topic', 'where': 'docs/page.md', 'name': 'page.md', 'summary': 'страница скрипт снимок вход'},
    ]
    got = [one['name'] for one in instead._pick(rows, ('web_/',), 'страница скрипт снимок вход')]
    assert got == ['web_a', 'web_b', 'web_c1']          # лимит 3 — лишние отсеяны, тема — тоже


def test_pick_without_namespace_searches_everywhere():
    """Где пусто — ищем по всему слою, фильтр namespace не режет."""
    rows = [_func('adb_/adb_x.py', 'adb_x', 'Разложить кадры в таблицу')]
    assert [one['name'] for one in instead._pick(rows, (), 'таблиц')] == ['adb_x']


def test_pick_ignores_words_shorter_than_limit():
    """Слова короче `TOOL_INSTEAD_MIN_WORD` — шум: совпадение только по ним веса не даёт."""
    rows = [_func('ns_/a.py', 'noise_only', 'на и из'), _func('ns_/b.py', 'real_hit', 'дамп')]
    got = [one['name'] for one in instead._pick(rows, ('ns_/',), 'на и из дамп')]
    assert got == ['real_hit']


# ————— отчёт —————

def test_format_empty_points_to_tool_find():
    """Пустая выдача обязана объяснять: это не «готового нет», а «приметы нет в списке»."""
    text = tool_instead_format([])
    assert 'tool_find' in text and 'не значит' in text


def test_format_lists_candidates_and_warning():
    """Находка: строка кода, `→ путь:имя`, докстринг и пометка «кандидаты, а не приговор»."""
    found = [{'mark': 'дамп выгрузка таблиц', 'line': 'mysqldump db | gzip',
              'tools': [{'where': 'mysql_/mysql_dump.py', 'name': 'mysql_dump_run',
                         'summary': 'Выгрузить дампы таблиц.'}]}]
    text = tool_instead_format(found)
    assert 'Похоже, это уже умеют:' in text
    assert 'mysqldump db | gzip' in text
    assert '→ mysql_/mysql_dump.py:mysql_dump_run' in text
    assert 'Выгрузить дампы таблиц.' in text
    assert 'кандидаты, а не приговор' in text


def test_marks_lists_best_per_mark(monkeypatch):
    """--marks: ровно по строке на примету; у описанной — `путь:имя`, у глухой — пусто."""
    _catalog(monkeypatch, [_func('mysql_/mysql_dump.py', 'mysql_dump_run', 'Дамп: выгрузка таблиц.')])
    rows = tool_instead_marks()
    assert len(rows) == len(TOOL_INSTEAD_MARKS)
    assert rows[0] == {'mark': 'дамп выгрузка таблиц', 'tool': 'mysql_/mysql_dump.py:mysql_dump_run'}
    assert any(one['tool'] == '' for one in rows[1:])


# ————— CLI —————

def test_cli_file_reports_candidates(tmp_path, monkeypatch, capsys):
    """Файл аргументом: находка напечатана, код выхода 0."""
    _catalog(monkeypatch, [_func('web_/web_shot.py', 'web_shot', 'Снимок: страница скрипт снимок вход.')])
    path = tmp_path / 'script.py'
    path.write_text('page.goto(url)\n', encoding='utf-8')
    monkeypatch.setattr(sys, 'argv', ['tool_instead', str(path)])
    assert instead.main() == 0
    out = capsys.readouterr().out
    assert 'Похоже, это уже умеют:' in out and 'web_/web_shot.py:web_shot' in out


def test_cli_stdin_uses_text(monkeypatch, capsys):
    """Без файла читаем stdin; примет нет — тот же поясняющий текст, что и у format."""
    _catalog(monkeypatch, [])
    monkeypatch.setattr(sys, 'argv', ['tool_instead'])
    monkeypatch.setattr(sys, 'stdin', io.StringIO('echo hello'))
    assert instead.main() == 0
    assert 'Примет не нашлось' in capsys.readouterr().out


def test_cli_missing_file_returns_1(monkeypatch, capsys):
    """Файла нет — названо и код 1, а не молчаливый ноль."""
    monkeypatch.setattr(sys, 'argv', ['tool_instead', '/nonexistent/tool_instead_zz.py'])
    assert instead.main() == 1
    assert 'Нет файла' in capsys.readouterr().out


def test_cli_marks_prints_table(monkeypatch, capsys):
    """--marks: строка на каждую примету, у описанной — стрелка с кандидатом."""
    _catalog(monkeypatch, [_func('mysql_/mysql_dump.py', 'mysql_dump_run', 'Дамп: выгрузка таблиц.')])
    monkeypatch.setattr(sys, 'argv', ['tool_instead', '--marks'])
    assert instead.main() == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == len(TOOL_INSTEAD_MARKS)
    assert '→ mysql_/mysql_dump.py:mysql_dump_run' in lines[0]


# ── детали реализации ──

def _catalog(monkeypatch, rows) -> None:
    """Опись-подделка: живой слой не сканируется вовсе."""
    monkeypatch.setattr(instead, 'tool_catalog', lambda root=None: rows)


def _func(where: str, name: str, summary: str) -> dict:
    """Запись описи вида `func` — ровно те поля, что читает `_pick`."""
    return {'kind': 'func', 'where': where, 'name': name, 'summary': summary, 'text': summary}
