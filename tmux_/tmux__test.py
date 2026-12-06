"""Тесты `tmux_`: разбор списка панелей, выбор клиента, аргументы команд tmux — офлайн.

Бинарь `tmux` не зовётся: `_tmux_run`/`_tmux_ok` и `shutil.which` внутри модуля подменены,
`proc_ps_ancestors` — двойник. Проверяется своя логика модуля: как разбираются строки
`list-panes`/`list-clients`, какой клиент выбирается `focus` и когда окно переезжает,
какой argv отдать `os.execvp` в `session_enter`.
"""
import subprocess
from types import SimpleNamespace

import tmux_.tmux_ as mod


def _fake(seen, result=''):
    """Обманка `_tmux_run`/`_tmux_ok`: пишет вызов в `seen`, отдаёт `result` (или по вызову)."""
    def call(*args):
        seen.append(list(args))
        return result(*args) if callable(result) else result
    return call


def _pane_row(pid='100', session='main', window='0', pane='1', name='zsh',
              attached='1', title='top', active='11', label=''):
    """Строка `tmux list-panes -a -F …` в том же порядке полей, что просит модуль."""
    return '\t'.join([pid, session, window, pane, name, attached, title, active, label])


def _client_row(pid='10', name='tty5', session='dev', activity='9'):
    return '\t'.join([pid, name, session, activity])


def _patch_tmux_present(monkeypatch):
    monkeypatch.setattr(mod, 'shutil', SimpleNamespace(which=lambda _: '/usr/bin/tmux'))


# ————— лист панелей —————

def test_panes_parse_row_fields(monkeypatch):
    """Активная панель подключённой сессии: поля разобраны, `target` собран, `shown` истинно."""
    _patch_tmux_present(monkeypatch)
    seen = []
    monkeypatch.setattr(mod, '_tmux_run', _fake(seen, _pane_row()))
    [row] = mod.tmux_panes()
    assert row == {'pane_pid': 100, 'target': 'main:0.1', 'session': 'main', 'window': '0',
                   'name': 'zsh', 'attached': True, 'title': 'top', 'shown': True, 'label': ''}
    assert seen[0][:2] == ['list-panes', '-a']


def test_panes_shown_requires_active_window_and_attached_session(monkeypatch):
    """`shown` — только панель активного окна сессии с клиентом; остальные — False."""
    _patch_tmux_present(monkeypatch)
    cases = [
        # active(pane+window), attached, ожидаемый shown
        ('11', '1', True),    # панель активного окна, сессию кто-то показывает
        ('11', '0', False),   # всё активно, но клиентов нет — на экране ни у кого
        ('10', '1', False),   # панель активна в неактивном окне
        ('01', '1', False),   # окно активно, но это не та панель
    ]
    for i, (active, attached, shown) in enumerate(cases):
        monkeypatch.setattr(mod, '_tmux_run',
                            _fake([], _pane_row(active=active, attached=attached)))
        [row] = mod.tmux_panes()
        assert row['shown'] is shown, (active, attached)
        assert row['attached'] is (attached not in ('', '0')), i


def test_panes_skips_malformed_lines(monkeypatch):
    """Мусор и строки не из нашего формата не попадают в список и не валят разбор."""
    _patch_tmux_present(monkeypatch)
    junk = '\n'.join(['no tabs here',
                      '123\tmain',                        # мало полей
                      'abc\tmain\t0\t1\tzsh\t1\tx\t11\t',  # pid не число
                      _pane_row(pid='55', session='other')])
    monkeypatch.setattr(mod, '_tmux_run', _fake([], junk))
    rows = mod.tmux_panes()
    assert [row['pane_pid'] for row in rows] == [55]


def test_panes_empty_when_tmux_binary_missing(monkeypatch):
    """tmux не установлен — пустой список, и сервер не дёргается вовсе."""
    monkeypatch.setattr(mod, 'shutil', SimpleNamespace(which=lambda _: None))

    def _boom(*args):
        raise AssertionError('без бинаря tmux звать нельзя')

    monkeypatch.setattr(mod, '_tmux_run', _boom)
    assert mod.tmux_panes() == []


# ————— панель и процесс —————

def test_pane_of_pid_matches_pane_pid_itself(monkeypatch):
    """PID процесса панели — её и есть; поиск по предкам идёт с ограничением глубины."""
    seen = []
    monkeypatch.setattr(mod, 'proc_ps_ancestors', _fake(seen, []))
    panes = [{'pane_pid': 42, 'target': 'main:0.0'}]
    assert mod.tmux_pane_of_pid(42, panes) == 'main:0.0'
    assert seen[0] == [42, mod.TMUX_PARENT_DEPTH]


def test_pane_of_pid_walks_up_to_ancestor(monkeypatch):
    """Программа в панели — потомок `pane_pid`: панель находится по родителю."""
    monkeypatch.setattr(mod, 'proc_ps_ancestors', _fake([], [77, 5]))
    panes = [{'pane_pid': 77, 'target': 'dev:2.0'}]
    assert mod.tmux_pane_of_pid(42, panes) == 'dev:2.0'


def test_pane_of_pid_empty_when_outside_tmux(monkeypatch):
    """Ни сам pid, ни предки не панели — пустая строка, не исключение."""
    monkeypatch.setattr(mod, 'proc_ps_ancestors', _fake([], [999, 1]))
    assert mod.tmux_pane_of_pid(42, [{'pane_pid': 77, 'target': 'dev:2.0'}]) == ''


def test_pane_of_pid_fetches_panes_when_not_passed(monkeypatch):
    """Без готового списка панели снимаются с сервера; pid строкой тоже работает."""
    _patch_tmux_present(monkeypatch)
    monkeypatch.setattr(mod, '_tmux_run', _fake([], _pane_row()))
    monkeypatch.setattr(mod, 'proc_ps_ancestors', _fake([], []))
    assert mod.tmux_pane_of_pid('100') == 'main:0.1'


# ————— клиенты —————

def test_clients_sorted_freshest_first(monkeypatch):
    """Свежие по активности сверху: разбор четырёх полей и порядок по `activity` вниз."""
    monkeypatch.setattr(mod, '_tmux_run',
                       _fake([], _client_row(pid='1', activity='5') + '\n'
                                + _client_row(pid='2', name='tty7', session='main', activity='9')))
    rows = mod.tmux_clients()
    assert [(r['pid'], r['name'], r['session'], r['activity']) for r in rows] == \
        [(2, 'tty7', 'main', 9), (1, 'tty5', 'dev', 5)]


def test_clients_bad_activity_and_malformed_rows(monkeypatch):
    """Не-число в activity — нуль; битые строки мимо; сервер молчит — пустой список."""
    monkeypatch.setattr(mod, '_tmux_run',
                       _fake([], 'junk line\n' + _client_row(pid='7', activity='nan')))
    [row] = mod.tmux_clients()
    assert row == {'pid': 7, 'name': 'tty5', 'session': 'dev', 'activity': 0}
    monkeypatch.setattr(mod, '_tmux_run', _fake([], ''))
    assert mod.tmux_clients() == []


# ————— focus: выбор клиента и переезд окна —————

def test_focus_switches_client_already_showing_session(monkeypatch):
    """Клиент, показывающий сессию цели, переводится на её окно и панель; ответ — True."""
    monkeypatch.setattr(mod, 'tmux_clients', lambda: [{'pid': 1, 'name': 't1', 'session': 'main',
                                                       'activity': 9}])
    seen = []
    monkeypatch.setattr(mod, '_tmux_ok', _fake(seen, True))
    assert mod.tmux_focus('main:1.2') is True
    assert seen == [['switch-client', '-c', 't1', '-t', 'main:1'],
                    ['select-window', '-t', 'main:1'],
                    ['select-pane', '-t', 'main:1.2']]


def test_focus_without_any_client_selects_locally_and_says_false(monkeypatch):
    """Клиентов нет — окно и панель всё равно выбираются (подключившийся увидит), но False."""
    monkeypatch.setattr(mod, 'tmux_clients', lambda: [])
    seen = []
    monkeypatch.setattr(mod, '_tmux_ok', _fake(seen, True))
    assert mod.tmux_focus('main:1.0') is False
    assert seen == [['select-window', '-t', 'main:1'], ['select-pane', '-t', 'main:1.0']]


def test_focus_steal_false_leaves_foreign_client_untouched(monkeypatch):
    """`steal=False` — чужую вкладку не переключаем: без `switch-client`, ответ False."""
    monkeypatch.setattr(mod, 'tmux_clients', lambda: [{'pid': 1, 'name': 't1', 'session': 'dev',
                                                       'activity': 9}])
    seen = []
    monkeypatch.setattr(mod, '_tmux_ok', _fake(seen, True))
    assert mod.tmux_focus('main:1.0', steal=False) is False
    assert [call[0] for call in seen] == ['select-window', 'select-pane']


def test_focus_steal_true_falls_back_to_recent_client(monkeypatch):
    """Сессию цели никто не показывает — на неё переводят самого свежего клиента."""
    monkeypatch.setattr(mod, 'tmux_clients', lambda: [{'pid': 1, 'name': 't9', 'session': 'dev',
                                                       'activity': 1}])
    seen = []
    monkeypatch.setattr(mod, '_tmux_ok', _fake(seen, True))
    assert mod.tmux_focus('main:0.0') is True
    assert seen[0] == ['switch-client', '-c', 't9', '-t', 'main:0']


def test_focus_named_client_in_other_session_moves_window(monkeypatch):
    """Кликнувшая вкладка в своей сессии — окно цели переезжает к ней, вкладка цела."""
    monkeypatch.setattr(mod, 'tmux_clients', lambda: [{'pid': 1, 'name': 'tty5', 'session': 'dev',
                                                       'activity': 5}])
    monkeypatch.setattr(mod, '_tmux_run', _fake([], lambda *a: {'#{window_id}': '@3',
                                                                '#{pane_id}': '%7'}[a[-1]]))
    seen = []
    monkeypatch.setattr(mod, '_tmux_ok', _fake(seen, True))
    assert mod.tmux_focus('main:2.1', client='tty5') is True
    assert seen == [['move-window', '-s', '@3', '-t', 'dev:'],
                    ['select-window', '-t', '@3'],
                    ['select-pane', '-t', '%7']]
    assert all(call[0] != 'switch-client' for call in seen)


def test_focus_named_client_without_target_window_just_switches(monkeypatch):
    """Цель не читается (панель исчезла) — переезда нет, но клиент на сессию переводится."""
    monkeypatch.setattr(mod, 'tmux_clients', lambda: [{'pid': 1, 'name': 'tty5', 'session': 'dev',
                                                       'activity': 5}])
    monkeypatch.setattr(mod, '_tmux_run', _fake([], ''))
    seen = []
    monkeypatch.setattr(mod, '_tmux_ok', _fake(seen, True))
    assert mod.tmux_focus('main:2.1', client='tty5') is True
    assert [call[0] for call in seen] == ['switch-client', 'select-window', 'select-pane']


def test_focus_unknown_client_name_falls_back_to_recent(monkeypatch):
    """Имя вкладки не нашлось — переключаем самого свежего, а не молчим."""
    monkeypatch.setattr(mod, 'tmux_clients', lambda: [{'pid': 1, 'name': 't1', 'session': 'dev',
                                                       'activity': 2}])
    seen = []
    monkeypatch.setattr(mod, '_tmux_ok', _fake(seen, True))
    assert mod.tmux_focus('main:0.0', client='ttyX') is True
    assert seen[0] == ['switch-client', '-c', 't1', '-t', 'main:0']


# ————— запуск программ и сессии —————

def test_window_new_builds_args_with_and_without_name(monkeypatch):
    """Окно: `-t СЕССИЯ:` и `-c` всегда; `-n` — только когда имя назвали."""
    seen = []
    monkeypatch.setattr(mod, '_tmux_ok', _fake(seen, True))
    assert mod.tmux_window_new('main', '/srv', ['bash', '-ic', 'claude'], name='nm') is True
    assert mod.tmux_window_new('main', '/srv', ['top']) is True
    assert seen == [
        ['new-window', '-t', 'main:', '-c', '/srv', '-n', 'nm', 'bash', '-ic', 'claude'],
        ['new-window', '-t', 'main:', '-c', '/srv', 'top'],
    ]


def test_session_new_runs_detached_named_session(monkeypatch):
    """Сессия — в фоне (`-d`), со своим именем и рабочей папкой."""
    seen = []
    monkeypatch.setattr(mod, '_tmux_ok', _fake(seen, True))
    assert mod.tmux_session_new('job', '/srv', ['bash']) is True
    assert seen == [['new-session', '-d', '-s', 'job', '-c', '/srv', 'bash']]


def test_sessions_splits_names_or_empty(monkeypatch):
    """Имена сессий из вывода; сервер не отвечает — пустой список."""
    monkeypatch.setattr(mod, '_tmux_run', _fake([], 'main\ndev\n'))
    assert mod.tmux_sessions() == ['main', 'dev']
    monkeypatch.setattr(mod, '_tmux_run', _fake([], ''))
    assert mod.tmux_sessions() == []


def test_pane_title_strips_output(monkeypatch):
    """Заголовок панели — как его поставила программа, с обрезкой пробелов."""
    seen = []
    monkeypatch.setattr(mod, '_tmux_run', _fake(seen, '  ✳ job  \n'))
    assert mod.tmux_pane_title('main:0.1') == '✳ job'
    assert seen[0] == ['display-message', '-p', '-t', 'main:0.1', '#{pane_title}']


def test_pane_label_sets_option_and_clears_it(monkeypatch):
    """Своё название — в опцию `@claude_name`; пусто — опция снимается (`-u`)."""
    seen = []
    monkeypatch.setattr(mod, '_tmux_ok', _fake(seen, True))
    assert mod.tmux_pane_label('main:0.1', 'build') is True
    mod.tmux_pane_label('main:0.1', '')
    assert seen == [
        ['set-option', '-p', '-t', 'main:0.1', '@claude_name', 'build'],
        ['set-option', '-p', '-u', '-t', 'main:0.1', '@claude_name'],
    ]


def test_pane_kill_targets_pane(monkeypatch):
    """Закрытие панели — `kill-pane` ровно по цели, без лишних флагов."""
    seen = []
    monkeypatch.setattr(mod, '_tmux_ok', _fake(seen, True))
    assert mod.tmux_pane_kill('main:0.1') is True
    assert seen == [['kill-pane', '-t', 'main:0.1']]


def test_enter_free_session_adds_window_and_attaches(monkeypatch):
    """Свободная сессия — программа становится её окном, терминал подключается к ней."""
    monkeypatch.setattr(mod, '_tmux_run', _fake([], 'job\n'))
    monkeypatch.setattr(mod, 'tmux_clients', lambda: [{'pid': 1, 'name': 't1', 'session': 'other',
                                                       'activity': 1}])
    seen = []
    monkeypatch.setattr(mod, '_tmux_ok', _fake(seen, True))
    argv = mod.tmux_session_enter('job', '/srv', ['bash'], name='nm')
    assert argv == ['tmux', 'attach', '-t', 'job']
    assert seen == [['new-window', '-t', 'job:', '-c', '/srv', '-n', 'nm', 'bash']]


def test_enter_missing_base_creates_session_with_command(monkeypatch):
    """Сессии нет — она заводится прямо этой командой; без имени — без `-n`."""
    monkeypatch.setattr(mod, '_tmux_run', _fake([], ''))
    monkeypatch.setattr(mod, 'tmux_clients', lambda: [])
    seen = []
    monkeypatch.setattr(mod, '_tmux_ok', _fake(seen, True))
    assert mod.tmux_session_enter('job', '/srv', ['bash', '-ic', 'claude']) == \
        ['tmux', 'new-session', '-s', 'job', '-c', '/srv', 'bash', '-ic', 'claude']
    assert seen == []


def test_enter_shown_base_increments_to_free_name(monkeypatch):
    """Базу показывает другой терминал — заводим свою `job-3`, а не зеркало; окно не добавляем."""
    monkeypatch.setattr(mod, '_tmux_run', _fake([], 'job\njob-2\nother\n'))
    monkeypatch.setattr(mod, 'tmux_clients', lambda: [{'pid': 1, 'name': 't1', 'session': 'job',
                                                       'activity': 1}])
    seen = []
    monkeypatch.setattr(mod, '_tmux_ok', _fake(seen, True))
    assert mod.tmux_session_enter('job', '/srv', ['bash']) == \
        ['tmux', 'new-session', '-s', 'job-3', '-c', '/srv', 'bash']
    assert all(call[0] != 'new-window' for call in seen)


# ————— механика вызовов tmux —————

def test_run_and_ok_swallown_os_error(monkeypatch):
    """tmux-бинарь не запустился (нет файла, таймаут) — пустой вывод/False, не исключение."""
    def _raise(argv, **kwargs):
        raise OSError('no such file')

    monkeypatch.setattr(mod, 'subprocess',
                        SimpleNamespace(run=_raise, TimeoutExpired=subprocess.TimeoutExpired))
    assert mod._tmux_run('list-sessions') == ''
    assert mod._tmux_ok('kill-pane', '-t', 'main:0.0') is False

    def _timeout(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 5)

    monkeypatch.setattr(mod, 'subprocess',
                        SimpleNamespace(run=_timeout, TimeoutExpired=subprocess.TimeoutExpired))
    assert mod._tmux_run('list-sessions') == ''
    assert mod._tmux_ok('list-sessions') is False


def test_ok_follows_exit_code_run_returns_stdout(monkeypatch):
    """Успех команды — нулевой код возврата; вывод — stdout без похода в stderr."""
    calls = []

    def _run(argv, **kwargs):
        calls.append(list(argv))
        code = 0 if argv[-1] == 'ok' else 1
        return subprocess.CompletedProcess(argv, code, 'out\n', 'err\n')

    monkeypatch.setattr(mod, 'subprocess',
                        SimpleNamespace(run=_run, TimeoutExpired=subprocess.TimeoutExpired))
    assert mod._tmux_ok('tmux-probe', 'ok') is True
    assert mod._tmux_ok('tmux-probe', 'fail') is False
    assert mod._tmux_run('list-sessions') == 'out\n'
    assert calls[0] == ['tmux', 'tmux-probe', 'ok']
