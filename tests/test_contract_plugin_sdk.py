"""ContractPlugin SDK author-guide contract tests (D5-01/D5-03)."""
from __future__ import annotations

from pathlib import Path

import pytest

from rpe_harness import contract_sdk
from rpe_harness.capability_catalog import build_catalog
from rpe_harness.contract_sdk import (
    DEFAULT_REGISTRY,
    ContractPlugin,
    ContractRegistry,
    MissingContractOption,
    PluginExecutionPlan,
    UnsupportedContractOption,
)
from rpe_harness.contract_testing import FakeContractHost
from rpe_harness.host_api import HostAPI
from rpe_harness.intent import interpret_intent
from rpe_harness.mcp_server import StdioMCPServer
from rpe_harness.proposal import _rows as review_rows

ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / 'docs' / 'contract-plugin-sdk.md'


def _upper_plugin(capability='acme.test-upper', *, contract_version=1, option_keys=(),
                  option_schema=None, validate_options=None, execute=None, verify=None,
                  description='Uppercase UTF-8 text for SDK contract tests'):
    return ContractPlugin(
        capability=capability,
        executor_id=f'plugin/{capability}',
        input_formats=('txt',),
        contract_version=contract_version,
        option_keys=option_keys,
        option_schema=option_schema,
        validate_options=validate_options or (lambda options, raw: {}),
        execute=execute or (lambda plan, raw: (raw.upper(), {'length': len(raw)})),
        verify=verify or (lambda plan, raw, staged: {
            'passed': staged == raw.upper(),
            'checks': {'matches_upper': staged == raw.upper()},
        }),
        description=description,
    )


# ------------------------------------------------------------ FakeContractHost

def test_fake_host_publishes_verified_output_and_cleans_staging(tmp_path: Path):
    host = FakeContractHost(tmp_path, _upper_plugin())
    result = host.run('acme.test-upper', b'hello\n')
    assert result.passed is True and result.published is True
    assert result.output_path.read_bytes() == b'HELLO\n'
    assert result.metrics == {'length': 6}
    assert result.verification['passed'] is True
    assert result.verification['checks'] == {'matches_upper': True}
    assert result.plan.capability == 'acme.test-upper'
    assert (tmp_path / 'input.txt').read_bytes() == b'hello\n'
    assert not list(tmp_path.glob('.rpe-*'))


def test_fake_host_oracle_rejection_leaves_no_output_and_cleans_staging(tmp_path: Path):
    def corrupt(plan, raw):
        return b'CORRUPTED', {}

    def oracle(plan, raw, staged):
        return {'passed': staged == raw.upper(), 'checks': {'matches_upper': staged == raw.upper()}}

    host = FakeContractHost(tmp_path, _upper_plugin(execute=corrupt, verify=oracle))
    result = host.run('acme.test-upper', b'hello\n')
    assert result.passed is False and result.published is False
    assert result.staged_bytes == b'CORRUPTED'
    assert not result.output_path.exists()
    assert not list(tmp_path.glob('.rpe-*'))


@pytest.mark.parametrize('value', [1, 'true', None, 0, 1.0])
def test_verify_passes_only_when_passed_is_literally_true(tmp_path: Path, value):
    plugin = _upper_plugin(verify=lambda plan, raw, staged: {'passed': value})
    host = FakeContractHost(tmp_path, plugin)
    result = host.run('acme.test-upper', b'hello\n')
    assert result.passed is False and result.published is False
    assert result.verification['passed'] is False
    assert not result.output_path.exists()


def test_fake_host_admission_errors_raise_value_error(tmp_path: Path):
    def validate(options, raw):
        if 'mode' not in options:
            raise MissingContractOption('mode')
        if options['mode'] != 'upper':
            raise UnsupportedContractOption('mode must be upper')
        if not isinstance(options.get('extra', {}), dict):
            raise ValueError('extra must be an object')
        return {'mode': 'upper'}

    host = FakeContractHost(tmp_path, _upper_plugin(validate_options=validate))
    with pytest.raises(MissingContractOption) as raised:
        host.run('acme.test-upper', b'x\n')
    assert raised.value.field == 'mode'
    with pytest.raises(UnsupportedContractOption):
        host.run('acme.test-upper', b'x\n', options={'mode': 'lower'})
    with pytest.raises(ValueError, match='extra must be an object'):
        host.run('acme.test-upper', b'x\n', options={'mode': 'upper', 'extra': []})
    with pytest.raises(ValueError, match='unregistered contract capability'):
        host.run('acme.missing', b'x\n')


def test_validate_options_must_return_a_dict(tmp_path: Path):
    host = FakeContractHost(tmp_path, _upper_plugin(validate_options=lambda options, raw: None))
    with pytest.raises(ValueError, match='validate_options must return a dict'):
        host.run('acme.test-upper', b'x\n')


def test_validate_option_error_classes_map_to_needs_context_and_unsupported(tmp_path: Path):
    def validate(options, raw):
        if 'operator' not in options:
            raise MissingContractOption('operator')
        if options['operator'] == 'median':
            raise UnsupportedContractOption('median is unsupported')
        return {'operator': options['operator']}

    plugin = _upper_plugin(capability='acme.error-map', validate_options=validate)
    DEFAULT_REGISTRY.register(plugin)
    try:
        (tmp_path / 'in.txt').write_bytes(b'1\n2\n')
        catalog = build_catalog()
        base = {'goal': 'test', 'capability': 'acme.error-map', 'constraints': []}
        kwargs = {'catalog': catalog, 'workspace': tmp_path, 'session_id': 'sdk-session',
                  'source_ref': 'sdk-source'}
        missing = interpret_intent({**base, 'execution': {
            'input_path': 'in.txt', 'output_path': 'out.txt'}}, **kwargs)
        assert missing['status'] == 'needs_context'
        assert missing['missing'] == ['execution.operator']
        unsupported = interpret_intent({**base, 'execution': {
            'input_path': 'in.txt', 'output_path': 'out.txt', 'operator': 'median'}}, **kwargs)
        assert unsupported['status'] == 'unsupported'
        ready = interpret_intent({**base, 'execution': {
            'input_path': 'in.txt', 'output_path': 'out.txt', 'operator': 'count'}}, **kwargs)
        assert ready['status'] == 'ready', ready
        assert ready['request']['execution']['operator'] == 'count'
    finally:
        DEFAULT_REGISTRY.unregister('acme.error-map')


def test_contract_plugin_validation_and_revisions():
    with pytest.raises(ValueError, match='capability'):
        _upper_plugin(capability='Bad-Name')
    with pytest.raises(ValueError, match='executor_id'):
        ContractPlugin(capability='acme.empty-exec', executor_id=' ', input_formats=('txt',),
                       validate_options=lambda o, r: {}, execute=lambda p, r: (b'', {}),
                       verify=lambda p, r, s: {'passed': True})
    with pytest.raises(ValueError, match='input_formats'):
        ContractPlugin(capability='acme.no-formats', executor_id='x', input_formats=(),
                       validate_options=lambda o, r: {}, execute=lambda p, r: (b'', {}),
                       verify=lambda p, r, s: {'passed': True})
    for bad_version in (0, -1, True, '1'):
        with pytest.raises(ValueError, match='contract_version'):
            _upper_plugin(contract_version=bad_version)
    with pytest.raises(ValueError, match='option_keys'):
        _upper_plugin(option_keys=('bad-key',))
    with pytest.raises(ValueError, match='option_keys'):
        _upper_plugin(option_keys=('mode', 'mode'))
    plugin = _upper_plugin()
    assert len(plugin.executor_revision) == 64 and len(plugin.verifier_revision) == 64
    explicit = ContractPlugin(
        capability='acme.explicit-rev', executor_id='plugin/explicit', input_formats=('txt',),
        validate_options=lambda o, r: {}, execute=lambda p, r: (b'', {}),
        verify=lambda p, r, s: {'passed': True},
        executor_revision='a' * 64, verifier_revision='b' * 64)
    assert explicit.executor_revision == 'a' * 64 and explicit.verifier_revision == 'b' * 64
    registry = ContractRegistry()
    registry.register(plugin)
    with pytest.raises(ValueError, match='already registered'):
        registry.register(_upper_plugin())
    registry.register(_upper_plugin(description='replacement'), replace=True)
    assert registry.get(plugin.capability).description == 'replacement'


@pytest.mark.parametrize('capability', ['tabular.deduplicate', 'json.normalize', 'xlsx.inspect'])
def test_reserved_builtin_capabilities_cannot_be_registered(capability):
    with pytest.raises(ValueError, match='reserved'):
        ContractRegistry().register(_upper_plugin(capability=capability))


def test_contract_version_defaults_and_mismatch_rejection(tmp_path: Path):
    plugin = _upper_plugin(capability='acme.v2', contract_version=2)
    registry = ContractRegistry()
    registry.register(plugin)
    source = tmp_path / 'in.txt'
    source.write_bytes(b'hi')
    request = {
        'schema_version': 2, 'event_id': 'evt', 'capability': 'acme.v2',
        'goal': 'test', 'execution': {'input_path': str(source),
                                      'output_path': str(tmp_path / 'out.txt')},
    }
    plan = registry.plan_from_request(request)
    assert plan.contract_version == 2
    assert plugin.metadata()['contract_version'] == 2
    with pytest.raises(ValueError, match='contract_version does not match'):
        registry.plan_from_request({**request, 'contract_version': 1})
    with pytest.raises(ValueError, match='schema_version=2'):
        registry.plan_from_request({**request, 'schema_version': 1})
    with pytest.raises(ValueError, match='schema_version=2'):
        registry.plan_from_request({**request, 'unexpected': True})


def test_entry_points_accept_instance_or_callable_and_record_errors(monkeypatch):
    plugin = _upper_plugin(capability='acme.from-entry')
    calls = []

    def factory():
        calls.append('called')
        return plugin

    class EntryPoint:
        def __init__(self, name, loader):
            self.name = name
            self._loader = loader

        def load(self):
            return self._loader()

    def broken():
        raise RuntimeError('import exploded')

    entries = [
        EntryPoint('callable', factory),
        EntryPoint('not-a-plugin', lambda: object()),
        EntryPoint('broken-import', broken),
    ]
    monkeypatch.setattr(contract_sdk, 'entry_points', lambda group: entries)
    registry = ContractRegistry()
    assert registry.load_entry_points() == ['acme.from-entry']
    assert calls == ['called']
    assert registry.get('acme.from-entry') is plugin
    errors = {item['entry_point']: item['error'] for item in registry.load_errors}
    assert errors['not-a-plugin'] == 'TypeError: entry point did not return a ContractPlugin'
    assert errors['broken-import'] == 'RuntimeError: import exploded'
    # Loading happens once per registry; later lookups do not re-run entry points.
    assert registry.load_entry_points() == []


# ----------------------------------------------- capabilities / MCP metadata

def test_contract_plugin_metadata_reaches_capabilities_and_mcp(tmp_path: Path):
    plain = _upper_plugin(capability='acme.plain')
    optioned = _upper_plugin(capability='acme.optioned', option_keys=('mode',))
    DEFAULT_REGISTRY.register(plain)
    DEFAULT_REGISTRY.register(optioned)
    try:
        caps = HostAPI.capabilities(db_path=str(tmp_path / 'runs.sqlite'))
        assert caps['plugin_load_errors'] == []
        plain_meta = caps['contract_metadata']['acme.plain']
        assert plain_meta == {
            'capability': 'acme.plain',
            'entry_id': 'acme.plain/v1',
            'contract_version': 1,
            'description': 'Uppercase UTF-8 text for SDK contract tests',
            'input_formats': ['txt'],
            'required_execution': ['input_path', 'output_path'],
            'execution_fields': ['input_path', 'output_path'],
            'option_keys': [],
            'constraints': ['preserve_order', 'preserve_original'],
            'platform_requirements': {'platforms': ['darwin', 'linux', 'win32'], 'sandbox': None},
            'schema_status': 'available',
        }
        assert caps['contract_schemas']['acme.plain'] == {
            'type': 'object', 'additionalProperties': True,
            'required': ['input_path', 'output_path'],
            'properties': {
                'input_path': {'type': 'string', 'minLength': 1,
                               'description': 'Workspace-relative or absolute input path.'},
                'output_path': {'type': 'string', 'minLength': 1,
                                'description': 'New workspace-relative or absolute output path.'},
            },
        }
        assert caps['contract_readiness']['acme.plain'] == {'status': 'ready'}
        optioned_meta = caps['contract_metadata']['acme.optioned']
        assert optioned_meta['option_keys'] == ['mode']
        assert optioned_meta['execution_fields'] == ['input_path', 'output_path', 'mode']
        assert optioned_meta['required_execution'] == ['input_path', 'output_path']
        assert optioned_meta['schema_status'] == 'schema_pending'
        assert caps['contract_schemas']['acme.optioned'] is None
        assert caps['contract_readiness']['acme.optioned'] == {
            'status': 'schema_pending', 'reason': 'schema_unavailable'}

        server = StdioMCPServer(db_path=tmp_path / 'mcp.sqlite', owner='alice',
                                workspace=tmp_path)
        listed = server.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        draft = next(tool for tool in listed['result']['tools']
                     if tool['name'] == 'rpe_start_task')['inputSchema']['properties']['draft']
        branches = {branch['properties']['capability']['const']: branch
                    for branch in draft['oneOf']}
        assert 'acme.plain' in branches and 'acme.optioned' not in branches
        assert branches['acme.plain']['properties']['execution'] == caps['contract_schemas']['acme.plain']
        assert 'acme.plain' in draft['properties']['capability']['enum']
        assert 'acme.optioned' not in draft['properties']['capability']['enum']

        called = server.handle_message({
            'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
            'params': {'name': 'rpe_capabilities', 'arguments': {}}})
        payload = called['result']['structuredContent']
        assert payload['contract_metadata']['acme.plain'] == plain_meta
        assert payload['contract_metadata']['acme.optioned'] == optioned_meta
        assert payload['contract_schemas']['acme.optioned'] is None
        assert payload['plugin_load_errors'] == []
    finally:
        DEFAULT_REGISTRY.unregister('acme.plain')
        DEFAULT_REGISTRY.unregister('acme.optioned')


# --------------------------------------------------------- draft coverage rules

def test_option_schema_plugin_is_ready_and_exports_schema(tmp_path: Path):
    def validate(options, raw):
        if 'mode' not in options:
            raise MissingContractOption('mode')
        if options['mode'] not in ('fast', 'safe'):
            raise UnsupportedContractOption('mode must be fast or safe')
        return {'mode': options['mode']}

    plugin = _upper_plugin(capability='acme.schema-ready', validate_options=validate,
                           option_schema={
                               'required': ['mode'],
                               'properties': {'mode': {'type': 'string',
                                                       'enum': ['fast', 'safe']}},
                           })
    assert plugin.option_keys == ('mode',)
    DEFAULT_REGISTRY.register(plugin)
    try:
        caps = HostAPI.capabilities(db_path=str(tmp_path / 'runs.sqlite'))
        meta = caps['contract_metadata']['acme.schema-ready']
        assert meta['option_keys'] == ['mode']
        assert meta['required_execution'] == ['input_path', 'output_path', 'mode']
        assert meta['execution_fields'] == ['input_path', 'output_path', 'mode']
        assert meta['schema_status'] == 'available'
        schema = caps['contract_schemas']['acme.schema-ready']
        assert schema['required'] == ['input_path', 'output_path', 'mode']
        assert schema['additionalProperties'] is False
        assert schema['properties']['mode']['enum'] == ['fast', 'safe']
        assert caps['contract_readiness']['acme.schema-ready'] == {'status': 'ready'}

        server = StdioMCPServer(db_path=tmp_path / 'mcp.sqlite', owner='alice',
                                workspace=tmp_path)
        listed = server.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        draft = next(tool for tool in listed['result']['tools']
                     if tool['name'] == 'rpe_start_task')['inputSchema']['properties']['draft']
        branch = next(b for b in draft['oneOf']
                      if b['properties']['capability']['const'] == 'acme.schema-ready')
        assert branch['properties']['execution'] == schema

        (tmp_path / 'in.txt').write_bytes(b'x\n')
        kwargs = {'catalog': build_catalog(), 'workspace': tmp_path,
                  'session_id': 'schema-session', 'source_ref': 'schema-source'}
        base = {'goal': 'test', 'capability': 'acme.schema-ready', 'constraints': []}
        missing = interpret_intent({**base, 'execution': {
            'input_path': 'in.txt', 'output_path': 'out.txt'}}, **kwargs)
        assert missing['status'] == 'needs_context'
        assert 'execution.mode' in missing['missing']
        ready = interpret_intent({**base, 'execution': {
            'input_path': 'in.txt', 'output_path': 'out.txt', 'mode': 'safe'}}, **kwargs)
        assert ready['status'] == 'ready', ready
    finally:
        DEFAULT_REGISTRY.unregister('acme.schema-ready')


def test_option_schema_validation_rejects_bad_shapes():
    base = dict(capability='acme.bad-schema', executor_id='plugin/bad',
                input_formats=('txt',), validate_options=lambda o, r: {},
                execute=lambda p, r: (b'', {}), verify=lambda p, r, s: {'passed': True})
    for schema in (
        {},
        {'properties': {}},
        {'properties': [], 'required': []},
        {'properties': {'mode': 'string'}},
        {'properties': {'input_path': {'type': 'string'}}},
        {'properties': {'bad-key': {'type': 'string'}}},
        {'properties': {'mode': {'type': 'string'}}, 'required': ['missing']},
        {'properties': {'mode': {'type': 'string'}}, 'required': 'mode'},
        {'properties': {'mode': {'type': 'string'}}, 'extra': True},
        {'properties': {'mode': {'type': 'string'}, 'required': ['mode']}},
        {'properties': {'mode': {'type': 'string'}}, 'required': ['mode', 'mode']},
        {'properties': {'mode': {'type': 'string', 'x': float('nan')}}},
    ):
        with pytest.raises(ValueError, match='option_schema'):
            ContractPlugin(**base, option_schema=schema)
    with pytest.raises(ValueError, match='option_keys must match option_schema'):
        ContractPlugin(**base, option_keys=('other',),
                       option_schema={'properties': {'mode': {'type': 'string'}}})
    with pytest.raises(ValueError, match='option_keys'):
        ContractPlugin(**base, option_schema={'properties': {'mode': {'type': 'string'}}},
                       option_keys=['mode'])


def test_author_guide_draft_example_passes_review_rows():
    raw = ('Please uppercase the whole file notes.txt into notes.upper.txt with case=upper '
           'and keep the original file unchanged.')
    draft = {
        'capability': 'example.uppercase',
        'constraints': ['preserve_original'],
        'execution': {'input_path': 'notes.txt', 'output_path': 'notes.upper.txt', 'case': 'upper'},
        'requirements': [
            {'text': 'Uppercase the whole file with case=upper',
             'quote': 'uppercase the whole file', 'fields': ['/capability', '/execution/case']},
            {'text': 'Read notes.txt and write notes.upper.txt',
             'quote': 'notes.txt into notes.upper.txt',
             'fields': ['/execution/input_path', '/execution/output_path']},
            {'text': 'Keep the original file unchanged', 'quote': 'keep the original file unchanged',
             'fields': ['/constraints', '/execution/input_path']},
        ],
        'unresolved': [],
    }
    rows, missing, errors = review_rows(raw, draft)
    assert not missing and not errors, (missing, errors)
    assert {row['origin'] for row in rows} == {'source_quote'}
    assert [row['requirement_id'] for row in rows] == ['r0001', 'r0002', 'r0003']

    dropped = {**draft, 'requirements': draft['requirements'][1:]}
    _, missing, _ = review_rows(raw, dropped)
    assert missing == ['/capability', '/execution/case']

    bad_quote = {**draft, 'requirements': [
        {**draft['requirements'][0], 'quote': 'uppercase whole file'},
        *draft['requirements'][1:],
    ]}
    _, missing, errors = review_rows(raw, bad_quote)
    assert 'requirements.0.quote' in missing
    assert any('literal substrings' in error for error in errors)

    unresolved = {**draft, 'unresolved': ['which encoding?']}
    _, missing, errors = review_rows(raw, unresolved)
    assert 'unresolved' in missing
    assert any('unresolved clause: which encoding?' in error for error in errors)

    unknown_pointer = {**draft, 'requirements': [
        {**draft['requirements'][0], 'fields': ['/capability', '/requirements']},
        *draft['requirements'][1:],
    ]}
    _, missing, _ = review_rows(raw, unknown_pointer)
    assert 'requirements.0' in missing

    default_row = {**draft, 'requirements': [
        {'text': 'No extra constraints', 'quote': None, 'fields': ['/constraints']},
        {'text': 'Uppercase', 'quote': 'uppercase', 'fields': [
            '/capability', '/execution/input_path', '/execution/output_path', '/execution/case']},
    ]}
    rows, missing, errors = review_rows(raw, default_row)
    assert not missing and not errors
    assert rows[0]['origin'] == 'proposed_default' and rows[0]['span'] is None


def test_plugin_execution_plan_roundtrip_keeps_options_and_output_format(tmp_path: Path):
    def prefix_options(options, raw):
        return {'prefix': str(options.get('prefix', ''))}

    plugin = ContractPlugin(
        capability='acme.raw-to-txt', executor_id='plugin/raw-to-txt',
        input_formats=('bin',), output_formats=('txt',),
        validate_options=prefix_options,
        execute=lambda plan, raw: ((plan.options['prefix'] + raw.decode()).encode(), {}),
        verify=lambda plan, raw, staged: {
            'passed': staged == (plan.options['prefix'] + raw.decode()).encode()},
    )
    host = FakeContractHost(tmp_path, plugin)
    result = host.run('acme.raw-to-txt', b'body', options={'prefix': 'x:'})
    assert result.output_path.suffix == '.txt'
    assert result.output_path.read_bytes() == b'x:body'
    assert result.plan.input_format == 'bin' and result.plan.output_format == 'txt'
    restored = PluginExecutionPlan.from_dict(result.plan.to_dict())
    assert restored.sha256 == result.plan.sha256
    assert restored.options == {'prefix': 'x:'}


def test_author_guide_documents_the_implemented_contract():
    text = GUIDE.read_text(encoding='utf-8')
    for needle in (
        'rpe_harness.contracts', 'rpe_harness.contract_sdk', 'rpe_harness.contract_testing',
        'FakeContractHost', 'rpe.contract/v1', 'passed is True', 'validate_options',
        'MissingContractOption', 'UnsupportedContractOption', 'contract_version',
        'schema_pending', 'plugin_load_errors', 'examples/contract-plugin-package',
        '/capability', '/constraints', '/execution/', 'unresolved', 'schema_version=2',
    ):
        assert needle in text, needle


def test_validate_options_raises_builtin_classes():
    assert issubclass(MissingContractOption, ValueError)
    assert issubclass(UnsupportedContractOption, ValueError)
    assert MissingContractOption('mode').field == 'mode'
