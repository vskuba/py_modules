"""Тесты `tool_find_steps`: нарезка шагов, мягкая проверка, рецепты, выдача — офлайн.

Поиск и опись подставные: шаги режутся по правилам, а не по живому корпусу. На
настоящем репозитории только последний тест — дымовой: CLI режет запрос на шаги
и не падает.
"""
import re
import subprocess
import sys
from pathlib import Path

from tool_.tool_find_steps import tool_find_steps, tool_find_steps_split, tool_find_steps_text

REPO = Path(__file__).resolve().parents[1]


def _rec(name, where='', kind='func', text='', coverage=0.9, weight=7.0):
    """Запись вида записей `tool_find`: нужные поля, без остального опися."""
    return {'kind': kind, 'where': where or f'ns_/{name}.py', 'name': name,
            'summary': '', 'text': text, 'cli': False, 'subs': (),
            'coverage': coverage, 'weight': weight}


def _search(strong=True):
    """Поддельный поиск: на любой запрос одна запись с покрытием сильным или слабым."""
    def search(query, limit=12, **_):
        return [_rec('ns_hit', coverage=0.9 if strong else 0.2)][:limit]
    return search


def _search_by(mapping):
    """Поддельный поиск по таблице «текст шага → находки»; прочее — пусто."""
    def search(query, limit=12, **_):
        return mapping.get(query, [])[:limit]
    return search


def _chain(declared, name='ns_recipe'):
    """Запись описи, объявившая рецепт строкой «Цепочка: …» в докстринге."""
    return _rec(name, where='ns_/ns_recipe.py',
                text=f'Делает всё сразу.\n\n    Цепочка: {declared}\n    ')


# ————— нарезка на шаги —————

def test_hard_separators_always_split():
    """Каждый жёсткий разделитель режет, регистр не важен, символы тоже."""
    for sep in ('потом', 'затем', 'после этого', 'после', 'далее', '→', '->', ';',
                'then', 'and then', 'ПОТОМ'):
        steps = tool_find_steps_split(f'открыть файл {sep} отправить в чат', search=_search())
        assert steps == ['открыть файл', 'отправить в чат'], sep


def test_without_separators_query_stays_whole():
    """Один кусок — список с исходным запросом, ничего не прирезано."""
    assert tool_find_steps_split('снять экран телефона', search=_search()) == \
        ['снять экран телефона']


def test_pictures_and_video_stay_one_step():
    """«картинки и видео» — один шаг: по одному слову в части, союз не режет."""
    assert tool_find_steps_split('картинки и видео', search=_search()) == ['картинки и видео']


def test_soft_separator_not_cut_when_pieces_weak():
    """Запятая и союз режут лишь когда обе части ищутся уверенно; слабые — склейка."""
    steps = tool_find_steps_split('собрать картинку и найти видео', search=_search(strong=False))
    assert steps == ['собрать картинку и найти видео']


def test_soft_separator_cuts_when_pieces_strong():
    """Две полноценные задачи, уверенно ищущиеся каждая, — два шага."""
    steps = tool_find_steps_split('собрать картинку и найти видео', search=_search())
    assert steps == ['собрать картинку', 'найти видео']


def test_comma_cuts_when_pieces_strong():
    """Запятая — тот же мягкий разделитель: уверенные части расходятся по шагам."""
    steps = tool_find_steps_split('сделать отчёт, отправить в чат', search=_search())
    assert steps == ['сделать отчёт', 'отправить в чат']


def test_leftover_punctuation_is_stripped():
    """Хвосты запятых и точек с запятой с краёв шагов снимаются, пустых шагов нет."""
    steps = tool_find_steps_split('сделать отчёт, потом отправить в чат;', search=_search())
    assert steps == ['сделать отчёт', 'отправить в чат']


# ————— рецепты —————

def test_recipe_covers_steps_in_order():
    """Цепочка a→b→c, найденная на шагах 1–3 тем же порядком, покрывает все три."""
    result = tool_find_steps(
        'шаг один, потом шаг два, потом шаг три',
        search=_search_by({'шаг один': [_rec('aa_one')],
                           'шаг два': [_rec('bb_two')],
                           'шаг три': [_rec('cc_three')]}),
        catalog=[_chain('aa_one → bb_two → cc_three')])

    assert [s['text'] for s in result['steps']] == ['шаг один', 'шаг два', 'шаг три']
    assert result['recipes'][0]['covers'] == [0, 1, 2]


def test_recipe_wrong_order_is_not_a_recipe():
    """Те же имена, но найденные в обратном порядке шагов, — порядок цепочки нарушен."""
    result = tool_find_steps(
        'шаг один, потом шаг два, потом шаг три',
        search=_search_by({'шаг один': [_rec('cc_three')],
                           'шаг два': [_rec('bb_two')],
                           'шаг три': [_rec('aa_one')]}),
        catalog=[_chain('aa_one → bb_two → cc_three')])
    assert result['recipes'] == []


def test_recipe_needs_at_least_two_names():
    """Одно имя цепочки среди находок — ещё не цепочка: рецепта нет."""
    result = tool_find_steps(
        'шаг один, потом шаг два',
        search=_search_by({'шаг один': [_rec('aa_one')], 'шаг два': [_rec('ns_other')]}),
        catalog=[_chain('aa_one → bb_two')])
    assert result['recipes'] == []


def test_recipe_matches_chain_with_hole_and_arrow_form():
    """Среднее имя не нашлось — крайние в порядке шагов всё равно recipe; `->` тоже стрелка."""
    result = tool_find_steps(
        'шаг один, потом шаг два, потом шаг три',
        search=_search_by({'шаг один': [_rec('aa_one')],
                           'шаг два': [_rec('ns_other')],
                           'шаг три': [_rec('cc_three')]}),
        catalog=[_chain('aa_one -> bb_two → cc_three')])
    assert result['recipes'][0]['covers'] == [0, 2]


def test_weak_flag_and_empty_step():
    """Слабое покрытие шага — `weak`, пустой шаг — тоже `weak` и без находок."""
    result = tool_find_steps('шаг один, потом шаг два',
                             search=_search_by({'шаг один': [_rec('aa_one', coverage=0.2)],
                                                'шаг два': []}))
    assert result['steps'][0]['weak'] is True
    assert result['steps'][1]['weak'] is True
    assert result['steps'][1]['found'] == []


def test_per_step_trims_found():
    """Больше `per_step` находок на шаг не вылезает."""
    result = tool_find_steps('шаг один', per_step=1,
                             search=_search_by({'шаг один': [_rec('aa_one'), _rec('bb_two')]}))
    assert len(result['steps'][0]['found']) == 1


# ————— выдача —————

def test_text_lists_steps_weak_and_recipe():
    """Текст: заголовок, находки шагов с «ещё:», слабое место, пустой шаг, рецепт."""
    result = {
        'steps': [
            {'text': 'отчёт сделать человеческим языком',
             'found': [_rec('text_humanize'),
                       _rec('text_humanize', where='docs/text_humanize.md', kind='topic')],
             'weak': False},
            {'text': 'в PDF', 'found': [_rec('pdf_report_build', coverage=0.2)], 'weak': True},
            {'text': 'отправить в мусорку', 'found': [], 'weak': True},
        ],
        'recipes': [{'record': _rec('ns_recipe', where='ns_/ns_recipe.py'),
                     'chain': ['text_humanize', 'pdf_report_build'], 'covers': [0, 1]}],
    }
    text = tool_find_steps_text(result)

    assert 'Цепочка из 3 шагов:' in text
    assert '→ text_humanize' in text and 'ещё: docs/text_humanize.md' in text
    assert '⚠ слабо — спросите иначе' in text
    assert '— не нашлось' in text
    assert '✅ Готовый рецепт покрывает шаги 1–2 одной командой:' in text
    assert 'ns_recipe — ns_/ns_recipe.py' in text


def test_text_one_step_grammar():
    """Один шаг по-русски — «из 1 шага», не «из 1 шагов»."""
    assert 'Цепочка из 1 шага:' in tool_find_steps_text(
        {'steps': [{'text': 'просто шаг', 'found': [], 'weak': True}], 'recipes': []})


# ————— живой репозиторий —————

def test_cli_live_repo_gives_chain_of_steps():
    """Дым: CLI на живом слое режет запрос «…, потом …, потом …» на шаги и не падает."""
    proc = subprocess.run(
        [sys.executable, '-m', 'tool_.tool_find_steps',
         'сделать отчёт человеческим языком, потом в PDF, потом отправить в WhatsApp'],
        cwd=REPO, env={'PYTHONPATH': str(REPO)}, capture_output=True, text=True, timeout=180)

    assert proc.returncode == 0, proc.stderr
    assert 'Цепочка из' in proc.stdout
    assert len(re.findall(r'^  \d+\. ', proc.stdout, re.MULTILINE)) >= 2
