"""Тесты слайдового дека `web_deck`: вердикты геометрии и навигации — офлайн.

Chrome не поднимается: `web_probe` подменён scripted-ответами (JS замера
читается — из него берётся номер слайда `k`), `web_shot_capture` пишет
куклу-PNG. На настоящем браузере остаются только кадры, здесь — решения:
влезает / фантом / сбой навигации / ошибка слайда.
"""
import os
import re

from web_ import web_deck


def _probe(states, n=2, extra=None):
    """Зонд-подделка: по номеру слайда из JS замера отдаёт scripted-состояние."""
    def fake(deck, js, **kw):
        k = int(re.search(r'k: (\d+)', js).group(1))
        st = states(k) if callable(states) else states[k]
        if isinstance(st, Exception):
            raise st
        return {'k': k, 'n': n, 'vis': st.get('vis', k), 'cb': st.get('cb', 500),
                'sh': st.get('sh', 720), 'sw': st.get('sw', 1280),
                'ih': st.get('ih', 720), 'iw': 1280}
    return fake


def _capture(store):
    """Снимальщик-подделка: пишет куклу-PNG по указанному пути."""
    def fake(src, out, **kw):
        store.append(out)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, 'wb') as fh:
            fh.write(b'PNG' + out.encode())
    return fake


def _deck(tmp_path):
    d = tmp_path / 'deck.html'
    d.write_text('<html><body></body></html>', encoding='utf-8')
    return str(d)


# ————— отказные пути —————

def test_missing_deck_file_is_named_not_raised(tmp_path):
    """Нет файла — вердикт словами и ok=False, без исключения."""
    res = web_deck.web_deck_check(str(tmp_path / 'nope.html'))
    assert res['ok'] is False and res['slides'] == 0
    assert res['error'] == 'файл дека не найден'


def test_deck_without_sections_refused(tmp_path, monkeypatch):
    """Ни одного <section> — это не дек: отказ, зонд за n дёрган ровно раз."""
    monkeypatch.setattr(web_deck, 'web_probe', _probe({0: {}}, n=0))
    res = web_deck.web_deck_check(_deck(tmp_path), shots=False)
    assert res['ok'] is False and 'section' in res['error']


# ————— вердикты по слайдам —————

def test_all_slides_fit_and_switch_ok_is_true(tmp_path, monkeypatch):
    """Все слайды влезли и переключились — ok=True, кадры по слайду на место."""
    shots = []
    monkeypatch.setattr(web_deck, 'web_probe', _probe(lambda k: {'vis': k}))
    monkeypatch.setattr(web_deck, 'web_shot_capture', _capture(shots))
    out = str(tmp_path / 'shots')
    os.makedirs(out)

    res = web_deck.web_deck_check(_deck(tmp_path), out_dir=out)

    assert res['ok'] is True and res['slides'] == 2
    assert [r['fits'] for r in res['rows']] == [True, True]
    assert [r['visible'] for r in res['rows']] == [0, 1]
    assert [os.path.basename(r['shot']) for r in res['rows']] == \
        ['slide-01.png', 'slide-02.png']
    assert all(os.path.isfile(p) for p in shots)


def test_content_below_viewport_marked_not_fitting(tmp_path, monkeypatch):
    """Нижняя кромка за вьюпортом — fits=False, ok=False; фантомом не пахнет."""
    monkeypatch.setattr(web_deck, 'web_probe',
                        _probe({0: {'cb': 900}, 1: {'vis': 1}}))
    res = web_deck.web_deck_check(_deck(tmp_path), shots=False)
    assert res['ok'] is False
    assert res['rows'][0]['fits'] is False and res['rows'][0]['phantom'] is False


def test_phantom_box_overflow_honest_but_not_fatal(tmp_path, monkeypatch):
    """Бок раздут на 500px, рисунка там нет — строка `phantom`, вердикт не портит."""
    monkeypatch.setattr(web_deck, 'web_probe',
                        _probe(lambda k: {'sh': 1220, 'cb': 500}))
    res = web_deck.web_deck_check(_deck(tmp_path), shots=False)
    assert res['ok'] is True  # контент влез, навигация ходит — дек принят
    assert all(r['phantom'] for r in res['rows'])
    assert res['rows'][0]['overflow']['down'] == 500


def test_right_overflow_breaks_fits(tmp_path, monkeypatch):
    """Вылезание вбок (sw>iw на 120px) — тот же отказ, счётчик right честный."""
    monkeypatch.setattr(web_deck, 'web_probe',
                        _probe(lambda k: {'sw': 1400}))
    res = web_deck.web_deck_check(_deck(tmp_path), shots=False)
    assert res['ok'] is False
    assert res['rows'][0]['fits'] is False
    assert res['rows'][0]['overflow']['right'] == 120


def test_navigation_stuck_on_first_slide_reported(tmp_path, monkeypatch):
    """«Дальше» не ходит: на k=1 vis остался 0 — ok=False, видно по строке."""
    monkeypatch.setattr(web_deck, 'web_probe', _probe({0: {}, 1: {'vis': 0}}))
    res = web_deck.web_deck_check(_deck(tmp_path), shots=False)
    assert res['ok'] is False
    assert res['rows'][1]['visible'] == 0 != res['rows'][1]['k']


def test_slide_probe_error_collected_and_shot_skipped(tmp_path, monkeypatch):
    """Зонд слайда упал — ошибка в строку, кадр не снимается, ok=False."""
    shots = []
    monkeypatch.setattr(web_deck, 'web_probe',
                        _probe({0: {}, 1: RuntimeError('зонд упал')}))
    monkeypatch.setattr(web_deck, 'web_shot_capture', _capture(shots))
    res = web_deck.web_deck_check(_deck(tmp_path), out_dir=str(tmp_path / 's'))
    assert res['ok'] is False
    assert 'зонд упал' in res['rows'][1]['error']
    assert shots == [res['rows'][0]['shot']]  # второй кадр не дёргался


def test_shot_failure_lands_in_row_error(tmp_path, monkeypatch):
    """Браузер сдох на кадре — это error строки, а не исключение наружу."""
    def boom(src, out, **kw):
        raise FileNotFoundError('нет браузера')
    monkeypatch.setattr(web_deck, 'web_probe', _probe(lambda k: {'vis': k}))
    monkeypatch.setattr(web_deck, 'web_shot_capture', boom)
    res = web_deck.web_deck_check(_deck(tmp_path), out_dir=str(tmp_path))
    assert res['ok'] is False
    assert all('нет браузера' in r['error'] for r in res['rows'])


# ————— JS-генераторы —————

def test_go_prefers_show_then_clicks_sync_flag(tmp_path):
    """Навигация: show(k) где есть, иначе k кликов; sync — без await-хвоста."""
    js = web_deck._deck_go(2)
    assert 'show(2)' in js and 'i<2' in js and 'await' in js
    assert 'await' not in web_deck._deck_go(2, sync=True)


def test_measure_returns_all_geometry_keys():
    """Зонд замера обязан вернуть все поля, из которых `web_deck_check` строит строку."""
    js = web_deck._deck_measure(1)
    for key in ('vis', 'cb', 'sh', 'sw', 'ih', 'iw', 'n: S.length'):
        assert key in js
