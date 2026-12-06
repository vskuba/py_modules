"""Тесты `code_map_describe`: склейка ответа модели, кеш и исходник — без живой gx10.

Модель всегда подставная (`call=`): проверяется, что из ответа остаётся только привязанное
к строкам, что кеш экономит вызовы, а сбой сети не отравляет кеш. Ни сети, ни файла в
домашнем кеше — кеш всегда в `tmp_path`.
"""
import json

from code_.map.code_map_describe import (code_map_describe, code_map_describe_check,
                                         code_map_describe_group, code_map_describe_source)


def _answer(*, lines=(2, 3), do='берёт данные', kind='read', summary='делает дело'):
    return json.dumps({'summary': summary, 'input': 'данные', 'output': 'ответ',
                       'steps': [{'do': do, 'kind': kind, 'if': 'есть вход', 'lines': list(lines)}]},
                      ensure_ascii=False)


def _func(tmp_path, *, name='pay', line=1, end=5, exists=True):
    file = tmp_path / 'p.py' if exists else tmp_path / f'gone-{name}.py'
    if exists:
        file.write_text('a\nb\nc\nd\ne\n', encoding='utf-8')
    return {'id': name, 'name': name, 'cls': '', 'file': str(file), 'line': line, 'end': end}


# ————— исходник —————

def test_source_numbers_lines_and_clamps_end(tmp_path):
    out = code_map_describe_source(_func(tmp_path, line=2, end=99))
    assert '2: b' in out and '5: e' in out and '6:' not in out      # end за концом файла — по факту строк
    assert code_map_describe_source(_func(tmp_path, exists=False)) == ''


# ————— разбор ответа —————

def test_check_needs_summary_and_a_surviving_step():
    assert code_map_describe_check('[1, 2]', 1, 5) == {}            # JSON есть, словаря нет
    assert code_map_describe_check('{"summary": "есть суть"}', 1, 5) == {}          # шагов нет
    assert code_map_describe_check('{"summary": "есть суть", "steps": []}', 1, 5) == {}
    assert code_map_describe_check('{"summary": "  ", "steps": [{"do": "шаг", "kind": "read", "lines": [2]}]}',
                                   1, 5) == {}                      # пустая суть — описания нет


def test_check_keeps_only_lines_inside_the_function_and_ints():
    raw = ('{"summary": "суть", "steps": [{"do": "шаг", "kind": "read", "lines": ["9", 10, "11", 12.5, 99]}]}')
    plain = code_map_describe_check(raw, 10, 14)
    assert plain['steps'][0]['lines'] == [10, 11]                   # цифры строк, в границах функции


def test_check_cleans_words_and_caps_step_count():
    steps = [{'do': f'  шаг {i}.  ', 'kind': 'call', 'lines': [2]} for i in range(9)]
    long = 'д' * 250
    plain = code_map_describe_check(json.dumps({'summary': long, 'steps': steps}), 1, 5)
    assert len(plain['steps']) == 7 and plain['summary'] == long[:200]
    [first] = code_map_describe_check(json.dumps({'summary': 'с', 'steps': steps[:1]}), 1, 5)['steps']
    assert first['do'] == 'шаг 0'                                   # мусор по краям слов срезан


# ————— обвязка с кешем —————

def test_answer_is_asked_once_and_reused_from_cache(tmp_path):
    calls = []

    def fake(material, system):
        calls.append(material)
        return _answer()

    funcs = [_func(tmp_path)]
    cache = tmp_path / 'cache.json'
    out = code_map_describe(funcs, call=fake, cache_path=cache)
    assert out['pay']['steps'][0]['do'] == 'берёт данные'
    assert code_map_describe(funcs, call=fake, cache_path=cache) == out   # второй раз — из кеша
    assert len(calls) == 1


def test_model_failure_is_not_cached_and_is_retried(tmp_path):
    calls = []

    def fake(material, system):
        calls.append(material)
        raise RuntimeError('сеть легла')

    funcs = [_func(tmp_path)]
    cache = tmp_path / 'cache.json'
    assert code_map_describe(funcs, call=fake, cache_path=cache) == {}    # описания нет
    assert code_map_describe(funcs, call=fake, cache_path=cache) == {}
    assert len(calls) == 2                                                # сбой — не повод молчать вечно


def test_junk_answer_is_cached_and_not_reasked(tmp_path):
    calls = []

    def fake(material, system):
        calls.append(material)
        return 'модель смолла словами, не json'

    funcs = [_func(tmp_path)]
    cache = tmp_path / 'cache.json'
    assert code_map_describe(funcs, call=fake, cache_path=cache) == {}
    assert code_map_describe(funcs, call=fake, cache_path=cache) == {}
    assert len(calls) == 1                                                # мусор кеш узнаёт и бережёт


def test_func_without_source_never_reaches_the_model(tmp_path):
    calls = []
    out = code_map_describe([_func(tmp_path, exists=False)], call=lambda *a: calls.append(1) or _answer(),
                            cache_path=tmp_path / 'cache.json')
    assert out == {} and calls == []


def test_folder_context_goes_before_the_code(tmp_path):
    calls = []
    func = _func(tmp_path)

    def fake(material, system):
        calls.append(material)
        return _answer()

    code_map_describe([func], call=fake, cache_path=tmp_path / 'c.json', contexts={func['id']: 'файл X: платит'})
    assert calls[0].startswith('Контекст:\nфайл X: платит\n\nКод функции:')


# ————— папки —————

def test_group_is_silent_without_parts():
    assert code_map_describe_group({'a': '', 'b': None}, 'файл X', call=lambda *a: 'зря') == ''


def test_group_answer_is_trimmed_and_cached(tmp_path):
    calls = []

    def fake(material, system):
        calls.append((material, system))
        return '  Суть — вместе, потому что один этап.  '

    parts = {'запрос': 'отправляет', 'ответ': 'разбирает'}
    cache = tmp_path / 'folders.json'
    assert code_map_describe_group(parts, 'файл X', call=fake, cache_path=cache) == 'Суть — вместе, потому что один этап'
    assert code_map_describe_group(parts, 'файл X', call=fake, cache_path=cache) == 'Суть — вместе, потому что один этап'
    assert len(calls) == 1 and 'ответ: разбирает' in calls[0][0] and 'Из чего состоит' in calls[0][0]


def test_group_model_failure_gives_empty_text(tmp_path):
    def fake(material, system):
        raise RuntimeError('модель молчит')
    assert code_map_describe_group({'a': 'делает'}, 'папка Y', call=fake, cache_path=tmp_path / 'c.json') == ''
