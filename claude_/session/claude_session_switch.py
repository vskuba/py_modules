"""Переключение между сессиями Claude Code кликом: таблица со ссылками и сервер на петле.

Терминал JetBrains отдаёт наружу только `http://`-ссылки (свою схему вроде
`claude-session://` молча глотает — проверено), поэтому клик идёт так:
ссылка в статусной строке → браузер (или плагин IDE, без браузера) →
`GET /switch/<sessionId>` этого сервера → панель tmux сессии, а если она не в tmux —
вкладка терминала JetBrains с её заголовком (`jetbrains_tab_select`).

```bash
PYTHONPATH=. python -m claude_.session.claude_session_switch serve          # сервер
PYTHONPATH=. python -m claude_.session.claude_session_switch table [--rows N]
```

⚠ Не нашлось ни панели, ни вкладки — клик открывает страницу с причиной.
⚠ Ответ на клик — `204 No Content`: часть браузеров тогда не оставляет пустую вкладку.
Не вышло переключить — страница с причиной, иначе клик «ничего не делает» молча.
"""
import argparse
import http.server
import html
import json
import os
import sys
import time
import urllib.parse

from claude_.session.claude_session_backend import claude_session_backend_request
from claude_.session.claude_session_close import claude_session_close_armed, claude_session_close_click
from claude_.session.claude_session_ready import claude_session_ready_seen
from claude_.session.claude_session_restore import claude_session_restore_snapshot
from claude_.session.claude_session_goal_plan import claude_session_goal_plan_summary
from claude_.session.claude_session_live import claude_session_live_find, claude_session_live_list, \
    claude_session_live_orphans
from dsh_.dsh_motor_badge import dsh_motor_badge, dsh_motor_badge_ask
from gnome_.gnome_window import gnome_window_activate
from jetbrains_.jetbrains_tab import jetbrains_tab_attach, jetbrains_tab_new, jetbrains_tab_select
from tmux_.tmux_ import tmux_focus, tmux_pane_title, tmux_window_new
from tool_.tool_cli import ToolArgumentParser

# Адрес сервера переключения: только петля.
CLAUDE_SESSION_SWITCH_HOST = '127.0.0.1'
CLAUDE_SESSION_SWITCH_PORT = 8797

# Сколько ждать, пока шапка вкладки с tmux сменится на заголовок новой панели.
CLAUDE_SESSION_SWITCH_TITLE_DELAY = 0.4

# Чем запускается новая сессия: обёртка claude-shell (ответы через Telegram).
CLAUDE_SESSION_SWITCH_COMMAND = 'claude-shell'

# Журнал кликов: что пришло и чем кончилось — «клик ничего не сделал» разбирается по нему.
CLAUDE_SESSION_SWITCH_LOG = '~/.cache/claude-session-switch.log'
# Полные названия строк таблицы: `[{shown, full}]`. Читает плагин IDE Claude Tab
# Switch — подсказка при наведении на название (`ClaudeTabHover`); у терминала `title` нет.
CLAUDE_SESSION_SWITCH_TITLES = '~/.cache/claude-session-titles.json'
# Подсказки при наведении в IDE (плагин claude-tab, `ClaudeTabHover`): «текст на экране» →
# «подсказка». Значок «ℹ» стоит в своей строке таблицы на месте ✖ (`statusline.sh`): свою
# сессию не закрыть, клетка пустовала. ⚠ «ℹ» (U+2139) — узкий; «ⓘ» шириной «A» сбил бы сетку.
# Текст — HTML: Swing переносит строки только по `<br>`. Подсказки на названиях сессий сняты.
# Пара с `from`/`to` — зона не на самом тексте, а в клетках от его начала: так подсказка
# висит над спиннером «фон» (`_claude_session_switch_tip_bg`) — его кадры меняются.
# Слово в колонке цели по её виду: круги без конца (`/loop`) или цель с концом.
CLAUDE_SESSION_SWITCH_GOAL_WORD = {'loop': 'Loop', 'goal': 'Goal'}
CLAUDE_SESSION_SWITCH_TIPS = [{'shown': 'ℹ', 'full': '<html>t &lt;текст&gt; — Сменить текст заголовка сессии.<br>'
                                                      'd &lt;задача&gt; — Задача будет выполняться саб-агентом.<br>'
                                                      'l &lt;задача&gt; — Loop: делать кругами без конца.<br>'
                                                      'g &lt;цель&gt; — Goal: делать кругами до достижения цели.<br>'
                                                      'g+ / l+ — Поднять круги (после паузы или перезапуска).<br>'
                                                      'g= / l= — Пауза: круги стоят, субагенты снимаются с моторов.<br>'
                                                      'l- / g- — Снять Loop / Goal: круги останавливаются.</html>'}]

# Подсказка над колонкой инструментов — топ из стольких.
CLAUDE_SESSION_SWITCH_TOOLS_TOP = 10
# Значок перед числом запущенных инструментов.
CLAUDE_SESSION_SWITCH_TOOLS_ICON = '⚒'

# Подсказка над цифрой мотора — до стольких знаков на задачу субагента: кратко, не промпт.
CLAUDE_SESSION_SWITCH_AGENT_TIP = 160

# Сколько строк таблицы в статусной строке.
CLAUDE_SESSION_SWITCH_ROWS = 8

# Ширина колонки имени.
CLAUDE_SESSION_SWITCH_NAME = 80

# Сколько знаков имени проекта перед заголовком.
CLAUDE_SESSION_SWITCH_PROJECT = 32

# Название свежей сессии, пока Claude Code не дал ей заголовок.
CLAUDE_SESSION_SWITCH_UNTITLED = 'Новая сессия'

# Сколько знаков вопроса сессии показывать в конце строки.
CLAUDE_SESSION_SWITCH_QUESTION = 60

# Значок приложения, где открыта сессия, — как логотип JetBrains: две буквы на плашке с
# переходом двух фирменных цветов (256-цветная палитра; картинок статусная строка не
# показывает). Ширина — 4 клетки у всех, чтобы колонка не плыла.
_CLAUDE_SESSION_SWITCH_BADGE = {
    'PyCharm': ('PC', 35, 220), 'PhpStorm': ('PS', 99, 205), 'GoLand': ('GO', 33, 135),
    'WebStorm': ('WS', 45, 33), 'IDEA': ('IJ', 205, 208), 'Rider': ('RD', 208, 161),
    'CLion': ('CL', 41, 33), 'RustRover': ('RR', 208, 45), 'VS Code': ('VS', 33, 39),
    'Cursor': ('CU', 245, 252), 'Терминал': ('>_', 240, 244), 'Konsole': ('>_', 240, 244),
    'kitty': ('>_', 240, 244), 'Alacritty': ('>_', 240, 244), 'WezTerm': ('>_', 240, 244),
}

# Радиокнопка строки: пустая у всех; своё окно статусная строка меняет на полную.
CLAUDE_SESSION_SWITCH_RADIO = '○'

# Вид статуса в таблице: цвет и слово.
_CLAUDE_SESSION_SWITCH_LOOK = {'ready': ('\x1b[1;92m', 'Ready'),
                               'waiting': ('\x1b[38;5;208m', 'вопрос'),
                               'busy': ('\x1b[33m', 'работает'),
                               'shell': ('\x1b[36m', 'фон'),
                               'idle': ('\x1b[90m', 'ждёт')}


def claude_session_switch_to(session_id: str, pid: int = 0, client: str = '') -> str:
    """Вывести сессию `session_id` на экран: панель tmux, а не в tmux — вкладку JetBrains.

    Вкладка IDE ищется по заголовку сессии (он же — шапка вкладки) плагином Claude Tab
    Switch (`jetbrains_tab_select`).

    Args:
        pid: именно эта копия беседы (у скрытого двойника тот же `sessionId`).
        client: tty клиента tmux, в котором кликнули (`X-Tmux-Client` от привязки мыши в
            `~/.tmux.conf`): сессия открывается **в этой же вкладке**. Прежняя сессия вкладки
            уходит в «скрыта» и возвращается кликом. Пусто (клик не из tmux) — своя вкладка
            сессии, а без неё новая вкладка IDE.

    Returns:
        Пусто — переключено; иначе причина отказа словами.
    """
    # `pid` — именно эта копия беседы: у скрытого двойника тот же `sessionId`, что у видимой.
    row = next((row for row in claude_session_live_list() if row['pid'] == pid), {}) if pid else {}
    row = row or claude_session_live_find(session_id)
    if not row:
        return f'сессии {session_id} нет среди живых'
    claude_session_ready_seen(row['sessionId'], row['pid'])  # перешли на неё — «Ready» снят
    # Шапка вкладки — та, что стоит сейчас: у сессии без заголовка Claude Code пишет «Claude
    # Code»; среди одинаковых вкладок берётся вкладка проекта сессии.
    title = row['title'] or 'Claude Code'
    project = os.path.basename(row['cwd'].rstrip('/'))
    if row['pane'] and client:
        if not tmux_focus(row['pane'], client=client):
            return f"tmux не переключил вкладку {client} на {row['pane']}"
        return ''
    if row['pane']:
        # Сессию tmux не показывает ни одна вкладка — своя новая вкладка IDE, подключённая к
        # ней. Чужую вкладку переводить нельзя: показанная в ней сессия уходила с экрана и
        # оставалась «скрытой». Плагин без `attach` (старый) — по-прежнему чужая вкладка.
        if not tmux_focus(row['pane'], steal=False):
            session = row['pane'].split(':', 1)[0]
            if _claude_session_switch_raise(jetbrains_tab_attach(row['cwd'], session)):
                return ''
            if not tmux_focus(row['pane']):
                return f"tmux не переключил на {row['pane']}: нет подключённого клиента?"
        # tmux во вкладке JetBrains: её шапка — заголовок текущей панели (`set-titles`),
        # и после переключения она уже его носит. Не нашлась — tmux не в IDE, это не отказ.
        time.sleep(CLAUDE_SESSION_SWITCH_TITLE_DELAY)
        _claude_session_switch_raise(jetbrains_tab_select(tmux_pane_title(row['pane']) or title, project))
        return ''
    if _claude_session_switch_raise(jetbrains_tab_select(title, project)):
        return ''
    return (f"вкладки «{title}» нет ни в одной IDE с плагином Claude Tab Switch "
            f"и сессия «{row['name']}» не в tmux")


def claude_session_switch_new(cwd: str, tmux_session: str = '') -> str:
    """Новая сессия Claude Code: окном tmux в той же вкладке или новой вкладкой IDE.

    Args:
        cwd: папка проекта — там запустится Claude.
        tmux_session: окно, где нажали «+», само в tmux — новая сессия становится окном
            этой сессии tmux и сразу показывается в той же вкладке терминала; радиокнопка
            потом переключает между окнами. Пусто — вкладка терминала в IDE этого проекта.

    Returns:
        Пусто — открыта; иначе причина отказа словами.
    """
    if tmux_session:
        # Через интерактивную оболочку: окно берёт PATH того, кто его создаёт (служба без
        # nvm), и голый `claude` в нём не находился — окно молча закрывалось.
        shell = os.environ.get('SHELL') or '/bin/bash'
        # claude-shell, а не голый claude: в нём ответы на вопросы через Telegram.
        if tmux_window_new(tmux_session, cwd, [shell, '-ic', CLAUDE_SESSION_SWITCH_COMMAND],
                           os.path.basename(cwd.rstrip('/'))):
            return ''
        return f'tmux не открыл окно в сессии «{tmux_session}»'
    if jetbrains_tab_new(cwd):
        return ''
    return 'ни одной IDE с плагином Claude Tab Switch — открыть вкладку негде'


def claude_session_switch_table(rows: int = CLAUDE_SESSION_SWITCH_ROWS) -> str:
    """Таблица сессий для статусной строки: радиокнопка и имя — ссылками на переключение.

    Таблица общая на все окна: радиокнопку своей строки (`○` → `◉`) отмечает статусная
    строка окна сама — по `sessionId`, который есть в ссылке каждой строки.
    """
    # Только то, на что можно переключиться: фоновые и отсоединённые от экрана — мимо.
    every = claude_session_live_list()
    # Снимок открытых сессий — для подъёма после перезагрузки (`claude_session_restore`).
    # Сбой снимка таблицу не роняет: она важнее.
    try:
        claude_session_restore_snapshot(every)
    except Exception:  # noqa: BLE001
        pass
    sessions = [row for row in every if row['visible']]
    # По алфавиту «проект: название»; группы — свой проект, своя IDE, чужая IDE — раскладывает
    # статусная строка окна (по `proj=`/`host=` в ссылке), порядок внутри группы — этот.
    sessions.sort(key=lambda row: (os.path.basename(row['cwd'].rstrip('/')).lower(),
                                   (row['title'] or CLAUDE_SESSION_SWITCH_UNTITLED).lower()))
    armed = claude_session_close_armed()
    lines, tips = [], list(CLAUDE_SESSION_SWITCH_TIPS)
    for row in sessions[:rows]:
        color, state = _CLAUDE_SESSION_SWITCH_LOOK.get(row['status'], _CLAUDE_SESSION_SWITCH_LOOK['idle'])
        # «Ready» — ход закончен и ждёт человека; пока на сессию работают субагенты DSH,
        # ход по сути не закончен — это «фон», а не «Ready».
        if row.get('ready'):
            color, state = _CLAUDE_SESSION_SWITCH_LOOK['shell' if row['agents'] else 'ready']
        # У Goal состояний три, «Ready» у неё не бывает: работает, задала вопрос (на шаге плана
        # или всей цели — «?» и текст вопроса в конце строки), работает в фоне (субагенты,
        # назначенный круг, окно подписки — спиннер «фон» и подсказка «В фоне:»).
        question = row['question']
        goal = row.get('goal') or {}
        if goal.get('held_at') and row['status'] != 'busy':
            # Пауза человека (`g =`): круги стоят до `g +` — «ждёт».
            color, state = _CLAUDE_SESSION_SWITCH_LOOK['idle']
        elif goal.get('kind') == 'goal' and not goal.get('done_at') and row['status'] != 'busy':
            asks = claude_session_goal_plan_summary(goal.get('sid') or '').get('asks') or []
            asked = goal.get('asking') or (asks[0].split(': ', 1)[-1] if asks else '')
            if asked:
                color, state = _CLAUDE_SESSION_SWITCH_LOOK['waiting']
                question = question or asked
            else:
                color, state = _CLAUDE_SESSION_SWITCH_LOOK['shell']
        # У Loop тоже три, и «Ready» нет — круги без конца: работает, фон (идут её фоновые
        # команды или субагенты), ждёт следующего круга.
        elif goal and (goal.get('kind') or 'loop') == 'loop' and row['status'] not in ('busy', 'waiting'):
            color, state = _CLAUDE_SESSION_SWITCH_LOOK['shell' if row.get('shells') or row['agents'] else 'idle']
        # «Проект: заголовок» — заголовок тот же, что в шапке вкладки; пока его нет (свежая
        # сессия) — «Новая сессия», а не служебное имя вроде «cyberai-61». Проект — имя папки.
        # Длинное имя проекта (cashier-service-payment-gateway) съело бы заголовок — короче.
        project = _claude_session_switch_short(os.path.basename(row['cwd'].rstrip('/')) or '—',
                                               CLAUDE_SESSION_SWITCH_PROJECT)
        name = _claude_session_switch_short(f"{project}: {row['title'] or CLAUDE_SESSION_SWITCH_UNTITLED}",
                                            CLAUDE_SESSION_SWITCH_NAME)
        padded = name + ' ' * (CLAUDE_SESSION_SWITCH_NAME - len(name))
        if state == _CLAUDE_SESSION_SWITCH_LOOK['shell'][1]:
            _claude_session_switch_tip_bg(tips, name, row)
        if row.get('goal'):
            _claude_session_switch_tip_goal(tips, name, row['goal'], row.get('wakeup') or {})
        # Колонка моторов: за названием 56 клеток (цель, состояние, инструменты, токены, окно,
        # доля) и « bg».
        _claude_session_switch_tip_agents(tips, name, row['agents'],
                                          CLAUDE_SESSION_SWITCH_NAME + 56 + (3 if row['kind'] == 'bg' else 0))
        _claude_session_switch_tip_tools(tips, name, row.get('tools') or {})
        # Ссылка — у каждой строки: сессия не в tmux на клик ответит страницей с причиной,
        # а `sessionId` в строке нужен статусной строке, чтобы пометить своё окно.
        url = f"http://{CLAUDE_SESSION_SWITCH_HOST}:{CLAUDE_SESSION_SWITCH_PORT}/switch/{row['sessionId']}"
        padded = (_claude_session_switch_link(url, _claude_session_switch_project(name, project),
                                              row['host'], row['pid'], row['job'], row['cwd'], row['account'])
                  + padded[len(name):])
        # Название — на тёмной плашке во всю колонку, как кнопка «+»: видно, куда кликать;
        # по пробелу внутри слева и справа — отступы (сверху и снизу их в терминале нет).
        padded = f'\x1b[38;5;252;48;5;235m {padded} \x1b[0m'
        radio = _claude_session_switch_link(url, CLAUDE_SESSION_SWITCH_RADIO, row['host'], row['pid'], row['job'])
        close = _claude_session_switch_link(url.replace('/switch/', '/close/'),
                                            _claude_session_switch_cross(row['sessionId'] in armed),
                                            row['host'], row['pid'], row['job'])
        bg = ' bg' if row['kind'] == 'bg' else ''
        host = _claude_session_switch_badge(row['host'])
        # Строка начинается невидимым сбросом цвета: Claude Code срезает пробелы в начале
        # строки статуса, и без него отступ пропадал у всех строк, кроме подсвеченной своей.
        # Значок IDE — перед названием, состояние — сразу за ним (ширина та же: 3 слева + 2+8+4).
        lines.append(f"\x1b[0m {close}  {radio} {host}\x1b[0m {padded}  {_claude_session_switch_goal(row.get('goal'))}  {_claude_session_switch_state(color, state, question)}\x1b[0m "
                     f"{_claude_session_switch_tools(row.get('tools') or {})} "
                     f"{_claude_session_switch_spent(row['tokens_in'], row['tokens_out'])} "
                     f"{_claude_session_switch_spent(row['window_in'], row['window_out'])} "
                     f"{_claude_session_switch_pct(row['window_pct'])}\x1b[90m{bg}\x1b[0m"
                     f"  {_claude_session_switch_agents(row['agents'])}"
                     f"{_claude_session_switch_question(question)}")
    # Моторы, чей хозяин закрыт или скрыт, — внизу, тусклым: иначе работа пропала бы с глаз.
    for orphan in claude_session_live_orphans(every):
        # Та же сетка, что у строки сессии: крестика, радиокнопки, значка IDE и токенов нет —
        # пустые клетки их ширины; «закрыта»/«скрыта» — в колонке состояния.
        name = _claude_session_switch_short(
            f"{orphan['project'] or '—'}: {orphan['title'] or CLAUDE_SESSION_SWITCH_UNTITLED}",
            CLAUDE_SESSION_SWITCH_NAME)
        padded = f'{name:<{CLAUDE_SESSION_SWITCH_NAME}}'
        # Скрытая (жива, но без вкладки) — ссылкой, как строка сессии: клик выводит её на
        # экран своей вкладкой. Закрытой выводить нечего.
        if orphan['state'] == 'скрыта':
            url = f"http://{CLAUDE_SESSION_SWITCH_HOST}:{CLAUDE_SESSION_SWITCH_PORT}/switch/{orphan['owner']}"
            url += f"?pid={orphan['pid']}" if orphan['pid'] else ''
            padded = _claude_session_switch_link(url, name) + padded[len(name):]
        # «✖» у скрытой с вкладкой-копией: закрыть её совсем — все скрытые копии беседы,
        # видимую не трогая (`hidden=1`). Два клика, как у строки сессии.
        close = '  '
        if orphan['state'] == 'скрыта' and orphan['pid']:
            close = _claude_session_switch_link(
                f"http://{CLAUDE_SESSION_SWITCH_HOST}:{CLAUDE_SESSION_SWITCH_PORT}/close/{orphan['owner']}?hidden=1",
                _claude_session_switch_cross(f"hidden:{orphan['owner']}" in armed)) + ' '
        # Значка IDE нет — пустые клетки его ширины перед названием.
        _claude_session_switch_tip_agents(tips, name, orphan['agents'], CLAUDE_SESSION_SWITCH_NAME + 56)
        lines.append(f"\x1b[0m {close}        \x1b[38;5;244m {padded} \x1b[0m"
                     f"{' ' * 2}\x1b[90m–     {_claude_session_switch_copies(orphan):<8}\x1b[0m {' ' * 5} {' ' * 12} {' ' * 12} {' ' * 4}"
                     f"  {_claude_session_switch_agents(orphan['agents'])}")
    if len(sessions) > rows:
        lines.append(f'\x1b[0m  \x1b[90m… ещё {len(sessions) - rows}\x1b[0m')
    _claude_session_switch_titles_write(tips)
    return '\n'.join(lines)


def claude_session_switch_serve(port: int = CLAUDE_SESSION_SWITCH_PORT) -> None:
    """Поднять сервер переключения на петле: `GET /switch/<sessionId>`, `GET /new?cwd=…`,
    `GET /backend?pid=<claude>&to=<бэкенд>`."""
    http.server.ThreadingHTTPServer((CLAUDE_SESSION_SWITCH_HOST, port),
                                    _ClaudeSessionSwitchHandler).serve_forever()


def _claude_session_switch_tmux_of(session_id: str) -> str:
    # Сессия tmux, в которой видна сессия `session_id`: своя панель или окно в фоновую
    # сессию (`job`). Видимое на экране — первым: окон в одну фоновую сессию бывает много.
    if not session_id:
        return ''
    rows = [row for row in claude_session_live_list()
            if row.get('pane') and (row['sessionId'] == session_id or row.get('job') == session_id)]
    rows.sort(key=lambda row: not row['visible'])
    return rows[0]['pane'].split(':')[0] if rows else ''


def _claude_session_switch_badge(host: str) -> str:
    badge = _CLAUDE_SESSION_SWITCH_BADGE.get(host)
    if not badge:
        return '\x1b[90m ·· \x1b[0m'
    letters, left, right = badge
    return (f'\x1b[1;38;5;16;48;5;{left}m {letters[0]}'
            f'\x1b[48;5;{right}m{letters[1]} \x1b[0m')


def _claude_session_switch_copies(orphan: dict) -> str:
    # «скрыта ×3» — у беседы несколько скрытых копий (двойники `/resume`, окна в фоновую).
    copies = orphan.get('copies') or 0
    return f"{orphan['state']} ×{copies}" if copies > 1 else orphan['state']


def _claude_session_switch_raise(ide_project: str) -> str:
    # Вкладка выбрана — окно IDE вперёд: на Wayland это может только оболочка, через
    # расширение claude-window@local (`gnome_window_activate`). Заголовок окна IDE содержит
    # имя проекта. Расширения нет — вкладка всё равно выбрана, окно остаётся, где было.
    if ide_project:
        gnome_window_activate(ide_project, 'jetbrains')
    return ide_project


def _claude_session_switch_project(name: str, project: str) -> str:
    # Проект в начале названия — своим цветом (голубовато-серым), дальше цвет плашки.
    prefix = f'{project}:'
    if not name.startswith(prefix):
        return name
    return f'\x1b[38;5;110m{prefix}\x1b[38;5;252m{name[len(prefix):]}'


def _claude_session_switch_state(color: str, state: str, question: str) -> str:
    # Колонка состояния, 8 клеток. Сессия ждёт ответа — впереди мигающий «?»: состояние
    # читают глазами по колонке (за названием знак убран — дублировал).
    if question:
        return f"{dsh_motor_badge_ask()} {color}{state:<6}"
    if state == _CLAUDE_SESSION_SWITCH_LOOK['ready'][1]:
        # «R» мигает сам терминал (SGR 5): статусная строка перерисовывается раз в секунду,
        # быстрее ею не мигнуть.
        return f"{color}\x1b[5m{state[0]}\x1b[25m{state[1:]:<7}"
    return f"{color}{state:<8}"


def _claude_session_switch_question(question: str) -> str:
    # Текст вопроса — в конце строки, оранжевым: ширина у него своя.
    if not question:
        return ''
    return f"  \x1b[38;5;208m{_claude_session_switch_short(question, CLAUDE_SESSION_SWITCH_QUESTION)}\x1b[0m"


def _claude_session_switch_cross(armed: bool) -> str:
    # «✖» закрытия (жирный — крупнее тонкого ✕): тусклый в покое, белый на красном —
    # взведён, ждёт второго клика.
    return '\x1b[1;97;41m✖\x1b[0m' if armed else '\x1b[1;38;5;242m✖\x1b[0m'


def _claude_session_switch_link(url: str, text: str, host: str = '', pid: int = 0, job: str = '',
                                cwd: str = '', account: str = '') -> str:
    # Параметры ссылки OSC 8 — на экран не выходят: `host=` — по нему окно ставит вперёд
    # сессии своей IDE; `pid=` — по нему окно узнаёт свою строку. ⚠ Не по `sessionId`:
    # после `/resume` внутри сессии Claude Code отдаёт статусной строке id нового разговора,
    # а файл сессии хранит прежний; процесс же тот же. `job=` — окно смотрит в фоновую
    # сессию: её статусную строку рисует фоновая и узнаёт свою строку по этому id.
    # `proj=` — имя папки проекта: окно ставит вперёд сессии своего проекта.
    # `acc=` — аккаунт подписки: доли чужих аккаунтов окно красит серым (окна разные).
    # Разделители `;`, `:` в значениях нельзя.
    project = os.path.basename(cwd.rstrip('/')).replace(' ', '_').replace(':', '_').replace(';', '_')
    params = ':'.join(part for part in (f"host={host.replace(' ', '_')}" if host else '',
                                         f'pid={pid}' if pid else '', f'job={job}' if job else '',
                                         f'proj={project}' if project else '',
                                         f'acc={account}' if account else '') if part)
    return f'\x1b]8;{params};{url}\x1b\\{text}\x1b]8;;\x1b\\'


def _claude_session_switch_tip_bg(tips: list, name: str, row: dict) -> None:
    # Подсказка над спиннером «фон»: что идёт в фоне. Якорь — название строки (оно в строке
    # одно), зона — колонка состояния: за названием (`CLAUDE_SESSION_SWITCH_NAME` клеток)
    # правый отступ плашки и два пробела, 4 клетки цели и два пробела, дальше 8 клеток состояния.
    items = [f'⏵ {html.escape(desc)}' for desc in row.get('shells') or []]
    items += [f'DSH: {html.escape(agent.get("name") or "")}' + (' (в очереди)' if agent.get('queued') else '')
              for agent in row.get('agents') or []]
    if not items:
        return
    start = CLAUDE_SESSION_SWITCH_NAME + 9
    tips.append({'shown': name, 'full': '<html><b>В фоне:</b><br>' + '<br>'.join(items) + '</html>',
                 'from': start, 'to': start + 8})


def _claude_session_switch_tools(tools: dict) -> str:
    # Колонка инструментов, 5 клеток между состоянием и токенами: значок «⚒» и сколько
    # инструментов проекта сессия запустила (журнал `tool_usage`). ⚠ «⚒» (U+2692) — в одну
    # клетку; 🔧 и 🛠 — эмодзи в две, сбили бы сетку. Ни одного — серый прочерк, без значка.
    runs = int(tools.get('runs') or 0)
    if not runs:
        return '\x1b[90m    –\x1b[0m'
    # Значок — вплотную к числу через пробел, всё вместе вправо: «  ⚒ 2», «⚒ 123», «⚒1234».
    count = str(runs) if runs < 10000 else '9k+'
    text = f'{CLAUDE_SESSION_SWITCH_TOOLS_ICON} {count}' if len(count) < 4 else CLAUDE_SESSION_SWITCH_TOOLS_ICON + count
    return f'\x1b[38;5;183m{text:>5}\x1b[0m'


def _claude_session_switch_tip_tools(tips: list, name: str, tools: dict) -> None:
    # Подсказка над колонкой инструментов — только эта сессия: запуски, с ошибкой, поиски и
    # топ инструментов по запускам (общую за 7 дней сняли: человеку хватает своей). Нечего
    # сказать — подсказки нет. Зона — 5 клеток сразу за состоянием (до NAME+17).
    if not (tools.get('runs') or tools.get('finds')):
        return
    start = CLAUDE_SESSION_SWITCH_NAME + 18
    text = '<html>' + _claude_session_switch_tools_block('Эта сессия', tools) + '</html>'
    tips.append({'shown': name, 'full': text, 'from': start, 'to': start + 5})


def _claude_session_switch_tools_block(title: str, tools: dict) -> str:
    # Счёт и топ одной части подсказки инструментов; запусков нет — так и сказано, без топа.
    text = f"<b>{title}</b>: запусков {tools.get('runs') or 0}"
    if tools.get('failed'):
        text += f", с ошибкой {tools['failed']}"
    text += f", поисков {tools.get('finds') or 0}"
    # Списки по проектам: инструменты проекта сверху, универсальные (`py_modules`) ниже —
    # порядок задаёт `tool_usage_session`. Старый счёт без `projects` — одним списком.
    groups = tools.get('projects') or {'': tools.get('tools') or {}}
    for project, counts in groups.items():
        if project:
            text += f'<br><b>{html.escape(_claude_session_switch_tools_title(project))}</b>'
        top = list(counts.items())
        for place, (module, count) in enumerate(top[:CLAUDE_SESSION_SWITCH_TOOLS_TOP], 1):
            text += f'<br>{place}. {html.escape(module)} — {count}'
        if len(top) > CLAUDE_SESSION_SWITCH_TOOLS_TOP:
            text += f'<br>… ещё {len(top) - CLAUDE_SESSION_SWITCH_TOOLS_TOP}'
    return text


def _claude_session_switch_tools_title(project: str) -> str:
    # Заголовок списка: общий слой — «универсальные», события без проекта (старые) — «прочие».
    if project == 'py_modules':
        return 'Универсальные — py_modules'
    return 'Прочие' if project == '?' else f'Проект {project}'


def _claude_session_switch_tip_agents(tips: list, name: str, agents: list, start: int) -> None:
    # Подсказка над цифрой мотора: что делает субагент — кратко (цель карточки, а не промпт),
    # и его вопрос, если ждёт ответа. Зоны — клетки значков в том порядке и той ширины, что
    # рисует `_claude_session_switch_agents`: цифра (1), с вопросом « ?» (+2), пробел между.
    working = sorted((agent for agent in agents or [] if not agent.get('queued')),
                     key=lambda agent: str(agent['motor']))
    cell = start
    for agent in working:
        width = 3 if agent.get('question') else 1
        text = f"<html><b>Мотор {html.escape(str(agent.get('motor') or '?'))}</b>"
        if agent.get('session'):
            text += f" · {html.escape(agent['session'])}"
        text += '<br>' + html.escape(_claude_session_switch_short(agent.get('name') or '',
                                                                   CLAUDE_SESSION_SWITCH_AGENT_TIP))
        if agent.get('question'):
            text += ('<br><b><font color="#ff8700">Ждёт ответа</font></b>: '
                     + html.escape(_claude_session_switch_short(agent['question'], CLAUDE_SESSION_SWITCH_AGENT_TIP)))
        tips.append({'shown': name, 'full': text + '</html>', 'from': cell, 'to': cell + width})
        cell += width + 1
    queued = [agent for agent in agents or [] if agent.get('queued')]
    if queued:
        items = [html.escape(_claude_session_switch_short(agent.get('name') or agent.get('session') or '',
                                                          CLAUDE_SESSION_SWITCH_AGENT_TIP)) for agent in queued]
        tips.append({'shown': name, 'full': '<html><b>В очереди моторов:</b><br>' + '<br>'.join(items) + '</html>',
                     'from': cell, 'to': cell + len(f'+{len(queued)}')})


def _claude_session_switch_goal(goal: dict) -> str:
    # Колонка цели, 4 клетки между названием и состоянием — слово вида цели: «Loop» (круги
    # `/loop` по `g …`; записи без вида — тоже он) или «Goal». Текст — подсказкой при
    # наведении. Нет цели — серый прочерк, как у пустых колонок.
    if not goal:
        return '\x1b[90m–   \x1b[0m'
    word = CLAUDE_SESSION_SWITCH_GOAL_WORD.get(goal.get('kind') or 'loop', 'Loop')
    # Goal достигнута — зелёное слово: круги кончились, цель висит, пока её не снимут.
    if goal.get('done_at'):
        return f'\x1b[1;38;5;35m{word}\x1b[0m'
    # Вопрос человеку (Goal ждёт ответа — на всей цели или на шаге плана) — жёлтое слово.
    if goal.get('asking') or (claude_session_goal_plan_summary(goal.get('sid') or '').get('asks')):
        return f'\x1b[1;38;5;220m{word}\x1b[0m'
    # Тревога (случилось событие, человек ещё не видел) — оранжевое мигающее слово.
    if goal.get('alert'):
        return f'\x1b[1;5;38;5;208m{word}\x1b[0m'
    # Пауза человека (`g =`) или предохранителя (окно подписки занято) — серое слово.
    if goal.get('held_at') or float(goal.get('paused_until') or 0) > time.time():
        return f'\x1b[1;38;5;244m{word}\x1b[0m'
    return f'\x1b[1;38;5;141m{word}\x1b[0m'


def _claude_session_switch_tip_goal(tips: list, name: str, goal: dict, wakeup: dict) -> None:
    # Подсказка над словом цели: за названием отступ плашки и два пробела (3) — 4 клетки цели.
    start = CLAUDE_SESSION_SWITCH_NAME + 3
    since = time.strftime('%d.%m %H:%M', time.localtime(goal.get('at') or 0))
    text = f'<html><b>{CLAUDE_SESSION_SWITCH_GOAL_WORD.get(goal.get("kind") or "loop", "Loop")}</b> (с {since}):<br>' + html.escape(goal.get('goal') or '').replace('\n', '<br>')
    if float(goal.get('paused_until') or 0) > time.time():
        until = time.strftime('%d.%m %H:%M', time.localtime(goal['paused_until']))
        text += f'<br><br><b>Пауза до {until}</b>: ' + html.escape(goal.get('paused_why') or '')
    plan = claude_session_goal_plan_summary(goal.get('sid') or '')
    if plan:
        counts = plan['counts']
        text += (f"<br><br><b>План</b>, цикл {plan['cycle']}: сделано {counts['done']}, в работе "
                 f"{counts['doing']}, впереди {counts['todo']}, тупиков {counts['dead']}, вопросов {counts['ask']}")
        if plan['criterion']:
            text += f"<br>Критерий: {html.escape(plan['criterion'])}"
        if plan['progress']:
            text += f"<br>Прогресс: <b>{html.escape(plan['progress'])}</b>"
        if plan['doing']:
            text += '<br>Сейчас: ' + html.escape('; '.join(plan['doing']))
        if plan['asks']:
            text += ('<br><b><font color="#ffd700">Вопросы к вам</font></b>:<br>'
                     + '<br>'.join(html.escape(ask) for ask in plan['asks']))
    if goal.get('asking'):
        asked = time.strftime('%d.%m %H:%M', time.localtime(goal.get('asking_at') or 0))
        text += (f'<br><br><b><font color="#ffd700">Ждёт ответа</font></b> ({asked}):<br>'
                 + html.escape(goal['asking']).replace('\n', '<br>'))
    if goal.get('alert'):
        moment = time.strftime('%d.%m %H:%M', time.localtime(goal.get('alert_at') or 0))
        text += (f'<br><br><b><font color="#ff8700">Событие</font></b> ({moment}):<br>'
                 + html.escape(goal['alert']).replace('\n', '<br>'))
    if goal.get('last'):
        last = time.strftime('%d.%m %H:%M', time.localtime(goal.get('last_at') or 0))
        text += f'<br><br><b>Последний круг</b> ({last}):<br>' + html.escape(goal['last']).replace('\n', '<br>')
    # Следующий круг и под ним частота — последний ScheduleWakeup сессии (вызов старше
    # постановки цели — не её); частота — его задержка, круги сами выбирают её каждый раз.
    fresh = wakeup.get('stop') is False and float(wakeup.get('at') or 0) > float(goal.get('at') or 0)
    if goal.get('held_at') and not goal.get('done_at'):
        held = time.strftime('%d.%m %H:%M', time.localtime(goal['held_at']))
        upcoming, fresh = f'<b>Пауза</b> с {held} — поднять: <code>g +</code>', False
    elif goal.get('done_at'):
        done = time.strftime('%d.%m %H:%M', time.localtime(goal['done_at']))
        upcoming, fresh = f'<b><font color="#00af5f">Цель достигнута</font></b> ({done}) — снять: <code>g -</code>', False
    elif fresh:
        left = float(wakeup['at']) - time.time()
        upcoming = (f'<b>Следующий круг через</b>: {_claude_session_switch_span(left)}' if left > 0
                    else f'<b>Следующий круг опаздывает на</b>: {_claude_session_switch_span(-left)} '
                         '— сессия занята или круги не идут')
    elif wakeup.get('stop'):
        upcoming = '<b>Круги остановлены</b> — поднять: <code>l +</code> / <code>g +</code>'
    else:
        upcoming = '<b>Следующий круг через</b>: –'
    every = float(wakeup.get('delay') or 0) if fresh else 0
    text += (f'<br><br>{upcoming}<br>'
             f'<b>Частота круга</b>: {_claude_session_switch_span(every) if every else "–"}')
    tips.append({'shown': name, 'full': text + '</html>', 'from': start, 'to': start + 4})


def _claude_session_switch_span(seconds: float) -> str:
    # Промежуток словами: «1 д 2 ч 5 мин 30 с»; старшие нулевые части опускаются. Таблица
    # собирается раз в ~2 с — подсказка тикает с тем же шагом.
    rest, parts = int(seconds), []
    for size, unit in ((86400, 'д'), (3600, 'ч'), (60, 'мин'), (1, 'с')):
        value, rest = divmod(rest, size)
        if value or parts or unit == 'с':
            parts.append(f'{value} {unit}')
    return ' '.join(parts)


def _claude_session_switch_titles_write(titles: list) -> None:
    # Таблица собирается раз в ~2 с — файл переписывается, только если подсказки поменялись.
    # Сбой записи таблицу не роняет: подсказка — удобство.
    path = os.path.expanduser(CLAUDE_SESSION_SWITCH_TITLES)
    text = json.dumps(titles, ensure_ascii=False)
    try:
        with open(path, encoding='utf-8') as handle:
            if handle.read() == text:
                return
    except OSError:
        pass
    try:
        tmp = f'{path}.{os.getpid()}.tmp'
        with open(tmp, 'w', encoding='utf-8') as handle:
            handle.write(text)
        os.replace(tmp, path)
    except OSError:
        pass


def _claude_session_switch_short(text: str, limit: int) -> str:
    text = ' '.join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1] + '…'


def _claude_session_switch_spent(tokens_in: int, tokens_out: int) -> str:
    # «вход/выход»: вход голубым, выход оранжевым; ширины постоянные — колонка не плывёт.
    return (f"\x1b[38;5;117m{_claude_session_switch_tokens(tokens_in):>6}\x1b[90m/"
            f"\x1b[38;5;215m{_claude_session_switch_tokens(tokens_out):<5}\x1b[0m")


def _claude_session_switch_agents(agents: list) -> str:
    # Субагенты DSH этой сессии — значками их моторов, теми же, что в строке «DSH 4/4: …»:
    # подписи там, здесь только «чьи». Последняя колонка — ширина своя. Нет — прочерк.
    if not agents:
        return '\x1b[90m–\x1b[0m'
    # Между цифрой мотора и «?» — пробел: вплотную две плашки сливаются в одну.
    working = [agent for agent in agents if not agent.get('queued')]
    badges = [dsh_motor_badge(agent['motor']) + (' ' + dsh_motor_badge_ask() if agent.get('question') else '')
              for agent in sorted(working, key=lambda agent: str(agent['motor']))]
    # Задачи в очереди моторов — «+N» цветом мотора 4 (215), как «DSH 4/4 +N» в строке выше.
    queued = len(agents) - len(working)
    if queued:
        badges.append(f'\x1b[38;5;215m+{queued}\x1b[0m')
    return ' '.join(badges)


def _claude_session_switch_pct(pct) -> str:
    # Доля 5-часового окна подписки — жёлтым; калибровки нет — серый прочерк.
    if pct is None:
        return '\x1b[90m   –\x1b[0m'
    text = f'{pct:.0f}%' if pct >= 1 else ('<1%' if pct > 0 else '0%')
    return f'\x1b[38;5;220m{text:>4}\x1b[0m'


def _claude_session_switch_tokens(value: int) -> str:
    if value >= 1_000_000:
        return f'{value / 1_000_000:.1f}M'
    return f'{value / 1000:.0f}k' if value >= 1000 else str(value)


def _claude_session_switch_log(line: str) -> None:
    try:
        with open(os.path.expanduser(CLAUDE_SESSION_SWITCH_LOG), 'a', encoding='utf-8') as handle:
            handle.write(f"{time.strftime('%F %T')} {line}\n")
    except OSError:
        pass


class _ClaudeSessionSwitchHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        if url.path.startswith('/switch/'):
            target = url.path[len('/switch/'):].strip('/')
            pid = (urllib.parse.parse_qs(url.query).get('pid') or ['0'])[0]
            client = self.headers.get('X-Tmux-Client', '')
            error = claude_session_switch_to(target, int(pid) if pid.isdigit() else 0,
                                             client if client.startswith('/dev/') else '')
        elif url.path.startswith('/close/'):
            target = 'close ' + url.path[len('/close/'):].strip('/')
            hidden = 'hidden=1' in url.query
            answer = claude_session_close_click(target[6:], hidden)
            error = '' if answer in ('armed', 'closed') else answer
            target += f' {answer}' if not error else ''
        elif url.path == '/backend':
            # Переключатель бэкенда справа от «+»: `pid` — процесс `claude` нажатого окна.
            query = urllib.parse.parse_qs(url.query)
            pid, backend = (query.get('pid') or ['0'])[0], (query.get('to') or [''])[0]
            target = f'backend {pid} {backend}'
            error = (claude_session_backend_request(int(pid), backend) if pid.isdigit()
                     else f'нет pid процесса claude: «{pid}»')
        elif url.path == '/new':
            query = urllib.parse.parse_qs(url.query)
            cwd, tmux_session = (query.get('cwd') or [''])[0], (query.get('tmux') or [''])[0]
            # Окно в фоновую сессию: строку рисует фоновый процесс вне tmux, `tmux=` ему не
            # узнать — сессию tmux находим по окну, которое на неё смотрит.
            tmux_session = tmux_session or _claude_session_switch_tmux_of((query.get('sid') or [''])[0])
            target = f'new {cwd}' + (f' tmux={tmux_session}' if tmux_session else '')
            error = claude_session_switch_new(cwd, tmux_session)
        else:
            self.send_response(404)
            self.end_headers()
            return
        _claude_session_switch_log(f"{target} {self.headers.get('User-Agent', '-')[:60]} "
                                   f"→ {error or 'готово'}")
        if not error:
            self.send_response(204)
            self.end_headers()
            return
        body = f'<meta charset="utf-8"><p>{html.escape(error)}</p>'.encode()
        self.send_response(409)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == '__main__':
    parser = ToolArgumentParser(description='переключение сессий Claude Code через tmux')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('serve').add_argument('--port', type=int, default=CLAUDE_SESSION_SWITCH_PORT)
    table = sub.add_parser('table')
    table.add_argument('--rows', type=int, default=CLAUDE_SESSION_SWITCH_ROWS)
    sub.add_parser('to').add_argument('session')
    args = parser.parse_args()
    if args.command == 'serve':
        claude_session_switch_serve(args.port)
    elif args.command == 'table':
        print(claude_session_switch_table(args.rows))
    else:
        reason = claude_session_switch_to(args.session)
        print(reason or 'переключено')
        sys.exit(1 if reason else 0)
