"""Тесты `apk_`: список записей, фильтр дампа, разбор xmltree, выбор aapt2 — офлайн.

APK — настоящий zip, собранный в tmp_path: `apk_entries`/`apk_extract` работают с
ним без подделок. `aapt2` в CI нет и быть не может — его вывод подменяем точкой
`_aapt2_run`, а проверяем свою логику: контекст строк дампа, угадывание пути
записи, склейка перенесённых значений pathData, выбор свежей версии build-tools.
"""
import os
import shutil
import subprocess
import sys
import zipfile
from types import ModuleType, SimpleNamespace

import pytest

import apk_.apk_ as mod


# ————— общие заготовки —————

def _make_apk(tmp_path, names, root='app.apk'):
    """Настоящий zip-«APK» с указанными записями; возвращает путь к файлу."""
    apk = tmp_path / root
    with zipfile.ZipFile(apk, 'w') as zf:
        for name in names:
            zf.writestr(name, b'payload-' + name.encode())
    return str(apk)


def _fake_aapt2_run(monkeypatch, out='', args_box=None):
    """Подмена запуска aapt2: фиксированный вывод, вызов аргументов — в box."""
    def fake(args):
        if args_box is not None:
            args_box.append(list(args))
        return out
    monkeypatch.setattr(mod, '_aapt2_run', fake)


def _fake_pil(monkeypatch, calls):
    """PIL-подделка: `open(...).convert(...).save(path)` пишет заглушку и помнит путь."""
    pil = ModuleType('PIL')

    class _Image:
        def __init__(self, src):
            self._src = src

        def convert(self, mode):
            return self

        def save(self, path):
            calls.append((self._src, path))
            with open(path, 'wb') as f:
                f.write(b'PNG')

    pil.Image = SimpleNamespace(open=lambda path: _Image(path))
    monkeypatch.setitem(sys.modules, 'PIL', pil)


# ————— apk_entries: список и фильтры —————

def test_apk_entries_sorted_whole_list(tmp_path):
    """Без фильтра — все записи, отсортированные по имени."""
    apk = _make_apk(tmp_path, ['resources.arsc', 'AndroidManifest.xml', 'classes.dex',
                               'res/drawable/ic_a.xml', 'assets/data.json'])
    assert mod.apk_entries(apk) == ['AndroidManifest.xml', 'assets/data.json', 'classes.dex',
                                    'res/drawable/ic_a.xml', 'resources.arsc']


def test_apk_entries_pattern_filters_by_fnmatch(tmp_path):
    """fnmatch-шаблон: `res/drawable*/` ловит и dpi-варианты, чужие имена — нет."""
    apk = _make_apk(tmp_path, ['res/drawable/ic_a.xml', 'res/drawable-hdpi/ic_b.webp',
                               'res/layout/activity.xml', 'assets/drawable_notes.txt'])
    assert mod.apk_entries(apk, 'res/drawable*/ic_*') == ['res/drawable-hdpi/ic_b.webp',
                                                          'res/drawable/ic_a.xml']


def test_apk_entries_base_only_drops_apk_junk(tmp_path):
    """base_only оставляет res/ и assets/, выбрасывая META-INF, dex и arsc."""
    apk = _make_apk(tmp_path, ['META-INF/CERT.SF', 'classes.dex', 'resources.arsc',
                               'res/mipmap/ic.webp', 'assets/app.so'])
    assert mod.apk_entries(apk, base_only=True) == ['assets/app.so', 'res/mipmap/ic.webp']


def test_apk_entries_missing_file_raises(tmp_path):
    """Файла нет — FileNotFoundError, а не пустой список."""
    with pytest.raises(FileNotFoundError, match='APK не найден'):
        mod.apk_entries(str(tmp_path / 'nope.apk'))


def test_apk_entries_not_a_zip_raises(tmp_path):
    """Файл есть, но это не zip — ValueError (не перепутать с «нет файла»)."""
    junk = tmp_path / 'junk.apk'
    junk.write_bytes(b'not a zip at all')
    with pytest.raises(ValueError, match='не является APK'):
        mod.apk_entries(str(junk))


# ————— apk_dump: grep с контекстом и фильтр конфигурации —————

DUMP = """packages:
package com.example id=0x7f
  type drawable id=02
    resource 0x7f020001 drawable/splash_icon
      (default) config=default: (file) res/drawable/splash.xml (file offset 88)
      (xxhdpi) config=xxhdpi: (file) res/drawable-xxhdpi/splash.png (file offset 190)
    resource 0x7f020002 drawable/logo
      (default) config=default: (file) res/drawable/logo.png (file offset 240)
  type string id=03
    resource 0x7f030000 string/title
      (default) config=default: (string8) "Hello"
      (ua) config=ua: (string8) "Pryvit"
"""


def _dump(monkeypatch, grep, config='default'):
    _fake_aapt2_run(monkeypatch, out=DUMP)
    return mod.apk_dump('app.apk', grep, config=config)


def test_apk_dump_without_grep_returns_all_lines(monkeypatch):
    """Пустой grep — дамп целиком, строка за строкой; apk передан aapt2."""
    box = []
    _fake_aapt2_run(monkeypatch, out='one\ntwo\n', args_box=box)
    assert mod.apk_dump('app.apk') == ['one', 'two']
    assert box == [['dump', 'resources', 'app.apk']]


def test_apk_dump_value_match_carries_resource_header(monkeypatch):
    """Значение без имени ресурса бесполезно — заголовок `resource` приклеен к нему."""
    out = _dump(monkeypatch, 'offset 190', config='')
    assert out == ['    resource 0x7f020001 drawable/splash_icon',
                   '      (xxhdpi) config=xxhdpi: (file) res/drawable-xxhdpi/splash.png '
                   '(file offset 190)']


def test_apk_dump_resource_name_match_not_duplicated(monkeypatch):
    """Совпало имя ресурса — ровно одна строка, без дубля заголовка; регистр всеяден."""
    out = _dump(monkeypatch, 'SPLASH_ICON', config='')
    assert out == ['    resource 0x7f020001 drawable/splash_icon']


def test_apk_dump_header_printed_once_for_several_values(monkeypatch):
    """Два совпадения под одним ресурсом — заголовок один раз перед обоими."""
    out = _dump(monkeypatch, 'string8', config='')
    assert out == ['    resource 0x7f030000 string/title',
                   '      (default) config=default: (string8) "Hello"',
                   '      (ua) config=ua: (string8) "Pryvit"']


def test_apk_dump_config_filters_value_lines(monkeypatch):
    """config='default' режет строки чужих конфигураций; config='' оставляет все."""
    kept = _dump(monkeypatch, 'splash', config='default')
    assert kept == ['    resource 0x7f020001 drawable/splash_icon',
                    '      (default) config=default: (file) res/drawable/splash.xml '
                    '(file offset 88)']
    assert '      (xxhdpi) config=xxhdpi: (file) res/drawable-xxhdpi/splash.png ' \
        '(file offset 190)' in _dump(monkeypatch, 'splash', config='')


def test_apk_dump_no_match_returns_empty(monkeypatch):
    """Ничего не совпало — пустой список, без мусора из заголовков."""
    assert _dump(monkeypatch, 'nonexistent_token') == []


# ————— apk_xml: путь записи и угадывание —————

def test_apk_xml_exact_entry_passed_to_aapt2(tmp_path, monkeypatch):
    """Точное имя записи уходит в aapt2 как есть, вывод возвращается целиком."""
    apk = _make_apk(tmp_path, ['AndroidManifest.xml'])
    box = []
    _fake_aapt2_run(monkeypatch, out='E: manifest (line=1)\n', args_box=box)
    assert mod.apk_xml(apk, 'AndroidManifest.xml') == 'E: manifest (line=1)\n'
    assert box == [['dump', 'xmltree', '--file', 'AndroidManifest.xml', apk]]


def test_apk_xml_guesses_single_res_candidate(tmp_path, monkeypatch):
    """«ic_logo.xml» без res/ угадывается, если кандидат ровно один."""
    apk = _make_apk(tmp_path, ['AndroidManifest.xml', 'res/drawable/ic_logo.xml'])
    box = []
    _fake_aapt2_run(monkeypatch, out='E: vector (line=2)\n', args_box=box)
    mod.apk_xml(apk, 'ic_logo.xml')
    assert box[0][3] == 'res/drawable/ic_logo.xml'


def test_apk_xml_ambiguous_guess_raises_with_candidates(tmp_path, monkeypatch):
    """Два кандидата под одним именем — ValueError, и оба имени названы в сообщении."""
    apk = _make_apk(tmp_path, ['res/drawable/ic_logo.xml', 'res/drawable-v21/ic_logo.xml'])
    _fake_aapt2_run(monkeypatch, out='')
    with pytest.raises(ValueError) as err:
        mod.apk_xml(apk, 'ic_logo.xml')
    msg = str(err.value)
    assert 'res/drawable-v21/ic_logo.xml' in msg and 'res/drawable/ic_logo.xml' in msg


def test_apk_xml_absent_without_lookalikes_says_none(tmp_path, monkeypatch):
    """Похожих записей нет — так и написано, aapt2 не зовётся вовсе."""
    apk = _make_apk(tmp_path, ['AndroidManifest.xml', 'classes.dex'])
    box = []
    _fake_aapt2_run(monkeypatch, out='', args_box=box)
    with pytest.raises(ValueError, match='похожих нет'):
        mod.apk_xml(apk, 'res/drawable/ghost.xml')
    assert box == []


# ————— apk_pathdata: разбор xmltree —————

def _pathdata(tmp_path, monkeypatch, tree, entry='res/drawable/ic.xml'):
    """zip с нужной записью + фиксированный xmltree; apk_pathdata на этой паре."""
    apk = _make_apk(tmp_path, [entry])
    _fake_aapt2_run(monkeypatch, out=tree)
    return mod.apk_pathdata(apk, entry)


def test_apk_pathdata_keeps_only_elements_with_pathdata(tmp_path, monkeypatch):
    """`vector` без pathData выпадает, `path` остаётся с укороченными именами атрибутов."""
    tree = ('E: vector (line=2)\n'
            '  A: http://schemas.android.com/apk/res/android:width(0x01010140)=108dp\n'
            '  A: http://schemas.android.com/apk/res/android:viewportWidth(0x01010142)=108.000000\n'
            'E: path (line=6)\n'
            '  A: android:fillColor(0x010101a5)=#ffffffff\n'
            '  A: android:pathData(0x01010101)="M 54,62 L 54,54" (Raw: "M 54,62 L 54,54")\n')
    assert _pathdata(tmp_path, monkeypatch, tree) == [
        {'tag': 'path',
         'attrs': {'fillColor': '#ffffffff', 'pathData': 'M 54,62 L 54,54'}}]


def test_apk_pathdata_raw_copy_is_cut_from_value(tmp_path, monkeypatch):
    """Копия `(Raw: ...)` отсечена: короткое значение не разрывается пополам."""
    tree = ('E: path (line=3)\n'
            '  A: android:pathData(0x1)="M 0,0 Z" (Raw: "M 0,0 Z")\n')
    assert _pathdata(tmp_path, monkeypatch, tree)[0]['attrs']['pathData'] == 'M 0,0 Z'


def test_apk_pathdata_rejoins_multiline_value(tmp_path, monkeypatch):
    """Длинный pathData перенесён aapt2 на строки — значения склеены в одну."""
    tree = ('E: path (line=9)\n'
            '  A: android:pathData(0x1)="M 0,0 C 20,0\n'
            '    40,20 40,40 C 40,60 20,80\n'
            '    0,80" (Raw: "M 0,0 C 20,0 40,20 40,40 C 40,60 20,80 0,80")\n')
    assert _pathdata(tmp_path, monkeypatch, tree)[0]['attrs']['pathData'] == \
        'M 0,0 C 20,0 40,20 40,40 C 40,60 20,80 0,80'


def test_apk_pathdata_document_order_kept(tmp_path, monkeypatch):
    """Порядок — документный: первый path рисуется под остальными."""
    tree = ('E: path (line=2)\n'
            '  A: android:pathData(0x1)="FIRST"\n'
            'E: path (line=4)\n'
            '  A: android:pathData(0x1)="SECOND"\n')
    assert [p['attrs']['pathData'] for p in _pathdata(tmp_path, monkeypatch, tree)] == \
        ['FIRST', 'SECOND']


# ————— apk_extract: извлечение и webp→png —————

def test_apk_extract_writes_file_into_new_dir(tmp_path):
    """Запись выезжает в out_dir плоским именем; каталог создаётся, байты целые."""
    apk = _make_apk(tmp_path, ['res/mipmap-xxxhdpi/ic_launcher.webp'])
    out_dir = tmp_path / 'out' / 'deeper'
    got = mod.apk_extract(apk, 'res/mipmap-xxxhdpi/ic_launcher.webp', out_dir=str(out_dir))
    assert got == str(out_dir / 'ic_launcher.webp')
    assert open(got, 'rb').read() == b'payload-res/mipmap-xxxhdpi/ic_launcher.webp'


def test_apk_extract_missing_entry_raises(tmp_path):
    """Записи нет — RuntimeError с именем записи, ничего не создаётся."""
    apk = _make_apk(tmp_path, ['AndroidManifest.xml'])
    out_dir = tmp_path / 'out'
    with pytest.raises(RuntimeError, match='ghost.png'):
        mod.apk_extract(apk, 'res/drawable/ghost.png', out_dir=str(out_dir))


def test_apk_extract_webp_to_png_converts_that_source(tmp_path, monkeypatch):
    """png=True: webp сконвертирован именно с извлечённого файла, суффикс выхода — .png."""
    calls = []
    _fake_pil(monkeypatch, calls)
    apk = _make_apk(tmp_path, ['res/mipmap-xxxhdpi/ic_launcher.webp'])
    out_dir = tmp_path / 'out'
    got = mod.apk_extract(apk, 'res/mipmap-xxxhdpi/ic_launcher.webp',
                          out_dir=str(out_dir), png=True)
    assert got == str(out_dir / 'ic_launcher.png') and open(got, 'rb').read() == b'PNG'
    assert calls == [(str(out_dir / 'ic_launcher.webp'), got)]


def test_apk_extract_png_flag_ignores_non_webp(tmp_path, monkeypatch):
    """png=True не трогает xml: конвертера нет, файл выходит как есть."""
    calls = []
    _fake_pil(monkeypatch, calls)
    apk = _make_apk(tmp_path, ['res/drawable/ic.xml'])
    got = mod.apk_extract(apk, 'res/drawable/ic.xml', out_dir=str(tmp_path / 'out'), png=True)
    assert got.endswith('ic.xml') and calls == []


# ————— _aapt2: где взять бинарь —————

def test_apk_aapt2_prefers_path_hit(monkeypatch):
    """aapt2 в PATH — SDK не ищем вовсе."""
    monkeypatch.setattr(shutil, 'which', lambda exe: '/opt/bin/aapt2')
    assert mod._aapt2() == '/opt/bin/aapt2'


def test_apk_aapt2_picks_highest_build_tools_numerically(tmp_path, monkeypatch):
    """build-tools: 36.0.0 свежее 9.0.0, хотя по алфавиту «9» впереди."""
    for ver in ('9.0.0', '36.0.0', '34.0.0'):
        tools = tmp_path / 'sdk' / 'build-tools' / ver
        tools.mkdir(parents=True)
        (tools / 'aapt2').write_text('#!/bin/sh\n')
    monkeypatch.setattr(shutil, 'which', lambda exe: None)
    monkeypatch.setenv('ANDROID_HOME', str(tmp_path / 'sdk'))
    monkeypatch.setattr(os.path, 'expanduser', lambda p: str(tmp_path / 'no-home'))
    assert mod._aapt2() == str(tmp_path / 'sdk' / 'build-tools' / '36.0.0' / 'aapt2')


def test_apk_aapt2_missing_everywhere_raises_file_error(tmp_path, monkeypatch):
    """Ни PATH, ни SDK — FileNotFoundError с подсказкой, а не пустой путь."""
    monkeypatch.setattr(shutil, 'which', lambda exe: None)
    monkeypatch.setenv('ANDROID_HOME', '')
    monkeypatch.setattr(os.path, 'expanduser', lambda p: str(tmp_path / 'no-home'))
    with pytest.raises(FileNotFoundError, match='aapt2 не найден'):
        mod._aapt2()


# ————— _aapt2_run: запуск и ошибки —————

def test_apk_aapt2_run_returns_stdout_on_zero(monkeypatch):
    """Успех — stdout целиком, аргументы доехали до subprocess.run бинарем впереди."""
    box = []

    def fake_run(cmd, **kw):
        box.append(cmd)
        return SimpleNamespace(returncode=0, stdout='ok\n', stderr='')

    monkeypatch.setattr(mod, '_aapt2', lambda: '/fake/aapt2')
    monkeypatch.setattr(subprocess, 'run', fake_run)
    assert mod._aapt2_run(['dump', 'resources', 'a.apk']) == 'ok\n'
    assert box == [['/fake/aapt2', 'dump', 'resources', 'a.apk']]


def test_apk_aapt2_run_failure_names_command_and_stderr_tail(monkeypatch):
    """Ненулевой выход — RuntimeError с командой и ХВОСТОМ stderr (300 символов)."""
    long_err = 'E' * 299 + 'BADFILE'

    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=1, stdout='', stderr=long_err)

    monkeypatch.setattr(mod, '_aapt2', lambda: '/fake/aapt2')
    monkeypatch.setattr(subprocess, 'run', fake_run)
    with pytest.raises(RuntimeError) as err:
        mod._aapt2_run(['dump', 'resources', 'a.apk'])
    msg = str(err.value)
    assert msg.startswith('aapt2 dump resources a.apk: ')
    assert msg[len('aapt2 dump resources a.apk: '):] == long_err[-300:]


def test_apk_aapt2_run_failure_falls_back_to_stdout(monkeypatch):
    """stderr пуст — хвост берётся из stdout, а не заглушка."""
    def fake_run(cmd, **kw):
        return SimpleNamespace(returncode=2, stdout='boom: bad apk', stderr='')

    monkeypatch.setattr(mod, '_aapt2', lambda: '/fake/aapt2')
    monkeypatch.setattr(subprocess, 'run', fake_run)
    with pytest.raises(RuntimeError, match='boom: bad apk'):
        mod._aapt2_run(['dump', 'xmltree', '--file', 'x', 'a.apk'])
