"""`mysql_rehearse_test`: прогон миграции на копии — команды подставлены, сверка своя.

Стратегия офлайн: `subprocess.run` — подменный; а сверка прогонов (`_after`),
достройка таблиц по внешним ключам, фильтр имён и то, что отказ миграции —
не авария, а результат — логика модуля, её и проверяем.
"""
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

import mysql_.mysql_rehearse as mod


# ————— имена таблиц: единственная защита от склейки —————


@pytest.mark.parametrize('name,expected', [
    ('users', True),
    ('users2', True),
    ('shop.users', True),
    ("users'; DROP TABLE y; --", False),
    ('user-name', False),
    ('users.', False),
    ('', False),
    ('таблица', False),
])
def test_name_ok(name, expected):
    assert mod._name_ok(name) is expected


# ————— достройка таблиц по внешним ключам —————


def test_tables_adds_parents_from_source(monkeypatch):
    seen = _fake_run(monkeypatch, stdout='roles\n')

    got = mod.mysql_rehearse_tables(['users', 'logs'], 'dump --sql={sql}')

    assert got == ['logs', 'roles', 'users']
    assert "TABLE_NAME IN ('users', 'logs')" in seen['commands'][0]
    assert '{sql}' not in seen['commands'][0]


def test_tables_drops_names_unfit_for_sql_text(monkeypatch):
    seen = _fake_run(monkeypatch, stdout='')

    mod.mysql_rehearse_tables(["users", "x'; DROP TABLE y; --"], 'dump --sql={sql}')

    assert "IN ('users')" in seen['commands'][0]  # чужой SQL в текст запроса не уйдёт
    assert 'DROP' not in seen['commands'][0]


def test_tables_all_junk_skips_question(monkeypatch):
    seen = _fake_run(monkeypatch, stdout='')

    assert mod.mysql_rehearse_tables(['user-name'], 'dump') == []
    assert seen['commands'] == []


# ————— прогон —————


def test_run_resets_dumps_then_applies_twice(tmp_path, monkeypatch):
    migration = tmp_path / 'step.sql'
    migration.write_text('ALTER TABLE t;', encoding='utf-8')
    seen = {'commands': [], 'payloads': []}

    def fake_run(command, timeout):
        seen['commands'].append(command)
        return 'ДАМП' if command.startswith('dump') else ''

    def fake_feed(command, payload):
        seen['payloads'].append(payload)
        return 'ДО 5\nПОСЛЕ 7' if payload == 'ДАМП' else 'ДО 0\nПОСЛЕ 7'

    monkeypatch.setattr(mod, '_run', fake_run)
    monkeypatch.setattr(mod, '_feed', fake_feed)

    got = mod.mysql_rehearse_run(str(migration), 'dump {sql}', 'mysql -e source', 'reset')

    assert got['idempotent'] is True  # «ДО» разное — это норма, сверяется «ПОСЛЕ»
    assert seen['commands'] == ['reset', 'dump ']  # сброс до среза, а не после
    assert seen['payloads'] == ['ДАМП', 'ALTER TABLE t;', 'ALTER TABLE t;']


def test_run_empty_dump_is_spoiled_copy(tmp_path, monkeypatch):
    migration = tmp_path / 'm.sql'
    migration.write_text('X', encoding='utf-8')
    monkeypatch.setattr(mod, '_run', lambda command, timeout: '')
    monkeypatch.setattr(mod, '_feed', lambda command, payload: 'недосягаемо')

    with pytest.raises(RuntimeError, match='дамп пуст: проверьте команду снятия среза'):
        mod.mysql_rehearse_run(str(migration), 'dump', 'apply', 'reset')


def test_run_flags_second_run_differing(tmp_path, monkeypatch):
    migration = tmp_path / 'm.sql'
    migration.write_text('X', encoding='utf-8')
    answers = ['заливка', 'ДО 0\nПОСЛЕ 5\n', 'ДО 5\nПОСЛЕ 6\n']
    monkeypatch.setattr(mod, '_run', lambda command, timeout: 'ДАМП')
    monkeypatch.setattr(mod, '_feed', lambda command, payload: answers.pop(0))

    assert mod.mysql_rehearse_run(str(migration), 'dump', 'apply', 'reset')['idempotent'] is False


# ————— команды —————


def test_run_failing_command_raises_with_stderr(monkeypatch):
    seen = _fake_shell(monkeypatch, returncode=1, stderr=' mysqldump: сбой ')

    with pytest.raises(RuntimeError, match='сбой'):
        mod._run('mysqldump db > f', 600)
    assert seen['shell'] is True and seen['timeout'] == 600


def test_run_returns_stdout_on_success(monkeypatch):
    _fake_shell(monkeypatch, returncode=0, stdout='таблицы…')

    assert mod._run('ls', 60) == 'таблицы…'


def test_feed_keeps_failure_as_result_not_exception(monkeypatch):
    # Отказ миграции — это и есть результат репетиции: показать, а не спрятать.
    seen = _fake_shell(monkeypatch, returncode=1, stdout='часть сделана\n',
                       stderr='ERROR 1054 при 0x8d')

    got = mod._feed('mysql', 'ALTER TABLE t;')

    assert 'часть сделана' in got and 'ERROR 1054' in got
    assert seen['input'] == 'ALTER TABLE t;'
    assert seen['errors'] == 'replace' and seen['timeout'] == mod.MYSQL_REHEARSE_APPLY_TIMEOUT


def test_feed_survives_missing_streams(monkeypatch):
    _fake_shell(monkeypatch, returncode=0, stdout=None, stderr=None)

    assert mod._feed('mysql', 'X') == ''


# ————— сверка прогонов —————


def test_after_ignores_before_lines():
    # «ДО» по смыслу обязано меняться: второй прогон видит уже свою работу.
    assert mod._after('ДО 0\nПОСЛЕ 5\n') == mod._after('ДО 100\nПОСЛЕ 5\n')


def test_after_catches_value_under_the_label():
    # В вертикальном выводе (`\G`) значение стоит под строкой метки.
    assert mod._after('ПОСЛЕ x\n  a: 1') != mod._after('ПОСЛЕ x\n  a: 2')
    assert mod._after('служебное\nAFTER it\n  a: 1') == mod._after('другое\nAFTER it\n  a: 1')


def test_after_without_markers_compares_everything():
    # У миграции может не быть проверочных строк — лучше лишняя тревога.
    assert mod._after('раз\n\nдва  \n') == mod._after('раз\nдва')
    assert mod._after('раз\nдва') != mod._after('раз\nтри')


# ————— отчёт —————


def test_format_shows_both_runs_and_verdict():
    out = mod.mysql_rehearse_format({'clean': 'а', 'again': None, 'idempotent': False})

    assert '── чистый прогон\nа' in out
    assert '── повтор\n(без вывода)' in out
    assert 'идемпотентна: ⚠ НЕТ' in out

    assert 'идемпотентна: да' in mod.mysql_rehearse_format({'idempotent': True})


def test_timeout_constants_are_generous():
    # Срез через ssh и долгая миграция — секунды и минуты, обрывать их нельзя.
    assert mod.MYSQL_REHEARSE_DUMP_TIMEOUT == 600
    assert mod.MYSQL_REHEARSE_APPLY_TIMEOUT == 900


# ————— запуск как программы —————


def test_cli_help_exits_zero():
    root = str(Path(__file__).resolve().parents[1])
    got = subprocess.run([sys.executable, '-m', 'mysql_.mysql_rehearse', '--help'],
                         cwd=root, capture_output=True, text=True, timeout=60)
    assert got.returncode == 0 and 'usage' in got.stdout.lower()


# ————— помощники —————


def _fake_run(monkeypatch, stdout=''):
    """Подменяет `_run` модуля: журнал команд, вывод по умолчанию."""
    seen = {'commands': []}

    def fake(command, timeout):
        seen['commands'].append(command)
        return stdout

    monkeypatch.setattr(mod, '_run', fake)

    return seen


def _fake_shell(monkeypatch, returncode=0, stdout='', stderr=''):
    """Подменяет `subprocess.run` модуля; возвращает журнал именованных аргументов."""
    seen = {}

    def fake(command, **kw):
        seen.update(kw)
        return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(mod, 'subprocess', SimpleNamespace(run=fake))

    return seen
