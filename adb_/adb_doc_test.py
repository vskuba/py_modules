"""Тесты `adb_doc`: диалог сохранения DocumentsUI — фокус, кнопка, ожидание файла (без устройства).

Время подменено часами, которые идут по `sleep`, а не по стенке: циклы ожидания
отрабатывают за десятки итераций мгновенно. Каталог на устройстве — вывод `stat`,
его подменяют снимки, поэтому проверяется настоящее решение «появился ли файл и
дописался ли», а не факт вызова мока.
"""
import pytest

import adb_.adb_doc as doc_mod
from adb_.adb_doc import adb_doc_save


# ————— снимок каталога —————

def test_adb_doc_stat_snapshot_reads_name_size_and_mtime(monkeypatch):
    """Штамп файла — `(размер, mtime)` из `stat`; имя берётся из пути, путь отбрасывается."""
    _fake_run(monkeypatch, '/sdcard/Download/eVOD_1.pdf|1700000000|1234')
    assert doc_mod._stat_snapshot('/sdcard/Download', '') == {'eVOD_1.pdf': (1234, 1700000000)}


def test_adb_doc_stat_snapshot_skips_glob_noise(monkeypatch):
    """Шум нераскрытого glob — пустой снимок, а не несуществующий файл с именем из ошибки."""
    _fake_run(monkeypatch, "stat: '/sdcard/Download/*': No such file or directory")
    assert doc_mod._stat_snapshot('/sdcard/Download', '') == {}


def test_adb_doc_stat_snapshot_treats_dead_catalog_as_empty(monkeypatch):
    """Каталог недоступен — пустой снимок: отсутствие каталога узнаёт цикл, а не этот разбор."""
    def boom(*args, **kwargs):
        raise RuntimeError('adb shell stat')
    monkeypatch.setattr(doc_mod, 'adb_run', boom)
    assert doc_mod._stat_snapshot('/sdcard/Download', '') == {}


def test_adb_doc_file_diff_names_new_or_updated_file():
    """Свежий или обновлённый файл назван; неизменённый каталог — пустая строка."""
    before = {'a.pdf': (10, 100), 'b.pdf': (20, 200)}
    assert doc_mod._file_diff(before, {**before, 'c.pdf': (5, 300)}) == 'c.pdf'
    assert doc_mod._file_diff(before, {**before, 'a.pdf': (11, 100)}) == 'a.pdf'
    assert doc_mod._file_diff(before, {**before, 'b.pdf': (20, 201)}) == 'b.pdf'
    assert doc_mod._file_diff(before, dict(before)) == ''


# ————— кнопка —————

@pytest.mark.parametrize('text', ['Зберегти', 'Save', 'ЗБЕРЕГТИ', 'Сохранить (Зберегти)'])
def test_adb_doc_pick_button_matches_label_any_locale(text):
    """Кнопка ищется по подстроке без регистра: UA-локаль и EN равноправны."""
    assert doc_mod._pick_button([_node(text, tap=(1, 2))], doc_mod._ADB_DOC_SAVE_TEXTS) == \
        {'text': text, 'clickable': True, 'tap': (1, 2)}


def test_adb_doc_pick_button_skips_non_clickable_and_other_text():
    """Некликабельная надпись «Save» — заголовок, а не кнопка: тап в неё отменяет диалог."""
    nodes = [_node('Save to PDF', clickable=False), _node('Скасувати')]
    assert doc_mod._pick_button(nodes, doc_mod._ADB_DOC_SAVE_TEXTS) == {}


# ————— путь сохранения —————

@pytest.mark.parametrize('save_dir, expected', [
    ('Download', '/sdcard/Download'),        # без `/` — под `/sdcard/`
    ('/sdcard/Documents', '/sdcard/Documents'),  # абсолютный — как есть
])
def test_adb_doc_save_dir_normalized_once(save_dir, expected, monkeypatch):
    """Каталог нормализуется один раз: `stat` и путь на выходе называют одно и то же место."""
    _clock(monkeypatch)
    seen = _fake_catalog(monkeypatch, [{}, {'eVOD_1.pdf': (100, 5)}])
    _fake_focus(monkeypatch, 'com.google.android.documentsui')
    _fake_nodes(monkeypatch, [_node('Зберегти', tap=(880, 2100))])
    taps = _fake_tap(monkeypatch)
    assert adb_doc_save(save_dir=save_dir, timeout=4) == f'{expected}/eVOD_1.pdf'
    assert set(seen) == {expected}


# ————— весь цикл —————

def test_adb_doc_save_waits_for_the_file_to_finish_writing(monkeypatch):
    """Файл отдаётся, только когда штамп совпал два опроса и размер ненулевой.

    Запись через MediaStore начинается с дырки нулевого размера: отданная сразу,
    она приезжает оборванным PDF — этот случай и ловит тест.
    """
    _clock(monkeypatch)
    old = {'report.pdf': (10, 100)}
    _fake_catalog(monkeypatch, [old, old,
                                {**old, 'eVOD_1.pdf': (0, 200)},
                                {**old, 'eVOD_1.pdf': (0, 200)},
                                {**old, 'eVOD_1.pdf': (5000, 200)},
                                {**old, 'eVOD_1.pdf': (5000, 200)}])
    _fake_focus(monkeypatch, 'com.google.android.documentsui')
    _fake_nodes(monkeypatch, [_node('Зберегти', tap=(880, 2100))])
    taps = _fake_tap(monkeypatch)
    assert adb_doc_save(timeout=30) == '/sdcard/Download/eVOD_1.pdf'
    assert taps == [(880, 2100)]


def test_adb_doc_save_confirms_overwrite_dialog(monkeypatch):
    """Коллизия имени: «Замінити» подтверждается в том же цикле, файл приезжает после."""
    _clock(monkeypatch)
    _fake_catalog(monkeypatch, [{}, {}, {'eVOD_1.pdf': (0, 5)}, {'eVOD_1.pdf': (70, 5)},
                                {'eVOD_1.pdf': (70, 5)}])
    _fake_focus(monkeypatch, 'com.google.android.documentsui')
    _fake_nodes(monkeypatch, [_node('Зберегти', tap=(880, 2100)),
                              _node('Замінити', tap=(540, 1200))])
    taps = _fake_tap(monkeypatch)
    assert adb_doc_save(timeout=30) == '/sdcard/Download/eVOD_1.pdf'
    assert taps == [(880, 2100), (540, 1200)]


def test_adb_doc_save_names_package_that_kept_the_focus(monkeypatch):
    """Диалог не открылся — назван пакет, который держит экран, а не молчаливый таймаут."""
    _clock(monkeypatch)
    _fake_catalog(monkeypatch, [{}])
    _fake_focus(monkeypatch, 'ua.gov.diia.app')
    _fake_nodes(monkeypatch, [])
    _fake_tap(monkeypatch)
    with pytest.raises(RuntimeError) as err:
        adb_doc_save(timeout=2)
    assert 'не перехватил фокус' in str(err.value) and 'ua.gov.diia.app' in str(err.value)


def test_adb_doc_save_without_button_lists_clickable_labels(monkeypatch):
    """Кнопки нет — диагностика перечисляет то, что кликабельно, этим и сверяют экран."""
    _clock(monkeypatch)
    _fake_catalog(monkeypatch, [{}])
    _fake_focus(monkeypatch, 'com.google.android.documentsui')
    _fake_nodes(monkeypatch, [_node('OK'), _node('Внутренняя память', clickable=False)])
    _fake_tap(monkeypatch)
    with pytest.raises(RuntimeError) as err:
        adb_doc_save(timeout=2)
    assert '«Зберегти» не дождались' in str(err.value) and 'OK' in str(err.value)
    assert 'Внутренняя' not in str(err.value)


def test_adb_doc_save_reports_file_that_never_came(monkeypatch):
    """Диалог отработал, файла нет — это `TimeoutError` с каталогом, а не пустой путь."""
    _clock(monkeypatch)
    _fake_catalog(monkeypatch, [{'report.pdf': (10, 100)}])
    _fake_focus(monkeypatch, 'com.google.android.documentsui')
    _fake_nodes(monkeypatch, [_node('Зберегти', tap=(880, 2100))])
    _fake_tap(monkeypatch)
    with pytest.raises(TimeoutError, match='/sdcard/Download'):
        adb_doc_save(timeout=2)


def test_adb_doc_save_returns_early_file_of_stable_size(monkeypatch):
    """Файл, уже дописанный к первому опросу, не ждёт лишних пауз: штамп совпал — ответ есть."""
    _clock(monkeypatch)
    _fake_catalog(monkeypatch, [{}, {'eVOD_9.pdf': (400, 5)}])
    _fake_focus(monkeypatch, 'com.google.android.documentsui')
    _fake_nodes(monkeypatch, [_node('Save', tap=(10, 20))])
    _fake_tap(monkeypatch)
    assert adb_doc_save(timeout=30) == '/sdcard/Download/eVOD_9.pdf'


# ————— подставные —————


class _Clock:
    """Часы теста: `sleep` передвигает стрелку, `monotonic` её показывает."""

    def __init__(self, start: float = 1_000.0):
        self.now = start

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _clock(monkeypatch):
    monkeypatch.setattr(doc_mod, 'time', _Clock())


def _node(text: str, tap=(0, 0), clickable: bool = True) -> dict:
    return {'text': text, 'clickable': clickable, 'tap': tap}


def _fake_run(monkeypatch, out: str):
    monkeypatch.setattr(doc_mod, 'adb_run', lambda *args, **kwargs: out)


def _fake_catalog(monkeypatch, snapshots: list) -> list:
    """Каталог на устройстве: `{имя: (размер, mtime)}` по снимку на опрос `stat`.

    Последний снимок повторяется — так цикл доживает до своего дедлайна, если файл
    так и не появился. Возвращается список каталогов, которые реально опрашивались.
    """
    asked = []

    def run(*args, **kwargs):
        command = args[-1]
        path = next(token for token in command.split() if token.endswith('/*'))[:-2]
        asked.append(path)
        state = snapshots[min(len(asked) - 1, len(snapshots) - 1)]
        if not state:
            return f"stat: '{path}/*': No such file or directory"
        return '\n'.join(f'{path}/{name}|{stamp[1]}|{stamp[0]}' for name, stamp in state.items())

    monkeypatch.setattr(doc_mod, 'adb_run', run)
    return asked


def _fake_focus(monkeypatch, package: str):
    monkeypatch.setattr(doc_mod, 'adb_app_current', lambda serial='': {'package': package})


def _fake_nodes(monkeypatch, nodes: list):
    monkeypatch.setattr(doc_mod, 'adb_ui_nodes', lambda serial='': list(nodes))


def _fake_tap(monkeypatch) -> list:
    taps: list = []
    monkeypatch.setattr(doc_mod, 'adb_input_tap',
                        lambda x, y, serial='': taps.append((x, y)))
    return taps
