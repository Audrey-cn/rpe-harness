"""Run the joint customer CSV acceptance on synthetic data, in a NEW directory.

Run with UAEK's Python interpreter. --rpe is the independently installed RPE
CLI. The fixture host owns only the generated example and approves each of
its two bounded operations. No approval capability is exposed to a planner.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


# Load the standard-library transport from this checkout while keeping the
# fixture usable under an independent UAEK Python or an older RPE installation.
_transport_spec = importlib.util.spec_from_file_location(
    'fixture_local_claude', Path(__file__).resolve().parents[1] / 'src/rpe_harness/local_claude.py')
_transport = importlib.util.module_from_spec(_transport_spec)
_transport_spec.loader.exec_module(_transport)
claude_provider_route = _transport.claude_provider_route
claude_reply = _transport.claude_reply


DEDUP = 'tabular.deduplicate'
FILTER = 'tabular.filter'
OPTIONS = {DEDUP: {'key_columns': ['customer_id'], 'keep': 'first'},
           FILTER: {'column': 'region', 'operator': 'equals', 'value': 'APAC'}}
GOAL = '客户按 customer_id 保留首条，再按 region 筛出 APAC，保留编号前导零、原始行序和原件。'
CONSTRAINTS = ['preserve_original', 'preserve_order']


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


def host(rpe, directory, command, *args, payload=None):
    run = subprocess.run([rpe, 'host', command, '--db', str(directory / 'host.sqlite'), *args],
                         input=json.dumps(payload) if payload is not None else None,
                         capture_output=True, text=True, timeout=90)
    if run.returncode or not run.stdout:
        raise RuntimeError(f'host {command} failed: {run.stdout or run.stderr}')
    return json.loads(run.stdout)




def fresh_draft(codex, directory, session, instruction, *, claude=None, model=None, route=None,
                contract_description=None):
    """A fresh ephemeral session receives only this instruction and the public option schema."""
    contracts = contract_description or (
        '可选能力为 tabular.deduplicate (options 必须是 {"key_columns":["列名"],"keep":"first"})、'
        'tabular.filter (options 必须是 {"column":"列名","operator":"equals","value":"值"})、'
        'json.normalize 或 xlsx.inspect。')
    prompt = (
        '不要使用工具。你是只读的操作起草 Agent。只返回一个 JSON 对象，含 capability、options、remaining。'
        + contracts + '输出目前要做的一步，remaining 写下一会话还需要做什么及约束。'
        '宿主绑定路径、授权与原件保护。不要在 options 添加额外字段。\n' + instruction)
    (directory / f'{session}-prompt.txt').write_text(prompt, encoding='utf-8')
    output = directory / f'{session}-reply.txt'
    if claude:
        output.write_text(claude_reply(claude, model, prompt, directory, session, route=route), encoding='utf-8')
    else:
        event_file = directory / f'{session}-events.jsonl'
        with tempfile.TemporaryDirectory() as isolated, event_file.open('w', encoding='utf-8') as events:
            subprocess.run([codex, 'exec', '--ignore-user-config', '-c', 'model_reasoning_effort="low"',
                            '--ephemeral', '--skip-git-repo-check',
                            '-s', 'read-only', '--json', '-C', isolated, '-o', str(output), '-'],
                           input=prompt, text=True, stdout=events, stderr=subprocess.PIPE, check=True, timeout=180)
        messages = [json.loads(line) for line in event_file.read_text(encoding='utf-8').splitlines()]
        if not any(event['type'] == 'turn.completed' for event in messages) or any(
            event['type'] == 'item.completed' and event['item']['type'] not in {'agent_message', 'reasoning'}
            for event in messages
        ):
            raise ValueError('fixture requires a completed planning turn without tool use')
    text = output.read_text(encoding='utf-8').strip()
    if text.startswith('```') and text.endswith('```'):
        text = text.split('\n', 1)[1].rsplit('```', 1)[0]
    draft = json.loads(text)
    if claude and (not isinstance(draft, dict) or set(draft) != {'capability', 'options', 'remaining'}
            or not isinstance(draft['capability'], str) or not isinstance(draft['options'], dict)
            or not isinstance(draft['remaining'], str)):
        raise ValueError('expected one capability, an options object and a remaining-goal string')
    return draft


def execute_reviewed_step(rpe, directory, session, instruction, capability, execution, options, upstream=None):
    """Submit one fixture-owned draft, confirm its digest and fetch the resulting public receipt."""
    args = ['--from-operation', upstream] if upstream else []
    fields = ['/capability', '/constraints', '/execution/input_path', '/execution/output_path']
    fields.extend('/execution/' + key for key in options)
    draft = {'capability': capability, 'constraints': CONSTRAINTS, 'execution': execution,
             'requirements': [{'text': instruction, 'quote': None, 'fields': fields}], 'unresolved': []}
    operation = host(rpe, directory, 'start', '--request', '-', '--owner', 'fixture',
                     '--session-id', session, '--workspace', str(directory), *args,
                     payload={'raw': instruction, 'draft': draft})
    if operation['status'] != 'awaiting_confirmation':
        raise ValueError(f'expected fresh review: {operation}')
    operation_id = operation['operation_id']
    approved = host(rpe, directory, 'confirm', operation_id, '--owner', 'fixture',
                    '--actor', 'synthetic-fixture-host', '--trusted-action', '--digest',
                    operation['digest'], '--generation', str(operation['generation']))
    host(rpe, directory, 'execute', operation_id, '--owner', 'fixture',
         '--confirmation-id', approved['confirmation_id'])
    receipt = host(rpe, directory, 'show', operation_id, '--owner', 'fixture')
    if receipt['status'] != 'succeeded':
        raise ValueError(f'RPE step failed: {receipt}')
    return receipt


def run_case(root, rpe, case, codex=None, *, claude=None, model=None, route=None):
    from src.evidence.rpe_csv import verify_customer_workflow
    from src.workflow import SequentialScheduler, Task, create_rpe_handoff

    directory = root / case
    directory.mkdir()
    source = directory / 'customers.csv'
    first_region = 'APAC' if case == 'equivalent-reversed' else 'EMEA'
    source.write_bytes(f'customer_id,region\n0041,{first_region}\n0041,APAC\n0017,APAC\n'.encode())
    reversed_order = case in {'reversed', 'equivalent-reversed'}
    order = [FILTER, DEDUP] if reversed_order else [DEDUP, FILTER]
    receipts = {}
    handoff = {}
    scheduler = SequentialScheduler(case)

    def run_step(index):
        capability = order[index]
        session = f'session-{index + 1}'
        if index:
            instruction = ('你是接手的会话。verified_step 已经成功并发布结果，'
                           '现在只起草 remaining 指定的下一步。\n' + json.dumps(handoff, ensure_ascii=False))
        else:
            instruction = GOAL
        if index and case == 'live-full-history':
            instruction += '\n前一会话的完整任务消息和回复：\n' + (
                directory / 'session-1-prompt.txt').read_text(encoding='utf-8') + '\n' + (
                directory / 'session-1-reply.txt').read_text(encoding='utf-8')
        if codex or claude:
            plan = fresh_draft(codex, directory, session, instruction, claude=claude, model=model, route=route)
        else:
            next_task = {DEDUP: '按 customer_id 去重并保留首条。', FILTER: '按 region 等于 APAC 筛选。'}
            plan = {'capability': capability, 'options': OPTIONS[capability],
                    'remaining': '' if index else next_task[order[1]] + '保留编号前导零、原件和原行序。'}
        # The fixture host only approves the contract and exact options selected for this case.
        if plan['capability'] != capability or plan['options'] != OPTIONS[capability]:
            raise ValueError(f'unexpected draft for {session}: {plan}')
        execution = dict(plan['options'], output_path='result.csv' if index else 'intermediate.csv')
        if not index:
            execution['input_path'] = source.name
        receipt = execute_reviewed_step(rpe, directory, session, instruction, capability, execution,
                                       plan['options'], handoff.get('upstream_operation_id'))
        receipts[capability] = receipt
        write_json(directory / f'{capability}.json', receipt)
        if not index:
            handoff.update(create_rpe_handoff(receipt, source=source, artifact=directory / 'intermediate.csv',
                                              remaining=plan['remaining'], constraints=CONSTRAINTS))
            write_json(directory / 'handoff.json', handoff)

    scheduler.add_task(Task('first', 'First RPE operation', run_step, args=(0,)))
    scheduler.add_task(Task('second', 'Fresh RPE session', run_step, args=(1,), dependencies=['first']))
    execution = scheduler.execute()
    if not execution.success:
        raise RuntimeError(f'{case}: {execution.errors}')
    result = verify_customer_workflow(
        workflow_id=case, source=source, intermediate=directory / 'intermediate.csv',
        artifact=directory / 'result.csv', dedup_receipt=receipts[DEDUP],
        filter_receipt=receipts[FILTER], key='customer_id', region_column='region', region='APAC')
    write_json(directory / 'assessment.json', result)
    verdict = result['business_verdict']
    expected_extra = [{'customer_id': '0041', 'region': 'APAC'}] if case == 'reversed' else []
    if not (result['evidence_valid'] and result['verified_handoff'] and verdict['parameters_match']
            and verdict['operation_order_matches'] == (not reversed_order)
            and verdict['rows_and_order_match'] == (case != 'reversed')
            and verdict['extra_rows'] == expected_extra and verdict['missing_rows'] == []
            and result['passed'] == (not reversed_order)):
        raise RuntimeError(f'unexpected joint verdict: {result}')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rpe', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True, help='new, empty fixture work area')
    planners = parser.add_mutually_exclusive_group()
    planners.add_argument('--codex', help='use Codex CLI to draft steps from synthetic data')
    planners.add_argument('--claude', help='use Claude Code to draft steps from synthetic data')
    parser.add_argument('--claude-model', help='explicit model ID for Claude Code')
    parser.add_argument('--case', choices=['correct', 'reversed', 'equivalent-reversed',
                                           'live-correct', 'live-full-history'])
    args = parser.parse_args()
    if bool(args.claude) != bool(args.claude_model):
        parser.error('--claude and --claude-model must be supplied together')
    planner = args.codex or args.claude
    route = None
    if args.case and args.case.startswith('live-') and not planner:
        parser.error('a live case requires --codex or --claude')
    rpe = args.rpe.resolve()
    if not rpe.is_file() or not os.access(rpe, os.X_OK):
        parser.error('--rpe requires an executable RPE Host CLI file')
    if planner and (not args.case or args.case.startswith('live-')):
        resolved = shutil.which(planner)
        if resolved is None:
            parser.error('the selected planning CLI executable is unavailable')
        if args.claude:
            args.claude = str(Path(resolved).resolve())
            try:
                route = claude_provider_route()
            except ValueError as exc:
                parser.error(str(exc))
    root = args.output.resolve()
    root.mkdir(parents=True, exist_ok=False)
    cases = ['correct', 'reversed', 'equivalent-reversed']
    if planner:
        cases.extend(['live-correct', 'live-full-history'])
    if args.case:
        cases = [args.case]
    for case in cases:
        live = case.startswith('live-')
        result = run_case(root, str(rpe), case, args.codex if live else None,
                          claude=args.claude if live else None, model=args.claude_model, route=route)
        print(case, 'step evidence:', result['evidence_valid'], 'business:', result['passed'], flush=True)


if __name__ == '__main__':
    main()
