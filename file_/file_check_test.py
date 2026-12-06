"""Тесты `file_check`: пустышки, огрызки и подмена расширения — из байтов в tmp_path.

Живых файлов нет: головы файлов собираются руками, ожидаемый хеш считается
тут же `hashlib`. Размера и хеша проверяющий файл касается по-настоящему —
ровно так, как обещает докстринг. CLI — дым: код возврата = число НЕцелых.
"""
import hashlib
import json
import struct
import subprocess
import sys
from pathlib import Path

from file_.file_check import file_check

REPO = Path(__file__).resolve().parents[1]

# головы честных файлов: те же константы, что в таблице магий, плюс хвост
HEADS = {'png': b'\x89PNG\r\n\x1a\n', 'jpg': b'\xff\xd8\xff\xe0',
         'gif': b'GIF89a', 'pdf': b'%PDF-1.7', 'zip': b'PK\x03\x04',
         'gz': b'\x1f\x8b\x08\x00', 'webp': b'RIFF\x10\x00\x00\x00WEBP'}


def _put(tmp_path, name, body):
    p = tmp_path / name
    p.write_bytes(body)
    return p


# ————— отсутствие и пустышка —————

def test_file_check_missing_path_reports_no_file(tmp_path):
    """Ни файла, а каталога: `intact` False, нулевой размер, «нет файла»."""
    folder = tmp_path / 'folder'
    folder.mkdir()
    for target in (tmp_path / 'ghost.png', folder):
        got = file_check(str(target))
        assert got == {'intact': False, 'bytes': 0, 'why': 'нет файла'}, target


def test_file_check_empty_file_is_placeholder(tmp_path):
    """Нулевой размер — «пустышка»: тот самый огрызок из истории с лорой."""
    got = file_check(str(_put(tmp_path, 'face.png', b'')))
    assert got['intact'] is False and got['bytes'] == 0
    assert got['why'] == 'пустышка'


# ————— голова против расширения —————

def test_file_check_honest_files_are_intact(tmp_path):
    """У любого расширения из таблицы честная голова проходит молча."""
    for ext, head in HEADS.items():
        got = file_check(str(_put(tmp_path, f'ok.{ext}', (head + b'0' * 32)[:32])))
        assert got['intact'] is True and got['why'] == '', ext


def test_file_check_extension_case_is_ignored(tmp_path):
    """Расширение в верхнем регистре — то же расширение, а не «нет в списке»."""
    got = file_check(str(_put(tmp_path, 'IMG.PNG', b'\x89PNG\r\n\x1a\n' + b'0' * 16)))
    assert got['intact'] is True, got


def test_file_check_jpg_body_named_png_is_lie(tmp_path):
    """JPEG внутри .png: голова не jpg/png — контент не тот, что думает система."""
    got = file_check(str(_put(tmp_path, 'lie.png', b'\xff\xd8\xff\xe0' + b'0' * 16)))
    assert got['intact'] is False and got['why'] == 'голова не png'
    assert got['bytes'] == 20


def test_file_check_webp_needs_marker_past_riff(tmp_path):
    """RIFF бывает WAV: без клейма WEBP на девятом байте файл не webp."""
    got = file_check(str(_put(tmp_path, 'a.webp', b'RIFF\x10\x00\x00\x00WAVEfmt' + b'0' * 8)))
    assert got['intact'] is False and got['why'] == 'голова не webp'


def test_file_check_unknown_extension_passes_on_head(tmp_path):
    """Нет расширения в таблице — голову не выдумываем: файл цел."""
    got = file_check(str(_put(tmp_path, 'dump.bin', b'\x01\x02\x03\x04' * 4)))
    assert got['intact'] is True and got['why'] == ''


# ————— safetensors: длина заголовка —————

def test_file_check_safetensors_whole_is_intact(tmp_path):
    """8-байтная длина JSON + сам JSON + вес — файл ровно такой, как обещает."""
    header = b'{"meta": {"v": 1}}'
    body = struct.pack('<Q', len(header)) + header + b'\x00' * 100
    got = file_check(str(_put(tmp_path, 'lora.safetensors', body)))
    assert got['intact'] is True and got['bytes'] == len(body), got


def test_file_check_safetensors_exact_without_payload_is_intact(tmp_path):
    """Граница «не короче обещанного»: ровно 8 + длина заголовка — ещё цел."""
    header = b'{}'
    body = struct.pack('<Q', len(header)) + header
    assert file_check(str(_put(tmp_path, 'm.safetensors', body)))['intact'] is True


def test_file_check_safetensors_truncated_is_stump(tmp_path):
    """Недокачанный заголовок — «огрызок» с обеими цифрами в объяснении."""
    header = b'{"meta": {"layers": 999}}'
    whole = struct.pack('<Q', len(header)) + header + b'\x00' * 100
    got = file_check(str(_put(tmp_path, 'half.safetensors', whole[:20])))
    assert got['intact'] is False and got['why'].startswith('огрызок')
    assert f'ждёт {8 + len(header)}' in got['why'] and 'файл 20' in got['why']


def test_file_check_safetensors_rubbish_head_is_stump(tmp_path):
    """Даже нужного размера, но без `{` на девятом байте — огрызок, и файл <8 байт тоже."""
    body = struct.pack('<Q', 16) + b'not-json-at-all' + b'0' * 8
    assert file_check(str(_put(tmp_path, 'r.safetensors', body)))['why'].startswith('огрызок')
    assert file_check(str(_put(tmp_path, 's.safetensors', b'1234')))['why'].startswith('огрызок')


# ————— mp4/mov: первый бокс —————

def test_file_check_mp4_checks_box_type_not_bytes(tmp_path):
    """ISO-BMFF: после 4 байт длины ждут тип бокса; мусор вместо него — подмена."""
    ok = b'\x00\x00\x00\x18' + b'ftyp' + b'isom' + b'0' * 16
    junk = b'\x00\x00\x00\x18' + b'junk' + b'isom' + b'0' * 16
    assert file_check(str(_put(tmp_path, 'a.mp4', ok)))['intact'] is True
    assert file_check(str(_put(tmp_path, 'b.mov', b'\x00\x00\x00\x08moov' + b'0' * 16)))['intact'] is True
    got = file_check(str(_put(tmp_path, 'c.mp4', junk)))
    assert got['intact'] is False and got['why'] == 'голова не mp4'


# ————— размер и хеш —————

def test_file_check_size_mismatch_names_both_numbers(tmp_path):
    """Ожидали 10, получили 5 — в `why` обе цифры; верный размер молчит."""
    p = str(_put(tmp_path, 'f.bin', b'12345'))
    assert file_check(p, size=len(b'12345'))['intact'] is True
    got = file_check(p, size=10)
    assert got['intact'] is False and got['why'] == 'размер 5 ≠ ожидаемый 10'


def test_file_check_hash_match_and_mismatch(tmp_path):
    """Хеш сверяется потоком и только когда задан; несовпадение названо."""
    content = b'weights-' * 300_000          # больше чанка: путь через while
    p = str(_put(tmp_path, 'w.bin', content))
    good = hashlib.sha256(content).hexdigest()
    assert file_check(p, sha256=good)['intact'] is True
    assert file_check(p, sha256='0' * 64)['why'] == 'хеш не сходится'


def test_file_check_first_finding_wins(tmp_path):
    """Размер и хеш оба не вышли — названа первая находка, а не обе сразу."""
    p = str(_put(tmp_path, 'f.bin', b'12345'))
    assert file_check(p, size=10, sha256='0' * 64)['why'].startswith('размер')


# ————— CLI —————

def test_file_check_cli_exit_code_counts_broken(tmp_path):
    """Код возврата — число НЕцелых: два битых из трёх дают 2, строки помечены."""
    good = _put(tmp_path, 'a.jpg', b'\xff\xd8\xff\xe0' + b'0' * 16)
    bad = _put(tmp_path, 'b.png', b'')
    proc = subprocess.run(
        [sys.executable, '-m', 'file_.file_check', str(good), str(bad),
         str(tmp_path / 'missing.gif')],
        cwd=REPO, env={'PYTHONPATH': str(REPO)}, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 2, proc.stderr
    assert proc.stdout.count('НЕ ЦЕЛ') == 2 and 'цел ' in proc.stdout


def test_file_check_cli_json_rows_have_shape(tmp_path):
    """`--json`: список строк с path/intact/bytes/why — разбор машинный."""
    p = _put(tmp_path, 'z.txt', b'plain body')
    proc = subprocess.run(
        [sys.executable, '-m', 'file_.file_check', str(p), '--size', '99', '--json'],
        cwd=REPO, env={'PYTHONPATH': str(REPO)}, capture_output=True, text=True, timeout=60)
    [row] = json.loads(proc.stdout)
    assert proc.returncode == 1
    assert row['path'] == str(p) and row['intact'] is False and row['bytes'] == 10
    assert row['why'].startswith('размер')
