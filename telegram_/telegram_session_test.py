"""Тесты `telegram_session`: путь сессии, колбэки входа и ожидание кода — офлайн.

Telethon подставлен точкой входа `TelegramClient`: проверяется то, что решает слой —
`sufix`-чистка пути, приведение `api_id`, проброс кода и пароля колбэками и ветки
ожидания кода (файл появился / не появился / нечем спросить).
"""
import asyncio
from pathlib import Path

import pytest

import telegram_.telegram_session as m


class _Client:
    """Запись аргументов `TelegramClient` и `start()`: сюда слой кладёт путь и колбэки."""

    instances = []

    def __init__(self, session, api_id, api_hash):
        self.session, self.api_id, self.api_hash = session, api_id, api_hash
        self.started = None
        _Client.instances.append(self)

    async def start(self, **kwargs):
        self.started = kwargs
        return True


@pytest.fixture
def fake_telethon(monkeypatch):
    _Client.instances = []
    monkeypatch.setattr('telethon.TelegramClient', _Client)
    return _Client


# ————— путь, ключи и колбэки входа —————

def test_session_path_arrives_without_suffix(fake_telethon, tmp_path):
    """`.session` на входе срезается: Telethon допишет сам, двойного расширения не будет."""
    asyncio.run(m.telegram_session_start('+380670000000', 1, 'h', str(tmp_path / 'acct.session')))

    assert fake_telethon.instances[0].session == str(tmp_path / 'acct')


def test_session_path_without_suffix_untouched(fake_telethon):
    """Путь без расширения остаётся путем: `with_suffix('')` его не кромсает."""
    asyncio.run(m.telegram_session_start('+380670000000', 1, 'h', 'secrets/acct'))

    assert fake_telethon.instances[0].session == 'secrets/acct'


def test_api_id_becomes_number(fake_telethon):
    """`api_id` строкой из CLI доходит до клиента числом."""
    asyncio.run(m.telegram_session_start('+380670000000', '777', 'h', 's'))

    assert fake_telethon.instances[0].api_id == 777


def test_code_and_password_travel_as_callbacks(fake_telethon):
    """Код и пароль — ленивые колбэки: вызванные, они отдают ровно то, что дал вызывающий."""
    asyncio.run(m.telegram_session_start('+380670000000', 1, 'hash', 's',
                                        code='99999', password='2fa'))
    client = fake_telethon.instances[0]

    assert client.started['phone'] == '+380670000000'
    assert client.started['code_callback']() == '99999'
    assert client.started['password']() == '2fa'
    assert client is fake_telethon.instances[0]        # тот же клиент вернулся наружу


def test_callback_without_code_raises_where_telethon_asks(fake_telethon):
    """Ни кода, ни файла: `start()` дёрнет колбэк и получит внятный RuntimeError, не зависнет."""
    asyncio.run(m.telegram_session_start('+380670000000', 1, 'h', 's'))

    with pytest.raises(RuntimeError, match='нет ни кода, ни code_file'):
        fake_telethon.instances[0].started['code_callback']()


def test_started_client_is_returned(fake_telethon):
    """Наружу — тот же экземпляр, чей `start` отработал: на нём дальше MTProto-вызовы."""
    client = asyncio.run(m.telegram_session_start('+380670000000', 1, 'h', 's'))

    assert client is fake_telethon.instances[0] and client.started is not None


# ————— кто я —————

def _client_of(me):
    class _Client:
        async def get_me(self):
            return me

    return _Client()


def test_me_maps_account_fields_with_fallbacks():
    """Сводка аккаунта: отсутствующие поля — пустые строки, `bot` — bool, id как есть."""
    class _Me:
        id = 5
        username = 'vas'
        first_name = 'Вася'
        last_name = None
        phone = None

    class _Bare:                      # ни username, ни phone у объекта нет
        id = 6
        first_name = None
        last_name = None

    got = asyncio.run(m.telegram_session_me(_client_of(_Me())))
    assert got == {'id': 5, 'username': 'vas', 'first_name': 'Вася',
                   'last_name': '', 'phone': '', 'bot': False}

    got = asyncio.run(m.telegram_session_me(_client_of(_Bare())))
    assert got['username'] == '' and got['phone'] == '' and got['bot'] is False

    class _Bot(_Me):
        bot = True

    assert asyncio.run(m.telegram_session_me(_client_of(_Bot())))['bot'] is True


# ————— ожидание кода —————

def test_ready_code_returned_without_any_waiting(monkeypatch):
    """Код дан — ждать нечего: ни сна, ни файла."""
    def no_sleep(_):
        raise AssertionError('спать негде: код готов')

    monkeypatch.setattr(m.time, 'sleep', no_sleep)

    assert m._telegram_session_code('12345', '', 600) == '12345'


def test_no_code_and_no_file_named_says_so():
    """Ни кода, ни адреса файла — слой не гадалка: RuntimeError с объяснением."""
    with pytest.raises(RuntimeError, match='нет ни кода, ни code_file'):
        m._telegram_session_code('', '', 600)


def test_code_read_from_file_and_stripped(tmp_path):
    """Файл с кодом лежит заранее — берутся обрезанные пробелы и переводы строки."""
    path = tmp_path / 'code.txt'
    path.write_text(' 482913\n', encoding='utf-8')

    assert m._telegram_session_code('', str(path), 600) == '482913'


def test_code_appears_midwait(monkeypatch, tmp_path):
    """Хозяин положил код со второй проверки: цикл подхватил его, не дождавшись таймаута."""
    path = tmp_path / 'code.txt'
    path.write_text('', encoding='utf-8')            # есть, но пустой
    ticks = []

    def fake_sleep(step):
        ticks.append(step)
        if len(ticks) == 2:
            path.write_text('97531', encoding='utf-8')

    monkeypatch.setattr(m.time, 'sleep', fake_sleep)

    assert m._telegram_session_code('', str(path), 600) == '97531'
    assert ticks == [m._TELEGRAM_SESSION_CODE_POLL] * 2


def test_code_never_arrives_times_out_naming_file_and_seconds(monkeypatch, tmp_path):
    """Файл пуст всю очередь — TimeoutError с путём и длительностью, а не вечный цикл."""
    path = tmp_path / 'code.txt'
    path.write_text('', encoding='utf-8')
    monkeypatch.setattr(m.time, 'sleep', lambda _: None)

    with pytest.raises(TimeoutError) as caught:
        m._telegram_session_code('', str(path), 6)

    assert str(path) in str(caught.value) and 'за 6 с' in str(caught.value)


def test_missing_file_is_not_a_code_source_yet(monkeypatch, tmp_path):
    """Файла нет вовсе — это не код; до таймаута — тот же TimeoutError."""
    monkeypatch.setattr(m.time, 'sleep', lambda _: None)

    with pytest.raises(TimeoutError):
        m._telegram_session_code('', str(tmp_path / 'ghost.txt'), 2)
