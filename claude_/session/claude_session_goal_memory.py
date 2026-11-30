"""Память агентов между целями: факты и уроки, чтобы не наступать на те же грабли.

Долгие цели (Goal) пересекаются: ретроспектива держит одну цель от повторов, но в большем
радиусе другая цель наступит на те же грабли — «сайт баунти X — фейк, выплат нет» один агент
выяснял час, следующий пойдёт туда же. Память — общая на все цели, проекты и субагентов
этой машины.

Хранится в одном файле SQLite (`CLAUDE_SESSION_GOAL_MEMORY_DB`), не в `~/.cache` — кэш
одноразовый, а память ценная. Запись — ключ сущности (домен, площадка; может быть пуст),
вид, текст, теги, цель-источник, счётчик пользы и **вектор смысла**. Поиск смешанный:

* **ключ** — точная проверка сущности: «bounty-x.com» до любого действия с сайтом;
* **смысл** — косинус векторов многоязычной модели (та же MiniLM, что в Qdrant RhapsodyAi):
  та же ловушка другими словами и на другом языке находится;
* **слова** — FTS5, прибавка к баллу при совпадении слов.

⚠ Сервер Qdrant не нужен: записей сотни-тысячи, перебор векторов в памяти — миллисекунды,
а память не зависит от того, поднят ли стек RhapsodyAi.
⚠ Модели в системном Python нет: команда сама перезапускается в своём окружении
(`CLAUDE_SESSION_GOAL_MEMORY_VENV`, fastembed); веса — локально (`…_MODELS`), без сети.
⚠ Дубли: запись, близкая к существующей (тот же ключ или смысл выше
`CLAUDE_SESSION_GOAL_MEMORY_SAME`), не плодится — старая обновляется, счётчик растёт.

⚠ Только по-английски и в нижнем регистре: текст, теги, ключ и запросы приводятся к
нижнему регистру, кириллица отклоняется. Один язык — модель различает точнее, слова
совпадают без оглядки на регистр, записи разных агентов сопоставимы.

Виды: `fact` (факт о сущности), `dead_end` (тупик и почему), `lesson` (обобщённый урок),
`works` (что сработало), `resource` (площадка, инструмент), `answer` (ответ человека —
другая цель не переспросит).

```bash
M="python3 -m claude_.session.claude_session_goal_memory"
$M check  bounty-x.com                       # всё о сущности, точно по ключу
$M search "bounty platforms registration" [--kind answer] [--limit 5]
$M add bounty-x.com fact "fake bounty site: no payouts, no point registering" \\
       --tags bounty,scam --goal "earn 5 usd"
$M add - lesson "microtask platforms require kyc: impossible without the human's passport" --tags kyc
$M forget <номер>     ·     $M recent [--limit 20]
```
"""
import os
import re
import sqlite3
import sys
import time

# Где память и чем считать векторы.
CLAUDE_SESSION_GOAL_MEMORY_HOME = '~/.local/share/claude-goal'
CLAUDE_SESSION_GOAL_MEMORY_DB = f'{CLAUDE_SESSION_GOAL_MEMORY_HOME}/memory.sqlite'
CLAUDE_SESSION_GOAL_MEMORY_VENV = f'{CLAUDE_SESSION_GOAL_MEMORY_HOME}/venv/bin/python'
CLAUDE_SESSION_GOAL_MEMORY_MODELS = f'{CLAUDE_SESSION_GOAL_MEMORY_HOME}/models'
CLAUDE_SESSION_GOAL_MEMORY_MODEL = 'sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'
CLAUDE_SESSION_GOAL_MEMORY_KINDS = ('fact', 'dead_end', 'lesson', 'works', 'resource', 'answer')
# Кириллица в записи или запросе — отказ: память только английская.
CLAUDE_SESSION_GOAL_MEMORY_FOREIGN = re.compile(r'[а-яёіїєґ]', re.IGNORECASE)
# Порог выдачи. MiniLM различает слабо (на русских перефразах урок про KYC — 0.29, мусор —
# 0.25; английский точнее). Пропуск грабель дороже лишней строки (агент отбросит её сам,
# балл виден), поэтому порог низкий, а слова и ключ добавляют к баллу.
CLAUDE_SESSION_GOAL_MEMORY_MIN = 0.27
# Выше — та же запись: обновить, а не плодить.
CLAUDE_SESSION_GOAL_MEMORY_SAME = 0.85
# Прибавки к баллу: совпадение слов (FTS5, по началу слова — «registering» = «registration») и
# ключ сущности, упомянутый в запросе.
CLAUDE_SESSION_GOAL_MEMORY_STEM = 6
CLAUDE_SESSION_GOAL_MEMORY_WORDS = 0.10
CLAUDE_SESSION_GOAL_MEMORY_KEYED = 0.30

_model = None


def claude_session_goal_memory_key(value: str) -> str:
    """Ключ сущности: домен без схемы, `www.` и пути, в нижнем регистре; не адрес — как есть, сжатый."""
    value = (value or '').strip().lower()
    if value in ('', '-'):
        return ''
    match = re.match(r'^(?:[a-z]+://)?(?:www\.)?([^/\s?#]+\.[a-z]{2,})(?:[/?#].*)?$', value)
    return match.group(1) if match else ' '.join(value.split())


def claude_session_goal_memory_add(key: str, kind: str, text: str, tags: str = '', goal: str = '',
                                   session: str = '') -> dict:
    """Записать факт или урок; близкий к существующему — обновить его. `{id, state: new|merged}`."""
    if kind not in CLAUDE_SESSION_GOAL_MEMORY_KINDS:
        raise ValueError(f'вид {kind}: один из {", ".join(CLAUDE_SESSION_GOAL_MEMORY_KINDS)}')
    text = _claude_session_goal_memory_english(text, 'текст')
    if not text:
        raise ValueError('пустой текст')
    goal = _claude_session_goal_memory_english(goal, 'цель')
    key = claude_session_goal_memory_key(_claude_session_goal_memory_english(key, 'ключ'))
    tags = ','.join(tag.strip() for tag in _claude_session_goal_memory_english(tags, 'теги').split(',') if tag.strip())
    vector = _claude_session_goal_memory_embed([f'{key} {text} {tags}'])[0]
    now = time.time()
    with _claude_session_goal_memory_db() as db:
        same = _claude_session_goal_memory_same(db, key, vector)
        if same:
            # Текст и вид — новые (свежее знание), цель-источник — прежняя, если новой нет; теги — вместе.
            old = db.execute('SELECT tags, goal, session FROM memory WHERE id=?', (same,)).fetchone()
            tags = ','.join(dict.fromkeys([tag for tag in (old['tags'] or '').split(',') + tags.split(',') if tag]))
            db.execute('UPDATE memory SET kind=?, text=?, tags=?, goal=?, session=?, at=?, hits=hits+1, vec=? '
                       'WHERE id=?', (kind, text, tags, goal or old['goal'], session or old['session'], now,
                                      vector.tobytes(), same))
            db.execute('DELETE FROM memory_fts WHERE rowid=?', (same,))
            db.execute('INSERT INTO memory_fts(rowid, key, text, tags) VALUES (?, ?, ?, ?)', (same, key, text, tags))
            return {'id': same, 'state': 'merged'}
        cursor = db.execute('INSERT INTO memory(key, kind, text, tags, goal, session, at, hits, used_at, vec) '
                            'VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?)',
                            (key, kind, text, tags, goal, session, now, vector.tobytes()))
        db.execute('INSERT INTO memory_fts(rowid, key, text, tags) VALUES (?, ?, ?, ?)',
                   (cursor.lastrowid, key, text, tags))
        return {'id': cursor.lastrowid, 'state': 'new'}


def claude_session_goal_memory_check(key: str) -> list:
    """Всё о сущности — точно по ключу (`bounty-x.com`, `https://www.bounty-x.com/join` — одно)."""
    key = claude_session_goal_memory_key(key)
    if not key:
        return []
    with _claude_session_goal_memory_db() as db:
        rows = [dict(row) for row in db.execute(
            'SELECT id, key, kind, text, tags, goal, at, hits FROM memory WHERE key=? ORDER BY at DESC', (key,))]
        _claude_session_goal_memory_used(db, [row['id'] for row in rows])
    return rows


def claude_session_goal_memory_search(query: str, kind: str = '', limit: int = 5) -> list:
    """Поиск по смыслу, словам и ключу сразу: `[{id, key, kind, text, tags, goal, at, hits, score}]`."""
    import numpy
    query = _claude_session_goal_memory_english(query, 'запрос')
    with _claude_session_goal_memory_db() as db:
        rows = [dict(row) for row in db.execute(
            'SELECT id, key, kind, text, tags, goal, at, hits, vec FROM memory' + (' WHERE kind=?' if kind else ''),
            (kind,) if kind else ())]
        if not rows:
            return []
        words = _claude_session_goal_memory_words(db, query)
        target = _claude_session_goal_memory_embed([query])[0]
        for row in rows:
            row['score'] = float(numpy.frombuffer(row.pop('vec'), dtype=numpy.float32) @ target)
            row['score'] += CLAUDE_SESSION_GOAL_MEMORY_WORDS if row['id'] in words else 0
            row['score'] += CLAUDE_SESSION_GOAL_MEMORY_KEYED if row['key'] and row['key'] in query else 0
        found = sorted((row for row in rows if row['score'] >= CLAUDE_SESSION_GOAL_MEMORY_MIN),
                       key=lambda row: (-row['score'], -row['hits']))[:limit]
        _claude_session_goal_memory_used(db, [row['id'] for row in found])
    return found


def claude_session_goal_memory_recent(limit: int = 20) -> list:
    """Последние записи — посмотреть, что память знает."""
    with _claude_session_goal_memory_db() as db:
        return [dict(row) for row in db.execute(
            'SELECT id, key, kind, text, tags, goal, at, hits FROM memory ORDER BY at DESC LIMIT ?', (limit,))]


def claude_session_goal_memory_forget(number: int) -> bool:
    """Удалить запись (неверный факт). Не было такой — False."""
    with _claude_session_goal_memory_db() as db:
        gone = db.execute('DELETE FROM memory WHERE id=?', (number,)).rowcount
        db.execute('DELETE FROM memory_fts WHERE rowid=?', (number,))
    return bool(gone)


def _claude_session_goal_memory_english(value: str, what: str) -> str:
    # Нижний регистр, пробелы сжаты; кириллица — отказ с подсказкой.
    value = ' '.join((value or '').split()).lower()
    if CLAUDE_SESSION_GOAL_MEMORY_FOREIGN.search(value):
        raise ValueError(f'{what} — только по-английски (память английская): {value[:60]}')
    return value


def _claude_session_goal_memory_db() -> sqlite3.Connection:
    path = os.path.expanduser(CLAUDE_SESSION_GOAL_MEMORY_DB)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute('CREATE TABLE IF NOT EXISTS memory (id INTEGER PRIMARY KEY, key TEXT, kind TEXT, text TEXT, '
               'tags TEXT, goal TEXT, session TEXT, at REAL, hits INTEGER, used_at REAL, vec BLOB)')
    db.execute('CREATE INDEX IF NOT EXISTS memory_key ON memory(key)')
    db.execute('CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(key, text, tags, tokenize="unicode61")')
    return db


def _claude_session_goal_memory_embed(texts: list) -> list:
    # Векторы единичной длины: косинус — простое скалярное произведение.
    global _model
    import numpy
    from fastembed import TextEmbedding
    if _model is None:
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            _model = TextEmbedding(CLAUDE_SESSION_GOAL_MEMORY_MODEL, local_files_only=True,
                                   cache_dir=os.path.expanduser(CLAUDE_SESSION_GOAL_MEMORY_MODELS))
    vectors = []
    for vector in _model.embed(texts):
        vector = numpy.asarray(vector, dtype=numpy.float32)
        vectors.append(vector / (numpy.linalg.norm(vector) or 1.0))
    return vectors


def _claude_session_goal_memory_same(db: sqlite3.Connection, key: str, vector) -> int:
    # Та же запись: тот же ключ (или оба без ключа) и смысл выше порога.
    import numpy
    best, found = CLAUDE_SESSION_GOAL_MEMORY_SAME, 0
    for row in db.execute('SELECT id, vec FROM memory WHERE key=?', (key,)):
        score = float(numpy.frombuffer(row['vec'], dtype=numpy.float32) @ vector)
        if score >= best:
            best, found = score, row['id']
    return found


def _claude_session_goal_memory_words(db: sqlite3.Connection, query: str) -> set:
    # Номера записей, где есть слова запроса (любое из них, от 3 букв).
    terms = [term for term in re.findall(r'\w+', query) if len(term) >= 3]
    if not terms:
        return set()
    match = ' OR '.join(f'"{term[:CLAUDE_SESSION_GOAL_MEMORY_STEM]}"*' for term in terms)
    try:
        return {row[0] for row in db.execute('SELECT rowid FROM memory_fts WHERE memory_fts MATCH ?', (match,))}
    except sqlite3.OperationalError:
        return set()


def _claude_session_goal_memory_used(db: sqlite3.Connection, numbers: list) -> None:
    if numbers:
        db.executemany('UPDATE memory SET used_at=? WHERE id=?', [(time.time(), number) for number in numbers])


def _claude_session_goal_memory_print(rows: list) -> None:
    if not rows:
        print('ничего')
    for row in rows:
        score = f" · {row['score']:.2f}" if 'score' in row else ''
        when = time.strftime('%d.%m.%Y', time.localtime(row['at']))
        print(f"[{row['id']}] {row['kind']} {row['key'] or '—'}: {row['text']}  "
              f"({row['tags'] or '—'}; {row['goal'] or '—'}; {when}; ×{row['hits']}{score})")


def _claude_session_goal_memory_option(args: list, name: str, default: str = '') -> str:
    if name in args:
        at = args.index(name)
        value = args[at + 1] if at + 1 < len(args) else default
        del args[at:at + 2]
        return value
    return default


if __name__ == '__main__':
    try:
        import fastembed  # noqa: F401
    except ImportError:
        # Системный Python без модели — перезапуск в своём окружении, тот же PYTHONPATH.
        venv = os.path.expanduser(CLAUDE_SESSION_GOAL_MEMORY_VENV)
        if not os.path.exists(venv):
            sys.exit(f'нет окружения памяти {venv}: см. docs/claude_session_switch.md, «Память целей»')
        os.execv(venv, [venv, '-m', 'claude_.session.claude_session_goal_memory', *sys.argv[1:]])
    args = sys.argv[1:]
    command = args.pop(0) if args else ''
    try:
        if command == 'check' and args:
            _claude_session_goal_memory_print(claude_session_goal_memory_check(args[0]))
        elif command == 'search' and args:
            kind = _claude_session_goal_memory_option(args, '--kind')
            limit = int(_claude_session_goal_memory_option(args, '--limit', '5'))
            _claude_session_goal_memory_print(claude_session_goal_memory_search(' '.join(args), kind, limit))
        elif command == 'add' and len(args) >= 3:
            tags = _claude_session_goal_memory_option(args, '--tags')
            goal = _claude_session_goal_memory_option(args, '--goal')
            session = _claude_session_goal_memory_option(args, '--session')
            result = claude_session_goal_memory_add(args[0], args[1], ' '.join(args[2:]), tags, goal, session)
            print(f"[{result['id']}] {'записано' if result['state'] == 'new' else 'обновлена похожая запись'}")
        elif command == 'recent':
            _claude_session_goal_memory_print(
                claude_session_goal_memory_recent(int(_claude_session_goal_memory_option(args, '--limit', '20'))))
        elif command == 'forget' and args:
            print('удалено' if claude_session_goal_memory_forget(int(args[0])) else 'нет такой записи')
        else:
            print(__doc__)
            sys.exit(2)
    except ValueError as error:
        sys.exit(f'ошибка: {error}')
