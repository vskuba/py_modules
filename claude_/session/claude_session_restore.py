"""Сессии Claude Code после перезагрузки или закрытия IDE: снимок вкладок и возврат их.

Перезагрузка машины убивает все сессии разом, и поднимать их приходилось руками —
`claude --resume` по одной; закрытие IDE их не убивает (живут в tmux), но вкладки
пропадают, и выводить приходилось кликом по одной. Теперь:

* **Снимок** — сборка таблицы сессий (раз в ~2 с, `claude_session_switch_table`) отмечает
  сессии, открытые **во вкладках** (`visible`): id беседы, папка, название, когда видели
  последний раз (`claude_session_restore_snapshot`). Скрытые копии не отмечаются — их во
  вкладки не возвращают.
* **Подъём** — claude-shell при старте спрашивает: других живых сессий нет? Значит, это
  первый запуск после обрыва — поднимаются все сессии снимка (`claude_session_restore_run`):
  каждая — своей сессией tmux с `claude-shell --resume <id>` в своей папке; есть IDE с
  проектом этой папки — выходит её вкладкой, нет — видна в таблице «скрытой», клик выводит.
* **Вкладки** — каждый старт claude-shell: сессии, что были во вкладках на момент обрыва
  или закрытия IDE, живы, но без вкладки, — открываются вкладками там, где открыт их
  проект (`claude_session_restore_attach`). Закрыл и открыл IDE — вкладки вернулись;
  две IDE — каждая забирает свои, когда в ней открыли терминал.

«Были во вкладках на момент обрыва» — отметки не раньше чем за
`CLAUDE_SESSION_RESTORE_WINDOW` до самой свежей отметки среди сессий, которых **сейчас во
вкладках нет** (иначе новая вкладка, открытая после старта IDE, сдвинула бы окно, и старый
набор выпал бы). При обрыве все гаснут разом и попадают в окно; закрытая руками (✖)
выпадает сама: остальные отмечаются дальше, её отметка стареет.

```bash
PYTHONPATH=. python -m claude_.session.claude_session_restore list   # что подняли бы
PYTHONPATH=. python -m claude_.session.claude_session_restore run    # поднять (если первый запуск)
PYTHONPATH=. python -m claude_.session.claude_session_restore attach # вернуть вкладки живым
```
"""
import fcntl
import json
import os
import shlex
import sys
import time

from claude_.session.claude_session_goal import claude_session_goal_get
from claude_.session.claude_session_live import claude_session_live_list
from claude_.session.claude_session_name import claude_session_name_get
from jetbrains_.jetbrains_tab import jetbrains_tab_attach
from tmux_.tmux_ import tmux_clients, tmux_session_new

# Снимок открытых сессий: {sessionId: {cwd, title, project, seen}}.
CLAUDE_SESSION_RESTORE_FILE = '~/.cache/claude-session-snapshot.json'
# Сессия «была открыта на момент обрыва», если её видели не раньше чем за столько секунд
# до самой свежей отметки снимка (сборка таблицы — раз в 2 с, под нагрузкой реже).
CLAUDE_SESSION_RESTORE_WINDOW = 120
# Старее — из снимка долой: столько не открытая сессия уже не «на момент обрыва».
CLAUDE_SESSION_RESTORE_KEEP = 7 * 86400
# Подъём раз на обрыв: второй терминал, открытый следом, не поднимает те же сессии снова.
CLAUDE_SESSION_RESTORE_STAMP = '~/.cache/claude-session-restore.stamp'
CLAUDE_SESSION_RESTORE_COOLDOWN = 300


def claude_session_restore_snapshot(rows: list) -> None:
    """Отметить открытые во вкладках сессии в снимке. Зовётся сборкой таблицы со списком живых.

    Только видимые (`visible`) сессии человека — в tmux или во вкладке IDE. Скрытые копии,
    фоновые (`bg`) и вложенные запуски не в счёт: во вкладки их не возвращают.
    """
    now = time.time()
    with _claude_session_restore_locked() as snapshot:
        for row in rows:
            if (row.get('kind') == 'bg' or not row.get('visible') or not (row.get('pane') or row.get('host'))
                    or not row.get('sessionId')):
                continue
            # IDE, где была сессия (`host`: PyCharm, PhpStorm…) — для журнала и для человека:
            # вкладку выбирает папка проекта (`strict_only`), а не имя IDE.
            snapshot[row['sessionId']] = {'cwd': row.get('cwd') or '', 'title': row.get('title') or '',
                                          'project': os.path.basename((row.get('cwd') or '').rstrip('/')),
                                          'host': row.get('host') or '', 'seen': now}
        for key in [key for key, item in snapshot.items() if now - item.get('seen', 0) > CLAUDE_SESSION_RESTORE_KEEP]:
            del snapshot[key]


def claude_session_restore_pending(rows: list = None) -> list:
    """Сессии, открытые на момент обрыва и сейчас не живые: `[{sessionId, cwd, title, project}]`."""
    rows = claude_session_live_list() if rows is None else rows
    alive = {row['sessionId'] for row in rows}
    pending = [item for item in _claude_session_restore_last_open(rows)
               if item['sessionId'] not in alive and item.get('cwd') and os.path.isdir(item['cwd'])]
    return sorted(pending, key=lambda item: (item['project'], item['title']))


def claude_session_restore_run(force: bool = False) -> list:
    """Первый запуск после обрыва — поднять сессии снимка. Не первый — ничего.

    Первый — когда живых сессий человека нет, кроме зовущей (claude-shell зовёт до старта
    своего `claude`, так что обычно их ноль). Подъём — раз на обрыв (`…restore.stamp`).

    Args:
        force: поднять, даже если живые есть и отметка свежая (руками, `run --force`).

    Returns:
        Поднятые: `[{sessionId, title, project, tmux, tab}]`; `tab` — проект IDE, где открыта
        вкладка, пусто — сессия «скрыта» (клик в таблице выводит её).
    """
    rows = claude_session_live_list()
    human = [row for row in rows if row.get('kind') != 'bg' and (row.get('pane') or row.get('host'))]
    if not force and (len(human) > 1 or _claude_session_restore_recent()):
        claude_session_restore_attach()
        return []
    pending = claude_session_restore_pending(rows)
    if not pending:
        return []
    _claude_session_restore_stamp()
    restored = []
    for number, item in enumerate(pending, 1):
        session = f"cc-restore-{number}"
        # PATH человека — через интерактивный bash: из службы и фона голого claude-shell нет.
        # ⚠ Флаги самого claude — после `--`: claude-shell разбирает свои и `--resume` не знает.
        # Цель сессии (`g …`) переживает перезагрузку в файле, а её круги (`/loop`) — нет:
        # первым сообщением поднятой сессии уходит `g +` — хук цели поднимает круги заново.
        # Цель на паузе человека (`g =`) не будится: её поднимают только руками.
        stored = claude_session_goal_get(item['sessionId'])
        resume = " 'g +'" if stored and not stored.get('held_at') else ''
        command = ['bash', '-ic', f"exec claude-shell -- --resume {shlex.quote(item['sessionId'])}{resume}"]
        if not tmux_session_new(session, item['cwd'], command):
            continue
        # Вкладка — только в IDE, где открыт проект этой папки: в чужой IDE она лишняя.
        tab = jetbrains_tab_attach(item['cwd'], session, strict_only=True)
        restored.append({'sessionId': item['sessionId'], 'project': item['project'],
                         'title': claude_session_name_get(item['sessionId']) or item['title'],
                         'host': item.get('host') or '', 'cwd': item['cwd'], 'tmux': session, 'tab': tab})
    return restored


def claude_session_restore_attach() -> list:
    """Вернуть вкладки сессиям, что были во вкладках на момент обрыва или закрытия IDE.

    Зовётся при каждом старте claude-shell (кроме первого после перезагрузки — там подъём):
    живая сессия из набора снимка, которую не показывает ни один терминал, открывается
    вкладкой в IDE, где открыт её проект (`strict_only`). Вкладка — на сессию tmux целиком:
    в одной сессии tmux бывает несколько окон-сессий, вкладка покажет их все.

    Returns:
        Открытые: `[{tmux, project, tab}]`; IDE с проектом ещё нет — сессия ждёт следующего старта.
    """
    rows = claude_session_live_list()
    wanted = {item['sessionId'] for item in _claude_session_restore_last_open(rows)}
    shown = {row['session'] for row in tmux_clients()}
    opened, seen = [], set()
    for row in rows:
        tmux_session = (row.get('pane') or '').split(':', 1)[0]
        if (row['sessionId'] not in wanted or not row.get('hidden') or not tmux_session
                or tmux_session in shown or tmux_session in seen):
            continue
        seen.add(tmux_session)
        tab = jetbrains_tab_attach(row.get('cwd') or '', tmux_session, strict_only=True)
        if tab:
            opened.append({'tmux': tmux_session, 'project': os.path.basename((row.get('cwd') or '').rstrip('/')),
                           'tab': tab})
    return opened


def _claude_session_restore_read() -> dict:
    try:
        with open(os.path.expanduser(CLAUDE_SESSION_RESTORE_FILE), encoding='utf-8') as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


class _claude_session_restore_locked:
    # Снимок под замком: сборку таблицы зовут несколько окон разом — без замка одно
    # затирало бы отметки другого.
    def __enter__(self):
        path = os.path.expanduser(CLAUDE_SESSION_RESTORE_FILE)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._lock = open(f'{path}.lock', 'w')
        fcntl.flock(self._lock, fcntl.LOCK_EX)
        self._path = path
        self._data = _claude_session_restore_read()
        return self._data

    def __exit__(self, *exc):
        try:
            if exc[0] is None:
                tmp = f'{self._path}.{os.getpid()}.tmp'
                with open(tmp, 'w', encoding='utf-8') as handle:
                    json.dump(self._data, handle, ensure_ascii=False)
                os.replace(tmp, self._path)
        finally:
            self._lock.close()
        return False


def _claude_session_restore_last_open(rows: list) -> list:
    # Набор «во вкладках на момент обрыва»: окно от самой свежей отметки среди тех, кого
    # сейчас во вкладках нет — новая вкладка после старта IDE окно не сдвигает.
    snapshot = _claude_session_restore_read()
    visible = {row['sessionId'] for row in rows if row.get('visible')}
    away = [item.get('seen', 0) for key, item in snapshot.items() if key not in visible]
    if not away:
        return []
    newest = max(away)
    return [{'sessionId': key, **item} for key, item in snapshot.items()
            if key not in visible and item.get('seen', 0) >= newest - CLAUDE_SESSION_RESTORE_WINDOW]


def _claude_session_restore_recent() -> bool:
    try:
        return time.time() - os.path.getmtime(os.path.expanduser(CLAUDE_SESSION_RESTORE_STAMP)) < CLAUDE_SESSION_RESTORE_COOLDOWN
    except OSError:
        return False


def _claude_session_restore_stamp() -> None:
    path = os.path.expanduser(CLAUDE_SESSION_RESTORE_STAMP)
    with open(path, 'w', encoding='utf-8') as handle:
        handle.write(str(time.time()))


if __name__ == '__main__':
    command = sys.argv[1] if len(sys.argv) > 1 else 'list'
    if command == 'list':
        for item in claude_session_restore_pending():
            print(f"{item['sessionId']}  {item['project']}: {item['title']}")
    elif command == 'attach':
        for item in claude_session_restore_attach():
            print(f"{item['tmux']}  {item['project']}  → {item['tab']}")
    elif command == 'run':
        for item in claude_session_restore_run(force='--force' in sys.argv):
            print(f"{item['tmux']}  {item['project']}: {item['title']}  → {item['tab'] or 'скрыта'}")
    else:
        print(__doc__)
        sys.exit(2)
