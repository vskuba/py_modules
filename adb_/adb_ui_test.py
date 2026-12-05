"""Тесты карты экрана: разбор дампа, точка нажатия, поиск цели, карта текстом — офлайн, на готовом XML.

`adb_run` (команда adb) подменён во всех тестах, где что-то вообще доходит до
устройства; остальное функции принимают готовый XML или список узлов, так что
разбирается настоящая механика: границы, предки, ранжирование совпадений, склейка
узлов в цель. `time` подставлен — ожидания не спят по-настоящему.
"""
import pytest

import adb_.adb_ui as ui

# Живой дамп типичного экрана: строка поиска, кнопка с подписью доступности,
# кликабельная строка с надписью внутри, прокручиваемый список и нижняя вкладка
# с ярлыком нулевых границ.
SCREEN = '''<?xml version="1.0" encoding="UTF-8"?>
<hierarchy rotation="0">
  <node index="0" text="" resource-id="" class="android.widget.FrameLayout" package="com.app" content-desc="" bounds="[0,0][1080,1920]" clickable="false" enabled="true" scrollable="false">
    <node index="0" text="Search" resource-id="com.app:id/search" class="android.widget.EditText" package="com.app" content-desc="" bounds="[40,100][1040,180]" clickable="false" enabled="true" scrollable="false"/>
    <node index="1" text="" resource-id="" class="android.widget.ImageButton" package="com.app" content-desc="Отправить" bounds="[900,100][1040,180]" clickable="true" enabled="true" scrollable="false"/>
    <node index="2" text="" resource-id="com.app:id/row" class="android.view.ViewGroup" package="com.app" content-desc="" bounds="[0,400][1080,560]" clickable="true" enabled="true" scrollable="false">
      <node text="Settings" resource-id="" class="android.widget.TextView" package="com.app" content-desc="" bounds="[100,450][400,510]" clickable="false" enabled="true" scrollable="false"/>
    </node>
    <node index="3" text="" resource-id="" class="android.widget.ScrollView" package="com.app" content-desc="" bounds="[0,600][1080,1600]" clickable="false" enabled="true" scrollable="true">
      <node text="Long list" resource-id="" class="android.widget.TextView" package="com.other" content-desc="" bounds="[20,700][300,760]" clickable="false" enabled="true" scrollable="false"/>
    </node>
    <node index="4" text="" resource-id="" class="android.widget.TabWidget" package="com.app" content-desc="" bounds="[0,1800][1080,1920]" clickable="false" enabled="true" scrollable="false">
      <node text="" resource-id="" class="android.widget.FrameLayout" package="com.app" content-desc="" bounds="[0,1800][540,1920]" clickable="true" enabled="true" scrollable="false">
        <node text="Files" resource-id="" class="android.widget.TextView" package="com.app" content-desc="" bounds="[0,0][0,0]" clickable="false" enabled="true" scrollable="false"/>
      </node>
    </node>
  </node>
</hierarchy>'''


# ————— границы —————

def test_bounds_parse_reads_four_numbers():
    """`[110,347][970,479]` — четыре числа; всё остальное — не границы."""
    assert ui._bounds_parse('[110,347][970,479]') == (110, 347, 970, 479)
    assert ui._bounds_parse('bounds="[-5,0][10,20]"') == (-5, 0, 10, 20)
    assert ui._bounds_parse('') == ()
    assert ui._bounds_parse('[0,0]') == ()
    assert ui._bounds_parse('[1,2][3,4][5,6]') == ()


def test_area_gives_sizeless_nodes_infinity():
    """Безразмерный элемент в споре площади — бесконечность, иначе он побеждал бы любой."""
    assert ui._area((0, 0, 10, 20)) == 200
    assert ui._area((0, 0, 0, 0)) == 2 ** 31
    assert ui._area(()) == 2 ** 31


# ————— срез XML из вывода —————

def test_xml_slice_cuts_utility_tail():
    """Строка об успехе, приклеенная к дампу в тот же поток, вырезается, дерево остаётся."""
    assert ui._xml_slice('мусор ' + SCREEN + '\r\nUI hierchary dumped to: /dev/tty') == SCREEN


def test_xml_slice_without_tree_raises():
    """Ни дерева, ни хвоста — это не вывод дампа, а ошибка."""
    with pytest.raises(RuntimeError, match='нет дерева'):
        ui._xml_slice('ERROR: could not get idle state.')


# ————— дамп с попытками —————

def test_dump_calls_uiautomator_and_slices_answer(monkeypatch):
    """Команда — exec-out uiautomator dump /dev/tty; ответ режется до чистого XML."""
    seen = []

    def fake_run(*args, serial='', timeout=0):
        seen.append((args, serial))
        return 'UI hierchary dumped to: /dev/tty\r\n' + SCREEN

    monkeypatch.setattr(ui, 'adb_run', fake_run)
    assert ui.adb_ui_dump(serial='S') == SCREEN
    assert seen[0][0] == ('exec-out', 'uiautomator', 'dump', '/dev/tty')
    assert seen[0][1] == 'S'


def test_dump_retries_while_screen_animates(monkeypatch):
    """Экран анимируется — дамп повторяется с паузой, пока не замрёт; первая удача обрывает цикл."""
    answers = ['ERROR could not get idle state.', '', SCREEN]
    pauses = []
    monkeypatch.setattr(ui, 'adb_run', lambda *a, **k: answers.pop(0))
    monkeypatch.setattr(ui.time, 'sleep', pauses.append)
    assert ui.adb_ui_dump().startswith('<?xml')
    assert not answers and pauses == [ui.ADB_UI_TRY_PAUSE] * 2


def test_dump_raises_after_last_try_with_output_excerpt(monkeypatch):
    """Все попытки мимо — ошибка с кусочком вывода: почему именно было пусто, видно сразу."""
    monkeypatch.setattr(ui, 'adb_run', lambda *a, **k: 'ERROR: could not get idle state.')
    monkeypatch.setattr(ui.time, 'sleep', lambda s: None)
    with pytest.raises(RuntimeError, match='дерево не получено.*could not get idle state'):
        ui.adb_ui_dump()


def test_dump_tries_at_least_once_even_with_zero(monkeypatch):
    """tries=0 — всё равно одна попытка, а не тишина нулевого цикла."""
    calls = []
    monkeypatch.setattr(ui, 'adb_run', lambda *a, **k: (calls.append(1), SCREEN)[1])
    ui.adb_ui_dump(tries=0)
    assert len(calls) == 1


# ————— узлы из дерева —————

def test_nodes_reads_flags_and_finds_clickable_ancestor(monkeypatch):
    """Флаги из атрибутов; точка нажатия надписи — центр кликабельного предка, а не самой надписи."""
    monkeypatch.setattr(ui, 'adb_run', lambda *a, **k: SCREEN)
    nodes = {n['text'] or n['desc']: n for n in ui.adb_ui_nodes()}
    search = nodes['Search']
    assert search['edit'] is True and search['clickable'] is False
    assert search['id'] == 'com.app:id/search'
    assert search['tap'] == (540, 140)                     # своего центра: кликабельных предков нет
    settings = nodes['Settings']
    assert settings['tap'] == (540, 480)                   # центр строки-родителя, не надписи (250, 480)
    assert nodes['Отправить']['tap'] == (970, 140)         # сам кликабельный


def test_nodes_keeps_zero_bounds_label_under_clickable_parent():
    """Ярлык вкладки с `[0,0][0,0]` — не мусор: координату даёт предок, а надпись остаётся при цели."""
    nodes = ui.adb_ui_nodes(xml=SCREEN)
    files = next(n for n in nodes if n['text'] == 'Files')
    assert files['bounds'] == (0, 0, 0, 0)
    assert files['tap'] == (270, 1860)                     # центр кликабельного предка


def test_nodes_drops_targetless_node():
    """Ни своих границ, ни предка с координатами — нажимать некуда, узел выбрасывается."""
    xml = ('<hierarchy><node text="ghost" content-desc="" resource-id="" class="c" '
           'package="p" bounds="[0,0][0,0]"/></hierarchy>')
    assert ui.adb_ui_nodes(xml=xml) == []


def test_nodes_broken_xml_raises():
    """Дамп — не XML: та же RuntimeError, что и у других сбоев разбора, а не ET.ParseError."""
    with pytest.raises(RuntimeError, match='XML не разобран'):
        ui.adb_ui_nodes(xml='<<broken')


# ————— поиск цели —————

def test_find_exact_beats_substring_and_text_beats_desc():
    """Целимое совпадение старше вхождения; среди цельных — текст старше подписи доступности."""
    nodes = ui.adb_ui_nodes(xml=SCREEN)
    assert ui.adb_ui_find('Settings', nodes=nodes)['text'] == 'Settings'
    assert ui.adb_ui_find('отправ', nodes=nodes)['desc'] == 'Отправить'    # регистр не важен
    assert ui.adb_ui_find('settings', nodes=nodes)['text'] == 'Settings'   # вхождение тоже ищется
    assert ui.adb_ui_find('search', nodes=nodes)['id'] == 'com.app:id/search'


def test_find_exact_mode_rejects_substrings():
    """--exact: часть надписи не цель, целиком — по-прежнему цель."""
    nodes = ui.adb_ui_nodes(xml=SCREEN)
    assert ui.adb_ui_find('Setting', nodes=nodes, exact=True) == {}
    assert ui.adb_ui_find('SETTINGS', nodes=nodes, exact=True)['text'] == 'Settings'


def test_find_ties_break_by_smaller_area():
    """Одинаковое совпадение у двух целей — берётся меньшая: надпись, а не обёртка вокруг."""
    xml = ('<hierarchy>'
           '<node text="OK" content-desc="" resource-id="" class="android.view.ViewGroup" '
           'package="p" clickable="true" enabled="true" bounds="[0,0][1080,2000]"/>'
           '<node text="OK" content-desc="" resource-id="" class="android.widget.Button" '
           'package="p" clickable="true" enabled="true" bounds="[400,900][680,980]"/>'
           '</hierarchy>')
    nodes = ui.adb_ui_nodes(xml=xml)
    assert ui.adb_ui_find('OK', nodes=nodes)['class'].endswith('Button')


def test_find_prefers_bounded_node_over_zero_bounds():
    """Цельное совпадение у узла без границ — проигрывает равному с границами: тот хотя бы видим."""
    xml = ('<hierarchy>'
           '<node text="" content-desc="" resource-id="" class="c" package="p" '
           'clickable="true" enabled="true" bounds="[0,10][20,30]">'
           '<node text="Tab" content-desc="" resource-id="" class="c" package="p" '
           'clickable="false" enabled="true" bounds="[0,0][0,0]"/></node>'
           '<node text="Tab" content-desc="" resource-id="" class="c" package="p" '
           'clickable="true" enabled="true" bounds="[100,10][200,30]"/>'
           '</hierarchy>')
    nodes = ui.adb_ui_nodes(xml=xml)
    assert ui.adb_ui_find('Tab', nodes=nodes)['bounds'] == (100, 10, 200, 30)


def test_find_missing_returns_empty():
    """Нет такой надписи — пустой словарь: вызывающий решает сам, ругаться или ждать."""
    assert ui.adb_ui_find('Nope', nodes=ui.adb_ui_nodes(xml=SCREEN)) == {}


# ————— ожидание —————

def test_wait_returns_when_element_appears(monkeypatch):
    """Экран перерисовывается не мгновенно: ждём между опросами, дождались — отдаём элемент."""
    node = {'text': 'Done'}
    answers = [{}, {}, node]
    pauses = []
    monkeypatch.setattr(ui, 'adb_ui_find', lambda *a, **k: answers.pop(0))
    monkeypatch.setattr(ui.time, 'sleep', pauses.append)
    assert ui.adb_ui_wait('Done', timeout=10) == node
    assert len(pauses) == 2


def test_wait_raises_after_timeout(monkeypatch):
    """Не появился за потолок — TimeoutError с названным временем, а не бесконечный цикл."""
    clock = [0.0]
    monkeypatch.setattr(ui, 'adb_ui_find', lambda *a, **k: {})
    monkeypatch.setattr(ui.time, 'sleep', lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(ui.time, 'monotonic', lambda: clock[0])
    with pytest.raises(TimeoutError, match='не появился за 3 с'):
        ui.adb_ui_wait('Done', timeout=3)


# ————— карта текстом —————

def test_text_merges_nodes_shares_one_tap_point():
    """Строка и её надпись — одна цель: строка одна, обе надписи через точку, метка родителя."""
    lines = ui.adb_ui_text(nodes=ui.adb_ui_nodes(xml=SCREEN)).splitlines()
    assert lines[0] == 'com.app'                                   # чьё окно — самый частый пакет
    assert len(lines) == 6
    row = next(line for line in lines if 'Settings' in line)
    assert '[ 540, 480]' in row and row.rstrip().endswith('нажать')
    assert sum('480' in line for line in lines) == 1               # строка+ярлык не разъехались


def test_text_orders_top_down_and_marks_capabilities():
    """Порядок сверху вниз; пометки — что с целью можно делать; у поля ввода — свой флаг."""
    lines = ui.adb_ui_text(nodes=ui.adb_ui_nodes(xml=SCREEN)).splitlines()
    bodies = [line.partition(']')[2].split() for line in lines[1:]]
    assert [b[0] for b in bodies[:2]] == ['Search', 'Отправить']   # одна высота — по x
    assert lines[1].rstrip().endswith('ввод')
    assert next(line for line in lines if 'Long list' in line) == '[ 160, 730] Long list'
    assert next(line for line in lines if 'Files' in line).rstrip().endswith('нажать')


def test_text_names_class_without_labels_and_mutes_disabled():
    """Цель без надписей называется классом; выключенный элемент помечается, цель не пропадает."""
    xml = ('<hierarchy><node text="" content-desc="" resource-id="" class="android.widget.ImageButton" '
           'package="p" clickable="true" enabled="false" bounds="[0,10][20,30]"/></hierarchy>')
    [header, line] = ui.adb_ui_text(nodes=ui.adb_ui_nodes(xml=xml)).splitlines()
    assert header == 'p'
    assert '<ImageButton>' in line and line.rstrip().endswith('нажать выключен')


def test_text_empty_screen_is_empty_string():
    """Canvas/WebView: целей нет — пустая строка, это сигнал звать зрение, а не молчание CLI."""
    assert ui.adb_ui_text(nodes=[]) == ''
    assert ui._package_main([]) == 'приложение неизвестно'
