"""`mysql_migration_check`: приёмка каталога миграций — офлайн, базы нет.

Файлы миграций лежат в `tmp_path`, состояние базы подаётся списком `applied_ids`.
`sqlparse` — настоящий (приходит с yoyo): склейку проверяем реальным разбором, а не
подделкой; остальная логика — чистые регулярки и решения модуля.
"""
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла; разворачиваем пути так же,
# как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pytest

import mysql_.migration.mysql_migration_check as mod
from mysql_.migration.mysql_migration_check import (
    mysql_migration_check_check, mysql_migration_split_merged,
    _brackets_inside, _one_value_for_all, _unique_on_defaulted)

# Пара маркеров этапа: без неё любая миграция — находка `no-stage-markers`.
STAGES = "SELECT 'before' AS stage;\nSELECT 'after' AS stage;\n"
# Та самая information_schema-страховка, которой проверка меряет повторный прогон.
GUARD = "SET @s := (SELECT COUNT(*) FROM information_schema.columns WHERE table_name = 't');\n"


def _dir(tmp_path, files):
    """Каталог миграций из словаря {имя: текст}: файлы ложатся ровно как названы."""
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding='utf-8')
    return tmp_path


def _kinds(findings, name=None):
    return [f['kind'] for f in findings if name is None or f['file'] == name]


# ————— порядок наката —————


def test_clean_catalog_yields_no_findings(tmp_path):
    """Чистый каталог — пустой ответ: ни одной находки на годный файл."""
    files = _dir(tmp_path, {'20240101120000_init.sql':
                            'CREATE TABLE IF NOT EXISTS `t` (`id` INT);\n' + STAGES})
    assert mysql_migration_check_check(files) == []


def test_alter_before_create_is_named(tmp_path):
    """ALTER раньше файла, создающего таблицу, — находка, названная по имени."""
    files = _dir(tmp_path, {
        '20240101120000_alter.sql': GUARD +
            'ALTER TABLE `t` ADD COLUMN `x` INT NULL;\n' + STAGES,
        '20240102120000_create.sql':
            'CREATE TABLE IF NOT EXISTS `t` (`id` INT);\n' + STAGES})
    found = mysql_migration_check_check(files)
    assert _kinds(found, '20240101120000_alter.sql') == ['alter-before-create']
    assert 'создаётся только 20240102120000_create.sql' in found[0]['detail']


def test_alter_after_create_is_not_flagged(tmp_path):
    """Тот же набор в верном порядке — находки про порядок нет."""
    files = _dir(tmp_path, {
        '20240101120000_create.sql':
            'CREATE TABLE IF NOT EXISTS `t` (`id` INT);\n' + STAGES,
        '20240102120000_alter.sql': GUARD +
            'ALTER TABLE `t` ADD COLUMN `x` INT NULL;\n' + STAGES})
    assert 'alter-before-create' not in _kinds(mysql_migration_check_check(files))


# ————— information_schema-страховка —————


@pytest.mark.parametrize('body,flagged', [
    ('ALTER TABLE `t` ADD COLUMN `x` INT NULL;\n', True),
    ('CREATE TABLE `t` (`id` INT);\n', True),
    ('ALTER TABLE `t` DROP COLUMN `x`;\n', True),
    # комментарий со словом INFORMATION_SCHEMA страховкой не считается: он стирается до поиска
    ('ALTER TABLE `t` ADD COLUMN `x` INT NULL; -- INFORMATION_SCHEMA, но в комментарии\n', True),
    ('CREATE TABLE IF NOT EXISTS `t` (`id` INT);\n', False),
    (GUARD + 'ALTER TABLE `t` ADD COLUMN `x` INT NULL;\n', False),
])
def test_mutations_without_guard_are_flagged(tmp_path, body, flagged):
    """DDL без страховки вторым прогоном опасен; со страховкой — молчим."""
    files = _dir(tmp_path, {'20240101120000_x.sql': body + STAGES})
    assert ('unguarded' in _kinds(mysql_migration_check_check(files))) is flagged


def test_word_in_comment_does_not_make_file_mutating(tmp_path):
    """`DROP COLUMN` в шапке-пояснении — не DDL: файл остаётся чистым."""
    files = _dir(tmp_path, {'20240101120000_x.sql':
                            '-- ранее тут был DROP COLUMN legacy; теперь только данные\n'
                            'INSERT INTO `t` (`a`) VALUES (1);\n' + STAGES})
    assert 'unguarded' not in _kinds(mysql_migration_check_check(files))


# ————— кириллица законна, подмена — нет —————


def test_cyrillic_aliases_and_comments_are_not_findings(tmp_path):
    """`SELECT 'ДО' AS этап` и COMMENT 'этап' — норма: 3988 ложных находок сюда."""
    files = _dir(tmp_path, {'20240101120000_x.sql':
                            "CREATE TABLE IF NOT EXISTS `t` (`id` INT) COMMENT 'этап';\n"
                            "SELECT 'ДО' AS этап;\nSELECT 'ПОСЛЕ' AS этап;\n"})
    assert mysql_migration_check_check(files) == []


def test_cyrillic_in_alter_column_comment_is_not_mixed(tmp_path):
    """Кириллица в COMMENT колонки гасится и не зовётся смешанным алфавитом."""
    files = _dir(tmp_path, {'20240101120000_x.sql':
                            "ALTER TABLE `t` ADD COLUMN `x` INT NULL COMMENT 'признак этапа';\n"
                            + GUARD + STAGES})
    assert 'mixed-alphabet-in-query' not in _kinds(mysql_migration_check_check(files))


def test_mixed_alphabet_substitution_is_named(tmp_path):
    """Кириллическая `С` внутри SELECT — находка со страницей и словом."""
    files = _dir(tmp_path, {'20240101120000_x.sql':
                            'CREATE TABLE IF NOT EXISTS `t` (`id` INT);\n'
                            "SELE\u0421T 1;\n" + STAGES})
    found = [f for f in mysql_migration_check_check(files)
             if f['kind'] == 'mixed-alphabet-in-query']
    assert len(found) == 1
    assert 'стр. 2' in found[0]['detail'] and 'SELE\u0421T' in found[0]['detail']


# ————— невидимые знаки —————


def test_invisible_char_in_code_is_named(tmp_path):
    """Неразрывный пробел в запросе назван кодом точки."""
    files = _dir(tmp_path, {'20240101120000_x.sql':
                            'CREATE\u00a0TABLE IF NOT EXISTS `t` (`id` INT);\n' + STAGES})
    found = [f for f in mysql_migration_check_check(files)
             if f['kind'] == 'invisible-char-in-query']
    assert len(found) == 1 and 'U+00A0' in found[0]['detail']


def test_invisible_char_inside_string_is_not_a_finding(tmp_path):
    """Тот же знак внутри литерала — данные, не синтаксис: находки нет."""
    files = _dir(tmp_path, {'20240101120000_x.sql':
                            "SELECT 'a\u00a0b';\n"
                            'CREATE TABLE IF NOT EXISTS `t` (`id` INT);\n' + STAGES})
    assert 'invisible-char-in-query' not in _kinds(mysql_migration_check_check(files))


# ————— маркеры этапов —————


def test_missing_stage_pair_is_flagged(tmp_path):
    """Одного маркера мало: пара before/after обязана быть в файле."""
    files = _dir(tmp_path, {'20240101120000_x.sql':
                            'CREATE TABLE IF NOT EXISTS `t` (`id` INT);\n'
                            "SELECT 'before' AS stage;\n"})
    assert 'no-stage-markers' in _kinds(mysql_migration_check_check(files))


def test_russian_stage_markers_count_as_pair(tmp_path):
    """ДО/ПОСЛЕ — та же пара: находки нет (измерено на 78 живых миграциях)."""
    files = _dir(tmp_path, {'20240101120000_x.sql':
                            'CREATE TABLE IF NOT EXISTS `t` (`id` INT);\n'
                            "SELECT 'ДО' AS этап;\nSELECT 'ПОСЛЕ' AS этап;\n"})
    assert 'no-stage-markers' not in _kinds(mysql_migration_check_check(files))


# ————— метки и состояние базы —————


def test_shared_label_is_flagged_on_the_late_file(tmp_path):
    """Два файла с одной 14-значной меткой: находка на второй, с указанием первого."""
    files = _dir(tmp_path, {
        '20240101120000_a.sql': 'CREATE TABLE IF NOT EXISTS `t` (`id` INT);\n' + STAGES,
        '20240101120000_b.sql': 'CREATE TABLE IF NOT EXISTS `z` (`id` INT);\n' + STAGES})
    found = [f for f in mysql_migration_check_check(files) if f['kind'] == 'shared-label']
    assert found == [{'file': '20240101120000_b.sql', 'kind': 'shared-label',
                      'detail': 'метка 20240101120000 ещё у 20240101120000_a.sql'}]


def test_applied_state_names_rerun_and_ghost(tmp_path):
    """Файл вне `_yoyo_migration` перепрогонется; id базы без файла — виден отдельно."""
    files = _dir(tmp_path, {'20240101120000_a.sql':
                            'CREATE TABLE IF NOT EXISTS `t` (`id` INT);\n' + STAGES})
    found = mysql_migration_check_check(files, ['ghost_id'])
    kinds = {(f['kind'], f['file']) for f in found}
    assert ('re-runs-on-start', '20240101120000_a.sql') in kinds
    assert ('applied-not-on-disk', 'ghost_id') in kinds


def test_applied_id_matching_stem_is_silent(tmp_path):
    """Id без `.sql` совпадает со stem: перепрогона нет, лишнего id нет."""
    files = _dir(tmp_path, {'20240101120000_a.sql':
                            'CREATE TABLE IF NOT EXISTS `t` (`id` INT);\n' + STAGES})
    assert mysql_migration_check_check(files, ['20240101120000_a']) == []


def test_subdirectories_are_not_inspected(tmp_path):
    """yoyo в подкаталоги не спускается: их файлы не участвуют в приёмке."""
    files = _dir(tmp_path, {'20240101120000_a.sql':
                            'CREATE TABLE IF NOT EXISTS `t` (`id` INT);\n' + STAGES})
    (files / 'local').mkdir()
    (files / 'local' / '20240101130000_seed.sql').write_text(
        'DROP TABLE `t`;\n', encoding='utf-8')
    assert all(f['file'] == '20240101120000_a.sql'
               for f in mysql_migration_check_check(files))
    assert mysql_migration_check_check(files) == []


# ————— склейка запросов (sqlparse настоящий) —————


def test_split_merged_normal_file_is_clean():
    """Обычный файл режется как написан: ответа нет."""
    assert mysql_migration_split_merged('SELECT 1;\nUPDATE t SET x = 1;\n') == ''


def test_split_merged_more_pieces_is_fine():
    """Два запроса в строке: sqlparse дробит мельче — это не беда, тихо."""
    assert mysql_migration_split_merged('SELECT 1; SELECT 2;\n') == ''


def test_split_merged_nested_backslashes_are_named():
    """Воспроизведённая авария: вложенный REPLACE съедает границу — finding есть."""
    raw = ("UPDATE t SET x = REPLACE(REPLACE(x,'\\','\\\\'),'a','b');\n"
           "UPDATE t2 SET y = 1;\n")
    msg = mysql_migration_split_merged(raw)
    assert msg and 'вместо 2' in msg


def test_split_merged_without_sqlparse_is_silent(monkeypatch):
    """Нет разборщика — нет и ответа: приёмка не падает на опциональной зависимости."""
    monkeypatch.setitem(sys.modules, 'sqlparse', None)
    assert mysql_migration_split_merged('SELECT 1;\n') == ''


@pytest.mark.xfail(strict=True, reason='BUG: mysql_migration_split_merged считает точками '
                                       'конца запроса строки, кончающиеся `;` ВНУТРИ '
                                       'многострочного литерала; для таких файлов проверка '
                                       'выдумывает склейку, которой нет (получатель режет '
                                       'верно) — ложный stop-finding')
def test_semicolon_inside_multiline_literal_is_not_a_statement_end():
    """Точка с запятой в значении — не граница: файл из двух запросов остаётся чистым."""
    raw = ("INSERT INTO `t` (`p`) VALUES ('prompt;\nsecond line');\n"
           "UPDATE `t` SET `x` = 1;\n")
    assert mysql_migration_split_merged(raw) == ''


# ————— уникальный ключ поверх колонки с умолчанием —————


@pytest.mark.parametrize('sql,expected', [
    # авария 31.10.2026: NOT NULL DEFAULT 0 — всем накопленным одно значение
    ("ALTER TABLE `t` ADD COLUMN `mid` INT NOT NULL DEFAULT 0, "
     "ADD UNIQUE KEY `u` (`mid`, `pair`);", ['mid, pair']),
    # NOT NULL без DEFAULT — тоже одно значение (неявное умолчание типа)
    ("ALTER TABLE `t` ADD COLUMN `mid` INT NOT NULL, "
     "ADD UNIQUE KEY `u` (`mid`);", ['mid']),
    # DEFAULT NULL — отсутствие значения, ключ накопленных не трогает
    ("ALTER TABLE `t` ADD COLUMN `mid` INT NULL DEFAULT NULL, "
     "ADD UNIQUE KEY `u` (`mid`, `pair`);", []),
    # гашение генерируемой колонкой с NULL — законный приём
    ("ALTER TABLE `t` ADD COLUMN `mid` INT GENERATED ALWAYS AS "
     "(IF(`s` = 'x', `y`, NULL)) STORED, ADD UNIQUE KEY `u` (`mid`);", []),
    # автор сам пересчитал повторы — тревожить не о чем
    ("ALTER TABLE `t` ADD COLUMN `mid` INT NOT NULL DEFAULT 0; "
     "SELECT `p` FROM `t` GROUP BY `p` HAVING COUNT(*) > 1; "
     "ALTER TABLE `t` ADD UNIQUE KEY `u` (`mid`);", []),
    # ключ по второй колонке: мина там, где НЕ-NULL умолчание, а не по всему ключу
    ("ALTER TABLE `t` ADD COLUMN `mid` INT NULL DEFAULT NULL, "
     "ADD COLUMN `pair` INT NOT NULL DEFAULT 0, ADD UNIQUE KEY `u` (`pair`);",
     ['pair']),
])
def test_unique_on_defaulted_matrix(sql, expected):
    """Мина зовётся только на НЕ-NULL умолчании; три законных приёма молчат."""
    assert _unique_on_defaulted(sql) == expected


def test_unique_on_defaulted_surfaces_in_check(tmp_path):
    """Находка доходит до приёмки каталога с объяснением про базу прода."""
    files = _dir(tmp_path, {'20240101120000_x.sql': GUARD +
                            'ALTER TABLE `t` ADD COLUMN `mid` INT NOT NULL DEFAULT 0, '
                            'ADD UNIQUE KEY `u` (`mid`);\n' + STAGES})
    found = [f for f in mysql_migration_check_check(files)
             if f['kind'] == 'unique-on-defaulted-column']
    assert len(found) == 1 and 'mid' in found[0]['detail']


@pytest.mark.parametrize('head,one_value', [
    ('`x` INT NOT NULL', True),                      # неявное умолчание типа — одно на всех
    ('`x` INT NOT NULL DEFAULT 0', True),
    ('`x` INT NULL DEFAULT NULL', False),             # NULL — отсутствие значения
    ('`x` VARCHAR(10) NULL', False),                  # ни NOT NULL, ни DEFAULT
    ('`x` INT NOT NULL DEFAULT NULL', True),          # NOT NULL решает, а не DEFAULT
])
def test_one_value_for_all(head, one_value):
    """Решает NOT NULL, а наличие DEFAULT: см. аварию 1062 в докстринге."""
    assert _one_value_for_all(head) is one_value


def test_brackets_inside_counts_nesting():
    """Функциональный индекс со своими скобками: возврат — содержимое внешних."""
    raw = "ADD UNIQUE KEY u ((IF(a='x',b,NULL)), y); rest"
    assert _brackets_inside(raw, raw.index('((')) == "(IF(a='x',b,NULL)), y"
    assert _brackets_inside('u ((a', 5) == ''       # незакрытая скобка — пусто, не сбой
