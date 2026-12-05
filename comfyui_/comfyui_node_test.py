"""Тесты контракта нод — офлайн: `/object_info` подменён, сеть не трогается.

Разбирается живой формат ответа фермы: список строк — enumerate файлов, список
не-строк — COMBO со значениями, словарь вторым элементом — `default`. Отдельно
проверяется слово при неизвестном узле: соврать «узел есть» означало бы молча
гонять чужой граф.
"""
import io
import json

import pytest

import comfyui_.comfyui_node as node_mod
from comfyui_.comfyui_node import comfyui_node_info, comfyui_node_sees


class _Resp:
    """Ответ `/object_info`: контекстный менеджер с JSON внутри."""

    def __init__(self, body):
        self._body = io.BytesIO(json.dumps(body).encode('utf-8'))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._body.read()


def _farm(monkeypatch, body):
    """Подмена `urlopen`: отдаёт `body`; возвращает список запросивших адресов."""
    seen = []

    def fake(url, timeout=None):
        seen.append(url)
        return _Resp(body)

    monkeypatch.setattr(node_mod.urllib.request, 'urlopen', fake)
    return seen


def test_string_input_type_has_no_enumerate(monkeypatch):
    """Строка-тип (`MODEL`, `INT`) — вход с пустым `values`: файла там нет."""
    _farm(monkeypatch, {'KSampler': {'input': {
        'required': {'seed': ['INT', {'default': 0}]},
        'optional': {'control_after_generate': ['randomize']}},
        'output': ['LATENT']}})
    info = comfyui_node_info('KSampler', 'http://farm:8188')
    assert info['node'] == 'KSampler'
    assert info['outputs'] == ['LATENT']
    assert info['required']['seed'] == {'type': 'INT', 'values': [], 'default': 0}
    # значение вне списка — сам тип: ферма вернула scalar default'ом без обёртки
    assert info['optional']['control_after_generate'] == {'type': 'randomize', 'values': []}


def test_list_input_becomes_combo_with_values(monkeypatch):
    """Список строк — enumerate: тип COMBO, файлы видны без прогона."""
    _farm(monkeypatch, {'CheckpointLoaderSimple': {'input': {
        'required': {'ckpt_name': [['sd_xl.safetensors', 'flux.safetensors']]}},
        'output': ['MODEL', 'CLIP', 'VAE']}})
    info = comfyui_node_info('CheckpointLoaderSimple')
    entry = info['required']['ckpt_name']
    assert entry['type'] == 'COMBO'
    assert entry['values'] == ['sd_xl.safetensors', 'flux.safetensors']


def test_unknown_node_raises_with_words(monkeypatch):
    """Нет узла на ферме — `ValueError` словами, а не пустой контракт."""
    _farm(monkeypatch, {})
    with pytest.raises(ValueError) as e:
        comfyui_node_info('SUPIRApply', 'http://farm:8188')
    assert 'SUPIRApply' in str(e.value) and 'не объявлен' in str(e.value)


def test_node_without_inputs_section_gives_empty_contract(monkeypatch):
    """Узел без секции `input` — пустые required/optional, выходы на месте."""
    _farm(monkeypatch, {'SomeNode': {'output': ['MODEL']}})
    info = comfyui_node_info('SomeNode')
    assert info['required'] == {} and info['optional'] == {}
    assert info['outputs'] == ['MODEL']


def test_url_joins_base_and_quotes_node_name(monkeypatch):
    """Адрес: base + `/object_info/`, имя ноды с пробелом закачено."""
    seen = _farm(monkeypatch, {'Dual CLIP Loader': {'input': {}}})
    comfyui_node_info('Dual CLIP Loader', 'http://10.0.0.5:8188')
    assert seen == ['http://10.0.0.5:8188/object_info/Dual%20CLIP%20Loader']


def test_empty_base_falls_back_to_local_farm(monkeypatch):
    """Пустой base — локальная ферма по умолчанию модуля."""
    seen = _farm(monkeypatch, {'AnyNode': {'input': {}}})
    comfyui_node_info('AnyNode')
    assert seen == [f'{node_mod.COMFYUI_NODE_BASE}/object_info/AnyNode']


def test_sees_finds_file_in_required_enumerate(monkeypatch):
    """Файл в обязательном входе — видим, назван вход и длина enumerate."""
    _farm(monkeypatch, {'LoraLoader': {'input': {
        'required': {'lora_name': [['a.safetensors', 'b.safetensors']]}}}})
    assert comfyui_node_sees('LoraLoader', 'b.safetensors') == \
        {'visible': True, 'input': 'lora_name', 'values': 2}


def test_sees_checks_optional_after_required(monkeypatch):
    """Файл только в необязательном входе — тоже виден, вход назван верно."""
    _farm(monkeypatch, {'Loader': {'input': {
        'required': {'ckpt_name': ['sd.safetensors']},
        'optional': {'extra_name': [['x.safetensors']]}}}})
    assert comfyui_node_sees('Loader', 'x.safetensors') == \
        {'visible': True, 'input': 'extra_name', 'values': 1}


def test_sees_says_no_for_absent_file(monkeypatch):
    """Файла нет ни в одном enumerate — `visible: False` и пустой вход."""
    _farm(monkeypatch, {'Loader': {'input': {
        'required': {'ckpt_name': [['sd.safetensors']]}}}})
    assert comfyui_node_sees('Loader', 'other.safetensors') == \
        {'visible': False, 'input': '', 'values': 0}
