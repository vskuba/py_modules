"""Тесты `claude_session_live`: таблица живых сессий, скрытые сироты, окно подписки, субагенты.

`~/.claude/sessions`, снимки `rate_limits` и кэш субагентов — во временном `HOME`; `tmux`,
`/proc`, транскрипты, журнал инструментов и хост DSH — двойники. Проверяется своя логика
модуля: отбор живых файлов, порядок строк, признаки видимости и скрытости, окно в фоновую
сессию, аккаунт по сбросу недельного окна, доля 5-часового окна, разбор занятых моторов.
"""
import json
import os
import time

import pytest

import claude_.session.claude_session_live as live

NOW = time.time()
FIVE_H = 5 * 3600
DAY = 86400


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    """Весь `~` — во временном каталоге; кэш субагентов одного прогона не наследуется."""
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(live, '_CLAUDE_SESSION_LIVE_AGENTS', {})
    return tmp_path


# ————— заголовок панели —————

def test_pane_title_strips_claude_icons_and_placeholder():
    """Значки Claude Code в начале (✳, крутилка) и служебное «Claude Code» в заголовке не живут."""
    panes = [_pane('dev:0.1', 101, title='✳ Сборка отчёта'),
             _pane('dev:0.2', 102, title='⠂⠄⡀ Тихая сессия'),
             _pane('dev:0.3', 103, title='✳ Claude Code')]
    assert live._claude_session_live_pane_title('dev:0.1', panes) == 'Сборка отчёта'
    assert live._claude_session_live_pane_title('dev:0.2', panes) == 'Тихая сессия'
    assert live._claude_session_live_pane_title('dev:0.3', panes) == ''


def test_pane_title_of_unknown_pane_is_empty():
    """Панели нет в списке (или её нет вовсе) — заголовка нет, а не исключение."""
    assert live._claude_session_live_pane_title('', [_pane('dev:0.1', 101)]) == ''
    assert live._claude_session_live_pane_title('dev:9.9', [_pane('dev:0.1', 101)]) == ''


# ————— окно, смотрящее в фоновую сессию —————

def test_viewer_row_takes_state_of_bg_session():
    """Окно с тем же заголовком, что у фоновой, несёт её состояние, токены и субагентов."""
    bg = _row('bg-1', 201, kind='bg', title='Ночной обход', status='busy', tokens_in=900,
              question='да или нет', agents=[{'motor': 2}], updated=55)
    viewer = _row('win-1', 202, title='Ночной обход', pane='dev:0.1', status='idle', updated=10)
    live._claude_session_live_viewers([bg, viewer])
    assert viewer['job'] == 'bg-1'
    assert (viewer['status'], viewer['question'], viewer['tokens_in'], viewer['updated']) == \
        ('busy', 'да или нет', 900, 55)
    assert viewer['agents'] == [{'motor': 2}]
    assert viewer['pane'] == 'dev:0.1', 'панель остаётся своя'
    assert bg['job'] == '' and bg['status'] == 'busy', 'фоновая остаётся собой'


def test_viewer_link_needs_pane_and_matching_title():
    """Без панели (голосом из терминала) и с чужим заголовком окно ни в какую фоновую не смотрит."""
    bg = _row('bg-1', 201, kind='bg', title='Ночной обход')
    no_pane = _row('win-1', 202, title='Ночной обход')
    other_title = _row('win-2', 203, title='Другая вкладка', pane='dev:0.2')
    unnamed_bg = _row('bg-2', 204, kind='bg', pane='dev:0.3')
    live._claude_session_live_viewers([bg, no_pane, other_title, unnamed_bg])
    assert no_pane['job'] == '' and other_title['job'] == '' and unnamed_bg['job'] == ''


# ————— вложенный запуск —————

def test_nested_launch_is_not_a_person_session(monkeypatch):
    """Agent SDK и процесс-потомок другой живой сессии — двойники, их в таблице быть не должно."""
    monkeypatch.setattr(live, 'proc_ps_ancestors', lambda pid, *a: {500: [700], 502: [800]}.get(pid, []))
    assert live._claude_session_live_nested({'entrypoint': 'sdk-py', 'pid': 999}, {700}) is True
    assert live._claude_session_live_nested({'entrypoint': '', 'pid': 500}, {700}) is True
    assert live._claude_session_live_nested({'entrypoint': 'cli', 'pid': 502}, {700}) is False


# ————— субагенты DSH —————

def test_agents_grouped_by_owner_who_waits_wins_over_founder(monkeypatch):
    """Моторы раскладываются по хозяевам: кто сейчас ждёт ответа карточки, тот и хозяин."""
    _patch_board(monkeypatch,
                 working=[{'session': 'card-1', 'motor': 1, 'goal': 'Разобрать лог'},
                          {'session': 'card-2', 'motor': 2, 'title': 'Проверить правки'}],
                 owners={'card-1': 'sess-founder', 'card-2': 'sess-waiter'},
                 asking={'card-2': 'Продолжать?'})
    agents = live._claude_session_live_agents_fetch()
    assert agents['sess-founder'] == [{'motor': 1, 'question': '', 'name': 'Разобрать лог',
                                       'session': 'card-1', 'title': ''}]
    assert agents['sess-waiter'][0]['question'] == 'Продолжать?'
    assert agents['sess-waiter'][0]['name'] == 'Проверить правки', 'цели нет — подпись из заголовка'


def test_agents_waiting_queue_goes_to_known_owner_flagged(monkeypatch):
    """Очередь — те же субагенты без мотора и с пометкой `queued`; без хозяина — не считается."""
    _patch_board(monkeypatch, working=[],
                 waiting=[{'session': 'card-3', 'goal': 'Дождаться отчёта'}, {'session': 'card-x'}],
                 owners={'card-3': 'sess-owner'})
    agents = live._claude_session_live_agents_fetch()
    assert list(agents) == ['sess-owner']
    assert agents['sess-owner'] == [{'motor': None, 'question': '', 'queued': True,
                                     'name': 'Дождаться отчёта', 'session': 'card-3'}]


def test_agents_of_unowned_card_get_gray_key_and_task_name(monkeypatch):
    """Карточку завели не из Claude Code — мотор не теряется: ключ `card:…`, подпись — задача."""
    _patch_board(monkeypatch, working=[{'session': 'card-9', 'motor': 3, 'title': 'Проверка заставы'}])
    agents = live._claude_session_live_agents_fetch()
    assert agents['card:card-9'][0]['motor'] == 3
    assert agents['card:card-9'][0]['name'] == 'Проверка заставы'


def test_agents_fetch_returns_none_when_host_unreachable(monkeypatch):
    """Хост DSH лёг — None, а не пустой словарь: иначе таблица скажет «субагентов нет»."""
    def down():
        raise ConnectionError('host down')

    monkeypatch.setattr(live, 'dsh_board_motors_busy', down)
    assert live._claude_session_live_agents_fetch() is None


def test_agents_fall_back_to_cache_when_host_down(tmp_path, monkeypatch):
    """Хост не ответил — колонка берёт прошлый удачный ответ, пока он свежий."""
    _agents_cache(tmp_path, {'at': NOW - 60, 'agents': {'sess-a': [{'motor': 1}]}})
    monkeypatch.setattr(live, '_claude_session_live_agents_fetch', lambda: None)
    assert live._claude_session_live_agents() == {'sess-a': [{'motor': 1}]}


def test_agents_cache_older_than_stale_is_dropped(tmp_path, monkeypatch):
    """Прошлый ответ старше `CLAUDE_SESSION_LIVE_AGENTS_STALE` — уже не правда: колонка пустеет."""
    _agents_cache(tmp_path, {'at': NOW - live.CLAUDE_SESSION_LIVE_AGENTS_STALE - 10,
                             'agents': {'sess-a': [{'motor': 1}]}})
    monkeypatch.setattr(live, '_claude_session_live_agents_fetch', lambda: None)
    assert live._claude_session_live_agents() == {}


def test_agents_answer_is_cached_on_disk(tmp_path, monkeypatch):
    """Удачный ответ ложится на диск: опрос хоста — один на прогон, колонка не пустеет на нём же."""
    (tmp_path / '.cache').mkdir()
    monkeypatch.setattr(live, '_claude_session_live_agents_fetch', lambda: {'sess-a': []})
    assert live._claude_session_live_agents() == {'sess-a': []}
    assert live._CLAUDE_SESSION_LIVE_AGENTS['value'] == {'sess-a': []}, 'второй вызов хост не дёргает'
    assert _agents_cache(tmp_path)['agents'] == {'sess-a': []}


# ————— окно подписки и доля сессии —————

def test_window_start_is_reset_minus_five_hours(tmp_path):
    """Начало окна — `resets_at` снимка самой сессии без пяти часов."""
    _snapshot(tmp_path, 'sess-a', NOW + 2 * 3600)
    assert live._claude_session_live_window_start('sess-a') == int(NOW + 2 * 3600) - FIVE_H


def test_window_start_of_other_session_takes_freshest_snapshot(tmp_path):
    """Своего снимка нет — окно у аккаунта общее, берётся свежайший снимок по `at`."""
    _snapshot(tmp_path, 'sess-b', NOW + 3600, at=NOW - 30)
    _snapshot(tmp_path, 'sess-c', NOW + 7200, at=NOW - 5)
    assert live._claude_session_live_window_start('sess-a') == int(NOW + 7200) - FIVE_H


def test_window_start_ignores_snapshot_with_expired_window(tmp_path):
    """Окно снимка истекло — брать из него расход нельзя: начало того окна давно прошло."""
    _snapshot(tmp_path, 'sess-a', NOW - 60)
    assert live._claude_session_live_window_start('sess-a') == 0.0
    _snapshot(tmp_path, 'sess-b', NOW + 3600)
    assert live._claude_session_live_window_start('sess-a') == int(NOW + 3600) - FIVE_H


def test_window_start_without_snapshots_is_zero(tmp_path):
    """Ни одного снимка — начала окна нет; всё, что от него зависит, даёт ноль."""
    assert live._claude_session_live_window_start('sess-a') == 0.0


def test_window_start_survives_broken_snapshot(tmp_path):
    """Файл снимка битый — он пропускается, а не роняет таблицу."""
    _snapshot(tmp_path, 'sess-b', NOW + 3600)
    (tmp_path / '.cache' / 'claude-rate' / 'битый.json').write_text('{не json', encoding='utf-8')
    assert live._claude_session_live_window_start('sess-a') == int(NOW + 3600) - FIVE_H


def test_session_pct_counts_only_current_window(monkeypatch):
    """Доля окна — расход с начала текущего окна, поделенный на цену процента этого аккаунта."""
    monkeypatch.setattr(live, 'dsh_saving_calibrate', lambda owner=None: {'five_hour': {'per_pct': 250.0}})
    monkeypatch.setattr(live, '_claude_session_live_window_start', lambda session_id: NOW - 1800)
    buckets = {NOW - 3600: 100.0, NOW - 60: 50.0}          # корзина час назад — вне окна
    assert live._claude_session_live_pct('sess-a', {'buckets': buckets}) == pytest.approx(50.0 / 250.0)


def test_session_pct_empty_without_calibration_or_spending(monkeypatch):
    """Ни калибровки, ни расхода — пусто: процент без цены процента не выводится."""
    monkeypatch.setattr(live, '_claude_session_live_window_start', lambda session_id: NOW - 1800)
    monkeypatch.setattr(live, 'dsh_saving_calibrate', lambda owner=None: {'five_hour': {'per_pct': None}})
    assert live._claude_session_live_pct('sess-a', {'buckets': {NOW: 10.0}}) is None
    monkeypatch.setattr(live, 'dsh_saving_calibrate', lambda owner=None: {'five_hour': {'per_pct': 250.0}})
    assert live._claude_session_live_pct('sess-a', {'buckets': {}}) is None
    monkeypatch.setattr(live, '_claude_session_live_window_start', lambda session_id: 0.0)
    assert live._claude_session_live_pct('sess-a', {'buckets': {NOW: 10.0}}) is None


def test_account_label_groups_weekly_reset_drift(monkeypatch):
    """Сброс недельного окна сдвинулся на час — аккаунт тот же; метка — наименьший из сбросов."""
    drift = live.CLAUDE_SESSION_LIVE_ACCOUNT_DRIFT
    base = int(NOW) + 6 * DAY
    resets = {'sess-a': str(base), 'sess-b': str(base + drift - 1),
              'sess-c': str(base + 3 * DAY), 'sess-d': ''}
    monkeypatch.setattr(live, '_claude_session_live_reset', lambda session_id: resets[session_id])
    rows = [{'sessionId': sid, 'job': ''} for sid in resets]
    live._claude_session_live_accounts(rows)
    by = {row['sessionId']: row['account'] for row in rows}
    assert by['sess-a'] == by['sess-b'] == str(base)
    assert by['sess-c'] and by['sess-c'] != by['sess-a']
    assert by['sess-d'] == ''


def test_account_of_viewer_row_follows_bg_session(monkeypatch):
    """Окно в фоновую несёт аккаунт фоновой: окно подписки у неё своё."""
    seen = []
    base = int(NOW) + 6 * DAY

    def reset_of(session_id):
        seen.append(session_id)
        return str(base) if session_id == 'bg-1' else ''

    monkeypatch.setattr(live, '_claude_session_live_reset', reset_of)
    row = {'sessionId': 'win-1', 'job': 'bg-1'}
    live._claude_session_live_accounts([row])
    assert row['account'] == str(base) and seen == ['bg-1']


def test_reset_reads_weekly_snapshot_of_session(tmp_path):
    """Метка аккаунта — `resets_at` недельного окна из снимка сессии; снимка нет — пусто."""
    _snapshot(tmp_path, 'sess-a', NOW + 5 * DAY)
    assert live._claude_session_live_reset('sess-a') == str(int(NOW + 5 * DAY))
    assert live._claude_session_live_reset('sess-missing') == ''


# ————— старт процесса —————

def test_born_reads_start_time_of_process():
    """Время рождения процесса — из `/proc`: по нему отсекаются фоновые команды прошлых запусков."""
    assert 0 < live._claude_session_live_born(os.getpid()) <= time.time() + 1
    assert live._claude_session_live_born(4_000_000_000) == 0.0, 'несуществующий процесс — 0'


# ————— таблица живых сессий —————

def test_list_keeps_only_alive_sessions_with_id(tmp_path, monkeypatch):
    """Файл переживает процесс: живость — по `/proc`; битый JSON и строка без id — мимо."""
    _session(tmp_path, 101, 'sess-alive', status='idle', updated=NOW)
    _session(tmp_path, 102, 'sess-dead', status='busy', updated=NOW)
    _session(tmp_path, 103, status='busy')
    (tmp_path / '.claude' / 'sessions' / '104.json').write_text('{не json', encoding='utf-8')
    _patch_table(monkeypatch, alive={101})
    assert [row['sessionId'] for row in live.claude_session_live_list()] == ['sess-alive']


def test_list_orders_by_status_then_freshness(tmp_path, monkeypatch):
    """Сначала ждущие ответа, потом работающие, потом фоновая команда и idle; внутри — свежие сверху."""
    for pid, sid, status, updated in ((101, 'stale-busy', 'busy', NOW - 100),
                                      (102, 'fresh-wait', 'waiting', NOW - 5),
                                      (103, 'stale-wait', 'waiting', NOW - 50),
                                      (104, 'shell-run', 'shell', NOW),
                                      (105, 'quiet-idle', 'idle', NOW),
                                      (106, 'odd-status', 'unknown', NOW)):
        _session(tmp_path, pid, sid, status=status, updated=updated)
    _patch_table(monkeypatch, alive={101, 102, 103, 104, 105, 106})
    assert [row['sessionId'] for row in live.claude_session_live_list()] == \
        ['fresh-wait', 'stale-wait', 'stale-busy', 'shell-run', 'quiet-idle', 'odd-status']


def test_list_fills_question_name_and_tokens(tmp_path, monkeypatch):
    """Вопрос виден только из файла сессии; имя без имени — начало id; токены — из сводки транскрипта."""
    _session(tmp_path, 101, 'sess-a', status='waiting', waitingFor='Разрешить запуск?', updated=NOW)
    _session(tmp_path, 102, 'sess-bb000000-0000', status='busy', updated=NOW)
    _patch_table(monkeypatch, alive={101, 102}, digest={'sess-a': {'tokens_in': 10, 'tokens_out': 3}})
    rows = {row['sessionId']: row for row in live.claude_session_live_list()}
    assert rows['sess-a']['question'] == 'Разрешить запуск?'
    assert (rows['sess-a']['tokens_in'], rows['sess-a']['tokens_out']) == (10, 3)
    assert rows['sess-bb000000-0000']['name'] == 'sess-bb0'
    assert rows['sess-bb000000-0000']['question'] == '', 'работает — вопроса нет'
    assert rows['sess-a']['window_pct'] is None and rows['sess-a']['window_in'] == 0


def test_list_question_falls_back_when_waiting_for_absent(tmp_path, monkeypatch):
    """Ждёт, но причину не записала — показывается «вопрос»: пустая строка скрыла бы ожидание."""
    _session(tmp_path, 101, 'sess-a', status='waiting', updated=NOW)
    _patch_table(monkeypatch, alive={101})
    assert live.claude_session_live_list()[0]['question'] == 'вопрос'


def test_list_drops_bg_shells_of_previous_launch(tmp_path, monkeypatch):
    """Фоновые команды прошлых запусков не считаются: номер живёт в транскрипте и после `/resume`."""
    _session(tmp_path, 101, 'sess-a', status='shell', updated=NOW)
    shells = {'1': {'desc': 'npm test', 'at': 1_000},
              '2': {'desc': 'pytest -q', 'at': 2_000},
              '3': {'desc': 'build.sh', 'at': 3_000}}
    _patch_table(monkeypatch, alive={101}, born=1_500, digest={'sess-a': {'shells': shells}})
    assert live.claude_session_live_list()[0]['shells'] == ['pytest -q', 'build.sh']


def test_list_custom_name_wins_and_labels_the_tab(tmp_path, monkeypatch):
    """Своё название (`t …`) сильнее заголовка Claude Code и подписывает вкладку терминала."""
    _session(tmp_path, 101, 'sess-a', status='busy', updated=NOW)
    panes = [_pane('dev:0.1', 101, title='✳ Claude Code', label='Старая шапка')]
    calls = _patch_table(monkeypatch, alive={101}, panes=panes, pane_of={101: 'dev:0.1'},
                         names={'pid:101': 'Своё название'})
    [row] = live.claude_session_live_list()
    assert row['title'] == 'Своё название' and row['pane'] == 'dev:0.1' and row['visible'] is True
    assert calls['labels'] == [('dev:0.1', 'Своё название')]


def test_list_tab_label_untouched_when_already_right(tmp_path, monkeypatch):
    """Шапка вкладки уже равна своему названию — tmux дёргать незачем."""
    _session(tmp_path, 101, 'sess-a', status='busy', updated=NOW)
    panes = [_pane('dev:0.1', 101, title='✳ Что-то', label='Своё название')]
    calls = _patch_table(monkeypatch, alive={101}, panes=panes, pane_of={101: 'dev:0.1'},
                         names={'sess-a': 'Своё название'})
    [row] = live.claude_session_live_list()
    assert row['title'] == 'Своё название' and calls['labels'] == []


def test_list_detached_tmux_session_is_hidden_not_visible(tmp_path, monkeypatch):
    """Вкладку закрыли: процесс жив, панели никто не показывает — строка скрытая, не видимая."""
    _session(tmp_path, 101, 'sess-a', status='busy', updated=NOW)
    panes = [_pane('dev:0.1', 101, attached=False)]
    _patch_table(monkeypatch, alive={101}, panes=panes, pane_of={101: 'dev:0.1'})
    [row] = live.claude_session_live_list()
    assert row['hidden'] is True and row['visible'] is False and row['host'] == ''


def test_list_nested_sdk_row_is_neither_visible_nor_hidden(tmp_path, monkeypatch):
    """Вложенный запуск живёт в панели хозяина — не строка: ни видимая, ни скрытая."""
    _session(tmp_path, 101, 'sess-sdk', status='busy', updated=NOW, entrypoint='sdk-py')
    _patch_table(monkeypatch, alive={101}, panes=[_pane('dev:0.1', 101)], pane_of={101: 'dev:0.1'})
    [row] = live.claude_session_live_list()
    assert row['visible'] is False and row['hidden'] is False


def test_list_bg_session_inherits_host_of_viewer_panel(tmp_path, monkeypatch):
    """Окно, смотрящее в фоновую, берёт её состояние; приложение — по панели самого окна."""
    _session(tmp_path, 101, 'win-1', status='idle', updated=NOW - 90)
    _session(tmp_path, 102, 'bg-1', status='busy', kind='bg', updated=NOW)
    panes = [_pane('dev:0.1', 101, title='✳ Ночной обход')]
    _patch_table(monkeypatch, alive={101, 102}, panes=panes, pane_of={101: 'dev:0.1', 102: ''},
                 digest={'win-1': {'title': 'Ночной обход'},
                         'bg-1': {'title': 'Ночной обход', 'tokens_in': 40, 'tokens_out': 7}})
    rows = {row['sessionId']: row for row in live.claude_session_live_list()}
    assert rows['win-1']['job'] == 'bg-1' and rows['win-1']['status'] == 'busy'
    assert rows['win-1']['updated'] == NOW and rows['win-1']['host'] == 'PyCharm'
    assert rows['bg-1']['visible'] is False, 'у фоновой терминала нет'


def test_list_ready_sees_only_panels_touched_recently(tmp_path, monkeypatch):
    """«На экране» та сессия tmux, куда реально смотрели: клиент без движения 20 с — не зритель."""
    _session(tmp_path, 101, 'sess-seen', status='idle', updated=NOW)
    _session(tmp_path, 102, 'sess-away', status='idle', updated=NOW)
    panes = [_pane('dev:0.1', 101, shown=True), _pane('away:0.1', 102, shown=True)]
    clients = [{'pid': 9, 'name': 'tty1', 'session': 'dev', 'activity': NOW - 5},
               {'pid': 8, 'name': 'tty2', 'session': 'away', 'activity': NOW - 3600}]
    calls = _patch_table(monkeypatch, alive={101, 102}, panes=panes, clients=clients,
                         pane_of={101: 'dev:0.1', 102: 'away:0.1'})
    live.claude_session_live_list()
    assert calls['shown'] == [{'dev:0.1'}]


def test_list_custom_name_of_bg_session_shows_in_viewer_row(tmp_path, monkeypatch):
    """Название, заданное в фоновой сессии, показывается и в окне, которое в неё смотрит."""
    _session(tmp_path, 101, 'win-1', status='idle', updated=NOW - 10)
    _session(tmp_path, 102, 'bg-1', status='busy', kind='bg', updated=NOW)
    panes = [_pane('dev:0.1', 101, title='✳ Ночной обход')]
    _patch_table(monkeypatch, alive={101, 102}, panes=panes, pane_of={101: 'dev:0.1'},
                 digest={'bg-1': {'title': 'Ночной обход'}}, names={'bg-1': 'Своё имя'})
    rows = {row['sessionId']: row for row in live.claude_session_live_list()}
    assert rows['win-1']['job'] == 'bg-1' and rows['win-1']['title'] == 'Своё имя'


@pytest.mark.xfail(strict=True, reason='BUG: цель читается до `_claude_session_live_viewers` '
                                       '(строка 124 передаёт всегда пустой ключ `job`), поэтому окно, '
                                       'смотрящее в фоновую сессию, выходит без её цели')
def test_list_shows_goal_of_bg_session_in_viewer_row(tmp_path, monkeypatch):
    """Окно, `/resume`нувшее фоновую, несёт её состояние — и цель фоновой тоже."""
    _session(tmp_path, 101, 'win-1', status='idle', updated=NOW - 10)
    _session(tmp_path, 102, 'bg-1', status='busy', kind='bg', updated=NOW)
    panes = [_pane('dev:0.1', 101, title='✳ Ночной обход')]
    _patch_table(monkeypatch, alive={101, 102}, panes=panes, pane_of={101: 'dev:0.1'},
                 digest={'win-1': {'title': 'Ночной обход'}, 'bg-1': {'title': 'Ночной обход'}},
                 goals={'bg-1': {'goal': 'дождаться отчёта', 'at': NOW}})
    rows = {row['sessionId']: row for row in live.claude_session_live_list()}
    assert rows['win-1']['job'] == 'bg-1'
    assert rows['win-1']['goal'] == {'goal': 'дождаться отчёта', 'at': NOW}


# ————— поиск сессии —————

def test_find_matches_prefix_and_prefers_visible_copy(monkeypatch):
    """Беседу открыли двумя процессами — берётся видимая копия: невидимая уводит чужую вкладку."""
    _patch_list(monkeypatch, [_row('sess-a1', 1, visible=False), _row('sess-a2', 2, visible=True),
                              _row('sess-b', 3, visible=True)])
    assert live.claude_session_live_find('sess-a')['pid'] == 2
    assert live.claude_session_live_find('sess-b')['pid'] == 3
    assert live.claude_session_live_find('') == {}
    assert live.claude_session_live_find('net-takogo') == {}


# ————— сироты —————

def test_orphans_count_hidden_copies_and_skip_untitled(monkeypatch):
    """Двойники одной беседы — одна строка с числом копий; пустая скрытая сессия — не строка."""
    _patch_orphans(monkeypatch)
    rows = [_row('dup-1', 1, hidden=True, visible=False, title='Двойник', cwd='/home/u/proj-a'),
            _row('dup-1', 2, hidden=True, visible=False, title='Двойник', cwd='/home/u/proj-a'),
            _row('quiet-1', 3, hidden=True, visible=False, title='', cwd='/home/u/proj-b')]
    [orphan] = live.claude_session_live_orphans(rows)
    assert orphan['owner'] == 'dup-1' and orphan['copies'] == 2 and orphan['state'] == 'скрыта'
    assert orphan['project'] == 'proj-a' and orphan['pid'] == 1


def test_orphans_skip_hidden_copy_that_a_visible_row_shows(monkeypatch):
    """Двойник виден через окно, смотрящее в ту же фоновую, — отдельной строки не нужно."""
    _patch_orphans(monkeypatch)
    rows = [_row('bg-1', 1, hidden=True, visible=False, title='Фоновая', cwd='/p/a'),
            _row('win-1', 2, visible=True, job='bg-1', title='Фоновая', cwd='/p/a')]
    assert live.claude_session_live_orphans(rows) == []


def test_orphans_add_agent_owners_hidden_or_closed(monkeypatch):
    """Хозяин субагентов без строки в таблице — строка «скрыта» или «закрыта» с его проектом."""
    _patch_orphans(monkeypatch, agents={'sess-hidden': [{'motor': 1}], 'sess-gone': [{'motor': 2}]},
                   transcript_cwd={'sess-gone': '/home/u/project-b/'})
    rows = [_row('sess-hidden', 1, cwd='/home/u/project-a', title='Что-то', visible=False)]
    out = {item['owner']: item for item in live.claude_session_live_orphans(rows)}
    assert out['sess-hidden']['state'] == 'скрыта' and out['sess-hidden']['project'] == 'project-a'
    assert out['sess-gone']['state'] == 'закрыта' and out['sess-gone']['project'] == 'project-b'
    assert out['sess-gone']['pid'] == 0 and out['sess-gone']['agents'] == [{'motor': 2}]


def test_orphans_title_prefers_custom_name_over_transcript(monkeypatch):
    """Скрытая сессия подписывается своим названием, иначе — заголовком транскрипта."""
    _patch_orphans(monkeypatch, agents={'sess-a': [], 'sess-b': []}, names={'sess-a': 'Своё имя'},
                   tokens={'sess-b': {'title': 'Заголовок транскрипта'}})
    out = {item['owner']: item for item in live.claude_session_live_orphans([])}
    assert out['sess-a']['title'] == 'Своё имя'
    assert out['sess-b']['title'] == 'Заголовок транскрипта'


def test_orphans_unowned_card_is_gray_row_sorted_after_projects(monkeypatch):
    """Мотор без хозяина — серая строка «ничей» с подписью задачи, после реальных проектов."""
    _patch_orphans(monkeypatch, agents={'card:zz': [{'name': 'Проверка заставы', 'motor': 4}],
                                        'sess-x': [{'motor': 1}]},
                   transcript_cwd={'sess-x': '/home/u/zeta/'})
    out = live.claude_session_live_orphans([])
    assert [item['owner'] for item in out] == ['sess-x', 'card:zz']
    assert out[1]['state'] == 'ничей' and out[1]['project'] == '—' and out[1]['pid'] == 0
    assert out[1]['title'] == 'Проверка заставы'


# ————— подставные —————

def _session(tmp_path, pid, session_id=None, **fields):
    """Файл сессии `~/.claude/sessions/<pid>.json` в том виде, как его держит Claude Code."""
    folder = tmp_path / '.claude' / 'sessions'
    folder.mkdir(parents=True, exist_ok=True)
    data = {'pid': pid, 'statusUpdatedAt': fields.pop('updated', NOW)}
    if session_id is not None:
        data['sessionId'] = session_id
    data.update(fields)
    (folder / f'{pid}.json').write_text(json.dumps(data), encoding='utf-8')


def _pane(target, pane_pid, attached=True, shown=False, title='', label=''):
    """Строка `tmux_panes()` — только те поля, которые читает таблица."""
    return {'pane_pid': pane_pid, 'target': target, 'session': target.split(':')[0],
            'window': '0', 'name': 'zsh', 'attached': attached, 'shown': shown,
            'title': title, 'label': label}


def _row(session_id, pid, **fields):
    """Строка таблицы, уже собранная `claude_session_live_list` (для поиска и скрытых)."""
    row = {'sessionId': session_id, 'pid': pid, 'cwd': '', 'title': '', 'job': '', 'hidden': False,
           'visible': True, 'status': 'idle', 'kind': '', 'pane': '', 'name': session_id[:8],
           'tokens_in': 0, 'tokens_out': 0, 'window_in': 0, 'window_out': 0, 'window_pct': None,
           'agents': [], 'updated': NOW}
    row.update(fields)
    return row


def _snapshot(tmp_path, session_id, resets_at, at=None):
    """Снимок `rate_limits` статусной строки — `~/.cache/claude-rate/<sessionId>.json`."""
    folder = tmp_path / '.cache' / 'claude-rate'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f'{session_id}.json').write_text(json.dumps(
        {'session_id': session_id, 'at': int(NOW if at is None else at),
         'rate_limits': {'five_hour': {'resets_at': int(resets_at)},
                         'seven_day': {'resets_at': int(resets_at)}}}), encoding='utf-8')


def _agents_cache(tmp_path, data=None):
    """Кэш субагентов `~/.cache/claude-session-agents.json`: записать (дано) или прочесть."""
    path = tmp_path / '.cache' / 'claude-session-agents.json'
    if data is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding='utf-8')
    return json.loads(path.read_text(encoding='utf-8'))


def _patch_board(monkeypatch, working=(), waiting=(), owners=None, asking=None):
    """Хост DSH: занятые моторы, очередь, хозяева карточек и вопросы человеку."""
    monkeypatch.setattr(live, 'dsh_board_motors_busy',
                        lambda: {'working': [dict(row) for row in working],
                                 'waiting': [dict(row) for row in waiting]})
    monkeypatch.setattr(live, 'dsh_session_asking', lambda sessions: dict(asking or {}))
    monkeypatch.setattr(live, 'dsh_wait_owner_of', lambda session: (owners or {}).get(session, ''))
    monkeypatch.setattr(live, 'dsh_saving_owner_of', lambda session: '')


def _patch_table(monkeypatch, *, alive=(), panes=(), clients=(), pane_of=None, digest=None,
                 agents=None, tools=None, goals=None, names=None, born=0.0, host='PyCharm'):
    """Внешняя механика таблицы — двойниками; файловые пути уже смотрят во временный `HOME`.

    Returns:
        `{'labels': […], 'shown': […]}` — вызовы `tmux_pane_label` и снятые множество «на экране».
    """
    calls = {'labels': [], 'shown': []}
    alive_pids = set(alive)
    real_exists = os.path.exists

    def exists(path):
        name = str(path)
        if name.startswith('/proc/'):
            head = name[len('/proc/'):].split('/')[0]
            return head.isdigit() and int(head) in alive_pids
        return real_exists(path)

    monkeypatch.setattr(live.os.path, 'exists', exists)
    monkeypatch.setattr(live, 'tmux_panes', lambda: list(panes))
    monkeypatch.setattr(live, 'tmux_clients', lambda: list(clients))
    monkeypatch.setattr(live, 'tmux_pane_of_pid', lambda pid, ps=None: (pane_of or {}).get(pid, ''))
    monkeypatch.setattr(live, 'tmux_pane_label', lambda target, label: calls['labels'].append((target, label)))
    monkeypatch.setattr(live, 'claude_session_tokens', lambda sessions: dict(digest or {}))
    monkeypatch.setattr(live, '_claude_session_live_agents', lambda: dict(agents or {}))
    monkeypatch.setattr(live, 'tool_usage_session_counts', lambda: dict(tools or {}))
    monkeypatch.setattr(live, 'claude_session_goal_get', _first_of(goals or {}, 'goal'))
    monkeypatch.setattr(live, 'claude_session_name_get', _first_of(names or {}, 'name'))
    monkeypatch.setattr(live, 'claude_session_host', lambda pid, tmux_session='', c=None: host)
    monkeypatch.setattr(live, 'proc_ps_ancestors', lambda pid, *a: [])
    monkeypatch.setattr(live, 'dsh_saving_calibrate', lambda owner=None, force=False: {})
    monkeypatch.setattr(live, '_claude_session_live_born', lambda pid: born)
    monkeypatch.setattr(live, 'claude_session_ready_mark',
                        lambda rows, shown: calls['shown'].append(set(shown)))
    return calls


def _first_of(store, field):
    """Двойник `claude_session_goal_get`/`claude_session_name_get`: значение по первому найденному ключу."""
    def read(*keys):
        for key in keys:
            row = store.get(key) if key else None
            if isinstance(row, dict) and (row.get(field) or not field):
                return row
            if isinstance(row, str) and row:
                return row
        return ''
    return read


def _patch_list(monkeypatch, rows):
    monkeypatch.setattr(live, 'claude_session_live_list', lambda: [dict(row) for row in rows])


def _patch_orphans(monkeypatch, agents=None, names=None, tokens=None, transcript_cwd=None):
    monkeypatch.setattr(live, '_claude_session_live_agents', lambda: dict(agents or {}))
    monkeypatch.setattr(live, 'claude_session_name_get', _first_of(names or {}, 'name'))
    monkeypatch.setattr(live, 'claude_session_tokens', lambda sessions: dict(tokens or {}))
    monkeypatch.setattr(live, 'claude_session_transcript_cwd',
                        lambda session_id: (transcript_cwd or {}).get(session_id, '/home/u/other'))
