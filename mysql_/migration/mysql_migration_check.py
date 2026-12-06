"""
Приёмка миграций одной командой: порядок, страховки, подмены букв.

Файл миграции читает yoyo по порядку имён, а человек — глазами, и глазами не
видно, что ALTER с меткой раньше CREATE-файла лезет в таблицу, которой на свежей
базе ещё нет (панель не стартует), что файл без information_schema-страховки
вторым прогоном сломает данные, а смена метки уже применённого файла значит
тихий перепрогон. Функция открывает каталог `migrations/` так, как его видит
yoyo, и отвечает списком находок; ничего не исполняет — только читает.

Грабли, из-за которых это не grep:
* порядок наката — лексикографический по именам файлов, сверять надо его, а не
  дату в голове автора;
* `_yoyo_migration` хранит migration_id применённого файла: переименованный
  (перемеченный) файл — для yoyo новый, он применится второй раз;
* в теле запроса опасна не кириллица, а **смешанный алфавит** и невидимые
  знаки — разбор ниже.

## ⚠⚠ Кириллический псевдоним законен, и проверка на него врала

Здесь стояло «некавытированный идентификатор MySQL принимает U+0080–U+00FF,
кириллица (U+0400+) вне диапазона — `AS этап` есть синтаксическая ошибка».
Диапазон назван неверно: MySQL принимает в некавытированном имени
**U+0080–U+FFFF**, то есть `SELECT 'ДО' AS этап` отвечает `{'этап': 'ДО'}` и
так написаны метки этапов во всех миграциях этих проектов.

Цена ошибки измерена: находок `non-latin-in-query` по одному каталогу миграций
выходило **3988**, и под ними терялись две настоящие проверки — `unguarded` и
`no-stage-markers`. Проверка, срабатывающая на законном приёме, не сообщает
ничего, зато заставляет «починить» верный SQL.

Что опасно на самом деле и проверяется теперь:

* **смешанный алфавит в одном слове** — подмена буквы. Кириллическая `с` в
  `SELEСT` неотличима глазом, а запрос не применится; слово при этом выходит
  смешанным, и это ловится;
* **невидимые и похожие знаки** — неразрывный пробел, мягкий перенос, тире
  вместо минуса, «ёлочки» вместо апострофа. Их не видно вовсе, а запрос от них
  ломается молча.

Кириллица в комментариях `--`, в `COMMENT '...'` и в строковых литералах —
норма, и к ней ни одна из двух проверок не придирается.
"""
import argparse
import asyncio
import re
from pathlib import Path

from sql_.sql_split import SQL_SPLIT_QUOTES, sql_split_masked

_CREATE = re.compile(r'CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?`?(\w+)`?',
                     re.I)
_ALTER = re.compile(r'ALTER\s+TABLE\s+`?(\w+)`?', re.I)
_GUARD = re.compile(r'IF\s+NOT\s+EXISTS|INFORMATION_SCHEMA', re.I)
_MUTATES = re.compile(r'\b(?:ADD|DROP|MODIFY|CHANGE)\s+COLUMN|CREATE\s+TABLE',
                     re.I)
# Метка этапа в отчёте миграции. ⚠⚠ Русские слова наравне с английскими: проекты
# пишут `SELECT 'ДО' AS этап`, и, зная только `before`/`after`, проверка объявляла
# «нет маркеров этапов» у 78 миграций из 78 — то есть у всех до единой. Проверка,
# срабатывающая всегда, не сообщает ничего.
_STAGE = re.compile(r"'(before|after|ДО|ПОСЛЕ)'\s+AS\s+`?\w+", re.I | re.U)
_LABEL = re.compile(r'^(\d{14})_')
# Алфавиты для поиска подмены буквы. ⚠ Копия таких же в `tool_/tool_typo.py`
# осознанная (`code_rules.md`, §4.2): две копии ещё не паттерн, а общий файл
# ради трёх символьных классов связал бы приёмку миграций с линтером прозы.
_CYRILLIC = re.compile(r'[а-яёА-ЯЁ]')
_LATIN = re.compile(r'[a-zA-Z]')
_NOT_LETTER = re.compile(r'[^a-zA-Zа-яёА-ЯЁ]+')
# Невидимое и похожее, от чего запрос ломается молча: неразрывный и узкий
# пробелы, мягкий перенос, тире вместо минуса, «ёлочки» вместо апострофа,
# BOM. ⚠ Знаки рамок (U+2500) сюда не входят: они живут в комментариях.
# ⚠ Записаны escape-последовательностями, а не самими знаками: невидимый знак
# в исходнике этой константы не отличить от пробела — то есть ровно та беда,
# от которой она защищает, завелась бы в ней самой.
MYSQL_MIGRATION_CHECK_INVISIBLE = frozenset(
    '\u00a0'    # неразрывный пробел
    '\u2007'    # пробел-цифра
    '\u202f'    # узкий неразрывный пробел
    '\u00ad'    # мягкий перенос
    '\u2013'    # короткое тире вместо минуса
    '\u2014'    # длинное тире
    '\u2018\u2019'  # одинарные «ёлочки» вместо апострофа
    '\u201c\u201d'  # двойные «ёлочки» вместо кавычки
    '\ufeff'    # BOM
)
# Колонка, добавляемая этим же ALTER с не-NULL умолчанием, и новый уникальный
# ключ.
# ⚠⚠ Вместе они — примета падения на старте: умолчание даёт **всем накопленным
# строкам одно значение**, и если по остальным колонкам ключа дубли уже есть,
# ключ не построится. Миграция откатится, а приложение не поднимется — yoyo
# пробует её на каждом старте.
# ⚠⚠ Решает именно **не-NULL**, а не наличие `DEFAULT`: `DEFAULT NULL` ключ не
# ломает (`_one_value_for_all`), и проверка «просто на умолчание» звала чинить
# работающую миграцию соседа.
_ADD_UNIQUE = re.compile(r'ADD\s+UNIQUE\s+(?:KEY|INDEX)\s+`?\w+`?\s*\(', re.I)
# Автор сам пересчитал повторы перед постановкой ключа — тревожить не о чем.
# ⚠ Так защищаются на деле: `GROUP BY … HAVING COUNT(*) > 1` в @-переменную и
# ветка «ЕСТЬ ПОВТОРЫ: ключ не поставлен». Признак берётся по подсчёту, а не по
# словам сообщения: текст у каждого автора свой.
_COUNTS_DUPES = re.compile(r'HAVING\s+COUNT\s*\(\s*\*\s*\)\s*>\s*1', re.I)
_ADD_COLUMN = re.compile(r'^COLUMN\s+`?(\w+)`?', re.I)
_GENERATED = re.compile(r'GENERATED\s+ALWAYS\s+AS\s*\(', re.I)
_COMMENT_BLOCK = re.compile(r'/\*.*?\*/', re.S)
# COMMENT-литерал целиком (обычный '...' и удвоенный ''...'' внутри @sql,
# с `=` и без): его содержимое — комментарий колонки, кириллица там законна.
_COMMENT_LITERAL = re.compile(
    r"COMMENT\s*=?\s*''(?:''|[^'])*?''|COMMENT\s*=?\s*'[^']*'", re.I)


def mysql_migration_check_check(migrations_dir, applied_ids=()) -> list[dict]:
    """Каталог миграций глазами yoyo: список находок {file, kind, detail}.

    Args:
        migrations_dir: каталог с *.sql (обходятся в порядке имён).
        applied_ids: применённые id из `_yoyo_migration`; пусто — сверка
            порядка без состояния базы.

    Returns:
        [{'file', 'kind', 'detail'}, ...]; пусто — каталог чист.
    """
    files = sorted(Path(migrations_dir).glob('*.sql'))
    order = [f.name for f in files]
    texts = {f.name: f.read_text(encoding='utf-8') for f in files}
    created: dict[str, str] = {}
    for name in order:
        for t in _CREATE.findall(texts[name]):
            created.setdefault(t.lower(), name)

    findings: list[dict] = []

    def note(fname, kind, detail=''):
        findings.append({'file': fname, 'kind': kind, 'detail': detail})

    for name in order:
        raw = texts[name]
        masked = _masked_lines(raw)
        for t in {x.lower() for x in _ALTER.findall(raw)}:
            if t in created and order.index(created[t]) > order.index(name):
                note(name, 'alter-before-create',
                     f'таблица `{t}` создаётся только {created[t]}')
        # ⚠⚠ «Стоп»-находка: склеенная миграция не применится вовсе, а приложение
        # упадёт на старте вместе с ней. Стоит до прочих — остальные про
        # оформление, эта про то, доедет ли файл.
        if merged := mysql_migration_split_merged(raw):
            note(name, 'merged-statements', merged)

        if any(_MUTATES.search(l.split('--')[0]) for l in masked) \
                and not any(_GUARD.search(l.split('--')[0]) for l in masked):
            note(name, 'unguarded', 'DDL без information_schema-страховки')
        for key_cols in _unique_on_defaulted(raw):
            note(name, 'unique-on-defaulted-column',
                 f'ключ ({key_cols}) строится на колонке, где у всех '
                 'накопленных строк будет одно и то же значение. Спроси базу '
                 'прода о дублях по остальным колонкам ключа — на своей их '
                 'может не быть')
        body = '\n'.join(l.split('--')[0] for l in masked)
        if len(_STAGE.findall(body)) < 2:
            note(name, 'no-stage-markers', "нет пары SELECT 'before'/'after'")
        # ⚠ Знаки ищутся по тексту, где данные и комментарии уже погашены
        # общим разбором (`sql_split_masked`): снаружи остаётся синтаксис, и
        # любая находка в нём настоящая. Свой разбор здесь был трижды и трижды
        # ошибался — на многострочных литералах, на `\'` и на `--` внутри текста.
        for no, query in enumerate(sql_split_masked('\n'.join(masked)).splitlines(), 1):
            if words := _letters_mixed(query):
                note(name, 'mixed-alphabet-in-query',
                     f'стр. {no}: ' + ', '.join(words))
            if marks := sorted(set(query) & MYSQL_MIGRATION_CHECK_INVISIBLE):
                note(name, 'invisible-char-in-query',
                     f'стр. {no}: ' + ', '.join(f'U+{ord(c):04X}' for c in marks))
    labels: dict[str, list[str]] = {}
    for name in order:
        if m := _LABEL.match(name):
            labels.setdefault(m.group(1), []).append(name)
    for names in labels.values():
        for n in names[1:]:
            note(n, 'shared-label', f'метка {n[:14]} ещё у {names[0]}')

    applied = set(applied_ids or ())
    if applied:
        for name in order:
            if name.rsplit('.', 1)[0] not in applied:
                note(name, 're-runs-on-start',
                     'база не помнит этот id — накатится вновь')
        for a in sorted(applied - {n.rsplit('.', 1)[0] for n in order}):
            findings.append({'file': a, 'kind': 'applied-not-on-disk',
                             'detail': 'база помнит id, которого нет здесь'})
    return findings


def mysql_migration_split_merged(raw: str) -> str:
    """Склеит ли yoyo запросы этого файла. Пусто — нарежется как написано.

    Args:
        raw: текст файла миграции.

    Returns:
        str: словами, сколько запросов потеряется. Пусто — всё в порядке (или
        `sqlparse` не поставлен — тогда ответа нет вовсе, см. ⚠ ниже).

    ## ⚠⚠ Зачем: файл применяется НЕ так, как его прочитал человек

    yoyo режет файл на запросы не сам, а `sqlparse.split()` — и тот на некоторых
    выражениях теряет границу. Тогда два запроса уезжают в базу **одной** строкой,
    MySQL отвечает `1064 … near 'UPDATE …'`, миграция не применяется, а стартующее
    приложение падает вместе с ней.

    ⚠ Измерено на живой беде: файл из восьми запросов `sqlparse` 0.5.5 нарезал на
    **два**. Прод-выкладка упала, blue-green откатил слот.

    ## ⚠⚠⚠ Почему это не ловится ни глазами, ни репетицией

    Глазами — потому что файл синтаксически безупречен: точки с запятой на месте.
    Репетицией (`mysql_rehearse_run`) — потому что она гоняет файл **клиентом
    `mysql`**, а у того свой разборщик, и он то же самое принимает молча. То есть
    единственная проверка миграции шла путём, которым прод не ходит.

    ## ⚠⚠ Считается РАЗНИЦА, и только в одну сторону

    Сверяем, сколько запросов вышло у `sqlparse`, со счётом точек с запятой в
    конце строк кода — то есть с тем, как файл читает человек.

    **Меньше** — склейка: запрос не доедет. **Больше** — не беда: `sqlparse`
    иногда дробит мельче (два запроса в строке, `DELIMITER`), и каждый кусок при
    этом остаётся годным.

    ⚠ Направление измерено, а не угадано: на 295 файлах двух проектов «больше»
    встретилось 27 раз, «меньше» — ни разу, а сломанный файл ловится. Проверка,
    ругающаяся на 27 живых миграций, была бы отключена в первый же день.

    ⚠⚠ Виновата не «обратная косая» как таковая: `LIKE '10\\_x%'` режется верно, а
    `REPLACE(REPLACE(x,'\\\\','\\\\\\\\'),'a','b')` — уже нет. Разница во
    **вложенности** вызова, а её автор запроса отслеживать не обязан. Потому и
    проверяется исход, а не стиль: спрашиваем сам `sqlparse`, что у него вышло.
    """
    try:
        import sqlparse
    except ImportError:
        # ⚠ Нет разборщика — нет и ответа. Соврать «чисто» здесь хуже, чем не
        # сказать ничего, но и валить приёмку из-за необязательной зависимости
        # незачем: `sqlparse` приходит с yoyo, и где есть yoyo, есть и он.
        return ''

    # ⚠ Счёт по разбору SQL, а не по сырым строкам: `;` внутри многострочного
    # литерала — текст значения, а не граница; по сырым строкам проверяющий
    # выдумывал склейку в файле, где `sqlparse` резал всё верно.
    wanted = _statement_ends(raw)
    got = len(sqlparse.split(raw))

    if got < wanted:
        return (f'yoyo нарежет {got} запросов вместо {wanted}: часть уедет '
                f'одной строкой и не применится')

    return ''


def _statement_ends(text: str) -> int:
    """Сколько границ запросов увидит человек: `;`, которой кончается строка
    кода, — не внутри строки-литерала и не в комментарии.

    Кавычки сводятся наивно, слева направо: бэкслэш не съедает ничего. Именно
    так сводит их глаз на спаренных `REPLACE`: в аварийной строке
    `'\\','\\\\'` кавыки сходятся и `;` в хвосте настоящая, а разбор
    парами `\\X`, как в `sql_split_masked`, утаскивает ту строку в литерал до
    конца файла — и проверка пропускает настоящую склейку. Проверено на обеих
    аварийных формах: многострочный литерал с `;` внутри границы не даёт,
    вложенный `REPLACE` — даёт.
    """
    ends = 0
    quote = None
    pending = False  # `;` видна; до конца строки за ней только пробелы и хвост
    i = 0

    while i < len(text):
        char = text[i]

        if quote:
            if char == quote:
                quote = None
            i += 1
            continue

        if char in SQL_SPLIT_QUOTES:
            quote = char
            pending = False
            i += 1
            continue

        if text.startswith('--', i) or char == '#':
            end = text.find('\n', i)
            i = len(text) if end < 0 else end
            continue

        if char == ';':
            pending = True
        elif char == '\n':
            if pending:
                ends += 1
            pending = False
        elif char.strip():
            pending = False
        i += 1

    return ends + (1 if pending else 0)


def _masked_lines(raw: str) -> list[str]:
    """Строки файла, где block-комментарии и COMMENT-литералы сбиты в X
    (номера строк целы): что осталось не-latin'ицей — та правда в запросе."""
    out = _COMMENT_LITERAL.sub(lambda m: ''.join(
        '\n' if c == '\n' else 'X' for c in m.group(0)), raw)
    out = _COMMENT_BLOCK.sub(lambda m: ''.join(
        '\n' if c == '\n' else 'X' for c in m.group(0)), out)
    return out.splitlines()


def _letters_mixed(query: str) -> list[str]:
    """Слова, в которых латиница и кириллица стоят вместе, — подмена буквы.

    ⚠ Находка — именно смешанное слово, а не кириллица сама по себе:
    `SELECT 'ДО' AS этап` законен (разбор в шапке файла), а `SELEСT` с
    кириллической `с` неотличим глазом и не применится.
    """
    return sorted({word for word in _NOT_LETTER.split(query)
                   if word and _CYRILLIC.search(word) and _LATIN.search(word)})


def _unique_on_defaulted(raw: str) -> list[str]:
    """Новые уникальные ключи, опирающиеся на колонку с умолчанием.

    Returns:
        список колонок каждого опасного ключа строкой; пусто — чисто.

    ⚠⚠ Цена пропуска измерена 31.10.2026: такая миграция уронила панель на
    девять минут. Колонка `message_id INT NOT NULL DEFAULT 0` вошла в новый
    `UNIQUE`, накопленные строки получили по нулю, и две старые записи одной
    пары стали дублем — `ALTER` отказал, миграция откатилась, приложение не
    поднялось. Репетиция этого показать не могла: на своей базе дублей нет.

    ⚠⚠ Два приёма **законны, и тревоги на них нет** — проверка, срабатывающая
    на верном решении, не сообщает ничего, и этот файл уже платил за такую
    (3988 находок, см. шапку):

    * гашение генерируемой колонкой — `IF(status = 'нужное', поле, NULL)`
      убирает накопленное из ключа, потому что `NULL` в уникальном ключе
      дублем не считается;
    * свой подсчёт повторов в файле — автор пересчитал их сам и ветвится.

    Третий приём тревоги не вызывает вовсе и потому в списке не нужен:
    колонка, допускающая `NULL` (`_one_value_for_all`), накопленных из ключа
    не выводит — она их туда и не вносит.

    Избирательность измерена на 376 живых миграциях двух проектов: **ни одной
    находки**. Срабатывает только на воспроизведённой аварии и на саботаже
    каждой из лазеек.
    """
    defaulted: set[str] = set()
    guarded: set[str] = set()
    if _COUNTS_DUPES.search(raw):
        return []
    # ⚠ Разбор идёт кусками «от ADD до ADD», а не регуляркой на всю колонку:
    # тип умеет нести запятую (`DECIMAL(10,2)`) и скобки, и выражение «имя …
    # GENERATED» на них соскальзывает — ловит `COLUMN` вместо имени колонки.
    for piece in re.split(r'\bADD\s+', raw, flags=re.I)[1:]:
        m = _ADD_COLUMN.match(piece.strip())
        if not m:
            continue
        head = piece.split(';')[0]
        if (at := _GENERATED.search(head)) is not None:
            if re.search(r'\bNULL\b', _brackets_inside(head, head.find(
                    '(', at.end() - 1)), re.I):
                guarded.add(m.group(1).lower())
        elif _one_value_for_all(head):
            defaulted.add(m.group(1).lower())

    out = []
    for m in _ADD_UNIQUE.finditer(raw):
        cols = _brackets_inside(raw, m.end() - 1)
        named = {c.strip(' `\n\t').lower() for c in cols.split(',')}
        if named & defaulted and not named & guarded:
            out.append(', '.join(sorted(named)))
    return out


def _one_value_for_all(head: str) -> bool:
    """Получат ли накопленные строки от этой колонки **одно** значение.

    Args:
        head: объявление колонки от `ADD COLUMN` до конца запроса.

    ⚠⚠ `DEFAULT NULL` — **не** одно значение, а отсутствие значения, и
    уникальный ключ на такой колонке накопленных не трогает вовсе: MySQL
    пускает сколько угодно строк, где хоть одна колонка ключа `NULL`.
    Проверено опытом в обе стороны: `INT NULL DEFAULT NULL` ставит ключ поверх
    живых дублей, `INT NOT NULL DEFAULT 0` на тех же данных падает `1062`.

    Цена различения названа: не зная его, проверка объявила миной живую
    миграцию соседа (`workflow_variable_own`, `workflow_id INT NULL DEFAULT
    NULL`) — то есть позвала чинить работающее.

    ⚠ `NOT NULL` без `DEFAULT` опасен тоже: `ALTER` подставит накопленным
    неявное умолчание типа — ноль или пустую строку, — и это снова одно
    значение на всех.
    """
    if re.search(r'\bNOT\s+NULL\b', head, re.I):
        return True
    if not (at := re.search(r'\bDEFAULT\b', head, re.I)):
        return False
    return not re.match(r'\s*NULL\b', head[at.end():], re.I)


def _brackets_inside(raw: str, at: int) -> str:
    """Содержимое скобки, открытой в позиции `at`, со счётом вложенных.

    ⚠ Не `[^)]*`: у функционального индекса внутри свои скобки
    (`(IF(status = 'x', y, NULL))`), и жадность с ленью обе врут.
    """
    depth = 0
    for no in range(at, len(raw)):
        if raw[no] == '(':
            depth += 1
        elif raw[no] == ')':
            depth -= 1
            if depth == 0:
                return raw[at + 1:no]
    return ''


if __name__ == '__main__':
    ap = argparse.ArgumentParser(
        description='Приёмка каталога migrations: порядок наката, страховки, '
                    'подмены букв, перепрогон. Ничего не исполняет.')
    ap.add_argument('dir', nargs='?', default='migrations')
    ap.add_argument('--db', action='store_true',
                    help='сверить с _yoyo_migration живой базы (из .env)')
    ns = ap.parse_args()

    async def _applied() -> list[str]:
        """Применённые id из `_yoyo_migration`: адрес из .env, а когда он
       контейнерный — порт, опубликованный наружу контейнером с mysql."""
        from urllib.parse import urlparse
        import subprocess
        import pymysql
        from mysql_.mysql_ import mysql_get_url
        from mysql_.mysql_host import mysql_host_reachable
        from urllib.parse import unquote
        p = urlparse(mysql_get_url())
        host, port = p.hostname, int(p.port or 3306)
        if not mysql_host_reachable(host, port):
            got = _published_mysql(port)
            if got:
                host, port = got
        conn = pymysql.connect(host=host, port=port, user=p.username,
                               password=unquote(p.password or ''),
                               db=p.path.lstrip('/'))
        with conn.cursor() as cur:
            cur.execute('SELECT migration_id FROM _yoyo_migration')
            ids = [r[0] for r in cur.fetchall()]
        conn.close()
        return ids

    def _published_mysql(container_port: int):
        import subprocess
        done = subprocess.run(
            ['docker', 'ps', '--format', '{{.Names}}\t{{.Ports}}'],
            capture_output=True, text=True)
        for line in (done.stdout or '').splitlines():
            parts = line.split('\t')
            if len(parts) == 2 and 'mysql' in parts[0]:
                m = re.search(r'[^,]*?:(\d+)->%d/tcp' % container_port,
                              parts[1])
                if m:
                    return '127.0.0.1', int(m.group(1))
        return ()

    try:
        ids = asyncio.run(_applied()) if ns.db else ()
        found = mysql_migration_check_check(ns.dir, ids)
        for item in found:
            print(f"{item['kind']:22} {item['file']:46} {item['detail']}")
        print(f'находок: {len(found)}')
    except Exception as err:
        raise SystemExit(f'ошибка: {err}')
