"""`sql_export_test`: дамп таблиц литералами — соединение подменено, текст проверяем весь.

Стратегия офлайн: `connection` приходит извне и здесь не нужен — подставляем
диктораспоряжающийся курсор. Литералы значений (NULL, bool в 1/0, кавычки через
драйвер) и структура дампа (DDL, один INSERT на таблицу, границы FK) — логика
модуля, её и проверяем по тексту.
"""
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import mysql_` спотыкается
# о соседний `mysql_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import mysql_.sql_export as mod


# ————— литерал значения —————


@pytest.mark.parametrize('value, want', [
    (None, 'NULL'),
    (True, '1'),                                  # bool — до int: он его наследник
    (False, '0'),
    (42, '42'),
    (1.5, '1.5'),
    ("o'ne", "'o\\'ne'"),                         # кавычку экранирует драйвер, не мы
    ('обычный текст', "'обычный текст'"),
    (b'\xff\xfe', "'\ufffd\ufffd'"),              # байты — через utf-8 с заменой
])
def test_value_literals(value, want):
    assert mod.sql_export_value(value) == want


# ————— дамп —————


def test_dump_carries_header_and_fk_guard():
    text = mod.sql_export_tables(_Conn({'users': []}), ['users'], database='app')

    assert text.startswith('-- Backup (pymysql fallback)\n')
    assert '-- Database: app\n' in text
    assert 'SET NAMES utf8mb4;\n' in text
    assert text.index('SET FOREIGN_KEY_CHECKS = 0;') < text.index('DROP TABLE')
    assert text.rstrip().endswith('SET FOREIGN_KEY_CHECKS = 1;')


def test_dump_table_is_ddl_then_one_insert():
    rows = [{'id': 1, 'name': "o'ne"}, {'id': None, 'name': True}]
    text = mod.sql_export_tables(_Conn({'users': rows}), ['users'])

    assert 'DROP TABLE IF EXISTS `users`;' in text
    assert 'CREATE TABLE `users` (`id` int)' in text      # DDL — у базы, а не нафантазирован
    assert 'INSERT INTO `users` (`id`, `name`) VALUES\n' in text
    assert "  (1, 'o\\'ne'),\n  (NULL, 1);\n" in text     # одна команда на все строки


def test_dump_empty_table_is_ddl_only():
    text = mod.sql_export_tables(_Conn({'users': []}), ['users'])

    assert 'INSERT INTO' not in text
    assert 'DROP TABLE IF EXISTS `users`;' in text


def test_dump_tables_follow_given_order():
    text = mod.sql_export_tables(_Conn({'b': [], 'a': []}), ['b', 'a'])

    assert text.index('TABLE: b') < text.index('TABLE: a')


# ————— подставной —————


class _Conn:
    """Соединение с dict-курсором: ответ зависит от запроса, как у живого сервера."""

    def __init__(self, tables):
        self.tables = tables
        self.table = ''

    def cursor(self):
        return _Cur(self)


class _Cur:
    def __init__(self, conn):
        self.conn = conn
        self.rows = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql):
        self.conn.table = sql.split('`')[1]
        if 'CREATE' in sql:
            self.rows = [{'Table': self.conn.table,
                          'Create Table': f'CREATE TABLE `{self.conn.table}` (`id` int)'}]
        else:
            self.rows = self.conn.tables[self.conn.table]

    def fetchone(self):
        return self.rows[0]

    def fetchall(self):
        return self.rows
