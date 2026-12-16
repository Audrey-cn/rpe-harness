"""Adapter distribution and version-source guards (D5-04)."""
from __future__ import annotations

import json
from pathlib import Path

import yaml

import rpe_harness
from rpe_harness.integrations.hermes_session import prepare_home

ROOT = Path(__file__).resolve().parents[1]
DSH = ROOT / 'integrations' / 'dsh'
HERMES = ROOT / 'integrations' / 'hermes'


def test_hermes_plugin_template_tracks_package_version():
    template = yaml.safe_load((HERMES / 'rpe-harness' / 'plugin.yaml').read_text(encoding='utf-8'))
    assert template['name'] == 'rpe-harness'
    assert template['version'] == rpe_harness.__version__
    assert template['kind'] == 'standalone'
    assert template['provides_tools'] == ['rpe_task']
    assert {
        'on_session_start', 'pre_llm_call', 'post_llm_call', 'on_session_end',
        'on_session_finalize', 'pre_tool_call', 'post_tool_call', 'pre_api_request',
        'post_api_request', 'api_request_error',
    } <= set(template['provides_hooks'])


def test_hermes_session_regenerates_plugin_yaml_from_package_version(tmp_path: Path):
    session_root = tmp_path / 'session'
    home = prepare_home(
        session_root, tmp_path, tmp_path / 'runs.sqlite',
        tool_enabled=False,
        settings={'model': 'test-model', 'provider': 'xiaomi',
                  'base_url': 'https://example.invalid', 'api_key': 'test-key'},
        entry_mode='optional',
    )
    generated = yaml.safe_load((home / 'plugins' / 'rpe-harness' / 'plugin.yaml').read_text(
        encoding='utf-8'))
    assert generated['name'] == 'rpe-harness'
    assert generated['version'] == rpe_harness.__version__
    assert generated['description']
    # The repo template is the manual-copy form; it must never report another version.
    template = yaml.safe_load((HERMES / 'rpe-harness' / 'plugin.yaml').read_text(encoding='utf-8'))
    assert template['version'] == generated['version']
    assert template['description'] == generated['description']


def test_dsh_is_marked_reference_implementation_not_npm():
    package = json.loads((DSH / 'package.json').read_text(encoding='utf-8'))
    assert package['private'] is True
    assert package['version'] == rpe_harness.__version__
    readme = (DSH / 'README.md').read_text(encoding='utf-8')
    assert 'reference implementation' in readme
    assert 'not an npm package' in readme
    assert 'vendor' in readme.lower() and 'clone' in readme.lower()
    assert 'docs/release-boundaries.md' in readme


def test_hermes_readme_documents_template_version_track_and_compatibility():
    readme = (HERMES / 'README.md').read_text(encoding='utf-8')
    zh = (HERMES / 'README.zh-CN.md').read_text(encoding='utf-8')
    for text in (readme, zh):
        assert 'plugin.yaml' in text
        assert 'tests/test_adapter_distribution.py' in text
        assert 'Hermes 1.6' in text
        assert 'docs/release-boundaries.md' in text
    assert 'no independent version track' in readme and 'single distribution artifact' in readme
    assert 'manually copy' in readme
    assert '独立版本轨道' in zh and '单一发行物' in zh and '手工复制' in zh


def test_release_boundaries_document_covers_adapters_and_experiments():
    path = ROOT / 'docs' / 'release-boundaries.md'
    text = path.read_text(encoding='utf-8')
    for needle in (
        'experiments', '2.6', '2.7', '3.0', '私有子包',
        'importlib.resources', 'package data', '单一发行物',
        'integrations/dsh', 'integrations/hermes', 'npm', 'PyPI',
        '版本来源', '发布流程', '张力', '额外成本',
    ):
        assert needle in text, needle
