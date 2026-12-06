"""Тесты `telegram_ask`: обмен репликами с ботом — офлайн, клиент и часы подставные.

Telethon не поднимается, живых ожиданий нет: `asyncio` модуля подменено так, что
`sleep` двигает виртуальные секунды, — 40-секундный `wait` и `idle`-передышка
проверяются мгновенно. Решения слоя и проверяем: от куда считать новое, когда бот
«замолчал», что писать в файлы и в сводку.
"""
import asyncio
import json

import telegram_.telegram_ask as m
import telegram_.telegram_session as session_mod


class _FakeAsyncio:
    """`asyncio` модуля: sleep двигает время, `time()` — его же счётчик."""

    def __init__(self):
        self.now = 0.0

    def get_running_loop(self):
        return self

    def time(self):
        return self.now

    async def sleep(self, seconds):
        self.now += seconds


class _Msg:
    def __init__(self, id, text='ответ бота', date='2026-01-01 10:00:00'):
        self.id, self.text, self.date = id, text, date


class _Client:
    """Клиент Telethon подделка.

    `older` — что лежало в чате до запроса; `bot` — ответы: id → с какого опроса
    видны; `answers` — для `_run`: текст запроса → сколько реплик бот даст.
    """

    def __init__(self, older=(), bot=None, answers=None):
        self.msgs = {i: _Msg(i, 'до запроса') for i in older}
        self.bot = dict(bot or {})
        for i in self.bot:
            self.msgs[i] = _Msg(i)
        self.answers = answers or {}
        self._last = max(older, default=0)   # id реальных сообщений; ответы бота — после них
        self.polls = 0
        self.since_seen = []
        self.limits = []
        self.sent = None
        self.disconnected = False

    async def get_entity(self, bot):
        return 'chat:' + bot

    async def send_message(self, chat, text):
        self._last += 1
        self.sent = _Msg(self._last, text)
        self.msgs[self.sent.id] = self.sent
        for _ in range(self.answers.get(text, 0)):
            self._last += 1
            self.msgs[self._last] = _Msg(self._last)
            self.bot[self._last] = self.polls + 1
        return self.sent

    def iter_messages(self, chat, limit=None, min_id=0, ids=None):
        if ids is None:
            self.polls += 1                # счёт на обходы: второй проход за текстом — не новый обход
            live = [msg for i, msg in self.msgs.items()
                    if i not in self.bot or self.polls >= self.bot[i]]
            self.since_seen.append(min_id)
            self.limits.append(limit)
            picked = sorted((msg for msg in live if msg.id > min_id),
                            key=lambda msg: msg.id, reverse=True)[:limit]
        else:
            picked = [self.msgs[i] for i in sorted(ids)]

        async def _gen():
            for msg in picked:
                yield msg

        return _gen()

    async def disconnect(self):
        self.disconnected = True


# ————— отметка «отсюда считаем» —————

def test_start_returns_last_message_id(monkeypatch):
    """Отметка — id последнего сообщения чата; ход за ним — один, limit=1."""
    monkeypatch.setattr(m, 'asyncio', _FakeAsyncio())
    client = _Client(older=[900, 914])

    assert asyncio.run(m.telegram_ask_start(client, 'botX')) == 914
    assert client.limits == [1]


def test_start_on_empty_chat_is_zero(monkeypatch):
    """Пустой чат — отметка 0: считать придётся от собственного отправления."""
    monkeypatch.setattr(m, 'asyncio', _FakeAsyncio())

    assert asyncio.run(m.telegram_ask_start(_Client(), 'botX')) == 0


# ————— отправка и ожидание ответа —————

def test_send_collects_new_reply_exactly_once(monkeypatch):
    """Ответ после отправки — одна строка, несмотря на повторные опросы; своё не в счёт."""
    monkeypatch.setattr(m, 'asyncio', _FakeAsyncio())
    client = _Client(older=[900], bot={1002: 1})

    res = asyncio.run(m.telegram_ask_send(client, 'botX', 'запрос', wait=20, idle=4))

    assert res['ok'] is True and res['error'] == ''
    assert res['replies'] == [{'id': 1002, 'date': '2026-01-01 10:00:00', 'text': 'ответ бота'}]
    # своё сообщение (id 901) — нижняя граница опроса, а не реплика бота
    assert client.since_seen[0] == 901


def test_send_gathers_whole_card_and_keeps_order(monkeypatch):
    """Карточка из нескольких сообщений доезжает рывками: все реплики, по id, пустой текст жив."""
    monkeypatch.setattr(m, 'asyncio', _FakeAsyncio())
    client = _Client(older=[900], bot={1002: 1, 1003: 3})
    client.msgs[1003].text = None

    res = asyncio.run(m.telegram_ask_send(client, 'botX', 'запрос', wait=20, idle=4))

    assert [r['id'] for r in res['replies']] == [1002, 1003]
    assert res['replies'][1]['text'] == ''


def test_send_silence_is_answered_no_error_row(monkeypatch):
    """За `wait` тишина — `ok=False`, «нет ответа», опросов ровно `wait/2`: не быстрее и не дольше."""
    monkeypatch.setattr(m, 'asyncio', _FakeAsyncio())
    client = _Client(older=[900])

    res = asyncio.run(m.telegram_ask_send(client, 'botX', 'запрос', wait=6, idle=4))

    assert res == {'ok': False, 'replies': [], 'error': 'нет ответа'}
    assert client.polls == 3


def test_send_idle_waits_for_the_next_piece(monkeypatch):
    """Тишина `idle` после последней реплики закрывает обмен: лишнего не ждём до `wait`."""
    monkeypatch.setattr(m, 'asyncio', _FakeAsyncio())
    client = _Client(older=[900], bot={1002: 1})

    asyncio.run(m.telegram_ask_send(client, 'botX', 'запрос', wait=40, idle=4))

    # ответ на опросе 1 (t=2), тишина до t=6 — выход раньше дедлайна 40 с
    assert client.polls == 3


def test_send_skips_answers_older_than_mark(monkeypatch):
    """`mark` — watermark прошлого обмена: реплики до него не считаются ответом сейчас."""
    monkeypatch.setattr(m, 'asyncio', _FakeAsyncio())
    client = _Client(older=[900], bot={1002: 1, 1003: 1})

    res = asyncio.run(m.telegram_ask_send(client, 'botX', 'запрос', mark=1002,
                                          wait=10, idle=4))

    assert [r['id'] for r in res['replies']] == [1003]


def test_send_mark_ahead_of_the_chat_is_silence(monkeypatch):
    """Отметка дальше всех сообщений — новых нет по определению: молчание, не ошибка."""
    monkeypatch.setattr(m, 'asyncio', _FakeAsyncio())
    client = _Client(older=[900], bot={1002: 1})

    res = asyncio.run(m.telegram_ask_send(client, 'botX', 'запрос', mark=99999,
                                          wait=4, idle=4))

    assert res['ok'] is False and res['error'] == 'нет ответа'


def test_send_cap_stops_at_newest_messages(monkeypatch):
    """`cap` — потолок собрать за обмен: дальше самой свежей пачки не идём."""
    monkeypatch.setattr(m, 'asyncio', _FakeAsyncio())
    client = _Client(older=[900], bot={1002: 1, 1003: 1})

    res = asyncio.run(m.telegram_ask_send(client, 'botX', 'запрос', wait=4, idle=4, cap=1))

    assert [r['id'] for r in res['replies']] == [1003]
    assert client.limits[0] == 1


# ————— прогон `_run` —————

def test_run_writes_files_counts_silence_and_closes(monkeypatch, tmp_path):
    """CLI-прогон: json на запрос с именем-санитайзером, счётчик молчунов, клиент закрыт."""
    monkeypatch.setattr(m, 'asyncio', _FakeAsyncio())
    monkeypatch.setattr(m, 'config_get', lambda key, *a: '1')
    client = _Client(answers={'ping?': 1})
    monkeypatch.setattr(session_mod, 'telegram_session_start',
                        _fake(lambda *a, **kw: client))

    summary = asyncio.run(m._run('botX', ['ping?', 'quiet!'], str(tmp_path), pause=0))

    assert summary == {'asked': 2, 'silent': 1}
    assert client.disconnected is True
    saved = json.loads((tmp_path / 'ping_.json').read_text(encoding='utf-8'))
    assert saved['query'] == 'ping?' and saved['ok'] is True and len(saved['replies']) == 1
    assert json.loads((tmp_path / 'quiet_.json').read_text(encoding='utf-8'))['ok'] is False


def test_run_truncates_file_name_to_sixty(monkeypatch, tmp_path):
    """Имя файла — 60 знаков максимум: запрос-кирпич не забьёт имя выше лимита ФС-врагов."""
    monkeypatch.setattr(m, 'asyncio', _FakeAsyncio())
    monkeypatch.setattr(m, 'config_get', lambda key, *a: '1')
    long_query = 'q' * 70
    client = _Client(answers={long_query: 0})
    monkeypatch.setattr(session_mod, 'telegram_session_start',
                        _fake(lambda *a, **kw: client))

    asyncio.run(m._run('botX', [long_query], str(tmp_path), pause=0))

    assert (tmp_path / ('q' * 60 + '.json')).is_file()


# ————— подставные —————

def _fake(fn):
    """Синхронная функция как корутина: заглушка `telegram_session_start`."""
    async def coro(*args, **kwargs):
        return fn(*args, **kwargs)

    return coro
