"""`project_probe_ssh_test`: `ssh_x` подставлен — проверяется скрипт, упаковка кода и хвост ошибки.

Сам ssh/docker на чужой машине здесь не нужны: важны решения модуля — код едет
значением `DSH_CODE` (в скрипте его нет), тело с `await` оборачивается тем же
правилом, что у `project_probe`, имя контейнера в скрипте экранировано, код с `$`
на начале не разбирается как ссылка окружения, а чужий код возврата — `RuntimeError`
с хвостом stderr.
"""
import pytest

import project_.project_probe_ssh as mod


def _ssh(monkeypatch, rc=0, out='ok\n', err=''):
    """`ssh_x` — двойник с записью вызовов; возврат — список (target, script, args)."""
    seen = []

    def ssh_x(target, script, *, container='', args=None, **kw):
        seen.append((target, script, args))
        return {'code': rc, 'output': out, 'error': err}

    monkeypatch.setattr(mod, 'ssh_x', ssh_x)
    return seen


# ————— упаковка и доставка кода —————

def test_plain_code_delivered_as_value_not_in_script(tmp_path, monkeypatch):
    seen = _ssh(monkeypatch)
    answer = mod.project_probe_ssh('print(1)', 'host')
    target, script, args = seen[0]
    assert answer == 'ok\n' and target == 'host'
    assert args == {'DSH_CODE': 'print(1)'}
    joined = '\n'.join(script)
    assert 'print(1)' not in joined                           # код — только значением
    assert 'printf %s "$DSH_CODE" > "$TMP"' in joined
    assert 'rm -f "$TMP"' in joined and 'exit $rc' in joined  # временный файл убран


def test_await_body_is_wrapped_in_coroutine(tmp_path, monkeypatch):
    seen = _ssh(monkeypatch)
    mod.project_probe_ssh('x = await f()', 'host')
    code = seen[0][2]['DSH_CODE']
    assert 'async def _main():\n    x = await f()' in code
    assert 'asyncio.run(_main())' in code


def test_code_dollar_on_start_is_not_an_environment_reference():
    assert mod._dollar('$HOME/x') == '\n$HOME/x'              # перевод строки python безразличен
    assert mod._dollar('print(1)') == 'print(1)'


def test_wrap_leaves_plain_code_alone():
    assert mod._wrap('print(1)') == 'print(1)'
    assert mod._wrap('') == ''


# ————— скрипт поиска контейнера —————

def test_container_name_is_quoted_in_the_script(tmp_path, monkeypatch):
    seen = _ssh(monkeypatch)
    mod.project_probe_ssh('print(1)', 'host', container='evil;rm -rf /')
    joined = '\n'.join(seen[0][1])
    assert "'evil;rm -rf /'" in joined                        # shlex, а не вставка в оболочку
    assert 'grep -m1 --' in joined                            # и по подстроке среди поднятых


def test_lookup_falls_from_exact_name_to_substring(tmp_path, monkeypatch):
    seen = _ssh(monkeypatch)
    mod.project_probe_ssh('print(1)', 'host', container='uvicorn')
    joined = '\n'.join(seen[0][1])
    assert 'docker inspect -f "{{.Name}}" uvicorn' in joined  # точное имя — сначала
    assert 'docker ps --format "{{.Names}}"' in joined        # нет его — подстрока
    assert 'exit 3' in joined                                 # ни там ни там — слово в stderr


# ————— чужий код возврата —————

def test_nonzero_remote_code_raises_with_stderr_tail(tmp_path, monkeypatch):
    _ssh(monkeypatch, rc=3, err='контейнер не поднят')
    with pytest.raises(RuntimeError, match='прод ответил 3'):
        mod.project_probe_ssh('print(1)', 'host')


def test_stderr_tail_is_capped_at_500_chars(tmp_path, monkeypatch):
    _ssh(monkeypatch, rc=1, err='E' * 2000)
    with pytest.raises(RuntimeError) as err:
        mod.project_probe_ssh('print(1)', 'host')
    assert 'E' * 500 in str(err.value) and 'E' * 501 not in str(err.value)


def test_error_falls_back_to_output_when_stderr_empty(tmp_path, monkeypatch):
    _ssh(monkeypatch, rc=7, out='что-то на stdout', err='')
    with pytest.raises(RuntimeError, match='что-то на stdout'):
        mod.project_probe_ssh('print(1)', 'host')
