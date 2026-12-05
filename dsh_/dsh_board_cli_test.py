"""Тесты командной строки `dsh_board`: разбор аргументов, строки вывода, коды выхода.

Хост и git не трогаются: функции слоя подменены в namespace этого модуля, файлы — только
в `tmp_path`, `DSH_HOME` тоже в tmp. Основной вес — чистой механике: как режутся подписи,
складывается строка статусной строки «DSH N/M: …» и какой код выхода получает оркестратор
за годный ответ, полумысль, мёртвый круг и ожидание.
"""
import argparse
import io
import json
import re
import sys
import time

import pytest

from dsh_ import dsh_board_cli
from dsh_.dsh_board import DSH_BOARD_BRIEF_ASK, DSH_BOARD_CONTINUE_TEXT, DshBoardDead, \
    DshBoardError, DshBoardPending
from dsh_.dsh_board_cli import dsh_board_cli_main
from dsh_.dsh_motor_badge import DSH_MOTOR_BADGE_ASK, dsh_motor_badge


@pytest.fixture
def spy(tmp_path, monkeypatch):
    """`DSH_HOME` в tmp, чужих владельцев окружения нет, метаданные копии — пустые."""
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
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_sessions', lambda all, base=None: seen.append(base) or rows)
    assert dsh_board_cli_main(['sessions']) == 0
    assert capsys.readouterr().out == '▶ a  Разбор  [/x]\n· b  —  [/y]\n'
    outs = []
    for argv in (['--json', 'sessions'], ['sessions', '--json']):
        assert dsh_board_cli_main(argv) == 0
        outs.append(capsys.readouterr().out)
    assert json.loads(outs[0]) == rows == json.loads(outs[1])
    assert seen and None in seen    # base не назван — адрес по умолчанию, не заглушка


def test_error_kinds_split_into_exit_codes(capsys, spy, monkeypatch):
    """Мёртвый круг — 4, «ещё работает» — 0, ordinary error — 1 в stderr."""
    def raise_(exc):
        def fake(all, base=None):
            raise exc
        return fake

    monkeypatch.setattr(dsh_board_cli, 'dsh_board_sessions', raise_(DshBoardDead('круг мёртв', 's-1')))
    assert dsh_board_cli_main(['sessions']) == 4
    out = capsys.readouterr()
    assert '💀 круг мёртв' in out.out and out.err == ''

    monkeypatch.setattr(dsh_board_cli, 'dsh_board_sessions', raise_(DshBoardPending('ждёт')))
    assert dsh_board_cli_main(['sessions']) == 0
    assert '⏳ ждёт' in capsys.readouterr().out

    monkeypatch.setattr(dsh_board_cli, 'dsh_board_sessions', raise_(DshBoardError('хост молчит')))
    assert dsh_board_cli_main(['sessions']) == 1
    assert 'хост молчит' in capsys.readouterr().err


def test_facets_carries_only_named_flags():
    """В тело запроса едут только названные флаги; `--model gx/m` разбирается в пару."""
    assert dsh_board_cli._facets(_parse(['add', 'sess', 'сверяй'])) == {}
    args = _parse(['add', 'sess', 'сверяй', '--every', '60', '--quota', '2', '--motor', '2'])
    assert dsh_board_cli._facets(args) == {'everyMinutes': 60, 'quotaRounds': 2, 'motor': 2}
    args = _parse(['add', 'sess', 'т', '--model', 'gx10-1/Qwen'])
    assert dsh_board_cli._facets(args) == {'model': {'provider': 'gx10-1', 'model': 'Qwen'}}


def test_model_without_group_is_refused_before_the_call(spy, monkeypatch, capsys):
    """`--model`/`motors` без `provider/model` — ValueError наружу: main отвечает 1."""
    with pytest.raises(ValueError):
        dsh_board_cli._facets(_parse(['add', 's', 'т', '--model', 'nogroup']))
    calls = []
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_motors_set',
                        lambda group, count, base=None: calls.append((group, count)) or 4)
    assert dsh_board_cli_main(['motors', 'gx10-1/Qwen', '2']) == 0
    assert 'моторов у gx10-1/Qwen: 4' in capsys.readouterr().out
    assert calls == [(('gx10-1', 'Qwen'), 2)]
    assert dsh_board_cli_main(['motors', 'nogroup', '2']) == 1
    assert 'provider/model' in capsys.readouterr().err


def test_text_rejects_nothing_and_reads_dash_from_stdin(monkeypatch):
    """`-` — промпт из stdin с боковыми пробелами; пустой текст — ValueError, не пустой клад."""
    assert dsh_board_cli._text('готово') == 'готово'
    with pytest.raises(ValueError):
        dsh_board_cli._text('   ')
    monkeypatch.setattr(sys, 'stdin', io.StringIO('  длинный\nпромпт \n'))
    assert dsh_board_cli._text('-') == 'длинный\nпромпт'
    monkeypatch.setattr(sys, 'stdin', io.StringIO(' \n'))
    with pytest.raises(ValueError):
        dsh_board_cli._text('-')


# ── форматирование подписей ──

def test_short_collapses_whitespace_then_cuts_with_ellipsis():
    """Подпись: пробельная дробь в один пробел, обрез — со «…» на ровно limit знаков."""
    assert dsh_board_cli._short('  a  b\n ', 10) == 'a b'
    assert dsh_board_cli._short('', 10) == ''
    assert dsh_board_cli._short('x' * 20) == 'x' * 29 + '…'
    assert dsh_board_cli._short('короткая', 10) == 'короткая'


def test_span_reads_like_a_person():
    """Длительность: до полутора минут — секунды, до полутора часов — минуты, дальше часы."""
    assert dsh_board_cli._span(48) == '48 с'
    assert dsh_board_cli._span(None) == '0 с'
    assert dsh_board_cli._span(2460) == '41 мин'
    assert dsh_board_cli._span(24480) == '6,8 ч'


def test_clock_dash_without_time():
    """Без времени — прочерк; с временем — `дд.мм чч:мм` локальных часов."""
    assert dsh_board_cli._clock(None) == '—'
    assert dsh_board_cli._clock(0) == '—'
    assert re.fullmatch(r'\d{2}\.\d{2} \d{2}:\d{2}', dsh_board_cli._clock(1_700_000_000_000))


# ── строка статусной строки «DSH N/M: …» ──

def _row(motor, goal=None, title=None, session='s'):
    return {'motor': motor, 'goal': goal, 'title': title, 'session': session}


def test_working_line_empty_and_queued():
    """Нет работающих — только «DSH 0/4»; очередь — «+N» после головы."""
    assert dsh_board_cli._working_line({'working': [], 'capacity': 4}) == 'DSH 0/4'
    status = {'working': [], 'capacity': 4, 'queued': 2}
    assert dsh_board_cli._working_line(status).startswith('DSH 0/4 +2:')


def test_working_line_orders_by_motor_and_badges_each_label():
    """Порядок — по номеру мотора; подпись идёт со значком своего мотора."""
    rows = [_row('2', goal='вторая'), _row('1', goal='первая')]
    line = dsh_board_cli._working_line({'working': rows, 'capacity': 4})
    assert line.startswith('DSH 2/4: ')
    assert line.index(dsh_motor_badge(1)) < line.index(dsh_motor_badge(2))
    assert 'первая' in line and 'вторая' in line


def test_working_line_label_budget_when_crowded():
    """Тесно — подписи делят бюджет поровну: при 8 карточках не короче min и с обрезом."""
    rows = [_row(str(i), title=f'задача-номер-{i}-длинным-текстом') for i in range(1, 9)]
    line = dsh_board_cli._working_line({'working': rows, 'capacity': 8})
    limit = max(dsh_board_cli.DSH_BOARD_LINE_LABEL_MIN,
                min(dsh_board_cli.DSH_BOARD_LINE_LABEL_MAX,
                    dsh_board_cli.DSH_BOARD_LINE_LABELS // len(rows)))
    assert limit == 10
    assert dsh_board_cli._short('задача-номер-1-длинным-текстом', 10) in line


def test_working_line_ask_badge_saving_and_links():
    """Ждущая ответа карточка — `?`-мигалка; экономия — `(-N%)`; ссылки — OSC 8 на файл."""
    rows = [_row('1', goal='G', session='s-1')]
    status = {'working': rows, 'capacity': 4, 'asking': {'s-1': True}, 'saving': 5}
    line = dsh_board_cli._working_line(status, links={'s-1': '/x/s-1.md'})
    assert DSH_MOTOR_BADGE_ASK in line
    assert line.endswith('(-5%)')
    assert '\x1b]8;;file:///x/s-1.md\x1b\\' in line and line.endswith('\x1b]8;;\x1b\\')


def test_working_text_multiline():
    """Табличный вид: `· [мотор] подпись`, goal важнее заголовка; пусто — «агенты молчат»."""
    assert dsh_board_cli._working_text({'working': []}) == 'агенты молчат'
    rows = [_row('3', goal='цель', title='заголовок'), _row('1', title='т')]
    assert dsh_board_cli._working_text({'working': rows}) == '· [3] цель\n· [1] т'


# ── пометки и подсказки ──

def test_eta_note_variants():
    """Без `--eta` — пусто; не идёт — «круг не идёт»; идёт — шло, обычно, чем мерить."""
    assert dsh_board_cli._eta_note({'session': 's'}) == ''
    assert dsh_board_cli._eta_note({'running': False, 'elapsed': 5}) == '   круг не идёт'
    row = {'running': True, 'elapsed': 30, 'typical': 0, 'suggest': 90}
    assert dsh_board_cli._eta_note(row) == \
        '   круг идёт 30 с, готовых кругов ещё не было, --timeout 90'
    row['typical'] = 2460
    assert dsh_board_cli._eta_note(row) == '   круг идёт 30 с, обычно 41 мин, --timeout 90'


def test_incomplete_note_names_the_reason():
    """Подсказка различает «обрван на ":"» и «без SUMMARY» и в обоих — как допросить."""
    ask = f'dsh-board ask s-1 "{DSH_BOARD_CONTINUE_TEXT}"'
    note = dsh_board_cli._incomplete_note('T', 's-1', 'обрван на ":"')
    assert 'ответ оборван на ":"' in note and ask in note
    for reason in ('нет SUMMARY', ''):
        note = dsh_board_cli._incomplete_note('T', 's-1', reason)
        assert 'ответ без SUMMARY' in note and ask in note


def test_incomplete_exit_flags_the_batch():
    """Код партии: 5 — хоть одна строка с полумыслью, иначе переданный код."""
    assert dsh_board_cli._incomplete_exit([]) == 0
    assert dsh_board_cli._incomplete_exit([{'session': 'a'}, {'session': 'b'}]) == 0
    assert dsh_board_cli._incomplete_exit([{}, {'incomplete': 'нет SUMMARY'}], 0) == \
        dsh_board_cli.DSH_BOARD_EXIT_INCOMPLETE


def test_answer_row_out_writes_file_and_marks_half_thoughts(tmp_path):
    """С `--out` полный ответ — в файл, в вывод — SUMMARY; без итога и обрыв на «:» — примета."""
    row = dsh_board_cli._answer_row(argparse.Namespace(out=None), 's-1', 'текст', '')
    assert row == {'session': 's-1', 'answer': 'текст'}

    out = str(tmp_path / 'a.md')
    prompt = 'сделай' + DSH_BOARD_BRIEF_ASK
    row = dsh_board_cli._answer_row(argparse.Namespace(out=out), 's-1',
                                    'SUMMARY: ok\n\nподробности', prompt)
    assert row['brief'] == 'ok' and not row.get('incomplete')
    assert open(out, encoding='utf-8').read() == 'SUMMARY: ok\n\nподробности'
    assert dsh_board_cli._answer_text(row) == 'ok\n(полный ответ: ' + out + ')'

    row = dsh_board_cli._answer_row(argparse.Namespace(out=None), 's-1', 'Let me re-read:', prompt)
    assert row['incomplete'] == 'обрван на ":"'
    row = dsh_board_cli._answer_row(argparse.Namespace(out=None), 's-1', '', prompt)
    assert row['incomplete'] == 'нет SUMMARY'


def test_answer_exit_returns_5_for_half_thoughts(capsys, tmp_path):
    """`_answer_exit`: полумысль при требуемом формате — код 5, годный ответ — 0."""
    args = argparse.Namespace(out=str(tmp_path / 'a.md'))
    prompt = 'сделай' + DSH_BOARD_BRIEF_ASK
    code = dsh_board_cli._answer_exit(args, 's-1', 'Let me re-read:', prompt, dsh_board_cli._answer_text)
    assert code == dsh_board_cli.DSH_BOARD_EXIT_INCOMPLETE
    assert 'ответ без SUMMARY' in capsys.readouterr().out
    code = dsh_board_cli._answer_exit(args, 's-1', 'SUMMARY: ok', prompt, dsh_board_cli._answer_text)
    assert code == 0
    capsys.readouterr()


def test_wait_line_marks_each_state(spy):
    """Строка `wait`: 💀 мёртвый круг с revive, 💤 пустота, ⚠ полумысль, 🤖 ответ."""
    dead = dsh_board_cli._wait_line({'session': 's-1', 'title': 'T', 'dead': True})
    assert dead.startswith('💀 T — s-1') and 'dsh-board revive s-1' in dead
    assert dsh_board_cli._wait_line({'session': 's-2', 'title': '', 'answer': ''}).startswith('💤 s-2 — ')
    half = {'session': 's-3', 'title': 'T', 'brief': 'b', 'out': '/o/3.md', 'reason': 'обрван на ":"'}
    assert dsh_board_cli._wait_line(half).startswith('⚠')
    done = {'session': 's-4', 'title': 'T', 'brief': 'b', 'out': '/o/4.md'}
    assert dsh_board_cli._wait_line(done) == '🤖 T — s-4 (4.md)... b'


def test_wait_exit_codes_for_a_batch(capsys, spy, monkeypatch):
    """Коды `wait`: нечего ждать — 0, мёртвый круг — 4, полумысль — 5; `--session` — владелец."""
    def run(rows):
        def fake(owner, out_dir, timeout, sessions=None, first=0, slot='', base=None):
            assert owner == 'own' and sessions is None
            return rows
        return fake

    argv = ['wait', '--session', 'own']
    monkeypatch.setattr(dsh_board_cli, 'dsh_wait_run', run([]))
    assert dsh_board_cli_main(argv) == 0
    assert 'ждать было нечего' in capsys.readouterr().out

    monkeypatch.setattr(dsh_board_cli, 'dsh_wait_run',
                        run([{'session': 's', 'title': 'T', 'dead': True}]))
    assert dsh_board_cli_main(argv) == 4

    monkeypatch.setattr(dsh_board_cli, 'dsh_wait_run',
                        run([{'session': 's', 'title': 'T', 'answer': '', 'incomplete': 'нет SUMMARY'}]))
    assert dsh_board_cli_main(argv) == 5


def test_ask_with_out_demands_summary_and_returns_5(capsys, spy, monkeypatch, tmp_path):
    """`ask --out`: формат требуется, полный ответ — в файл; без итога — код 5, с итогом — 0."""
    asked = {}

    def ask(session, text, wait, timeout, image, base=None):
        asked['text'] = text
        return asked['answer']

    monkeypatch.setattr(dsh_board_cli, 'dsh_board_ask', ask)
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_rules', lambda tree: '')
    out = str(tmp_path / 'a.md')
    asked['answer'] = 'thinking:'
    assert dsh_board_cli_main(['ask', 's-1', 'сделай', '--out', out]) == \
        dsh_board_cli.DSH_BOARD_EXIT_INCOMPLETE
    assert DSH_BOARD_BRIEF_ASK in asked['text']
    assert open(out, encoding='utf-8').read() == 'thinking:'
    asked['answer'] = 'SUMMARY: done'
    assert dsh_board_cli_main(['ask', 's-1', 'сделай', '--out', out]) == 0
    assert 'done' in capsys.readouterr().out


def test_working_line_through_cli(capsys, spy, monkeypatch):
    """`working --line`: голова, очередь, `?` ждущей карточки — одной строкой в stdout."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_motors_busy', lambda base=None: {
        'working': [_row('1', goal='G1')], 'capacity': 4, 'queued': 1})
    monkeypatch.setattr(dsh_board_cli, 'dsh_session_asking', lambda base=None: {'s': True})
    assert dsh_board_cli_main(['working', '--line']) == 0
    line = capsys.readouterr().out
    assert line.startswith('DSH 1/4 +1: ') and DSH_MOTOR_BADGE_ASK in line


# ── текстовые представления прочих команд ──

def test_history_text_marks_roles_and_clock():
    """История: `▶ промпт`/`◀ ответ` с часами, текст реплики — с отступом."""
    rows = [{'role': 'user', 'text': 'вопрос\nпродолжение', 'time': 1_700_000_000_000},
            {'role': 'assistant', 'text': 'ответ', 'time': None}]
    text = dsh_board_cli._history_text(rows)
    clock = time.strftime('%d.%m %H:%M', time.localtime(1_700_000_000))
    assert f'▶ промпт · {clock}\n  вопрос\n  продолжение' in text
    assert '◀ ответ · —\n  ответ' in text
    assert dsh_board_cli._history_text([]) == 'реплик нет'


def test_cancel_text_parts_and_empty():
    """`cancel`: снятые промпты, прерванные круги, карточки в архив; пусто — «нечего отменять»."""
    assert dsh_board_cli._cancel_text({}) == 'нечего отменять'
    text = dsh_board_cli._cancel_text({'dropped': ['g1', 'g2'], 'stopped': 1, 'removed': ['s']})
    assert text == 'промптов снято: 2, кругов прервано: 1, карточек в архив: 1'


def test_inbox_text_groups_by_owner():
    """Входящие: по владельцу — `сессия (число) заголовок`; пусто — «непрочитанных ответов нет»."""
    assert dsh_board_cli._inbox_text({}) == 'непрочитанных ответов нет'
    text = dsh_board_cli._inbox_text({1: [{'session': 's', 'title': 't', 'count': 2},
                                          {'session': 's2', 'title': '', 'count': 1}]})
    assert '1: s (2) t\n   s2 (1)' == text


def test_fanout_text_marks_state_of_each_task():
    """Раздача: `…` ждущая, `✗` сорвавшаяся, `✓` с полумыслью — с подсказкой, `✓` с файлом."""
    rows = [{'session': 's1', 'error': '', 'pending': True, 'task': 'т1'},
            {'session': '', 'error': 'нет карточки', 'task': 'т2'},
            {'session': 's3', 'error': '', 'out': '/o/3.md', 'incomplete': 'нет SUMMARY', 'task': 'т3'},
            {'session': 's4', 'error': '', 'out': '/o/4.md', 'task': 'т4', 'touched': 'правка 1 файл'},
            {'session': 's5', 'error': '', 'answer': 'короткий ответ', 'task': 'т5'}]
    text = dsh_board_cli._fanout_text(rows)
    lines = text.splitlines()
    assert lines[0].startswith('…  #1 s1 т1')
    assert '✗ #2 — нет карточки' in lines[1]
    assert 'ответ без SUMMARY' in lines[2] and '(полный ответ: /o/3.md)' in lines[2]
    assert '✓ #4 s4' in lines[3] and 'правка 1 файл' in lines[3]
    assert lines[4] == '✓ #5 s5 короткий ответ'


def test_collect_text_shows_brief_from_the_log(tmp_path):
    """Дособор по журналу: `✓`/`✗` по числу задач, из файла — только выжимка SUMMARY."""
    assert dsh_board_cli._collect_text([]) == 'журнала раздачи нет'
    out = tmp_path / '1.md'
    out.write_text('SUMMARY: сделано\n\nподробности', encoding='utf-8')
    rows = [{'index': 1, 'task': 'т', 'session': 's', 'state': 'done', 'out': str(out)},
            {'index': 2, 'task': 'т2', 'session': '', 'state': 'error', 'error': 'нет карточки'}]
    text = dsh_board_cli._collect_text(rows)
    assert '2 ответов по журналу fanout:' in text
    assert '✓ #1 s сделано\n(полный ответ: ' + str(out) + ')' in text
    assert '✗ #2 — нет карточки' in text


def test_stats_and_saving_text_numbers():
    """Сводки: токены — сотнями тысяч с пробелом, `None` процентов — прочерк."""
    stats = {'robots': {'requests': 10, 'totalTokens': 5_000_000, 'cost': 1.25, 'sessions': 2},
             'all': {'requests': 30, 'totalTokens': 9_000_000, 'cost': 3.5, 'sessions': 5}}
    text = dsh_board_cli._stats_text(stats)
    assert text == 'агентские: 10 запросов, 2 карточек, 5 000k токенов ($1.25)\n' \
                   'все карточки: 30 запросов, 5 карточек, 9 000k токенов ($3.50)'
    rows = [{'owner': 'own', 'sessions': [{'session': 's', 'title': 'T', 'workedMs': 120_000,
                                           'workedTokens': 250_000, 'rate': 0.03,
                                           'overheadTokens': 2_000, 'overheadPct': 4,
                                           'fiveHourPct': 30, 'sevenDayPct': None}]}]
    assert dsh_board_cli._saving_text(rows, 'own') == \
        'own: 1 сессий, worked: 250k, overhead: 2k (4%)\nсессия      T 2 min  worked:250k 0.03/s  overhead:2k 4%  5h:30% 7d:—'


def test_board_text_lists_goals_and_busy():
    """Доска: пауза/работа, у промпта — период, цепочка или «неположен», записка."""
    state = {'paused': True, 'machines': [{'session': 'm'}],
             'goals': [{'id': 'g1', 'status': 'active', 'text': '  длинный\nтекст  ',
                        'session': 's', 'model': {'provider': 'p', 'model': 'mo'},
                        'everyMinutes': 60, 'roundsSpent': 3, 'note': 'записка'},
                       {'id': 'g2', 'status': 'idle', 'text': 'т'}]}
    text = dsh_board_cli._board_text(state)
    assert text.startswith('доска: ПАУЗА, промптов 2, занято сессий 1')
    assert 'каждые 60 мин, p/mo, кругов 3' in text and 'записка: записка' in text
    assert 'разовый, неположен' in text
    assert '- ' in text and 'сессия s' in text
    assert dsh_board_cli._goal_added_text({'goals': [{'session': 's', 'id': 'g1'},
                                                     {'session': 'x', 'id': 'g9'},
                                                     {'session': 's', 'id': 'g2'}]}, 's') == \
        'промпт заведён: g2'
    assert dsh_board_cli._goal_added_text({'goals': []}, 's') == 'промпт заведён'


def test_revive_text_separates_own_foreign_and_failed():
    """Revive: «нет» — пусто; свои — с причиной; сбой — с подсказкой; чужие — отдельным списком."""
    assert dsh_board_cli._revive_text([], False) == 'оборванных агентских кругов нет'
    rows = [{'session': 'a', 'title': 'A', 'reason': 'interrupted'},
            {'session': 'b', 'title': 'B', 'reason': 'нет SUMMARY'},
            {'session': 'c', 'title': 'C', 'reason': '', 'error': 'нет карточки'},
            {'session': 'd', 'title': 'D', 'reason': 'обрван', 'foreign': True}]
    text = dsh_board_cli._revive_text(rows, dry=True)
    assert '🤖 A — круг оборван перезапуском хоста, продолжим' in text
    assert '🤖 B — ответ оборван: нет SUMMARY, продолжим' in text
    assert 'не продолжен: нет карточки' in text
    assert '🤖 C — оборван, продолжим' in text
    assert 'чужих карточек не тронуто: 1' in text and '🤖 D' not in text.split('чужих')[0]
    assert 'продолжен' in text.split('чужих')[1]
