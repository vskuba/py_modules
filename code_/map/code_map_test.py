"""Код → схема: разбор на трёх языках, сценарии, передача данных, находки, отрисовка.

Код примеров — маленькая «интеграция» с тем же устройством, что у Nuvei: депозит пишет токен
в `extra`, опрос статуса его читает, уведомление выбрасывает результат проверки подписи.
"""
import pytest

pytest.importorskip('tree_sitter_language_pack')

from code_.map.code_map import code_map  # noqa: E402
from code_.map.code_map_check import code_map_check  # noqa: E402
from code_.map.code_map_model import code_map_model  # noqa: E402
from code_.map.code_map_parse import code_map_parse  # noqa: E402
from code_.map.code_map_render import code_map_render_data, code_map_render_flow  # noqa: E402

PHP = '''<?php
class ApiManager {
    private const PAY_URL = '/api/v1/pay.do';
    private const STATUS_URL = '/api/v1/status.do';
    public function sendDeposit($payment) {
        $extra = $payment->getExtra();
        $extra['session_token'] = $this->token();
        $this->em->flush();
        return $this->client->sendRequest('pay', self::PAY_URL, []);
    }
    public function sendStatus($payment) {
        $token = $payment->getExtra()['session_token'] ?? null;
        return $this->client->sendRequest('status', self::STATUS_URL, [$token]);
    }
    private function token() {
        throw new InvalidArgumentException('no token');
    }
}
class DepositProcessor {
    public function process($data) { return $this->apiManager->sendDeposit($data); }
}
class StatusProvider {
    public function status($payment) { return $this->apiManager->sendStatus($payment); }
}
class Signature {
    public function validateNotification(array $n): bool { return $n['sum'] === 'x'; }
}
class NotificationProcessor {
    public function handle($notification) {
        $this->signature->validateNotification($notification);
        if (!empty($notification['cres'])) { return $notification['cres']; }
        return $this->find($notification['PPP_ID']);
    }
}
'''

PY = '''
import requests

def deposit_send(payment):
    payment.extra['session_token'] = 't'
    return requests.post('https://psp.example/pay', json={})

def status_check(payment):
    return requests.get('https://psp.example/status', params={'t': payment.extra.get('session_token')})
'''

JS = '''
async function pay(body) {
  const res = await fetch('/api/pay', {method: 'POST'});
  if (!body.ok) { throw new Error('bad'); }
  return res;
}
'''


@pytest.fixture
def php(tmp_path):
    (tmp_path / 'Api.php').write_text(PHP)
    return tmp_path


def _model(path):
    return code_map_model(code_map_parse([str(path)]))


def test_parse_php_resolves_class_constants_and_marks_dropped_call(php):
    facts = code_map_parse([str(php)])
    assert facts['consts']['ApiManager::PAY_URL'] == '/api/v1/pay.do'
    handle = next(func for func in facts['funcs'] if func['name'] == 'handle')
    call = next(event for event in handle['events'] if event.get('name') == 'validateNotification')
    assert call['used'] is False


def test_entries_are_public_functions_nobody_calls(php):
    labels = {scenario['label'] for scenario in _model(php)['scenarios']}
    assert {'DepositProcessor.process', 'StatusProvider.status', 'NotificationProcessor.handle'} <= labels
    assert 'ApiManager.sendDeposit' not in labels           # его зовёт процессор — он не вход


def test_calls_unfold_into_actions_with_endpoints(php):
    deposit = next(s for s in _model(php)['scenarios'] if s['label'] == 'DepositProcessor.process')
    kinds = [(step['kind'], step['label']) for step in deposit['steps'] if step['kind'] != 'key']
    assert ('throw', 'InvalidArgumentException') in kinds and ('db', 'flush') in kinds
    assert ('external', 'pay.do') in kinds


def test_key_written_by_one_scenario_and_read_by_another_is_shared(php):
    keys = _model(php)['keys']
    assert set(keys) == {'session_token'}
    assert {ref['scenario'] for ref in keys['session_token']['read']} == {'StatusProvider::status'}


def test_findings_drop_is_crit_and_input_read_without_check_is_minor(php):
    findings = code_map_check(_model(php))
    kinds = [(item['kind'], item['level']) for item in findings]
    assert kinds[0] == ('drop', 'crit')
    unsafe = [item['text'] for item in findings if item['kind'] == 'unsafe']
    assert any('PPP_ID' in text for text in unsafe)
    assert not any('cres' in text for text in unsafe)         # проверен `!empty` — дальше спокойно


def test_python_and_javascript_parse_into_same_model(tmp_path):
    (tmp_path / 'pay.py').write_text(PY)
    (tmp_path / 'pay.js').write_text(JS)
    model = _model(tmp_path)
    steps = {(step['kind'], step['label']) for scenario in model['scenarios'] for step in scenario['steps']}
    assert ('external', 'pay') in steps and ('external', 'requests.post') not in steps
    assert ('throw', 'Error') in steps
    assert 'session_token' in model['keys']


def test_render_data_and_flow_are_mermaid(php):
    model = _model(php)
    assert code_map_render_data(model).startswith('flowchart LR') and 'session_token' in code_map_render_data(model)
    handle = next(s for s in model['scenarios'] if s['label'] == 'NotificationProcessor.handle')
    flow = code_map_render_flow(handle, code_map_check(model), model['keys'])
    assert flow.startswith('sequenceDiagram') and 'rect rgba(198,40,40' in flow


def test_code_map_writes_page_and_model(php, tmp_path):
    import json
    import re
    result = code_map([str(php)], str(tmp_path / 'out'))
    page = (tmp_path / 'out' / 'index.html').read_text()
    assert page.count('class="mermaid"') == 0 and 'data-tab="flow"' not in page and 'data-tab="classes"' in page
    data = json.loads(re.search(r'id="code-map-data">(.*?)</script>', page, re.S).group(1).replace('<\\/', '</'))
    root = data['dirs']['']
    assert {'content', 'classes', 'calls'} <= set(root['views']) and root['views']['classes']['text'].startswith('classDiagram')
    assert data['flows'] and all(flow['text'].count('flowchart TB') == 1 for flow in data['flows'].values())
    assert len(data['seqs']) == result['scenarios'] and all(isinstance(seq['meta'], list) for seq in data['seqs'])
    assert result['scenarios'] >= 3 and result['langs'] == ['php']


def test_flowchart_has_decisions_with_yes_no_branches(php):
    from code_.map.code_map_render import code_map_render_flowchart
    model = _model(php)
    by_id = {func['id']: func for func in model['funcs']}
    handle = next(func for func in model['funcs'] if func['name'] == 'handle')
    meta = {}
    text = code_map_render_flowchart(handle, by_id, str(php), meta)
    assert '-->|да|' in text and '-->|нет|' in text and 'en(["конец"])' in text
    assert any(item['k'] == 'cond' for item in meta.values()) and meta['st']['fn'] == handle['id']


def test_tree_lists_all_files_and_cards_know_actions_and_scenarios(php, tmp_path):
    from code_.map.code_map_render_tree import code_map_render_tree_html, code_map_render_tree_index
    (php / 'lib').mkdir()
    (php / 'lib' / 'Quiet.php').write_text('<?php class Quiet { public function f() { return 1; } }')
    facts = code_map_parse([str(php)])
    model = code_map_model(facts)
    index = code_map_render_tree_index(model, code_map_check(model), facts['funcs'], facts['paths'], str(php))
    assert set(index['files']) == {'Api.php', 'lib/Quiet.php'}
    card = index['files']['Api.php']
    assert {'external', 'db', 'throw', 'drop'} <= {step['kind'] for step in card['steps']}
    assert card['worst'] == 'crit' and len(card['scenarios']) >= 3
    tree = code_map_render_tree_html(index, 'proj')
    # Файл без логики — серым и без клика (нет data-file), но в дереве есть.
    assert 'Quiet.php' in tree and 'data-file="lib/Quiet.php"' not in tree and 'file empty' in tree and 'data-dir' in tree


def test_describe_keeps_only_steps_grounded_in_function_lines():
    from code_.map.code_map_describe import code_map_describe_check
    answer = '''Вот: {"summary": "Собирает данные для запроса", "input": "", "output": "данные запроса",
      "steps": [{"do": "берёт сумму платежа", "kind": "read", "if": "", "lines": [11, 12]},
                {"do": "выдуманный шаг", "kind": "send", "if": "", "lines": [99]},
                {"do": "странный вид", "kind": "dance", "if": "", "lines": [11]},
                {"do": "сообщает об ошибке", "kind": "error", "if": "суммы нет", "lines": [13]}]}'''
    plain = code_map_describe_check(answer, 10, 14)
    assert [step['do'] for step in plain['steps']] == ['берёт сумму платежа', 'сообщает об ошибке']
    assert plain['input'] == 'ничего' and plain['steps'][1]['if'] == 'суммы нет'
    assert code_map_describe_check('не json', 1, 5) == {}


def test_describe_uses_cache_and_plain_steps_drive_the_flowchart(php, tmp_path):
    from code_.map.code_map_describe import code_map_describe
    from code_.map.code_map_render import code_map_render_flowchart
    facts = code_map_parse([str(php)])
    handle = next(func for func in facts['funcs'] if func['name'] == 'handle')
    calls = []

    def fake(source, system):
        calls.append(source)
        first = handle['line'] + 1
        return ('{"summary": "Принимает уведомление провайдера", "input": "уведомление", "output": "ответ",'
                f' "steps": [{{"do": "проверяет подпись", "kind": "check", "if": "", "lines": [{first}]}},'
                f' {{"do": "ищет платёж", "kind": "read", "if": "есть подтверждение", "lines": [{first + 1}]}}]}}')

    cache = tmp_path / 'describe.json'
    first = code_map_describe([handle], call=fake, cache_path=cache, contexts={handle['id']: 'вход каркаса'})
    again = code_map_describe([handle], call=fake, cache_path=cache, contexts={handle['id']: 'вход каркаса'})
    assert len(calls) == 1 and first == again and 'вход каркаса' in calls[0]
    model = _model(php)
    by_id = {func['id']: func for func in model['funcs']}
    meta = {}
    text = code_map_render_flowchart(by_id[handle['id']], by_id, str(php), meta, first[handle['id']])
    assert 'проверяет подпись' in text and 'есть подтверждение?' in text and 'validateNotification' not in text
    assert meta['st']['t'] == 'Принимает уведомление провайдера' and meta['st']['in'] == 'уведомление'


# --- правки 02.12: по одному случаю на каждую находку разбора ---


def test_fix1_arrow_without_block_still_makes_its_call(tmp_path):
    """`const send = () => fetch(…)`: телом стрелки является выражение, и вызов в нём терялся."""
    (tmp_path / 'pay.js').write_text('async function pay(body) {\n'
                                     "  const send = () => fetch('https://api.example.com/v1/pay');\n"
                                     '  return send();\n}\n')
    steps = {(step['kind'], step['label']) for scenario in _model(tmp_path)['scenarios']
             for step in scenario['steps']}
    assert ('external', 'pay') in steps


def test_fix2_else_and_match_get_their_own_condition(tmp_path):
    """Шаги `else` наследовали условие `if`, а ветки `match` — его `subject`."""
    (tmp_path / 'Api.php').write_text('''<?php
class Holder {
    public function handle($request) {
        if ($request['ok'] === 'y') { $this->em->flush(); }
        else { $this->em->save($request); }
    }
}
''')
    (tmp_path / 'flow.py').write_text('import requests\n\n'
                                     'def route(event):\n'
                                     '    match event:\n'
                                     "        case 'paid':\n"
                                     "            return requests.post('https://psp.example/paid')\n"
                                     "        case 'failed':\n"
                                     "            return requests.post('https://psp.example/failed')\n")
    handle = next(func for func in code_map_parse([str(tmp_path / 'Api.php')])['funcs'] if func['name'] == 'handle')
    saved = [event['conds'][-1] for event in handle['events'] if event.get('name') == 'save']
    assert saved and saved[0].startswith('else of')          # своя подпись, а не условие `if`
    route = next(func for func in code_map_parse([str(tmp_path / 'flow.py')])['funcs'] if func['name'] == 'route')
    conds = {event['conds'][-1] for event in route['events'] if event['kind'] == 'call'}
    assert conds == {"case 'paid'", "case 'failed'"}         # каждая ветка — своё условие


def test_fix3_function_inside_function_is_not_a_neighbour(tmp_path):
    """`helper()` внутри `run()` разрешался в метод соседнего класса с тем же именем."""
    (tmp_path / 'flow.py').write_text('import requests\n\n'
                                      'class Runner:\n'
                                      '    def run(self, r):\n'
                                      '        def helper():\n'
                                      "            return requests.post('https://api.example.com/v1/pay', json=r)\n"
                                      '        return helper()\n\n'
                                      'class Other:\n'
                                      '    def helper(self):\n'
                                      "        return requests.get('https://other.example/x.do')\n")
    facts = code_map_parse([str(tmp_path)])
    inner = next(func for func in facts['funcs'] if func['name'] == 'helper')
    assert inner['id'] == 'Runner::run::helper' and inner['outer'] == 'Runner::run'
    model = code_map_model(facts)
    assert 'Runner::run::helper' not in {scenario['id'] for scenario in model['scenarios']}
    run = next(scenario for scenario in model['scenarios'] if scenario['label'] == 'Runner.run')
    assert {step.get('url') for step in run['steps'] if step['kind'] == 'external'} == \
           {'https://api.example.com/v1/pay'}                # зовёт свою helper, а не соседнюю


def test_fix4_class_name_in_two_files_resolves_to_ones_own(tmp_path):
    """`Api` в двух неймспейсах — два разных класса: `$this->send()` берётся из своего файла."""
    for name, host in (('a', 'a.example'), ('b', 'b.example')):
        (tmp_path / name).mkdir()
        (tmp_path / name / 'Api.php').write_text(f'<?php\nnamespace App\\{name.upper()};\n'
                                                 f'class Api {{\n'
                                                 f'    public function entry() {{ return $this->send(); }}\n'
                                                 f'    public function send() '
                                                 f'{{ return $this->client->request(\'https://{host}/x.do\'); }}\n'
                                                 f'}}\n')
    urls = {frozenset(step['url'] for step in scenario['steps'] if step['kind'] == 'external')
            for scenario in _model(tmp_path)['scenarios']}
    assert urls == {frozenset({'https://a.example/x.do'}), frozenset({'https://b.example/x.do'})}


def test_fix5_this_call_goes_to_parent_but_not_to_a_namesake(tmp_path):
    """`$this->token()` у наследника — метод предка; чего нет в классе и у предка — то чужое."""
    (tmp_path / 'Api.php').write_text('''<?php
class Base {
    public function token() { return $this->client->request('https://base.example/token.do'); }
}
class Child extends Base {
    public function entry() { $this->token(); return $this->missing(); }
}
class Other {
    public function token() { return $this->client->request('https://other.example/token.do'); }
    public function missing() { return $this->client->request('https://other.example/extra.do'); }
}
''')
    child = next(scenario for scenario in _model(tmp_path)['scenarios'] if scenario['label'] == 'Child.entry')
    urls = {step['url'] for step in child['steps'] if step['kind'] == 'external'}
    assert urls == {'https://base.example/token.do'}         # предок; `missing()` — чужой код, не сосед


def test_fix6_entry_that_reads_input_data_is_kept_but_write_only_builder_is_not(tmp_path):
    """Сценарий без действий раньше падал со схемы, и находка о непроверенном ключе пропадала."""
    (tmp_path / 'Api.php').write_text('''<?php
class RequestBuilder {
    public function buildRequestData($payment) {
        $data = [];
        $data['session_token'] = $payment->getToken();
        return $data;
    }
}
class PageProcessor {
    public function page($paymentRequest) { return $paymentRequest['required_fields']; }
}
''')
    model = _model(tmp_path)
    labels = {scenario['label'] for scenario in model['scenarios']}
    assert 'PageProcessor.page' in labels                    # только чтение входа — всё равно сценарий
    assert 'RequestBuilder.buildRequestData' not in labels   # билдер тела запроса — деталь вызова
    assert any('required_fields' in item['text'] for item in code_map_check(model))


def test_fix7_key_is_a_pair_of_family_and_name(tmp_path):
    """`data['token']` и `response['token']` — разные данные: по одному имени и ключ не делится,
    и проверка одного семейства не закрывает чтение другого."""
    (tmp_path / 'Api.php').write_text('''<?php
class TokenWriter {
    public function write($payment) { $extra = $payment->getExtra(); $extra['token'] = 'x';
                                     $this->em->flush(); return $extra; }
}
class TokenReader {
    public function read($payment) { $this->em->flush(); return $payment->getExtra()['token']; }
}
class RequestBuilder {
    public function buildRequestData($payment) { $data = []; $data['token'] = 'x'; return $data; }
}
class ResponseParser {
    public function parse($request, $response) {
        if (isset($request['token'])) { $token = $request['token']; }
        return $response['token'];
    }
}
''')
    model = _model(tmp_path)
    assert set(model['keys']) == {'token'}                   # только пара (extra, token) и делится
    assert model['keys']['token']['family'] == 'extra'
    assert 'RequestBuilder.buildRequestData' not in {scenario['label'] for scenario in model['scenarios']}
    assert any('token' in item['text'] for item in code_map_check(model))


def test_fix8_interpolated_part_of_a_key_stays_visible(tmp_path):
    """Вставка в строке исчезала, и `\"nuvei_{$suffix}\"` превращался в ключ `nuvei_`."""
    (tmp_path / 'Api.php').write_text('''<?php
class Holder {
    const SUFFIX = "nuvei_{$name}";
    public function handle($suffix, $data) {
        $data["nuvei_{$suffix}"] = 1;
        return $data['nuvei_session_token'];
    }
}
''')
    facts = code_map_parse([str(tmp_path)])
    assert facts['consts']['Holder::SUFFIX'] == 'nuvei_{…}'
    keys = [event['key'] for event in facts['funcs'][0]['events'] if event['kind'] == 'key']
    assert 'nuvei_{…}' in keys and 'nuvei_session_token' in keys    # не один и тот же ключ


def test_fix9_get_of_an_http_client_is_a_request_not_a_key_read(tmp_path):
    """`requests.get('https://…')` — вызов наружу; ключом он становился наравне с `store.get('k')`."""
    (tmp_path / 'flow.py').write_text('import requests\n\n'
                                      'def poll(url):\n'
                                      "    return requests.get('https://psp.example/status.do')\n\n"
                                      'def pull(client):\n'
                                      "    return client.get('profile')\n\n"
                                      'def take(store):\n'
                                      "    return store.get('token')\n")
    facts = code_map_parse([str(tmp_path)])
    assert {event['key'] for func in facts['funcs'] for event in func['events'] if event['kind'] == 'key'} == \
           {'token'}                                         # вход клиента адресом не становится
    steps = {(step['kind'], step['label']) for scenario in code_map_model(facts)['scenarios']
             for step in scenario['steps']}
    assert ('external', 'status.do') in steps
    assert ('external', 'client.get') in steps


def test_fix10_class_constant_of_module_language_is_per_class(tmp_path):
    """`HOST` двух классов хранилась под одним именем — значение бралось не из своего класса."""
    (tmp_path / 'flow.py').write_text('import requests\n\n'
                                      'class Api:\n'
                                      "    URL = 'https://psp.example/status.do'\n"
                                      '    def status(self): return requests.get(self.URL)\n\n'
                                      'class Other:\n'
                                      "    URL = 'https://other.example/thing.do'\n"
                                      '    def thing(self): return requests.get(self.URL)\n')
    (tmp_path / 'pay.js').write_text('class Gateway {\n'
                                     "  static URL = 'https://js.example/pay.do';\n"
                                     '  pay() { return fetch(Gateway.URL); }\n'
                                     "  plain = 'https://js.example/plain.do';\n"
                                     '}\n')
    facts = code_map_parse([str(tmp_path)])
    assert facts['consts']['Api.URL'] == 'https://psp.example/status.do'
    assert facts['consts']['Gateway.URL'] == 'https://js.example/pay.do'
    assert 'Gateway.plain' not in facts['consts']            # поле экземпляра — не константа класса
    urls = {step['url'] for scenario in code_map_model(facts)['scenarios'] for step in scenario['steps']
            if step['kind'] == 'external'}
    assert urls == {'https://psp.example/status.do', 'https://other.example/thing.do',
                    'https://js.example/pay.do'}


def test_fix11_named_function_expression_is_named_like_an_arrow(tmp_path):
    """`const post = function (u) {…}` оставалась без имени: её тело разбиралось как чужое."""
    (tmp_path / 'pay.js').write_text('async function pay(body) {\n'
                                     "  const post = function (u) { return fetch(u); };\n"
                                     "  return post('https://api.example.com/v1/pay');\n}\n")
    facts = code_map_parse([str(tmp_path)])
    funcs = {func['id']: func for func in facts['funcs']}
    outer = next(func['id'] for func in facts['funcs'] if func['name'] == 'pay')
    assert funcs['pay::post']['outer'] == outer              # та же пара имён, что у стрелки
    steps = {(step['kind'], step['label']) for scenario in code_map_model(facts)['scenarios']
             for step in scenario['steps']}
    assert ('external', 'fetch') in steps


def test_fix12_else_of_a_try_block_is_not_caught(tmp_path):
    """В блок `else` исключения уже не долетают, но его шаги числились перехваченными."""
    (tmp_path / 'flow.py').write_text('def handle(r):\n'
                                      '    try:\n'
                                      "        x = r['amount']\n"
                                      '    except ValueError:\n'
                                      '        x = 0\n'
                                      '    else:\n'
                                      "        if r['mode'] == 'x':\n"
                                      "            raise ValueError('bad mode')\n")
    handle = next(func for func in code_map_parse([str(tmp_path)])['funcs'] if func['name'] == 'handle')
    caught = {(event['kind'], event.get('key', '')): event['caught'] for event in handle['events']
              if event['kind'] in ('key', 'throw')}
    assert caught == {('key', 'amount'): True, ('key', 'mode'): False, ('throw', ''): False}


def test_trait_and_interface_keep_their_word(tmp_path):
    """Трейт на схеме — trait, а не class: человек ищет в коде то слово, что видит."""
    path = tmp_path / 'T.php'
    path.write_text('<?php\ntrait Recipient { public function build() { return 1; } }\n'
                    'interface Sender { public function send(); }\nclass Box { public function put() { return 2; } }\n')
    words = {func['name']: func['kw'] for func in code_map_parse([str(path)])['funcs']}
    assert words['build'] == 'trait' and words['put'] == 'class'
