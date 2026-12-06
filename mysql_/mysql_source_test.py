"""`mysql_source_test`: база, описанная командой, — процесс подменён, разбор проверяем по результату.

Стратегия офлайн: `subprocess.run` — единственное место, где модуль трогает
внешний мир; подменяем его таблицей ответов. Обёртка в base64, отсев шума,
разбор TSV и отказы — чистая логика, её и проверяем, а не то, что мок звали.
"""
import base64
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

# pytest подсовывает в sys.path каталог этого файла, и `import mysql_` спотыкается
# о соседний `mysql_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import mysql_.mysql_source as mod


# ————— ask: ответ как есть —————


def test_ask_keeps_answer_and_drops_password_noise(monkeypatch):
    """Шум про пароль в командной строке — не отказ базы: его в `said` быть не должно."""
    def fake_run(cmd, **kw):
        assert kw['shell'] is True and kw['input'] == 'SELECT 1'   # команда оператора
        return SimpleNamespace(returncode=0, stdout='1\n',
                               stderr='mysql: [Warning] Using a password on the '
                                      'command line interface can be insecure.\n'
                                      'real warning\n')

    monkeypatch.setattr(subprocess, 'run', fake_run)
    got = mod.mysql_source_ask('docker exec -i db mysql -N base', 'SELECT 1')

    assert got == {'ok': True, 'out': '1\n', 'said': 'real warning'}


def test_ask_timeout_is_refusal_not_exception(monkeypatch):
    """Повисшее ssh — `ok=False` со словом про срок, а не исключение: для вызывающего это тот же отказ."""
    def fake_run(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 7)

    monkeypatch.setattr(subprocess, 'run', fake_run)
    got = mod.mysql_source_ask('ssh prod mysql', 'SELECT 1', timeout=7)

    assert got['ok'] is False and 'за 7 с' in got['said']


def test_ask_empty_sql_passes_empty_stdin(monkeypatch):
    """Команда может быть сама себе запросом: на вход уходит пустая строка, не None."""
    seen = {}

    def fake_run(cmd, **kw):
        seen['input'] = kw['input']
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    monkeypatch.setattr(subprocess, 'run', fake_run)
    mod.mysql_source_ask('mysql -e "SELECT 1"')

    assert seen['input'] == ''


# ————— rows: отказ и разбор —————


def test_rows_refusal_raises_with_what_and_said(monkeypatch):
    monkeypatch.setattr(mod, 'mysql_source_ask',
                        lambda *a, **kw: {'ok': False, 'out': '', 'said': 'ERROR 1146'})

    with pytest.raises(RuntimeError, match='столбцы: ERROR 1146'):
        mod.mysql_source_rows('src', 'SELECT 1', what='столбцы')


def test_rows_silent_refusal_says_base_silent(monkeypatch):
    """Отказ без слова — не пустота: в тексте обязан быть знак, что база молчит."""
    monkeypatch.setattr(mod, 'mysql_source_ask',
                        lambda *a, **kw: {'ok': False, 'out': '', 'said': ''})

    with pytest.raises(RuntimeError, match='база молчит'):
        mod.mysql_source_rows('src', 'SELECT 1')


def test_rows_splits_tabs_and_drops_blanks(monkeypatch):
    monkeypatch.setattr(mod, 'mysql_source_ask',
                        lambda *a, **kw: {'ok': True, 'out': 'a\tb\n\n\n\nc\n', 'said': ''})

    assert mod.mysql_source_rows('src', 'SELECT 1') == [('a', 'b'), ('c',)]


# ————— json: base64 мост —————


def test_json_wraps_query_into_to_base64(monkeypatch):
    """Обёртку делает сама функция; `;` с конца снимается, REPLACE обязателен."""
    seen = {}

    def fake_ask(source, sql, timeout=None):
        seen['sql'] = sql
        return {'ok': True, 'out': _b64([1, 2]), 'said': ''}

    monkeypatch.setattr(mod, 'mysql_source_ask', fake_ask)
    assert mod.mysql_source_json('src', 'SELECT JSON_ARRAYAGG(x) FROM t;') == [1, 2]

    assert seen['sql'].startswith("SELECT REPLACE(TO_BASE64(CAST((SELECT JSON_ARRAYAGG(x) FROM t")
    assert "AS CHAR)), '\\n', '')" in seen['sql']      # переносы снимаются в SQL
    assert not seen['sql'].rstrip().endswith(');')     # второй `;` внутрь не попал


def test_json_decodes_wrapped_and_untouched_base64(monkeypatch):
    """`TO_BASE64` переносит каждые 76 знаков и печатает их табуляцией/переносом — не беда."""
    packed = _b64({'a': 'длинное значение ' * 20})
    wrapped = '\n'.join(packed[i:i + 76] for i in range(0, len(packed), 76)) + '\n'

    monkeypatch.setattr(mod, 'mysql_source_ask',
                        lambda *a, **kw: {'ok': True, 'out': wrapped, 'said': ''})

    assert mod.mysql_source_json('src', 'SELECT x') == {'a': 'длинное значение ' * 20}


@pytest.mark.parametrize('out', ['', 'NULL\n', 'null'])
def test_json_empty_or_null_is_empty_list(monkeypatch, out):
    monkeypatch.setattr(mod, 'mysql_source_ask',
                        lambda *a, **kw: {'ok': True, 'out': out, 'said': ''})

    assert mod.mysql_source_json('src', 'SELECT x') == []


def test_json_garbage_raises_not_garbage_out(monkeypatch):
    """Мусор вместо JSON — отказ: молча отдать `None` значило бы спрятать поломку."""
    monkeypatch.setattr(mod, 'mysql_source_ask',
                        lambda *a, **kw: {'ok': True, 'out': 'не base64 вообще!!!', 'said': ''})

    with pytest.raises(RuntimeError, match='ответ не разобрался'):
        mod.mysql_source_json('src', 'SELECT x', what='сверка')


def test_json_refusal_raises(monkeypatch):
    monkeypatch.setattr(mod, 'mysql_source_ask',
                        lambda *a, **kw: {'ok': False, 'out': '', 'said': 'ERROR 1064'})

    with pytest.raises(RuntimeError, match='ERROR 1064'):
        mod.mysql_source_json('src', 'SELECT x')


# ————— константы соглашения —————


def test_noise_list_covers_password_warning():
    """Именно эта строка читалась в отчётах как ответ базы — список обязан её помнить."""
    assert any('Using a password' in one for one in mod.MYSQL_SOURCE_NOISE)


def _b64(value) -> str:
    return base64.b64encode(json.dumps(value, ensure_ascii=False).encode('utf-8')).decode()
