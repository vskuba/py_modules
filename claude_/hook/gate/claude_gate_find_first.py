"""
Застава «сперва поиск»: код не пишется и на прод не ходят, пока сессия не спросила поиск.

Работает хуком `PreToolUse` на `Write`/`Edit`/`NotebookEdit`/`Bash`, общим для всех
проектов. Видит, что ход **пишет код** (файл `.py`/`.sh`/`.sql`/`.js`/…) или **выбирает
команду к чужой машине** (`ssh`, `docker exec`, `gh run`), и, если за последний час сессия
не звала `tool_find` (или `bin/cai find`, или навык `py-modules-first`), — отменяет
вызов, пока поиск не случится.

## ⚠⚠ Зачем, когда есть `claude_gate_tool_exists_check`

Та застава стоит на `Write`/`Edit` и смотрит **приметы** в тексте. Сессия 02–03.12.2026
в DatingAi прошла мимо неё целиком: код правился через `Bash` (`python3 - <<EOF` с
`open(p, 'w')`, `sed -i`), прод опрашивался голым `ssh … docker exec mysql`, выкладка
ждалась циклом по `gh run list` — а для двух последних в слое лежат `mysql_remote` и
`deploy_wait`. Счётчик статуса показал «поисков 0» на девяти запусках. Человек сказал
прямо: память — не решение, нужен хук.

Примет мало: `tool_instead` на `ssh … mysql` советует `mysql_query`, а нужен
`mysql_remote`. Вопрос словами находит его первой строкой. Поэтому эта застава требует
не «посмотри кандидатов», а **сам поиск**.

## ⚠⚠ Признак поиска — стенограмма, а не журнал `tool_usage`

Журнал пишет сам `tool_find`, но только той копией слоя, где есть `tool_usage`. В
проекте с отставшим подмодулем (`DatingAi/py_modules` на 03.12.2026) поиск работает,
а запись молча не случается — застава по журналу не пропустила бы никогда. Стенограмма
сессии видит сам вызов, какой бы ни была копия.

## ⚠ Держит, пока не спросят, а не «один раз»

В отличие от соседних застав вторая попытка **не** проходит: «отменить один раз»
делало бы её напоминанием, а напоминание здесь уже не сработало. Цена прохода — один
поиск в час, полторы секунды. Клапан — `CLAUDE_GATE_FIND_FIRST_PASS`.

## Чего застава не делает

⚠ Не смотрит на прозу (`.md`, `.json`, `.html`) и на черновики (`scratchpad/`, `/tmp/`,
`.venv/`, `node_modules/`): там нечего искать.
⚠ Стенограммы нет или она не читается — пропускает: молчащая застава лучше поломанной
работы (`claude_hook_run`).
"""
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path

# ⚠ Загрузка через `spec_from_file_location` (так делает сюита) не кладёт корень
# слоя в путь поиска сама, а запуск файла по пути — кладёт через sys.path[0].
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from claude_.hook.claude_hook import (claude_hook_journal_path, claude_hook_run,   # noqa: E402
                                      claude_hook_tool_calls, claude_hook_transcript_rows)
from claude_.hook.gate.claude_gate import claude_gate_off                         # noqa: E402

# Инструменты, на которые поставлена застава.
CLAUDE_GATE_FIND_FIRST_TOOLS = ('Write', 'Edit', 'NotebookEdit', 'Bash')

# Клапан: переменная окружения, снимающая заставу целиком.
CLAUDE_GATE_FIND_FIRST_PASS = 'CLAUDE_GATE_FIND_FIRST_PASS'

# Сколько свежим считается поиск. Час: задача меняется за час, а поиск дешёв.
CLAUDE_GATE_FIND_FIRST_WINDOW = 60 * 60

# Сколько последних записей стенограммы смотреть. Хвост, а не файл: живые
# стенограммы бывают в сотню мегабайт (`claude_hook_transcript_rows`).
CLAUDE_GATE_FIND_FIRST_ROWS = 1500

# Что считается кодом.
CLAUDE_GATE_FIND_FIRST_SUFFIXES = ('py', 'sh', 'sql', 'js', 'ts', 'php')

# Пути-черновики: там нечего искать.
CLAUDE_GATE_FIND_FIRST_BLIND = ('scratchpad/', '/tmp/', '/.venv/', 'node_modules/')

# Чем ищут: CLI общего слоя, поиск проекта (`bin/cai find`) и навык.
CLAUDE_GATE_FIND_FIRST_SEARCH = re.compile(r'tool_\.tool_find|\btool_find\b|\bcai\s+find\b')
CLAUDE_GATE_FIND_FIRST_SKILLS = ('py-modules-first',)

# Команды «к чужой машине»: выбор команды — такой же повод спросить, как код.
CLAUDE_GATE_FIND_FIRST_OPS = re.compile(r'(?:^|[\s;&|(`$"\'])(?:ssh|scp)\s|docker\s+exec\s|\bgh\s+run\b')

_CODE_PATH = re.compile(r'[\w./~-]+\.(?:' + '|'.join(CLAUDE_GATE_FIND_FIRST_SUFFIXES) + r')\b')
_WRITE_MARK = re.compile(r"""['"][wa]b?['"]|write_text\(|write_bytes\(|\bsed\s+(?:-\w*\s+)*-i|\btee\b|>>?\s*[\w./~-]+\.(?:"""
                         + '|'.join(CLAUDE_GATE_FIND_FIRST_SUFFIXES) + r')\b')


def claude_gate_find_first_check(data: dict, now: float | None = None) -> dict:
    """Пропускать ли этот вызов.

    Args:
        data: ввод хука — `tool_name`, `tool_input`, `transcript_path`, `session_id`.
        now: epoch «сейчас»; только для тестов.

    Returns:
        dict: `{block, why}` — отменять ли вызов и строка о решении.
    """
    if claude_gate_off(CLAUDE_GATE_FIND_FIRST_PASS):
        return {'block': False, 'why': f'снята через {CLAUDE_GATE_FIND_FIRST_PASS}'}

    what = claude_gate_find_first_kind(data)
    if not what:
        return {'block': False, 'why': 'не код и не чужая машина'}

    path = claude_hook_journal_path(data)
    if not path:
        return {'block': False, 'why': 'стенограммы нет'}

    calls = claude_hook_tool_calls(claude_hook_transcript_rows(path, CLAUDE_GATE_FIND_FIRST_ROWS))
    if not calls:
        return {'block': False, 'why': 'стенограмма не читается'}

    if claude_gate_find_first_searched(calls, now=now):
        return {'block': False, 'why': 'поиск был'}

    return {'block': True, 'why': what}


def claude_gate_find_first_kind(data: dict) -> str:
    """Что за вызов: `'код'`, `'чужая машина'` или пусто — застава ни при чём."""
    name = str(data.get('tool_name') or '')
    got = data.get('tool_input') or {}

    if name in ('Write', 'Edit', 'NotebookEdit'):
        where = str(got.get('file_path') or got.get('notebook_path') or '')

        return 'код' if _code_path(where) else ''

    if name == 'Bash':
        command = str(got.get('command') or '')
        if _writes_code(command):
            return 'код'
        if CLAUDE_GATE_FIND_FIRST_OPS.search(command):
            return 'чужая машина'

    return ''


def claude_gate_find_first_searched(calls: list, now: float | None = None) -> bool:
    """Звала ли сессия поиск за последний `CLAUDE_GATE_FIND_FIRST_WINDOW`.

    ⚠ Вызов без отметки времени считается свежим: лучше пропустить лишний раз,
    чем держать насмерть из-за формы строки.
    """
    since = (time.time() if now is None else float(now)) - CLAUDE_GATE_FIND_FIRST_WINDOW

    for call in calls:
        if not _is_search(call):
            continue
        at = _epoch(call.get('at'))
        if at is None or at >= since:
            return True

    return False


def claude_gate_find_first_format(verdict: dict) -> str:
    """Замечание для агента: что сделать, чтобы пройти."""
    if not verdict.get('block'):
        return ''

    return '\n'.join((
        f'Отменено заставой «сперва поиск»: ход трогает {verdict["why"]}, а за последний час',
        'сессия не спрашивала поиск инструментов (правило CLAUDE.md, «поисков 0»).',
        '',
        'Спроси словами, что делаешь, — и повтори вызов:',
        '    cd <проект> && bin/cai find "…"                         # у проекта свой поиск',
        '    PYTHONPATH=py_modules python -m tool_.tool_find "…"     # иначе — общий слой',
        '    PYTHONPATH=py_modules python -m tool_.tool_find_steps "шаг, потом шаг | иначе"'
        '   # задача из нескольких действий',
        '',
        'Нашлось — бери готовое (докстринг целиком); не нашлось — пиши своё, застава пропустит.',
        f'Клапан на крайний случай: {CLAUDE_GATE_FIND_FIRST_PASS}=1.',
    ))


def main() -> int:
    """Хук `PreToolUse`: код 2 отменяет вызов, 0 — пропускает."""
    return claude_hook_run(CLAUDE_GATE_FIND_FIRST_TOOLS, _look)


def _look(data: dict) -> str:
    return claude_gate_find_first_format(claude_gate_find_first_check(data))


def _code_path(where: str) -> bool:
    """Путь — код и не черновик."""
    return '.' in where and where.rsplit('.', 1)[-1].lower() in CLAUDE_GATE_FIND_FIRST_SUFFIXES \
        and not any(one in where for one in CLAUDE_GATE_FIND_FIRST_BLIND)


def _writes_code(command: str) -> bool:
    """Команда пишет в файл кода: путь кода рядом с признаком записи.

    ⚠ Признак записи обязателен: `pytest tests/x.py` и `cat x.py` код не пишут.
    """
    paths = [p for p in _CODE_PATH.findall(command) if _code_path(p)]

    return bool(paths) and bool(_WRITE_MARK.search(command))


def _is_search(call: dict) -> bool:
    name = str(call.get('name') or '')
    got = call.get('input') or {}

    if name == 'Bash':
        return bool(CLAUDE_GATE_FIND_FIRST_SEARCH.search(str(got.get('command') or '')))

    if name == 'Skill':
        return str(got.get('skill') or '').split(':')[-1] in CLAUDE_GATE_FIND_FIRST_SKILLS

    return False


def _epoch(stamp) -> float | None:
    text = str(stamp or '').strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


if __name__ == '__main__':
    sys.exit(main())
