"""Тесты `tool_find_steps`: нарезка шагов, мягкая проверка, голосование, связанность, выдача — офлайн.

Поиск и таблица связанности подставные: шаги режутся по правилам, а не по живому корпусу. На
настоящем репозитории только последний тест — дымовой: CLI режет запрос на шаги
и не падает.
"""
import re
import subprocess
import sys
from pathlib import Path

from tool_.tool_find_steps import tool_find_steps, tool_find_steps_split, tool_find_steps_text

REPO = Path(__file__).resolve().parents[1]


# ————— нарезка на шаги —————

def test_hard_separators_always_split():
    """Каждый жёсткий разделитель режет, регистр не важен, символы тоже."""
    for sep in ('потом', '→', '->', ';', 'then', 'and then', 'ПОТОМ'):
        steps = tool_find_steps_split(f'открыть файл {sep} отправить в чат', search=_search())
        assert steps == ['открыть файл', 'отправить в чат'], sep
    # «после этого», «после чего», «а после» — обороты, они режут и без запятой;
    # «после», «затем», «далее» отдельно — только на границе части, здесь после запятой.
    for sep in ('после этого', 'после чего', 'а после', 'а после этого'):
        steps = tool_find_steps_split(f'открыть файл {sep} отправить в чат', search=_search())
        assert steps == ['открыть файл', 'отправить в чат'], sep
    for sep in ('после', 'затем', 'далее'):
        steps = tool_find_steps_split(f'открыть файл, {sep} отправить в чат', search=_search())
        assert steps == ['открыть файл', 'отправить в чат'], sep
    steps = tool_find_steps_split('собрать логи; после проверить ошибки', search=_search())
    assert steps == ['собрать логи', 'проверить ошибки']


def test_mid_clause_posle_zatem_dalee_stay_inside_step():
    """«после», «затем», «далее» в середине части — слова шага, а не граница шагов."""
    for query in ('отправить отчёт после выкладки',        # логи — после чего? модификатор слова
                  'разобрать список далее по алфавиту',   # «далее» — наречие при глаголе
                  'собрать архив затемнённых фото',       # и подавно: это не слово «затем»
                  'открыть файл затем отправить в чат'):  # без запятой «затем» не граница
        steps = tool_find_steps_split(query, search=_search())
        assert steps == [query], query


def test_posle_inside_clause_is_not_a_step_separator():
    """Живой промах 05.12.2026: «логи после выкладки» — шаг целиком, «выкладки» — не шаг."""
    query = ('проверить логи сервиса после выкладки, потом сколько ошибок за ночь, '
             'потом написать комментарий в Jira')
    steps = tool_find_steps_split(query, search=_search())
    assert steps == ['проверить логи сервиса после выкладки',
                     'сколько ошибок за ночь',
                     'написать комментарий в Jira']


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


# ————— голосование и связанность —————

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


def test_variants_vote_seen_before_rank():
    """Кандидат, всплывший во всех формулировках, обгоняет первого из одной."""
    result = tool_find_steps(
        'одно | другое | третье',
        search=_search_by({'одно': [_rec('aa_lucky'), _rec('bb_steady')],
                           'другое': [_rec('cc_x'), _rec('bb_steady')],
                           'третье': [_rec('dd_y'), _rec('bb_steady')]}))
    step = result['steps'][0]
    assert step['variants'] == ['одно', 'другое', 'третье']
    assert step['found'][0]['name'] == 'bb_steady' and step['seen'] == 3


def test_variant_step_is_not_soft_split():
    """Запятая внутри формулировок — слова формулировки, а не граница шагов."""
    assert tool_find_steps_split('собрать картинку, найти видео | другое', search=_search()) == \
        ['собрать картинку, найти видео | другое']


def test_affinity_picks_candidate_from_linked_area():
    """Два близких кандидата шага: побеждает тот, чья область связана с соседним шагом."""
    result = tool_find_steps(
        'разбудить телефон, потом снять экран',
        search=_search_by({'разбудить телефон': [_rec('adb_wake', where='adb_/adb_input.py')],
                           'снять экран': [_rec('dsh_ask', where='dsh_/dsh_board.py'),
                                           _rec('adb_shot', where='adb_/adb_.py')]}),
        affinity=_table(adb___dsh_=0))
    second = result['steps'][1]
    assert second['found'][0]['name'] == 'adb_shot' and second['moved'] is True


def test_affinity_does_not_override_clear_winner():
    """Сильный отрыв по голосам связанность не переворачивает."""
    result = tool_find_steps(
        'первое | первое снова, потом второе',
        search=_search_by({'первое': [_rec('aa_one', where='aa_/aa.py')],
                           'первое снова': [_rec('aa_one', where='aa_/aa.py')],
                           'второе': [_rec('bb_win', where='bb_/bb.py'),
                                      _rec('aa_two', where='aa_/aa2.py')]}),
        affinity=_table(aa___bb_=0))
    # у второго шага одна формулировка: aa_two (ранг 2) получает +1.0 за свою область,
    # bb_win опережает на 0.5 голоса — связанность весом 0.1×10 перевешивает
    assert result['steps'][1]['found'][0]['name'] == 'aa_two'
    result = tool_find_steps(
        'первое, потом второе | второе иначе',
        search=_search_by({'первое': [_rec('aa_one', where='aa_/aa.py')],
                           'второе': [_rec('bb_win', where='bb_/bb.py'), _rec('aa_two', where='aa_/aa2.py')],
                           'второе иначе': [_rec('bb_win', where='bb_/bb.py')]}),
        affinity=_table(aa___bb_=0))
    assert result['steps'][1]['found'][0]['name'] == 'bb_win'   # 2 формулировки из 2 — не перевернуть


def test_choice_keeps_vote_order_within_one_area():
    """Связанность равна — цепочка не переставляет: всплывший во всех формулировках остаётся первым."""
    result = tool_find_steps(
        'разбудить | включить экран, потом снять',
        search=_search_by({'разбудить': [_rec('aa_info', where='aa_/aa_.py'),
                                         _rec('aa_wake', where='aa_/aa_input.py')],
                           'включить экран': [_rec('bb_x', where='bb_/bb.py'),
                                              _rec('bb_y', where='bb_/bb_y.py'),
                                              _rec('aa_wake', where='aa_/aa_input.py')],
                           'снять': [_rec('aa_shot', where='aa_/aa_shot.py')]}),
        affinity=_table(aa___bb_=0))
    first = result['steps'][0]
    assert first['found'][0]['name'] == 'aa_wake' and first['moved'] is False


def test_chain_does_not_take_same_record_for_two_steps():
    """Одна запись — один шаг: связанность своей области максимальна, и без правила
    запись соседнего шага из той же области вставала бы на два шага сразу, хотя у
    первого шага есть своя более сильная находка."""
    # pdf_report_build — своя №1 шага «в PDF» (голос 1.0) и кандидат шага «отчёт простым
    # языком» (голос 0.33); своя область с собой связана на 10, и без правила дедупликации
    # цепочка ставила бы pdf_report_build на оба шага, оттесняя text_humanize (голос 1.0).
    result = tool_find_steps(
        'отчёт простым языком, потом в PDF, потом отправить в WhatsApp',
        search=_search_by({
            'отчёт простым языком': [_rec('text_humanize', where='text_/text_humanize.py'),
                                     _rec('pdf_report_build', where='pdf_/pdf_report.py'),
                                     _rec('html_report', where='html_/html_report.py')],
            'в PDF': [_rec('pdf_report_build', where='pdf_/pdf_report.py'),
                      _rec('browser_api_page_pdf', where='browser_/browser_api_page.py')],
            'отправить в WhatsApp': [_rec('whatsapp_send', where='whatsapp_/whatsapp_send.py')],
        }),
        affinity=_table(),
    )
    picks = [s['found'][0]['name'] for s in result['steps']]
    assert len(set(picks)) == len(picks), picks            # ни одна запись не на двух шагах
    assert picks == ['text_humanize', 'pdf_report_build', 'whatsapp_send']


def test_text_lists_steps_votes_weak_and_move():
    """Текст: заголовок, находки шагов с «ещё:», голоса, слабое место, пустой шаг, сдвиг связанностью."""
    result = {'steps': [
        {'text': 'отчёт | текст понятным', 'variants': ['отчёт', 'текст понятным'], 'seen': 2,
         'found': [_rec('text_humanize'),
                   _rec('text_humanize', where='docs/text_humanize.md', kind='topic')],
         'weak': False, 'moved': False},
        {'text': 'в PDF', 'variants': ['в PDF'], 'seen': 1,
         'found': [_rec('pdf_report_build', coverage=0.2)], 'weak': True, 'moved': True},
        {'text': 'отправить в мусорку', 'variants': ['отправить в мусорку'], 'found': [], 'weak': True},
    ]}
    text = tool_find_steps_text(result)

    assert 'Цепочка из 3 шагов:' in text
    assert '→ text_humanize' in text and 'ещё: docs/text_humanize.md' in text
    assert 'в 2/2 формулировках' in text
    assert '↺ по связи с соседними шагами' in text
    assert '⚠ слабо — спросите иначе' in text
    assert '— не нашлось' in text

def test_text_one_step_grammar():
    """Один шаг по-русски — «из 1 шага», не «из 1 шагов»."""
    assert 'Цепочка из 1 шага:' in tool_find_steps_text(
        {'steps': [{'text': 'просто шаг', 'found': [], 'weak': True}]})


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


# ————— подставные —————


def _rec(name, where='', kind='func', coverage=0.9):
    """Запись вида записей `tool_find`: нужные поля, без остального опися."""
    return {'kind': kind, 'where': where or f'ns_/{name}.py', 'name': name,
            'summary': '', 'text': '', 'cli': False, 'subs': (),
            'coverage': coverage, 'weight': 7.0}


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


def _table(**pairs):
    """Подставная таблица связанности: `adb__image_=9` — пара областей и оценка."""
    return {'pairs': {frozenset(k.split('__')): v for k, v in pairs.items()}}
