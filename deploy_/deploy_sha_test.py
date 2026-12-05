"""Тесты `deploy_sha`: выкладка на surge и сверка sha256 — офлайн.

`npx surge` и `httpx` подставлены: проверяется решение «то ли легло, то ли отдаётся»,
а не Surge. Файлы — только внутри `tmp_path`, сеть не трогается.
"""
import hashlib
import subprocess
import types

import httpx

import deploy_.deploy_sha as sha_mod
from deploy_.deploy_sha import deploy_sha_push


# ————— сверка хешей —————

def test_push_all_files_match_is_ok(tmp_path, monkeypatch):
    """Всё выложенное отдаётся байт в байт — `ok`, ошибок нет, файлы перечислены путями от каталога."""
    site = _site(tmp_path, {'index.html': b'abc', 'sub/app.js': b'xyz'})
    _stub(monkeypatch, served=lambda rel: (site / rel).read_bytes())

    res = deploy_sha_push(str(site), 'map.surge.sh')
    assert res['ok'] is True and res['error'] == ''
    assert {one['file'] for one in res['files']} == {'index.html', 'sub/app.js'}
    assert all(one['match'] and one['local'] == _sha((site / one['file']).read_bytes())
               for one in res['files'])


def test_push_flags_stale_file_by_name(tmp_path, monkeypatch):
    """«Выложил, а отдаётся старое» — главное, ради чего модуль: несовпадении названо файлом."""
    site = _site(tmp_path, {'index.html': b'abc', 'app.js': b'xyz'})
    _stub(monkeypatch, served=lambda rel: (site / rel).read_bytes() if rel != 'index.html' else b'old bytes')

    res = deploy_sha_push(str(site), 'map.surge.sh')
    assert res['ok'] is False and 'не совпало: index.html' == res['error']
    by_name = {one['file']: one for one in res['files']}
    assert by_name['index.html']['match'] is False and by_name['app.js']['match'] is True


def test_push_records_http_status_on_missing_file(tmp_path, monkeypatch):
    """Отдаётся 404 — хеш пустой, код записан, файл числится несовпавшим, а не пропущенным."""
    site = _site(tmp_path, {'index.html': b'abc'})
    _stub(monkeypatch, status=404)

    res = deploy_sha_push(str(site), 'map.surge.sh')
    [entry] = res['files']
    assert entry['status'] == 404 and entry['served'] == '' and entry['match'] is False
    assert res['ok'] is False


def test_push_network_failure_is_status_zero(tmp_path, monkeypatch):
    """Сеть легла — статус 0 и несовпадение, а не исключение наружу: оператор получит список."""
    site = _site(tmp_path, {'index.html': b'abc'})
    _stub(monkeypatch, boom=httpx.ConnectError('no route'))

    res = deploy_sha_push(str(site), 'map.surge.sh')
    assert res['files'][0]['status'] == 0 and res['ok'] is False


def test_push_of_empty_dir_is_not_ok(tmp_path, monkeypatch):
    """Пустой каталог — сверять нечего: `ok` ложь, молчаливое «успех» исключено."""
    _stub(monkeypatch, served=lambda rel: b'')
    res = deploy_sha_push(str(tmp_path / 'empty'), 'map.surge.sh')
    assert res['ok'] is False and res['files'] == []


# ————— запуск surge —————

def test_push_surge_failure_short_circuits_verification(tmp_path, monkeypatch):
    """Surge вернул ненулевой код — никакого сравнения: вывод хвостом, ошибка словами."""
    site = _site(tmp_path, {'index.html': b'abc'})
    _stub(monkeypatch, surge_rc=1, surge_out='push failed' + '!' * 400)

    res = deploy_sha_push(str(site), 'map.surge.sh')
    assert res['ok'] is False and res['files'] == []
    assert res['error'] == 'surge вернул 1' and res['pushed'].endswith('!!!!')


def test_push_surge_absent_is_named_error(tmp_path, monkeypatch):
    """Нет `npx` в системе — это тоже честная ошибка с именем проблемы, а не падение."""
    site = _site(tmp_path, {'index.html': b'abc'})
    _stub(monkeypatch, surge_raises=FileNotFoundError('npx'))

    res = deploy_sha_push(str(site), 'map.surge.sh')
    assert res['ok'] is False and res['error'] == 'FileNotFoundError'


def test_push_uses_gzip_aware_request_to_host(tmp_path, monkeypatch):
    """Surge отдаёт gzip'ом: качать обязаны с `Accept-Encoding` и по адресу `https://хост/путь`."""
    seen = []
    site = _site(tmp_path, {'sub/app.js': b'xyz'})
    _stub(monkeypatch, served=lambda rel: (site / rel).read_bytes(), spy=seen)

    deploy_sha_push(str(site), 'map.surge.sh')
    [(url, headers)] = seen
    assert url == 'https://map.surge.sh/sub/app.js'
    assert headers['Accept-Encoding'] == 'gzip, deflate'


def test_push_npm_cache_lives_next_to_directory(tmp_path, monkeypatch):
    """Обход npm-кэша — своим каталогом рядом с выкладываемым, а не трогая глобальный."""
    site = _site(tmp_path, {'index.html': b'abc'})
    envs = []
    _stub(monkeypatch, served=lambda rel: (site / rel).read_bytes(), env_spy=envs)

    deploy_sha_push(str(site), 'map.surge.sh')
    assert envs[0]['npm_config_cache'] == str(tmp_path / '.npmcache')
    assert (tmp_path / '.npmcache').is_dir()


# ————— подставные —————

def _site(tmp_path, files):
    """Каталог выкладки в `tmp_path`: {путь_от_каталога: байты}."""
    site = tmp_path / 'site'
    for rel, data in files.items():
        full = site / rel
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(data)
    (tmp_path / 'empty').mkdir(exist_ok=True)
    return site


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _stub(monkeypatch, served=None, surge_rc=0, surge_out='pushed', surge_raises=None,
          status=200, boom=None, spy=None, env_spy=None):
    """Surge и HTTP вместе: команда выкладки — поддельная, отдача файлов — из `served`/`status`."""
    def fake_run(args, **kw):
        if surge_raises:
            raise surge_raises
        if env_spy is not None:
            env_spy.append(kw.get('env', {}))
        return types.SimpleNamespace(returncode=surge_rc, stdout=surge_out, stderr='')

    def fake_get(url, **kw):
        if spy is not None:
            spy.append((url, kw.get('headers')))
        if boom:
            raise boom
        if served is None:
            return types.SimpleNamespace(status_code=status, content=b'')
        rel = url.partition('://')[2].partition('/')[2]      # https://host/путь → путь
        return types.SimpleNamespace(status_code=status, content=served(rel))

    monkeypatch.setattr(sha_mod, 'subprocess', types.SimpleNamespace(
        run=fake_run, TimeoutExpired=subprocess.TimeoutExpired))
    monkeypatch.setattr(sha_mod, 'httpx', types.SimpleNamespace(
        get=fake_get, HTTPError=httpx.HTTPError))
