"""Тесты инвентаря и докатки весов — офлайн: файлы в tmp_path, сеть подменена.

Файлы пишутся по-настоящему (8-байтная длина заголовка + JSON), поэтому `file_check`
работает своим кодом, а не подделкой: пустышку, огрызок и хеш проверяет он сам.
`urlretrieve` подменяется — качаем из функции-крана, не из сети.
"""
import hashlib
import os
import struct

import pytest

import comfyui_.comfyui_model as model_mod
from comfyui_.comfyui_model import comfyui_model_get, comfyui_model_present

# Заголовок safetensors: 8 байт длины + JSON; дальше — произвольное тело.
ST_HEAD = b'{"meta":{}}'


def _st(path, body: bytes = b'\x00' * 8):
    """Целый .safetensors: длина заголовка, JSON-голова, тело."""
    path.write_bytes(struct.pack('<Q', len(ST_HEAD)) + ST_HEAD + body)
    return path


def _junk(path, n=4):
    """Огрызок под тем же расширением: не safetensors вовсе."""
    path.write_bytes(b'\x01' * n)
    return path


# ————— comfyui_model_present —————

def test_present_lists_file_with_size_and_intact(tmp_path):
    """Целый файл под шаблоном: имя, вес, intact=True, пустое why."""
    f = _st(tmp_path / 'visionViT-H_fp16.safetensors')
    got = comfyui_model_present(str(tmp_path), '*ViT*')
    assert got['total'] == 1
    [row] = got['found']
    assert row == {'file': 'visionViT-H_fp16.safetensors', 'bytes': f.stat().st_size,
                   'intact': True, 'why': '', 'dest': ''}


def test_present_flags_empty_file_as_stub(tmp_path):
    """Пустышка в 0 байт — intact=False со словом «пустышка» (тот самый огрызок)."""
    (tmp_path / 'lorap_last.safetensors').write_bytes(b'')
    [row] = comfyui_model_present(str(tmp_path), '*.safetensors')['found']
    assert row['intact'] is False and row['why'] == 'пустышка'


def test_present_flags_short_file_as_truncated(tmp_path):
    """Файл короче, чем обещает заголовок safetensors, — «огрызок»."""
    p = tmp_path / 'cut.safetensors'
    p.write_bytes(struct.pack('<Q', 4096) + ST_HEAD)
    [row] = comfyui_model_present(str(tmp_path), '*.safetensors')['found']
    assert row['intact'] is False and row['why'].startswith('огрызок')


def test_present_pattern_excludes_other_files(tmp_path):
    """Под шаблон попадают только совпавшие имена, порядок — по сортировке."""
    _st(tmp_path / 'a_vit.safetensors')
    _st(tmp_path / 'z_vit.safetensors')
    _st(tmp_path / 'clip.safetensors')
    (tmp_path / 'notes.txt').write_text('x')
    got = comfyui_model_present(str(tmp_path), '*vit*')
    assert [f['file'] for f in got['found']] == ['a_vit.safetensors', 'z_vit.safetensors']
    assert got['total'] == 2


def test_present_shows_symlink_destination(tmp_path):
    """Симлинк: dest — цель ссылки, целость считается по файлу-мишени."""
    _st(tmp_path / 'real.safetensors')
    (tmp_path / 'ViT.H.14.safetensors').symlink_to('real.safetensors')
    rows = {f['file']: f for f in comfyui_model_present(str(tmp_path), '*.safetensors')['found']}
    assert rows['ViT.H.14.safetensors']['dest'] == 'real.safetensors'
    assert rows['ViT.H.14.safetensors']['intact'] is True


def test_alias_created_pointing_to_first_intact(tmp_path):
    """Алиаса нет, целый файл есть — симлинк дотягивается, статус «создан»."""
    _st(tmp_path / 'a_source.safetensors')
    got = comfyui_model_present(str(tmp_path), '*.safetensors', alias='ViT.H.14.safetensors')
    assert got['alias']['status'] == 'создан'
    assert got['alias']['target'] == 'a_source.safetensors'
    link = tmp_path / 'ViT.H.14.safetensors'
    assert link.is_symlink() and os.readlink(link) == 'a_source.safetensors'


def test_alias_already_exists_left_alone(tmp_path):
    """Симлинк уже на месте — никто его не трогает, статус «был»."""
    _st(tmp_path / 'a_source.safetensors')
    _st(tmp_path / 'b_other.safetensors')
    (tmp_path / 'alias.safetensors').symlink_to('b_other.safetensors')
    got = comfyui_model_present(str(tmp_path), '*.safetensors', alias='alias.safetensors')
    assert got['alias'] == {'name': 'alias.safetensors', 'target': 'b_other.safetensors',
                            'status': 'был'}
    assert os.readlink(tmp_path / 'alias.safetensors') == 'b_other.safetensors'


def test_alias_without_intact_file_reports_nothing_to_link(tmp_path):
    """Под шаблоном одни битые — алиас не создаётся, статус словами."""
    (tmp_path / 'empty.safetensors').write_bytes(b'')
    got = comfyui_model_present(str(tmp_path), '*.safetensors', alias='alias.safetensors')
    assert got['alias']['status'] == 'нет цельного файла'
    assert not (tmp_path / 'alias.safetensors').exists()


def test_alias_absent_when_not_requested(tmp_path):
    """Пустой alias — секция `alias` пустая, файловая часть unaffected."""
    _st(tmp_path / 'x.safetensors')
    assert comfyui_model_present(str(tmp_path), '*.safetensors')['alias'] == {}


# ————— comfyui_model_get —————

def _crane(monkeypatch, writer):
    """Подмена `urlretrieve`: `writer(dst)` пишет (или бросает) в целевой путь."""
    def fake(url, dst):
        writer(dst)
    monkeypatch.setattr(model_mod.urllib.request, 'urlretrieve', fake)


def test_get_renames_downloaded_intact_file(tmp_path, monkeypatch):
    """Целое скачалось — файл на месте под нужным именем, .part исчез."""
    folder = tmp_path / 'models'
    blob = struct.pack('<Q', len(ST_HEAD)) + ST_HEAD + b'w' * 16
    _crane(monkeypatch, lambda dst: open(dst, 'wb').write(blob))
    got = comfyui_model_get(str(folder), 'https://hf/x/model.safetensors')
    assert got['intact'] is True and got['bytes'] == len(blob)
    assert got['file'] == str(folder / 'model.safetensors')
    assert (folder / 'model.safetensors').is_file()
    assert not (folder / 'model.safetensors.part').exists()


def test_get_name_defaults_to_last_url_segment(tmp_path, monkeypatch):
    """Имя не задано — берётся последнее колено URL."""
    folder = tmp_path / 'm'
    _crane(monkeypatch, lambda dst: open(dst, 'wb').write(struct.pack('<Q', len(ST_HEAD)) + ST_HEAD))
    got = comfyui_model_get(str(folder), 'https://hf/repo/resolve/main/flux-dev.safetensors')
    assert got['file'] == str(folder / 'flux-dev.safetensors')


def test_get_explicit_name_wins_over_url(tmp_path, monkeypatch):
    """Заданное name — файл ложится под ним, даже если URL зовёт иначе."""
    folder = tmp_path / 'm'
    _crane(monkeypatch, lambda dst: open(dst, 'wb').write(struct.pack('<Q', len(ST_HEAD)) + ST_HEAD))
    got = comfyui_model_get(str(folder), 'https://hf/repo/main/whatever.safetensors',
                            name='ViT-H.safetensors')
    assert os.path.basename(got['file']) == 'ViT-H.safetensors'


def test_get_size_mismatch_rejected_without_touching_folder(tmp_path, monkeypatch):
    """Размер не сошёлся — intact=False словом, целевого файла нет."""
    folder = tmp_path / 'm'
    _crane(monkeypatch, lambda dst: open(dst, 'wb').write(b'x' * 10))
    got = comfyui_model_get(str(folder), 'https://hf/x/f.bin', size=999)
    assert got['intact'] is False and got['file'] == '' and 'размер' in got['why']
    assert not (folder / 'f.bin').exists()


def test_get_hash_mismatch_rejected(tmp_path, monkeypatch):
    """Хеш не сходится — слово про хеш, файл в дело не попадает."""
    folder = tmp_path / 'm'
    _crane(monkeypatch, lambda dst: open(dst, 'wb').write(b'x' * 10))
    got = comfyui_model_get(str(folder), 'https://hf/x/f.bin',
                            sha256='ff' * 32)
    assert got['intact'] is False and 'хеш' in got['why']


def test_get_download_exception_cleans_partial(tmp_path, monkeypatch):
    """Качание бросило на середине — огрызок .part убран, why «не скачался»."""
    folder = tmp_path / 'm'

    def half_then_die(dst):
        open(dst, 'wb').write(b'x' * 5)
        raise OSError('connection reset')

    _crane(monkeypatch, half_then_die)
    got = comfyui_model_get(str(folder), 'https://hf/x/f.bin')
    assert got['intact'] is False and got['file'] == ''
    assert 'не скачался' in got['why'] and not (folder / 'f.bin.part').exists()


def test_get_sha256_match_passes(tmp_path, monkeypatch):
    """Совпавший sha256 — целость подтверждена хешем, не только размером."""
    folder = tmp_path / 'm'
    blob = struct.pack('<Q', len(ST_HEAD)) + ST_HEAD + b'data'
    _crane(monkeypatch, lambda dst: open(dst, 'wb').write(blob))
    got = comfyui_model_get(str(folder), 'https://hf/x/f.bin',
                            sha256=hashlib.sha256(blob).hexdigest())
    assert got['intact'] is True


@pytest.mark.xfail(strict=True, reason='BUG: docstring обещает удалить огрызок, '
                   'а comfyui_model_get при неудачной проверке оставляет .part в папке')
def test_get_failed_check_removes_partial_file(tmp_path, monkeypatch):
    """Непрошедший проверку огрызок не должен оставаться в папке (docstring)."""
    folder = tmp_path / 'm'
    _crane(monkeypatch, lambda dst: open(dst, 'wb').write(b''))
    got = comfyui_model_get(str(folder), 'https://hf/x/f.bin')
    assert got['intact'] is False
    assert not (folder / 'f.bin.part').exists()
