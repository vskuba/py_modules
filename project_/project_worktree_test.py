"""`project_worktree_test`: docker и git — подставки, файловая система — настоящая (tmp_path).

Живого docker нет: вся механика контейнера закрывается двойником `subprocess.run`,
`git` — двойником `project_git`, HTTP — двойником `http_pool_client`. Проверяются
решения модуля: разбор `compose ps` (строка портов — строка, не список!), выбор
`restart` против `up` по признаку поднятого, имя образа для build-only сервиса,
копия в `/app` вместо основной выкладки, секрет через env-файл 600, а не argv,
симлинки ссылок, `PYTHONPATH`-шим для пустых подмодулей и уборка контейнера при
любом исходе.
"""
import asyncio
import contextlib
import json
import os
import subprocess
from pathlib import Path

import pytest

import project_.project_worktree as pwt


def _row(service='uvicorn_task', ports='0.0.0.0:8013->8000/tcp'):
    return {'Service': service, 'Name': f'app-{service}-1', 'Ports': ports}


def _http(fails=0):
    """Двойник `http_pool_client`: первые `fails` запросов — connection refused."""
    left = {'n': fails}

    @contextlib.asynccontextmanager
    async def client(**kw):
        class C:
            async def get(self, url):
                if left['n'] > 0:
                    left['n'] -= 1
                    raise ConnectionRefusedError('refused')

        yield C()

    return client


def _fake(monkeypatch, *, ps_rows=(), ps_after=None, config=None, port='0.0.0.0:49001',
          logs='traceback in container\n', py_rc=5, py_out='5 failed\n', py_err=''):
    """Подставка всего `subprocess.run` из модуля: docker — по словам, pytest — как процесс.

    Возврат: `calls` — все вызовы; `envs` — тексты env-файлов; `py` — последний
    запуск сюиты (argv, kwargs, снимок шима на момент запуска). Не-подставленный
    `git` — ошибка теста.
    """
    calls, envs, py = [], [], {}
    state = {'ps': 0}

    def run(argv, *args, **kwargs):
        argv = [str(item) for item in argv]
        calls.append((argv, kwargs))
        if argv[0] == 'git':
            raise AssertionError('git должен идти через project_git')
        if argv[:2] == ['docker', 'compose']:
            if 'config' in argv:
                return subprocess.CompletedProcess(argv, 0, json.dumps(config or {}), '')
            is_ps = argv[2:3] == ['ps']
            rows = ps_rows if (ps_after is None or state['ps'] == 0) else ps_after
            if is_ps:
                state['ps'] += 1
            return subprocess.CompletedProcess(argv, 0,
                                               '\n'.join(json.dumps(r) for r in rows), '')
        if argv[:2] == ['docker', 'port']:
            return subprocess.CompletedProcess(argv, 0, port + '\n', '')
        if argv[:2] == ['docker', 'logs']:
            return subprocess.CompletedProcess(argv, 0, logs, '')
        if argv[:3] == ['docker', 'image', 'inspect']:
            return subprocess.CompletedProcess(argv, 0, 'PATH=/usr/bin\nPYTHONPATH=/img/app\n', '')
        if argv[:2] == ['docker', 'run'] and '--env-file' in argv:
            way = argv[argv.index('--env-file') + 1]
            envs.append((open(way, encoding='utf-8').read(),
                         os.stat(way).st_mode & 0o777))
        if argv[1:3] == ['-m', 'pytest']:
            shim = str(kwargs['env'].get('PYTHONPATH', '')).split(os.pathsep)[0]
            link = os.path.join(shim, 'py_modules')
            py.clear()
            py.update(argv=argv, shim=shim,
                      shim_link=os.readlink(link) if os.path.islink(link) else '', **kwargs)
            return subprocess.CompletedProcess(argv, py_rc, py_out, py_err)
        return subprocess.CompletedProcess(argv, 0, '', '')

    monkeypatch.setattr(pwt.subprocess, 'run', run)
    return calls, envs, py


def _scene(tmp_path, monkeypatch, *, gitmodules='submodule.py_modules.path py_modules'):
    """Копия `wt` над основной выкладкой `repo`: пустой gitlink, `.venv` и `.env` в основной."""
    repo, wt = tmp_path / 'repo', tmp_path / 'wt'
    (repo / '.venv' / 'bin').mkdir(parents=True)
    (repo / '.venv' / 'bin' / 'python3').write_text('', encoding='utf-8')
    (repo / '.env').write_text('SECRET_KEY=abc\n', encoding='utf-8')
    (repo / 'py_modules').mkdir()
    (repo / 'py_modules' / 'layer.py').write_text('', encoding='utf-8')
    wt.mkdir()
    (wt / 'py_modules').mkdir()                 # gitlink: `git worktree add` оставил пустым
    monkeypatch.setattr(pwt, 'project_git', lambda cwd, *args: (
        str(repo / '.git') if args and args[0] == 'rev-parse' else gitmodules))

    def config():
        return {
            'name': 'App',
            'services': {'uvicorn_task': {
                'image': 'app-uvicorn_task',
                'command': ['sh', '-c', 'uvicorn x:app'],
                'volumes': [{'type': 'bind', 'source': str(repo), 'target': '/app'}],
                'networks': {'app_net': None},
                'extra_hosts': ['db=10.0.0.5'],
                'environment': {'PYTHONPATH': '/app:/app/py_modules',
                                'DB_PASS': 'p w', 'MULTI': 'a\nb'},
            }},
            'networks': {'app_net': {'name': 'app_net'}},
        }

    monkeypatch.setattr(pwt, 'http_pool_client', _http())
    return repo, wt, config


# ————— разбор строк `compose ps` —————

def test_name_prefers_service_and_strips_slash_from_names():
    assert pwt._name({'Service': 'uvicorn_task', 'Names': ['/app-x-1']}) == 'uvicorn_task'
    assert pwt._name({'Names': ['/app-x-1']}) == 'app-x-1'    # старый формат — имя с `/`
    assert pwt._name({}) == ''


def test_found_matches_substring():
    rows = [_row('uvicorn'), _row('uvicorn_task')]
    assert pwt._found(rows, 'uvicorn_task')['Service'] == 'uvicorn_task'
    assert pwt._found(rows, 'absent') == {}


def test_base_reads_published_port_from_the_ports_string():
    """⚠ `Ports` — строка `'0.0.0.0:8013->8000/tcp, ...'`: обход по буквам терял порт."""
    row = _row(ports='0.0.0.0:8013->8000/tcp, [::]:8013->8000/tcp')
    assert pwt._base(row) == 'http://127.0.0.1:8013'
    assert pwt._base({'Service': 's', 'Ports': ['0.0.0.0:49001->8000/tcp']}) == \
        'http://127.0.0.1:49001'                              # и список тоже бывает


def test_base_without_published_port_is_error():
    with pytest.raises(ValueError, match='uvicorn_task'):
        pwt._base(_row(ports=''))


# ————— корень основной выкладки —————

def test_main_of_uses_the_common_git_of_the_given_checkout(tmp_path, monkeypatch):
    main = tmp_path / 'main'
    monkeypatch.setattr(pwt, 'project_git', lambda cwd, *args: str(main / '.git'))
    assert pwt._main_of(tmp_path / 'wt') == main
    monkeypatch.setattr(pwt, 'project_git', lambda cwd, *args: '')
    assert pwt._main_of(tmp_path / 'wt') == tmp_path / 'wt'  # вне git — сам себе корень


# ————— ссылки и пустые подмодули —————

def test_ensure_links_symlinks_only_what_the_copy_lacks(tmp_path):
    repo, wt = tmp_path / 'repo', tmp_path / 'wt'
    (repo / 'py_modules').mkdir(parents=True)
    (repo / '.env').write_text('x\n', encoding='utf-8')
    wt.mkdir()
    (wt / 'py_modules').mkdir()                              # своя директория — не трогать
    (wt / '.env.local').write_text('own\n', encoding='utf-8')
    pwt._ensure_links(wt, repo, ('.env', '.env.local', '.venv', 'py_modules'))
    assert (wt / '.env').is_symlink() and (wt / '.env').resolve() == (repo / '.env')
    assert (wt / '.env.local').read_text() == 'own\n'        # существующее не перезаписано
    assert (wt / 'py_modules').is_dir() and not (wt / 'py_modules').is_symlink()
    assert not (wt / '.venv').exists()                       # в основной нет — и нечего ссылать


def test_empty_submodules_lists_only_empty_dirs_with_content_in_main(tmp_path, monkeypatch):
    repo, wt = tmp_path / 'repo', tmp_path / 'wt'
    monkeypatch.setattr(pwt, 'project_git', lambda cwd, *args:
                        'submodule.a.path src/a\nsubmodule.b.path src/b')
    (wt / 'src' / 'a').mkdir(parents=True)
    (repo / 'src' / 'a').mkdir(parents=True)
    (wt / 'src' / 'b').mkdir(parents=True)
    (repo / 'src' / 'b').mkdir(parents=True)
    (wt / 'src' / 'b' / 'file.py').write_text('', encoding='utf-8')   # непустой — не подмена
    (wt / 'py_modules').mkdir()
    (repo / 'py_modules').mkdir()
    assert pwt._empty_submodules(wt, repo) == ['src/a', 'py_modules']


def test_empty_submodules_ignores_missing_in_main(tmp_path, monkeypatch):
    repo, wt = tmp_path / 'repo', tmp_path / 'wt'
    monkeypatch.setattr(pwt, 'project_git', lambda cwd, *args: 'submodule.a.path src/a')
    (wt / 'src' / 'a').mkdir(parents=True)                   # в копии есть, в основной — нет
    assert pwt._empty_submodules(wt, repo) == []


# ————— PYTHONPATH хоста и шим —————

def test_host_pythonpath_shims_shared_and_maps_app_entries(tmp_path):
    repo, shim = tmp_path / 'repo', tmp_path / 'shim'
    shim.mkdir()
    (repo / 'py_modules').mkdir(parents=True)
    spec = {'environment': {'PYTHONPATH': '/app:/app/py_modules:/app/src'}}
    got = pwt._host_pythonpath(spec, repo, ['py_modules'], str(shim), '/inherited')
    parts = got.split(os.pathsep)
    assert parts[0] == str(shim) and str(repo / 'py_modules') in parts
    assert parts[-1] == '/inherited'
    assert os.readlink(os.path.join(shim, 'py_modules')) == str(repo / 'py_modules')


def test_host_pythonpath_does_not_remap_plain_app(tmp_path):
    """/app сам по себе — не подмодуль: только shim + унаследованное."""
    shim = tmp_path / 'shim'
    shim.mkdir()
    got = pwt._host_pythonpath({'environment': {'PYTHONPATH': '/app'}},
                               tmp_path, [], str(shim), '/inh')
    assert got == f'{shim}{os.pathsep}/inh'


def test_container_pythonpath_prefers_service_spec(monkeypatch):
    def run(argv, *a, **kw):
        raise AssertionError('образ не спрашивают, когда PYTHONPATH описан в сервисе')

    monkeypatch.setattr(pwt.subprocess, 'run', run)
    assert pwt._container_pythonpath({'environment': {'PYTHONPATH': '/a:/b'}}) == '/a:/b'


def test_container_pythonpath_falls_to_image_env(monkeypatch):
    calls, _, _ = _fake(monkeypatch)
    assert pwt._container_pythonpath({'image': 'img'}) == '/img/app'
    assert any(a[:3] == ['docker', 'image', 'inspect'] for a, _ in calls)


def test_container_pythonpath_empty_when_nowhere(monkeypatch):
    def run(argv, *a, **kw):
        return subprocess.CompletedProcess(argv, 0, 'PATH=/usr/bin\n', '')

    monkeypatch.setattr(pwt.subprocess, 'run', run)
    assert pwt._container_pythonpath({'image': 'img'}) == ''


# ————— описание сервиса и запуск контейнера —————

def test_service_spec_names_build_only_image_and_resolves_network(tmp_path, monkeypatch):
    repo, wt, config = _scene(tmp_path, monkeypatch)
    calls, _, _ = _fake(monkeypatch, config=config())
    spec, network = pwt._service_spec(repo, 'uvicorn_task', wt)
    assert spec['image'] == 'app-uvicorn_task' and network == 'app_net'
    _, kwargs = next(item for item in calls
                     if item[0][:2] == ['docker', 'compose'] and 'config' in item[0])
    assert kwargs['env'][pwt.PROJECT_WORKTREE_DIR_VAR] == str(wt)   # каталог задачи передан


def test_service_spec_without_service_is_error(tmp_path, monkeypatch):
    repo, wt, config = _scene(tmp_path, monkeypatch)
    cfg = config()
    cfg['services'] = {'nginx': {'image': 'nginx'}}
    _fake(monkeypatch, config=cfg)
    with pytest.raises(ValueError, match='нет в compose'):
        pwt._service_spec(repo, 'uvicorn_task', wt)


def test_build_only_service_image_defaults_to_project_name(tmp_path, monkeypatch):
    repo, wt, config = _scene(tmp_path, monkeypatch)
    cfg = config()
    cfg['name'] = ''
    cfg['services']['uvicorn_task'] = {'build': {'context': '.'},
                                       'volumes': [], 'networks': {}}
    _fake(monkeypatch, config=cfg)
    spec, _ = pwt._service_spec(repo, 'uvicorn_task', wt)
    assert spec['image'] == f'{repo.name.lower()}-uvicorn_task'


def test_run_container_mounts_copy_and_hides_secrets_from_argv(tmp_path, monkeypatch):
    repo, wt, config = _scene(tmp_path, monkeypatch)
    calls, envs, _ = _fake(monkeypatch)
    pwt._run_container('svc-abc', config()['services']['uvicorn_task'],
                       'app_net', wt, ['py_modules'])
    run, kwargs = next(item for item in calls if item[0][:2] == ['docker', 'run'])
    joined = ' '.join(run)
    assert run[1:3] == ['run', '-d'] and run[4] == 'svc-abc'
    assert '-p' in run and '127.0.0.1::8000' in run
    assert f'{wt}:/app' in run and f'{repo}:/app' not in run        # код — из копии
    assert f'{repo}/py_modules:/app/py_modules' in run              # gitlink — из основной
    assert run[run.index('--network') + 1] == 'app_net'
    assert run[run.index('--add-host') + 1] == 'db:10.0.0.5'         # host=addr → host:addr
    assert run[-3:] == ['sh', '-c', 'uvicorn x:app']                 # команда сервиса — как есть
    assert 'p w' not in joined                                       # секрет не в командной строке
    text, mode = envs[0]
    assert 'MULTI' not in text                                       # многострочное — не в env-файл
    assert 'DB_PASS=p w' in text
    assert mode == 0o600                                             # и файл — 600
    env_file = run[run.index('--env-file') + 1]
    assert not os.path.exists(env_file)                              # и файл стёрт после запуска


def test_give_back_chowns_root_files_but_prunes_shared(tmp_path, monkeypatch):
    calls, _, _ = _fake(monkeypatch)
    pwt._give_back('svc-abc', ['py_modules'])
    run, _ = next(item for item in calls if item[0][:2] == ['docker', 'exec'])
    script = run[-1]
    assert run[2] == 'svc-abc'
    assert '-path /app/py_modules -prune' in script          # смонтированное не трогаем
    assert '-user 0' in script and f'chown {os.getuid()}:{os.getgid()}' in script


# ————— ожидание здоровья —————

def test_alive_accepts_any_http_answer(tmp_path, monkeypatch):
    """Под стражей и 401 — живой признак; ждём не 2xx, а сам ответ."""
    monkeypatch.setattr(pwt, 'http_pool_client', _http(fails=1))

    async def fast(_):
        pass

    monkeypatch.setattr(pwt.asyncio, 'sleep', fast)
    assert asyncio.run(pwt._alive('http://127.0.0.1:8013', timeout=5)) == \
        'http://127.0.0.1:8013'


def test_alive_timeout_names_the_base_and_last_error(monkeypatch):
    monkeypatch.setattr(pwt, 'http_pool_client', _http(fails=10 ** 9))
    with pytest.raises(TimeoutError, match='не подала признаков жизни'):
        asyncio.run(pwt._alive('http://127.0.0.1:8013', timeout=0))


def test_published_reads_host_loop_port(monkeypatch):
    calls, _, _ = _fake(monkeypatch, port='0.0.0.0:49001')
    assert pwt._published('svc-abc') == 'http://127.0.0.1:49001'


def test_published_without_port_is_error(monkeypatch):
    _fake(monkeypatch, port='')
    with pytest.raises(ValueError, match='без опубликованного порта'):
        pwt._published('svc-abc')


# ————— up / down —————

def test_up_restarts_existing_service_and_passes_worktree_dir(tmp_path, monkeypatch):
    repo, wt = tmp_path / 'repo', tmp_path / 'wt'
    repo.mkdir()
    wt.mkdir()
    (repo / '.env').write_text('x\n', encoding='utf-8')
    monkeypatch.setattr(pwt, 'project_git', lambda cwd, *args: str(repo / '.git'))
    monkeypatch.setattr(pwt, 'http_pool_client', _http())
    calls, _, _ = _fake(monkeypatch, ps_rows=[_row()])
    base = asyncio.run(pwt.project_worktree_up(str(wt)))
    assert base == 'http://127.0.0.1:8013'
    restart = next(a for a, kw in calls if a[:2] == ['docker', 'compose'] and 'restart' in a)
    assert restart[2] == 'restart' and restart[3] == 'uvicorn_task'
    _, kwargs = next(item for item in calls if item[0] == restart)
    assert kwargs['env'][pwt.PROJECT_WORKTREE_DIR_VAR] == str(wt.resolve())
    assert not any(a[:3] == ['docker', 'compose', 'up'] for a, kw in calls)
    assert (wt / '.env').is_symlink()                        # ссылки проверены до подъёма


def test_up_without_running_service_starts_with_up_dash_d(tmp_path, monkeypatch):
    repo, wt = tmp_path / 'repo', tmp_path / 'wt'
    repo.mkdir()
    wt.mkdir()
    (repo / '.env').write_text('x\n', encoding='utf-8')
    monkeypatch.setattr(pwt, 'project_git', lambda cwd, *args: str(repo / '.git'))
    monkeypatch.setattr(pwt, 'http_pool_client', _http())
    calls, _, _ = _fake(monkeypatch, ps_rows=[], ps_after=[_row()])
    base = asyncio.run(pwt.project_worktree_up(str(wt)))
    assert base == 'http://127.0.0.1:8013'
    up = next(a for a, kw in calls if a[:3] == ['docker', 'compose', 'up'])
    assert up[3:5] == ['-d', 'uvicorn_task']


def test_down_stops_and_removes_the_found_service(tmp_path, monkeypatch):
    repo = tmp_path / 'repo'
    repo.mkdir()
    monkeypatch.setattr(pwt, 'project_git', lambda cwd, *args: str(repo / '.git'))
    calls, _, _ = _fake(monkeypatch, ps_rows=[_row('uvicorn_task-abc')])
    answer = pwt.project_worktree_down('uvicorn_task')
    assert 'uvicorn_task-abc' in answer
    verbs = [a[2] for a, kw in calls if a[:2] == ['docker', 'compose'] and a[2] != 'ps']
    assert verbs == ['stop', 'rm']
    assert all('uvicorn_task-abc' in a for a, kw in calls
               if a[:2] == ['docker', 'compose'] and a[2] != 'ps')


# ————— project_worktree_test: свой сервер, сюита против него, уборка —————

def test_worktree_test_runs_suite_on_own_container(tmp_path, monkeypatch):
    repo, wt, config = _scene(tmp_path, monkeypatch)
    calls, envs, py = _fake(monkeypatch, config=config())
    result = pwt.project_worktree_test(['tests/test_a.py'], str(wt), timeout=2)
    assert result['code'] == 5 and result['base'] == 'http://127.0.0.1:49001'
    assert '5 failed' in result['output']

    run, _ = next(item for item in calls if item[0][:2] == ['docker', 'run'])
    assert f'{wt}:/app' in run and f'{repo}/py_modules:/app/py_modules' in run
    assert 'app-uvicorn_task' in run

    assert py['env']['BASE_URL'] == 'http://127.0.0.1:49001'
    assert py['cwd'] == str(wt)
    assert py['argv'][3] == 'tests/test_a.py' and '-q' in py['argv']
    path_parts = py['env']['PYTHONPATH'].split(os.pathsep)
    assert path_parts[0] == py['shim'] and py['shim_link'] == str(repo / 'py_modules')
    assert str(repo / 'py_modules') in path_parts
    assert not os.path.exists(py['shim'])                           # шим убран

    assert any(a[:3] == ['docker', 'rm', '-f'] and a[3].startswith('uvicorn_task-')
               for a, kw in calls)                            # контейнер снят


def test_worktree_test_cleans_up_when_server_never_wakes(tmp_path, monkeypatch):
    repo, wt, config = _scene(tmp_path, monkeypatch)
    calls, _, _ = _fake(monkeypatch, config=config(), logs='ModuleNotFoundError: x\n')
    monkeypatch.setattr(pwt, 'http_pool_client', _http(fails=10 ** 9))

    async def fast(_):
        pass

    monkeypatch.setattr(pwt.asyncio, 'sleep', fast)
    with pytest.raises(TimeoutError) as err:
        pwt.project_worktree_test(['tests'], str(wt), timeout=0.05)
    assert 'журнал контейнера' in str(err.value)
    assert 'ModuleNotFoundError' in str(err.value)
    assert any(a[:3] == ['docker', 'rm', '-f'] for a, kw in calls)   # и всё равно убрал за собой
