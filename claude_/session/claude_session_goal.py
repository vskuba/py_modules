"""Цель сессии Claude Code двух видов — Loop и Goal; сессия ведёт её кругами сама.

* **Loop** (`l …`) — без конца: «следи за логами», «ищи новое про …». Круги идут, пока
  человек не снимет (`l -`).
* **Goal** (`g …`) — с концом: «добейся, чтобы тесты проходили». Работает **без пауз**:
  хук на остановку хода (`claude_hook_session_goal_stop`) не даёт сессии закончить ход,
  пока цель не достигнута (`done` — слово зеленеет) и нет вопроса человеку (`ask` — слово
  жёлтое, ход кончается, ответ человека снимает вопрос). Паузу Goal берёт сама, когда
  ждать разумно: назначает круг (`ScheduleWakeup`) — технически это Loop до полного
  достижения; без назначенного круга остановиться не даст хук.

Хук `claude_hook_session_goal` запоминает цель здесь (`kind`: `loop`/`goal`; запись без
вида — Loop), таблица сессий пишет вид словом в колонке цели, подсказка при наведении
(плагин IDE) — текст, последний круг, следующий круг и частоту.

Работа по цели — встроенный `/loop` без интервала: хук велит модели запустить его с
текстом круга (`claude_session_goal_loop`), сессия сама назначает себе следующее
пробуждение. Круг начинается с проверки, что цель ещё стоит (`get`), и кончается записью
итога (`note`): итог и время круга видны в подсказке над «G», ход работы копится в
файле записей, а не в беседе — контекст не пухнет. Логи — через `Monitor` (будит по
строке-примете), `/loop` — страховка с редкими пробуждениями.
Цель «следи, пока не случится, — и дай знать» — тревога: модель записывает событие
(`note --alert`), шлёт уведомление и **продолжает круги**. В таблице «G» горит оранжевым
и мигает, в подсказке — текст события; гаснет, когда человек пишет в эту сессию
(`claude_session_goal_seen`, зовёт хук на каждом сообщении).
Предохранитель по расходу: круг начинается с `round` — он и проверяет цель, и смотрит
долю окон подписки аккаунта сессии (самый свежий снимок `rate_limits` того же аккаунта:
своя сессия между кругами молчит, её снимок стареет). 5-часовое окно занято на
`CLAUDE_SESSION_GOAL_PAUSE_5H`% и больше (неделя — `…_7D`%) — круг не работает, а спит до
сброса окна; «G» серая, в подсказке — «пауза до …». Цель с паузой не снимается.

```bash
PYTHONPATH=… python3 -m claude_.session.claude_session_goal round <sessionId>   # GO <цель> | PAUSE <сек> <почему> | STOP
PYTHONPATH=… python3 -m claude_.session.claude_session_goal get  <sessionId>   # цель; пусто — снята
PYTHONPATH=… python3 -m claude_.session.claude_session_goal note <sessionId> "итог круга"
PYTHONPATH=… python3 -m claude_.session.claude_session_goal note <sessionId> --alert "что случилось"
PYTHONPATH=… python3 -m claude_.session.claude_session_goal done <sessionId> "чем кончилось"   # Goal достигнута
PYTHONPATH=… python3 -m claude_.session.claude_session_goal ask  <sessionId> "вопрос"          # нужен ответ человека
```

Хранится по двум ключам сразу, как название (`claude_session_name`): `sessionId`
разговора и процесс `claude`. ⚠ Одного `sessionId` мало: после `/resume` внутри сессии
Claude Code отдаёт хукам id нового разговора, а таблица знает процесс и прежний id.
"""
import glob
import json
import os
import sys
import time

from dsh_.dsh_saving import DSH_SAVING_RATE_DIR, dsh_saving_account_same

# Цели: {ключ: {goal, kind, at, sid, last, last_at, alert, alert_at, done_at, asking, asking_at,
#               paused_until, paused_why}}; ключ — `sessionId` или `pid:<номер процесса>`.
CLAUDE_SESSION_GOAL_FILE = '~/.cache/claude-session-goals.json'
# Записи кругов по цели: `<каталог>/<sessionId>.md` — ход работы вне беседы.
CLAUDE_SESSION_GOAL_NOTES = '~/.cache/claude-goal'
# Откуда модель зовёт этот модуль: выкачка py_modules, которую читают хуки и статусная строка.
CLAUDE_SESSION_GOAL_PYPATH = '~/PycharmProjects/claude-shell/py_modules'
# Итог круга в подсказке — не длиннее.
CLAUDE_SESSION_GOAL_LAST = 300
# Предохранитель: с такой доли окна подписки круги цели спят до его сброса — обычной
# работе человека остаётся запас.
CLAUDE_SESSION_GOAL_PAUSE_5H = 70
CLAUDE_SESSION_GOAL_PAUSE_7D = 90


def claude_session_goal_set(goal: str, session_id: str = '', pid: int = 0, kind: str = 'loop') -> None:
    """Поставить цель сессии — по её `sessionId` и по процессу `claude`. Пустая — снять.

    `kind` — `loop` (без конца) или `goal` (с концом).
    """
    goals = _claude_session_goal_read()
    for key in (session_id, f'pid:{pid}' if pid else ''):
        if not key:
            continue
        if goal:
            goals[key] = {'goal': goal, 'kind': kind, 'at': time.time(), 'sid': session_id}
        else:
            goals.pop(key, None)
    _claude_session_goal_write(goals)


def claude_session_goal_hold(session_id: str = '', pid: int = 0, held: bool = True) -> bool:
    """Пауза человека (`g =`/`l =`): круги стоят, пока не поднимут `g +`; `held=False` — снять паузу.

    Отметка `held_at` на всех записях сессии; `round` на ней отвечает `STOP`, подъём после
    перезагрузки сессию на паузе не будит. Цели нет — False.
    """
    goals = _claude_session_goal_read()
    keys = [key for key, item in goals.items() if isinstance(item, dict)
            and (key in (session_id, f'pid:{pid}') or (session_id and item.get('sid') == session_id))]
    for key in keys:
        if held:
            goals[key]['held_at'] = time.time()
        else:
            goals[key].pop('held_at', None)
    if keys:
        _claude_session_goal_write(goals)
    return bool(keys)


def claude_session_goal_get(*keys) -> dict:
    """Цель сессии по первому найденному ключу (`sessionId`, `pid:<номер>`): `{goal, at}`; нет — `{}`."""
    goals = _claude_session_goal_read()
    for key in keys:
        if key and isinstance(goals.get(key), dict) and goals[key].get('goal'):
            return goals[key]
    return {}


def claude_session_goal_note(session_id: str, text: str, alert: bool = False) -> bool:
    """Итог круга: в подсказку над «G» (`last`, `last_at`) и строкой в файл записей. Цели нет — False.

    `alert` — случилось событие, ради которого цель стоит: «G» горит, пока человек не увидит.
    """
    goals = _claude_session_goal_read()
    keys = [key for key, item in goals.items()
            if isinstance(item, dict) and (key == session_id or item.get('sid') == session_id)]
    if not keys:
        return False
    now = time.time()
    for key in keys:
        goals[key].update({'last': text[:CLAUDE_SESSION_GOAL_LAST], 'last_at': now})
        if alert:
            goals[key].update({'alert': text[:CLAUDE_SESSION_GOAL_LAST], 'alert_at': now})
    _claude_session_goal_write(goals)
    path = claude_session_goal_notes_path(session_id)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'a', encoding='utf-8') as handle:
            handle.write(f"- {time.strftime('%d.%m %H:%M', time.localtime(now))} {'⚠ ' if alert else ''}{text}\n")
    except OSError:
        pass
    return True


def claude_session_goal_round(session_id: str) -> dict:
    """Начало круга: можно ли работать. `{state: go|pause|stop, goal, sleep, reason}`.

    `stop` — цели нет (снята) или Goal достигнута: круги остановить. `wait` — висит вопрос
    человеку: не работать, ждать. `pause` — окно подписки занято сверх
    порога: не работать, проснуться через `sleep` с (к сбросу окна); отметка паузы идёт
    в подсказку над «G». `go` — работать, отметка паузы снимается.
    """
    goal = claude_session_goal_get(session_id)
    if not goal:
        return {'state': 'stop', 'goal': '', 'sleep': 0, 'reason': 'цель снята'}
    if goal.get('done_at'):
        return {'state': 'stop', 'goal': goal['goal'], 'sleep': 0, 'reason': 'цель достигнута'}
    if goal.get('held_at'):
        return {'state': 'stop', 'goal': goal['goal'], 'sleep': 0, 'reason': 'пауза человека (g =), поднять: g +'}
    if goal.get('asking'):
        return {'state': 'wait', 'goal': goal['goal'], 'sleep': 3600, 'reason': 'ждёт ответа человека'}
    pause = claude_session_goal_budget(session_id)
    goals = _claude_session_goal_read()
    for key, item in goals.items():
        if isinstance(item, dict) and (key == session_id or item.get('sid') == session_id):
            if pause:
                item.update({'paused_until': time.time() + pause['sleep'], 'paused_why': pause['reason']})
            else:
                item.pop('paused_until', None)
                item.pop('paused_why', None)
    _claude_session_goal_write(goals)
    if pause:
        return {'state': 'pause', 'goal': goal['goal'], **pause}
    return {'state': 'go', 'goal': goal['goal'], 'sleep': 0, 'reason': ''}


def claude_session_goal_budget(session_id: str) -> dict:
    """Предохранитель: окно подписки аккаунта сессии сверх порога — `{sleep, reason}`, иначе `{}`.

    Снимок — самый свежий среди сессий того же аккаунта (по сбросу недельного окна). Снимка
    нет или окно уже сброшено — работать можно.
    """
    limits = _claude_session_goal_limits(session_id)
    now = time.time()
    for window, edge, label in (('seven_day', CLAUDE_SESSION_GOAL_PAUSE_7D, 'неделя'),
                                ('five_hour', CLAUDE_SESSION_GOAL_PAUSE_5H, '5 ч')):
        item = limits.get(window) or {}
        resets = float(item.get('resets_at') or 0)
        used = float(item.get('used_percentage') or 0)
        if resets > now and used >= edge:
            return {'sleep': int(resets - now) + 60,
                    'reason': f"окно {label} занято на {used:.0f}% (порог {edge}%), сброс "
                              f"{time.strftime('%d.%m %H:%M', time.localtime(resets))}"}
    return {}


def claude_session_goal_done(session_id: str, text: str) -> bool:
    """Goal достигнута: отметка `done_at`, итог — последним кругом. Круги после этого — `STOP`."""
    if not claude_session_goal_note(session_id, f'Достигнута: {text}'):
        return False
    goals = _claude_session_goal_read()
    for key, item in goals.items():
        if isinstance(item, dict) and (key == session_id or item.get('sid') == session_id):
            item['done_at'] = time.time()
    _claude_session_goal_write(goals)
    return True


def claude_session_goal_ask(session_id: str, question: str) -> bool:
    """Нужен ответ человека: Goal не держит ход, круги ждут. Снимается ответом (`claude_session_goal_seen`)."""
    if not claude_session_goal_note(session_id, f'❓ {question}'):
        return False
    goals = _claude_session_goal_read()
    for key, item in goals.items():
        if isinstance(item, dict) and (key == session_id or item.get('sid') == session_id):
            item.update({'asking': question[:CLAUDE_SESSION_GOAL_LAST], 'asking_at': time.time()})
    _claude_session_goal_write(goals)
    return True


def claude_session_goal_seen(session_id: str = '', pid: int = 0) -> None:
    """Человек написал в сессию — тревога увидена, вопрос отвечен. Нечего снимать — файл не трогается."""
    goals = _claude_session_goal_read()
    keys = [key for key, item in goals.items() if isinstance(item, dict)
            and (item.get('alert') or item.get('asking'))
            and (key in (session_id, f'pid:{pid}') or (session_id and item.get('sid') == session_id))]
    for key in keys:
        for field in ('alert', 'alert_at', 'asking', 'asking_at'):
            goals[key].pop(field, None)
    if keys:
        _claude_session_goal_write(goals)


def claude_session_goal_notes_path(session_id: str) -> str:
    """Файл записей кругов по цели сессии."""
    return os.path.join(os.path.expanduser(CLAUDE_SESSION_GOAL_NOTES), f'{session_id}.md')


def claude_session_goal_loop_brief(session_id: str, kind: str = 'loop') -> str:
    """Текст для `/loop`: короткий — правила круга приходят свежими от `round` на каждом круге.

    ⚠ Полный текст в `/loop` застывал: правка правил (память, план) не доходила до уже
    идущей цели, пока человек не скажет `g +`. `round` на GO печатает текущие правила.
    """
    module = f"PYTHONPATH={CLAUDE_SESSION_GOAL_PYPATH} python3 -m claude_.session.claude_session_goal"
    return (f"Session {kind.upper()} round. Run `{module} round {session_id}` and act on its output: "
            f"STOP / WAIT / PAUSE as it says; on GO it prints the current rules of the round — follow them.")


def claude_session_goal_loop(goal: str, session_id: str, kind: str = 'loop') -> str:
    """Текст круга для `/loop`: что делать на каждом пробуждении. По-английски — дешевле в токенах."""
    module = (f"PYTHONPATH={CLAUDE_SESSION_GOAL_PYPATH} python3 -m claude_.session.claude_session_goal")
    if kind == 'goal':
        return claude_session_goal_loop_goal(goal, session_id, module)
    head = f"Standing session LOOP, it never ends (set by the human with `l`): {goal}\n"
    return (head +
            f"One round:\n"
            f"1. Start with `{module} round {session_id}`. `STOP` — removed or achieved: stop the loop "
            f"(ScheduleWakeup stop) and do nothing else. `WAIT` — a question to the human is pending: do no work, "
            f"schedule the next wakeup at 3600 s, say nothing. `PAUSE <seconds> <why>` — the subscription window "
            f"is nearly used up: do NO work this round, just schedule the next wakeup (the runtime caps the "
            f"delay at 3600 s — use min(<seconds>, 3600)) and say nothing. `GO` — continue.\n"
            f"2. Read notes of previous rounds: {claude_session_goal_notes_path(session_id)} (may be absent).\n"
            f"3. Do the next useful step toward the goal. Bulky work (reading logs, searching, research) — "
            f"to DSH subagents (dsh-board). To watch logs, arm the Monitor tool on the log with a filter for "
            f"the lines that matter, instead of polling.\n"
            f"4. Nothing irreversible on your own (commits, push, prod, deleting, restarting services): "
            f"ask the human instead.\n"
            f"5. Record the result of the round in 1-3 lines, in Russian: `{module} note {session_id} \"<result>\"`.\n"
            f"   If the event the goal is waiting for has happened (a trigger: an error in the log, the awaited "
            f"change, a threshold): record it with `{module} note {session_id} --alert \"<what happened>\"`, "
            f"notify the human (PushNotification tool if available, plus a clear line in the chat), then KEEP "
            f"the loop going — it stays until the human removes it (or, for a GOAL, until it is achieved).\n"
            f"6. Schedule the next round yourself: nothing new — a long delay (1200-3600 s); something in "
            f"progress — shorter. Tell the human only what is new.")


def claude_session_goal_loop_goal(goal: str, session_id: str, module: str) -> str:
    """Текст работы Goal: план деревом, шаг за шагом, ретроспектива и новый цикл; объёмное — субагентам."""
    plan = module + '_plan'
    memory = module + '_memory'
    return (f"Session GOAL with an end (set by the human with `g`): {goal}\n"
            f"Work CONTINUOUSLY until it is achieved — a stop hook sends you back if you end the turn "
            f"without a reason. The work is driven by a PLAN kept in a file, not in this chat (the chat gets "
            f"compacted): `{plan} show {session_id}`.\n\n"
            f"Each step:\n"
            f"1. `{module} round {session_id}`: STOP — removed or achieved: stop the loop (ScheduleWakeup stop). "
            f"PAUSE <s> — subscription window nearly used up: no work, ScheduleWakeup min(<s>, 3600), end the "
            f"turn. GO — continue.\n"
            f"2. `{plan} next {session_id} --round`:\n"
            f"   EMPTY — no plan for this cycle. Read `{plan} show` (past cycles' retrospectives, dead ends, "
            f"the tried registry). First cycle: set `{plan} criterion {session_id} \"<how success is measured>\"` "
            f"and `progress`. Build the plan: 3-6 directions (`{plan} add {session_id} - \"<direction>\"`) "
            f"with concrete steps under them (`add {session_id} <parent> \"<step>\"`). Every step is ACTIVE work "
            f"with an end (find, check, make, ask) — never «watch», «wait for new tasks» or «monitor» as a step: "
            f"that is a Loop, and a Goal does not idle. Known directions exhausted — the first steps of the "
            f"new plan are subagent web research for NEW directions (not in the tried registry, not past dead "
            f"ends). Never re-add a direction "
            f"that is a dead end in a past cycle for the same reason. Boundaries you are unsure about (money, "
            f"accounts, acting on the human's behalf) — a step with a question on it.\n"
            f"   NODE <n> <step> — do it: `{plan} set {session_id} <n> doing`, then the work. Before any action "
            f"check the registry: `{plan} tried {session_id} \"<site:method>\"` — not NEW means it was done: "
            f"repeat only if something changed, and say what. After: record `tried` with the outcome, and set "
            f"the node `done` (with the result) or `dead` (with the reason — the next plan relies on it); split "
            f"it into substeps with `add` if it turned out bigger. Update `progress` when it moves.\n"
            f"   STALE <n> <step> — the step has spun several rounds without changing: close it NOW "
            f"(`set {session_id} <n> done|dead \"<why>\"`), then `next` again; nothing open — RETRO and a new "
            f"plan of active steps.\n"
            f"   WAIT <questions> — every open step waits for the human: end the turn, the answers come as "
            f"messages.\n"
            f"   RETRO — the plan is exhausted: write a retrospective (what worked, dead ends and why, what "
            f"was learned, progress vs the criterion) — `{plan} retro {session_id} \"<text>\"` — it starts the "
            f"next cycle with an empty plan; build the new plan from it.\n"
            f"3. Questions to the human ONLY through the AskUserQuestion tool — never as plain text in the "
            f"chat (plain text is not a question: the session shows as idle and nobody notices). Per step: "
            f"record it with `{plan} ask {session_id} <n> \"<question>\"`; if other branches can move, hand "
            f"them to subagents in the background FIRST (the question holds the turn until answered); then "
            f"call AskUserQuestion. Put the answer into that node (`set <n> doing \"answer: …\"`) and into "
            f"memory as `answer`. Options you offer are directions of ACTIVE work — never «watch passively», "
            f"«wait» or «close the goal»: only the human stops a goal (`g -`).\n"
            f"4. SUBAGENTS FIRST: every bulky step — search, research, reading, comparing, drafting, checking "
            f"— goes to DSH subagents (`dsh-board new … --out` / independent steps of the plan at once via "
            f"`dsh-board fanout`), answers checked with `dsh-board verify`. You only decide, keep the plan, "
            f"and accept results. NEVER block the turn waiting for them: every dsh-board command that waits "
            f"(`fanout`, `new … --wait`, `wait`) runs with run_in_background: true in the Bash tool — never "
            f"in the foreground. Then do other independent steps or end the turn: the background task wakes "
            f"you when the answers are in (the session shows as «фон»), and the human's messages are read at "
            f"once meanwhile. A step handed to subagents keeps its handover on the node: `{plan} set "
            f"{session_id} <n> doing \"subagents: <out-dir>\"`, one stable out-dir per step. Before launching "
            f"anything for a step, read its node: already handed over — re-run the SAME fanout with the SAME "
            f"out-dir (it re-attaches to the live cards instead of creating duplicates) or `dsh-board collect "
            f"<out-dir>`; never a new out-dir for the same work.\n"
            f"5. Nothing irreversible on your own (payments, registrations, messages to people, commits, prod): "
            f"a question on the step instead. Code belongs to the session's own project repository; the "
            f"`{CLAUDE_SESSION_GOAL_PYPATH}` checkout is only for running these commands.\n"
            f"6. After each step: `{module} note {session_id} \"<1-3 lines in Russian>\"`; an event worth "
            f"telling the human — `note --alert` and a clear line in the chat.\n"
            f"7. A pause is your call when waiting makes sense (a build, a reply, an external event): "
            f"ScheduleWakeup, then end the turn.\n"
            f"8. Achieved by the criterion: `{module} done {session_id} \"<what was achieved>\"`, tell the "
            f"human, ScheduleWakeup stop.\n\n"
            f"MEMORY shared by all goals, projects and subagents of this machine — use it so that no agent "
            f"steps on the same rake twice (`{memory}`):\n"
            f"- READ when building a plan: `search \"<the goal>\"` and per direction — known dead ends and "
            f"lessons shape the plan. Before a step about a site, platform or service: `check <domain>` (exact, "
            f"`bounty-x.com`); otherwise `search \"<the step>\"`. Before asking the human: `search "
            f"\"<question>\" --kind answer` — maybe already answered. Memory is ENGLISH ONLY, lowercase (texts, tags, "
            f"queries; Cyrillic is rejected) — translate before writing or searching. The score is shown, judge "
            f"relevance yourself.\n"
            f"- WRITE what the next agent must know, generalized and short: a fact about an entity (`add "
            f"<domain> fact \"fake bounty site, no payouts\"`), a dead end with the reason (`dead_end`), what "
            f"worked (`works`), a resource, every human answer (`answer`), 1-5 lessons at each retrospective "
            f"(`lesson`). Always `--tags` in English, lowercase (kyc, scam, bounty, payout) and `--goal \"<the goal in English>\"`.\n"
            f"- SUBAGENTS: put into every DSH task touching sites/services: \"Before working with a site run "
            f"`{memory} check <domain>`; record what you learn with `{memory} add <domain> fact|dead_end|works "
            f"\\\"...\\\" --tags ...`\".")


def _claude_session_goal_limits(session_id: str) -> dict:
    # `rate_limits` самого свежего снимка аккаунта этой сессии; своего снимка нет — самый свежий вообще.
    snapshots = []
    for path in glob.glob(os.path.join(os.path.expanduser(DSH_SAVING_RATE_DIR), '*.json')):
        try:
            with open(path, encoding='utf-8') as handle:
                snapshots.append(json.load(handle))
        except (OSError, ValueError):
            continue
    snapshots = [row for row in snapshots if isinstance(row, dict) and isinstance(row.get('rate_limits'), dict)]
    mine = next((row for row in snapshots if row.get('session_id') == session_id), None)
    if mine:
        account = str((mine['rate_limits'].get('seven_day') or {}).get('resets_at') or '')
        snapshots = [row for row in snapshots if dsh_saving_account_same(
            str((row['rate_limits'].get('seven_day') or {}).get('resets_at') or ''), account)]
    if not snapshots:
        return {}
    return max(snapshots, key=lambda row: float(row.get('at') or 0))['rate_limits']


def _claude_session_goal_read() -> dict:
    try:
        with open(os.path.expanduser(CLAUDE_SESSION_GOAL_FILE), encoding='utf-8') as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _claude_session_goal_write(goals: dict) -> None:
    path = os.path.expanduser(CLAUDE_SESSION_GOAL_FILE)
    tmp = f'{path}.{os.getpid()}.tmp'
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(tmp, 'w', encoding='utf-8') as handle:
            json.dump(goals, handle, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError:
        pass


if __name__ == '__main__':
    command, session = (sys.argv[1:3] + ['', ''])[:2]
    if command == 'round':
        verdict = claude_session_goal_round(session)
        print({'go': 'GO', 'pause': f"PAUSE {verdict['sleep']} {verdict['reason']}", 'stop': 'STOP',
               'wait': 'WAIT'}[verdict['state']])
        if verdict['state'] == 'go':
            # Правила круга — свежие на каждом круге (`claude_session_goal_loop_brief`).
            print('\n' + claude_session_goal_loop(verdict['goal'], session,
                                                  claude_session_goal_get(session).get('kind') or 'loop'))
    elif command == 'done' and len(sys.argv) > 3:
        sys.exit(0 if claude_session_goal_done(session, ' '.join(sys.argv[3:])) else 1)
    elif command == 'ask' and len(sys.argv) > 3:
        sys.exit(0 if claude_session_goal_ask(session, ' '.join(sys.argv[3:])) else 1)
    elif command == 'get':
        print(claude_session_goal_get(session).get('goal') or '')
    elif command == 'note' and len(sys.argv) > 3:
        words = sys.argv[3:]
        loud = '--alert' in words
        words = [word for word in words if word != '--alert']
        sys.exit(0 if words and claude_session_goal_note(session, ' '.join(words), loud) else 1)
    else:
        print(__doc__)
        sys.exit(2)
