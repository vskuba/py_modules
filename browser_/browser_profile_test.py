"""Тесты форензики persistent-профиля — офлайн, профили собраны в tmp_path.

Профили настоящими sqlite-файлами рисует сам тест (Firefox `moz_cookies`, Chromium
`Cookies`, v10-BLOB у localStorage), поэтому читается реальный код чтения, а не
заглушка. Единственная подмена — каталог read-only копий: в `/tmp/.dsh-*` тесты
не пишут.
"""
import json
import os
import sqlite3

import pytest

import browser_.browser_profile as profile_mod
import sqllite3.sqllite3_ as sqllite3_mod
from browser_.browser_profile import (
    BROWSER_PROFILE_COOKIE_TABLES,
    _browser_profile_cookie_schema,
    browser_profile_cookies_db,
    browser_profile_copy_readonly,
    browser_profile_extract,
    browser_profile_origins,
    browser_profile_read_cookies,
    browser_profile_read_localstorage,
)


# ── сборка профиля ──────────────────────────────────────────────────────────


def _v10(pairs: dict) -> bytes:
    """localStorage формата v10: `\\x01 ключ \\x00 значение \\x00` + два f64 на запись."""
    out = b''
    for key, value in pairs.items():
        out += b'\x01' + key.encode('utf-8') + b'\x00' + value.encode('utf-8') + b'\x00' + bytes(16)
    return out


def _run(path: str, statements):
    conn = sqlite3.connect(path)
    try:
        for sql, rows in statements:
            if rows is None:
                conn.execute(sql)
            else:
                conn.executemany(sql, rows)
        conn.commit()
    finally:
        conn.close()


def _ls_db(path: str, pairs: dict, blob: bytes = None):
    """`ls/data.sqlite`: одна запись v10 с BLOB'ом, как его пишет Firefox."""
    if os.path.isfile(path):
        os.remove(path)  # файл перерисовывается целиком: в профиле он всегда новый
    _run(path, [('CREATE TABLE data (key TEXT PRIMARY KEY, value BLOB, expirity INTEGER)', None),
                ('INSERT INTO data VALUES (?, ?, ?)',
                 [('v10', blob if blob is not None else _v10(pairs), 0)])])


def _cookie_db(path: str, table: str, host_column: str, rows):
    """Файл кук: `moz_cookies(host, ...)` у Firefox, `cookies(host_key, ...)` у Chromium."""
    _run(path, [(f'CREATE TABLE {table} ({host_column} TEXT, name TEXT, value TEXT)', None),
                (f'INSERT INTO {table} VALUES (?, ?, ?)', [tuple(r) for r in rows])])


def _profile(tmp_path, ls: dict = None, cookies: str = 'none'):
    """Каталог persistent-профиля: ls — {имя каталога origin'а: {ключ: значение}}."""
    root = tmp_path / 'profile'
    root.mkdir(parents=True, exist_ok=True)

    for origin, pairs in (ls or {}).items():
        folder = root / 'storage' / 'default' / origin / 'ls'
        folder.mkdir(parents=True, exist_ok=True)
        _ls_db(str(folder / 'data.sqlite'), pairs)

    if cookies == 'firefox':
        folder = root / 'storage' / 'default'
        folder.mkdir(parents=True, exist_ok=True)
        _cookie_db(str(folder / 'cookies.sqlite'), 'moz_cookies', 'host',
                   [('app.slack.com', 'd', 'xoxd-superlongvalue'),
                    ('app.slack.com', 'ss', 'ss-secret-value'),
                    ('slack.com', 'other', 'noise')])
    elif cookies == 'chromium':
        folder = root / 'Default' / 'Network'
        folder.mkdir(parents=True, exist_ok=True)
        _cookie_db(str(folder / 'Cookies'), 'cookies', 'host_key',
                   [('app.slack.com', 'd', 'xoxd-superlongvalue')])

    return str(root)


@pytest.fixture
def copies_in_tmp(monkeypatch, tmp_path):
    """Read-only копии чужих БД — в tmp_path; общий `/tmp/.dsh-*` тесты не трогают."""
    real = sqllite3_mod.sqllite3_connect_readonly
    target = str(tmp_path / 'copies')

    def connect(db_path, tmp_dir=''):
        return real(db_path, target)

    monkeypatch.setattr(sqllite3_mod, 'sqllite3_connect_readonly', connect)
    monkeypatch.setattr(profile_mod, 'BROWSER_PROFILE_TMP_DIR', target)
    return target


# ── поиск файла кук ─────────────────────────────────────────────────────────


def test_cookies_db_prefers_firefox_layout(tmp_path):
    root = _profile(tmp_path, cookies='firefox')
    chromium = os.path.join(root, 'Default', 'Network')
    os.makedirs(chromium, exist_ok=True)
    open(os.path.join(chromium, 'Cookies'), 'w').close()

    assert browser_profile_cookies_db(root) == os.path.join(root, 'storage', 'default', 'cookies.sqlite')


def test_cookies_db_falls_to_chromium_layout(tmp_path):
    root = _profile(tmp_path, cookies='chromium')

    assert browser_profile_cookies_db(root) == os.path.join(root, 'Default', 'Network', 'Cookies')


def test_cookies_db_empty_profile_is_empty_string(tmp_path):
    assert browser_profile_cookies_db(str(tmp_path)) == ''


def test_cookies_db_does_not_invent_a_file(tmp_path):
    # Каталог с таким именем — не файл: вернуть его нельзя.
    folder = tmp_path / 'profile' / 'cookies.sqlite'
    folder.mkdir(parents=True)

    assert browser_profile_cookies_db(str(tmp_path / 'profile')) == ''


# ── перечень хранилищ ───────────────────────────────────────────────────────


def test_origins_missing_directory_is_error(tmp_path):
    rows, err = browser_profile_origins(str(tmp_path / 'нет-такого'))

    assert rows is None and 'нет каталога профиля' in err


def test_origins_empty_profile_is_error(tmp_path):
    rows, err = browser_profile_origins(_profile(tmp_path))

    assert rows is None
    assert 'ни storage/default/*/ls/data.sqlite, ни cookies' in err


def test_origins_lists_localstorage_and_shared_cookies(tmp_path):
    root = _profile(tmp_path,
                    ls={'https+++app.slack.com': {'xoxc-t': 'секрет'},
                        'https+++example.com': {'k': 'v'}},
                    cookies='firefox')

    rows, err = browser_profile_origins(root)

    assert err is None
    assert {row['origin'] for row in rows} == {'https+++app.slack.com', 'https+++example.com'}
    for row in rows:
        assert row['cookies'] == os.path.join(root, 'storage', 'default', 'cookies.sqlite')
        assert row['localstorage'].endswith(os.path.join('ls', 'data.sqlite'))
        assert os.path.isfile(row['localstorage'])


def test_origins_cookies_only_profile_has_single_anonymous_row(tmp_path):
    root = _profile(tmp_path, cookies='firefox')

    rows, err = browser_profile_origins(root)

    assert err is None and len(rows) == 1
    assert rows[0]['origin'] == '' and rows[0]['localstorage'] is None


def test_origins_ignores_data_sqlite_outside_ls_folder(tmp_path):
    root = _profile(tmp_path)
    stray = os.path.join(root, 'storage', 'default', 'https+++example.com')
    os.makedirs(stray, exist_ok=True)
    open(os.path.join(stray, 'data.sqlite'), 'w').close()

    rows, err = browser_profile_origins(root)

    assert rows is None and 'ни storage' in err


def test_origins_localstorage_only_profile_has_no_cookie_file(tmp_path):
    root = _profile(tmp_path, ls={'https+++example.com': {'k': 'v'}})

    rows, err = browser_profile_origins(root)

    assert err is None and rows[0]['cookies'] is None


# ── localStorage ────────────────────────────────────────────────────────────


def test_read_localstorage_reads_v10_blob(tmp_path, copies_in_tmp):
    db = os.path.join(_profile(tmp_path, ls={'https+++example.com': {'a': '1', 'xoxc-t': 'токен'}}),
                      'storage', 'default', 'https+++example.com', 'ls', 'data.sqlite')

    kv, err = browser_profile_read_localstorage(db)

    assert err is None and kv == {'a': '1', 'xoxc-t': 'токен'}


def test_read_localstorage_filters_by_prefix(tmp_path, copies_in_tmp):
    db = os.path.join(_profile(tmp_path, ls={'https+++example.com': {'a': '1', 'xoxc-t': 'токен'}}),
                      'storage', 'default', 'https+++example.com', 'ls', 'data.sqlite')

    kv, err = browser_profile_read_localstorage(db, key_prefix='xoxc-')

    assert err is None and kv == {'xoxc-t': 'токен'}


def test_read_localstorage_of_missing_file_is_error(tmp_path, copies_in_tmp):
    kv, err = browser_profile_read_localstorage(os.path.join(str(tmp_path), 'нет.sqlite'))

    assert kv is None and 'нет файла БД' in err


# ── куки ────────────────────────────────────────────────────────────────────


def test_read_cookies_firefox_schema_filtered_by_name(tmp_path, copies_in_tmp):
    db = browser_profile_cookies_db(_profile(tmp_path, cookies='firefox'))

    rows, err = browser_profile_read_cookies(db, names=('d', 'ss'), tmp_dir=copies_in_tmp)

    assert err is None
    assert [(row['name'], row['host']) for row in rows] == [('d', 'app.slack.com'),
                                                           ('ss', 'app.slack.com')]
    assert rows[0]['value_prefix'] == 'xoxd-super'[:10]


def test_read_cookies_chromium_schema_uses_host_key(tmp_path, copies_in_tmp):
    db = browser_profile_cookies_db(_profile(tmp_path, cookies='chromium'))

    rows, err = browser_profile_read_cookies(db, names=(), tmp_dir=copies_in_tmp)

    assert err is None and rows == [{'name': 'd', 'host': 'app.slack.com', 'value_prefix': 'xoxd-super'}]


def test_read_cookies_without_names_returns_every_row(tmp_path, copies_in_tmp):
    db = browser_profile_cookies_db(_profile(tmp_path, cookies='firefox'))

    rows, err = browser_profile_read_cookies(db, names=(), tmp_dir=copies_in_tmp)

    assert err is None and {row['name'] for row in rows} == {'d', 'ss', 'other'}


def test_read_cookies_value_never_exceeds_ten_chars(tmp_path, copies_in_tmp):
    db = os.path.join(str(tmp_path), 'cookies.sqlite')
    _cookie_db(db, 'moz_cookies', 'host', [('h', 'd', 'z' * 500)])

    rows, err = browser_profile_read_cookies(db, names=('d',), tmp_dir=copies_in_tmp)

    assert err is None and rows[0]['value_prefix'] == 'z' * 10


def test_read_cookies_of_unknown_schema_is_error(tmp_path, copies_in_tmp):
    db = os.path.join(str(tmp_path), 'cookies.sqlite')
    _run(db, [('CREATE TABLE weird (a TEXT)', None)])

    rows, err = browser_profile_read_cookies(db, tmp_dir=copies_in_tmp)

    assert rows is None and 'куки не прочитались' in err


def test_read_cookies_of_missing_file_is_error(tmp_path, copies_in_tmp):
    rows, err = browser_profile_read_cookies(os.path.join(str(tmp_path), 'нет.sqlite'),
                                             tmp_dir=copies_in_tmp)

    assert rows is None and 'нет файла БД' in err


def test_cookie_schema_recognises_both_browsers(tmp_path, copies_in_tmp):
    for table, host_column in BROWSER_PROFILE_COOKIE_TABLES:
        db = os.path.join(str(tmp_path), f'{table}.sqlite')
        _cookie_db(db, table, host_column, [('h', 'd', 'v')])

        conn, err = sqllite3_mod.sqllite3_connect_readonly(db, copies_in_tmp)
        assert err is None
        assert _browser_profile_cookie_schema(conn) == (table, host_column)
        conn.close()


def test_cookie_schema_defaults_to_firefox(tmp_path, copies_in_tmp):
    db = os.path.join(str(tmp_path), 'пусто.sqlite')
    _run(db, [('CREATE TABLE empty_table (a TEXT)', None)])

    conn, err = sqllite3_mod.sqllite3_connect_readonly(db, copies_in_tmp)
    assert err is None
    assert _browser_profile_cookie_schema(conn) == ('moz_cookies', 'host')
    conn.close()


# ── сырой скан токенов ──────────────────────────────────────────────────────


def test_extract_finds_token_in_localstorage_and_reports_no_value(tmp_path, copies_in_tmp):
    root = _profile(tmp_path, ls={'https+++app.slack.com': {}})
    ls_db = os.path.join(root, 'storage', 'default', 'https+++app.slack.com', 'ls', 'data.sqlite')
    _ls_db(ls_db, {}, blob=_v10({'xoxc-t': 'xoxc-' + 'A' * 200}))

    rows, err = browser_profile_extract(root, host='app.slack.com')

    assert err is None and len(rows) == 1
    assert rows[0]['file'] == ls_db
    assert rows[0]['table'] == 'data'
    assert rows[0]['value_prefix'] == '\x01xoxc-t\x00xo'
    assert 'A' * 200 not in json.dumps(rows, ensure_ascii=False)


def test_extract_skips_other_hosts_localstorage(tmp_path, copies_in_tmp):
    root = _profile(tmp_path, ls={'https+++example.com': {}})
    ls_db = os.path.join(root, 'storage', 'default', 'https+++example.com', 'ls', 'data.sqlite')
    _ls_db(ls_db, {}, blob=_v10({'ct-token': 'ct-' + 'B' * 64}))

    rows, err = browser_profile_extract(root, host='app.slack.com')
    assert err is None and rows == []

    rows, err = browser_profile_extract(root, host='')
    assert err is None and [row['key'] for row in rows] == ['ct-token']


def test_extract_scans_cookies_once_even_for_many_origins(tmp_path, copies_in_tmp):
    # Файл кук один на весь профиль, а строк origin'ов много — скан не должен дублироваться.
    db = os.path.join(str(tmp_path), 'cookies.sqlite')
    _run(db, [('CREATE TABLE moz_cookies (host TEXT, name TEXT, value BLOB)', None),
              ('INSERT INTO moz_cookies VALUES (?, ?, ?)',
               [('app.slack.com', 'd', b'xoxd-' + b'C' * 100)])])
    root = _profile(tmp_path, ls={'https+++app.slack.com': {}, 'https+++example.com': {}})
    placed = os.path.join(root, 'storage', 'default', 'cookies.sqlite')
    os.replace(db, placed)

    rows, err = browser_profile_extract(root, host='app.slack.com')

    assert err is None
    assert [row['file'] for row in rows].count(placed) == 1


def test_extract_reports_broken_storage_file(tmp_path, copies_in_tmp):
    root = _profile(tmp_path, ls={'https+++app.slack.com': {}})
    ls_db = os.path.join(root, 'storage', 'default', 'https+++app.slack.com', 'ls', 'data.sqlite')
    with open(ls_db, 'wb') as handle:
        handle.write(b'this is not a sqlite database' * 40)

    rows, err = browser_profile_extract(root, host='app.slack.com')

    assert rows is None and err


def test_extract_without_profile_is_error(tmp_path, copies_in_tmp):
    rows, err = browser_profile_extract(str(tmp_path / 'нет'))

    assert rows is None and 'нет каталога профиля' in err


# ── мост к read-only копии ──────────────────────────────────────────────────


def test_copy_readonly_duplicates_the_file(tmp_path, copies_in_tmp):
    db = os.path.join(str(tmp_path), 'data.sqlite')
    _run(db, [('CREATE TABLE t (a INTEGER)', None)])

    copy, err = browser_profile_copy_readonly(db, tmp_dir=copies_in_tmp)

    assert err is None and os.path.isfile(copy) and copy != db
    assert os.path.getsize(copy) == os.path.getsize(db)


def test_copy_readonly_of_missing_file_is_error(tmp_path, copies_in_tmp):
    copy, err = browser_profile_copy_readonly(os.path.join(str(tmp_path), 'нет.sqlite'),
                                              tmp_dir=copies_in_tmp)

    assert copy is None and 'нет файла БД' in err
