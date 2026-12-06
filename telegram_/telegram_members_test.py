"""Тесты `telegram_members`: нормализация номеров, дубли, сорванный канал — офлайн, клиент подставной.

Telethon не поднимается: `get_entity` и `iter_participants` — подделка, а `phone_parse`
настоящий: проверяется решение слоя, а не библиотека — что попадёт в строки базы,
что в `failed` и что не попадёт вовсе.
"""
import asyncio

import telegram_.telegram_members as m


class ChatAdminRequiredError(Exception):
    """Та же сигнатура имени, что у Telethon: в `failed` попадает имя класса."""


class _User:
    def __init__(self, id, phone=None, first_name='Иван', last_name='', username=None,
                 is_self=False):
        self.id, self.phone = id, phone
        self.first_name, self.last_name, self.username = first_name, last_name, username
        if is_self:
            setattr(self, 'self', True)      # у Telethon атрибут называется `self`


class _Chat:
    """Entity из `get_dialogs`: имя канала берут из него самого."""

    def __init__(self, title):
        self.title = title


class _Client:
    """Подделка клиента: пользователи по каналам, каналы из `errors` — с отказом."""

    def __init__(self, users=None, errors=()):
        self.users = users or {}
        self.errors = set(errors)
        self.limits = []
        self.queries = []

    async def get_entity(self, channel):
        self.queries.append(channel)
        if channel in self.errors:
            raise ChatAdminRequiredError('You are not a member of this chat')
        return ('entity', channel)

    def iter_participants(self, entity, limit):
        self.limits.append(limit)
        async def gen():
            for user in self.users.get(entity[1], []):
                yield user
        return gen()


def _rows(channels, users=None, errors=(), limit=0, client=None):
    client = client or _Client(users, errors)
    return asyncio.run(m.telegram_members_phones(client, channels, limit)), client


# ————— что попадает в строки —————

def test_visible_phone_is_normalized_with_operator():
    """Локальный `067…` — в мировой `+380…` с оператором; фамилия цела, отчества нет."""
    result, _ = _rows(['@alpha'], {'@alpha': [
        _User(1, '0671234567', 'Оксана', 'Ткаченко')]})

    assert result['rows'] == [{'phone': '+380671234567', 'first_name': 'Оксана',
                               'last_name': 'Ткаченко', 'middle_name': '',
                               'operator_code': '067', 'username': '', 'channel': 'alpha'}]
    assert result['failed'] == []


def test_phoneless_and_self_subscribers_never_reach_rows():
    """Без номера и сам аккаунт — мимо: база номеров, а не список всех подряд."""
    result, _ = _rows(['@alpha'], {'@alpha': [
        _User(1, None), _User(2, '+380501112233', is_self=True),
        _User(3, '+380501112244', 'Пётр')]})

    assert [r['phone'] for r in result['rows']] == ['+380501112244']


def test_unparseable_phone_skips_silently_without_failed():
    """Номер-мусор — не канал-поломка: подписчик мимо строк, `failed` пуст."""
    result, _ = _rows(['@alpha'], {'@alpha': [_User(1, 'не-номер')]})

    assert result == {'rows': [], 'failed': []}


def test_duplicate_phone_across_channels_keeps_first_meeting():
    """Тот же номер в другом оформлении и канале — первая встреча, дубль не строкой."""
    result, _ = _rows(['@alpha', '@beta'], {
        '@alpha': [_User(1, '+380671234567', 'Первый')],
        '@beta': [_User(2, '0671234567', 'Второй')]})

    assert len(result['rows']) == 1
    assert result['rows'][0]['first_name'] == 'Первый' and result['rows'][0]['channel'] == 'alpha'


def test_non_ukrainian_phone_keeps_number_without_operator():
    """Не украинский номер — нормализация своя, `operator_code` пуст: код страны не оператор."""
    result, _ = _rows(['@alpha'], {'@alpha': [_User(1, '+14155552671', 'Don')]})

    assert result['rows'][0]['phone'] == '+14155552671'
    assert result['rows'][0]['operator_code'] == ''


def test_limit_reaches_iter_participants_as_none_or_number():
    """`limit=0` — «сколько отдаст» (None), `limit=3` — ровно 3: Telethon ждёт именно так."""
    _, client = _rows(['@a', '@b'], {}, limit=0)
    assert client.limits == [None, None]

    _, client = _rows(['@a'], {}, limit=3)
    assert client.limits == [3]


# ————— как канал подписывают —————

def test_channel_names_come_from_link_or_tag_or_entity():
    """`@имя`, `t.me/имя/` и ссылка — к одному имени; entity из диалогов — своим `title`."""
    entity = _Chat('Моя група')
    result, _ = _rows(['@chan', 'https://t.me/chan/', 't.me/chan', entity],
                      {'@chan': [_User(1, '0671110000')],
                       'https://t.me/chan/': [_User(2, '0671110001')],
                       't.me/chan': [_User(3, '0671110002')],
                       entity: [_User(4, '0671110003')]})

    assert [r['channel'] for r in result['rows']] == \
        ['chan', 'chan', 'chan', 'Моя група']


def test_original_channel_string_goes_to_get_entity():
    """Правка имени — для ведомости, а ищет Telegram исходную строку: её и несут в API."""
    _, client = _rows(['t.me/chan'], {})

    assert client.queries == ['t.me/chan']


# ————— канал, который не открылся —————

def test_denied_channel_lands_in_failed_others_keep_going():
    """Чужой канал без админства — строка в `failed`, остальные каналы собраны."""
    result, _ = _rows(['@broken', '@alpha'],
                      {'@alpha': [_User(1, '0671234567')]}, errors={'@broken'})

    assert result['rows'][0]['channel'] == 'alpha'
    [fail] = result['failed']
    assert fail['channel'] == 'broken'
    assert fail['err'].startswith('ChatAdminRequiredError:')


def test_row_order_follows_channels_then_users():
    """Порядок строк — каналы по порядку, внутри канала подписчики по порядку отдачи."""
    result, _ = _rows(['@beta', '@alpha'], {
        '@beta': [_User(1, '0670000001'), _User(2, '0670000002')],
        '@alpha': [_User(3, '0670000003')]})

    assert [r['phone'] for r in result['rows']] == \
        ['+380670000001', '+380670000002', '+380670000003']
