"""Тесты ожидания файла с HF — офлайн: tree-API подменён, сети нет.

Проверяется разбор листинга: точное совпадение пути, запасное — по имени файла,
lfs.oid как sha256, ссылка resolve с закаченным путём. Отдельно — слово при
провале API и заголовок Bearer для гейтнутых репо.
"""
import json

import comfyui_.comfyui_model_hf as hf_mod
from comfyui_.comfyui_model_hf import comfyui_model_hf_expect


def _api(monkeypatch, listing=None, raises=None):
    """Подмена `urlopen`: отдаёт `listing` деревом HF (или бросает `raises`).

    Возвращает список объектов Request, с которыми звали сеть.
    """
    seen = []

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return json.dumps(listing).encode()

    def fake(req, timeout=None):
        seen.append(req)
        if raises:
            raise raises
        return _Resp()

    monkeypatch.setattr(hf_mod.urllib.request, 'urlopen', fake)
    return seen


def test_lfs_file_gives_url_size_and_sha(monkeypatch):
    """lfs-файл: точный путь, размер и sha из lfs.oid, resolve-ссылка собрана."""
    _api(monkeypatch, [{'path': 'sd_xl.safetensors', 'size': 6938000000,
                        'lfs': {'oid': 'a' * 64, 'size': 6938000000}}])
    got = comfyui_model_hf_expect('stabilityai/sd_xl', 'sd_xl.safetensors')
    assert got == {'url': 'https://huggingface.co/stabilityai/sd_xl/resolve/'
                         'main/sd_xl.safetensors',
                   'bytes': 6938000000, 'sha256': 'a' * 64, 'why': ''}


def test_matched_by_tail(monkeypatch):
    """Точного пути нет — годится совпадение по имени файла в любой папке репо."""
    _api(monkeypatch, [{'path': 'diffusers/pytorch/weight.safetensors',
                        'size': 10, 'lfs': {'oid': 'b' * 64}}])
    got = comfyui_model_hf_expect('repo/x', 'weight.safetensors')
    assert got['sha256'] == 'b' * 64 and got['bytes'] == 10


def test_exact_path_wins_over_tail_match(monkeypatch):
    """Одно имя в двух папках — берётся запись с точным путём, а не первая попавшаяся."""
    _api(monkeypatch, [{'path': 'sub/model.safetensors', 'size': 1,
                        'lfs': {'oid': 'old'}},
                       {'path': 'model.safetensors', 'size': 2,
                        'lfs': {'oid': 'fresh'}}])
    got = comfyui_model_hf_expect('r', 'model.safetensors')
    assert got['sha256'] == 'fresh' and got['bytes'] == 2


def test_non_lfs_file_warns_size_only(monkeypatch):
    """Мелкий файл вне lfs: sha пустой, why предупреждает сверять только размер."""
    _api(monkeypatch, [{'path': 'tiny.bin', 'size': 512}])
    got = comfyui_model_hf_expect('r', 'tiny.bin')
    assert got['sha256'] == '' and got['bytes'] == 512
    assert 'вне lfs' in got['why']


def test_absent_file_named_with_repo_and_ref(monkeypatch):
    """Файла нет в листинге — слово с именем, репо и рефом; поля пустые."""
    _api(monkeypatch, [{'path': 'other.bin', 'size': 1}])
    got = comfyui_model_hf_expect('r', 'ghost.safetensors', ref='v2')
    assert got['url'] == '' and got['bytes'] == 0
    assert 'ghost.safetensors' in got['why'] and 'r@v2' in got['why']


def test_api_failure_words_not_traceback(monkeypatch):
    """HTTPError из API — поля пустые, why начинается с «HF API молчит»."""
    _api(monkeypatch, raises=OSError('401 Unauthorized'))
    got = comfyui_model_hf_expect('private/repo', 'f.safetensors')
    assert got['url'] == '' and got['bytes'] == 0 and got['sha256'] == ''
    assert got['why'].startswith('HF API молчит') and '401' in got['why']


def test_token_rides_as_bearer_header(monkeypatch):
    """Token задан — запрос с Authorization: Bearer; без него — без заголовка."""
    seen = _api(monkeypatch, [])
    comfyui_model_hf_expect('r', 'f', token='secret-tok')
    assert seen[0].get_header('Authorization') == 'Bearer secret-tok'
    comfyui_model_hf_expect('r', 'f')
    assert seen[1].get_header('Authorization') is None


def test_ref_and_quoted_path_in_api_and_urls(monkeypatch):
    """Реф в адресе API; путь с пробелом в resolve-ссылке — закачен."""
    seen = _api(monkeypatch, [{'path': 'a b/f.bin', 'size': 4, 'lfs': {'oid': 'c'}}])
    got = comfyui_model_hf_expect('org/r', 'a b/f.bin', ref='rev%42')
    assert '/tree/rev%42?recursive=true' in seen[0].full_url
    assert got['url'].endswith('a%20b/f.bin')
