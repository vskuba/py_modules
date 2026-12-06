"""Тесты `image_manifest` — паспорт files: дозапись, обновление по имени, поиск."""
import hashlib
import json
from datetime import datetime
from pathlib import Path

import pytest

from image_.image_manifest import MANIFEST, image_manifest_find, image_manifest_save


def _file(tmp_path, name, blob=b'aa'):
    path = tmp_path / name
    path.write_bytes(blob)
    return str(path)


def _rows(tmp_path):
    return json.loads((tmp_path / MANIFEST).read_text())


# --------------------------------------------------------------------- save

def test_save_writes_rows_with_sha(tmp_path):
    f1, f2 = _file(tmp_path, 'f1.png'), _file(tmp_path, 'f2.png', b'bb')
    done = image_manifest_save([f1, f2], str(tmp_path), batch='b1')
    assert len(done) == 2
    rows = _rows(tmp_path)
    assert [r['file'] for r in rows] == ['f1.png', 'f2.png']
    assert all(r['batch'] == 'b1' for r in rows)
    for r, f in zip(rows, (f1, f2)):
        assert r['sha'] == hashlib.sha256(Path(f).read_bytes()).hexdigest()[:8]
        datetime.fromisoformat(r['t'])                   # валидная ISO-дата
    assert (tmp_path / MANIFEST).read_text().endswith(']\n')


def test_save_updates_row_by_name(tmp_path):
    f1 = _file(tmp_path, 'f1.png')
    image_manifest_save([f1], str(tmp_path), batch='b1')
    f1b = _file(tmp_path, 'f1.png', b'changed')
    image_manifest_save([f1b], str(tmp_path), batch='b2')
    rows = _rows(tmp_path)
    assert len(rows) == 1                                # не удвоилась
    assert rows[0]['batch'] == 'b2'
    assert rows[0]['sha'] == hashlib.sha256(b'changed').hexdigest()[:8]


def test_save_accepts_manifest_path(tmp_path):
    f1 = _file(tmp_path, 'f1.png')
    image_manifest_save([f1], str(tmp_path / 'sub' / MANIFEST))
    assert len(json.loads((tmp_path / 'sub' / MANIFEST).read_text())) == 1


# --------------------------------------------------------------------- find

def test_find_by_name_and_sha(tmp_path):
    f1, f2 = _file(tmp_path, 'f1.png'), _file(tmp_path, 'f2.png', b'bb')
    image_manifest_save([f1, f2], str(tmp_path))
    assert [r['file'] for r in image_manifest_find(str(tmp_path), name='f1')] == ['f1.png']
    assert [r['file'] for r in image_manifest_find(str(tmp_path),
                                                   name='f1.png')] == ['f1.png']
    sha = _rows(tmp_path)[1]['sha']
    assert [r['file'] for r in image_manifest_find(str(tmp_path),
                                                   sha=sha[:4])] == ['f2.png']
    assert image_manifest_find(str(tmp_path), sha='ffffffff') == []


def test_find_by_time_and_fields(tmp_path):
    f1 = _file(tmp_path, 'f1.png')
    image_manifest_save([f1], str(tmp_path), batch='b1')
    assert len(image_manifest_find(str(tmp_path), since='1999-01-01')) == 1
    assert image_manifest_find(str(tmp_path), until='1999-01-01') == []
    assert image_manifest_find(str(tmp_path), batch='b1') != []
    assert image_manifest_find(str(tmp_path), batch='nope') == []


def test_find_missing_manifest_is_quiet(tmp_path):
    assert image_manifest_find(tmp_path / 'nowhere') == []
    assert image_manifest_find(str(tmp_path / 'no' / MANIFEST), name='x') == []


def test_find_reads_dict_form(tmp_path):
    man = tmp_path / MANIFEST
    man.write_text(json.dumps({'f1.png': {'t': '2026-01-02T03:04:05+00:00',
                                          'sha': 'abcd1234', 'seed': 7}}))
    rows = image_manifest_find(str(tmp_path), sha='abcd')
    assert len(rows) == 1 and rows[0]['seed'] == 7
    # имя в dict-форме не ключ строки — по имени такие строки не ищутся
    assert image_manifest_find(man, name='f1.png') == []
    assert image_manifest_find(man) != []                # путь к файлу тоже принимается
