"""Тесты `telegram_dialogs`: вид диалога, фильтр и имя — офлайн, клиент подставной.

Telethon не поднимается: `get_dialogs` отдаёт заготовки entity. Проверяется решение
слоя — как определён вид (класс важнее флагов), что срезал фильтр и чем стало имя.
"""
import asyncio

from telegram_.telegram_dialogs import telegram_dialogs_list


class User:
    """Именно так называется класс Telethon — слой различает личку по имени класса."""

    def __init__(self, id, first_name='Имя', username=None):
        self.id, self.first_name, self.username = id, first_name, username


class Channel:
    def __init__(self, id, title, username=None, broadcast=False, megagroup=False):
        self.id, self.title, self.username = id, title, username
        self.broadcast, self.megagroup = broadcast, megagroup


class Chat:
    """Малый чат: ни флага, ни вещания — по остатку это `group`."""

    def __init__(self, id, title, username=None):
        self.id, self.title, self.username = id, title, username


class _Dialog:
    def __init__(self, entity):
        self.entity = entity


class _Client:
    def __init__(self, entities):
        self._entities = entities

    async def get_dialogs(self):
        return [_Dialog(e) for e in self._entities]


def _list(entities, kind=''):
    return asyncio.run(telegram_dialogs_list(_Client(entities), kind))


def test_kinds_split_by_class_and_flags():
    """Личка — по классу `User`, канал — по `broadcast`, мегагруппа — по `megagroup`, прочее — группа."""
    rows = _list([User(1, 'Тетя'), Channel(2, 'Новости', broadcast=True),
                  Channel(3, 'Рабочая', megagroup=True), Chat(4, 'Семейный')])

    assert [r['kind'] for r in rows] == ['user', 'channel', 'megagroup', 'group']
    assert [r['name'] for r in rows] == ['Тетя', 'Новости', 'Рабочая', 'Семейный']
    assert [r['id'] for r in rows] == [1, 2, 3, 4]


def test_broadcast_wins_over_megagroup():
    """Оба флага разом — это канал: ветка вещания идёт раньше мегагруппы."""
    [row] = _list([Channel(5, 'Гибрид', broadcast=True, megagroup=True)])

    assert row['kind'] == 'channel'


def test_filter_keeps_only_wanted_kinds_with_spaces():
    """Фильтр через запятую с пробелами — оставляет названные виды, прочее режет."""
    entities = [User(1), Channel(2, 'К', broadcast=True),
                Channel(3, 'М', megagroup=True), Chat(4, 'Г')]
    rows = _list(entities, 'channel, megagroup')

    assert [r['kind'] for r in rows] == ['channel', 'megagroup']


def test_filter_user_only():
    """Один `user` — из четырёх диалогов остаётся личка."""
    rows = _list([User(1), Channel(2, 'К', broadcast=True),
                  Channel(3, 'М', megagroup=True), Chat(4, 'Г')], 'user')

    assert [r['name'] for r in rows] == ['Имя']


def test_empty_kind_keeps_everything_including_empty_rows():
    """Фильтр пуст — не отбрасывается ничего; пустой список диалогов — пустой ответ."""
    assert len(_list([User(1), Chat(2, 'Г')], '')) == 2
    assert _list([]) == []


def test_name_falls_back_from_title_to_first_name_to_str():
    """Имя: `title`, нет — `first_name`, нет — `str(entity)`: строка без имени не теряется."""
    class Blank:                      # ни title, ни first_name
        pass

    quiet = Channel(1, '')            # title пустой, first_name у канала нет
    rows = _list([quiet, User(2, 'Ирина'), Blank()])

    assert rows[0]['name'] == str(quiet)
    assert rows[1]['name'] == 'Ирина'
    assert rows[2]['name'] == str(rows[2]['entity'])


def test_username_none_becomes_empty_string():
    """`username=None` (приватный) — пустая строка, а не None: печать и склейка не ломаются."""
    [row] = _list([Channel(1, 'Тихий')])

    assert row['username'] == ''


def test_username_arrives_as_plain_field():
    """Username entity — как есть, без `@`: его добавляет тот, кто печатает."""
    [row] = _list([Channel(1, 'Канал', username='news')])

    assert row['username'] == 'news'


def test_entity_object_survives_for_reuse():
    """`entity` — тот же объект: его несут в `iter_participants` без резолва имени."""
    channel = Channel(9, 'Канал')
    [row] = _list([channel])

    assert row['entity'] is channel
