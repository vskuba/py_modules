"""Тесты `text_humanize_diff` — офлайн, на двух крошечных страницах."""
import pytest

from text_.text_humanize_diff import text_humanize_diff_html

A = '<html><body><h2><span>1</span>Итоги</h2><p>Стоит отметить, что <b>всё</b> хорошо.</p><p>Без правок.</p></body></html>'
B = A.replace('Стоит отметить, что ', '')


def test_only_changed_blocks_with_word_marks():
    got = text_humanize_diff_html(A, B)
    assert got['changed'] == 1 and got['total'] == 3
    assert '<del>Стоит отметить, что ' in got['html'] and 'Без правок' not in got['html']
    assert '1 Итоги' in got['html'] and ' .' not in got['html'].split('<main>')[1]


def test_markup_mismatch_refused():
    with pytest.raises(ValueError, match='разошлась'):
        text_humanize_diff_html(A, B.replace('<p>Без правок.</p>', ''))
