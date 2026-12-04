"""
Застава «ответ субагента не уходит в никуда»: ход не закрывается, пока ответов ждать некому.

Хук Claude Code на `Stop`. Оркестратора будят только его фоновые процессы; субагент,
заканчивающий работу без такого процесса, заканчивает её в пустоту — так и было: задача
ушла без `--wait`, ход закрыт, ответ лежал во «входящих», пока человек не спросил.

Застава смотрит метки `dsh_wait` этой сессии (каждый промпт субагенту их ставит, с 03.12 —
и `dsh-board add`) и цели на доске без метки, заведённые на карточках этой сессии
(`dsh_wait_goal_marks`: ответ идёт или лёг непрочитанным), — и то, кто их ждёт: общий `wait`
ждёт все метки и цели, покарточный (`wait <карточка>`) — только свои, а ждущие ответ CLI
(`fanout`, `new`/`ask --wait`, `collect`, `verify`) — карточки с заметкой под своим pid.
Останется метка без живого ждуна — ход не отпускается, модель получает готовую команду.
Все метки под ждунами или меток нет — ход свободен. Поломка самой заставы ход отпускает
(`claude_hook_stop_run`): застава держит только то, в чём уверена.

    echo '{"session_id":"s"}' | python3 claude_/hook/claude_hook_dsh_wait.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from claude_.hook.claude_hook import claude_hook_stop_run  # noqa: E402
from dsh_.dsh_wait import dsh_wait_dir, dsh_wait_waiter_gaps  # noqa: E402

CLAUDE_HOOK_DSH_WAIT_TEXT = (
    'У этой сессии субагенты DSH ещё работают, и их ответа никто не ждёт: {count} шт. ({names}). '
    'Закончишь ход так — их ответ уйдёт в никуда. Запусти ждуна ФОНОМ (run_in_background: true) '
    'и только потом заканчивай ход — он разбудит тебя, когда ответы придут:\n'
    '  cd /tmp && dsh-board wait --out-dir {out}')


def claude_hook_dsh_wait_check(data: dict) -> str:
    """Замечание заставы для ввода хука `Stop`; пусто — ход отпущен."""
    owner = data.get('session_id') or ''
    if not owner:
        return ''
    # ⚠⚠ Живой ждущий процесс — тоже ждун (03-04.12): `fanout`, `new`/`ask --wait`, `collect`,
    # `verify` на время ожидания пишут заметку со своим pid, и их ответ не уйдёт в никуда —
    # заберёт сам процесс; фоном (задача харнесса) они будят оркестратора на выходе, как
    # `wait`. Прежнее правило («ждун — только `dsh-board wait`») ввело оркестратора в круг:
    # при живом фоновом `fanout` застава кричала «никто не ждёт» и совала второго ждуна на
    # те же карточки. Отвязанный (`&`, setsid) ждущий процесс — тот же случай: ответ он
    # соберёт, а вот не разбудит — запускать ждущее надо фоновой задачей, а не `&`.
    # ⚠ И не любой ждун `wait` всё покрывает: `wait <карточка>` будит только по своим
    # карточкам, остальные метки — пробел; держать ход надо по ним (`dsh_wait_waiter_gaps`).
    gaps = dsh_wait_waiter_gaps(owner)
    if not gaps:
        return ''
    out = dsh_wait_dir(owner)       # то же имя каталога, что перечитывает хук `SessionStart`
    names = ', '.join(key.replace('continuous-', '')[:8] for key in gaps[:5])
    return CLAUDE_HOOK_DSH_WAIT_TEXT.format(count=len(gaps), names=names, out=out)


if __name__ == '__main__':
    sys.exit(claude_hook_stop_run(claude_hook_dsh_wait_check))
