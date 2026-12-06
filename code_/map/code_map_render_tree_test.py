"""Офлайн-тесты дерева файлов схемы: индекс карточек, разметка, легенда, иконки.

Дерево — спутник `code_map_render`: те же синтетические словари модели, ни разбора,
ни файлов; пути — временные каталоги, `_rel` даёт стабильные относительные пути.
"""
import pytest

from code_.map.code_map_render_tree import (
    CODE_MAP_RENDER_TREE_ICONS, CODE_MAP_RENDER_TREE_IDE, CODE_MAP_RENDER_TREE_JS,
    CODE_MAP_RENDER_TREE_SHAPES, _code_map_render_tree_dirs, _LEGEND_SHAPES,
    code_map_render_tree_html, code_map_render_tree_icon, code_map_render_tree_index,
    code_map_render_tree_legend)

# ————— индекс карточек —————


def test_tree_index_files_cards(tmp_path):
    a, b = tmp_path / 'A.php', tmp_path / 'b' / 'B.php'
    model = {'scenarios': [_scenario('f1', 'Заказ', file=a, steps=[
                 _step('external', 'Bank', file=a, line=7), _step('db', 'заказ', file=a, line=3),
                 _step('external', 'Bank', file=a, line=7),        # повтор — одна строка
                 _step('fn', 'helper', file=a, line=9)])],          # не вид шага — мимо карточки
             'keys': {}, 'funcs': [_digest('f1', a, 10), _digest('f2', b, 5, acts=[])]}
    facts = [_fact('f1', a, 'worker', 10), _fact('f2', b, 'plain', 5), _fact('f9', a, 'quiet', 11)]
    index = code_map_render_tree_index(model, [_finding('warn', a, 12), _finding('crit', a, 4)],
                                       facts, [str(a), str(b), str(tmp_path / 'C.php')], str(tmp_path))
    assert sorted(index) == ['dirs', 'files', 'icons', 'ide', 'root', 'scenarios']
    assert index['root'] == str(tmp_path.resolve()) and index['ide'] == CODE_MAP_RENDER_TREE_IDE
    assert index['scenarios'] == ['Заказ']
    card = index['files']['A.php']
    assert [row['line'] for row in card['steps']] == [3, 7] and card['steps'][1]['via'] == 'op'
    assert card['funcs'] == [{'name': 'worker', 'cls': 'Api', 'kw': 'class', 'line': 10, 'entry': True}]
    assert card['worst'] == 'crit'                                  # худшая из находок
    assert card['scenarios'] == [0]
    assert list(index['files']) == ['A.php', 'b/B.php', 'C.php']   # разобранный файл без логики — тоже карточка
    assert index['files']['C.php'] == {'funcs': [], 'steps': [], 'findings': [], 'scenarios': [], 'worst': ''}


def test_tree_index_dirs_sum_cards(tmp_path):
    a, b = tmp_path / 'b' / 'B.php', tmp_path / 'b' / 'c' / 'C.php'
    model = {'scenarios': [_scenario('f1', 'Заказ', file=a, steps=[_step('db', 'заказ', file=a, line=3)])],
             'keys': {}, 'funcs': [_digest('f1', a, 10)]}
    index = code_map_render_tree_index(model, [_finding('minor', b, 4)], [_fact('f1', a, 'w', 10)],
                                       [str(a), str(b)], str(tmp_path))
    dirs = index['dirs']
    assert sorted(dirs) == ['', 'b', 'b/c']
    assert dirs['']['worst'] == 'minor' and dirs['b']['worst'] == 'minor'
    assert dirs['']['scenarios'] == [0] and dirs['b/c']['scenarios'] == []
    assert [row['path'] for row in dirs['b']['files']] == ['b/B.php', 'b/c/C.php']
    assert dirs['b']['files'][0]['acts'] == 1
    assert all(f['file'] for f in dirs['']['findings'])            # находка подписана файлом


def test_tree_index_empty_scenarios(tmp_path):
    index = code_map_render_tree_index({'scenarios': [], 'keys': {}, 'funcs': []}, [], [], [], '')
    assert index['scenarios'] == [] and index['files'] == {} and index['root'] == ''


def test_tree_dirs_builder_without_index(tmp_path):
    cards = {'A.php': {'funcs': [], 'steps': [], 'findings': [], 'scenarios': [1], 'worst': ''},
             'b/B.php': {'funcs': [], 'steps': [], 'findings': [], 'scenarios': [0, 1], 'worst': 'warn'}}
    dirs = _code_map_render_tree_dirs(cards)
    assert dirs['']['worst'] == 'warn' and sorted(dirs['']['scenarios']) == [0, 1]


# ————— разметка дерева —————


def test_tree_html_folders_files_and_counts(tmp_path):
    a, b = tmp_path / 'A.php', tmp_path / 'b' / 'B.php'
    model = {'scenarios': [_scenario('f1', 'Заказ', file=a, steps=[_step('db', 'заказ', file=a, line=3)])],
             'keys': {}, 'funcs': [_digest('f1', a, 10)]}
    index = code_map_render_tree_index(model, [], [_fact('f1', a, 'worker', 10)], [str(a), str(b)], str(tmp_path))
    html = code_map_render_tree_html(index, 'проект')
    assert html.startswith('<aside class="tree" aria-label="Файлы">')
    assert 'data-dir-path="b"' in html and html.count('<ul>') >= 2     # папка — вложенный список
    assert 'data-file="A.php"' in html and 'title="функций: 1"' in html
    assert '<span class="name">worker()</span>' in html and '<span class="kw">class</span>' in html
    assert 'node file empty' in html and 'логики нет' in html          # файл без логики — не кнопка


def test_tree_html_root_name_escaped():
    index = {'files': {}, 'root': '', 'ide': '', 'icons': {}, 'scenarios': [], 'dirs': {}}
    html = code_map_render_tree_html(index, 'код & тест')
    assert 'код &amp; тест/' in html and html.endswith('</aside>')


# ————— легенда и иконки —————


def test_tree_legend_lists_every_shape_word():
    legend = code_map_render_tree_legend()
    assert 'aria-controls="legend"' in legend and 'Легенда' in legend
    for kind, row in CODE_MAP_RENDER_TREE_SHAPES.items():
        assert f'class="s-{row[2]}"' in legend, kind                 # миниатюра формы — тем же классом
        assert row[3] in legend                                      # каждое слово расшифровки на месте
    assert 'пунктирная стрелка — данные читаются' in legend
    assert '<span class="dot crit"></span>' in legend


def test_tree_legend_shapes_cover_shapes_table():
    assert set(_LEGEND_SHAPES) == set(CODE_MAP_RENDER_TREE_SHAPES)


def test_tree_shapes_table_is_the_single_source():
    for kind, (opener, closer, css, word) in CODE_MAP_RENDER_TREE_SHAPES.items():
        assert opener and closer and css and word, kind             # форма, класс и слово — из одной строки


def test_tree_icons_svg_and_index_map():
    svg = code_map_render_tree_icon('file')
    assert svg.startswith('<svg class="ico ico-file"') and '</svg>' in svg
    with pytest.raises(KeyError):
        code_map_render_tree_icon('нет-такого')
    index = code_map_render_tree_index({'scenarios': [], 'keys': {}, 'funcs': []}, [], [], [], '')
    assert set(index['icons']) == set(CODE_MAP_RENDER_TREE_ICONS)
    assert index['icons']['folder'] == code_map_render_tree_icon('folder')


# ————— клиентский скрипт —————


def test_tree_js_reads_data_blob():
    assert 'getElementById(\'code-map-data\')' in CODE_MAP_RENDER_TREE_JS
    assert 'mermaid' in CODE_MAP_RENDER_TREE_JS                      # схемы дорисовывает на стороне браузера


# ————— fixtures —————


def _digest(func_id, file, line, acts=('db',)):
    """Функция модели — как строит `code_map_model`; без действий — не «живая»."""
    return {'id': func_id, 'name': 'op', 'cls': 'Api', 'kw': 'class', 'file': str(file), 'line': line,
            'entry': False, 'public': True, 'acts': [{'kind': kind, 'line': line, 'cond': '', 'conds': []}
                                                     for kind in acts], 'end': line}


def _fact(func_id, file, name, line, cls='Api', kw='class'):
    return {'id': func_id, 'name': name, 'cls': cls, 'kw': kw, 'file': str(file), 'line': line}


def _step(kind, label, file, line, op=''):
    return {'kind': kind, 'label': label, 'file': str(file), 'line': line, 'conds': [], 'caught': [],
            'op': op, 'via': 'A.php::Api::op'}


def _scenario(sid, label, file, steps=(), line=1):
    return {'id': sid, 'label': label, 'file': str(file), 'line': line, 'steps': list(steps)}


def _finding(level, file, line, text='Находка'):
    return {'kind': 'unsafe', 'level': level, 'scenario': '', 'text': text, 'file': str(file), 'line': line}
