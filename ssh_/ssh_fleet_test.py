"""Тесты `ssh_fleet`: ответ по целям, спящий хост — запись, а не исключение. Сеть не трогается: `ssh_x` подменён."""
from ssh_ import ssh_fleet as mod


# ————— форма ответа —————

def test_answers_are_keyed_by_targets_with_params_shared(monkeypatch):
    """Каждый хост отвечает под переданной целью; скрипт и параметры доезжают всем как есть."""
    calls = {}

    def fake_ssh_x(target, script, **kw):
        calls[target] = (script, kw)
        return {'code': 0, 'output': target, 'error': ''}

    monkeypatch.setattr(mod, 'ssh_x', fake_ssh_x)
    script = ['echo one', 'echo two']

    got = mod.ssh_fleet_run(['gx10-2', 7], script, container='stack',
                            args={'TAG': 'v1'}, timeout=42)

    assert set(got) == {'gx10-2', '7'}          # цель-число становится строкой
    assert got['gx10-2']['output'] == 'gx10-2' and got['7']['output'] == '7'
    for target in ('gx10-2', '7'):
        seen_script, seen_kw = calls[target]
        assert seen_script == script
        assert seen_kw == {'container': 'stack', 'args': {'TAG': 'v1'},
                           'timeout': 42}


def test_defaults_reach_ssh_x_unchanged(monkeypatch):
    """Без параметров: скрипт-строка и `container=''`/`args=None` уходят как есть."""
    calls = []

    def fake_ssh_x(target, script, **kw):
        calls.append((script, kw))
        return {'code': 0, 'output': '', 'error': ''}

    monkeypatch.setattr(mod, 'ssh_x', fake_ssh_x)

    mod.ssh_fleet_run(['gx10-2'], 'hostnamectl')

    [(script, kw)] = calls
    assert script == 'hostnamectl'
    assert kw == {'container': '', 'args': None, 'timeout': mod.SSH_FLEET_TIMEOUT}


def test_duplicate_targets_collapse_to_one_answer(monkeypatch):
    """Одна цель дважды в списке — один ключ в ответе; искать свой хост надо по строке цели."""
    monkeypatch.setattr(mod, 'ssh_x', lambda target, script, **kw:
                        {'code': 0, 'output': target, 'error': ''})

    got = mod.ssh_fleet_run(['gx10-2', 'gx10-2'], 'uptime')

    assert list(got) == ['gx10-2']
    assert got['gx10-2']['code'] == 0


# ————— спящий хост —————

def test_dead_host_is_record_not_exception(monkeypatch):
    """Сонная машина — запись `code=-1` наравне с живыми; опрос остальных не сорван."""
    def fake_ssh_x(target, script, **kw):
        if target == 'gx10-4':
            raise TimeoutError('ferma sleeps')
        return {'code': 0, 'output': 'up', 'error': ''}

    monkeypatch.setattr(mod, 'ssh_x', fake_ssh_x)

    got = mod.ssh_fleet_run(['gx10-2', 'gx10-4'], 'uptime')

    assert got['gx10-2'] == {'code': 0, 'output': 'up', 'error': ''}
    assert got['gx10-4']['code'] == -1
    assert got['gx10-4']['output'] == ''
    assert 'TimeoutError' in got['gx10-4']['error'] and 'ferma sleeps' in got['gx10-4']['error']


def test_all_hosts_dead_still_returns_records(monkeypatch):
    """Флота нет целиком — ответ всё равно словарь записей, а не исключение."""
    def boom(*a, **kw):
        raise OSError('down')

    monkeypatch.setattr(mod, 'ssh_x', boom)

    got = mod.ssh_fleet_run(['a', 'b'], 'uptime')

    assert {k: v['code'] for k, v in got.items()} == {'a': -1, 'b': -1}


# ————— решения параллельности —————

def test_empty_fleet_returns_empty_without_calls(monkeypatch):
    """Пустой список целей — пустой ответ; на нуль тредов пул не вешается."""
    calls = []
    monkeypatch.setattr(mod, 'ssh_x', lambda *a, **kw: calls.append(1))

    assert mod.ssh_fleet_run([], 'uptime') == {}
    assert calls == []


def test_worker_count_follows_fleet_size_and_cap(monkeypatch):
    """Тредов — по числу хостов, но не больше `SSH_FLEET_PARALLEL`."""
    seen = []
    real_pool = mod.ThreadPoolExecutor

    def spy_pool(max_workers=None, **kw):
        seen.append(max_workers)
        return real_pool(max_workers=max_workers, **kw)

    monkeypatch.setattr(mod, 'ThreadPoolExecutor', spy_pool)
    monkeypatch.setattr(mod, 'ssh_x', lambda *a, **kw:
                        {'code': 0, 'output': '', 'error': ''})

    mod.ssh_fleet_run(['h1', 'h2', 'h3'], 'uptime')
    mod.ssh_fleet_run([f'h{i}' for i in range(mod.SSH_FLEET_PARALLEL + 12)], 'uptime')

    assert seen == [3, mod.SSH_FLEET_PARALLEL]
