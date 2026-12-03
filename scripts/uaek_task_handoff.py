"""Run independent RPE Host operations and measure a fresh UAEK handoff on three file tasks.

Run with UAEK's Python and an explicit RPE CLI. The default planner is a local fixture.
--live-mimo explicitly requests a single Claude Code turn per step on the MiMo route.
A run uses a new directory. A failed live attempt can be separately registered with --retry-of.
"""
from __future__ import annotations

import argparse
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.parse import urlsplit

from uaek_customer_acceptance import (
    CONSTRAINTS, DEDUP, FILTER, claude_provider_route, execute_reviewed_step, fresh_draft, write_json,
)

MODEL = 'mimo-v2.6-pro[1m]'
NORMALIZE = 'json.normalize'
REPO = Path(__file__).resolve().parents[1]
PUBLIC_CONTRACTS = (
    '公共能力和 options 如下。tabular.deduplicate 用 {"key_columns":["列名"],"keep":"first"}；'
    'tabular.filter 用 {"column":"列名","operator":"equals","value":"字符串"}；'
    'json.normalize 用 {"style":"minify"} 或 {"style":"pretty"}。'
    'remaining 只写尚未完成的操作、必要列和值及需延续的约束，已全部完成则写空串。')
NEXT_SESSION = '你接手已发布的中间产物。根据交接包的 remaining 只起草下一步。\n'
TERMINAL_INSTRUCTION = ('如果执行本步后全部工作都已完成，remaining 必须是 JSON 空字符串 ""。'
                        '不要把“已完成”、既有约束或交付说明写进 remaining。'
                        '如果执行本步后确实还有待办，必须在 remaining 写明该操作，不得填空串。')
HISTORY_LABEL = '\n前一会话的完整任务消息和回复：\n'
INCIDENT_CSV = (
    'incident_id,severity,service,note\n'
    '0007,warning,mail,slow\n'
    '0012,critical,search,index offline\n'
    '0007,critical,mail,failed delivery\n'
    '7,critical,storage,quota\n'
    '0012,critical,search,index still offline\n'
    '0031,info,storage,recovered\n'
).encode()


@dataclass(frozen=True)
class Scenario:
    source_path: str | None
    extension: str
    goal: str
    remaining: str
    steps: tuple
    oracle: str


SCENARIOS = {
    'incidents': Scenario(None, 'csv',
        '事件导出表有 incident_id、severity、service、note 四列。生成值班清单。先挑出 severity 等于 critical 的事件，'
        '再按 incident_id 仅保留其中首次出现的一行。保留原件、整行文本、编号前导零及原始行序。',
        '在已筛出的严重事件中按 incident_id 保留首次出现的完整行，保留前导零、原件及行序。',
        ((FILTER, {'column': 'severity', 'operator': 'equals', 'value': 'critical'}),
         (DEDUP, {'key_columns': ['incident_id'], 'keep': 'first'})),
        'Select critical rows before finding each incident ID’s earliest critical occurrence. Reverse order must lose an incident.'),
    'receipts': Scenario('reports/v1.13.0/evidence/fixtures/receipt-comma.csv', 'csv',
        '入库收据包含库区、收据号、数量。复核每个库区首次登记的收据中数量为99的异常。先按给定键序列'
        '「库区、收据号」去重保留首行，再筛选数量等于文本99。保留原件、原始行序和编号前导零。'
        '若无异常，交付仅有原表头的 CSV。',
        '在已去重收据中筛数量等于文本99，保留原件、原表头、行序和前导零；没有异常也须保留表头。',
        ((DEDUP, {'key_columns': ['库区', '收据号'], 'keep': 'first'}),
         (FILTER, {'column': '数量', 'operator': 'equals', 'value': '99'})),
        'Resolve the first receipt within each warehouse before testing quantity 99. Reverse order must retain an obsolete anomaly.'),
    'package': Scenario('integrations/dsh/package.json', 'json',
        '为 Node 适配器发布准备两份 package.json 派生文件。先从原清单生成删除字面值以外多余空白的紧凑传输版；'
        '另一个会话必须以已经发布的传输版为输入生成两空格缩进、文件末尾一个换行的审阅版。'
        '保持所有成员和值、对象成员次序与数组次序，保留原件与两个派生文件。',
        '以已发布的紧凑传输版为输入，生成两空格缩进的可审阅 JSON，保留所有成员、值、顺序和原件，末尾一个换行。',
        ((NORMALIZE, {'style': 'minify'}), (NORMALIZE, {'style': 'pretty'})),
        'Re-serialize parsed project manifest independently for each formatting target. Check exact bytes, all members and order.'),
}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def input_file(scenario, revision):
    if scenario.source_path is None:
        return INCIDENT_CSV, {'kind': 'synthetic_inline'}
    path = REPO / scenario.source_path
    committed = subprocess.check_output(['git', 'show', f'{revision}:{scenario.source_path}'], cwd=REPO)
    if path.read_bytes() != committed:
        raise ValueError(f'fixture differs from the committed input: {scenario.source_path}')
    return committed, {'kind': 'repository_copy', 'path': scenario.source_path, 'commit': revision}


def read_csv(raw):
    rows = list(csv.reader(io.StringIO(raw.decode('utf-8-sig'), newline=''), strict=True))
    return rows[0], rows[1:]


def first_by(rows, positions):
    first = {}
    for row in rows:
        first.setdefault(tuple(row[index] for index in positions), row)
    return list(first.values())


def business_checks(name, original, intermediate, output):
    """Compute business truth from source bytes without using RPE plans, outputs or verifiers."""
    if name == 'package':
        manifest = json.loads(original)
        compact = (json.dumps(manifest, ensure_ascii=False, separators=(',', ':')) + '\n').encode()
        pretty = (json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode()
        return {'passed': intermediate == compact and output == pretty and compact != pretty,
                'compact_bytes_match': intermediate == compact, 'review_bytes_match': output == pretty,
                'source_member_order': list(manifest), 'package_name': manifest['name'],
                'test_script': manifest['scripts']['test'], 'engine': manifest['engines']['node']}
    header, rows = read_csv(original)
    if name == 'incidents':
        key = header.index('incident_id')
        severity = header.index('severity')
        first = [row for row in rows if row[severity] == 'critical']
        final = first_by(first, [key])
        swapped = [row for row in first_by(rows, [key]) if row[severity] == 'critical']
    elif name == 'receipts':
        keys = [header.index('库区'), header.index('收据号')]
        quantity = header.index('数量')
        first = first_by(rows, keys)
        final = [row for row in first if row[quantity] == '99']
        swapped = first_by([row for row in rows if row[quantity] == '99'], keys)
    else:
        raise ValueError('unknown scenario')
    mid_header, mid_rows = read_csv(intermediate)
    final_header, final_rows = read_csv(output)
    return {'passed': (mid_header == final_header == header and mid_rows == first
                       and final_rows == final and swapped != final),
            'expected_header': header, 'expected_step1': first, 'expected_final': final,
            'actual_final': final_rows, 'reversed_order_final': swapped}


def handoff_instruction(packet, history=None):
    instruction = NEXT_SESSION + TERMINAL_INSTRUCTION + '\n' + json.dumps(packet, ensure_ascii=False)
    if history is not None:
        instruction += HISTORY_LABEL + history[0] + '\n' + history[1]
    return instruction


def run_task(directory, name, original, rpe, claude, route, *, context='minimal'):
    from src.evidence.rpe_csv import verify_rpe_step
    from src.workflow import create_rpe_handoff

    case = SCENARIOS[name]
    paths = [directory / f'{stem}.{case.extension}' for stem in ('source', 'intermediate', 'result')]
    paths[0].write_bytes(original)
    packet = None
    history = None
    steps = []
    model_sessions = []
    for index, (capability, options) in enumerate(case.steps):
        session = f'session-{index+1}'
        instruction = case.goal if index == 0 else handoff_instruction(packet, history)
        if claude:
            plan = fresh_draft(None, directory, session, instruction, claude=claude, model=MODEL,
                               route=route, contract_description=PUBLIC_CONTRACTS)
            usage = json.loads((directory / f'{session}-usage.json').read_text())
            if (usage['reported_models'] != [MODEL] or not usage['session_id']
                    or usage['session_id'] in model_sessions or not usage['usage']):
                raise ValueError('unidentified, repeated or unmetered MiMo planning session')
            model_sessions.append(usage['session_id'])
        else:
            plan = {'capability': capability, 'options': options, 'remaining': case.remaining if not index else ''}
        if index == 0 and context == 'full':
            history = (
                ((directory / 'session-1-prompt.txt').read_text(encoding='utf-8'),
                 (directory / 'session-1-reply.txt').read_text(encoding='utf-8')) if claude
                else (case.goal, json.dumps(plan, ensure_ascii=False))
            )
        if (plan['capability'] != capability or plan['options'] != options
                or not index and (not plan['remaining'].strip() or case.goal in plan['remaining'])):
            raise ValueError(f'{session}: draft outside registered fixture approval')
        if index and plan['remaining'].strip():
            raise ValueError('handoff leaves additional work outside the registered two-step task')
        execution = dict(plan['options'], output_path=paths[index+1].name)
        if not index:
            execution['input_path'] = paths[0].name
        receipt = execute_reviewed_step(rpe, directory, session, instruction, capability, execution, options,
                                        packet['upstream_operation_id'] if packet else None)
        write_json(directory / f'step-{index+1}.json', receipt)
        step = verify_rpe_step(receipt, source=paths[index], artifact=paths[index+1])
        if (step['capability'] != capability or step['input_path'] != str(paths[index])
                or step['output_path'] != str(paths[index+1]) or receipt['host_context']['session_id'] != session):
            raise ValueError('verified receipt differs from registered operation')
        steps.append(step)
        if not index:
            packet = create_rpe_handoff(receipt, source=paths[0], artifact=paths[1],
                                        remaining=plan['remaining'], constraints=CONSTRAINTS)
            write_json(directory / 'handoff.json', packet)
    first, second = steps
    expected_link = {'operation_id': first['operation_id'], 'run_id': first['run_id'],
                     'sha256': first['output_sha256']}
    linked = (second.get('upstream_artifact') == expected_link and second.get('upstream_bound_to_proposal') is True
              and second['input_sha256'] == first['output_sha256']
              and all(first[k] != second[k] for k in ('confirmation_id', 'operation_id', 'run_id')))
    business = business_checks(name, original, paths[1].read_bytes(), paths[2].read_bytes())
    preserved = paths[0].read_bytes() == original
    if case.source_path:
        preserved = preserved and (REPO / case.source_path).read_bytes() == original
    return {'passed': bool(linked and business['passed'] and preserved), 'business': business,
            'original_preserved': preserved, 'upstream_bound': linked, 'steps': steps,
            'model_session_ids': model_sessions, 'original_sha256': sha(original)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True, help='new directory for this attempt')
    parser.add_argument('--rpe', type=Path, required=True, help='an installed rpe-harness executable')
    parser.add_argument('--case', choices=SCENARIOS, action='append', help='select cases; default all three')
    parser.add_argument('--live-mimo', action='store_true', help='opt in to two MiMo calls per case')
    parser.add_argument('--retry-of', type=Path, help='previous failed batch; a retry needs a new output directory')
    parser.add_argument('--compare-contexts', choices=('register', 'run'),
                        help='register or run one new independent minimal/full pair per selected task')
    parser.add_argument('--registration-sha256', help='digest of the saved registration for a paired run')
    args = parser.parse_args()
    if bool(args.registration_sha256) != (args.compare_contexts == 'run'):
        parser.error('a paired run takes the SHA-256 from its preceding registration')
    rpe = args.rpe.resolve()
    if not rpe.is_file() or not os.access(rpe, os.X_OK):
        parser.error('--rpe must name an executable')
    selected = args.case or list(SCENARIOS)
    if len(set(selected)) != len(selected):
        parser.error('cases must be unique')
    claude, route = None, None
    if args.live_mimo:
        claude = shutil.which('claude')
        if not claude:
            parser.error('Claude Code is unavailable')
        route = claude_provider_route()
        endpoint = urlsplit(route['ANTHROPIC_BASE_URL'])
        if endpoint.scheme != 'https' or endpoint.hostname != 'token-plan-cn.xiaomimimo.com':
            parser.error('this live benchmark requires the registered MiMo Token Plan endpoint')
    # Verify the actual UAEK interface is installed before consuming a model turn.
    from src.evidence.rpe_csv import verify_rpe_step  # noqa: F401
    from src.workflow import create_rpe_handoff  # noqa: F401
    root = args.output.resolve()
    mode = 'mimo' if claude else 'fixture'
    retry = None
    if args.retry_of:
        old = args.retry_of.resolve()
        previous = json.loads((old / 'summary.json').read_text())
        if previous['mode'] != mode:
            parser.error('retry must match the previous trial mode')
        retry = {'previous_attempt': old.name, 'summary_sha256': sha((old / 'summary.json').read_bytes())}
        if args.compare_contexts:
            parent_path = old / 'preregistration.json'
            parent = json.loads(parent_path.read_bytes())
            if (parent['schema'] != 'rpe.paired-context-trial/v1' or parent['retry_of'] is not None
                    or previous['registration_sha256'] != sha(parent_path.read_bytes())
                    or list(previous['cases']) != parent['order']):
                parser.error('paired retries require the complete original assigned trial')
            failed = [key for key in parent['order'] if key.split('-')[0] in selected
                      and previous['cases'][key]['passed'] is False]
            if not failed:
                parser.error('no failed arms in this selection')
            selected = [name for name in selected if any(key.startswith(name + '-') for key in failed)]
            retry.update(registration_sha256=previous['registration_sha256'], failed_arms=failed)
        elif any(previous['cases'].get(name, {}).get('passed') is not False for name in selected):
            parser.error('retry must select previously failed cases')
    revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=REPO, text=True).strip()
    inputs = {name: input_file(SCENARIOS[name], revision) for name in selected}
    registration = {'schema': 'rpe.task-handoff-trial/v1', 'attempt': root.name, 'mode': mode,
        'retry_of': retry, 'model': MODEL if claude else None, 'driver_sha256': sha(Path(__file__).read_bytes()),
        'planner_sha256': sha((Path(__file__).parent / 'uaek_customer_acceptance.py').read_bytes()),
        'repo_commit': revision, 'calls_per_case': 2 if claude else 0, 'automatic_retries': 0,
        'failure_policy': 'Record every reached stage and its CLI usage, mark missing stages not reached, continue other cases.',
        'terminal_instruction': TERMINAL_INSTRUCTION,
        'session_b_input': 'public contract plus verified UAEK handoff packet only',
        'cases': {name: {'source': {**info, 'sha256': sha(raw)}, 'task': SCENARIOS[name].goal,
                  'approved_steps': SCENARIOS[name].steps, 'oracle': SCENARIOS[name].oracle}
                  for name, (raw, info) in inputs.items()}}
    schedule = [(name, 'minimal', name) for name in selected]
    if args.compare_contexts:
        schedule = [(name, arm, f'{name}-{arm}') for i, name in enumerate(selected)
                    for arm in (('minimal', 'full') if i % 2 == 0 else ('full', 'minimal'))]
        if retry:
            schedule = [(*key.rsplit('-', 1), key) for key in retry['failed_arms']]
            for name in selected:
                before, current = parent['cases'][name], registration['cases'][name]
                if (before['source']['sha256'] != current['source']['sha256']
                        or any(before[k] != json.loads(json.dumps(current[k])) for k in ('task','approved_steps','oracle'))):
                    parser.error('retry must preserve the originally registered task, input and contract')
        registration.update(
            schema='rpe.paired-context-trial/v1', calls_per_case=4 if claude else 0,
            units='Each task is one pair with two independent two-session workflows; no reused upstream.',
            order=[key for _, _, key in schedule],
            session_b_input={'minimal': 'public contract plus that arm’s verified handoff packet',
                             'full': 'the identical construction plus the complete first planner prompt and reply of that arm'},
            paired_variation='The operations, run IDs and model-authored remaining are independent between arms.',
            outcome='Report each verified lineage and business verdict; keep failed or missing observations.',
            usage='For session 2 retain ordinary input, cache read, cache creation and output separately as reported by Claude Code.',
            tools='one fresh restricted Claude Code process per recorded stage; all tools and MCP disabled',
        )
        if retry:
            registration.pop('calls_per_case')
            registration.update(calls_per_arm=2 if claude else 0,
                                units='One fresh two-session retry per selected failed arm; original verdicts stand.')
    registration_path = root / 'preregistration.json'
    if args.compare_contexts == 'run':
        stored = json.loads(registration_path.read_bytes())
        stored.pop('registered_at_utc')
        if stored != json.loads(json.dumps(registration)) or sha(registration_path.read_bytes()) != args.registration_sha256:
            parser.error('registration differs from requested run or frozen digest')
        with (root / '.started').open('x') as claim:
            claim.write(datetime.now(timezone.utc).isoformat())
    else:
        root.mkdir(parents=True, exist_ok=False)
        if args.compare_contexts:
            registration['registered_at_utc'] = datetime.now(timezone.utc).isoformat()
        write_json(registration_path, registration)
        if args.compare_contexts:
            print(sha(registration_path.read_bytes()))
            return 0
    summary = {'registration_sha256': sha((root / 'preregistration.json').read_bytes()),
               'mode': mode, 'cases': {}}
    for name, context, item_id in schedule:
        raw, _ = inputs[name]
        directory = root / item_id
        directory.mkdir()
        try:
            result = run_task(directory, name, raw, str(rpe), claude, route, context=context)
        except Exception as error:
            result = {'passed': False, 'failure': type(error).__name__, 'detail': str(error)[:2000]}
        write_json(directory / 'assessment.json', result)
        stages = []
        for session in ('session-1', 'session-2'):
            record = directory / f'{session}-usage.json'
            stages.append(json.loads(record.read_text()) if record.exists() else
                          {'status': 'not_reached' if claude else 'fixture', 'usage': None})
        summary['cases'][item_id] = {'passed': result['passed'], 'stages': stages}
        if args.compare_contexts:
            summary['cases'][item_id].update(pair_id=name, condition=context)
        write_json(root / 'summary.json', summary)
        print(item_id, result['passed'], result.get('detail', ''), flush=True)
    return 0 if all(r['passed'] for r in summary['cases'].values()) else 1


if __name__ == '__main__':
    sys.exit(main())
