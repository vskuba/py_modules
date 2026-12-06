"""Тесты командной строки `dsh_board`: разбор аргументов, строки вывода, коды выхода.

Хост, git и диск не трогаются: функции слоя подменены в namespace этого модуля, файлы —
только в `tmp_path`. Основной вес — чистой механике: как режутся подписи и складывается
строка статусной строки «DSH N/M: …», какой код выхода получает оркестратор за годный
ответ, полумысль, мёртвый круг и ожидание.
"""
import io
import json
import os
import re
import sys
from types import SimpleNamespace

import pytest

from dsh_ import dsh_board_cli
from dsh_.dsh_api import DSH_API_ADDR_DEFAULT, DshApiError
from dsh_.dsh_board import DSH_BOARD_BRIEF_ASK, DSH_BOARD_CONTINUE_TEXT, DshBoardDead, \
    DshBoardError, DshBoardPending
from dsh_.dsh_board_cli import dsh_board_cli_main
from dsh_.dsh_motor_badge import DSH_MOTOR_BADGE_ASK, dsh_motor_badge
from dsh_.dsh_working_log import dsh_working_log_link
from dsh_.dsh_wait import dsh_wait_key


@pytest.fixture
def spy(tmp_path, monkeypatch):
    """`HOME`/`DSH_HOME` в tmp, чужих владельцев окружения нет, метаданные копии — пустые."""
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    monkeypatch.setenv('DSH_HOME', str(tmp_path / 'dsh-home'))
    monkeypatch.delenv('CLAUDE_CODE_SESSION_ID', raising=False)
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_worktree_row', lambda session: {})
    return tmp_path


def _parse(argv):
    return dsh_board_cli._parser('dsh-board').parse_args(argv)


# ── разбор аргументов и коды выхода main ──

def test_no_command_prints_help_and_exits_2(capsys):
    """Без подкоманды — help в stdout и код 2: скрипт не должен молча «успеть»."""
    assert dsh_board_cli_main([]) == 2
    assert 'usage' in capsys.readouterr().out


def test_sessions_text_and_json_flag_anywhere(capsys, spy, monkeypatch):
    """`sessions`: бегущая карточка с `▶`, пустой заголовок — `—`; `--json` и до, и после."""
    rows = [{'session': 'a', 'title': 'Разбор', 'cwd': '/x', 'running': True},
            {'session': 'b', 'title': '', 'cwd': '/y', 'running': False}]
    seen = []
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_sessions',
                        lambda all_, base=None: seen.append(base) or rows)
    assert dsh_board_cli_main(['sessions']) == 0
    assert capsys.readouterr().out == '▶ a  Разбор  [/x]\n· b  —  [/y]\n'
    outs = []
    for argv in (['--json', 'sessions'], ['sessions', '--json']):
        assert dsh_board_cli_main(argv) == 0
        outs.append(capsys.readouterr().out)
    assert json.loads(outs[0]) == rows == json.loads(outs[1])
    assert seen == [DSH_API_ADDR_DEFAULT] * 3    # base не назван — адрес по умолчанию, не заглушка


def test_sessions_empty_says_so(capsys, spy, monkeypatch):
    """Ни живой карточки — внятная строка, не пустой вывод с кодом 0."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_sessions', lambda all_, base=None: [])
    assert dsh_board_cli_main(['sessions']) == 0
    assert capsys.readouterr().out == 'живых карточек нет\n'


def test_error_kinds_split_into_exit_codes(capsys, spy, monkeypatch):
    """Мёртвый круг — 4 с 💀 в stdout, «ещё работает» — 0 с ⏳, ordinary error — 1 в stderr."""
    def boom(exc):
        def fake(all_, base=None):
            raise exc
        return fake

    monkeypatch.setattr(dsh_board_cli, 'dsh_board_sessions', boom(DshBoardDead('круг мёртв', 's-1')))
    assert dsh_board_cli_main(['sessions']) == 4
    out = capsys.readouterr()
    assert '💀 круг мёртв' in out.out and out.err == ''

    monkeypatch.setattr(dsh_board_cli, 'dsh_board_sessions', boom(DshBoardPending('ждёт')))
    assert dsh_board_cli_main(['sessions']) == 0
    assert '⏳ ждёт' in capsys.readouterr().out

    for exc in (DshBoardError('хост молчит'), DshApiError('нет коннекта'), ValueError('криво')):
        monkeypatch.setattr(dsh_board_cli, 'dsh_board_sessions', boom(exc))
        assert dsh_board_cli_main(['sessions']) == 1
        captured = capsys.readouterr()
        assert str(exc) in captured.err and captured.out == ''


def test_bad_flag_is_usage_error(capsys):
    """Неизвестный флаг — код 2 argparse, а не 1: это ошибка разбора, не исполнения."""
    with pytest.raises(SystemExit) as stop:
        dsh_board_cli_main(['sessions', '--nope'])
    assert stop.value.code == 2


def test_choices_are_closed_sets(capsys):
    """Режим и число моторов — из замкнутого списка; за ним — usage-ошибка, а не запись."""
    for argv in (['mode', 'turbo'], ['motors', 'gx10-1/Qwen', '5']):
        with pytest.raises(SystemExit) as stop:
            dsh_board_cli_main(argv)
        assert stop.value.code == 2


# ── хелперы разбора и строки статусной строки ──

def test_short_label_and_human_span_and_clock():
    """Подпись режется по бюджету со «…»; длительность — по-человечески; часы — `дд.мм чч:чч`."""
    assert dsh_board_cli._short('ровно', 10) == 'ровно'
    assert dsh_board_cli._short('длинная подпись задачи', 10) == 'длинная п…'
    assert dsh_board_cli._short('  сжимаем   пробелы \n', 30) == 'сжимаем пробелы'
    assert dsh_board_cli._span(48) == '48 с'
    assert dsh_board_cli._span(89) == '89 с'
    assert dsh_board_cli._span(2460) == '41 мин'
    assert dsh_board_cli._span(24480) == '6,8 ч'
    assert re.fullmatch(r'\d{2}\.\d{2} \d{2}:\d{2}', dsh_board_cli._clock(1700000000000))
    assert dsh_board_cli._clock(0) == '—'
    assert dsh_wait_key('sess-1-g2') == 'sess-1' and dsh_wait_key('sess-1') == 'sess-1'


def test_card_note_names_branch_and_worktree_state(tmp_path, monkeypatch):
    """Карточка с копией — со своей веткой; круг, оборванный в копии, — с её состоянием."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_worktree_row', lambda session: {'branch': 'br-1'})
    assert dsh_board_cli._card_note('s-1') == 'карточка s-1 — ветка br-1'

    monkeypatch.setattr(dsh_board_cli, 'dsh_board_worktree_row', lambda session: {'path': '/wt'})
    monkeypatch.setattr(dsh_board_cli, 'dsh_worktree_dirt', lambda path: ['a.py', 'b.py'])
    assert dsh_board_cli._worktree_note('s-1') == \
        '\nв копии /wt: незакоммиченных файлов: 2 — круг мог недоработать их'

    def dirty_error(path):
        raise OSError('нет git')
    monkeypatch.setattr(dsh_board_cli, 'dsh_worktree_dirt', dirty_error)
    assert dsh_board_cli._worktree_note('s-1') == '\nв копии /wt — состояние непонятно, посмотри сам'

    monkeypatch.setattr(dsh_board_cli, 'dsh_worktree_dirt', lambda path: [])
    assert dsh_board_cli._worktree_note('s-1') == '\nкопия /wt чиста — круг оборвался до правок'

    monkeypatch.setattr(dsh_board_cli, 'dsh_board_worktree_row', lambda session: {})
    assert dsh_board_cli._worktree_note('s-1') == ''


# ── строки ответов: wait / fanout / collect ──

def test_wait_line_each_state_its_own_hint():
    """Ответ, мёртвый круг, пустая реплика и полумысль — каждая со своей подсказкой дальше."""
    row = {'session': 's', 'title': 'T', 'brief': 'ok', 'out': '/o', 'incomplete': False}
    assert dsh_board_cli._wait_line(row) == '🤖 T — s\nok\n(полный ответ: /o)'
    assert dsh_board_cli._wait_line(dict(row, title='')).startswith('🤖 карточка — s\n')

    dead = dsh_board_cli._wait_line({'session': 's', 'title': '', 'dead': True})
    assert dead == '💀 карточка — s — круг оборвался, ответа не будет: dsh-board revive'

    empty = dsh_board_cli._wait_line({'session': 's', 'title': '', 'empty': True})
    assert empty == '💤 карточка — s — круг кончился без текста, читать нечего: dsh-board history s'

    half = dsh_board_cli._wait_line(dict(row, incomplete=True, reason='нет SUMMARY'))
    assert half.startswith('⚠ T — ответ без SUMMARY') and '(полный ответ: /o)' in half


def test_fanout_text_state_of_each_task():
    """Живая задача — не ошибка; ответ — с выжимкой и файлом; правки без копии — под ⚠."""
    row = {'session': 's1', 'error': ''}
    assert dsh_board_cli._fanout_text([dict(row, pending=True)]) == \
        '#1 s1  ⏳ ещё работает — не ошибка; ответ придёт сам ' \
        '(`dsh-board wait` / `inbox` / `collect <каталог>`)'
    assert dsh_board_cli._fanout_text([dict(row, error='нет карточки')]) == '#1 s1  ✗ нет карточки'
    text = dsh_board_cli._fanout_text([dict(row, brief='ок', out='/o', touched='⚠ тронуты: 2 файла')])
    assert text == '#1 s1\nок\n(полный ответ: /o)\n⚠ тронуты: 2 файла'
    assert dsh_board_cli._fanout_text([{'session': 's1', 'error': '',
                                        'incomplete': True, 'answer': 'полумысль'}]) == \
        '#1 s1\n⚠ s1 — ответ без SUMMARY, похоже ход оборван на полумысли: ' \
        f'dsh-board ask s1 "{DSH_BOARD_CONTINUE_TEXT}"\nполумысль'


def test_collect_text_reads_saved_answers(tmp_path):
    """Журнал раздачи: готовые — с выжимкой из файла, бегущие — многоточием, пустые — пусто."""
    done = tmp_path / '1.md'
    done.write_text('SUMMARY: готово\n\nдетали', encoding='utf-8')
    assert dsh_board_cli._collect_text([]) == 'журнала раздачи нет'
    lines = dsh_board_cli._collect_text([
        {'index': 1, 'state': 'done', 'session': 's1', 'title': 'T', 'out': str(done)},
        {'index': 2, 'state': 'error', 'session': '', 'title': '', 'error': 'упала'},
        {'index': 3, 'state': 'running', 'session': 's3', 'title': ''},
        {'index': 4, 'state': 'weird', 'session': '', 'title': 'x'},
    ])
    assert lines == ('✓ #1 s1 — T\nготово\n(полный ответ: ' + str(done) + ')'
                     + '\n✗ #2 —\n… #3 s3\n? #4 — — x')


def test_incomplete_note_names_the_fix():
    """Подсказка при полумысли — команда допроса карточки с готовым текстом промпта."""
    plain = dsh_board_cli._incomplete_note('задача', 's-1')
    assert 'ответ без SUMMARY' in plain and f'dsh-board ask s-1 "{DSH_BOARD_CONTINUE_TEXT}"' in plain
    cut = dsh_board_cli._incomplete_note('задача', 's-1', 'обрван на ":"')
    assert 'ответ оборван на ":"' in cut and f'dsh-board ask s-1 "{DSH_BOARD_CONTINUE_TEXT}"' in cut


def test_incomplete_exit_grabs_the_orchestrator():
    """Партия с оборванным ответом — код 5, годная — прежний код: оркестратор не проглядит молча."""
    assert dsh_board_cli._incomplete_exit([{'incomplete': 'нет SUMMARY'}]) == 5
    assert dsh_board_cli._incomplete_exit([{}, {'incomplete': ''}], 3) == 3


def test_answer_text_prefers_saved_file():
    """С файлом — в вывод выжимка и путь, без него — весь ответ целиком."""
    row = {'session': 's', 'incomplete': False, 'brief': 'итог', 'out': '/x/1.md'}
    assert dsh_board_cli._answer_text(row) == 'итог\n(полный ответ: /x/1.md)'
    assert dsh_board_cli._answer_text({'session': 's', 'incomplete': False,
                                       'answer': 'полный'}) == 'полный'
    half = dsh_board_cli._answer_text({'session': 's', 'incomplete': True, 'reason': 'нет SUMMARY',
                                       'brief': 'обрывок', 'out': '/o'})
    assert half.startswith('⚠ s —') and half.endswith('обрывок\n(полный ответ: /o)')


def test_answer_row_folds_answer_into_out_and_brief(tmp_path):
    """`--out`: полный ответ — в файл (директорию создаёт сам), в строке — итог и путь."""
    out = tmp_path / 'sub' / 'answer.md'
    prompt = 'сделай\n' + DSH_BOARD_BRIEF_ASK
    row = dsh_board_cli._answer_row(SimpleNamespace(out=str(out)), 's-1',
                                    'SUMMARY: готово\n\nподробности', prompt)
    assert row['brief'] == 'готово' and 'incomplete' not in row
    assert row['out'] == str(out) and out.read_text(encoding='utf-8').startswith('SUMMARY: готово')

    row = dsh_board_cli._answer_row(SimpleNamespace(), 's-1', 'SUMMARY: ок\n\nДальше:', prompt)
    assert row['incomplete'] is True and row['reason'] == 'обрван на ":"'

    row = dsh_board_cli._answer_row(SimpleNamespace(), 's-1', 'Let me re-read `x`:', prompt)
    assert row['incomplete'] is True and row['reason'] == 'нет SUMMARY'

    row = dsh_board_cli._answer_row(SimpleNamespace(out=str(out)), 's-1', '', prompt)
    assert row == {'session': 's-1', 'answer': ''}


def test_answer_exit_and_text(tmp_path, capsys):
    """`_answer_exit`: годный ответ — 0, полумысль по промпту с форматом — 5, подсказка в выводе."""
    assert dsh_board_cli._answer_exit(SimpleNamespace(json=False), 's', 'ответ', '',
                                      lambda v: v['answer']) == 0
    assert 'ответ' in capsys.readouterr().out
    code = dsh_board_cli._answer_exit(SimpleNamespace(json=False), 's', 'полумысль',
                                      'т' + DSH_BOARD_BRIEF_ASK, dsh_board_cli._answer_text)
    assert code == 5
    assert f'dsh-board ask s "{DSH_BOARD_CONTINUE_TEXT}"' in capsys.readouterr().out


# ── статусная строка и рабочие строки ──

def test_eta_note_only_with_elapsed_and_human_span():
    """Пометка `--eta` появляется только с `elapsed`; без замера — «--timeout» по текущему круг."""
    assert dsh_board_cli._eta_note({'running': True}) == ''
    assert dsh_board_cli._eta_note({'running': False, 'elapsed': 5}) == '   круг не идёт'
    text = dsh_board_cli._eta_note({'running': True, 'elapsed': 48, 'typical': 120, 'suggest': 90.0})
    assert text == '   круг идёт 48 с, обычно 2 мин, --timeout 90.0'
    assert dsh_board_cli._eta_note({'running': True, 'elapsed': 40, 'typical': 0,
                                    'suggest': 90.0}) == \
        '   круг идёт 40 с, готовых кругов ещё не было, --timeout 90.0'


def _row(motor, session='sess', title='title', goal=None):
    return {'motor': motor, 'session': session, 'title': title, 'goal': goal}


def test_working_text_multiline_and_eta_note():
    """Работа руками — без цели; строка `--eta` не ломает прежнюю."""
    assert dsh_board_cli._working_text([]) == 'никто не работает'
    assert dsh_board_cli._working_text([_row('3', title='заголовок', goal='цель')]) == \
        'мотор 3  заголовок  — цель'
    assert dsh_board_cli._working_text([_row('1', title='T')]) == 'мотор 1  T  — работа руками'
    assert dsh_board_cli._working_text([dict(_row('1', title='T'), running=True, elapsed=5,
                                             typical=0, suggest=90.0)]) == \
        'мотор 1  T  — работа руками   круг идёт 5 с, готовых кругов ещё не было, --timeout 90.0'


def test_working_line_idle_busy_and_label_budget():
    """`DSH 0/4` в простое, `DSH 1/4 +2: …` в работе; подписи делят бюджет поровну."""
    assert dsh_board_cli._working_line({'working': [], 'capacity': 4}) == 'DSH 0/4'
    line = dsh_board_cli._working_line({'working': [_row('1', goal='цель')], 'capacity': 4})
    assert line == f'DSH 1/4: {dsh_motor_badge(1)} цель'
    line = dsh_board_cli._working_line({'working': [_row('1', goal='цель')], 'capacity': 4,
                                        'queued': 2})
    assert line.startswith('DSH 1/4 +2: ')
    assert ' +: ' not in line

    rows = [_row(str(index), session=f's{index}', goal=f'g{index}-' + 'д' * 40)
            for index in range(1, 11)]
    line = dsh_board_cli._working_line({'working': rows, 'capacity': 10})
    limit = max(dsh_board_cli.DSH_BOARD_LINE_LABEL_MIN,
                min(dsh_board_cli.DSH_BOARD_LINE_LABEL_MAX,
                    dsh_board_cli.DSH_BOARD_LINE_LABELS // len(rows)))
    expected = 'DSH 10/10: ' + ' · '.join(
        f'{dsh_motor_badge(row["motor"])} {dsh_board_cli._short(row["goal"], limit)}'
        for row in sorted(rows, key=lambda row: str(row['motor'])))
    assert line == expected and '…' in line
    assert line.index('g1-') < line.index('g10-') < line.index('g2-')   # порядок по моторам


def test_working_line_ask_badge_saving_and_links():
    """Знак «?» у ждущего человека, бейдж экономии, ссылки OSC 8 на файлы ответов."""
    status = {'working': [_row('1', session='aaaa-bbbb', title='')], 'capacity': 1,
              'asking': {'aaaa-bbbb': True}}
    line = dsh_board_cli._working_line(status)
    assert line == f'DSH 1/1: {dsh_motor_badge(1)} {DSH_MOTOR_BADGE_ASK} aaaa-bbbb'

    line = dsh_board_cli._working_line({'working': [_row('1', session='s-1')],
                                        'capacity': 4, 'saving': '(-5%)'})
    assert line.startswith('DSH 1/4 (-5%): ')

    line = dsh_board_cli._working_line({'working': [_row('2', session='aaaa-bbbb-1', title='')],
                                        'capacity': 4, 'links': {'aaaa-bbbb-1': '/x/s-1.md'}})
    assert line == f'DSH 1/4: {dsh_motor_badge(2)} ' + dsh_working_log_link('/x/s-1.md',
                                                                            'aaaa-bbbb-1')


def test_working_line_through_cli_with_saving(capsys, spy, monkeypatch):
    """CLI `working --line`: очередь «+N», экономия и ждущие «?» — из слоя, одной строкой."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_motors_busy',
                        lambda *, base=None: {'working': [_row('1', session='aaaa-bbbb-1',
                                                               goal='цель')],
                                              'capacity': 4, 'queued': 1})
    monkeypatch.setattr(dsh_board_cli, 'dsh_saving_badge', lambda session=None, base=None: '-5%')
    monkeypatch.setattr(dsh_board_cli, 'dsh_session_asking', lambda sessions, base=None: {})
    assert dsh_board_cli_main(['working', '--line']) == 0
    assert capsys.readouterr().out.startswith('DSH 1/4 +1 -5%: ')


def test_working_text_empty_and_through_cli(capsys, spy, monkeypatch):
    """Без работы — «никто не работает»; `--eta` домеряет слой, сбой не роняет строку."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_motors_busy', lambda *, base=None: {'working': []})
    assert dsh_board_cli_main(['working']) == 0
    assert capsys.readouterr().out == 'никто не работает\n'

    monkeypatch.setattr(dsh_board_cli, 'dsh_board_motors_busy',
                        lambda *, base=None: {'working': [_row('2', title='T', goal='цель')]})

    def eta(session, base=None):
        return {'running': True, 'elapsed': 60, 'typical': 0, 'suggest': 90.0}
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_eta', eta)
    assert dsh_board_cli_main(['working', '--eta']) == 0
    assert capsys.readouterr().out == ('мотор 2  T  — цель   круг идёт 60 с, '
                                       'готовых кругов ещё не было, --timeout 90.0\n')

    def broken(session, base=None):
        raise DshApiError('карточка исчезла')
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_eta', broken)
    assert dsh_board_cli_main(['working', '--eta']) == 0
    assert capsys.readouterr().out == 'мотор 2  T  — цель\n'


def test_saving_text_reports_saved_tokens():
    """Экономия — вычитание делегирования из работы субагентов; окна — проценты или `—`."""
    assert dsh_board_cli._saving_text([]) == ''
    text = dsh_board_cli._saving_text([{'owner': 'aaaa-bbbb-cccc', 'sessions': 2,
                                        'worked': 60000, 'overhead': 6000, 'saved': 54000,
                                        'five_hour_pct': 12.0, 'seven_day_pct': None}])
    lines = text.split('\n')
    assert lines[0] == 'сессия Claude aaaa-bbb: карточек 2'
    assert 'сбережено 54k взвешенных токенов' in lines[1] and '60k' in lines[1] and '6k' in lines[1]
    assert lines[2] == '  ≈ 12% 5-часового окна · — недели'
    assert dsh_board_cli._saving_text([{'owner': '', 'sessions': 0, 'worked': 0, 'overhead': 0,
                                        'saved': 0, 'five_hour_pct': None,
                                        'seven_day_pct': None}]).startswith('все субагенты')


def test_stats_text_tokens_in_k():
    """Токены — вk с пробелами вместо разрядов; пустой топ — не падает."""
    stats = {'sessions': 3, 'uncachedInputTokens': 12345, 'outputTokens': 890,
             'cacheReadTokens': 1048576, 'cacheWriteTokens': 0,
             'top': [{'tokens': 1200, 'title': 'Разбор', 'session': ''}]}
    assert dsh_board_cli._stats_text(stats) == (
        'агентских карточек: 3\n'
        'входные без кэша: 12k · выходные: 1k · чтение кэша: 1 049k · запись кэша: 0k\n'
        'самые затратные:\n  1k  Разбор')
    assert dsh_board_cli._stats_text({**stats, 'sessions': 0,
                                      'top': []}).startswith('агентских карточек: 0')


# ── строки доски и очереди ──

def test_sessions_and_history_rows_render_roles_and_clock():
    """Сессии — `▶` у бегущей; история — промпт/ответ блоками, часы — `дд.мм чч:чч` или `—`."""
    assert dsh_board_cli._sessions_text([]) == 'живых карточек нет'
    assert dsh_board_cli._sessions_text(
        [{'session': 'a', 'title': 'Разбор', 'cwd': '/x', 'running': True},
         {'session': 'b', 'title': '', 'cwd': '/y', 'running': False}]) == \
        '▶ a  Разбор  [/x]\n· b  —  [/y]'
    assert dsh_board_cli._history_text([]) == 'сообщений нет'
    assert dsh_board_cli._history_text(
        [{'role': 'user', 'time': 1700000000000, 'text': 'найди'},
         {'role': 'assistant', 'time': 0, 'text': 'не нашёл'}]) == (
        '▶ промпт · ' + dsh_board_cli._clock(1700000000000) + '\nнайди\n\n◀ ответ · —\nне нашёл')


def test_cancel_text_counts_each_kind():
    """Отмена: прерванный круг — «прерван», снятая очередь — числом, пустой ответ — «нечего»."""
    assert dsh_board_cli._cancel_text({}) == 'нечего отменять'
    assert dsh_board_cli._cancel_text({'dropped': ['g1', 'g2'], 'stopped': True,
                                       'removed': [1]}) == \
        'снято с доски задач: 2; прерван идущий круг; снято из очереди: 1'


def test_inbox_text_marks_new_and_folds_brief():
    """Непрочитанное — блоками `🤖 заголовок [сессия]` с выжимкой; пустая папка — внятная строка."""
    assert dsh_board_cli._inbox_text([]) == 'непрочитанных ответов нет'
    assert dsh_board_cli._inbox_text([{'session': 's1', 'title': 'Разбор', 'brief': 'готово'}]) == \
        '🤖 Разбор  [s1]\nготово'


def test_board_text_shows_paused_goals_and_note():
    """Доска: ПАУЗА/работает, у цели — период, цепочка, круги, записка и сессия."""
    assert dsh_board_cli._board_text({}) == 'доска: работает, промптов 0, занято сессий 0'
    state = {'paused': True, 'goals': [{'id': 'g1', 'status': 'active', 'text': 'сверяй  логи',
                                        'everyMinutes': 60, 'session': 's', 'roundsSpent': 2}],
             'machines': [1]}
    text = dsh_board_cli._board_text(state)
    assert text.startswith('доска: ПАУЗА, промптов 1, занято сессий 1')
    assert 'каждые 60 мин' in text and 'неположен' in text and '    сессия s' in text
    assert '    записка:' not in text


def test_goal_added_names_the_goal_from_the_right_session():
    """Отдача `continuous_add` — список целей: в строке — id последней цели своей карточки."""
    value = {'goals': [{'session': 'sess', 'id': 'g1'}, {'session': 'sess', 'id': 'g2'},
                       {'session': 'other', 'id': 'g3'}]}
    assert dsh_board_cli._goal_added_text(value, 'sess') == 'промпт заведён: g2'
    assert dsh_board_cli._goal_added_text({'goals': [{'session': 'other', 'id': 'g1'}]},
                                          'sess') == 'промпт заведён'
    assert dsh_board_cli._goal_added_text({}, 'sess') == 'промпт заведён'


def test_revive_text_separates_own_foreign_and_failed():
    """Свои — с причиной и результатом, чужие — списком «не тронуто», ошибка — под строкой."""
    assert dsh_board_cli._revive_text([], True) == 'оборванных агентских кругов нет'
    rows = [{'session': 'a', 'title': 'A', 'reason': 'interrupted'},
            {'session': 'b', 'title': 'B', 'reason': 'обрван на ":"'},
            {'session': 'c', 'title': 'C', 'reason': '', 'error': 'нет карточки'},
            {'session': 'd', 'title': 'D', 'reason': 'обрван', 'foreign': True}]
    text = dsh_board_cli._revive_text(rows, True)
    assert '🤖 A — круг оборван перезапуском хоста, продолжим' in text
    assert '🤖 B — ответ оборван: обрван на ":", продолжим' in text
    assert '🤖 C — оборван, продолжим\nне продолжен: нет карточки' in text
    own, foreign = text.split('чужих карточек не тронуто: 1')
    assert '🤖 D' not in own
    assert '  · D — ответ оборван: обрван' in foreign


def test_facets_carries_only_named_flags():
    """Флаги цели ложатся в payload только названные; пустой текст — ошибка, stdin — читается."""
    assert dsh_board_cli._facets(_parse(['add', 'sess-1', 'go'])) == {}
    args = _parse(['add', 'sess-1', 'go', '--every', '60', '--motor', '2',
                   '--model', 'gx10-1/Qwen3.8-Flash-Next'])
    assert dsh_board_cli._facets(args) == {'everyMinutes': 60, 'motor': 2,
                                           'model': {'provider': 'gx10-1',
                                                     'model': 'Qwen3.8-Flash-Next'}}
    with pytest.raises(ValueError, match='provider/model'):
        dsh_board_cli._facets(_parse(['add', 'sess-1', 'go', '--model', 'nogroup']))
    assert dsh_board_cli._text('ровно ') == 'ровно '
    with pytest.raises(ValueError, match='пустой'):
        dsh_board_cli._text('   ')


def test_text_rejects_nothing_and_reads_dash_from_stdin(monkeypatch):
    """`-` — текст из stdin дословно; пусто (и из stdin тоже) — внятная ошибка."""
    monkeypatch.setattr(sys, 'stdin', io.StringIO('  длинный\nпромпт \n'))
    assert dsh_board_cli._text('-') == '  длинный\nпромпт \n'
    monkeypatch.setattr(sys, 'stdin', io.StringIO('  \n'))
    with pytest.raises(ValueError, match='пустой'):
        dsh_board_cli._text('-')


# ── команды сквозь main ──

def test_new_creates_card_and_prints_session(capsys, spy, monkeypatch):
    """`new <каталог> <задача>` — id карточки stdout, cwd передаётся дословно."""
    seen = []
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_session_new',
                        lambda cwd, title, full_access, *, base, worktree=None:
                        seen.append((cwd, title)) or 'sess-1')
    assert dsh_board_cli_main(['new', 'proj', 'логи']) == 0
    assert capsys.readouterr().out == 'sess-1\n'
    assert seen == [('proj', 'логи')]
    assert dsh_board_cli_main(['--json', 'new', '/x', 't']) == 0
    assert json.loads(capsys.readouterr().out) == {'session': 'sess-1'}


def test_ask_waits_out_and_marks_the_card(capsys, spy, tmp_path, monkeypatch):
    """`ask --out` ждёт ответ, полный — в файл, в stdout — итог, путь и карточка."""
    out = tmp_path / 'sub' / 'answer.md'
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_rules', lambda worktree: '\n[правила]\n')
    seen = []

    def ask(session, text, wait, timeout, image, base=None):
        seen.append((session, text, wait))
        return 'SUMMARY: готово'

    monkeypatch.setattr(dsh_board_cli, 'dsh_board_ask', ask)
    argv = ['ask', 's-1', 'тесты', '--wait', '--out', str(out)]
    assert dsh_board_cli_main(argv) == 0
    assert seen == [('s-1', 'тесты' + DSH_BOARD_BRIEF_ASK + '\n[правила]\n', True)]
    assert capsys.readouterr().out == f'готово\n(полный ответ: {out})\nкарточка s-1\n'
    assert out.read_text(encoding='utf-8') == 'SUMMARY: готово'


def test_ask_half_thought_asks_to_continue_with_code_5(capsys, spy, tmp_path, monkeypatch):
    """Промпт требовал SUMMARY, реплика — «…:» — код 5 и подсказка допросить карточку."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_rules', lambda worktree: '')
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_ask',
                        lambda *a, **kw: 'Let me re-read `x`:')
    out = tmp_path / 'a.md'
    assert dsh_board_cli_main(['ask', 's-1', 'тесты', '--out', str(out)]) == 5
    printed = capsys.readouterr().out
    assert 'ответ без SUMMARY' in printed
    assert f'dsh-board ask s-1 "{DSH_BOARD_CONTINUE_TEXT}"' in printed


def test_ask_without_answer_says_the_task_is_queued(capsys, spy, monkeypatch):
    """`ask` без `--wait` ответа не даёт — строка обязана сказать, что задача легла в бокс."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_rules', lambda worktree: '')
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_ask', lambda *a, **kw: None)
    assert dsh_board_cli_main(['ask', 's-1', 'прогони тесты']) == 0
    assert capsys.readouterr().out == (
        'принято: задача в боксе доски — доска поднимет карточку на круг, '
        f'ответ заберёт dsh-board wait\nкарточка s-1\n')


def test_wait_owner_guard_first_card_and_dead_code(capsys, spy, tmp_path, monkeypatch):
    """Ждун без владельца — ошибка; названные карточки — свой ряд и выход на первой; мёртвая — 4."""
    rows = []
    seen = []

    def run(owner, out_dir=None, timeout=None, sessions=None, first=False, slot='', base=None):
        seen.append((owner, sessions, first))
        return rows

    monkeypatch.setattr(dsh_board_cli, 'dsh_wait_run', run)
    out_dir = str(tmp_path / 'o')
    assert dsh_board_cli_main(['wait', '--out-dir', out_dir]) == 1
    assert 'чью сессию ждать' in capsys.readouterr().err

    monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', 'host-1')
    assert dsh_board_cli_main(['wait', '--out-dir', out_dir]) == 0
    assert capsys.readouterr().out == 'ждать было нечего\n'
    assert seen[-1] == ('host-1', None, False)

    rows[:] = [{'session': 's', 'title': '', 'dead': True}]
    assert dsh_board_cli_main(['wait', '--out-dir', out_dir]) == 4
    assert '💀' in capsys.readouterr().out

    rows[:] = [{'session': 's', 'title': '', 'incomplete': True, 'reason': 'нет SUMMARY',
                'brief': 'ок', 'out': out_dir}]
    assert dsh_board_cli_main(['wait', 's-1-g2', '--out-dir', out_dir]) == 5
    assert seen[-1] == ('host-1', ['s-1'], True)


def test_fanout_via_stdin_and_collect(capsys, tmp_path, monkeypatch):
    """`fanout -`: JSON из stdin; тот же состав — подключиться; журнал — `collect`."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_fanout_log_start', lambda *a, **kw: None)
    monkeypatch.setattr(dsh_board_cli, 'dsh_fanout_log_done', lambda *a, **kw: None)
    captured = []

    def fanout(tasks, timeout=None, on_start=None, on_done=None, base=None):
        captured.append(tasks)
        return [{'index': 1, 'session': 's1', 'error': '', 'answer': 'SUMMARY: ok'}]

    monkeypatch.setattr(dsh_board_cli, 'dsh_board_fanout', fanout)
    monkeypatch.setattr(sys, 'stdin', io.StringIO('[{"text":"a"}]'))
    out_dir = tmp_path / 'o'
    assert dsh_board_cli_main(['fanout', '-', '--out-dir', str(out_dir)]) == 0
    captured.pop()
    assert capsys.readouterr().out == ('#1 s1\nok\n(полный ответ: '
                                       + os.path.join(str(out_dir), '1.md') + ')\n')

    # тот же состав уже раздан — карточек не заводят, ждут журнал
    monkeypatch.setattr(dsh_board_cli, 'dsh_fanout_log_same', lambda out, tasks: True)
    monkeypatch.setattr(dsh_board_cli, 'dsh_fanout_log_collect',
                        lambda out, timeout=None, base=None: [
                            {'index': 1, 'state': 'done', 'session': 's1', 'title': 'T',
                             'out': str(out_dir)}])
    monkeypatch.setattr(sys, 'stdin', io.StringIO('[{"text":"a"}]'))
    assert dsh_board_cli_main(['fanout', '-', '--out-dir', str(out_dir)]) == 0
    captured_out = capsys.readouterr()
    assert 'та же раздача уже идёт' in captured_out.err
    assert '✓ #1 s1 — T' in captured_out.out

    # не-список — внятная ошибка, а не TypeError
    monkeypatch.setattr(sys, 'stdin', io.StringIO('{"text":"a"}'))
    assert dsh_board_cli_main(['fanout', '-']) == 1
    assert 'fanout ждёт JSON-список задач' in capsys.readouterr().err


def test_collect_lists_journal(capsys, spy, tmp_path, monkeypatch):
    """`collect` — журнал раздачи построчно; пустой журнал — внятная строка."""
    done = tmp_path / '1.md'
    done.write_text('SUMMARY: готово', encoding='utf-8')
    monkeypatch.setattr(dsh_board_cli, 'dsh_fanout_log_collect',
                        lambda out_dir, timeout=None, base=None: [
                            {'index': 1, 'state': 'done', 'session': 's1', 'title': 'T',
                             'out': str(done)}])
    assert dsh_board_cli_main(['collect', str(tmp_path)]) == 0
    assert capsys.readouterr().out == f'✓ #1 s1 — T\nготово\n(полный ответ: {done})\n'


def test_inbox_count_and_history_and_answer(capsys, spy, monkeypatch):
    """`inbox --count` — одно число; `history` — реплики; `answer` — забор с отметкой прочитанного."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_inbox_count', lambda base=None: 3)
    assert dsh_board_cli_main(['inbox', '--count']) == 0
    assert capsys.readouterr().out == '3\n'

    monkeypatch.setattr(dsh_board_cli, 'dsh_session_dialog',
                        lambda session, count, base=None: [{'role': 'assistant', 'time': 0,
                                                            'text': 'да'}])
    assert dsh_board_cli_main(['history', 's']) == 0
    assert capsys.readouterr().out == '◀ ответ · —\nда\n'

    taken = []
    monkeypatch.setattr(dsh_board_cli, 'dsh_session_answer_last', lambda session, base=None: 'готово')
    monkeypatch.setattr(dsh_board_cli, 'dsh_session_find', lambda session, base=None: {})
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_turns', lambda item: 5)
    monkeypatch.setattr(dsh_board_cli, 'dsh_wait_answer_taken',
                        lambda session, answer, turns=0, **kw: taken.append((session, turns)))
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_inbox_take', lambda session, turns: None)
    assert dsh_board_cli_main(['answer', 's']) == 0
    assert capsys.readouterr().out == 'готово\n'
    assert taken == [('s', 5)]


def test_cancel_marks_the_wait_done(capsys, spy, monkeypatch):
    """`cancel` — и результат отмены, и метка ждуну «не ждать»; пустая — «нечего отменять»."""
    done = []
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_cancel',
                        lambda session, base=None: {'dropped': ['g1'], 'stopped': True})
    monkeypatch.setattr(dsh_board_cli, 'dsh_wait_done', lambda session: done.append(session))
    assert dsh_board_cli_main(['cancel', 's-1']) == 0
    assert capsys.readouterr().out == 'снято с доски задач: 1; прерван идущий круг\n'
    assert done == ['s-1']


def test_gc_and_revive_and_verify(capsys, spy, monkeypatch):
    """`gc` считает убранное, `revive --dry` ничего не стартует, `verify` — голос проверяющего."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_gc', lambda days, dry, base=None: [])
    assert dsh_board_cli_main(['gc']) == 0
    assert capsys.readouterr().out == 'убирать нечего\n'

    monkeypatch.setattr(dsh_board_cli, 'dsh_board_gc', lambda days, dry, base=None: [
        {'title': 'A', 'session': 'a', 'worktree': True, 'kept': ''},
        {'title': 'B', 'session': 'b', 'worktree': False, 'kept': '/wt'}])
    assert dsh_board_cli_main(['gc']) == 0
    assert capsys.readouterr().out == '🤖 A  [копия: убрана]\n🤖 B\nубрано: 2\n'

    monkeypatch.setattr(dsh_board_cli, 'dsh_board_resume',
                        lambda dry, all_sessions=False, base=None: [])
    assert dsh_board_cli_main(['revive', '--dry']) == 0
    assert capsys.readouterr().out == 'оборванных агентских кругов нет\n'

    monkeypatch.setattr(dsh_board_cli, 'dsh_board_verify',
                        lambda session, timeout, task, base=None:
                        {'verifier': 'v-9', 'answer': 'SUMMARY: чисто'})
    assert dsh_board_cli_main(['verify', 's']) == 0
    assert capsys.readouterr().out == 'проверяющий: v-9\nSUMMARY: чисто\n'


def test_pause_resume_and_add(capsys, spy, monkeypatch):
    """Рубильник — один флаг `paused`; `add` без модели берёт модель карточки и метку ждуна."""
    patches = []
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_settings',
                        lambda patch, base=None: patches.append(patch))
    assert dsh_board_cli_main(['pause']) == 0
    assert capsys.readouterr().out == 'доска на паузе\n'
    assert dsh_board_cli_main(['resume']) == 0
    assert capsys.readouterr().out == 'доска работает\n'
    assert patches == [{'paused': True}, {'paused': False}]

    payloads = []
    expects = []
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_model_of',
                        lambda session, base=None: {'provider': 'p', 'model': 'm'})
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_tool',
                        lambda session, name, payload, base=None:
                        payloads.append((session, name, payload)) or
                        {'goals': [{'session': session, 'id': 'g9'}]})
    monkeypatch.setattr(dsh_board_cli, 'dsh_wait_expect',
                        lambda session, owner=None, *, fmt=False: expects.append(fmt))
    assert dsh_board_cli_main(['add', 'sess-1', 'сверяй', '--every', '60']) == 0
    session, name, payload = payloads[0]
    assert name == 'continuous_add' and payload == {'text': 'сверяй', 'everyMinutes': 60,
                                                    'model': {'provider': 'p', 'model': 'm'}}
    assert capsys.readouterr().out == 'промпт заведён: g9\n'
    assert expects == [False]    # текст без просьбы SUMMARY — ждун её не требует


def test_motors_mode_and_board(capsys, spy, monkeypatch):
    """`motors` — пара provider/model, `mode` — режим карточки, `board` — очередь промптов."""
    calls = []
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_motors_set',
                        lambda provider, model, count, base=None: calls.append((provider, model,
                                                                               count)))
    assert dsh_board_cli_main(['motors', 'gx10-1/Qwen', '2']) == 0
    assert calls == [('gx10-1', 'Qwen', 2)]
    assert capsys.readouterr().out == 'моторов у gx10-1/Qwen: 2\n'
    assert dsh_board_cli_main(['motors', 'nogroup', '2']) == 1
    assert 'provider/model' in capsys.readouterr().err

    monkeypatch.setattr(dsh_board_cli, 'dsh_mode_set',
                        lambda mode, session=None, default=False: calls.append(('mode', mode)) or '/cfg')
    monkeypatch.setattr(dsh_board_cli, 'dsh_mode_get', lambda session=None: 'high')
    assert dsh_board_cli_main(['mode', 'off', '--session', 'abc']) == 0
    assert capsys.readouterr().out == 'режим off → /cfg\n'
    assert dsh_board_cli_main(['mode']) == 0
    assert capsys.readouterr().out == 'high\n'

    monkeypatch.setattr(dsh_board_cli, 'dsh_board_state',
                        lambda session='', base=None: {'paused': False, 'goals': []})
    assert dsh_board_cli_main(['board']) == 0
    assert capsys.readouterr().out == 'доска: работает, промптов 0, занято сессий 0\n'


def test_land_sweeps_the_worktree_around(capsys, spy, monkeypatch):
    """`land`: слил — и тут же снял карточку с доски и убрал копию, по порядку."""
    calls = []
    monkeypatch.setattr(dsh_board_cli, 'dsh_session_find', lambda session, base=None: {'session': 's'})
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_worktree_row', lambda session: {'path': '/wt'})
    monkeypatch.setattr(dsh_board_cli, 'dsh_worktree_land',
                        lambda path, message: calls.append('land') or {'branch': 'b1',
                                                                      'merged': 'main'})
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_archive',
                        lambda session, base=None: calls.append('archive'))
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_workspace_drop',
                        lambda path, base=None: calls.append('drop'))
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_worktree_forget', lambda session: calls.append('forget'))
    monkeypatch.setattr(dsh_board_cli, '_land_guard', lambda session, base: None)
    assert dsh_board_cli_main(['land', 's']) == 0
    assert capsys.readouterr().out == 'ветка b1 слита: main; копия и карточка убраны\n'
    assert calls == ['land', 'archive', 'drop', 'forget']


def test_worktree_commands_without_the_card_fail_cleanly(capsys, spy, monkeypatch):
    """Ни id, ни имени — внятная ошибка с кодом 1, без трейсбека и без вызова git."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_session_find', lambda session, base=None: None)
    landed = []
    monkeypatch.setattr(dsh_board_cli, 'dsh_worktree_land',
                        lambda path, message: landed.append(path))
    for argv in (['land', 'nope'], ['drop-worktree', 'nope']):
        assert dsh_board_cli_main(argv) == 1
        captured = capsys.readouterr()
        assert 'нет ни по id, ни по имени' in captured.err and captured.out == ''
    assert landed == []
