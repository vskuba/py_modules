"""Тесты `text_humanize` — офлайн: модель подменена, бинарь gx10 не зовём."""
import pytest

from text_.text_humanize import text_humanize

SRC = ('# Итоги\n\nСтоит отметить, что 12 из 14 сценариев (PASS) прошли, см. https://a.io/x. '
       'Код `payCurrency` цел.\n\n- пункт один\n- пункт два\n')


def _ok(text, system):
    return text.replace('Стоит отметить, что ', '')


def test_placeholders_restored_and_url_period_kept():
    got = text_humanize(SRC, call=_ok)
    assert 'https://a.io/x. ' in got['text'] and '`payCurrency`' in got['text']
    assert 'Стоит отметить' not in got['text'] and got['retried'] == []


def test_changed_number_retried_then_fails():
    with pytest.raises(RuntimeError, match='числа'):
        text_humanize(SRC, call=lambda t, s: t.replace('12', '13'))


def test_lost_list_item_retried_once_then_ok():
    calls = []

    def flaky(text, system):
        calls.append(1)
        return text.replace('- пункт два', '') if len(calls) == 1 else text

    got = text_humanize(SRC, call=flaky)
    assert got['retried'] == [1] and '- пункт два' in got['text']


LONG = 'Стоит отметить, что система осуществляет мониторинг платежей и 12 сценариев проверки'
HTML = ('<html><body><nav><a href="#a">Оглавление</a></nav><h2>Заголовок</h2>'
        f'<p>{LONG} <b>важно</b> <code>payCurrency</code>.</p><ul><li>{LONG} (PASS)</li></ul></body></html>')


def _strip(text, system):
    return text.replace('Стоит отметить, что ', '')


def test_html_only_text_of_leaf_blocks_changes():
    got = text_humanize(HTML, call=_strip)
    assert got['fmt'] == 'html' and got['changed'] == 2 and got['kept'] == 0
    assert 'Стоит' not in got['text'] and '<nav><a href="#a">Оглавление</a></nav>' in got['text']
    assert '<b>важно</b> <code>payCurrency</code>' in got['text']


def test_html_broken_item_kept_as_is_not_fatal():
    got = text_humanize(HTML, call=lambda t, s: t.replace('</b>', '').replace('12', '13'))
    assert got['kept'] == 2 and got['text'] == HTML


def test_html_missing_marker_retried_alone():
    calls = []

    def flaky(text, system):
        calls.append(text)
        return '' if len(calls) == 1 else _strip(text, system)

    got = text_humanize(HTML, call=flaky)
    assert got['changed'] == 2 and len(got['retried']) == 2


SRC_LONG = ('Продавать нужно юридическим фирмам за большие деньги — через их лицензию и их '
            'ответственность, а не частным лицам.')


def test_dropped_clause_flagged_and_retry_gets_feedback():
    systems = []

    def model(text, system):
        systems.append(system)
        if len(systems) == 1:   # первая попытка выбрасывает оборот
            return text.replace('@@0@@ ' + SRC_LONG, '@@0@@ Продавать нужно юридическим фирмам, а не частным лицам.')
        return text

    html = f'<html><body><p>{SRC_LONG}</p></body></html>'
    got = text_humanize(html, call=model)
    assert len(systems) == 2 and 'rejected' in systems[1] and 'лицензию' in systems[1]
    assert got['kept'] == 0 and 'лицензию' in got['text']


def test_still_dropped_after_retry_keeps_original():
    html = f'<html><body><p>{SRC_LONG}</p></body></html>'
    cut = lambda t, s: '@@0@@ Продавать нужно юридическим фирмам, а не частным лицам.'
    got = text_humanize(html, call=cut)
    assert got['kept'] == 1 and got['text'] == html


def test_filler_removal_and_kept_clause_are_not_a_loss():
    from text_.text_humanize import _lost_meaning
    assert _lost_meaning('Стоит отметить, что агенты продолжают жить, продлевают оплату дальше.',
                         'Агенты продолжают жить и продлевают оплату дальше.') == []


def test_workers_same_result_as_sequential_and_order_kept():
    import threading
    html = '<html><body>' + ''.join(f'<p>{LONG} номер {n}</p>' for n in range(20)) + '</body></html>'
    seen = set()

    def model(text, system):
        seen.add(threading.get_ident())
        return _strip(text, system)

    from text_ import text_humanize as m
    old = m.TEXT_HUMANIZE_BATCH
    m.TEXT_HUMANIZE_BATCH = 200          # много маленьких пачек, чтобы потокам было что делать
    try:
        one = text_humanize(html, call=model, workers=1)
        many = text_humanize(html, call=model, workers=4)
    finally:
        m.TEXT_HUMANIZE_BATCH = old
    assert one['text'] == many['text'] and many['changed'] == 20 and len(seen) > 1
