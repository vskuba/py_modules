"""Тесты `code_map_model`: сценарии, разрешения вызовов и передача ключей — на синтетических фактах.

Модель строится из фактов `code_map_parse`, но разбирать здесь нечего: факты — словари,
а проверяются решения модели (кто вход, что действие, как зовётся ключ, что раскрылось),
а не живой разбор. Офлайн: ни tree-sitter, ни файлов, ни сети.
"""
from code_.map.code_map_model import code_map_model


def _func(id, name, *, cls='', file='A.php', ns='', line=1, end=9, public=True, outer='', returns='',
          events=None):
    return {'id': id, 'name': name, 'cls': cls, 'kw': 'class' if cls else '', 'ns': ns, 'outer': outer,
            'file': file, 'line': line, 'end': end, 'public': public, 'returns': returns, 'params': '',
            'events': events or []}


def _call(name, *, line=1, recv='', used=True, args=None):
    return {'kind': 'call', 'name': name, 'recv': recv, 'used': used, 'args': args or [], 'line': line,
            'conds': [], 'caught': False}


def _key(key, *, op='read', base_var='$data', safe=False, line=2):
    return {'kind': 'key', 'key': key, 'op': op, 'base_var': base_var, 'safe': safe, 'line': line,
            'conds': [], 'caught': False}


def _throw(name='LogicException', caught=False, line=3):
    return {'kind': 'throw', 'name': name, 'caught': caught, 'line': line, 'conds': []}


def _facts(funcs, consts=None, classes=None):
    return {'funcs': funcs, 'consts': consts or {}, 'classes': classes or {}}


def _model(funcs, **kw):
    return code_map_model(_facts(funcs, **kw))


def _labels(model):
    return {scenario['label'] for scenario in model['scenarios']}


def _kinds(scenario):
    return [(step['kind'], step['label']) for step in scenario['steps']]


def test_entry_is_public_function_nobody_calls():
    store = _func('store', 'store', events=[_call('flush', recv='em')])
    entry = _func('entry', 'entry', events=[_call('store')])
    model = _model([entry, store])
    assert _labels(model) == {'entry'}                   # `store` зовут — он не вход
    assert ('db', 'flush') in _kinds(model['scenarios'][0])   # но его действие видно у входа


def test_private_inner_and_constructor_are_not_entries():
    funcs = [_func('p', 'p', public=False, events=[_call('flush')]),
             _func('C::__construct', '__construct', cls='C', events=[_call('flush')]),
             _func('host::inner', 'inner', outer='host', events=[_call('flush')]),
             _func('host', 'host', events=[_call('flush')])]
    assert _labels(_model(funcs)) == {'host'}


def test_scenario_needs_a_real_action():
    # Билдер, пишущий ключи в свой массив, — деталь чужого вызова; чтение входа — уже действие.
    builder = _func('b', 'b', events=[_key('payload', op='write')])
    reader = _func('r', 'r', events=[_key('token', base_var='$request')])
    assert _labels(_model([builder, reader])) == {'r'}


def test_external_step_takes_url_and_its_tail_as_label():
    entry = _func('e', 'e', events=[_call('post', recv='client', args=["'https://api.example.com/v1/pay.do'"]),
                                    _call('get', recv='client', line=2, args=["'/api/v1/status/'"])])
    steps = {step['label']: step for step in _model([entry])['scenarios'][0]['steps']}
    assert steps['pay.do']['url'] == 'https://api.example.com/v1/pay.do'
    assert steps['status']['url'] == '/api/v1/status/'     # хвост без слэша — имя вершины


def test_http_call_recognized_by_receiver_not_by_name_alone():
    entry = _func('e', 'e', events=[_call('get', recv='requests'), _call('get', recv='payment', line=2)])
    steps = [step for step in _model([entry])['scenarios'][0]['steps'] if step['kind'] == 'external']
    assert [(s['kind'], s['label']) for s in steps] == [('external', 'requests.get')]


def test_storage_and_queue_names_become_their_steps():
    entry = _func('e', 'e', events=[_call('flush', recv='em'), _call('dispatch', recv='bus', line=2)])
    assert set(_kinds(_model([entry])['scenarios'][0])) == {('db', 'flush'), ('queue', 'dispatch')}


def test_dropped_bool_check_is_marked_and_still_inlined():
    checker = _func('Sign::isSigned', 'isSigned', cls='Sign', returns='bool',
                    events=[_call('get', recv='requests', line=5)])
    pay = _func('Sign::pay', 'pay', cls='Sign', events=[_call('isSigned', recv='$this', used=False)])
    [scenario] = _model([pay, checker])['scenarios']
    assert _kinds(scenario)[0] == ('drop', 'isSigned')          # результат выброшен — находка рядом
    assert ('external', 'requests.get') in _kinds(scenario)     # и тело проверки раскрыто
    used = _func('Sign::pay', 'pay', cls='Sign', events=[_call('isSigned', recv='$this', used=True)])
    assert ('drop', 'isSigned') not in _kinds(_model([used, checker])['scenarios'][0])


def test_name_solo_reveals_check_even_without_bool():
    checker = _func('Sign::checkSign', 'checkSign', cls='Sign', returns='')
    pay = _func('Sign::pay', 'pay', cls='Sign', events=[_call('checkSign', recv='$this', used=False)])
    assert ('drop', 'checkSign') in _kinds(_model([pay, checker])['scenarios'][0])


def test_mutual_recursion_stops_instead_of_unfolding():
    a = _func('a', 'a', events=[_call('b', line=1)])
    b = _func('b', 'b', events=[_call('a', line=2), _call('flush', recv='em', line=3)])
    e = _func('e', 'e', events=[_call('a')])
    model = _model([a, b, e])
    assert _labels(model) == {'e'}                          # друг друга зовут — оба не входы
    assert _kinds(model['scenarios'][0]) == [('db', 'flush')]   # a→b→a оборвано на цикле, не зависло


def test_this_method_is_taken_from_own_class_first():
    twin_other = _func('X::go', 'go', cls='X', file='X.php', events=[_call('flush', recv='em')])
    own = _func('Y::go', 'go', cls='Y', file='X.php', events=[_call('dispatch', recv='bus')])
    run = _func('Y::run', 'run', cls='Y', file='X.php', events=[_call('go', recv='$this')])
    scenario = next(s for s in _model([run, twin_other, own])['scenarios'] if s['label'] == 'Y.run')
    assert _kinds(scenario) == [('queue', 'dispatch')]          # не тёзка-сосед по файлу


def test_this_falls_back_to_the_parent_chain():
    base = _func('W::go', 'go', cls='W', file='X.php', events=[_call('flush', recv='em')])
    run = _func('Z::run', 'run', cls='Z', file='X.php', events=[_call('go', recv='$this')])
    scenario = next(s for s in _model([run, base], classes={'Z': ['W']})['scenarios'] if s['label'] == 'Z.run')
    assert ('db', 'flush') in _kinds(scenario)


def test_parent_call_is_not_own_code():
    run = _func('K::run', 'run', cls='K', events=[_call('getStatus', recv='parent::')])
    assert _labels(_model([run])) == set()                      # унаследованный геттер — не шаг


def test_plain_call_resolves_only_when_the_name_is_unique():
    util = _func('u1', 'util', file='U1.php', events=[_call('urlopen', line=4)])
    twin1 = _func('t1', 'tool', file='T1.php', events=[_call('urlopen', line=4)])
    twin2 = _func('t2', 'tool', file='T2.php', events=[_call('urlopen', line=5)])
    e1 = _func('e1', 'e1', events=[_call('util')])
    e2 = _func('e2', 'e2', events=[_call('tool'), _call('fetch', args=["'https://own.example.com/init'"], line=2)])
    model = _model([util, twin1, twin2, e1, e2])
    s1 = next(s for s in model['scenarios'] if s['id'] == 'e1')
    assert ('external', 'urlopen') in _kinds(s1)               # единственная — она
    s2 = next(s for s in model['scenarios'] if s['id'] == 'e2')
    assert _kinds(s2) == [('external', 'init')]                # две тёзки — выбор не наш


def test_receiver_name_must_name_the_class():
    api = _func('ApiManager::pay', 'pay', cls='ApiManager', events=[_call('urlopen', line=4)])
    run = _func('P::run', 'run', cls='P', events=[_call('pay', recv='$this->api')])
    scenario = next(s for s in _model([run, api])['scenarios'] if s['label'] == 'P.run')
    assert ('external', 'urlopen') in _kinds(scenario)         # `api` ⊂ `ApiManager`
    n1 = _func('MsgMgr::notify', 'notify', cls='MsgMgr', events=[_call('urlopen', line=4)])
    n2 = _func('MailMgr::notify', 'notify', cls='MailMgr', events=[_call('urlopen', line=5)])
    run2 = _func('P::run2', 'run2', cls='P', events=[_call('notify', recv='mgr'),
                                                     _call('fetch', args=["'https://own.example.com/ping'"], line=2)])
    [scenario2] = [s for s in _model([run2, n1, n2])['scenarios'] if s['id'] == 'P::run2']
    assert _kinds(scenario2) == [('external', 'ping')]         # под одним получателем два класса — молчим


def test_same_key_in_two_families_is_two_different_data():
    w_req = _func('w1', 'w1', events=[_key('threeD', op='write', base_var='$request')])
    reader = _func('r', 'r', events=[_key('threeD', base_var='$request', line=3),
                                     _key('threeD', base_var='$response', line=4)])
    w_res = _func('w2', 'w2', events=[_key('threeD', op='write', base_var='$response')])
    model = _model([w_req, reader, w_res])
    assert set(model['keys']) == {'request:threeD', 'response:threeD'}
    one = _model([_func('w', 'w', events=[_key('tok', op='write', base_var='$request')]),
                  _func('rd', 'rd', events=[_key('tok', base_var='$request')])])
    assert set(one['keys']) == {'tok'}                        # семейство одно — имя короткое


def test_writer_reading_its_own_key_is_not_a_handoff():
    solo = _func('s', 's', events=[_key('tok', op='write'), _key('tok', line=3)])
    assert _model([solo])['keys'] == {}


def test_key_steps_carry_input_and_shared_marks():
    w = _func('w', 'w', events=[_key('tok', op='write', base_var='$payload')])
    r = _func('r', 'r', events=[_key('tok', base_var='$payload', line=3), _key('cfg', base_var='$data', line=4)])
    model = _model([w, r])
    steps = {step['label']: step for scenario in model['scenarios'] for step in scenario['steps']}
    assert steps['tok']['input'] is True and steps['tok']['shared'] is True
    assert steps['cfg']['input'] is False and steps['cfg']['shared'] is False


def test_const_urls_and_keys_resolve_through_consts():
    consts = {'Api::URL': '/api/v1/pay.do', 'B::URL': '/api/v1/pay.do', 'Bag::K': 'resolved_key'}
    funcs = [_func('A::a', 'a', cls='A', events=[_call('post', recv='client', args=['Api::URL'])]),
             _func('B::b', 'b', cls='B', events=[_call('post', recv='client', args=['self::URL'])]),
             _func('C::c', 'c', cls='C', events=[_key('@Bag::K', base_var='$request'),
                                                 _key('@Bag::MISSING', base_var='$request', line=3)])]
    by_id = {s['id']: s for s in _model(funcs, consts=consts)['scenarios']}
    assert by_id['A::a']['steps'][0]['url'] == '/api/v1/pay.do'
    assert by_id['B::b']['steps'][0]['url'] == '/api/v1/pay.do'   # self:: — через свой класс
    assert [s['label'] for s in by_id['C::c']['steps']] == ['resolved_key', 'MISSING']


def test_key_family_from_the_variable_that_carries_it():
    entry = _func('e', 'e', events=[_key('x', base_var='$payment->getExtra()'),
                                    _key('y', base_var='self.extra', line=3),
                                    _key('z', base_var='$resp[data]', line=4)])
    digest = {f['id']: f for f in _model([entry])['funcs']}
    assert [act['family'] for act in digest['e']['acts']] == ['extra', 'extra', 'resp']


def test_endpoints_group_every_touch_of_the_url():
    a = _func('a', 'a', events=[_call('post', recv='client', args=["'https://x/y'"])])
    b = _func('b', 'b', events=[_call('get', recv='requests', line=2),
                               _call('get', recv='client', line=3, args=["'https://x/y'"])])
    endpoints = _model([a, b])['endpoints']
    assert len(endpoints['https://x/y']) == 2 and len(endpoints['requests.get']) == 1


def test_func_digest_marks_entries_and_drops():
    checker = _func('Sign::isSigned', 'isSigned', cls='Sign', returns='bool',
                    events=[_call('get', recv='requests', line=5)])
    pay = _func('Sign::pay', 'pay', cls='Sign', events=[_call('isSigned', recv='$this', used=False)])
    digest = {f['id']: f for f in _model([pay, checker])['funcs']}
    assert digest['Sign::pay']['entry'] is True and digest['Sign::isSigned']['entry'] is False
    kinds = [act['kind'] for act in digest['Sign::pay']['acts']]
    assert kinds == ['call', 'drop'] and digest['Sign::pay']['acts'][0]['target'] == 'Sign::isSigned'


def test_throw_step_keeps_caught_flag_and_new_before_throw_is_not_a_second_step():
    entry = _func('e', 'e', events=[{'kind': 'new', 'name': 'ApiError', 'line': 3, 'conds': [], 'caught': False},
                                    _throw('ApiError', line=3),
                                    _throw('LogicException', caught=True, line=6)])
    steps = _model([entry])['scenarios'][0]['steps']
    assert [(s['kind'], s['label'], s['caught']) for s in steps] == \
        [('throw', 'ApiError', False), ('throw', 'LogicException', True)]
