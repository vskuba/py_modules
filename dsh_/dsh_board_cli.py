"""Командная строка `dsh_board`: сессии, задачи субагентам, ответы, доска промптов.

Тонкий разбор аргументов над `dsh_board` и `dsh_session` — решений здесь нет. Проекты
ставят его своей командой одной строкой (claude-shell: `dsh-board`):

```bash
PYTHONPATH=. python -m dsh_.dsh_board sessions                  # живые карточки
PYTHONPATH=. python -m dsh_.dsh_board new ~/proj "логи" --ask "найди ошибки" --wait
PYTHONPATH=. python -m dsh_.dsh_board ask <session> "прогони тесты" --wait
echo "длинный промпт" | PYTHONPATH=. python -m dsh_.dsh_board ask <session> -
PYTHONPATH=. python -m dsh_.dsh_board fanout tasks.json          # N задач разом
PYTHONPATH=. python -m dsh_.dsh_board history <session> -n 5
PYTHONPATH=. python -m dsh_.dsh_board board --session <session>  # очередь промптов карточки
PYTHONPATH=. python -m dsh_.dsh_board add <session> "сверяй логи" --every 60 --motor 2
PYTHONPATH=. python -m dsh_.dsh_board motors gx10-1/Qwen3.8-Flash-Next 1   # llama — один поток
```

`--json` — ответ JSON вместо текста, ставится и до, и после подкоманды.
"""
import argparse
import json
import os
import sys
import time

from dsh_.dsh_api import DSH_API_ADDR_DEFAULT, DshApiError
from dsh_.dsh_board import DSH_BOARD_BRIEF_ASK, DSH_BOARD_CONTINUE_TEXT, DSH_BOARD_GC_DAYS, \
    dsh_board_answer_incomplete, dsh_board_gc_auto, \
    dsh_board_revive_auto, DSH_BOARD_WAIT_TIMEOUT, DshBoardDead, DshBoardError, DshBoardPending, \
    dsh_board_ask, dsh_board_archive, dsh_board_brief, dsh_board_brief_demanded, \
    dsh_board_cancel, dsh_board_inbox, \
    dsh_board_inbox_count, dsh_board_inbox_take, \
    dsh_board_resume, dsh_board_turns, dsh_board_workspace_drop, \
    dsh_board_gc, dsh_board_eta, dsh_board_stats, dsh_board_verify, \
    dsh_board_fanout, dsh_board_goal_session, dsh_board_model_of, dsh_board_motors_busy, \
    dsh_board_motors_set, dsh_board_session_new, \
    dsh_board_sessions, dsh_board_settings, dsh_board_state, dsh_board_tool, \
    dsh_board_repo_guard, dsh_board_rules, dsh_board_working, \
    dsh_board_worktree_forget, dsh_board_worktree_head, dsh_board_worktree_row, \
    dsh_board_worktree_test_ask
from dsh_.dsh_fanout_log import (dsh_fanout_log_collect, dsh_fanout_log_done, dsh_fanout_log_same,
                                 dsh_fanout_log_start)
from dsh_.dsh_wait import DSH_WAIT_OWNER_ENV, dsh_wait_answer_taken, dsh_wait_done, \
    dsh_wait_expect, dsh_wait_key, dsh_wait_run
from dsh_.dsh_mode import DSH_MODE_ALL, dsh_mode_get, dsh_mode_set
from dsh_.dsh_saving import DSH_SAVING_OWNER_ENV, dsh_saving_badge, dsh_saving_report
from dsh_.dsh_session import dsh_session_answer_last, dsh_session_asking, \
    dsh_session_dialog, dsh_session_find
from dsh_.dsh_motor_badge import dsh_motor_badge, dsh_motor_badge_ask
from dsh_.dsh_working_log import dsh_working_log_link, dsh_working_log_write
from dsh_.dsh_worktree import dsh_worktree_diff, dsh_worktree_dirt, dsh_worktree_drop, dsh_worktree_land, \
    dsh_worktree_new, dsh_worktree_snapshot, DshWorktreeError

# Код выхода «круг оборван и не поднят»: не ошибка (1) и не «ещё работает» (0) —
# карточке нужен человек с `dsh-board revive`.
DSH_BOARD_EXIT_DEAD = 4

# Код выхода «ответ без SUMMARY»: круг кончился нормально — ни обрыва, ни ошибки, — но
# реплика половина мысли, а задача формата требовала. Карточку допрашивает оркестратор по
# подсказке (`ask … "continue the task to completion"`); 0 — ответ годен, 4 — круг мёртв.
DSH_BOARD_EXIT_INCOMPLETE = 5
# Строка «DSH N/M: …» статусной строки — общий бюджет клеток на подписи задач: Claude Code
# обрезает строку по ширине экрана, и при шести моторах по 28 знаков шестой уходил за край.
# Подпись получает бюджет поровну, но не длиннее 28 и не короче 10 знаков.
DSH_BOARD_LINE_LABELS = 78
DSH_BOARD_LINE_LABEL_MAX = 28
DSH_BOARD_LINE_LABEL_MIN = 10


def dsh_board_cli_main(argv: list = None, prog: str = 'dsh-board') -> int:
    """Разобрать аргументы и исполнить команду; код выхода для `sys.exit`."""
    parser = _parser(prog)
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 2
    try:
        return _run(args)
    except DshBoardDead as dead:
        # Круг оборван и revive его не поднял: не «ещё работает» — ответа не будет,
        # карточку поднимает человек. Код отдельный, чтобы оркестратор не спутал с паузой.
        print(f'{prog}: 💀 {dead}' + _worktree_note(dead.session))
        return DSH_BOARD_EXIT_DEAD
    except DshBoardPending as pending:
        # Срок нашего ожидания вышел, субагент работает: не ошибка (код 0, не stderr).
        print(f'{prog}: ⏳ {pending}')
        return 0
    except (DshBoardError, DshApiError, DshWorktreeError, ValueError, OSError) as error:
        # `DshWorktreeError` — отказ git (`land`, `drop-worktree`): человек обязан увидеть
        # причину, а не трейсбек.
        print(f'{prog}: {error}', file=sys.stderr)
        return 1


# ── детали реализации ──

def _run(args) -> int:
    base = args.base
    command = args.command

    if command == 'sessions':
        return _print(args, dsh_board_sessions(args.all, base=base), _sessions_text)

    if command == 'new':
        cwd = args.cwd
        tree = {}
        if args.worktree:
            tree = dsh_worktree_new(args.cwd, args.title)
            cwd = tree['path']
            print(f"копия репозитория: {tree['path']} (ветка {tree['branch']})", file=sys.stderr)
        # Карточка копии — в общий технический workspace; путь копии — в метаданных и в шапке.
        session = dsh_board_session_new(cwd, args.title, args.full_access, base=base,
                                        worktree=tree or None)
        if args.ask is None:
            return _print(args, {'session': session}, lambda v: v['session'])
        asked = (dsh_board_worktree_head(tree) if tree else '') + _asked(args, args.ask) \
            + (dsh_board_worktree_test_ask(tree) if tree else '') + dsh_board_rules(bool(tree))
        # Круг без копии — ещё и под механическим надзором: снимок репо до клада, сравнение
        # после ответа (ретроспектива 12.05: по отладочной задаче коммит лег в выкладку человека).
        guard = {} if tree else dsh_worktree_snapshot(args.cwd)
        answer = dsh_board_ask(session, asked, args.wait, args.timeout, args.image,
                               base=base)
        touched = dsh_board_repo_guard(guard) if answer else ''
        return _answer_exit(args, session, answer, asked,
                            lambda v: f"{v['session']}\n{_answer_text(v)}".rstrip()
                            + (f'\n{touched}' if touched else '')
                            + f"\n{_card_note(v['session'])}")

    if command == 'ask':
        # Постоянные правила — и в допрос карточки: круг без них мог бы залезть в чужое.
        asked = _asked(args, args.text) \
            + dsh_board_rules(bool(dsh_board_worktree_row(args.session).get('path')))
        answer = dsh_board_ask(args.session, asked, args.wait, args.timeout, args.image,
                               base=base)
        # Без `wait` ответа нет, и строка обязана сказать, где задача: она легла в бокс
        # доски, и доска сама поднимет на неё карточку — даже если та сейчас простой.
        return _answer_exit(args, args.session, answer, asked,
                            lambda v: (_answer_text(v)
                                       or 'принято: задача в боксе доски — доска поднимет карточку '
                                          'на круг, ответ заберёт dsh-board wait')
                            + f"\n{_card_note(v['session'])}")

    if command == 'fanout':
        raw = sys.stdin.read() if args.file == '-' else open(args.file, encoding='utf-8').read()
        tasks = json.loads(raw)
        if not isinstance(tasks, list):
            raise ValueError('fanout ждёт JSON-список задач')
        if not args.out_dir:
            rows = dsh_board_fanout(tasks, args.timeout, base=base)
            return _incomplete_exit(rows, _print(args, rows, _fanout_text))
        tasks = [{**task, 'text': task['text'] + DSH_BOARD_BRIEF_ASK} for task in tasks]
        # Та же раздача уже шла в этот каталог (перезапуск оркестратора убил прошлый fanout,
        # а не карточки) — подключиться и дождаться их, а не заводить копии.
        if not args.fresh and dsh_fanout_log_same(args.out_dir, tasks):
            print(f'та же раздача уже идёт в {args.out_dir} — жду её карточки, новых не завожу '
                  f'(--fresh — раздать заново)', file=sys.stderr)
            rows = dsh_fanout_log_collect(args.out_dir, args.timeout, base=base)
            return _incomplete_exit(rows, _print(args, rows, _collect_text))
        # Журнал раздачи на диске — карточка сразу, ответ сразу: оборванный fanout
        # дособирается `collect`, а не теряет готовое.
        rows = dsh_board_fanout(
            tasks, args.timeout,
            on_start=lambda i, row: dsh_fanout_log_start(args.out_dir, i, row, tasks[i].get('title') or '',
                                                         tasks[i]['text']),
            on_done=lambda i, row: dsh_fanout_log_done(args.out_dir, i, row), base=base)
        for index, row in enumerate(rows):
            row.update(out=os.path.join(args.out_dir, f'{index + 1}.md'), brief=dsh_board_brief(row['answer']))
            row.pop('answer')
        return _incomplete_exit(rows, _print(args, rows, _fanout_text))

    if command == 'wait':
        owner = args.session or os.environ.get(DSH_WAIT_OWNER_ENV) or ''
        if not owner:
            raise ValueError('чью сессию ждать: --session или CLAUDE_CODE_SESSION_ID')
        # Карточки названы — ждун свой (ряд по набору карточек) и выходит на первой же
        # ответившей: иначе партия будит оркестратора только на самой медленной карточке.
        cards = sorted({dsh_wait_key(card) for card in args.card})
        rows = dsh_wait_run(owner, args.out_dir, args.timeout, sessions=cards or None,
                            first=bool(cards) and not args.all,
                            slot='-'.join(cards), base=base)
        code = _print(args, rows, lambda v: '\n\n'.join(_wait_line(r) for r in v)
                      or 'ждать было нечего')
        # Мёртвый круг серьёзнее полумысли: ответа по нему не будет вовсе, он и решает код.
        if any(r.get('dead') for r in rows):
            return DSH_BOARD_EXIT_DEAD
        return DSH_BOARD_EXIT_INCOMPLETE if any(r.get('incomplete') for r in rows) else code

    if command == 'collect':
        rows = dsh_fanout_log_collect(args.out_dir, args.timeout, base=base)
        return _incomplete_exit(rows, _print(args, rows, _collect_text))

    if command == 'working':
        status = dsh_board_motors_busy(base=base)
        if args.eta:
            for row in status['working']:
                try:
                    row.update(dsh_board_eta(row['session'], base=base))
                except Exception:                   # noqa: BLE001 — карточка исчезла между запросами,
                    pass                            # а без `--eta` строка всё равно вышла бы
        if args.line:
            status['saving'] = dsh_saving_badge(args.session, base=base)
            # Кто из работающих ждёт ответа человека — «?» за цифрой мотора.
            try:
                status['asking'] = dsh_session_asking([row['session'] for row in status['working']], base=base)
            except DshApiError:
                status['asking'] = {}
            if args.links:
                status['links'] = dsh_working_log_write(status['working'], args.links, base=base)
            return _print(args, status, _working_line)
        return _print(args, status['working'], _working_text)

    if command == 'inbox' and args.count:
        return _print(args, dsh_board_inbox_count(base=base), str)

    if command == 'inbox':
        rows = dsh_board_inbox(base=base)
        if args.take:
            for row in rows:
                # Файл ждущей сессии держит прошлый круг — забор `--take` обязан его обновить;
                # `dsh_wait_answer_taken` сам решит, есть ли что обновлять, и сам дочитает ответ.
                dsh_wait_answer_taken(row['session'], turns=row['turns'], base=base)
                dsh_board_inbox_take(row['session'], row['turns'])
        return _print(args, rows, _inbox_text)

    if command in ('diff', 'land', 'drop-worktree'):
        # Карточку зовут и по имени: дальше всё — по её id (ключ метаданных копии).
        item = dsh_session_find(args.session, base=base)
        if not item:
            raise ValueError(f'карточки {args.session!r} нет ни по id, ни по имени')
        args.session = item.get('sessionId') or args.session

    if command == 'diff':
        # Копия новой worktree-карточки — в метаданных: её cwd теперь технический workspace.
        cwd = dsh_board_worktree_row(args.session).get('path') or item.get('cwd') or ''
        if not cwd:
            raise ValueError(f'у карточки {args.session} нет каталога')
        return _print(args, {'session': args.session, 'cwd': cwd,
                             'diff': dsh_worktree_diff(cwd, args.stat)}, lambda v: v['diff'])

    if command == 'land':
        if not args.force:
            _land_guard(args.session, base=base)
        cwd = dsh_board_worktree_row(args.session).get('path') or item.get('cwd') or ''
        if not cwd:
            raise ValueError(f'у карточки {args.session} нет каталога копии')
        message = args.message or f"dsh: {(item.get('projections') or {}).get('values', {}).get('title') or args.session}"
        result = dsh_worktree_land(cwd, message)
        # Работа принята: карточка и проект её копии на панели больше не нужны.
        # Архивируем через отмену — queued в очереди карточки задание не должно пережить land.
        dsh_board_archive(args.session, base=base)
        dsh_board_workspace_drop(cwd, base=base)   # у новой карточки копия — не проект, не снимется
        dsh_board_worktree_forget(args.session)
        return _print(args, result, lambda v: f"ветка {v['branch']} слита: {v['merged']}; копия и карточка убраны")

    if command == 'drop-worktree':
        cwd = dsh_board_worktree_row(args.session).get('path') or item.get('cwd') or ''
        if not cwd:
            raise ValueError(f'у карточки {args.session} нет каталога копии')
        dsh_worktree_drop(cwd, args.force)
        dsh_board_worktree_forget(args.session)
        return _print(args, {'removed': cwd}, lambda v: f"копия убрана: {v['removed']}")

    if command == 'gc' and args.auto:
        return _print(args, dsh_board_gc_auto(base=base), lambda v: 'убрано' if v else 'рано')

    if command == 'gc':
        rows = dsh_board_gc(args.days, args.dry, base=base)
        verb = 'к уборке' if args.dry else 'убрано'
        return _print(args, rows, lambda v: '\n'.join(
            f"🤖 {r['title'] or r['session']}" + (f"  [копия: {r['kept'] or 'убрана'}]" if r['worktree'] else '')
            for r in v) + f"\n{verb}: {len(v)}" if v else 'убирать нечего')

    if command == 'verify':
        result = dsh_board_verify(args.session, args.timeout, args.task, base=base)
        row = _answer_row(args, result['verifier'], result['answer'])
        return _print(args, {**row, 'checked': args.session},
                      lambda v: f"проверяющий: {v['session']}\n{_answer_text(v)}")

    if command == 'stats':
        return _print(args, dsh_board_stats(args.all, base=base), _stats_text)

    if command == 'mode':
        owner = args.session or os.environ.get(DSH_SAVING_OWNER_ENV) or ''
        if args.mode:
            path = dsh_mode_set(args.mode, session=owner, default=args.default)
            return _print(args, {'mode': args.mode, 'file': path}, lambda v: f"режим {v['mode']} → {v['file']}")
        return _print(args, {'mode': dsh_mode_get(owner)}, lambda v: v['mode'])

    if command == 'saving':
        owner = args.session or os.environ.get(DSH_SAVING_OWNER_ENV) or ''
        rows = [dsh_saving_report(owner, base=base)] if owner else []
        return _print(args, rows + [dsh_saving_report(account_of=owner, base=base)], _saving_text)

    if command == 'revive':
        rows = (dsh_board_revive_auto(all_sessions=args.all, base=base) if args.auto
                else dsh_board_resume(args.dry, all_sessions=args.all, base=base))
        return _print(args, rows, lambda v: _revive_text(v, args.dry))

    if command == 'answer':
        answer = dsh_session_answer_last(args.session, base=base)
        turns = dsh_board_turns(dsh_session_find(args.session, base=base))
        # Пока ждём ответ, он живёт файлом в каталоге ждуна; забор вне ждуна обязан обновить
        # этот файл, иначе застава `SessionStart` после сжатия зовёт прошлый круг (03.12).
        dsh_wait_answer_taken(args.session, answer, turns=turns)
        dsh_board_inbox_take(args.session, turns)
        return _print(args, {'session': args.session, 'answer': answer}, lambda v: v['answer'])

    if command == 'history':
        return _print(args, dsh_session_dialog(args.session, args.n, base=base), _history_text)

    if command == 'cancel':
        # Отмена полная: прервать идущий круг **и** снять с очереди то, что ждёт после него
        # (`session/cancel` очередь бережёт) — иначе снятая с глаз карточка потом всё равно пойдёт.
        result = dsh_board_cancel(args.session, base=base)
        # Круг снят руками — ответа по этой метке уже не ждут: иначе ждун и застава `Stop`
        # держали бы ход по карточке, которую сами же и отменили (28.11, `cff7d2ff`).
        dsh_wait_done(args.session)
        return _print(args, result, _cancel_text)

    if command == 'archive':
        # Отменить раньше архива: архив промпт из очереди карточки не снимает.
        result = dsh_board_archive(args.session, base=base)
        return _print(args, {'ok': True, **result},
                      lambda v: 'в архиве' + (' (снято с очереди)' if v['removed'] or v['stopped'] else ''))

    if command == 'board':
        state = dsh_board_state(args.session or '', base=base)
        if args.session:
            state = {**state, 'goals': [goal for goal in state.get('goals', [])
                                        if goal.get('session') == args.session]}
        return _print(args, state, _board_text)

    if command == 'add':
        facets = _facets(args)
        if 'model' not in facets:
            # Без модели промпт «неположенный» и не идёт нигде — кладём в бокс модели
            # своей карточки (у свежей — единственной включённой), как форма с черновиком.
            model = dsh_board_model_of(args.session, base=base)
            if model:
                facets['model'] = model
        text = _text(args.text)
        value = dsh_board_tool(args.session, 'continuous_add',
                               {'text': text, **facets}, base=base)
        # Цель, заведённая из сессии Claude Code, — та же отдача задачи, что `ask`:
        # без метки ждун на трёх goal'ах `--quota 1` сказал «ждать было нечего», карточки
        # работали, ответы ушли в никуда (03.12). Метка — как у `ask`, `fmt` — по тексту
        # цели; у человека без `CLAUDE_CODE_SESSION_ID` метка не ставится.
        dsh_wait_expect(args.session, fmt=dsh_board_brief_demanded(text))
        return _print(args, value, lambda v: _goal_added_text(v, args.session))

    if command == 'edit':
        session = dsh_board_goal_session(args.goal, base=base)
        patch = _facets(args)
        if args.text is not None:
            patch['text'] = _text(args.text)
        value = dsh_board_tool(session, 'continuous_edit', {'goal': args.goal, **patch}, base=base)
        return _print(args, value, lambda v: f'цель {args.goal} поправлена')

    if command == 'drop':
        session = dsh_board_goal_session(args.goal, base=base)
        value = dsh_board_tool(session, 'continuous_drop', {'goal': args.goal}, base=base)
        return _print(args, value, lambda v: f'цель {args.goal} убрана')

    if command == 'motors':
        provider, _, model = args.model.partition('/')
        if not provider or not model:
            raise ValueError('модель пишется как provider/model, например gx10-2/Qwen3.8-Flash-Next')
        dsh_board_motors_set(provider, model, args.count, base=base)
        return _print(args, {'provider': provider, 'model': model, 'motors': args.count},
                      lambda v: f"моторов у {v['provider']}/{v['model']}: {v['motors']}")

    if command in ('pause', 'resume'):
        dsh_board_settings({'paused': command == 'pause'}, base=base)
        return _print(args, {'paused': command == 'pause'},
                      lambda v: 'доска на паузе' if v['paused'] else 'доска работает')

    raise ValueError(f'неизвестная команда {command}')


def _parser(prog: str) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog, description='Сессии, задачи субагентам и доска промптов DeepSeek Harness.')
    parser.add_argument('--base', default=DSH_API_ADDR_DEFAULT, help='host:port хоста')
    parser.add_argument('--json', action='store_true', help='ответ JSON вместо текста')
    # `--json` понимают и после подкоманды: `dsh-board board --json` читается естественнее.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--json', action='store_true', default=argparse.SUPPRESS,
                        help='ответ JSON вместо текста')
    sub = parser.add_subparsers(dest='command')

    def command(name: str, help_text: str) -> argparse.ArgumentParser:
        return sub.add_parser(name, parents=[common], help=help_text)

    command('sessions', 'карточки хоста с живым агентом').add_argument(
        '--all', action='store_true', help='и без живого агента')

    new = command('new', 'завести карточку под каталог проекта')
    new.add_argument('cwd')
    new.add_argument('title')
    new.add_argument('--full-access', dest='full_access', action='store_true', default=True,
                     help='полный доступ карточке (по умолчанию и так)')
    new.add_argument('--no-full-access', dest='full_access', action='store_false',
                     help='карточка спрашивает подтверждение прав')
    new.add_argument('--worktree', action='store_true',
                     help='своя копия репозитория (git worktree) на своей ветке — для задач с правкой кода')
    new.add_argument('--ask', default=None, help='сразу отправить промпт (`-` — stdin)')
    _wait_args(new)

    ask = command('ask', 'задача субагенту: промпт в очередь карточки')
    ask.add_argument('session')
    ask.add_argument('text', help='текст промпта; `-` — читать stdin')
    _wait_args(ask)

    fanout = command('fanout', 'раздать задачи разом и собрать ответы')
    fanout.add_argument('file', help='JSON-список [{text, session | cwd+title, archive?}]; `-` — stdin')
    fanout.add_argument('--timeout', type=float, default=DSH_BOARD_WAIT_TIMEOUT)
    fanout.add_argument('--out-dir', default=None, metavar='КАТАЛОГ',
                        help='полные ответы — в КАТАЛОГ/N.md, в вывод — только итоги')
    fanout.add_argument('--fresh', action='store_true',
                        help='раздать заново, даже если та же раздача уже шла в этот --out-dir')

    wait = command('wait', 'дождаться ответов субагентов своей сессии Claude — запускать фоном')
    wait.add_argument('card', nargs='*', metavar='КАРТОЧКА',
                      help='ждать эти карточки (по процессу на каждую, фоном); без них — все '
                           'метки сессии и выход только когда отвечены все')
    wait.add_argument('--all', action='store_true',
                      help='не выходить на первом ответе (по умолчанию при названных карточках — выход)')
    wait.add_argument('--out-dir', required=True, metavar='КАТАЛОГ', help='полные ответы — сюда, в вывод — итоги')
    wait.add_argument('--session', default='', metavar='ID', help='сессия Claude Code (по умолчанию — текущая)')
    wait.add_argument('--timeout', type=float, default=6 * 3600)

    collect = command('collect', 'дособрать ответы оборванного fanout по его журналу')
    collect.add_argument('out_dir', metavar='КАТАЛОГ', help='тот же --out-dir, что был у fanout')
    collect.add_argument('--timeout', type=float, default=DSH_BOARD_WAIT_TIMEOUT)

    working = command('working', 'кто из агентов работает сейчас и над чем')
    working.add_argument('--line', action='store_true', help='одной строкой — для статусной строки')
    working.add_argument('--eta', action='store_true',
                         help='сколько круг каждой карточки уже идёт и сколько длится тут обычно — '
                              'каким ставить --timeout (по журналам; каждый ряд — тяжёлый session/page)')
    working.add_argument('--session', default='', metavar='ID',
                         help='сессия Claude Code: к строке — её экономия «(-5%%)»')
    working.add_argument('--links', default='', metavar='КАТАЛОГ',
                         help='с --line: журнал карточки файлом в КАТАЛОГ и ссылка OSC 8 на него')
    mode = command('mode', 'режим работы с субагентами: high (умолчание), free, off')
    mode.add_argument('mode', nargs='?', choices=DSH_MODE_ALL, help='новый режим; без него — показать')
    mode.add_argument('--session', default='', help='сессия Claude Code (иначе CLAUDE_CODE_SESSION_ID)')
    mode.add_argument('--default', action='store_true', help='записать общее умолчание, а не режим сессии')

    command('saving', 'сколько процентов тарифа Claude сберегли субагенты').add_argument(
        '--session', default='', metavar='ID', help='сессия Claude Code (по умолчанию — текущая)')

    command('answer', 'последний ответ карточки (и отметить прочитанным)').add_argument('session')
    diff = command('diff', 'что субагент поменял в своей копии репозитория')
    diff.add_argument('session')
    diff.add_argument('--stat', action='store_true', help='только сводка по файлам')
    land = command('land', 'принять работу субагента: коммит в его ветке, слияние в основную копию, уборка')
    land.add_argument('session')
    land.add_argument('--message', default=None, help='сообщение коммита незакоммиченного (по умолчанию «dsh: <имя>»)')
    land.add_argument('--force', action='store_true',
                      help='принять и по живому кругу, и без ответа — на свой риск, сторож молчит')
    drop_tree = command('drop-worktree', 'убрать копию репозитория карточки (ветка остаётся)')
    drop_tree.add_argument('session')
    drop_tree.add_argument('--force', action='store_true', help='и с незакоммиченными правками')
    gc = command('gc', 'убрать отработавшие агентские карточки и их копии репозитория')
    gc.add_argument('--days', type=float, default=DSH_BOARD_GC_DAYS,
                    help='дней тишины для карточек без принятой работы (по умолчанию 1)')
    gc.add_argument('--auto', action='store_true', help='не чаще раза в час на машину — для статусной строки')
    gc.add_argument('--dry', action='store_true', help='только показать')
    verify = command('verify', 'перекрёстная проверка ответа карточки вторым субагентом')
    verify.add_argument('session')
    verify.add_argument('--task', default='', metavar='ТЕКСТ',
                        help='задачу назвать словами: в карточке несколько кругов и сверять надо не последний промпт')
    verify.add_argument('--out', default=None, metavar='ФАЙЛ', help='полный разбор — в ФАЙЛ, в вывод — итог')
    verify.add_argument('--timeout', type=float, default=DSH_BOARD_WAIT_TIMEOUT)
    command('stats', 'сколько токенов отработали субагенты').add_argument(
        '--all', action='store_true', help='все карточки хоста, а не только агентские')
    revive = command('revive', 'продолжить агентские круги, оборванные перезапуском хоста')
    revive.add_argument('--dry', action='store_true', help='только показать')
    revive.add_argument('--all', action='store_true',
                        help='все карточки хоста, а не только свои (зов из сессии Claude Code)')
    revive.add_argument('--auto', action='store_true',
                        help='свежие обрывы, не чаще раза в минуту — для статусной строки')
    inbox = command('inbox', 'агентские карточки с непрочитанными ответами')
    inbox.add_argument('--take', action='store_true', help='отметить показанное прочитанным')
    inbox.add_argument('--count', action='store_true', help='только число — для статусной строки')

    history = command('history', 'промпты и ответы карточки')
    history.add_argument('session')
    history.add_argument('-n', type=int, default=10, help='сколько последних реплик')

    command('cancel', 'отменить карточку: прервать идущий круг и снять ждущие в очереди').add_argument('session')
    command('archive', 'убрать карточку в архив (сначала отменив круг и очередь)').add_argument('session')

    command('board', 'доска: промпты, статусы, круги, моторы').add_argument(
        '--session', default=None, help='только промпты этой карточки')

    add = command('add', 'промпт на доску от имени карточки')
    add.add_argument('session')
    add.add_argument('text', help='текст промпта; `-` — читать stdin')
    _facet_args(add)

    edit = command('edit', 'поправить промпт доски')
    edit.add_argument('goal')
    edit.add_argument('--text', default=None, help='новый текст; `-` — stdin')
    _facet_args(edit)

    command('drop', 'убрать промпт с доски насовсем').add_argument('goal')
    motors = command('motors', 'сколько параллельных цепочек у модели (по умолчанию 4)')
    motors.add_argument('model', help='provider/model')
    motors.add_argument('count', type=int, choices=[1, 2, 3, 4])

    command('pause', 'рубильник: остановить всю работу доски')
    command('resume', 'рубильник: продолжить работу доски')
    return parser


def _wait_args(parser) -> None:
    parser.add_argument('--wait', action='store_true', help='дождаться ответа')
    parser.add_argument('--out', default=None, metavar='ФАЙЛ',
                        help='полный ответ — в ФАЙЛ, в вывод — только итог (бережёт контекст)')
    parser.add_argument('--image', action='append', default=[], metavar='ПУТЬ',
                        help='картинка к промпту (png/jpeg/webp/gif); флаг повторяется')
    parser.add_argument('--timeout', type=float, default=DSH_BOARD_WAIT_TIMEOUT,
                        help=f'потолок ожидания, с (по умолчанию {DSH_BOARD_WAIT_TIMEOUT})')


def _facet_args(parser) -> None:
    parser.add_argument('--every', type=int, default=None,
                        help='период в минутах; 0 — одноразовый (по умолчанию)')
    parser.add_argument('--quota', type=int, default=None, help='кругов на заход')
    parser.add_argument('--status', choices=['active', 'paused', 'done', 'blocked'], default=None)
    parser.add_argument('--model', default=None, help='цепочка: provider/model')
    parser.add_argument('--motor', type=int, choices=[1, 2, 3, 4], default=None, help='ряд цепочки, 1–4')
    parser.add_argument('--position', type=int, default=None, help='место в очереди, с 1')


def _facets(args) -> dict:
    """Поля цели из флагов — только названные: пропущенное инструмент оставляет как было."""
    facets = {}
    for flag, key in (('every', 'everyMinutes'), ('quota', 'quotaRounds'),
                      ('status', 'status'), ('motor', 'motor'), ('position', 'position')):
        value = getattr(args, flag)
        if value is not None:
            facets[key] = value
    if args.model:
        provider, _, model = args.model.partition('/')
        if not provider or not model:
            raise ValueError('--model пишется как provider/model, например gx10-2/Qwen3.8-Flash-Next')
        facets['model'] = {'provider': provider, 'model': model}
    return facets


def _text(value: str) -> str:
    text = sys.stdin.read() if value == '-' else value
    if not text.strip():
        raise ValueError('пустой текст промпта')
    return text


def _land_guard(session: str, *, base: str) -> None:
    """Сторож `land`: не принимать работу карточки, которая ещё работает или молчит.

    06.12 `land` слил незавершённый тестовый файл с 19 падающими тестами: карточка была
    в работе (`working` показывал её на занятом моторе), а `land` молча закоммитил её
    полуночную грязь, слил и снёс копию с карточкой из-под живого агента. Источник
    истины тот же, что у `dsh-board working` — занятые моторы хоста; ответа нет —
    коммитить в ветке нечего, слияние примет пустую работу. `--force` — молча, как
    было: на свой риск.
    """
    if session in {row.get('session') for row in dsh_board_working(base=base)}:
        raise ValueError(f'карточка {session} ещё работает (мотор занят) — принимать по живому '
                         f'кругу нельзя: дождись ответа (`dsh-board wait`) или повтори с --force')
    if not (dsh_session_answer_last(session, base=base) or '').strip():
        raise ValueError(f'у карточки {session} ещё нет ответа — принимать нечего: '
                         f'дождись ответа (`dsh-board wait`) или повтори с --force')


def _print(args, value, as_text) -> int:
    if args.json:
        print(json.dumps(value, ensure_ascii=False, indent=2))
    else:
        print(as_text(value))
    return 0


def _clock(ms) -> str:
    return time.strftime('%d.%m %H:%M', time.localtime(ms / 1000)) if ms else '—'


def _sessions_text(rows: list) -> str:
    if not rows:
        return 'живых карточек нет'
    return '\n'.join(f"{'▶' if row['running'] else '·'} {row['session']}  "
                     f"{row['title'] or '—'}  [{row['cwd']}]" for row in rows)


def _history_text(rows: list) -> str:
    if not rows:
        return 'сообщений нет'
    return '\n\n'.join(f"{'▶ промпт' if row['role'] == 'user' else '◀ ответ'} · "
                       f"{_clock(row['time'])}\n{row['text']}" for row in rows)


def _cancel_text(value: dict) -> str:
    """Что отмена сделала: прервала идущий круг, сняла ждущие — или отменять было нечего."""
    parts = []
    if value.get('dropped'):
        parts.append(f"снято с доски задач: {len(value['dropped'])}")
    if value.get('stopped'):
        parts.append('прерван идущий круг')
    if value.get('removed'):
        parts.append(f"снято из очереди: {len(value['removed'])}")
    return '; '.join(parts) if parts else 'нечего отменять'


def _working_text(rows: list) -> str:
    if not rows:
        return 'никто не работает'
    return '\n'.join(f"мотор {row['motor']}  {row['title'] or row['session']}"
                     f"{'  — ' + row['goal'] if row['goal'] else '  — работа руками'}"
                     f"{_eta_note(row)}" for row in rows)


def _working_line(status: dict) -> str:
    """`DSH 0/4` в простое, `DSH 2/4: ревью dsh_board · Часовая сверка…` в работе,
    `DSH 4/4 +2: …` — заняты 4 мотора и 2 задачи ждут в очереди. Без цвета: «+2» красит
    статусная строка (её разбор ждёт голое `DSH N/M`)."""
    rows = sorted(status['working'], key=lambda row: str(row.get('motor')))
    queued = status.get('queued') or 0
    head = f"DSH {len(rows)}/{status['capacity']}{f' +{queued}' if queued else ''}"
    if status.get('saving'):
        head += f" {status['saving']}"
    if not rows:
        return head
    links = status.get('links') or {}
    limit = max(DSH_BOARD_LINE_LABEL_MIN, min(DSH_BOARD_LINE_LABEL_MAX, DSH_BOARD_LINE_LABELS // len(rows)))
    parts = [_short(row['goal'] or row['title'] or row['session'], limit) for row in rows]
    parts = [dsh_working_log_link(links[row['session']], part) if row['session'] in links else part
             for row, part in zip(rows, parts)]
    # Номер мотора — значком перед подписью: тот же значок стоит в таблице сессий Claude
    # напротив хозяина работы.
    asking = status.get('asking') or {}
    parts = [f"{dsh_motor_badge(row.get('motor'))}{' ' + dsh_motor_badge_ask() if row['session'] in asking else ''} {part}"
             for row, part in zip(rows, parts)]
    return f"{head}: {' · '.join(parts)}"


def _read(path: str) -> str:
    try:
        with open(path, encoding='utf-8') as handle:
            return handle.read()
    except OSError:
        return ''


def _saving_text(rows: list) -> str:
    def k(value):
        return f'{value / 1000:,.0f}k'.replace(',', ' ')

    def pct(value):
        return '—' if value is None else f'{value:g}%'
    blocks = []
    for row in rows:
        scope = f"сессия Claude {row['owner'][:8]}" if row['owner'] else 'все субагенты'
        blocks.append(f"{scope}: карточек {row['sessions']}\n"
                      f"  работа субагентов {k(row['worked'])} − делегирование {k(row['overhead'])} "
                      f"= сбережено {k(row['saved'])} взвешенных токенов\n"
                      f"  ≈ {pct(row['five_hour_pct'])} 5-часового окна · {pct(row['seven_day_pct'])} недели")
    return '\n'.join(blocks)


def _short(text: str, limit: int) -> str:
    text = ' '.join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1] + '…'


def _card_note(session: str) -> str:
    """Последняя строка вывода `new`/`ask`: id карточки и, если она с копией, её ветка.

    Дождавшись ответа, оркестратор не знал, кого лендить, и грёб id по каталогу хоста
    руками (04.12). `fanout` с 03.12 начинает каждую задачу с `#1 <session>` — тот же
    якорь, только одной строкой ниже ответа."""
    branch = dsh_board_worktree_row(session).get('branch') or ''
    return f'карточка {session}' + (f' — ветка {branch}' if branch else '')


def _worktree_note(session: str) -> str:
    """Для worktree-карточки — состояние копии репозитория: обрыв мог оставить в ней
    незакоммиченную работу, и человеку решать — поднимать круг или выбрасывать копию."""
    path = dsh_board_worktree_row(session).get('path') or ''
    if not path:
        return ''
    try:
        changed = len(dsh_worktree_dirt(path))
    except (DshWorktreeError, OSError):
        return f'\nв копии {path} — состояние непонятно, посмотри сам'
    if changed:
        return f'\nв копии {path}: незакоммиченных файлов: {changed} — круг мог недоработать их'
    return f'\nкопия {path} чиста — круг оборвался до правок'


def _wait_line(row: dict) -> str:
    """Строка ждуна: ответ, мёртвая карточка или полумысль — каждая со своей подсказкой дальше."""
    if row.get('dead'):
        return (f"💀 {row['title'] or 'карточка'} — {row['session']} — круг оборвался, "
                f"ответа не будет: dsh-board revive" + _worktree_note(row['session']))
    if row.get('empty'):
        # Круг кончился репликой без текста: файла нет, и «полный ответ: …» наврать нечем.
        return (f"💤 {row['title'] or 'карточка'} — {row['session']} — круг кончился без текста, "
                f"читать нечего: dsh-board history {row['session']}")
    if row.get('incomplete'):
        # Ответ забран, файл на месте — не хватает только итога: карточку надо допросить.
        return (_incomplete_note(row['title'] or 'карточка', row['session'], row.get('reason') or '')
                + f"\n{row['brief']}\n(полный ответ: {row['out']})")
    return f"🤖 {row['title'] or 'карточка'} — {row['session']}\n{row['brief']}\n(полный ответ: {row['out']})"


def _fanout_text(rows: list) -> str:
    blocks = []
    for index, row in enumerate(rows, 1):
        head = f"#{index} {row['session'] or '—'}" + (f" — ветка {row['branch']}" if row.get('branch') else '')
        if row.get('pending'):
            blocks.append(f"{head}  ⏳ ещё работает — не ошибка; ответ придёт сам "
                          f"(`dsh-board wait` / `inbox` / `collect <каталог>`)")
        elif row['error']:
            blocks.append(f"{head}  ✗ {row['error']}")
        elif row.get('incomplete'):
            # Раздача дошла, а ответ — половина мысли: файл на месте, карточку надо допросить.
            blocks.append(f"{head}\n"
                          + _incomplete_note(row.get('title') or row['session'] or 'карточка',
                                             row['session'], row.get('reason') or '')
                          + (f"\n(полный ответ: {row['out']})" if 'out' in row else f"\n{row['answer']}"))
        elif 'out' in row:
            blocks.append(f"{head}\n{row['brief']}\n(полный ответ: {row['out']})")
        else:
            blocks.append(f"{head}\n{row['answer']}")
        if row.get('touched'):
            # Карточка без копии тронула проект во время круга — ⚠ над ответом не тонет.
            blocks[-1] += f"\n{row['touched']}"
    return '\n\n'.join(blocks)


def _collect_text(rows: list) -> str:
    if not rows:
        return 'журнала раздачи нет'
    lines = []
    for index, row in enumerate(rows, 1):
        mark = {'done': '✓', 'error': '✗', 'running': '…'}.get(row.get('state'), '?')
        head = f"{mark} #{index} {row.get('session') or '—'}"
        if row.get('branch'):
            head += f" — ветка {row['branch']}"
        if row.get('title'):
            head += f" — {row['title']}"
        lines.append(head
                     + (f"\n{dsh_board_brief(_read(row['out']))}\n(полный ответ: {row['out']})"
                        if row.get('state') == 'done' and row.get('out') else '')
                     + (f"\n" + _incomplete_note(row.get('title') or row.get('session') or 'карточка',
                                                 row.get('session') or '', row.get('reason') or '')
                        if row.get('incomplete') else ''))
    return '\n'.join(lines)


def _stats_text(stats: dict) -> str:
    def k(value):
        return f'{value / 1000:,.0f}k'.replace(',', ' ')
    lines = [f"агентских карточек: {stats['sessions']}",
             f"входные без кэша: {k(stats['uncachedInputTokens'])} · выходные: {k(stats['outputTokens'])} · "
             f"чтение кэша: {k(stats['cacheReadTokens'])} · запись кэша: {k(stats['cacheWriteTokens'])}",
             'самые затратные:']
    lines += [f"  {k(row['tokens'])}  {row['title'] or row['session']}" for row in stats['top']]
    return '\n'.join(lines)


def _inbox_text(rows: list) -> str:
    if not rows:
        return 'непрочитанных ответов нет'
    return '\n\n'.join(f"🤖 {row['title'] or row['session']}  [{row['session']}]\n{row['brief']}"
                       for row in rows)


def _asked(args, value: str) -> str:
    """Текст промпта; с `--out` — с просьбой начать ответ итогом."""
    text = _text(value)
    return text + DSH_BOARD_BRIEF_ASK if getattr(args, 'out', None) else text


def _answer_row(args, session: str, answer: str, prompt: str = '') -> dict:
    """Строка ответа; с `--out` полный ответ уходит в файл, в строке — итог и путь.

    С `prompt` — метка `incomplete` с `reason`, когда промпт требовал формат «SUMMARY:»,
    а ответ — не ответ по правилу `dsh_board_answer_incomplete`: ход оборван на
    полумысли, карточку надо допросить (02.12, 03.12).
    """
    why = dsh_board_answer_incomplete(answer, prompt) if answer else ''
    note = {'incomplete': True, 'reason': why} if why else {}
    if not getattr(args, 'out', None) or not answer:
        return {'session': session, 'answer': answer, **note}
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, 'w', encoding='utf-8') as handle:
        handle.write(answer)
    return {'session': session, 'brief': dsh_board_brief(answer), 'out': args.out, **note}


def _answer_exit(args, session: str, answer: str, prompt: str, render) -> int:
    """Напечатать строку ответа `ask`/`new --ask` и выйти: 5 — ответ без требуемого SUMMARY, иначе 0."""
    row = _answer_row(args, session, answer, prompt)
    code = _print(args, row, render)
    return DSH_BOARD_EXIT_INCOMPLETE if row.get('incomplete') else code


def _incomplete_note(card: str, session: str, reason: str = '') -> str:
    """Полумысль вместо ответа — одна подсказка для `wait`, `ask` и `fanout`: как допросить карточку.

    `reason` — от `dsh_board_answer_incomplete`: без SUMMARY прежняя формулировка (она в
    скриптах и подсказках), висячее «:» — прямо про оборванную строку."""
    ask = f'dsh-board ask {session} "{DSH_BOARD_CONTINUE_TEXT}"'
    if reason == 'обрван на ":"':
        return (f'⚠ {card} — ответ оборван на ":": круг кончился на полумысли, итог не записан — '
                f'{ask}')
    return f'⚠ {card} — ответ без SUMMARY, похоже ход оборван на полумысли: {ask}'


def _incomplete_exit(rows: list, code: int = 0) -> int:
    """Код выхода партии с оборванным ответом: 5 — оркестратор не проглядит её молча."""
    return DSH_BOARD_EXIT_INCOMPLETE if any(row.get('incomplete') for row in rows) else code


def _revive_text(rows: list, dry: bool) -> str:
    """Строка на карточку: какой обрыв найден, чем продолжен, а не вышло — почему.

    `interrupted` — от перезапуска хоста, его продолжает сам прямой промпт; прочие причины —
    от `dsh_board_answer_incomplete`, ответ в них половина мысли, и продолжение ложится
    задачей в бокс доски. С `error` — цель не легла, в строке причина с подсказкой `add`.
    У карточки с копией репо — недоработанная кругом работа в этой копии. Чужие карточки
    (зов из сессии Claude Code) — отдельным списком, в них не тронуто ничего."""
    if not rows:
        return 'оборванных агентских кругов нет'

    def what(row: dict) -> str:
        why = row.get('reason') or ''
        return ('круг оборван перезапуском хоста' if why == 'interrupted'
                else f'ответ оборван: {why}' if why else 'оборван')

    lines = []
    for row in rows:
        if row.get('foreign'):
            continue
        line = f"🤖 {row['title'] or row['session']} — {what(row)}, {'продолжим' if dry else 'продолжен'}"
        if row.get('error'):
            line += f'\nне продолжен: {row["error"]}'
        if row.get('worktree'):
            line += _worktree_note(row['session'])
        lines.append(line)
    foreign = [row for row in rows if row.get('foreign')]
    if foreign:
        lines.append(f"чужих карточек не тронуто: {len(foreign)} — их завёл другой оркестратор;"
                     f" тронуть все — dsh-board revive --all")
        lines += [f"  · {row['title'] or row['session']} — {what(row)}" for row in foreign]
    return '\n'.join(lines)


def _answer_text(row: dict) -> str:
    note = _incomplete_note(row['session'], row['session'], row.get('reason') or '') + '\n' \
        if row.get('incomplete') else ''
    if 'out' in row:
        return note + f"{row['brief']}\n(полный ответ: {row['out']})"
    return note + (row.get('answer') or '')


def _board_text(state: dict) -> str:
    goals = state.get('goals', [])
    busy = len(state.get('machines', []))
    lines = [f"доска: {'ПАУЗА' if state.get('paused') else 'работает'}, промптов {len(goals)}, "
             f"занято сессий {busy}"]
    for goal in goals:
        model = goal.get('model') or {}
        chain = f"{model.get('provider')}/{model.get('model')}" if model else 'неположен'
        every = goal.get('everyMinutes') or 0
        period = f'каждые {every} мин' if every else 'разовый'
        text = ' '.join(str(goal.get('text') or '').split())[:100]
        lines.append(f"- {goal.get('id')} [{goal.get('status')}] {period}, {chain}, "
                     f"кругов {goal.get('roundsSpent', 0)}, последний заход "
                     f"{_clock(goal.get('lastRunAt'))}\n    сессия {goal.get('session')}\n    {text}")
        if goal.get('note'):
            lines.append(f"    записка: {goal['note']}")
    return '\n'.join(lines)


def _goal_added_text(value: dict, session: str) -> str:
    mine = [goal for goal in value.get('goals', []) if goal.get('session') == session]
    return f"промпт заведён: {mine[-1].get('id')}" if mine else 'промпт заведён'


def _eta_note(row: dict) -> str:
    """Пометка `working --eta`: сколько круг идёт, сколько он тут длится обычно, чем мерить `--timeout`.

    Без `--eta` ключей в строке нет — строка остаётся прежней.
    """
    if 'elapsed' not in row:
        return ''
    if not row['running']:
        return '   круг не идёт'
    usual = f'обычно {_span(row["typical"])}' if row['typical'] else 'готовых кругов ещё не было'
    return f'   круг идёт {_span(row["elapsed"])}, {usual}, --timeout {row["suggest"]}'


def _span(seconds) -> str:
    """Длительность по-человечески: `48 с`, `41 мин`, `6,8 ч`."""
    seconds = float(seconds or 0)
    if seconds < 90:
        return f'{round(seconds)} с'
    if seconds < 5400:
        return f'{round(seconds / 60)} мин'
    return f'{seconds / 3600:.1f} ч'.replace('.', ',')


if __name__ == '__main__':
    raise SystemExit(dsh_board_cli_main())
