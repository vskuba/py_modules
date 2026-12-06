"""`mysql_migration_seed`: раскладка наполнения в INSERT IGNORE — чистая логика, без базы.

Дубли, порядок, экранирование и честный счётчик строк — договор модуля целиком
текстовый; `sql` сверяется строкой, чтобы регрессия в кавычках была видна.
"""
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла; разворачиваем пути так же,
# как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest

from mysql_.migration.mysql_migration_seed import mysql_migration_seed


def test_scalar_rows_keep_order_and_custom_column():
    """Скаляры — одна колонка по порядку; column задаётся именем из схемы."""
    got = mysql_migration_seed(['улица', 'сад'], 'places', column='name')
    assert got['sql'] == ("INSERT IGNORE INTO `places` (`name`) VALUES\n"
                          "('улица'),\n('сад');")
    assert (got['before'], got['after'], got['columns']) == (2, 2, ['name'])


def test_duplicates_collapse_with_counter():
    """Дубль слова в словаре не едет в базу дублем: before-after и есть сверка."""
    got = mysql_migration_seed(['студия', 'студия', 'улица'], 'words')
    assert got['sql'] == ("INSERT IGNORE INTO `words` (`word`) VALUES\n"
                          "('студия'),\n('улица');")
    assert (got['before'], got['after']) == (3, 2)


def test_dict_rows_columns_from_first_row():
    """Словари: колонки — ключи первой строки, порядок ключей = порядок колонок."""
    got = mysql_migration_seed([{'word': 'сад', 'kind': 'park'},
                                {'word': 'сад', 'kind': 'park'},   # дубль — схлопнется
                                {'word': 'дом', 'kind': None}], 'objects')
    assert got['columns'] == ['word', 'kind']
    assert got['sql'] == ("INSERT IGNORE INTO `objects` (`word`, `kind`) VALUES\n"
                          "('сад', 'park'),\n('дом', NULL);")
    assert (got['before'], got['after']) == (3, 2)


@pytest.mark.parametrize('value,literal', [
    ("d'on", "'d''on'"),          # апостроф удваивается
    ('a\\b', "'a\\\\b'"),         # обратная косая тоже удваивается
    (None, 'NULL'),
    (True, '1'),                  # bool решается до int: не `True` в текст
    (False, '0'),
    (5, '5'),
    (1.5, '1.5'),
    (42, '42'),
])
def test_literals(value, literal):
    """Каждый скаляр в литерал по-MySQL: кавычки удвоены, None — NULL."""
    got = mysql_migration_seed([value], 't')
    assert got['sql'].endswith(f'VALUES\n({literal});')


def test_empty_rows_yield_no_statement():
    """Пусто — пустая строка, а не `INSERT ... VALUES;` с синтаксической ошибкой."""
    assert mysql_migration_seed([], 't') == {'sql': '', 'before': 0, 'after': 0,
                                             'columns': ['word']}
    assert mysql_migration_seed(None, 't')['sql'] == ''


def test_scalar_and_dict_dedup_are_same_key_path():
    """Один и тот же кортеж значений — один раз, хоть скаляром, хоть словарём."""
    assert mysql_migration_seed(['a', 'a', 'b'], 't')['after'] == 2
    assert mysql_migration_seed([{'word': 'a'}, {'word': 'a'}, {'word': 'b'}],
                                't')['after'] == 2
