"""Тесты slack_render: разбор JSON-дампа переписки в дайджест и в текст (без сети).

Никакого Slack не трогаем — на вход подаются те же JSON-дампы `conversations.history`,
которые модуль и должен разбирать; проверяются формат строк, авторство, цитаты,
обрезка и пути ошибок.
"""
import json

import pytest

from slack_.slack_render import (
    _slack_render_author,
    _slack_render_load,
    slack_render_digest,
    slack_render_history,
    slack_render_ts,
)

MSG_1 = {'ts': '1700000000.000200', 'user': 'U1', 'user_profile': {'real_name': 'Ann Potts'},
         'text': 'привет\n   мир'}
MSG_2 = {'ts': '1699999900', 'user': 'U2', 'username': 'bob', 'text': '> цитата анна',
         'files': [{'name': 'log.txt'}]}


# ————— метка времени —————

def test_render_ts_formats_as_utc_wall_clock():
    """Дробные секунды epoch → «YYYY-MM-DD HH:MM:SS UTC»."""
    assert slack_render_ts('1795013580.000200') == '2026-11-18 14:53:00 UTC'
    assert slack_render_ts(1700000000) == '2023-11-14 22:13:20 UTC'


def test_render_ts_non_numeric_passes_through():
    """Не-число не роняет разбор: как пришло, так и ушло."""
    assert slack_render_ts('abc') == 'abc'
    assert slack_render_ts(None) == 'None'


# ————— разбор дампа —————

def test_load_accepts_dict_with_messages_events_or_threads():
    """Три ключа-обёртки равноправны; приоритет — messages."""
    for key in ('messages', 'events', 'threads'):
        messages, err = _slack_render_load(json.dumps({'ok': True, key: [MSG_1]}))
        assert (messages, err) == ([MSG_1], None), key
    messages, _ = _slack_render_load(json.dumps({'messages': [MSG_1], 'events': [MSG_2]}))
    assert messages == [MSG_1]


def test_load_accepts_bare_list_and_bytes():
    messages, err = _slack_render_load(json.dumps([MSG_1]).encode('utf-8'))
    assert (messages, err) == ([MSG_1], None)


def test_load_rejects_non_json_and_wrong_shapes():
    text, err = _slack_render_load('не json приехали')
    assert text is None and 'не JSON' in err
    assert 'нет списков сообщений' in _slack_render_load('{"ok": true}')[1]
    assert 'не список' in _slack_render_load('5')[1]
    assert 'str|bytes' in _slack_render_load({'messages': []})[1]


# ————— автор —————

def test_author_prefers_profile_names_then_logins():
    """real_name > display_name (в user_profile) > username…; без всего — «неизвестный автор»."""
    assert _slack_render_author(MSG_1) == 'Ann Potts'
    assert _slack_render_author({'user_profile': {'display_name': 'Ann'}, 'username': 'ann'}) == 'Ann'
    assert _slack_render_author(MSG_2) == 'bob'
    assert _slack_render_author({'bot_id': 'B1'}) == 'B1'
    assert _slack_render_author({}) == 'неизвестный автор'


# ————— история —————

def test_history_line_one_per_message_collapsed_text():
    """Один message — одна строка: `[время UTC] автор: текст`, переносы схлопнуты."""
    text, err = slack_render_history(json.dumps({'ok': True, 'messages': [MSG_1, MSG_2]}))
    assert err is None
    assert text.splitlines() == [
        '[2023-11-14 22:13:20 UTC] Ann Potts: привет мир',
        '[2023-11-14 22:11:40 UTC] bob: > цитата анна file: log.txt',
    ]


def test_history_empty_dump_is_empty_text_not_error():
    assert slack_render_history('[]') == ('', None)
    assert slack_render_history('{"ok": true, "messages": []}') == ('', None)


def test_history_error_propagates_from_loader():
    text, err = slack_render_history('не json')
    assert text is None and 'не JSON' in err


def test_history_non_dict_rows_marked_not_crashed():
    """Голые строки/числа в списке — пометка строкой, разбор живёт дальше."""
    text, err = slack_render_history('[1, "текст сообщения", {"ts": "1700000000", "user": "U", "text": "ок"}]')
    assert err is None
    lines = text.splitlines()
    assert lines[0] == '(строка дампа без JSON-объекта: 1)'
    assert lines[1] == '(строка дампа без JSON-объекта: текст сообщения)'
    assert lines[2].endswith('] U: ок')


def test_history_tags_bots_threads_and_merges():
    """(бот) — по bot_id/subtype/иконке; тред — только когда thread_ts != ts; склейка — по флагу."""
    bot = {'ts': '1700000000', 'bot_id': 'B1', 'text': 'report'}
    bot_icon = {'ts': '1700000000', 'text': 'ping', 'icons': {'emoji': ':bell:'}}
    thread = {'ts': '1700000300', 'user': 'U1', 'thread_ts': '1700000000', 'text': 'в треде'}
    root = {'ts': '1700000000', 'user': 'U1', 'thread_ts': '1700000000',
            'is_msg_merged': True, 'text': 'корень'}
    human = {'ts': '1700000000', 'user': 'U1', 'text': 'обычная'}
    text, _ = slack_render_history(json.dumps([bot, bot_icon, thread, root, human]))
    lines = text.splitlines()
    assert lines[0].startswith('[2023-11-14 22:13:20 UTC] B1 (бот): ')
    assert '(бот)' in lines[1]
    assert 'U1(тред с 2023-11-14 22:13:20 UTC):' in lines[2]
    assert '(тред с' not in lines[3] and '(склейка' in lines[3]
    assert '(бот)' not in lines[4] and '(тред' not in lines[4]


def test_history_truncates_body_not_the_head():
    """Тело длиннее max_len — «…[обр.]» на теле, шапка `[время] автор:` целая."""
    body = 'x' * 20
    dump = json.dumps({'messages': [{'ts': '1700000000', 'user': 'U', 'text': body}]})
    line, _ = slack_render_history(dump, max_len=9)
    assert line == '[2023-11-14 22:13:20 UTC] U: ' + 'x' * 9 + '…[обр.]'
    assert 'обр.' not in slack_render_history(dump, max_len=20)[0]


def test_history_files_dedup_and_fallback_names():
    """Имя > title > «вложение»; дубли одного имени — один раз."""
    msg = {'ts': '1700000000', 'user': 'U', 'text': 'файлы',
           'files': [{'name': 'a.png'}, {'name': 'a.png'}, {'title': 'b.txt'}, {}]}
    line, _ = slack_render_history(json.dumps([msg]))
    assert line.endswith('file: a.png, b.txt, вложение')


def test_history_attachments_appended_with_fallback_chain():
    """title > fallback > text > «attach» — каждое вложение отдельной меткой."""
    msg = {'ts': '1700000000', 'user': 'U', 'text': 'алерт',
           'attachments': [{'text': 'текст вложения'}, {'title': 'заголовок'}, {}]}
    line, _ = slack_render_history(json.dumps([msg]))
    assert line.endswith('| вложение: текст вложения | вложение: заголовок | вложение: attach')


# ————— дайджест —————

def test_digest_counts_authors_and_spans_period():
    """Счёт по авторам (убыв.), период — min..max по ts, цитаты и файлы посчитаны."""
    messages = [MSG_1,
                {'ts': '1700000300', 'user': 'U1', 'user_profile': {'real_name': 'Ann Potts'},
                 'text': 'ещё'},
                MSG_2]
    text, err = slack_render_digest(json.dumps({'ok': True, 'messages': messages}))
    assert err is None
    assert text.splitlines() == [
        'сообщений: 3',
        '       2  Ann Potts',
        '       1  bob',
        'период: 2023-11-14 22:11:40 UTC .. 2023-11-14 22:18:20 UTC',
        'цитат («>» в начале): 1',
        'файлов: 1',
    ]


def test_digest_counts_junk_rows_but_skips_them_from_stats():
    """Мусорная строка — в «сообщений», но не в авторах и не в периоде."""
    text, _ = slack_render_digest('[%s, 42]' % json.dumps(MSG_1))
    assert text.splitlines()[0] == 'сообщений: 2'
    assert 'неизвестный автор' not in text
    assert 'период:' in text


def test_digest_without_timestamps_omits_period_line():
    text, _ = slack_render_digest(json.dumps([{'user': 'U', 'text': 'без времени'}]))
    assert 'период:' not in text and 'сообщений: 1' in text


@pytest.mark.parametrize('bad', ['не json', {'ключ': 'нет списков'}])
def test_digest_error_paths_match_history(bad):
    """Одни и те же завалы у history и digest — одна ошибка на двоих."""
    text, err = slack_render_digest(bad)
    assert text is None
    assert err == slack_render_history(bad)[1]
