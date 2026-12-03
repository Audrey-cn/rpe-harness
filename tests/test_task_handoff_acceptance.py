"""Independent expected examples and counterexamples for the optional three-task driver."""
import importlib
import json
from pathlib import Path

import pytest


@pytest.fixture
def driver(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / 'scripts'))
    return importlib.import_module('uaek_task_handoff')


def test_incident_oracle_requires_the_first_critical_occurrence(driver):
    header = b'incident_id,severity,service,note\n'
    a = b'0007,critical,mail,first critical\n'
    b = b'7,critical,db,second service\n'
    repeat = b'0007,critical,mail,again\n'
    raw = header + b'0007,warning,mail,warning first\n' + a + b + repeat
    intermediate = header + a + b + repeat
    assert driver.business_checks('incidents', raw, intermediate, header + a + b)['passed']
    assert not driver.business_checks('incidents', raw, intermediate, header + b)['passed']
    assert not driver.business_checks('incidents', raw, intermediate, header + b + a)['passed']


def test_receipt_oracle_checks_composite_key_intermediate_and_header_only_result(driver):
    case = driver.SCENARIOS['receipts']
    raw = (driver.REPO / case.source_path).read_bytes()
    header = '库区,收据号,数量\n'
    mid = header + '东库,0007,2\n西库,0007,5\n东库,7,8\n'
    check = driver.business_checks('receipts', raw, mid.encode(), header.encode())
    assert check['passed'] and check['reversed_order_final'] == [['东库', '0007', '99']]
    assert not driver.business_checks('receipts', raw, mid.replace('西库,0007,5\n', '').encode(), header.encode())['passed']
    assert not driver.business_checks('receipts', raw, mid.encode(), (header + '东库,0007,99\n').encode())['passed']


def test_manifest_oracle_checks_both_formats_and_member_and_array_order(driver):
    doc = {'name': 'a', 'engines': {'node': '>=20'}, 'scripts': {'test': 'node test'}, 'files': ['b', 'a']}
    raw = json.dumps(doc).encode()
    compact = (json.dumps(doc, separators=(',', ':')) + '\n').encode()
    pretty = (json.dumps(doc, indent=2) + '\n').encode()
    assert driver.business_checks('package', raw, compact, pretty)['passed']
    assert not driver.business_checks('package', raw, raw, pretty)['passed']
    assert not driver.business_checks('package', raw, compact, compact)['passed']
    changed = dict(doc, files=['a', 'b'])
    assert not driver.business_checks('package', raw, compact, (json.dumps(changed, indent=2) + '\n').encode())['passed']
    assert not driver.business_checks('package', raw, compact, (json.dumps(doc, sort_keys=True, indent=2) + '\n').encode())['passed']


def test_full_context_only_appends_exact_prior_turn(driver):
    packet = {'remaining': '读取原值', 'constraints': ['preserve_original']}
    minimal = driver.handoff_instruction(packet)
    first_prompt, first_reply = '第一行\n第二行\n', '{"remaining": "保留原件"}\n'
    full = driver.handoff_instruction(packet, (first_prompt, first_reply))
    assert minimal == driver.NEXT_SESSION + driver.TERMINAL_INSTRUCTION + '\n' + json.dumps(packet, ensure_ascii=False)
    assert 'JSON 空字符串 ""' in minimal and '确实还有待办' in minimal
    assert full == minimal + driver.HISTORY_LABEL + first_prompt + '\n' + first_reply


def test_register_pair_before_execution_and_keep_failed_arms(driver, tmp_path, monkeypatch, capsys):
    import sys
    from types import ModuleType

    # These two modules are imported for a public-interface preflight. The unit test
    # stubs the trial runner; the separate wheel acceptance exercises the real package.
    for name, symbol in [('src.evidence.rpe_csv', 'verify_rpe_step'), ('src.workflow', 'create_rpe_handoff')]:
        stub = ModuleType(name)
        setattr(stub, symbol, object())
        monkeypatch.setitem(sys.modules, name, stub)
    root = tmp_path / 'pair'
    args = ['trial', '--output', str(root), '--rpe', sys.executable, '--case', 'incidents',
            '--compare-contexts']
    monkeypatch.setattr(sys, 'argv', args + ['register'])
    calls = []
    def fake_run(directory, name, original, rpe, claude, route, *, context):
        calls.append(context)
        if context == 'minimal':
            raise ValueError('rejected draft')
        return {'passed': True}
    monkeypatch.setattr(driver, 'run_task', fake_run)
    assert driver.main() == 0 and not calls
    digest = capsys.readouterr().out.strip()
    monkeypatch.setattr(sys, 'argv', args + ['run', '--registration-sha256', '0'*64])
    with pytest.raises(SystemExit):
        driver.main()
    assert not calls
    monkeypatch.setattr(sys, 'argv', args + ['run', '--registration-sha256', digest])
    assert driver.main() == 1
    assert calls == ['minimal', 'full']
    summary = json.loads((root/'summary.json').read_bytes())
    assert summary['registration_sha256'] == digest
    assert not summary['cases']['incidents-minimal']['passed']
    assert summary['cases']['incidents-full']['passed']
    with pytest.raises(FileExistsError):
        driver.main()
    retry = tmp_path / 'repeat'
    argv = ['trial', '--output', str(retry), '--rpe', sys.executable, '--case', 'incidents',
            '--retry-of', str(root), '--compare-contexts', 'register']
    monkeypatch.setattr(sys, 'argv', argv)
    assert driver.main() == 0
    reg = json.loads((retry/'preregistration.json').read_bytes())
    assert reg['order'] == reg['retry_of']['failed_arms'] == ['incidents-minimal']
    assert reg['retry_of']['registration_sha256'] == digest
    assert reg['terminal_instruction'] == driver.TERMINAL_INSTRUCTION


def test_real_remaining_prevents_second_approval(driver, tmp_path, monkeypatch):
    import sys
    from types import ModuleType

    case = driver.SCENARIOS['incidents']
    approvals = []
    def draft(_, directory, session, instruction, **kwargs):
        index = int(session[-1]) - 1
        cap, options = case.steps[index]
        driver.write_json(directory / f'{session}-usage.json', {
            'reported_models': [driver.MODEL], 'session_id': session, 'usage': {'input_tokens': 1},
        })
        return {'capability': cap, 'options': options,
                'remaining': case.remaining if not index else '另需向值班员发送报告'}
    def host(rpe, directory, session, instruction, capability, execution, options, upstream=None):
        approvals.append(session)
        return {'host_context': {'session_id': session}}
    def verified(receipt, *, source, artifact):
        return {'capability': case.steps[0][0], 'input_path': str(source), 'output_path': str(artifact)}
    for name, symbol, function in [
        ('src.evidence.rpe_csv', 'verify_rpe_step', verified),
        ('src.workflow', 'create_rpe_handoff', lambda *args, **kwargs: {'upstream_operation_id': 'first'}),
    ]:
        stub = ModuleType(name)
        setattr(stub, symbol, function)
        monkeypatch.setitem(sys.modules, name, stub)
    monkeypatch.setattr(driver, 'fresh_draft', draft)
    monkeypatch.setattr(driver, 'execute_reviewed_step', host)
    with pytest.raises(ValueError, match='additional work'):
        driver.run_task(tmp_path, 'incidents', driver.INCIDENT_CSV, 'stub', 'stub', {})
    assert approvals == ['session-1']
