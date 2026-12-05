"""Тесты обхода Диска: разбор номера, поиск папки, обход с путями и группировка — офлайн.

Диск подставной: `google_drive_list` читает плоскую таблицу записей, понимая условия
`name =`, `mimeType` и `'id' in parents` так же, как живой Drive; `google_drive_file`
подменён всегда — сеть не дёргается ни при каком входе. Проверяются решения обхода:
чем является «номер», порядок заходов и потолок глубины.
"""
import asyncio
import re

import google_drive_.google_drive_walk as gw
from google_drive_.google_drive_ import GOOGLE_DRIVE_FOLDER_MIME
from google_drive_.google_drive_walk import (google_drive_find, google_drive_folder,
                                            google_drive_id_of, google_drive_walk,
                                            google_drive_walk_groups)

ID = '1TfgC8S7abcDEF-ghIJ'          # 21 символ: формуле номера соответствует
FOLDER = GOOGLE_DRIVE_FOLDER_MIME


# ————— подставной Диск —————


def _rec(rid, name, parent=(), folder=False):
    """Запись вида Диска: номер, имя, родители; `folder=True` — тип папки."""
    return {'id': rid, 'name': name, 'mimeType': FOLDER if folder else 'image/png',
            'parents': [parent] if isinstance(parent, str) else list(parent)}


def _fake_drive(monkeypatch, records, files=None, calls=None):
    """Подмена двери: `list` фильтрует `records` по условиям `q`, `file` берёт из `files`."""
    calls = calls if calls is not None else []

    async def fake_list(query, fields='', key_path='', order_by='name_natural', pages_max=50):
        calls.append({'kind': 'list', 'q': query, 'order_by': order_by})
        want_name = re.search(r"name = '([^']*)'", query)
        want_parent = re.search(r"'([^']*)' in parents", query)
        folders_only = f"mimeType = '{FOLDER}'" in query
        out = []
        for row in records:
            if want_name and row['name'] != want_name.group(1):
                continue
            if folders_only and row['mimeType'] != FOLDER:
                continue
            if want_parent and want_parent.group(1) not in row['parents']:
                continue
            out.append(dict(row))
        return out

    async def fake_file(file_id, fields='', key_path=''):
        calls.append({'kind': 'file', 'q': file_id})
        return dict((files or {}).get(file_id, {}))      # 404 законен: {}

    monkeypatch.setattr(gw, 'google_drive_list', fake_list)
    monkeypatch.setattr(gw, 'google_drive_file', fake_file)
    return calls


def _lists(calls):
    return [c for c in calls if c['kind'] == 'list']


def _files_asked(calls):
    return [c['q'] for c in calls if c['kind'] == 'file']


# ————— номер из того, что принёс человек —————


def test_id_of_plain_id_passes_through():
    """Длинная латиница без пробелов — это номер, он отдаётся как есть."""
    assert google_drive_id_of(ID) == ID


def test_id_of_name_is_not_id():
    """Имя папки — не номер: с пробелом, точкой или короткое."""
    for ref in ('Photo Archive', 'korosteleva.yekaterina', 'short-1', ''):
        assert google_drive_id_of(ref) == '', ref


def test_id_of_id_is_trimmed():
    """Копипаст с полями: краевые пробелы номеру не мешают."""
    assert google_drive_id_of(f'  {ID}\n') == ID


def test_id_of_folder_url():
    """Ссылка `.../folders/<id>?usp=drive_link` — номер из неё, параметры не важны."""
    assert google_drive_id_of(f'https://drive.google.com/drive/folders/{ID}?usp=drive_link') == ID


def test_id_of_file_url_and_uc_url():
    """`/file/d/<id>/edit` и `uc?id=<id>` — те же номера, где бы они ни сидели."""
    assert google_drive_id_of(f'https://drive.google.com/file/d/{ID}/edit') == ID
    assert google_drive_id_of(f'https://drive.google.com/u/0/uc?id={ID}&export=download') == ID


def test_id_of_url_with_short_id_yields_nothing():
    """Короткий хвост ссылки формуле не соответствует — это не номер, Диск спрашивать незачем."""
    assert google_drive_id_of('https://drive.google.com/drive/folders/short123') == ''


def test_id_of_usercontent_thumb_url():
    """`lh3.../d/<id>=s400` — адрес превью; номер вычленяется до суффикса."""
    assert google_drive_id_of(f'https://lh3.googleusercontent.com/d/{ID}=s400') == ID


# ————— поиск по имени —————


def test_find_rejects_apostrophe_before_any_request():
    """Апостроф в имени ломает условие Диска — отказ сразу, а не уродливый `q`."""
    try:
        asyncio.run(google_drive_find("Anna's photos"))
        raise AssertionError('ожидался RuntimeError')
    except RuntimeError as err:
        assert 'апостроф' in str(err)


def test_find_builds_exact_query_oldest_first(monkeypatch):
    """Точное имя, живые файлы, порядок `createdTime` — старейшая тёзка первая."""
    calls = _fake_drive(monkeypatch, [_rec('a', 'Project Photos', 'root', folder=True)])
    out = asyncio.run(google_drive_find('Project Photos'))
    assert [r['id'] for r in out] == ['a']
    entry, = calls
    assert "name = 'Project Photos'" in entry['q'] and 'trashed = false' in entry['q']
    assert entry['order_by'] == 'createdTime'


def test_find_folders_only_and_parent_clauses(monkeypatch):
    """Только папки и внутри указанной — обе оговорки в условии, тёзки-файлы мимо."""
    calls = _fake_drive(monkeypatch, [_rec('f', 'X', 'P', folder=True),
                                      _rec('i', 'X', 'P'),
                                      _rec('e', 'X', 'other', folder=True)])
    out = asyncio.run(google_drive_find('X', parent='P', folders_only=True))
    assert [r['id'] for r in out] == ['f']
    assert f"mimeType = '{FOLDER}'" in calls[0]['q']
    assert "'P' in parents" in calls[0]['q']


def test_find_returns_all_twins(monkeypatch):
    """Тёзки возвращаются все — молчаливый выбор одной был бы хуже."""
    _fake_drive(monkeypatch, [_rec('f1', 'Photos', 'a', folder=True),
                              _rec('f2', 'Photos', 'b', folder=True)])
    assert [r['id'] for r in asyncio.run(google_drive_find('Photos', folders_only=True))] == \
        ['f1', 'f2']


# ————— папка по имени/номеру/ссылке —————


def test_folder_by_id_takes_row_without_searching(monkeypatch):
    """Скопированный номер: один вопрос Диска, поиск по имени не трогается."""
    calls = _fake_drive(monkeypatch, [], files={ID: _rec(ID, 'Target', 'root', folder=True)})
    out = asyncio.run(google_drive_folder(ID))
    assert [r['id'] for r in out] == [ID]
    assert _files_asked(calls) == [ID]
    assert _lists(calls) == []                         # ни одного `files.list`


def test_folder_url_resolves_to_id_row(monkeypatch):
    """Ссылка из адресной строки — тот же путь: Диск спрашивается по номеру из ссылки."""
    calls = _fake_drive(monkeypatch, [], files={ID: _rec(ID, 'T', 'r', folder=True)})
    out = asyncio.run(google_drive_folder(f'https://drive.google.com/drive/folders/{ID}'))
    assert _files_asked(calls) == [ID] and out[0]['id'] == ID


def test_folder_id_of_a_file_is_not_a_folder(monkeypatch):
    """Номер показывает на файл, а не папку — папкой он считаться не должен."""
    calls = _fake_drive(monkeypatch, [], files={ID: _rec(ID, 'x.png')})
    assert asyncio.run(google_drive_folder(ID)) == []
    assert _lists(calls)                               # был переход к поиску по имени — и пусто


def test_folder_id_in_wrong_parent_not_accepted(monkeypatch):
    """`parent` сужает и номер: папка с верным номером, но не там — совпадения нет."""
    calls = _fake_drive(monkeypatch, [], files={ID: _rec(ID, 'T', 'elsewhere', folder=True)})
    assert asyncio.run(google_drive_folder(ID, parent='mine')) == []
    assert _files_asked(calls) == [ID]                 # спросили, но не приняли


def test_folder_exact_name_single_query(monkeypatch):
    """Имя нашлось точным поиском — прощающий обход всех папок не начинается."""
    calls = _fake_drive(monkeypatch, [_rec('a', 'Project Photos', 'r', folder=True)])
    out = asyncio.run(google_drive_folder('Project Photos'))
    assert [r['id'] for r in out] == ['a']
    assert len(_lists(calls)) == 1 and "name = 'Project Photos'" in calls[0]['q']


def test_folder_apostrophe_skips_exact_query(monkeypatch):
    """Имя с апострофом: точный запрос не строится вовсе — только прощающий обход."""
    calls = _fake_drive(monkeypatch, [_rec('a', "Anna's gallery", 'r', folder=True)])
    out = asyncio.run(google_drive_folder("Anna's gallery"))
    assert [r['id'] for r in out] == ['a']
    assert len(_lists(calls)) == 1
    assert "name = '" not in calls[0]['q']             # имя в условие Диска не попало


def test_folder_forgives_padded_name(monkeypatch):
    """Живой промах: папка ` korosteleva_yekaterina` с ведущим пробелом — просят без, находят."""
    _fake_drive(monkeypatch, [_rec('a', ' korosteleva_yekaterina', 'r', folder=True)])
    out = asyncio.run(google_drive_folder('korosteleva_yekaterina'))
    assert [r['id'] for r in out] == ['a']


def test_folder_blank_ref_is_empty_without_requests(monkeypatch):
    """Пустой вход — пустой выход, Диск не спрашивается вовсе."""
    calls = _fake_drive(monkeypatch, [_rec('a', 'X', 'r', folder=True)])
    assert asyncio.run(google_drive_folder('  ')) == []
    assert calls == []


# ————— обход дерева —————


def test_walk_collects_files_with_paths_depth_first(monkeypatch):
    """Листья с путями от точки входа, папки в список не попадают, поля записи целы."""
    _fake_drive(monkeypatch, [_rec('r1', 'root.png', 'root'),
                              _rec('A', 'photo', 'root', folder=True),
                              _rec('a1', 'd.png', 'A'),
                              _rec('B', 'public', 'A', folder=True),
                              _rec('b1', 'x.jpg', 'B')])
    out = asyncio.run(google_drive_walk('root'))
    assert [r['path'] for r in out] == ['root.png', 'photo/d.png', 'photo/public/x.jpg']
    assert all(r['mimeType'] != FOLDER for r in out)
    assert out[1]['id'] == 'a1'                        # запись несёт исходные поля + path


def test_walk_depth_guard_stops_recursion(monkeypatch):
    """Потолок глубины: файлы текущего уровня собираются, глубже — не ходим."""
    _fake_drive(monkeypatch, [_rec('A', 'one', 'root', folder=True),
                              _rec('a1', 'g.jpg', 'A'),
                              _rec('B', 'two', 'A', folder=True),
                              _rec('b1', 'deep.png', 'B')])
    out = asyncio.run(google_drive_walk('root', depth_max=2))
    assert [r['path'] for r in out] == ['one/g.jpg']   # deep.png за потолком — не видим


def test_walk_of_empty_folder_is_empty_list(monkeypatch):
    """Пустая папка (и нерасшаренная) — пустой список, без исключения."""
    _fake_drive(monkeypatch, [])
    assert asyncio.run(google_drive_walk('nothing')) == []


def test_walk_groups_key_by_folder_path(monkeypatch):
    """Группировка: файлы точки входа — под '', остальные — по папке-родителю."""
    _fake_drive(monkeypatch, [_rec('r1', 'root.png', 'root'),
                              _rec('A', 'photo', 'root', folder=True),
                              _rec('a1', 'd.png', 'A'),
                              _rec('a2', 'i.jpg', 'A')])
    groups = asyncio.run(google_drive_walk_groups('root'))
    assert [r['id'] for r in groups['']] == ['r1']
    assert [r['id'] for r in groups['photo']] == ['a1', 'a2']


def test_walk_query_asks_only_live_children(monkeypatch):
    """Каждый уровень — условие `'id' in parents and trashed = false`."""
    calls = _fake_drive(monkeypatch, [_rec('A', 'f', 'root', folder=True),
                                      _rec('a1', 'g.png', 'A')])
    asyncio.run(google_drive_walk('root'))
    assert len(_lists(calls)) == 2                     # root и A; глубже нечего
    assert all('in parents and trashed = false' in c['q'] for c in _lists(calls))


def test_find_and_walk_use_same_list_entry(monkeypatch):
    """`find` — это тот же `list` с точным именем; дублирующей двери в обходе нет."""
    calls = _fake_drive(monkeypatch, [_rec('a', 'Photos', 'r', folder=True),
                                      _rec('b', 'Photo', 'r', folder=True)])
    out = asyncio.run(google_drive_find('Photos'))
    assert [r['id'] for r in out] == ['a']             # точное совпадение, префикс — мимо
    assert calls[0]['q'] == "name = 'Photos' and trashed = false"
