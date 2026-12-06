"""Тесты журнала раздачи: повторный `fanout` узнаёт прошлую раздачу, а `collect`
не закрывает пустым ответом карточку, которая ещё работает или ждёт мотора (06.12)."""
from dsh_ import dsh_board, dsh_fanout_log, dsh_session
from dsh_.dsh_fanout_log import (dsh_fanout_log_collect, dsh_fanout_log_print, dsh_fanout_log_read,
                                 dsh_fanout_log_same, dsh_fanout_log_start)

TASKS = [{'text': 'find bounties', 'title': 'a'}, {'text': 'find gigs', 'title': 'b'}]


def _start(out_dir, tasks):
    for index, task in enumerate(tasks):
        dsh_fanout_log_start(str(out_dir), index, {'session': f'continuous-{index}'}, task['title'], task['text'])


def _collect_env(monkeypatch, working=(), waiting=(), answers=None):
    """Хост для `collect` подменён: занятые моторы, очередь бокса и ответы карточек — в аргументах."""
    monkeypatch.setattr(dsh_fanout_log, 'DSH_FANOUT_LOG_POLL', 0)
    monkeypatch.setattr(dsh_board, 'dsh_board_motors_busy', lambda **kw: {
        'capacity': 4, 'queued': len(waiting),
        'working': [{'session': s} for s in working], 'waiting': [{'session': s} for s in waiting]})
    for name in ('dsh_board_wait_mark', 'dsh_board_wait_clear', 'dsh_board_inbox_take'):
        monkeypatch.setattr(dsh_board, name, lambda *a, **kw: None)
    monkeypatch.setattr(dsh_board, 'dsh_board_turns', lambda item: 1)
    monkeypatch.setattr(dsh_session, 'dsh_session_find', lambda session, **kw: {})
    monkeypatch.setattr(dsh_session, 'dsh_session_answer_last',
                        lambda session, **kw: (answers or {}).get(session, ''))
    monkeypatch.setattr(dsh_fanout_log, 'dsh_wait_done', lambda *a, **kw: None)


def test_start_writes_task_print(tmp_path):
    _start(tmp_path, TASKS)
    rows = dsh_fanout_log_read(str(tmp_path))
    assert [row['task'] for row in rows] == [dsh_fanout_log_print('find bounties'), dsh_fanout_log_print('find gigs')]
    assert all(row['state'] == 'running' for row in rows)


def test_same_tasks_are_recognized(tmp_path):
    _start(tmp_path, TASKS)
    assert dsh_fanout_log_same(str(tmp_path), [dict(task) for task in TASKS])


def test_changed_task_is_a_new_run(tmp_path):
    _start(tmp_path, TASKS)
    assert not dsh_fanout_log_same(str(tmp_path), [TASKS[0], {'text': 'find other gigs', 'title': 'b'}])
    assert not dsh_fanout_log_same(str(tmp_path), TASKS[:1])


def test_empty_dir_and_old_log_without_print(tmp_path):
    assert not dsh_fanout_log_same(str(tmp_path), TASKS)
    (tmp_path / 'fanout.json').write_text('{"tasks": [{"session": "s", "state": "running"}]}', encoding='utf-8')
    assert not dsh_fanout_log_same(str(tmp_path), TASKS[:1])


# ── дособорка: живой карточки не касаться ──

def test_collect_waits_out_working_task(tmp_path, monkeypatch):
    """06.12: карточка на моторе — ответ ещё пишется, `collect` оставляет её running, файла нет."""
    _start(tmp_path, TASKS[:1])
    _collect_env(monkeypatch, working=['continuous-0'])
    rows = dsh_fanout_log_collect(str(tmp_path), 0)
    assert rows[0]['state'] == 'running'
    assert not (tmp_path / '1.md').exists()


def test_collect_keeps_queued_task_running(tmp_path, monkeypatch):
    """Карточка ещё не села на мотор — ответа нет в природе; `done` с пустым файлом — это ложная готовность."""
    _start(tmp_path, TASKS[:1])
    _collect_env(monkeypatch, waiting=['continuous-0'])
    rows = dsh_fanout_log_collect(str(tmp_path), 0)
    assert rows[0]['state'] == 'running'
    assert not (tmp_path / '1.md').exists()


def test_collect_writes_answer_of_finished_task(tmp_path, monkeypatch):
    """Карточка освободилась и ответ есть — задача принята как раньше, ответ в файле."""
    _start(tmp_path, TASKS[:1])
    _collect_env(monkeypatch, answers={'continuous-0': 'SUMMARY: готово'})
    rows = dsh_fanout_log_collect(str(tmp_path), 0)
    assert rows[0]['state'] == 'done'
    assert (tmp_path / '1.md').read_text(encoding='utf-8').startswith('SUMMARY:')


def test_collect_closes_idle_task_even_with_empty_answer(tmp_path, monkeypatch):
    """Карточка закончила круг молча — это плохой, но ответ: задача закрыта, ждун свободен."""
    _start(tmp_path, TASKS[:1])
    _collect_env(monkeypatch)
    rows = dsh_fanout_log_collect(str(tmp_path), 0)
    assert rows[0]['state'] == 'done'
    assert (tmp_path / '1.md').exists()
