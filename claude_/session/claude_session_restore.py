"""Сессии Claude Code после перезагрузки: снимок открытых и подъём их при первом запуске.

Перезагрузка машины (или закрытие всех IDE) убивает все сессии разом, и поднимать их
приходилось руками — `claude --resume` по одной. Теперь:

* **Снимок** — сборка таблицы сессий (раз в ~2 с, `claude_session_switch_table`) отмечает
  каждую открытую сессию: id беседы, папка, название, когда видели последний раз
  (`claude_session_restore_snapshot`).
* **Подъём** — claude-shell при старте спрашивает: других живых сессий нет? Значит, это
  первый запуск после обрыва — поднимаются все сессии снимка (`claude_session_restore_run`):
  каждая — своей сессией tmux с `claude-shell --resume <id>` в своей папке; есть IDE с
  проектом этой папки — выходит её вкладкой, нет — видна в таблице «скрытой», клик выводит.
* **Довыкладка** — не первый запуск (новый терминал в любой IDE): поднятые, но ещё без
  вкладки сессии открываются вкладками там, где теперь открыт их проект
  (`claude_session_restore_attach`). Две IDE: открыл вторую и в ней терминал — её сессии
  переезжают в неё сами.

Что поднимать — сессии, которые видели не раньше чем за `CLAUDE_SESSION_RESTORE_WINDOW`
до самой свежей отметки снимка. При обрыве все гаснут разом и попадают в окно; закрытая
руками (✖) выпадает сама: остальные отмечаются дальше, её отметка стареет.

```bash
PYTHONPATH=. python -m claude_.session.claude_session_restore list   # что подняли бы
PYTHONPATH=. python -m claude_.session.claude_session_restore run    # поднять (если первый запуск)
PYTHONPATH=. python -m claude_.session.claude_session_restore attach # открыть вкладки поднятым
```
"""
import fcntl
import json
import os
import shlex
import sys
import time

from claude_.session.claude_session_live import claude_session_live_list
from claude_.session.claude_session_name import claude_session_name_get
from jetbrains_.jetbrains_tab import jetbrains_tab_attach
from tmux_.tmux_ import tmux_clients, tmux_session_new, tmux_sessions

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
# Поднятые подъёмом: {сессия tmux: {sessionId, cwd, host, title}} — для довыкладки вкладок.
CLAUDE_SESSION_RESTORE_RESTORED = '~/.cache/claude-session-restored.json'


def claude_session_restore_snapshot(rows: list) -> None:
    """Отметить открытые сессии в снимке. Зовётся сборкой таблицы с её списком живых.

    Только сессии человека: в tmux или во вкладке IDE (`pane`/`host`). Фоновые (`bg`) и
    вложенные запуски не в счёт — их не открывали руками, поднимать их нечего.
    """
    now = time.time()
    with _claude_session_restore_locked() as snapshot:
        for row in rows:
            if row.get('kind') == 'bg' or not (row.get('pane') or row.get('host')) or not row.get('sessionId'):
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
    snapshot = _claude_session_restore_read()
    if not snapshot:
        return []
    newest = max(item.get('seen', 0) for item in snapshot.values())
    alive = {row['sessionId'] for row in (claude_session_live_list() if rows is None else rows)}
    pending = [{'sessionId': key, **item} for key, item in snapshot.items()
               if item.get('seen', 0) >= newest - CLAUDE_SESSION_RESTORE_WINDOW and key not in alive
               and item.get('cwd') and os.path.isdir(item['cwd'])]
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
        command = ['bash', '-ic', f"exec claude-shell -- --resume {shlex.quote(item['sessionId'])}"]
        if not tmux_session_new(session, item['cwd'], command):
            continue
        # Вкладка — только в IDE, где открыт проект этой папки: в чужой IDE она лишняя.
        tab = jetbrains_tab_attach(item['cwd'], session, strict_only=True)
        restored.append({'sessionId': item['sessionId'], 'project': item['project'],
                         'title': claude_session_name_get(item['sessionId']) or item['title'],
                         'host': item.get('host') or '', 'cwd': item['cwd'], 'tmux': session, 'tab': tab})
    _claude_session_restore_restored_write({row['tmux']: row for row in restored})
    return restored


def claude_session_restore_attach() -> list:
    """Поднятые после обрыва, но ещё без вкладки — открыть вкладками, где их проект теперь открыт.

    Зовётся при каждом старте claude-shell, кроме первого: открыл вторую IDE и терминал в
    ней — сессии её проектов выходят её вкладками сами. Без вкладки — сессия tmux, которую
    не показывает ни один терминал; ушедшие и показанные из реестра долой.

    Returns:
        Открытые: `[{tmux, project, tab}]`.
    """
    registry = _claude_session_restore_restored_read()
    if not registry:
        return []
    names = set(tmux_sessions())
    shown = {row['session'] for row in tmux_clients()}
    opened = []
    for name, item in list(registry.items()):
        if name not in names or name in shown:
            del registry[name]
            continue
        tab = jetbrains_tab_attach(item.get('cwd') or '', name, strict_only=True)
        if tab:
            opened.append({'tmux': name, 'project': item.get('project') or '', 'tab': tab})
            del registry[name]
    _claude_session_restore_restored_write(registry)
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


def _claude_session_restore_restored_read() -> dict:
    try:
        with open(os.path.expanduser(CLAUDE_SESSION_RESTORE_RESTORED), encoding='utf-8') as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _claude_session_restore_restored_write(registry: dict) -> None:
    # Реестр поднятых целиком: подъём пишет свой список, довыкладка — оставшихся без вкладки.
    path = os.path.expanduser(CLAUDE_SESSION_RESTORE_RESTORED)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as handle:
        json.dump(registry, handle, ensure_ascii=False)
    os.replace(tmp, path)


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
