"""Тесты `mcp_`: чтение, список и удаление конфигураций MCP — в tmp_path, без сети.

Каталог настроек берётся из `DATA_DIR`/`MCP_DIR`: подставляем tmp_path, боевой
`data/mcp` не трогаем. Ошибки чтения проверяем молчаливые — модуль их гасит в
журнал и отдаёт пустоту, журнал подменяем приёмником.
"""
import json
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import mcp_` спотыкается
# о соседний `mcp_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest
from pydantic import ValidationError

import mcp_.mcp_ as mod
from mcp_.mcp_ import (McpConfig, McpTool, McpToolInputSchema,
                       McpToolInputSchemaProperty, mcp_config_delete,
                       mcp_config_get, mcp_config_list_get, mcp_config_save,
                       mcp_config_tools_json_get)


@pytest.fixture
def mcp_dir(tmp_path, monkeypatch):
    """Каталог настроек — `<tmp>/mcp`: боевой `data/mcp` тестам не виден."""
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setenv('MCP_DIR', 'mcp')
    mcp_dir = tmp_path / 'mcp'
    mcp_dir.mkdir(parents=True, exist_ok=True)
    return mcp_dir


# ————— список конфигураций —————

def test_list_gets_json_names_without_extension(mcp_dir):
    """Имена — файлы `.json` без расширения; мусор и подкаталоги не в счёт."""
    for name in ('phone.json', 'comfy.json', 'notes.txt', 'draft.json.bak', 'cache.jsonx'):
        (mcp_dir / name).write_text('{}', encoding='utf-8')
    (mcp_dir / 'drafts').mkdir()  # подкаталог — не конфигурация

    assert sorted(mcp_config_list_get()) == ['comfy', 'phone']


def test_list_empty_when_dir_absent(tmp_path, monkeypatch):
    """Каталога настроек нет — пустой список, а не FileNotFoundError."""
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setenv('MCP_DIR', 'нет-такого')

    assert mcp_config_list_get() == []


def test_filename_is_dir_plus_name_with_json(mcp_dir):
    """Файл конфига — каталог настроек + имя + `.json` (и всё, путь от него)."""
    assert mod._mcp_config_filename('phone') == str(mcp_dir / 'phone.json')


# ————— чтение конфигурации —————

def test_get_reads_and_types_full_config(mcp_dir):
    """Полный конфиг читается в `McpConfig`; вложенные tools и схемы — типизированы."""
    (mcp_dir / 'phone.json').write_text(
        '{"title": "Phone", "cmd": "python", "args": ["-m", "mcp_phone"],'
        ' "status": "on", "env": ["PHONE_KEY"], "tools": ['
        '  {"name": "shot", "description": "снимок экрана",'
        '   "inputSchema": {"type": "object",'
        '                   "properties": {"w": {"type": "integer", "description": "ширина"}},'
        '                   "required": ["w"], "additionalProperties": true}}]}',
        encoding='utf-8')

    cfg = mcp_config_get('phone')

    assert (cfg.title, cfg.cmd, cfg.status) == ('Phone', 'python', 'on')
    assert cfg.args == ['-m', 'mcp_phone'] and cfg.env == ['PHONE_KEY']
    [tool] = cfg.tools
    assert isinstance(tool, McpTool) and tool.name == 'shot'
    schema = tool.inputSchema
    assert isinstance(schema, McpToolInputSchema) and schema.required == ['w']
    assert schema.additionalProperties is True
    assert isinstance(schema.properties['w'], McpToolInputSchemaProperty)
    assert schema.properties['w'].type == 'integer'


def test_get_none_when_file_absent(mcp_dir):
    assert mcp_config_get('nope') is None


def test_get_broken_json_logs_and_returns_none(mcp_dir, monkeypatch):
    """Битый JSON — `None` и строчка в журнал: файл существует, но сломан."""
    logs = []
    monkeypatch.setattr(mod, 'logger_info', lambda msg='', **kw: logs.append(str(msg)))
    (mcp_dir / 'broken.json').write_text('это не json', encoding='utf-8')

    assert mcp_config_get('broken') is None
    assert any('Ошибка при чтении' in line for line in logs)


def test_get_bad_shape_returns_none(mcp_dir, monkeypatch):
    """Валидный JSON без обязательных полей — тоже `None`, а не наполовину конфиг."""
    monkeypatch.setattr(mod, 'logger_info', lambda msg='', **kw: None)
    (mcp_dir / 'half.json').write_text('{"title": "x"}', encoding='utf-8')

    assert mcp_config_get('half') is None


# ————— сырые инструменты —————

def test_tools_json_keeps_unknown_fields(mcp_dir):
    """Сырой отдаёт инструменты как записаны — с полями, которых нет в `McpTool`."""
    tools = [{'name': 'shot', 'description': 'снимок', 'x-annotations': {'risk': 'low'}}]
    (mcp_dir / 'phone.json').write_text(
        json.dumps({'title': 'Phone', 'cmd': 'python', 'args': [], 'status': 'on',
                    'env': [], 'tools': tools}, ensure_ascii=False), encoding='utf-8')

    assert mcp_config_tools_json_get('phone') == tools
    # тот же файл через разбор: лишнее теряется — для этого у функции и есть пара
    cfg = mcp_config_get('phone')
    assert not hasattr(cfg.tools[0], 'x-annotations')


def test_tools_json_empty_on_any_miss(mcp_dir, monkeypatch):
    """Нет файла, нет ключа tools, файл битый — всегда пустой список без исключений."""
    monkeypatch.setattr(mod, 'logger_info', lambda msg='', **kw: None)
    assert mcp_config_tools_json_get('nope') == []

    (mcp_dir / 'notools.json').write_text('{"cmd": "python"}', encoding='utf-8')
    assert mcp_config_tools_json_get('notools') == []

    (mcp_dir / 'broken.json').write_text('{oops', encoding='utf-8')
    assert mcp_config_tools_json_get('broken') == []


# ————— удаление —————

def test_delete_removes_file(mcp_dir):
    (mcp_dir / 'phone.json').write_text('{}', encoding='utf-8')

    mcp_config_delete('phone')

    assert not (mcp_dir / 'phone.json').exists()


def test_delete_missing_is_quiet(mcp_dir):
    """Удаление несуществующего — `None` без исключения: идемпотентно."""
    assert mcp_config_delete('nope') is None


# ————— сохранение —————

def test_save_creates_missing_config_dir(tmp_path, monkeypatch):
    """Каталога настроек ещё нет — сохранение заводит его вместе с родителем."""
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setenv('MCP_DIR', 'data/mcp')
    monkeypatch.setattr(mod, 'logger_info', lambda msg='', **kw: None)

    mcp_config_save('phone', _cfg())

    assert (tmp_path / 'data/mcp').is_dir()


@pytest.mark.xfail(strict=True, reason='BUG: mcp_config_save открывает файл и лишь потом '
                                       'зовёт dataclasses.asdict — на pydantic-модели он '
                                       'бросает TypeError, и вместо конфига остаётся 0-байтный файл')
def test_save_then_read_gives_same_config(mcp_dir, monkeypatch):
    """Сохранённый конфиг читается обратно — круг save → get обязан замкнуться."""
    monkeypatch.setattr(mod, 'logger_info', lambda msg='', **kw: None)

    mcp_config_save('phone', _cfg())

    got = mcp_config_get('phone')
    assert got is not None, 'файл сохранён пустым: asdict не умеет разбирать pydantic-модель'
    assert got.title == 'Телефон' and got.env == ['PHONE_KEY']
    assert got.tools[0].name == 'shot'


# ————— схемы по умолчанию —————

def test_schema_defaults_are_per_instance():
    """default_factory, а не общий словарь: right-свойства одного конфига не лезут в другой."""
    first, second = McpTool(name='a', description='d'), McpTool(name='b', description='d')

    first.inputSchema.properties['w'] = McpToolInputSchemaProperty()
    first.inputSchema.required.append('w')

    assert second.inputSchema.properties == {} and second.inputSchema.required == []
    assert second.inputSchema.type == 'object'
    assert second.inputSchema.additionalProperties is False


def test_config_requires_core_fields():
    """Без title/cmd/args/status/env конфиг не собирается — поля не самопроверяющиеся."""
    with pytest.raises(ValidationError):
        McpConfig(title='t')


# ————— помощники —————

def _cfg() -> McpConfig:
    return McpConfig(title='Телефон', cmd='python', args=['-m', 'mcp_phone'],
                     status='on', env=['PHONE_KEY'],
                     tools=[McpTool(name='shot', description='снимок экрана')])
