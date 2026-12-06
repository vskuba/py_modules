"""
Префиксы `l ` и `g ` в сообщении человека — цель сессии, а не задача модели на один ход:
`l` — Loop (без конца), `g` — Goal (с концом; достигнута — круги кончаются).

Хук Claude Code на `UserPromptSubmit`. `g Ищи информацию про …` ставит цель
(`claude_session_goal_set`) — таблица сессий показывает «G», подсказка при наведении —
её текст, — и сообщение идёт к модели с указанием запустить `/loop` с текстом круга
(`claude_session_goal_loop`). `g -` снимает цель и велит остановить круги; `g +` —
поднять круги по сохранённой цели (после перезапуска Claude Code они не живут); `g =` —
пауза: цель остаётся, круги стоят до `g +`, а субагенты DSH, которых сессия ждёт, снимаются
с моторов (`dsh_board_cancel`) — иначе сессия стоит, а моторы работают вхолостую.
Ключи — `session_id` из ввода хука и процесс `claude`, предок хука, как у префикса `t`.
Любое сообщение человека гасит тревогу по цели (`claude_session_goal_seen`). Ответ в окне
`AskUserQuestion` сообщением не считается — `UserPromptSubmit` не приходит, и тревога висела
бы после ответа. Поэтому тот же файл стоит и на `PostToolUse` с matcher `AskUserQuestion`:
там `prompt` нет, и хук только гасит тревогу.

    echo '{"prompt":"g Ищи новости про gr8","session_id":"x"}' | python3 claude_/hook/claude_hook_session_goal.py
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from claude_.hook.claude_hook import claude_hook_claude_pid  # noqa: E402
from claude_.session.claude_session_goal import (  # noqa: E402
    claude_session_goal_get, claude_session_goal_hold, claude_session_goal_loop, claude_session_goal_loop_brief,
    claude_session_goal_seen, claude_session_goal_set)

# `l `/`g ` в начале, строчные: заглавные — обычное начало фразы. Цель — хоть в несколько строк.
# Знак (`-`, `+`, `=`) — и слитно: `l-` набирают так же часто, как `l -`; без него `l-` уходил
# модели обычным сообщением, круги та останавливала, а запись цели оставалась («Loop» в таблице).
CLAUDE_HOOK_SESSION_GOAL_RE = re.compile(
    r'^\s*(?P<letter>[lg])(?:\s+(?P<goal>\S.*?)|\s*(?P<sign>[-+=]))\s*$', re.DOTALL)
# Буква → вид цели.
CLAUDE_HOOK_SESSION_GOAL_KIND = {'l': 'loop', 'g': 'goal'}

# Снять цель: `g -`, `g стоп`, `g stop`.
CLAUDE_HOOK_SESSION_GOAL_OFF = ('-', 'стоп', 'stop')
# Поднять круги по сохранённой цели: `g +`.
CLAUDE_HOOK_SESSION_GOAL_RESUME = '+'
# Пауза: `g =` — цель остаётся, круги и субагенты сессии стоят до `g +`.
CLAUDE_HOOK_SESSION_GOAL_HOLD = '='

# Длиннее — уже не цель, а документ: пусть идёт обычным сообщением.
CLAUDE_HOOK_SESSION_GOAL_MAX = 2000


def claude_hook_session_goal_match(prompt: str):
    """Цель из сообщения `l|g <цель>`: `(текст, вид)`; `- ` — текст пустой (снять); не оно — None."""
    match = CLAUDE_HOOK_SESSION_GOAL_RE.match(prompt or '')
    if not match or len(match.group('goal') or '') > CLAUDE_HOOK_SESSION_GOAL_MAX:
        return None
    goal = match.group('goal') or match.group('sign')
    kind = CLAUDE_HOOK_SESSION_GOAL_KIND[match.group('letter')]
    return ('' if goal.lower() in CLAUDE_HOOK_SESSION_GOAL_OFF else goal), kind


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except ValueError:
        return 0
    session_id = data.get('session_id') or ''
    pid = claude_hook_claude_pid()
    try:
        # Любое сообщение человека — тревога по цели увидена.
        claude_session_goal_seen(session_id, pid)
    except Exception as error:  # noqa: BLE001
        print(f'claude_hook_session_goal: {error}', file=sys.stderr)
    found = claude_hook_session_goal_match(data.get('prompt', ''))
    if found is None:
        return 0
    goal, kind = found
    if goal == CLAUDE_HOOK_SESSION_GOAL_HOLD:
        return _claude_hook_session_goal_hold(session_id, pid)
    try:
        if goal == CLAUDE_HOOK_SESSION_GOAL_RESUME:
            # Поднять — цель как была: и текст, и вид (буква `+` не важна).
            stored = claude_session_goal_get(session_id, f'pid:{pid}' if pid else '')
            goal, kind = stored.get('goal') or '', stored.get('kind') or 'loop'
            if not goal:
                print(json.dumps({'decision': 'block', 'reason': 'Цели у сессии нет — поднимать нечего'},
                                 ensure_ascii=False))
                return 0
            # Запись цели не переписывать: последний круг, тревоги и отметки остаются. Новый
            # id разговора (после `/resume`) — только тогда заводится запись и под ним.
            if not claude_session_goal_get(session_id):
                claude_session_goal_set(goal, session_id, pid, kind)
            claude_session_goal_hold(session_id, pid, held=False)
        else:
            claude_session_goal_set(goal, session_id, pid, kind)
    except Exception as error:  # хук при своей поломке пропускает, а не держит
        print(f'claude_hook_session_goal: {error}', file=sys.stderr)
        return 0
    if goal:
        context = (f'The message is the `{kind[0]}` command: the session {kind.upper()} is saved and shown in the '
                   'status table. Start working on it now: invoke the `loop` skill (dynamic mode, no interval) '
                   'with exactly this text as args:\n\n' + claude_session_goal_loop_brief(session_id, kind)
                   + '\n\nThen do the first round. The current rules (the same text `round` prints on GO):\n\n'
                   + claude_session_goal_loop(goal, session_id, kind))
    else:
        context = ('The message is `l -`/`g -`: the human removed the session loop/goal. If a /loop for it is '
                   'running, stop it now (ScheduleWakeup with stop: true). Reply in one short line.')
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': context}},
                     ensure_ascii=False))
    return 0



def _claude_hook_session_goal_hold(session_id: str, pid: int) -> int:
    # `g =`: отметка паузы, снять с моторов карточки, ответа которых ждёт сессия, и велеть
    # модели остановить круги и фоновых ждунов.
    try:
        if not claude_session_goal_hold(session_id, pid):
            print(json.dumps({'decision': 'block', 'reason': 'Цели у сессии нет — ставить на паузу нечего'},
                             ensure_ascii=False))
            return 0
        cancelled = _claude_hook_session_goal_motors(session_id)
    except Exception as error:  # noqa: BLE001 — хук при своей поломке пропускает, а не держит
        print(f'claude_hook_session_goal: {error}', file=sys.stderr)
        cancelled = []
    context = ('The message is `g =`/`l =`: the human PAUSED the session goal/loop (it stays saved; `g +` '
               'resumes). Subagent cards this session was waiting for are already cancelled on the motors: '
               + (', '.join(cancelled) or 'none') + '. Now: stop the /loop (ScheduleWakeup with stop: true), '
               'stop your background dsh-board waiters/fanouts (TaskStop), start nothing new. On `g +` the '
               'handed-over steps are re-run with the same out-dir. Reply in one short line in Russian.')
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': context}},
                     ensure_ascii=False))
    return 0


def _claude_hook_session_goal_motors(session_id: str) -> list:
    # Карточки, ответа которых ждёт сессия (метки `dsh_wait`), — отменить: прервать круг и
    # снять очередь. Ленивый импорт: хук целей не тянет dsh_ на каждое сообщение.
    from dsh_.dsh_board import dsh_board_cancel
    from dsh_.dsh_wait import dsh_wait_done, dsh_wait_pending
    cancelled = []
    for card in dsh_wait_pending(session_id) if session_id else []:
        try:
            dsh_board_cancel(card)
            cancelled.append(card)
        except Exception as error:  # noqa: BLE001 — одна карточка не держит остальные
            print(f'claude_hook_session_goal: {card}: {error}', file=sys.stderr)
        dsh_wait_done(card)
    return cancelled


if __name__ == '__main__':
    sys.exit(main())
