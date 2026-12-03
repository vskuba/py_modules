"""
Перезапуск харнеса не теряет ответы субагентов: хук будит оркестратора и ставит ждун на место.

Хук Claude Code на `SessionStart` (и безопасен на `UserPromptSubmit`). Фоновый ждун
`dsh-board wait` живёт, пока жив его процесс харнеса, и перезапуск его убивает; разговор
при этом продолжается тем же `CLAUDE_CODE_SESSION_ID`, но ждун уже никто не поднимает,
и ответы, легшие за это время, лежат неразобранными часами (2026-11-26: три таких мёртвых
окна, самое длинное — 189 минут). Застава на `Stop` (`claude_hook_dsh_wait`) тут бессильна:
ход уже закрыт был не ею.

Хук смотрит три вещи про текущую сессию:

* ответы, которые ждун **успел собрать** в `<TMPDIR>/dsh-wait-<сессия>/` и которые
  сессия ещё не видела (виденное запоминается в `~/.dsh/dsh-board.rearm-seen.json`;
  файл тот же перезапишут новым mtime — ответ считается новым). Файл — ещё не ответ: по
  реестру `dsh-board.answered.json` (`dsh_wait_answer_rows`) видно, что в нём — готовый
  ответ, круг без текста, полумысль или прошлый круг, поверх которого карточка ответила
  заново (03.12: хук звал «ready answers» файлы 73 Б, 31 Б и 0 Б, а полные SUMMARY второго
  круга жили только на доске);
* карточки, чей ответ лежит во «входящих», но метка `dsh_wait` всё ещё стоит
  (`dsh_wait_answered` — тот же признак, что у ждуна и заставы живости) — их ждун заберёт,
  когда его перезаведут;
* метки без живого ждуна (`dsh_wait_waiter_gaps`) — субагенты ещё работают, будить
  некому; покарточный ждун `wait <карточка>` закрывает только свои карточки.

Ничего из этого хук сам не запускает и не отменяет: он кладёт модели `additionalContext`
с конкретикой — что готово и где лежит, что ещё идёт, и готовую команду ждуна
(`cd /tmp && dsh-board wait --out-dir <каталог>` фоном). Нечего сказать — молчит.

    echo '{"session_id":"s","hook_event_name":"SessionStart"}' \\
      | python3 claude_/hook/claude_hook_dsh_rearm.py

⚠ Хук при своей поломке молчит и пишет в `stderr` — старту сессии он не враг ни при
каком раскладе (тот же договор, что у `claude_hook_stop_run`).

⚠ Тяжёлых вызовов хосту — ровно один (`dsh_wait_answered`) и только когда метки есть,
а ждуна нет; и тот под потолком `CLAUDE_HOOK_DSH_REARM_HOST_WAIT` на отдельной нити:
засохший кэш `session/list` не имеет права задержать старт сессии дольше секунды. Локальные
проверки (`dsh_wait_pending`, `dsh_wait_waiter_gaps`, `dsh_wait_answer_rows`, обход
`<TMPDIR>/dsh-wait-*`) — те же, что делает `claude_hook_dsh_wait`.

⚠ `_state_write` — last-writer-wins: два хука разных сессий пишут непересекающиеся
наборы путей (у каждой сессии свой каталог ждуна), потеря записи максимум удваивает
одно напоминание.
"""
import json
import os
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from claude_.hook.claude_hook import claude_hook_input  # noqa: E402
from dsh_.dsh_api import DSH_API_HOME_DEFAULT  # noqa: E402
from dsh_.dsh_wait import (DSH_WAIT_MAX_AGE, DSH_WAIT_OWNER_ENV, dsh_wait_answer_rows,  # noqa: E402
                           dsh_wait_answered, dsh_wait_dir, dsh_wait_key, dsh_wait_pending,
                           dsh_wait_waiter_gaps)

# Виденные ответы: {файл: mtime} — чтобы тот же файл не всплывал на каждом ходе.
CLAUDE_HOOK_DSH_REARM_STATE = 'dsh-board.rearm-seen.json'

# Сколько путей перечислять в строке; остальные — числом («и ещё N в каталоге»).
CLAUDE_HOOK_DSH_REARM_SHOWN = 5

# Потолок ожидания «входящих»: не успел хост — отчёт без них, но в срок.
CLAUDE_HOOK_DSH_REARM_HOST_WAIT = 0.8

CLAUDE_HOOK_DSH_REARM_HEAD_DEAD = ('DSH: {count} subagent answer(s) are still expected by this session, '
                                   'but its background waiter is not running — it died with the harness '
                                   'restart. Sort this out before answering the user:')
CLAUDE_HOOK_DSH_REARM_HEAD_READ = ('DSH: the waiter collected subagent answers while this session was '
                                   'interrupted — read the ones below that you have not read yet:')
CLAUDE_HOOK_DSH_REARM_RUN = ('Re-arm the waiter NOW as a background task (run_in_background: true); '
                             'its exit wakes you when the rest arrives:\n'
                             '  cd /tmp && dsh-board wait --out-dir {out}')
# Ответ есть, но читать его нечего (круг без текста) или он половина мысли — сказано прямо.
CLAUDE_HOOK_DSH_REARM_WEAK = 'answer(s) are NOT a complete answer'
# Круг свежее того, что лежит в файле: ждун его не собрал (умер/забрали руками).
CLAUDE_HOOK_DSH_REARM_STALE = ('answer(s) have a NEWER round the waiter never collected — '
                               'the file above is the previous answer:')


def claude_hook_dsh_rearm_context(data: dict) -> str:
    """Текст для `additionalContext` по вводу хука; пусто — сказать нечего, молчим."""
    owner = str((data or {}).get('session_id') or os.environ.get(DSH_WAIT_OWNER_ENV) or '')
    if not owner:
        return ''

    out_dir = dsh_wait_dir(owner)
    state = _state_read()
    found = _collected_answers(state, out_dir)
    pending = dsh_wait_pending(owner)
    # Покарточный ждун будит только свои карточки: «ждун есть» ещё не значит «ждать некому»
    # — смотрим пробел, иначе партия молча отпускала ход с непокрытыми метками.
    gaps = dsh_wait_waiter_gaps(owner, pending)

    # «Входящие» хоста — только когда они что-то решают: метки есть, а ждать их некому.
    # Они же и единственный признак более свежего круга, чем лежит в файле: без `turns`
    # хоста «прошлый круг» не распознать, но там ждун жив и файл перезаписан сам.
    answered = _answered_guarded(gaps) if gaps else []
    got = {dsh_wait_key(str(row.get('session') or '')): row for row in answered}
    for row in found:
        row['kind'] = _verdict(row, got.get(row['card']))
    ready = [row for row in found if row['kind'] == 'ready']
    weak = [row for row in found if row['kind'] in ('empty', 'clipped')]
    stale = [row for row in found if row['kind'] == 'stale']
    # О карточке сказано своей строкой — второй раз она не повторяется («и в каталоге, и в входящих»).
    named = {row['card'] for row in found if row['kind'] in ('ready', 'stale')}

    lines = []
    if found:
        _state_write({row['path']: row['mtime'] for row in found})
        if ready:
            lines.append(_ready_line(ready, got, out_dir))
        if weak:
            lines.append(_weak_line(weak, got))
        if stale:
            lines.append(f'{len(stale)} ' + CLAUDE_HOOK_DSH_REARM_STALE + ' ' +
                         '; '.join(_name(row, got) for row in stale[:CLAUDE_HOOK_DSH_REARM_SHOWN]) +
                         f' — take the new round: dsh-board answer {stale[0]["card"]}')

    uncollected = [row for key, row in got.items() if key not in named]
    if uncollected:
        names = ', '.join(f"\"{row['title']}\"" if row.get('title') else dsh_wait_key(str(row['session']))[:8]
                          for row in uncollected)
        lines.append(f'{len(uncollected)} answer(s) sit in the inbox, never collected: {names}')

    if gaps:
        running = [key for key in gaps if key not in got and key not in named]
        if running:
            lines.append(f'{len(running)} subagent(s) still running: ' +
                         ', '.join(key.replace('continuous-', '')[:8] for key in running))
        head = CLAUDE_HOOK_DSH_REARM_HEAD_DEAD.format(count=len(gaps))
        lines.append(CLAUDE_HOOK_DSH_REARM_RUN.format(out=out_dir))
    else:
        head = CLAUDE_HOOK_DSH_REARM_HEAD_READ

    return '\n'.join([head, *lines]) if lines else ''


def main() -> int:
    """Печатает `additionalContext` по договору хука; код возврата всегда 0."""
    data = claude_hook_input()
    try:
        context = claude_hook_dsh_rearm_context(data)
    except Exception as bad:                        # noqa: BLE001 — хук не враг старту сессии
        print(f'claude_hook_dsh_rearm: {bad}', file=sys.stderr)
        return 0
    if not context:
        return 0
    print(json.dumps({'hookSpecificOutput': {'hookEventName':
                                            str(data.get('hook_event_name') or 'SessionStart'),
                                            'additionalContext': context}}, ensure_ascii=False))
    return 0


# --- Приватные: ниже всех публичных (code_rules.md, §3) -----------------------

def _collected_answers(state: dict, out_dir: str) -> list:
    """Свежие ответы, собранные ждуном и ещё не показанные: [{card, path, mtime, size, meta, file}].

    Обходятся каталог `dsh-wait-<id8>` и его суффиксные копии (`…-2`, `…-check`: модель иной
    раз заводит под перестановку отдельный). Старше `DSH_WAIT_MAX_AGE` не показываем — те же
    часы, что отдают метки. Реестр `dsh_wait_answer_rows` добавляет то, чего в каталоге нет:
    круг без текста файла не создаёт, а сказать про него надо (03.12: 0-байтовые файлы хук
    выдавал за готовые ответы, и молчание про пустой круг было хуже прямой правды).
    """
    edge = time.time() - DSH_WAIT_MAX_AGE
    answers = dsh_wait_answer_rows()
    out, seats = [], set()
    for seat in _out_dirs(out_dir):
        seats.add(str(seat))
        for found in seat.glob('*.md'):
            try:
                stamp = found.stat()
            except OSError:
                continue
            path = str(found)
            if stamp.st_mtime <= edge or abs(float(state.get(path) or 0) - stamp.st_mtime) < 0.001:
                continue                            # слишком старый для отчёта или уже показан
            out.append({'card': dsh_wait_key(found.stem), 'path': path, 'mtime': stamp.st_mtime,
                        'size': stamp.st_size, 'file': True,
                        'meta': answers.get(dsh_wait_key(found.stem)) or {}})
    for key, meta in answers.items():               # круг без текста: файла нет, а круг был
        path = str(meta.get('path') or '')
        at = float(meta.get('at') or 0)
        if not meta.get('empty') or os.path.dirname(path) not in seats or at <= edge:
            continue                                # не наш каталог (реестр общий) или просрочено
        if abs(float(state.get(path) or 0) - at) < 0.001:
            continue                                # про этот круг уже сказано
        out.append({'card': key, 'path': path, 'mtime': at, 'size': 0, 'file': False, 'meta': meta})
    out.sort(key=lambda row: -row['mtime'])
    return out


def _verdict(row: dict, inbox: dict = None) -> str:
    """Что файл карточки даёт на самом деле: `ready`, `empty`, `clipped` или `stale`.

    Без записи реестра (файл старых времён или другой машины) хуже не скажем: пустой файл
    видно по размеру, а «прошлый круг» без `turns` хоста не распознать вовсе.
    """
    meta = row['meta']
    if meta.get('empty') or (row['file'] and not row['size']):
        return 'empty'
    if meta and not meta.get('complete', True):
        return 'clipped'
    turns, newest = meta.get('turns'), (inbox or {}).get('turns')
    if turns is not None and newest is not None and int(newest) > int(turns):
        return 'stale'
    return 'ready'


def _name(row: dict, got: dict) -> str:
    """Карточка в строке отчёта: подпись с хоста, а нет её — id; путь — где читать есть чего."""
    title = str((got.get(row['card']) or {}).get('title') or '')
    label = f'"{title}"' if title else row['card'].replace('continuous-', '')[:8]
    if not row['file'] or row.get('kind') == 'empty':
        return label                                # звать в файл, где 0 байт, — обещать нечего
    return f'{label} -> {row["path"]}' if title else row['path']


def _ready_line(ready: list, got: dict, out_dir: str) -> str:
    """Строка «готовые ответы»: подпись карточки, если хост её назвал, и путь к файлу."""
    line = f'{len(ready)} answer(s) ready: ' + '; '.join(
        _name(row, got) for row in ready[:CLAUDE_HOOK_DSH_REARM_SHOWN])
    if len(ready) > CLAUDE_HOOK_DSH_REARM_SHOWN:
        line += f' (+{len(ready) - CLAUDE_HOOK_DSH_REARM_SHOWN} more in {out_dir})'
    return line


def _weak_line(weak: list, got: dict) -> str:
    """Строка про файл, который ответом не является: круг без текста или оборванная реплика."""
    items = []
    for row in weak[:CLAUDE_HOOK_DSH_REARM_SHOWN]:
        why = 'no text at all' if row['kind'] == 'empty' else \
            f"cut off: {row['meta'].get('reason') or 'half a sentence'}"
        items.append(f'{_name(row, got)} ({why})')
    line = f'{len(weak)} ' + CLAUDE_HOOK_DSH_REARM_WEAK + ': ' + '; '.join(items)
    if len(weak) > CLAUDE_HOOK_DSH_REARM_SHOWN:
        line += f' (+{len(weak) - CLAUDE_HOOK_DSH_REARM_SHOWN} more)'
    return line + ' — do not count them as answers'


def _answered_guarded(pending: list) -> list:
    """`dsh_wait_answered` с потолком: хост под зависшим кэшем не будит сессию дольше секунды.

    ⚠ Нить — не красота, а страховка: у `session/list` на холодном кэше потолок 90 с,
    и в лоб вызов мог бы встать на весь бюджет хука. Не успел — отчёт без «входящих»,
    метки-то локальные.
    """
    box = []

    def _ask():
        try:
            box.extend(dsh_wait_answered(pending))
        except Exception as bad:                    # noqa: BLE001 — хост молчит — не знаем про ответ
            print(f'claude_hook_dsh_rearm: inbox недоступен: {bad}', file=sys.stderr)

    worker = threading.Thread(target=_ask, daemon=True)
    worker.start()
    worker.join(CLAUDE_HOOK_DSH_REARM_HOST_WAIT)
    return box


def _out_dirs(out_dir: str) -> list:
    """Каталог ждуна и его суффиксные копии (`dsh-wait-<id8>-2`): префикс — те же 8 символов id."""
    base = Path(out_dir)
    try:
        return [seat for seat in base.parent.glob(base.name + '*') if seat.is_dir()]
    except OSError:
        return [base] if base.is_dir() else []


def _home() -> str:
    """`~/.dsh` (или `DSH_HOME`) — тот же корень, что у меток `dsh_wait`."""
    return os.path.expanduser(os.environ.get('DSH_HOME') or DSH_API_HOME_DEFAULT)


def _state_path() -> str:
    return os.path.join(_home(), CLAUDE_HOOK_DSH_REARM_STATE)


def _state_read() -> dict:
    try:
        with open(_state_path(), encoding='utf-8') as handle:
            rows = json.load(handle)
        return rows if isinstance(rows, dict) else {}
    except (OSError, ValueError):
        return {}


def _state_write(seen: dict) -> None:
    """Запомнить показанные файлы; прощавшееся — подчистить: файл удалён или вышел из окна."""
    edge = time.time() - DSH_WAIT_MAX_AGE
    rows = _state_read()
    rows.update(seen)
    for key in [key for key, mtime in rows.items()
                if not isinstance(mtime, (int, float)) or mtime <= edge]:
        rows.pop(key)
    try:
        os.makedirs(_home(), exist_ok=True)
        path = _state_path()
        tmp = f'{path}.{os.getpid()}.tmp'
        with open(tmp, 'w', encoding='utf-8') as handle:
            json.dump(rows, handle)
        os.replace(tmp, path)
    except OSError:                                 # без записи напоминание повторится — не беда
        pass


if __name__ == '__main__':
    sys.exit(main())
