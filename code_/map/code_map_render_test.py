"""Офлайн-тесты отрисовки модели схемы в Mermaid и страницы HTML.

Схемы — чистые генераторы текста: feeding synthetic dicts from `code_map_model`,
ни разбора, ни файлов не нужно; пути — временные, чтобы `_rel` давал стабильные
относительные пути без учёта симлинков машины.
"""
import pytest

from code_.map.code_map_render import (
    CODE_MAP_RENDER_ICON_SLOT, CODE_MAP_RENDER_KEYS, CODE_MAP_RENDER_MERMAID, CODE_MAP_RENDER_STEPS,
    _clean, _code_map_render_child, _code_map_render_fns, _code_map_render_func_meta, _code_map_render_if,
    _code_map_render_keys, _code_map_render_mark, _code_map_render_member, _code_map_render_shape,
    _code_map_render_short, _code_map_render_step, _code_map_render_views, _code_map_render_worst, _Ids, _meta,
    _rel, code_map_render_calls, code_map_render_classes, code_map_render_data, code_map_render_dir_blocks,
    code_map_render_file, code_map_render_flow, code_map_render_flowchart, code_map_render_overview,
    code_map_render_page)
from code_.map.code_map_render_tree import CODE_MAP_RENDER_TREE_JS, CODE_MAP_RENDER_TREE_SHAPES, code_map_render_tree_index

# ————— передача данных —————


def test_code_map_render_data_empty():
    assert code_map_render_data({'scenarios': [], 'keys': {}}) == ''
    assert code_map_render_data({'scenarios': []}) == ''


def test_code_map_render_data_writer_arrow_reader(tmp_path):
    model = _model([_scenario('s1', 'пишет заказ', file=tmp_path / 'A.php'),
                    _scenario('s2', 'читает заказ', file=tmp_path / 'B.php')],
                   keys={'token': {'write': [_ref('s1')], 'read': [_ref('s2', safe=True)]}})
    text = code_map_render_data(model)
    assert text.startswith('flowchart LR\n')
    assert f'  k0[/"{CODE_MAP_RENDER_ICON_SLOT}token"/]:::data' in text
    assert '  w1["▶\u00a0пишет заказ"] --> k0' in text
    assert '  k0 -.-> r2["▶\u00a0читает заказ"]' in text
    assert 'classDef crit' in text                       # хвост с определениями цветов


def test_code_map_render_data_unsafe_reader_dashed(tmp_path):
    model = _model([_scenario('s1', 'пишет', file=tmp_path / 'A.php'),
                    _scenario('s2', 'читает', file=tmp_path / 'B.php')],
                   keys={'token': {'write': [_ref('s1')],
                                   'read': [_ref('s2', safe=True), _ref('s2', safe=False, line=9)]}})
    text = code_map_render_data(model)
    assert '-. "без проверки" .->' in text


def test_code_map_render_data_writers_deduped(tmp_path):
    model = _model([_scenario('s1', 'пишет', file=tmp_path / 'A.php')],
                   keys={'a': {'write': [_ref('s1'), _ref('s1', line=7)], 'read': []},
                         'b': {'write': [], 'read': []}})
    text = code_map_render_data(model)
    assert sum(1 for line in text.splitlines() if line.endswith('--> k0')) == 1


# ————— обзор —————


def test_code_map_render_overview_colors_and_targets(tmp_path):
    scenario = _scenario('s1', 'Заказ', steps=[
        _step('external', 'Bank API', file=tmp_path / 'A.php', line=10, url='https://b/api'),
        _step('db', 'заказ в БД', file=tmp_path / 'A.php', line=11)], file=tmp_path / 'A.php')
    quiet = _scenario('s2', 'Спокойный', file=tmp_path / 'B.php')
    findings = [_finding('crit', file=tmp_path / 'A.php', line=10, scenario='Заказ'),
                _finding('minor', file=tmp_path / 'B.php', line=3, scenario='Спокойный')]
    text = code_map_render_overview(_model([scenario, quiet]), findings)
    assert '  s0["▶\u00a0Заказ"]:::crit' in text
    assert '["▶\u00a0Спокойный"]' in text                # мелочь не красит; id следующий — счётчик общий
    assert ':::minor' not in text
    assert f'{{{{"{CODE_MAP_RENDER_ICON_SLOT}Bank API"}}}}:::ext' in text
    assert f'[("{CODE_MAP_RENDER_ICON_SLOT}хранилище")]:::ext' in text   # цель БД — общая вершина


def test_code_map_render_overview_repeat_edge_counted(tmp_path):
    scenario = _scenario('s1', 'Заказ', steps=[
        _step('external', 'Bank API', file=tmp_path / 'A.php', line=10, url='https://b/api'),
        _step('external', 'Bank API', file=tmp_path / 'A.php', line=20, url='https://b/api'),
        _step('queue', 'отчёт', file=tmp_path / 'A.php', line=30)], file=tmp_path / 'A.php')
    text = code_map_render_overview(_model([scenario]), [])
    assert '-- "×2" -->' in text
    assert f'(["{CODE_MAP_RENDER_ICON_SLOT}очередь"]):::ext' in text


# ————— лента сценария —————


def test_code_map_render_flow_header(tmp_path):
    scenario = _scenario('s1', 'Заказ', file=tmp_path / 'A.php')
    text = code_map_render_flow(scenario, [], {}, str(tmp_path))
    assert text.splitlines()[:4] == ['sequenceDiagram', '  participant S as ▶\u00a0Заказ',
                                     '  participant D as Данные и хранилище', '  participant X as Чужая система']


def test_code_map_render_flow_rows_by_kind(tmp_path):
    scenario = _scenario('s1', steps=[
        _step('external', 'Bank API', file=tmp_path / 'A.php'),
        _step('db', 'заказ в БД', file=tmp_path / 'A.php'),
        _step('queue', 'отчёт', file=tmp_path / 'A.php'),
        _step('throw', 'нет доступа', file=tmp_path / 'A.php'),
        _step('drop', 'подпись', file=tmp_path / 'A.php'),
        _step('key', 'token', file=tmp_path / 'A.php', op='write'),
        _step('key', 'token', file=tmp_path / 'A.php', op='read', line=6),
        _step('key', 'лишний', file=tmp_path / 'A.php', op='read', line=7),
        _step('fn', 'helper()', file=tmp_path / 'A.php', line=8)])
    text = code_map_render_flow(scenario, [], {'token': {}}, str(tmp_path))
    rows = [line.strip() for line in text.splitlines()]
    assert 'S->>X: Bank API' in rows
    assert 'S->>D: заказ в БД — запись' in rows
    assert 'S->>X: в очередь — отчёт' in rows
    assert 'S--xS: нет доступа' in rows
    assert 'S->>S: подпись() — результат не используется' in rows
    assert 'S->>D: пишет token' in rows
    assert 'D-->>S: читает token' in rows
    assert sum(1 for row in rows if row.startswith('S->>')) + sum(1 for row in rows if row.startswith('D-->>')) == 6
    assert 'лишний' not in text                          # ключ вне общего списка не рисуется
    assert 'helper()' not in text                        # свои функции в ленте — не сообщения


def test_code_map_render_flow_opt_open_and_close(tmp_path):
    scenario = _scenario('s1', steps=[_step('db', 'пишет', file=tmp_path / 'A.php', line=5, conds=['is_ok']),
                                      _step('db', 'итог', file=tmp_path / 'A.php', line=9)],
                         file=tmp_path / 'A.php')
    text = code_map_render_flow(scenario, [], {}, str(tmp_path))
    rows = [line.strip() for line in text.splitlines()]
    assert 'opt is_ok' in rows and rows.count('end') == 1
    assert rows.index('opt is_ok') < rows.index('S->>D: пишет — запись') < rows.index('end')


def test_code_map_render_flow_nested_opts_reuse(tmp_path):
    scenario = _scenario('s1', steps=[_step('db', 'a', file=tmp_path / 'A.php', line=1, conds=['x', 'y']),
                                      _step('db', 'b', file=tmp_path / 'A.php', line=2, conds=['x']),
                                      _step('db', 'c', file=tmp_path / 'A.php', line=3, conds=['x', 'y'])],
                         file=tmp_path / 'A.php')
    text = code_map_render_flow(scenario, [], {}, str(tmp_path))
    rows = [line.strip() for line in text.splitlines()]
    assert rows.count('opt x') == 1                     # общее условие не открывается заново
    assert rows.count('opt y') == 2
    assert rows.count('end') == 3


def test_code_map_render_flow_repeated_row_deduped(tmp_path):
    scenario = _scenario('s1', steps=[_step('db', 'пишет', file=tmp_path / 'A.php', line=5),
                                      _step('db', 'пишет', file=tmp_path / 'A.php', line=6)],
                         file=tmp_path / 'A.php')
    meta = []
    text = code_map_render_flow(scenario, [], {}, str(tmp_path), meta)
    assert sum(1 for line in text.splitlines() if 'S->>D:' in line) == 1
    assert len(meta) == 1


def test_code_map_render_flow_finding_red_block(tmp_path):
    target = _step('db', 'пишет', file=tmp_path / 'A.php', line=5)
    scenario = _scenario('s1', steps=[target], file=tmp_path / 'A.php')
    text = code_map_render_flow(scenario, [_finding('warn', file=tmp_path / 'A.php', line=5, text='без проверки')],
                                {}, str(tmp_path))
    assert 'rect rgba(178,106,0,0.14)' in text
    assert 'Note over S: без проверки' in text


def test_code_map_render_flow_meta_per_row(tmp_path):
    scenario = _scenario('s1', steps=[_step('external', 'Bank', file=tmp_path / 'dir/A.php', line=5,
                                            conds=['is_ok'], via='dir/A.php::C::pay')],
                         file=tmp_path / 'dir/A.php')
    meta = []
    code_map_render_flow(scenario, [], {}, str(tmp_path), meta)
    assert meta[0]['t'] == 'Bank' and meta[0]['k'] == 'external'
    assert meta[0]['f'] == 'dir/A.php' and meta[0]['l'] == 5
    assert meta[0]['d'] == ['в функции pay()', 'при условии: is_ok']


def test_code_map_render_flow_steps_capped(tmp_path):
    steps = [_step('external', f'шаг {n}', file=tmp_path / 'A.php', line=n) for n in range(1, CODE_MAP_RENDER_STEPS + 6)]
    scenario = _scenario('s1', steps=steps, file=tmp_path / 'A.php')
    meta = []
    text = code_map_render_flow(scenario, [], {}, str(tmp_path), meta)
    assert sum(1 for line in text.splitlines() if 'S->>X:' in line) == CODE_MAP_RENDER_STEPS
    assert 'Note over S,X: … дальше шаги свёрнуты' in text
    assert len(meta) == CODE_MAP_RENDER_STEPS


# ————— логика файла —————


def test_code_map_render_file_empty(tmp_path):
    assert code_map_render_file({'scenarios': [], 'keys': {}}, 'A.php', str(tmp_path)) == ''
    model = _model([], funcs=[_func('f1', file=tmp_path / 'A.php')])
    assert 'subgraph' not in code_map_render_file(model, 'A.php', str(tmp_path))   # без действий — без полос


def test_code_map_render_file_lanes_order_and_shapes(tmp_path):
    file = tmp_path / 'A.php'
    f1 = _func('f1', 'worker', 'Api', file, 10, [_act('external', 11, label='GET /v1'),
                                                 _act('call', 12, target='f2')])
    f2 = _func('f2', 'helper', 'Api', file, 30)
    f3 = _func('f3', 'entry_point', 'Api', file, 20, [_act('db', 21, label='заказ')], entry=True)
    meta = {}
    text = code_map_render_file(_model([], funcs=[f1, f2, f3]), 'A.php', str(tmp_path), meta)
    assert text.index('function\u00a0entry_point()') < text.index('function\u00a0worker()')
    assert f'{{{{"{CODE_MAP_RENDER_ICON_SLOT}GET /v1"}}}}:::ext' in text
    assert f'[("{CODE_MAP_RENDER_ICON_SLOT}запись в хранилище")]:::ext' in text
    assert '→ helper()' not in text                      # свой помощник без действий — шум полосы
    assert '~~~' in text                                 # полосы связаны невидимой чертой
    assert 'classDef entry' in text
    assert meta['lane0']['k'] == 'function'


def test_code_map_render_file_only_filter(tmp_path):
    file = tmp_path / 'A.php'
    funcs = [_func('f1', 'one', 'Api', file, 10, [_act('db', 11, label='x')]),
             _func('f2', 'two', 'Api', file, 20, [_act('db', 21, label='y')])]
    text = code_map_render_file(_model([], funcs=funcs), 'A.php', str(tmp_path), only='f2')
    assert text.count('subgraph') == 1
    assert 'function\u00a0two()' in text and 'one()' not in text


def test_code_map_render_file_foreign_call_other(tmp_path):
    f1 = _func('f1', 'worker', 'Api', tmp_path / 'A.php', 10, [_act('call', 12, target='f9')])
    f9 = _func('f9', 'client', 'C', tmp_path / 'b/B.php', 5, [_act('db', 6, label='x')])
    text = code_map_render_file(_model([], funcs=[f1, f9]), 'A.php', str(tmp_path))
    assert f'("{CODE_MAP_RENDER_ICON_SLOT}↗ C.client()"):::other' in text


def test_code_map_render_file_key_merge_and_cap(tmp_path):
    acts = [_act('key', 10 + n, label=f'k{n}', op='write', family='extra') for n in range(1, 9)]
    f1 = _func('f1', 'worker', 'Api', tmp_path / 'A.php', 5, acts)
    text = code_map_render_file(_model([], funcs=[f1]), 'A.php', str(tmp_path))
    assert 'пишет extra: k1, k2, k3, k4, k5, k6 +2' in text   # соседи одного рода — одна вершина
    assert text.count('пишет extra') == 1


def test_code_map_render_file_lane_steps_capped(tmp_path):
    acts = [_act('external', 10 + n, label=f'шаг {n}') for n in range(25)]
    f1 = _func('f1', 'worker', 'Api', tmp_path / 'A.php', 5, acts)
    text = code_map_render_file(_model([], funcs=[f1]), 'A.php', str(tmp_path))
    assert sum(1 for line in text.splitlines() if ':::ext' in line) == 18


def test_code_map_render_file_cond_dashed_style(tmp_path):
    f1 = _func('f1', 'worker', 'Api', tmp_path / 'A.php', 5, [_act('db', 10, label='x', cond='is_ok')])
    text = code_map_render_file(_model([], funcs=[f1]), 'A.php', str(tmp_path))
    assert 'stroke-dasharray:5 3' in text


def test_code_map_render_file_mark_highlights(tmp_path):
    file = tmp_path / 'A.php'
    f1 = _func('f1', 'worker', 'Api', file, 5, [_act('external', 11, label='GET /v1')])
    model = _model([], funcs=[f1])
    model['marks'] = {'A.php:11': _finding('crit', file=file, line=11, text='читает без проверки')}
    meta = {}
    text = code_map_render_file(model, 'A.php', str(tmp_path), meta)
    assert 'hotcrit' in text
    assert any(row.startswith('⚠ дефект') for row in meta['s1']['d'])


# ————— папка блоками —————


def test_code_map_render_dir_blocks_empty(tmp_path):
    f1 = _func('f1', file=tmp_path / 'A.php')
    assert code_map_render_dir_blocks(_model([], funcs=[f1]), 'nope', str(tmp_path)) == ''


def test_code_map_render_dir_blocks_parts(tmp_path):
    fa = _func('fa', 'x', 'X', tmp_path / 'a/X.php', 5, [_act('call', 6, target='fb')])
    fb = _func('fb', 'b', '', tmp_path / 'B.php', 30)
    meta = {}
    text = code_map_render_dir_blocks(_model([], funcs=[fa, fb]), '', str(tmp_path), meta)
    assert '[["▣\u00a0a/"]]:::entry' in text
    assert '("▤\u00a0B.php"):::fn' in text
    assert '-- "зовёт" -->' in text
    assert 'файлов внутри: 1' in str(meta['c0']['d'])
    assert meta['c0']['dir'] == 'a'


def test_code_map_render_dir_blocks_about_words(tmp_path):
    fa = _func('fa', 'x', 'X', tmp_path / 'a/X.php', 5, [_act('db', 6, label='x')])
    fb = _func('fb', 'b', '', tmp_path / 'B.php', 30, [_act('db', 31, label='y')])
    model = _model([], funcs=[fa, fb])
    model['plain'] = {'files': {'B.php': 'Делает B. Детали.'}, 'dirs': {'a': 'Папка A.'}}
    meta = {}
    text = code_map_render_dir_blocks(model, '', str(tmp_path), meta)
    assert '▤\u00a0B.php<br/>Делает B' in text and 'Детали' not in text
    assert '▣\u00a0a/<br/>Папка A' in text
    assert meta['c1'].get('model') is True


def test_code_map_render_dir_blocks_quiet_rows(tmp_path):
    funcs = [_func(f'f{n}', f'n{n}', 'C', tmp_path / f'{name}.php', n, [_act('db', n + 1, label='x')])
             for n, name in enumerate('ABCDE')]
    text = code_map_render_dir_blocks(_model([], funcs=funcs), '', str(tmp_path))
    assert sum(1 for line in text.splitlines() if '~~~' in line) == 2   # ряды по три


def test_code_map_render_dir_blocks_repeat_edge(tmp_path):
    fa = _func('fa', 'x', 'X', tmp_path / 'A.php', 5, [_act('call', 6, target='fb'), _act('call', 8, target='fb')])
    fb = _func('fb', 'b', 'B', tmp_path / 'B.php', 30)
    text = code_map_render_dir_blocks(_model([], funcs=[fa, fb]), '', str(tmp_path))
    assert '-- "зовёт ×2" -->' in text


# ————— блок-схема функции —————


def test_code_map_render_flowchart_frame_only(tmp_path):
    func = _func('f1', 'empty', 'A', tmp_path / 'A.php', 5)
    text = code_map_render_flowchart(func, {'f1': func})
    assert text.splitlines()[1] == 'flowchart TB'
    assert 'subgraph fn["function\u00a0empty()"]' in text
    assert ':::cond' not in text and ':::ext' not in text


def test_code_map_render_flowchart_cond_diamond(tmp_path):
    func = _func('f1', 'op', 'A', tmp_path / 'A.php', 5, [_act('external', 10, label='Bank', conds=['is_ok'])])
    meta = {}
    text = code_map_render_flowchart(func, {'f1': func}, str(tmp_path), meta)
    assert f'{{{{"{CODE_MAP_RENDER_ICON_SLOT}is_ok?"}}}}:::cond' in text
    assert 'd0 -->|да| s1' in text and 's1 --> en' in text and 'd0 -->|нет| en' in text
    assert 'en(["конец"]):::fn' in text
    assert meta['d0']['k'] == 'cond'
    assert meta['st'] is meta['fn'] and meta['fn']['k'] == 'function'


def test_code_map_render_flowchart_check_step_single_diamond(tmp_path):
    func = _func('f1', 'op', 'A', tmp_path / 'A.php', 5)
    plain = {'summary': 'Платит', 'input': 'заказ', 'output': 'квиток',
             'steps': [{'do': 'проверяет сумму', 'if': 'сумма есть', 'kind': 'check', 'lines': [7]},
                       {'do': 'отправляет в банк', 'if': '', 'kind': 'send', 'lines': [9]}]}
    meta = {}
    text = code_map_render_flowchart(func, {}, str(tmp_path), meta, plain)
    assert f'{{{{"{CODE_MAP_RENDER_ICON_SLOT}сумма есть?"}}}}:::cond' in text
    assert 'd0 --> s1' in text                          # без условия — одна стрелка без подписи
    assert 'en(' not in text                            # одна стрелка из последнего шага — конец не нужен
    assert meta['fn']['in'] == 'заказ' and meta['fn']['model'] is True


def test_code_map_render_flowchart_throw_breaks_chain(tmp_path):
    func = _func('f1', 'op', 'A', tmp_path / 'A.php', 5,
                 [_act('throw', 6, label='нет доступа'), _act('external', 9, label='Bank')])
    text = code_map_render_flowchart(func, {}, str(tmp_path))
    assert ' --> s1' not in text                        # после исключения цепочка обрывается
    assert 'en(' not in text


def test_code_map_render_flowchart_mark_lands_on_own_step(tmp_path):
    helper = _func('f2', 'helper', 'A', tmp_path / 'A.php', 20)
    func = _func('f1', 'op', 'A', tmp_path / 'A.php', 5,
                 [_act('call', 5, target='f2'), _act('key', 5, label='k', op='read', family='extra')])
    meta = {}
    marks = {'A.php:5': _finding('crit', kind='unsafe', file=tmp_path / 'A.php', line=5, text='без проверки')}
    text = code_map_render_flowchart(func, {'f1': func, 'f2': helper}, str(tmp_path), meta, None, marks)
    assert sum(1 for line in text.splitlines() if line.startswith('  class s')) == 1
    assert 'class s1 hotcrit' in text                   # находка «читает без проверки» — на чтение
    assert meta['s1']['d'][0].startswith('⚠ дефект')


# ————— диаграмма классов —————


def test_code_map_render_classes_empty():
    assert code_map_render_classes([], {}) == ''


def test_code_map_render_classes_members(tmp_path):
    f1 = _func('f1', 'm1', 'Api', tmp_path / 'A.php', 3, [_act('db', 4, label='x')])
    f2 = _func('f2', 'm2', 'Api', tmp_path / 'A.php', 8, [_act('db', 9, label='y')], public=False)
    f3 = _func('f3', 'm3', '', tmp_path / 'B.py', 1, [_act('db', 2, label='z')])
    meta = {}
    text = code_map_render_classes([f1, f2, f3], {'f1': f1, 'f2': f2, 'f3': f3}, str(tmp_path), meta)
    assert text.startswith('classDiagram')
    assert 'class C0["Api"] {' in text and '    +m1()' in text and '    -m2()' in text
    assert 'class C1["B"] {' in text and '    <<модуль>>' in text
    assert meta['C0']['d'][0] == 'методов: 2'


def test_code_map_render_classes_kw_and_calls(tmp_path):
    f1 = _func('f1', 'm1', 'T', tmp_path / 'A.php', 3, [_act('call', 4, target='f2'), _act('call', 5, target='f2'),
                                        _act('call', 6, target='f9')])
    f2 = _func('f2', 'm2', 'Repo', tmp_path / 'Repo.php', 8, [_act('db', 9, label='x')], kw='trait')
    f9 = _func('f9', 'out', 'Other', tmp_path / 'Other.php', 1, [_act('db', 2, label='x')])
    meta = {}
    text = code_map_render_classes([f1, f2], {'f1': f1, 'f2': f2, 'f9': f9}, str(tmp_path), meta)
    assert '    <<trait>>' in text
    assert ' : зовёт ×2' in text and '..>' in text
    assert 'вне выбранного' in str(meta)                # класс вне выбранного — вершиной-заглушкой


def test_code_map_render_classes_far_folded(tmp_path):
    funcs = []
    for n, cls in enumerate('ABCDEFGHI'):
        funcs.append(_func(f'f{n}', f'm{n}', cls, tmp_path / 'A.php', n, []))
    funcs[0]['acts'] = [_act('call', 1, target='f1')]
    funcs[1]['acts'] = [_act('db', 2, label='x')]
    for func in funcs[2:]:
        func['acts'] = [_act('db', func['line'] + 1, label='x')]
    by_id = {func['id']: func for func in funcs}
    text = code_map_render_classes(funcs, by_id, str(tmp_path))
    assert 'ещё 7 без связей' in text
    assert '["C"]' not in text                          # несвязанные классы — только заметкой


def test_code_map_render_classes_members_cap(tmp_path):
    funcs = [_func(f'f{n}', f'm{n}', 'Big', tmp_path / 'A.php', n, [_act('db', n + 1, label='x')])
             for n in range(15)]
    text = code_map_render_classes(funcs, {f['id']: f for f in funcs}, str(tmp_path))
    assert '+ещё_1()' in text
    assert sum(1 for line in text.splitlines() if line.strip().startswith('+m')) == 14


# ————— граф вызовов —————


def test_code_map_render_calls_empty(tmp_path):
    f1 = _func('f1', file=tmp_path / 'A.php', acts=[_act('db', 6, label='x')])
    assert code_map_render_calls([f1], {'f1': f1}, str(tmp_path)) == ''


def test_code_map_render_calls_groups_and_counts(tmp_path):
    x, y = tmp_path / 'X.php', tmp_path / 'Y.php'
    f1 = _func('f1', 'a', 'A', x, 3, [_act('call', 4, target='f2'), _act('call', 5, target='f2'),
                                      _act('call', 6, target='f3'), _act('call', 7, target='f1'),
                                      _act('call', 8, target='f5')])
    f2 = _func('f2', 'b', 'B', x, 10, [_act('db', 11, label='x')])
    f3 = _func('f3', 'c', 'C', y, 20, [_act('db', 21, label='y')])
    f5 = _func('f5', 'd', 'D', tmp_path / 'Z.php', 30, [_act('db', 31, label='z')])
    meta = {}
    text = code_map_render_calls([f1, f2, f3], {'f1': f1, 'f2': f2, 'f3': f3, 'f5': f5}, str(tmp_path), meta)
    assert 'flowchart LR' in text
    assert '▤\u00a0X.php' in text and '▤\u00a0Y.php' in text   # функции — группами по файлам
    assert '▤\u00a0Z.php' not in text                  # чужой файл своей подграф-полосы не имеет
    assert '-- "×2" -->' in text
    assert '("↗ D.d()"):::other' in text            # вызов наружу — серым
    assert sum(1 for line in text.splitlines() if ' --> ' in line and line.startswith('  f')) == 3


# ————— страница —————


def _page_fixture(tmp_path):
    file = tmp_path / 'A.php'
    f1 = _func('f1', 'pay', 'C', file, 3, [_act('external', 10, label='Bank')], entry=True)
    scenario = _scenario('f1', 'Заказ', steps=[_step('external', 'Bank', file=file, line=10)], file=file)
    return _model([scenario], keys={'token': {'write': [], 'read': []}}, funcs=[f1])


def test_code_map_render_page_full_document(tmp_path):
    model = _page_fixture(tmp_path)
    facts = {'funcs': [model['funcs'][0]], 'paths': [str(tmp_path / 'A.php')]}
    page = code_map_render_page(model, [], 'Схема <кода>', str(tmp_path), facts=facts)
    assert page.startswith('<!doctype html><html lang="ru">')
    assert 'Схема &lt;кода&gt;' in page
    assert CODE_MAP_RENDER_MERMAID in page
    assert "mermaid.initialize({startOnLoad:true, securityLevel:'strict'})" in page
    assert '<script type="application/json" id="code-map-data">' in page
    assert CODE_MAP_RENDER_TREE_JS[:60] in page         # поведение дерева — своим скриптом
    assert '<aside class="tree"' in page and 'Легенда' in page


def test_code_map_render_page_single_tab_hidden(tmp_path):
    page = code_map_render_page(_page_fixture(tmp_path), [], 'Тест', str(tmp_path))
    assert 'Виды схем" hidden>' in page                 # вкладка одна — навигация скрыта
    assert 'role="tab"' not in page


def test_code_map_render_page_fragment_without_facts(tmp_path):
    page = code_map_render_page(_page_fixture(tmp_path), [], 'Тест', str(tmp_path), fragment=True)
    assert page.startswith('<title>Тест</title>')
    assert '<!doctype' not in page
    assert 'code-map-data' not in page and '<aside class="tree"' not in page
    assert CODE_MAP_RENDER_TREE_JS[:60] not in page


def test_code_map_render_page_json_escapes_script_close(tmp_path):
    file = tmp_path / 'A.php'
    model = _model([_scenario('s1', 'x</script>y', steps=[_step('db', 'd', file=file, line=5)], file=file)])
    facts = {'funcs': [], 'paths': [str(file)]}
    page = code_map_render_page(model, [], 'Тест', str(tmp_path), facts=facts)
    assert 'x<\\/script>y' in page                      # «</» в JSON экранируется


def test_code_map_render_views_flows_marks_and_fns(tmp_path):
    file = tmp_path / 'A.php'
    f1 = _func('f1', 'worker', 'C', file, 10, [_act('db', 12, label='x')], end=15)
    f2 = _func('f2', 'handler', 'C', file, 5, [], entry=True)
    f3 = _func('f3', 'getter', 'C', file, 20)
    model = _model([_scenario('s1', 'Заказ', file=file)], funcs=[f1, f2, f3])
    findings = [_finding('crit', file=file, line=12), _finding('warn', file=file, line=12)]
    index = code_map_render_tree_index(model, findings, [f1, f2, f3], [str(file)], str(tmp_path))
    _code_map_render_views(index, model, findings, str(tmp_path))
    assert index['mermaid'] == CODE_MAP_RENDER_MERMAID
    assert index['kinds']['ext'] == CODE_MAP_RENDER_TREE_SHAPES['ext'][3]
    assert model['marks'] == {f'A.php:12': findings[0]}          # на строку — первая находка
    assert set(index['flows']) == {'f1', 'f2'}                    # без действий и не вход — не схема
    assert index['flows']['f1']['worst'] == 'crit'
    assert 'flowchart TB' in index['flows']['f1']['text']
    assert index['scenarios'] == ['Заказ'] and index['seqs'] == []
    assert index['files']['A.php']['fns'] == ['f2', 'f1']         # входы первыми


# ————— вспомогательные функции —————


def test_code_map_render_clean_quotes_and_arrows():
    assert _clean('a"b#c;d<e>f{g}h|i`j') == "a'b'c'd'e'f'g'h'i'j"
    assert _clean('a -> b') == "a -' b" and _clean('a=>b') == "a='b"  # кавычки съели первую стрелку — как есть
    assert _clean(' a\n b ') == 'a b'
    assert _clean('y' * 30, 10) == 'y' * 9 + '…'


def test_code_map_render_rel(tmp_path):
    assert _rel(str(tmp_path / 'x' / 'A.php'), str(tmp_path)) == 'x/A.php'
    assert _rel('pure/path', '') == 'pure/path'
    outside = tmp_path / 'other' / 'A.php'
    assert _rel(str(outside), str(tmp_path / 'base')) == str(outside)


def test_code_map_render_child_of_folder():
    assert _code_map_render_child('a/b/X.php', '') == 'a/'
    assert _code_map_render_child('A.php', '') == 'A.php'
    assert _code_map_render_child('a/b/X.php', 'a') == 'b/'
    assert _code_map_render_child('a/A.php', 'x') == ''


def test_code_map_render_short_first_sentence():
    assert _code_map_render_short('Делает A. И ещё B.') == 'Делает A'
    assert _code_map_render_short('Просто суть.') == 'Просто суть'


def test_code_map_render_keys_cap():
    assert _code_map_render_keys(f'пишет extra: {", ".join(f"k{n}" for n in range(1, CODE_MAP_RENDER_KEYS + 3))}') \
        == 'пишет extra: k1, k2, k3, k4, k5, k6 +2'
    assert _code_map_render_keys('пишет extra: k1') == 'пишет extra: k1'
    assert _code_map_render_keys('просто текст') == 'просто текст'


def test_code_map_render_member_safe_names():
    assert _code_map_render_member('data-get') == 'data_get'
    assert _code_map_render_member('') == '_'


def test_code_map_render_if_strips_leading_word():
    assert _code_map_render_if('если оплата есть') == 'оплата есть'
    assert _code_map_render_if('If x') == 'x'
    assert _code_map_render_if('когда x') == 'когда x'


def test_code_map_render_shape_follows_shapes_table():
    for kind, (opener, closer, css, _) in CODE_MAP_RENDER_TREE_SHAPES.items():
        assert _code_map_render_shape('x', kind) == f'{opener}"{CODE_MAP_RENDER_ICON_SLOT}x"{closer}:::{css}'
    with pytest.raises(KeyError):
        _code_map_render_shape('x', 'нет-такого')


def test_code_map_render_step_helper_rows():
    shared = {'token': {}}
    assert _code_map_render_step(_step('external', 'Bank'), shared) == 'S->>X: Bank'
    assert _code_map_render_step(_step('key', 'token', op='write'), shared) == 'S->>D: пишет token'
    assert _code_map_render_step(_step('key', 'чужой', op='read'), shared) == ''
    assert _code_map_render_step(_step('fn', 'helper()'), shared) == ''


def test_code_map_render_ids_short_and_stable():
    ids = _Ids()
    assert ids.get('a', 'раз') == 'a0'
    assert ids.get('a', 'раз') == 'a0' and ids.get('a', 'два') == 'a1' and ids.get('b', 'раз') == 'b2'


def test_code_map_render_worst_by_body_lines(tmp_path):
    file = tmp_path / 'A.php'
    func = _func('f1', file=file, line=10, end=20)
    assert _code_map_render_worst(func, [_finding('crit', file=file, line=15)], str(tmp_path)) == 'crit'
    assert _code_map_render_worst(func, [_finding('warn', file=file, line=12),
                                         _finding('minor', file=file, line=13)], str(tmp_path)) == 'warn'
    assert _code_map_render_worst(func, [_finding('crit', file=file, line=21)], str(tmp_path)) == ''
    assert _code_map_render_worst(func, [_finding('crit', file=file, line=4)], str(tmp_path)) == ''
    assert _code_map_render_worst(func, [_finding('crit', file=tmp_path / 'B.php', line=12)], str(tmp_path)) == ''


def test_code_map_render_fns_entries_first(tmp_path):
    f1 = _func('f1', file=tmp_path / 'A.php', line=10)
    f2 = _func('f2', file=tmp_path / 'A.php', line=5, entry=True)
    f3 = _func('f3', file=tmp_path / 'A.php', line=1)
    assert _code_map_render_fns([f1, f2, f3], {'f1': {}, 'f2': {}}) == ['f2', 'f1']


def test_code_map_render_meta_shape():
    assert _meta('заголовок', 'function', 'A.php', 3, ['строка']) == \
        {'t': 'заголовок', 'k': 'function', 'f': 'A.php', 'l': 3, 'd': ['строка']}
    assert _meta('x', 'k', fn='f1', file='A.php') == {'t': 'x', 'k': 'k', 'f': '', 'l': 0, 'd': [],
                                                      'fn': 'f1', 'file': 'A.php'}


def test_code_map_render_func_meta_from_parse(tmp_path):
    f2 = _func('f2', 'm2', 'B', tmp_path / 'B.php', 8)
    acts = [_act('call', 3, target='f2'), _act('key', 4, label='k', op='write', family='extra'),
            _act('external', 5, label='Bank'), _act('key', 6, label='k', op='read', family='extra')]
    f1 = _func('f1', 'op', 'A', tmp_path / 'A.php', 3, acts, entry=True)
    meta = _code_map_render_func_meta(f1, {'f1': f1, 'f2': f2}, str(tmp_path))
    assert meta['t'] == 'A.op()' and meta['fn'] == 'f1' and meta['file'] == 'A.php'
    assert meta['d'][:4] == ['вход: её зовёт каркас (контроллер, очередь, CLI)', 'зовёт B.m2()',
                             'пишет extra.k', 'чужая система: Bank']


def test_code_map_render_func_meta_plain_words(tmp_path):
    f1 = _func('f1', 'op', 'A', tmp_path / 'A.php', 3)
    plain = {'summary': 'Читает заказ', 'input': 'id', 'output': 'заказ',
             'steps': [{'do': 'читает кэш', 'if': 'если есть id', 'kind': 'read', 'lines': [3]}]}
    meta = _code_map_render_func_meta(f1, {}, str(tmp_path), plain)
    assert meta['t'] == 'Читает заказ' and meta['in'] == 'id' and meta['out'] == 'заказ'
    assert meta['d'] == ['читает кэш — если есть id']            # «если» подставляет генератор, приставку из шага снимает `_code_map_render_if`
    assert meta['model'] is True


def test_code_map_render_func_meta_long_body(tmp_path):
    acts = [_act('external', 10 + n, label=f'x{n}') for n in range(14)]
    f1 = _func('f1', 'op', 'A', tmp_path / 'A.php', 3, acts)
    meta = _code_map_render_func_meta(f1, {}, str(tmp_path))
    assert meta['d'][-1] == '… ещё действий: 2'
    assert len(meta['d']) == 13


def test_code_map_render_func_meta_empty():
    f1 = _func('f1', 'op', 'A', '/tmp/A.php', 3)
    assert _code_map_render_func_meta(f1, {}, '')['d'] == ['действий нет']


def test_code_map_render_mark_silent_without_marks():
    step = _step('read', 'x')
    item = _meta('x', 'read', 'A.php', 5)
    assert _code_map_render_mark('s0', step, 'A.php', {}, item) == []
    assert 'lvl' not in item


# ————— fixtures —————


def _func(func_id, name='op', cls='Cls', file=None, line=10, acts=(), entry=False, public=True, end=None, kw=None):
    """Дайджест функции — как строит `code_map_model`."""
    return {'id': func_id, 'name': name, 'cls': cls, 'kw': kw or 'class', 'file': str(file), 'line': line,
            'entry': entry, 'public': public, 'acts': [dict(act) for act in acts], 'end': end or line}


def _act(kind='external', line=10, cond='', conds=(), **fields):
    return {'kind': kind, 'line': line, 'cond': cond, 'conds': list(conds), **fields}


def _step(kind='external', label='шаг', file=None, line=5, conds=(), **fields):
    return {'kind': kind, 'label': label, 'file': str(file), 'line': line, 'conds': list(conds),
            'caught': [], 'via': 'A.php::C::op', **fields}


def _scenario(sid='s1', label='Заказ', steps=(), file=None, line=1):
    return {'id': sid, 'label': label, 'file': str(file), 'line': line, 'steps': [dict(step) for step in steps]}


def _ref(scenario, safe=True, line=3):
    return {'scenario': scenario, 'family': 'extra', 'line': line, 'safe': safe}


def _finding(level='crit', kind='unsafe', file=None, line=10, text='Находка', scenario=''):
    return {'kind': kind, 'level': level, 'scenario': scenario, 'text': text, 'file': str(file), 'line': line}


def _model(scenarios=(), keys=None, funcs=()):
    return {'scenarios': [dict(scenario) for scenario in scenarios], 'keys': keys if keys is not None else {},
            'funcs': list(funcs)}
