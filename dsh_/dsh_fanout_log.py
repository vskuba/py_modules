"""Журнал раздачи `fanout` на диске: оборванный оркестратор дособирает ответы, а не теряет.

`dsh-board fanout tasks.json --out-dir D` ведёт в `D/fanout.json` строку на задачу: карточку
и копию репо — сразу, как задача их получила, ответ — в `D/<n>.md` сразу, как задача кончилась.
Если сам `fanout` убили (перезапуск, таймаут, рестарт оркестратора), карточки на хосте
доработают — а `dsh-board collect D` дождётся их и допишет недостающие ответы.

```bash
dsh-board fanout tasks.json --out-dir out/      # пишет out/fanout.json и out/1.md, 2.md …
dsh-board collect out/                          # дособрать то, что fanout не дописал
```

Повторный `fanout` с теми же заданиями в тот же каталог **подключается** к прошлой раздаче
(`dsh_fanout_log_same` → `collect`), а не заводит новые карточки: так и было — каждый
перезапуск оркестратора (Esc, `g +`) убивал команду `fanout`, но не субагентов, а
повторный запуск плодил копии; четыре одинаковые карточки заняли все моторы. Отпечаток
задания (`task`) пишется в журнал; `--fresh` — раздать заново намеренно.

⚠ Ожидание в `collect` — по лёгкому маршруту `working` (кто занят и кто ждёт мотора),
журнал карточки читается один раз, в конце: тяжёлые вызовы в цикле однажды уже уложили
хост. Карточку, которая ещё в работе или в очереди, `collect` не закрывает пустым
ответом — она остаётся `running` до ответа или до срока (06.12).
"""
import contextlib
import hashlib
import json
import os
import threading
import time

from dsh_.dsh_api import DSH_API_ADDR_DEFAULT, DshApiError
from dsh_.dsh_wait import dsh_wait_done

DSH_FANOUT_LOG_FILE = 'fanout.json'
DSH_FANOUT_LOG_POLL = 20.0

_DSH_FANOUT_LOG_LOCK = threading.Lock()


def dsh_fanout_log_start(out_dir: str, index: int, row: dict, title: str = '', text: str = '') -> None:
    """Задача номер `index` (с нуля) получила карточку — записать до того, как ждать ответ.

    `text` — задание: в журнал идёт его отпечаток (`task`), по нему повторный `fanout`
    узнаёт ту же раздачу (`dsh_fanout_log_same`). Ставим и флаг `fmt`: требовало ли
    задание формат «SUMMARY:» — по нему `collect` проверит ответ правилом, даже когда
    текст задания в журнал не ложится (03.12).
    """
    from dsh_.dsh_board import dsh_board_brief_demanded  # ленивый: dsh_board зовёт этот модуль
    _update(out_dir, index, {**row, 'title': title, 'state': 'running',
                             'task': dsh_fanout_log_print(text),
                             'fmt': 1 if dsh_board_brief_demanded(text) else 0})


def dsh_fanout_log_print(text: str) -> str:
    """Отпечаток задания — для сверки раздач."""
    return hashlib.sha1((text or '').encode('utf-8')).hexdigest()[:16]


def dsh_fanout_log_same(out_dir: str, tasks: list) -> bool:
    """В каталоге уже есть раздача ровно этих заданий (все строки с карточкой и отпечатком совпадают)."""
    rows = dsh_fanout_log_read(out_dir)
    if not rows or len(rows) != len(tasks):
        return False
    return all(row.get('session') and row.get('task') == dsh_fanout_log_print(task.get('text') or '')
               for row, task in zip(rows, tasks))


def dsh_fanout_log_done(out_dir: str, index: int, row: dict) -> str:
    """Задача кончилась: ответ — в `<n>.md`, строка журнала — `done`/`error`.

    Returns:
        Путь к файлу ответа.
    """
    path = os.path.join(out_dir, f'{index + 1}.md')
    _write_text(path, row.get('answer') or row.get('error') or '')
    _update(out_dir, index, {key: value for key, value in row.items() if key != 'answer'}
            | {'state': 'error' if row.get('error') else 'done', 'out': path})
    return path


def dsh_fanout_log_read(out_dir: str) -> list:
    """Строки журнала раздачи по порядку задач; нет журнала — пустой список."""
    try:
        with open(os.path.join(out_dir, DSH_FANOUT_LOG_FILE), encoding='utf-8') as handle:
            return json.load(handle).get('tasks') or []
    except (OSError, ValueError):
        return []


def dsh_fanout_log_collect(out_dir: str, timeout: float = 3600, *,
                           base: str = DSH_API_ADDR_DEFAULT) -> list:
    """Дособрать раздачу: дождаться недописанных карточек и записать их ответы.

    Returns:
        Строки журнала после сбора; у недождавшихся `state` остаётся `running`. Ответ,
        не прошедший правило `dsh_board_answer_incomplete`, помечен строкой
        `incomplete` с `reason`: ответ оборвался, а задача требовала формат (03.12).
    """
    from dsh_.dsh_board import (DSH_BOARD_BRIEF_ASK, dsh_board_answer_incomplete,  # ленивый: dsh_board зовёт этот модуль
                                dsh_board_inbox_take, dsh_board_motors_busy, dsh_board_turns,
                                dsh_board_wait_clear, dsh_board_wait_mark)
    from dsh_.dsh_session import dsh_session_answer_last, dsh_session_find
    deadline = time.time() + timeout
    covered: set = set()
    try:
        while True:
            rows = dsh_fanout_log_read(out_dir)
            pending = {row.get('session') for row in rows if row.get('state') == 'running' and row.get('session')}
            # Ждущий `collect` — сам живой ждун этих карточек (03-04.12): без заметки под
            # своим pid застава `Stop` гнала бы дособравшего оркестратора «никто не ждёт».
            dsh_board_wait_mark(pending - covered)
            for key in covered - pending:
                dsh_board_wait_clear([key])       # карточка дописана — заметка больше не нужна
            covered = set(pending)
            try:
                status = dsh_board_motors_busy(base=base)
                busy = {row.get('session') for row in status['working']}
                # Карточка может не быть на моторе и быть в очереди бокса: круг ещё не начался.
                queued = {row.get('session') for row in status['waiting'] if row.get('session')}
            except DshApiError:
                busy, queued = pending, set()
            for index, row in enumerate(rows):
                session = row.get('session')
                if row.get('state') == 'running' and session and session not in busy:
                    try:
                        answer, error = dsh_session_answer_last(session, base=base) or '', ''
                    except DshApiError as failure:
                        answer, error = '', f'{type(failure).__name__}: {failure}'
                    if not error and not answer.strip() and session in queued:
                        # Карточка ещё в игре — ждёт мотор или начала круг: ответа нет в
                        # природе, записывать нечего. 06.12 collect писал ей `done` с пустым
                        # файлом, и оркестратор принимал недосделанное за готовое. Ждём дальше.
                        continue
                    why = dsh_board_answer_incomplete(answer,
                                                      DSH_BOARD_BRIEF_ASK if row.get('fmt', 1) else '') if not error else ''
                    dsh_fanout_log_done(out_dir, index, {**row, 'answer': answer, 'error': error,
                                                         **({'incomplete': True, 'reason': why} if why else {})})
                    if answer:
                        # Ответ забран в файл — во «входящих» его больше нет, как после `ask`.
                        with contextlib.suppress(DshApiError, OSError):
                            dsh_board_inbox_take(session, dsh_board_turns(dsh_session_find(session, base=base)))
                            dsh_wait_done(session)
            if not (pending & (busy | queued)) or time.time() >= deadline:
                _flag_done_answers(out_dir)
                return dsh_fanout_log_read(out_dir)
            time.sleep(DSH_FANOUT_LOG_POLL)
    finally:
        # Уходим (ответ, срок, сбой) — заметки записанных карточек не переживают процесс.
        dsh_board_wait_clear(covered)


def _flag_done_answers(out_dir: str) -> None:
    """Ответы, которые `fanout` дописал сам, — тем же правилом: оборваная строка видна теперь.

    `collect` — последний, кто трогает раздачу, поэтому проверяем тут и строки, закрытые
    самим `fanout` до правила: в старом журнале флага `fmt` нет — считаем, что формат
    требовался (`fanout --out-dir` добавляет его к каждому заданию). Строку с ошибкой не
    трогаем: там виден сбой, а не ответ.
    """
    from dsh_.dsh_board import DSH_BOARD_BRIEF_ASK, dsh_board_answer_incomplete  # ленивый: dsh_board зовёт этот модуль
    for index, row in enumerate(dsh_fanout_log_read(out_dir)):
        if row.get('state') != 'done' or row.get('incomplete'):
            continue
        path = row.get('out') or os.path.join(out_dir, f'{index + 1}.md')
        try:
            with open(path, encoding='utf-8', errors='replace') as handle:
                answer = handle.read()
        except OSError:
            continue
        why = dsh_board_answer_incomplete(answer, DSH_BOARD_BRIEF_ASK if row.get('fmt', 1) else '')
        if why:
            _update(out_dir, index, {'incomplete': True, 'reason': why})


def _update(out_dir: str, index: int, patch: dict) -> None:
    with _DSH_FANOUT_LOG_LOCK:
        os.makedirs(out_dir, exist_ok=True)
        rows = dsh_fanout_log_read(out_dir)
        rows += [{} for _ in range(index + 1 - len(rows))]
        rows[index] = {**rows[index], **patch}
        path = os.path.join(out_dir, DSH_FANOUT_LOG_FILE)
        tmp = f'{path}.{os.getpid()}.tmp'
        with open(tmp, 'w', encoding='utf-8') as handle:
            json.dump({'tasks': rows}, handle, ensure_ascii=False, indent=1)
        os.replace(tmp, path)


def _write_text(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    with open(path, 'w', encoding='utf-8', errors='replace') as handle:
        handle.write(text)
