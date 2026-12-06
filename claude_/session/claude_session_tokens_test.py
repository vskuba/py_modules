"""Тесты сводки по транскрипту: счёт токенов с весами, дочитывание, заголовки, фоновые команды, круги.

Транскрипт — файл во временном каталоге, который тест пишет сам; поиск транскрипта и кэш
сводки подменены. Живого `~/.claude`, tmux и Claude Code тест не видит.
"""
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

import claude_.session.claude_session_tokens as tokens
from dsh_.dsh_saving import DSH_SAVING_WEIGHTS

NOW = time.time() // 600 * 600 + 300  # середина 10-минутной корзины: окно NOW+60 не перескакивает границу
SID = 'sess-1'


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    """Транскрипт и кэш сводки — файлы временного каталога; обход `~/.claude` не нужен."""
    path = tmp_path / 'transcript.jsonl'
    path.write_text('', encoding='utf-8')
    monkeypatch.setattr(tokens, 'CLAUDE_SESSION_TOKENS_CACHE', str(tmp_path / 'cache.json'))
    monkeypatch.setattr(tokens, 'claude_session_transcript_path', lambda session_id, cwd='': str(path))
    return path


# ————— счёт токенов —————

def test_in_and_out_split_with_cache_write_on_input_side():
    """«Вход» — вход без кэша + запись в кэш; «выход» — что модель написала."""
    _transcript(_reply(input_tokens=100, cache_write=200, cache_read=1000, output=10))

    summary = _summary()

    assert summary['tokens_in'] == 300 and summary['tokens_out'] == 10


def test_cache_read_tokens_never_enter_the_input_side():
    """Чтение кэша повторяет весь контекст на каждом шаге — в сводке его нет."""
    _transcript(_reply(input_tokens=10, cache_write=0, cache_read=9_000_000, output=1))
    assert _summary()['tokens_in'] == 10


@pytest.mark.parametrize('field, weight', [('input_tokens', 'input'), ('cache_write', 'cache_write'),
                                           ('output', 'output'), ('cache_read', 'cache_read')])
def test_every_token_kind_carries_its_price_weight(field, weight):
    """Взвешенная цена — прайс пополам: путаница в полях видна сразу на каждом виде токенов."""
    usage = {'input_tokens': 0, 'cache_write': 0, 'output': 0, 'cache_read': 0}
    usage[field] = 1000
    _transcript(_reply(**usage))
    assert _summary()['units'] == pytest.approx(1000 * DSH_SAVING_WEIGHTS[weight])


def test_units_sum_all_kinds_of_one_reply():
    _transcript(_reply(input_tokens=100, cache_write=200, output=10, cache_read=1000))
    expected = (100 * DSH_SAVING_WEIGHTS['input'] + 200 * DSH_SAVING_WEIGHTS['cache_write']
                + 10 * DSH_SAVING_WEIGHTS['output'] + 1000 * DSH_SAVING_WEIGHTS['cache_read'])
    assert _summary()['units'] == pytest.approx(expected)


def test_reply_written_as_several_lines_with_same_id_counted_once():
    """Один ответ — несколько строк в транскрипте (по блоку содержимого) с одним `id`: без
    отбора по `id` счёт выходит в разы больше."""
    reply = _reply(input_tokens=50, cache_write=0, cache_read=700, output=5, mid='msg-1')
    _transcript(reply, reply, reply)
    summary = _summary()
    assert summary['tokens_in'] == 50 and summary['tokens_out'] == 5


def test_different_replies_sum_up():
    _transcript(_reply(mid='msg-1', input_tokens=50, output=5),
                _reply(mid='msg-2', input_tokens=20, cache_write=8, output=2))
    summary = _summary()
    assert summary['tokens_in'] == 78 and summary['tokens_out'] == 7


def test_entry_without_usage_changes_nothing():
    _transcript({'type': 'user', 'timestamp': _iso(NOW), 'message': {'role': 'user', 'content': 'привет'}})
    summary = _summary()
    assert summary['tokens_in'] == 0 and summary['tokens_out'] == 0 and summary['units'] == 0


def test_broken_line_is_skipped_and_the_rest_counted():
    path = _transcript(_reply(input_tokens=30, output=3))
    path.write_text('{битый json\n' + path.read_text(encoding='utf-8'), encoding='utf-8')
    assert _summary()['tokens_in'] == 30


# ————— дочитывание —————

def test_second_call_adds_only_lines_written_since_the_first():
    _transcript(_reply(mid='msg-1', input_tokens=50, output=5))
    assert _summary()['tokens_in'] == 50

    _transcript(_reply(mid='msg-2', input_tokens=20, output=2), mode='a')

    summary = _summary()
    assert summary['tokens_in'] == 70 and summary['tokens_out'] == 7


def test_rescan_of_unchanged_transcript_changes_nothing():
    _transcript(_reply(input_tokens=50, output=5))
    first = _summary()
    assert _summary() == first


def test_last_incomplete_line_waits_for_the_rest():
    """Строку дописывают — половину счёта не делаем, дочитываем в следующий раз."""
    path = _transcript(_reply(mid='msg-1', input_tokens=50, output=5))
    assert _summary()['tokens_in'] == 50
    half = json.dumps(_reply(mid='msg-2', input_tokens=400, output=40), ensure_ascii=False)[:20]
    with open(path, 'a', encoding='utf-8') as handle:
        handle.write(half)
    assert _summary()['tokens_in'] == 50
    with open(path, 'a', encoding='utf-8') as handle:
        handle.write(json.dumps(_reply(mid='msg-2', input_tokens=400, output=40), ensure_ascii=False)[20:] + '\n')
    assert _summary()['tokens_in'] == 450


def test_transcript_rewritten_smaller_is_counted_from_zero():
    _transcript(_reply(mid='msg-1', input_tokens=500, output=50))
    assert _summary()['tokens_in'] == 500
    _transcript(_reply(mid='msg-2', input_tokens=7, output=1))
    assert _summary()['tokens_in'] == 7


def test_totals_survive_between_table_builds():
    _transcript(_reply(input_tokens=50, output=5))
    assert _summary() == _summary()
    assert json.loads(_cache_path().read_text(encoding='utf-8'))[SID]['offset'] > 0


def test_session_without_transcript_is_zeroes_and_no_title(monkeypatch):
    monkeypatch.setattr(tokens, 'claude_session_transcript_path', lambda session_id, cwd='': '')
    summary = _summary()
    assert summary == {'tokens_in': 0, 'tokens_out': 0, 'units': 0.0, 'buckets': {}, 'buckets_in': {},
                       'buckets_out': {}, 'title': '', 'shells': {}, 'wakeup': {}}


def test_session_row_without_id_is_skipped():
    assert tokens.claude_session_tokens([{'sessionId': '', 'cwd': ''}]) == {}


def test_several_sessions_counted_separately(tmp_path, monkeypatch):
    paths = {}
    for sid, tokens_in in {'sess-a': 10, 'sess-b': 20}.items():
        file = tmp_path / f'{sid}.jsonl'
        file.write_text(json.dumps(_reply(input_tokens=tokens_in, output=1), ensure_ascii=False) + '\n',
                        encoding='utf-8')
        paths[sid] = str(file)
    monkeypatch.setattr(tokens, 'claude_session_transcript_path', lambda session_id, cwd='': paths.get(session_id, ''))

    result = tokens.claude_session_tokens([{'sessionId': 'sess-a', 'cwd': ''}, {'sessionId': 'sess-b', 'cwd': ''}])

    assert result['sess-a']['tokens_in'] == 10 and result['sess-b']['tokens_in'] == 20


# ————— заголовок —————

def test_ai_title_is_taken_from_the_last_record():
    _transcript({'type': 'ai-title', 'aiTitle': 'Первая половина'}, {'type': 'ai-title', 'aiTitle': 'Разбор отчёта'},
                _reply(input_tokens=5, output=1))
    assert _summary()['title'] == 'Разбор отчёта'


def test_custom_title_set_by_human_beats_the_ai_one():
    _transcript({'type': 'ai-title', 'aiTitle': 'Придумал Claude'},
                {'type': 'custom-title', 'customTitle': 'Своё название'},
                _reply(input_tokens=5, output=1))
    assert _summary()['title'] == 'Своё название'


def test_custom_title_arrives_under_either_field_name():
    _transcript({'type': 'custom-title', 'title': 'Своё название'})
    assert _summary()['title'] == 'Своё название'


def test_title_written_after_the_count_is_still_read_on_next_pass():
    _transcript(_reply(input_tokens=5, output=1))
    assert _summary()['title'] == ''
    _transcript({'type': 'ai-title', 'aiTitle': 'Дочитанный заголовок'}, mode='a')
    assert _summary()['title'] == 'Дочитанный заголовок'


# ————— фоновые команды —————

def test_background_command_shows_up_when_the_task_number_arrives():
    _transcript(_bash_background('tool-1', description='Собрать логи за ночь', command='collect-logs --night'))
    assert _summary()['shells'] == {}
    _transcript(_bash_result('tool-1', number='7'), mode='a')

    shells = _summary()['shells']
    assert list(shells) == ['7'] and shells['7']['desc'] == 'Собрать логи за ночь'
    assert shells['7']['at'] == pytest.approx(_stamp(NOW), abs=2)


def test_description_falls_back_to_the_command_itself():
    _transcript(_bash_background('tool-1', description='', command='sleep 3600 && echo done'))
    _transcript(_bash_result('tool-1', number='3'), mode='a')
    assert _summary()['shells']['3']['desc'] == 'sleep 3600 && echo done'


def test_long_command_is_cut_to_a_label_length():
    _transcript(_bash_background('tool-1', description='', command='x' * 200))
    _transcript(_bash_result('tool-1', number='3'), mode='a')
    assert _summary()['shells']['3']['desc'] == 'x' * 80


def test_finished_command_leaves_the_list_by_its_number():
    _transcript(_bash_background('tool-1', description='Гнать датасет'), _bash_result('tool-1', number='7'),
                _notification('7'))
    assert _summary()['shells'] == {}


def test_notification_is_idempotent_and_only_removes_its_own_number():
    _transcript(_bash_background('tool-1', description='Первая'), _bash_result('tool-1', number='7'),
                _bash_background('tool-2', description='Вторая'), _bash_result('tool-2', number='8'),
                _notification('7'), _notification('7'))
    assert list(_summary()['shells']) == ['8']


def test_result_of_another_call_never_becomes_a_shell():
    _transcript({'type': 'user', 'timestamp': _iso(NOW),
                 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'tool-_other', 'content': 'ok'}]},
                 'toolUseResult': {'backgroundTaskId': '9'}})
    assert _summary()['shells'] == {}


def test_foreground_command_is_not_a_shell():
    _transcript({'type': 'assistant', 'timestamp': _iso(NOW),
                 'message': {'id': 'msg-1', 'content': [{'type': 'tool_use', 'id': 'tool-1', 'name': 'Bash',
                                                         'input': {'command': 'ls'}}]}})
    _transcript(_bash_result('tool-1', number='5'), mode='a')
    assert _summary()['shells'] == {}


def test_pending_calls_do_not_pile_up_without_answers():
    _transcript(*[_bash_background(f'tool-{number}', description=f'Команда {number}')
                  for number in range(tokens.CLAUDE_SESSION_TOKENS_PENDING + 5)])

    _summary()

    assert len(_cache_state()['pending']) == tokens.CLAUDE_SESSION_TOKENS_PENDING


# ————— следующий круг цели —————

def test_wakeup_is_the_last_schedule_wakeup_plus_clamped_delay():
    _transcript({'type': 'assistant', 'timestamp': _iso(NOW),
                 'message': {'id': 'msg-1', 'content': [{'type': 'tool_use', 'name': 'ScheduleWakeup',
                                                         'input': {'delaySeconds': 900}}]}})
    wakeup = _summary()['wakeup']
    assert wakeup['stop'] is False and wakeup['delay'] == 900
    assert wakeup['at'] == pytest.approx(_stamp(NOW) + 900, abs=2)


@pytest.mark.parametrize('given, clamped', [(5, 60), (99999, 3600), (0, 60)])
def test_wakeup_delay_is_clamped_to_the_allowed_band(given, clamped):
    _transcript({'type': 'assistant', 'timestamp': _iso(NOW),
                 'message': {'id': 'msg-1', 'content': [{'type': 'tool_use', 'name': 'ScheduleWakeup',
                                                         'input': {'delaySeconds': given}}]}})
    assert _summary()['wakeup']['delay'] == clamped


def test_stopped_loop_is_reported_and_the_last_call_wins():
    _transcript({'type': 'assistant', 'timestamp': _iso(NOW - 60),
                 'message': {'id': 'msg-1', 'content': [{'type': 'tool_use', 'name': 'ScheduleWakeup',
                                                         'input': {'delaySeconds': 300}}]}},
                {'type': 'assistant', 'timestamp': _iso(NOW),
                 'message': {'id': 'msg-2', 'content': [{'type': 'tool_use', 'name': 'ScheduleWakeup',
                                                         'input': {'stop': True}}]}})
    assert _summary()['wakeup'] == {'at': 0, 'stop': True, 'delay': 0}


def test_wakeup_survives_the_next_read():
    _transcript({'type': 'assistant', 'timestamp': _iso(NOW),
                 'message': {'id': 'msg-1', 'content': [{'type': 'tool_use', 'name': 'ScheduleWakeup',
                                                         'input': {'delaySeconds': 120}}]}})
    first = _summary()['wakeup']
    assert _summary()['wakeup'] == first


# ————— корзины и окно подписки —————

def test_price_lands_in_ten_minute_buckets_of_its_timestamp():
    _transcript(_reply(mid='msg-old', input_tokens=100, at=NOW - 1800),
                _reply(mid='msg-new', input_tokens=40, at=NOW))
    buckets = _summary()['buckets']
    assert len(buckets) == 2 and sum(buckets.values()) == pytest.approx(140)
    assert buckets[_bucket_at(NOW - 1800)] == pytest.approx(100)
    assert buckets[_bucket_at(NOW)] == pytest.approx(40)


def test_in_and_out_have_their_own_bucket_tables():
    _transcript(_reply(input_tokens=100, cache_write=20, output=6, cache_read=500))
    summary = _summary()
    assert summary['buckets_in'][_bucket_at(NOW)] == 120 and summary['buckets_out'][_bucket_at(NOW)] == 6
    assert summary['buckets'][_bucket_at(NOW)] == pytest.approx(100 + 20 * 1.25 + 6 * 5 + 500 * 0.1)


def test_two_replies_inside_one_bucket_are_summed():
    """Корзина — на кошелёк, а не на ответ: второй ответ за те же десять минут её пополняет."""
    base = int(_bucket_at(NOW - 120))
    _transcript(_reply(mid='msg-1', input_tokens=40, at=base + 10),
                _reply(mid='msg-2', input_tokens=25, at=base + 30))

    assert _summary()['buckets'][str(base)] == pytest.approx(65)


def test_since_sums_only_buckets_inside_the_window():
    buckets = {_bucket_at(NOW - 7200): 50.0, _bucket_at(NOW - 3600): 20.0, _bucket_at(NOW): 5.0}
    assert tokens.claude_session_tokens_since(buckets, NOW - 3600) == pytest.approx(25.0)
    assert tokens.claude_session_tokens_since(buckets, NOW + 60) == pytest.approx(5.0)
    assert tokens.claude_session_tokens_since({}, NOW) == 0


def test_since_takes_the_whole_bucket_it_starts_in():
    """Окно начинается в середине корзины — корзина считается целиком: иначе процент врал бы."""
    edge = int(NOW - NOW % tokens.CLAUDE_SESSION_TOKENS_BUCKET)
    assert tokens.claude_session_tokens_since({str(edge): 9.0, str(edge - 600): 4.0}, edge + 300) == pytest.approx(9.0)


def test_buckets_older_than_the_keep_window_are_dropped():
    """Корзины старше полсуток из сводки долой: окно подписки — 5 ч, дальше процент врал бы."""
    stale = str(_bucket_at(NOW - tokens.CLAUDE_SESSION_TOKENS_KEEP - 600))
    _seed_cache({'path': str(_transcript_path()), 'offset': 0, 'tin': 10, 'tout': 1, 'units': 10.0,
                 'buckets': {stale: 99.0}, 'buckets_in': {stale: 99}, 'buckets_out': {stale: 1},
                 'ids_tail': [], 'ai': '', 'custom': '', 'shells': {}, 'pending': {},
                 'wakeup': {'at': 0, 'stop': False, 'delay': 0}})
    _transcript(_reply(input_tokens=5))

    summary = _summary()

    assert stale not in summary['buckets'] and summary['buckets'][_bucket_at(NOW)] == pytest.approx(5)
    assert summary['tokens_in'] == 15 and summary['units'] == pytest.approx(15)


# ————— пересчёт после обновления формата состояния —————

def test_cache_written_before_the_split_counts_is_recounted_not_doubled():
    """Старая запись без раздельных корзин — состояние старше правки: считаем заново, а не удваиваем."""
    _seed_cache({'path': str(_transcript_path()), 'offset': _transcript_path().stat().st_size,
                 'tin': 999, 'tout': 99, 'units': 999.0, 'buckets': {}, 'ids_tail': [], 'ai': '', 'custom': '',
                 'shells': {}, 'pending': {}, 'wakeup': {'at': 0, 'stop': False, 'delay': 0}})
    _transcript(_reply(input_tokens=50, output=5))
    summary = _summary()
    assert summary['tokens_in'] == 50 and summary['tokens_out'] == 5


def test_wakeup_record_without_delay_is_from_before_the_loop_frequency():
    _seed_cache({'path': str(_transcript_path()), 'offset': _transcript_path().stat().st_size,
                 'tin': 999, 'tout': 99, 'units': 999.0, 'buckets': {}, 'buckets_in': {}, 'buckets_out': {},
                 'ids_tail': [], 'ai': '', 'custom': '', 'shells': {}, 'pending': {},
                 'wakeup': {'at': 5, 'stop': False}})
    _transcript(_reply(input_tokens=50, output=5))
    assert _summary()['tokens_in'] == 50


def test_broken_cache_file_is_treated_as_empty():
    _cache_path().write_text('не json', encoding='utf-8')
    _transcript(_reply(input_tokens=50, output=5))
    assert _summary()['tokens_in'] == 50


def test_ids_tail_forgets_old_ids_after_the_window_of_memory(monkeypatch):
    """Хвост id кольцевой: ответ, вытесненный из памяти, считается снова — иначе хвост длинного
    ответа, пришедший в следующий проход, удваивал бы счёт навсегда."""
    monkeypatch.setattr(tokens, 'CLAUDE_SESSION_TOKENS_IDS', 2)
    reply = _reply(mid='msg-old', input_tokens=10, output=1)
    _transcript(reply, _reply(mid='msg-a', input_tokens=1), _reply(mid='msg-b', input_tokens=1))
    _summary()
    _transcript(reply, mode='a')
    assert _summary()['tokens_in'] == 22


# ————— вспомогательное —————

def _reply(mid='msg-1', input_tokens=0, cache_write=0, cache_read=0, output=0, at=NOW) -> dict:
    """Строка ответа модели с `usage` — как её пишет транскрипт."""
    return {'type': 'assistant', 'timestamp': _iso(at),
            'message': {'id': mid, 'content': [{'type': 'text', 'text': 'готово'}],
                        'usage': {'input_tokens': input_tokens, 'cache_creation_input_tokens': cache_write,
                                  'cache_read_input_tokens': cache_read, 'output_tokens': output}}}


def _bash_background(tool_id, description='', command='collect', at=NOW) -> dict:
    """Вызов Bash фоном — описание есть, номера задачи ещё нет."""
    return {'type': 'assistant', 'timestamp': _iso(at),
            'message': {'id': f'msg-{tool_id}', 'content': [{'type': 'tool_use', 'id': tool_id, 'name': 'Bash',
                                                             'input': {'command': command, 'description': description,
                                                                       'run_in_background': True}}]}}


def _bash_result(tool_id, number, at=NOW) -> dict:
    """Ответ на фоновый вызов — с номером задачи: команда пошла."""
    return {'type': 'user', 'timestamp': _iso(at),
            'message': {'content': [{'type': 'tool_result', 'tool_use_id': tool_id,
                                     'content': 'Background command started'}]},
            'toolUseResult': {'backgroundTaskId': number}}


def _notification(number, at=NOW) -> dict:
    """Уведомление о конце фоновой задачи — приходит дважды, снятие повторное безвредно."""
    return {'type': 'user', 'timestamp': _iso(at),
            'message': {'content': [{'type': 'text',
                                     'text': f'<task-notification>\n<task-id>{number}</task-id>\n'
                                            f'<status>completed</status>\n</task-notification>'}]}}


def _transcript(*lines, mode='w'):
    path = _transcript_path()
    with open(path, mode, encoding='utf-8') as handle:
        for line in lines:
            handle.write(json.dumps(line, ensure_ascii=False) + '\n')
    return path


def _summary(**row_over) -> dict:
    row = {'sessionId': SID, 'cwd': '/w/cai'}
    row.update(row_over)
    return tokens.claude_session_tokens([row])[row['sessionId']]




def _bucket_at(moment) -> str:
    return str(tokens._claude_session_tokens_bucket(_iso(moment)))


def _iso(moment) -> str:
    return datetime.fromtimestamp(moment, timezone.utc).isoformat().replace('+00:00', 'Z')


def _stamp(moment) -> float:
    return tokens._claude_session_tokens_stamp(_iso(moment))


def _cache_path() -> Path:
    return Path(os.path.expanduser(tokens.CLAUDE_SESSION_TOKENS_CACHE))


def _seed_cache(state: dict) -> None:
    """Запись состояния сводки руками — как её оставила прошлая версия модуля."""
    _cache_path().parent.mkdir(parents=True, exist_ok=True)
    _cache_path().write_text(json.dumps({SID: state}), encoding='utf-8')


def _cache() -> dict:
    try:
        return json.loads(_cache_path().read_text(encoding='utf-8'))
    except OSError:
        return {}


def _cache_state() -> dict:
    return _cache()[SID]


def _transcript_path() -> Path:
    return Path(tokens.claude_session_transcript_path(SID, ''))
