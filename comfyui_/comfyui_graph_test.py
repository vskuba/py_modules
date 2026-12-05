"""Тесты проверки графа до очереди — офлайн: каталог нод подменён, сети нет.

`comfyui_node_info` заменяется словарём контрактов, поэтому слова проверки — про
структуру графа, а не про живую ферму. Второй блок — `comfyui_graph_stale`:
сверка копии персоны с шаблоном по содержимому, чистая логика без сети.
"""
import json

import comfyui_.comfyui_node as node_mod
from comfyui_.comfyui_graph import comfyui_graph_check, comfyui_graph_stale

# Каталога-подделки достаточно такого: загрузчик даёт MODEL/VAE, сэмплер ждёт MODEL.
CATALOG = {
    'LoadCheckpoint': {'node': 'LoadCheckpoint',
                       'required': {'ckpt_name': {'type': 'COMBO',
                                                 'values': ['sd.safetensors']}},
                       'optional': {}, 'outputs': ['MODEL', 'CLIP', 'VAE']},
    'LoadVae': {'node': 'LoadVae', 'required': {'vae_name': {'type': 'COMBO',
                                                             'values': ['v.safetensors']}},
                'optional': {}, 'outputs': ['VAE']},
    'Sampler': {'node': 'Sampler',
                'required': {'model': {'type': 'MODEL'}, 'seed': {'type': 'INT'}},
                'optional': {'denoise': {'type': 'FLOAT'}}, 'outputs': ['LATENT']},
}


def _farm(monkeypatch, catalog=None):
    """Подмена `comfyui_node_info`: контракт из `catalog`, `ValueError` для чужих."""
    catalog = CATALOG if catalog is None else catalog

    def fake(name, base=''):
        if name not in catalog:
            raise ValueError(f'узел «{name}» на ферме не объявлен')
        return catalog[name]

    monkeypatch.setattr(node_mod, 'comfyui_node_info', fake)


def _why(res):
    return ' | '.join(p['why'] for p in res['nodes'])


# ————— comfyui_graph_check —————

def test_good_graph_fits_silently(monkeypatch, tmp_path):
    """Требуемое подано, линия даёт MODEL, файл в enumerate — `fit: True` без слов."""
    _farm(monkeypatch)
    graph = {'1': {'_cls': 'LoadCheckpoint', 'inputs': {'ckpt_name': 'sd.safetensors'}},
             '2': {'_cls': 'Sampler', 'inputs': {'model': ['1', 0], 'seed': '42'}}}
    assert comfyui_graph_check(graph) == {'fit': True, 'nodes': []}


def test_api_class_type_format_reads_same(monkeypatch):
    """API-форма (`class_type`) читается так же, как проектная (`_cls`)."""
    _farm(monkeypatch)
    graph = {'1': {'class_type': 'LoadCheckpoint',
                   'inputs': {'ckpt_name': 'sd.safetensors'}},
             '2': {'class_type': 'Sampler', 'inputs': {'model': ['1', 0], 'seed': '1'}}}
    assert comfyui_graph_check(graph)['fit'] is True


def test_graph_loaded_from_json_path(monkeypatch, tmp_path):
    """Путь к json вместо dict — читается с диска тем же вызовом."""
    _farm(monkeypatch)
    p = tmp_path / 'graph.json'
    p.write_text(json.dumps({'1': {'_cls': 'Sampler',
                                   'inputs': {'model': 'MODEL', 'seed': '1'}}}),
                 encoding='utf-8')
    assert comfyui_graph_check(str(p))['fit'] is True


def test_missing_required_input_named(monkeypatch):
    """Обязательный вход не подан — слово про него и ждёмый тип."""
    _farm(monkeypatch)
    res = comfyui_graph_check({'1': {'_cls': 'Sampler', 'inputs': {'model': 'MODEL'}}})
    assert res['fit'] is False
    assert 'не подан обязательный вход «seed»' in _why(res)
    assert 'INT' in _why(res)


def test_absent_optional_input_is_not_a_problem(monkeypatch):
    """Необязательный вход не подан — ферма подставит сама; молчим (рабочий граф)."""
    _farm(monkeypatch)
    res = comfyui_graph_check({'1': {'_cls': 'Sampler',
                                     'inputs': {'model': 'M', 'seed': '1'}}})
    assert res == {'fit': True, 'nodes': []}


def test_unknown_input_of_that_node_rejected(monkeypatch):
    """Подан вход, которого у такой ноды нет — кричим, а не молча игнорируем."""
    _farm(monkeypatch)
    res = comfyui_graph_check({'1': {'_cls': 'Sampler', 'inputs': {'seed': '1',
                                                                   'model': 'MODEL',
                                                                   'weird': 5}}})
    assert 'у входа «weird» такой ноды нет' in _why(res)


def test_line_wrong_type_named_both_sides(monkeypatch):
    """Линия даёт не тот тип — в слове и ждёмый, и приехавший."""
    _farm(monkeypatch)
    graph = {'1': {'_cls': 'LoadVae', 'inputs': {'vae_name': 'v.safetensors'}},
             '2': {'_cls': 'Sampler', 'inputs': {'model': ['1', 0], 'seed': '1'}}}
    res = comfyui_graph_check(graph)
    assert 'вход ждёт MODEL, линия с «1» даёт VAE' in _why(res)


def test_line_to_undeclared_node_flagged(monkeypatch):
    """Линия на несуществующий узел — назван и узел, и вход."""
    _farm(monkeypatch)
    res = comfyui_graph_check({'2': {'_cls': 'Sampler',
                                     'inputs': {'model': ['9', 0], 'seed': '1'}}})
    assert "2.model" in ' '.join(p['node'] for p in res['nodes'])
    assert 'линия с узла «9», а такого узла нет' in _why(res)


def test_marker_values_not_checked(monkeypatch):
    """Значение с маркером `__…__` подставит исполнитель — сверять рано."""
    _farm(monkeypatch)
    graph = {'1': {'_cls': 'LoadCheckpoint', 'inputs': {'ckpt_name': '__MODEL__'}},
             '2': {'_cls': 'Sampler', 'inputs': {'model': ['1', 0], 'seed': '__SEED__'}}}
    assert comfyui_graph_check(graph) == {'fit': True, 'nodes': []}


def test_file_absent_from_enumerate_lists_first_five(monkeypatch):
    """Файла нет в enumerate загрузчика — «не возьмёт» со списком, что видно."""
    _farm(monkeypatch)
    res = comfyui_graph_check({'1': {'_cls': 'LoadCheckpoint',
                                     'inputs': {'ckpt_name': 'other.safetensors'}}})
    assert 'файл «other.safetensors» ферма не видит' in _why(res)
    assert 'sd.safetensors' in _why(res)


def test_unknown_class_reported_not_raised(monkeypatch):
    """Класса нет на ферме — узел попадает в список проблем, исключения нет."""
    _farm(monkeypatch)
    res = comfyui_graph_check({'1': {'_cls': 'GhostNode', 'inputs': {}}})
    assert res['fit'] is False and 'не объявлен' in _why(res)


def test_node_without_class_flagged(monkeypatch):
    """Узел без `_cls`/`class_type` — «узел без класса», дальше не проверяется."""
    _farm(monkeypatch)
    res = comfyui_graph_check({'1': {'inputs': {'seed': '1'}}})
    assert _why(res) == 'узел без класса'


def test_combo_input_accepts_line_of_listed_type(monkeypatch):
    """COMBO-вход: линия типом из списка значений — годно (например, MODEL в LoRA)."""
    combo = dict(CATALOG, Loader={'node': 'Loader', 'required': {}, 'optional': {},
                                  'outputs': ['MODEL']})
    combo['Sampler'] = dict(CATALOG['Sampler'],
                            required={'model': {'type': 'COMBO', 'values': ['MODEL', 'CONDITIONING']},
                                      'seed': {'type': 'INT'}})
    _farm(monkeypatch, combo)
    graph = {'1': {'_cls': 'Loader', 'inputs': {}},
             '2': {'_cls': 'Sampler', 'inputs': {'model': ['1', 0], 'seed': '1'}}}
    assert comfyui_graph_check(graph)['fit'] is True


def test_combo_input_rejects_line_of_other_type(monkeypatch):
    """COMBO-вход: линия типом вне списка значений — та же формулировка несходства."""
    combo = dict(CATALOG, Sampler=dict(
        CATALOG['Sampler'],
        required={'model': {'type': 'COMBO', 'values': ['CONDITIONING']},
                  'seed': {'type': 'INT'}}))
    _farm(monkeypatch, combo)
    graph = {'1': {'_cls': 'LoadCheckpoint', 'inputs': {'ckpt_name': 'sd.safetensors'}},
             '2': {'_cls': 'Sampler', 'inputs': {'model': ['1', 0], 'seed': '1'}}}
    res = comfyui_graph_check(graph)
    assert "вход ждёт CONDITIONING, линия с «1» даёт MODEL" in _why(res)


def test_both_problems_reported_together(monkeypatch):
    """Два узла с разными бедами — названы оба, а не первый встречный."""
    _farm(monkeypatch)
    res = comfyui_graph_check({'1': {'_cls': 'Sampler', 'inputs': {'model': 'MODEL'}},
                               '2': {'_cls': 'Ghost', 'inputs': {}}})
    assert len(res['nodes']) == 2


# ————— comfyui_graph_stale —————

def test_identical_copy_is_not_stale(tmp_path):
    """Копия = шаблон — `same: True`, пустой список различий."""
    g = {'1': {'_cls': 'Sampler', 'inputs': {'seed': '__SEED__'}}}
    assert comfyui_graph_stale(g, json.loads(json.dumps(g))) == {'same': True, 'diffs': []}


def test_replaced_value_makes_copy_stale(tmp_path):
    """Переставили значение руками — различие названо узлом, входом и обеими сторонами."""
    template = {'1': {'_cls': 'Sampler', 'inputs': {'seed': '1'}}}
    copy = {'1': {'_cls': 'Sampler', 'inputs': {'seed': '1001'}}}
    res = comfyui_graph_stale(template, copy)
    assert res['same'] is False
    [d] = res['diffs']
    assert d['node'] == '1' and d['field'] == 'seed'
    assert d['in_template'] == '1' and d['in_copy'] == '1001'


def test_class_difference_detected(tmp_path):
    """Сменили класс ноды — это различие, помечено полем `класс`."""
    res = comfyui_graph_stale({'1': {'_cls': 'Sampler', 'inputs': {}}},
                              {'1': {'_cls': 'KSamplerAdvanced', 'inputs': {}}})
    assert res['same'] is False
    assert res['diffs'][0]['field'] == 'класс'
    assert res['diffs'][0]['in_template'] == 'Sampler'
    assert res['diffs'][0]['in_copy'] == 'KSamplerAdvanced'


def test_missing_node_lists_whole_loss(tmp_path):
    """Узла нет в копии — поле `field` говорит «узел целиком», копия пуста."""
    res = comfyui_graph_stale({'1': {'_cls': 'Sampler', 'inputs': {}},
                               '2': {'_cls': 'VAEDecode', 'inputs': {}}},
                              {'1': {'_cls': 'Sampler', 'inputs': {}}})
    assert res['same'] is False
    [d] = res['diffs']
    assert d['node'] == '2' and d['field'] == 'узел целиком'
    assert d['in_template'] == 'есть' and d['in_copy'] == ''


def test_extra_input_in_copy_detected(tmp_path):
    """В копии лишний вход — различие по нему, шаблонная сторона пуста."""
    res = comfyui_graph_stale({'1': {'_cls': 'Sampler', 'inputs': {'seed': '1'}}},
                              {'1': {'_cls': 'Sampler',
                                     'inputs': {'seed': '1', 'extra': 7}}})
    [d] = res['diffs']
    assert d['field'] == 'extra' and d['in_template'] == '' and d['in_copy'] == 7


def test_non_dict_sections_are_ignored(tmp_path):
    """Служебные не-dict секции (`_meta` строкой) не порождают ложных различий."""
    res = comfyui_graph_stale({'1': {'_cls': 'S', 'inputs': {}}, 'title': 'a'},
                              {'1': {'_cls': 'S', 'inputs': {}}, 'title': 'b'})
    assert res['same'] is True
