"""Тесты переменных сайта — офлайн: база — подмена с очередью ответов, шифрование настоящее.

Ключ Fernet — тестовый, из окружения теста, поэтому шифрование/расшифровка —
настоящие, а не подставленные: проверяется маскировка секретов в списке, два
кармана значений для прогона, нормализация имён и правила сохранения (пустое
значение не затирает, смена флага переупаковывает).
"""
import asyncio

import pytest
from cryptography.fernet import Fernet

import browser_.browser_site_variable as sv
import browser_.browser_secret as secret


class _Db:
    """Коннект-подмена: запросы пишутся в лог, fetchone берёт ответы из очереди."""

    def __init__(self, rows=None, fetchone=None):
        self.rows = rows if rows is not None else []
        self._fetchone = list(fetchone or [])
        self.queries = []
        self.lastrowid = 7

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def execute(self, sql, params=None):
        self.queries.append((sql, params))

    async def fetchall(self):
        return self.rows

    async def fetchone(self):
        return self._fetchone.pop(0) if self._fetchone else None


@pytest.fixture
def key(monkeypatch):
    """Рабочий ключ секретов: шифрование настоящее, но ключ живёт только в тесте."""
    monkeypatch.setenv(secret.BROWSER_SECRET_ENV_KEY, Fernet.generate_key().decode())


@pytest.fixture
def no_key(monkeypatch):
    monkeypatch.delenv(secret.BROWSER_SECRET_ENV_KEY, raising=False)


def _db(monkeypatch, **kwargs):
    db = _Db(**kwargs)
    monkeypatch.setattr(sv, 'mysql_get_db_async', lambda: db)
    return db


def _row(id_=1, name='login', value='user', is_secret=0, position=0):
    return {'id': id_, 'site_id': 5, 'name': name, 'value': value,
            'is_secret': is_secret, 'description': '', 'position': position,
            'updated_at': None}


# ————— список —————

def test_list_always_masks_secret_values(monkeypatch, key):
    _db(monkeypatch, rows=[_row(), _row(id_=2, name='password',
                                       value=secret.browser_secret_encrypt('pw'), is_secret=1)])

    items = asyncio.run(sv.browser_site_variable_list(5))

    assert items[0]['value'] == 'user'
    assert items[1]['value'] == sv.BROWSER_SITE_VARIABLE_MASK
    assert items[1]['is_secret'] is True


def test_list_decrypts_unmarked_and_reports_unreadable(monkeypatch, key):
    """Открытое значение проходит тот же разбор: метка есть — читаем, не читается — честно говорим."""
    _db(monkeypatch, rows=[_row(value=secret.browser_secret_encrypt('addr')),
                           _row(id_=2, name='x', value='enc:v1:не-шифротекст')])

    items = asyncio.run(sv.browser_site_variable_list(5))
    assert items[0]['value'] == 'addr'
    assert items[1]['value'] == secret.BROWSER_SECRET_UNREADABLE


def test_values_splits_plain_and_secret_both_decrypted(monkeypatch, key):
    _db(monkeypatch, rows=[_row(value='user'),
                           _row(id_=2, name='password', value=secret.browser_secret_encrypt('pw'),
                                is_secret=1)])

    plain, secrets = asyncio.run(sv.browser_site_variable_values(5))
    assert plain == {'login': 'user'}
    assert secrets == {'password': 'pw'}


# ————— сохранение: имя —————

@pytest.mark.parametrize('raw,clean', [('login', 'login'), (' {{my-var_1}} ', 'my-var_1')])
def test_save_normalizes_name_for_reference(monkeypatch, key, raw, clean):
    db = _db(monkeypatch, fetchone=[None, {'next': 0}])
    asyncio.run(sv.browser_site_variable_save(0, 5, raw))
    assert db.queries[-1][1][1] == clean


@pytest.mark.parametrize('bad', ['', '   ', '{{}}', 'a b', 'a{b', 'имя', 'a.b'])
def test_save_rejects_name_unreachable_from_script(monkeypatch, key, bad):
    """Имя — то, что стоит внутри `{{…}}`; пробел или скобка дали бы переменную-призрак."""
    _db(monkeypatch, fetchone=[None])
    with pytest.raises(ValueError):
        asyncio.run(sv.browser_site_variable_save(0, 5, bad))


def test_save_rejects_duplicate_name_inside_site(monkeypatch, key):
    _db(monkeypatch, fetchone=[{'1': 1}])
    with pytest.raises(ValueError, match='уже есть'):
        asyncio.run(sv.browser_site_variable_save(0, 5, 'login'))


# ————— сохранение: значение —————

def test_save_secret_without_key_refuses_loudly(monkeypatch, no_key):
    """Молча положить пароль открытым текстом — худший исход; без ключа — отказ."""
    _db(monkeypatch, fetchone=[None, {'next': 0}])
    with pytest.raises(ValueError, match=secret.BROWSER_SECRET_ENV_KEY):
        asyncio.run(sv.browser_site_variable_save(0, 5, 'pass', 'pw', is_secret=True))


def test_save_secret_stores_ciphertext_with_marker(monkeypatch, key):
    db = _db(monkeypatch, fetchone=[None, {'next': 0}])
    new_id = asyncio.run(sv.browser_site_variable_save(0, 5, 'pass', 'pw', is_secret=True))

    assert new_id == db.lastrowid
    stored = db.queries[-1][1][2]
    assert stored.startswith(secret.BROWSER_SECRET_PREFIX)
    assert secret.browser_secret_decrypt(stored) == 'pw'


def test_save_keeps_stored_value_when_field_not_touched(monkeypatch, key):
    """Пустое значение при прежнем флаге — «не меняли»: прежний шифротекст остаётся."""
    row = _row(id_=4, value='old-stored', is_secret=0)
    db = _db(monkeypatch, fetchone=[row, None])
    asyncio.run(sv.browser_site_variable_save(4, 5, 'login', '', is_secret=False))

    assert 'UPDATE' in db.queries[-1][0]
    assert db.queries[-1][1][2] == 'old-stored'


def test_save_rewraps_value_when_secret_flag_flips(monkeypatch, key):
    """Сняли флажок — значение перекладывается в открытый текст, а не остаётся мусором."""
    row = _row(id_=4, value=secret.browser_secret_encrypt('pw'), is_secret=1)
    db = _db(monkeypatch, fetchone=[row, None])
    asyncio.run(sv.browser_site_variable_save(4, 5, 'pass', '', is_secret=False))
    assert db.queries[-1][1][2] == 'pw'

    row = _row(id_=4, value='pw', is_secret=0)
    db = _db(monkeypatch, fetchone=[row, None])
    asyncio.run(sv.browser_site_variable_save(4, 5, 'pass', '', is_secret=True))
    assert secret.browser_secret_decrypt(db.queries[-1][1][2]) == 'pw'


def test_save_edit_takes_new_value_over_kept(monkeypatch, key):
    row = _row(id_=4, value='old', is_secret=0)
    db = _db(monkeypatch, fetchone=[row, None])
    asyncio.run(sv.browser_site_variable_save(4, 5, 'login', 'new', is_secret=False))
    assert db.queries[-1][1][2] == 'new'


def test_save_edit_missing_variable_raises_key_error(monkeypatch, key):
    _db(monkeypatch, fetchone=[None])
    with pytest.raises(KeyError):
        asyncio.run(sv.browser_site_variable_save(404, 5, 'login', 'x'))


def test_save_position_after_max_or_from_zero(monkeypatch, key):
    db = _db(monkeypatch, fetchone=[None, {'next': 7}])
    asyncio.run(sv.browser_site_variable_save(0, 5, 'a'))
    assert db.queries[-1][1][5] == 7

    db = _db(monkeypatch, fetchone=[None, None])       # у пустого сайта первая — нулевая
    asyncio.run(sv.browser_site_variable_save(0, 5, 'a'))
    assert db.queries[-1][1][5] == 0


# ————— удаление —————

def test_remove_deletes_by_int_id(monkeypatch):
    db = _db(monkeypatch)
    assert asyncio.run(sv.browser_site_variable_remove('42')) is None
    assert 'DELETE' in db.queries[0][0] and db.queries[0][1] == (42,)
