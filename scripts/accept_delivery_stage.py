"""Offline two-repository delivery exercise with synthetic inputs and fixture approvals."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'src'))

from rpe_harness.csv_preview import preview_csv_order  # noqa: E402
from rpe_harness.host_api import HostAPI, TrustedHostAction  # noqa: E402


def require(ok, detail):
    if not ok:
        raise RuntimeError(detail)


def deliver(work, source, goal, ready):
    """Do not reuse any authority, even for a second invocation of the same business plan."""
    api = HostAPI(work/'state.db')
    require(ready['status'] == 'ready', ready)
    options = ready.get('host_options', {'encoding': 'utf-8', 'delimiter': ','})
    mid, final = work/'intermediate.csv', work/'result.csv'
    receipts, prior = {}, None
    for i, (step, src, dst) in enumerate(zip(ready['binding']['plan'], [source, mid], [mid, final])):
        execution = dict(step['options'], **options, input_path=src.name, output_path=dst.name)
        draft = {'capability': step['capability'], 'constraints': ['preserve_original', 'preserve_order'],
                 'execution': execution, 'unresolved': [], 'requirements': [
                     {'text': 'Approved test workflow step', 'quote': goal,
                      'fields': ['/capability', '/constraints', *('/execution/'+k for k in execution)]}]}
        context = {'owner': 'fixture', 'session_id': f'isolated-{work.name}-{i}', 'workspace': str(work)}
        op = api.start_task({'task': goal, 'draft': draft}, context, from_operation=prior)
        require(op['status'] == 'awaiting_confirmation' and not dst.exists(), op)
        if not prior:
            require(op['proposal']['input_sha256'] == ready['preflight']['source_sha256'], 'input changed')
        action = TrustedHostAction(operation_id=op['operation_id'], owner='fixture',
                                   generation=op['generation'], digest=op['digest'],
                                   actor='simulated_fixture_reviewer')
        receipt = api.confirm_task(op['operation_id'], op['digest'], action)
        require(receipt['status'] == 'confirmed' and not dst.exists(), receipt)
        view = api.execute_task(op['operation_id'], 'fixture', confirmation_id=receipt['confirmation_id'])
        require(view['status'] == 'succeeded', view.get('execution_result'))
        prior = op['operation_id']
        receipts[step['capability']] = api.show_task(prior, 'fixture')
    return dict(source=source, intermediate=mid, artifact=final,
                dedup_receipt=receipts['tabular.deduplicate'], filter_receipt=receipts['tabular.filter'])


def exercise(root):
    from src.evidence.rpe_csv import verify_customer_workflow
    from src.workflow.csv_intent_flow import complete_csv_intent, prepare_csv_intent
    from src.workflow.csv_reuse import prepare_csv_reuse, qualify_csv_reuse

    seed = {'key': 'customer_id', 'region_column': 'region', 'region': 'APAC', 'order': 'dedup_first'}
    new = {'key': '编号', 'region_column': '区域', 'region': '东', 'order': 'filter_first'}
    cases = [
        ('seed', 'First per customer_id, then APAC', seed,
         'customer_id,region\n0041,EU\n0041,APAC\n0017,APAC\n', [['0017', 'APAC']]),
        ('migrated', '先筛东区，再按编号保留首条', new,
         '区域,编号\n西,0008\n东,0008\n东,0027\n东,0027\n', [['东','0008'],['东','0027']]),
        ('reordered', '先按编号保留首条，再筛东区', dict(new, order='dedup_first'),
         '区域,编号\n南,0012\n东,0012\n东,0039\n', [['东','0039']]),
    ]
    runs, approvals, rows = set(), set(), []
    recipe = pin = None
    for name, goal, params, body, golden in cases:
        started = time.perf_counter()
        work = root/name
        work.mkdir()
        source = work/'in.csv'
        original = body.encode('utf-8-sig' if name == 'migrated' else 'utf-8')
        source.write_bytes(original)
        columns = body.splitlines()[0].split(',')
        if name == 'seed':
            model_key = dict(provider='fixture', model='fixed-parameters', version='1')
            cold = prepare_csv_intent(goal, columns, source=source, model_key=model_key,
                                      cache_dir=work/'cache')
            # Independent fixture reply, not a live model result.
            reply = '{"key":"customer_id","region_column":"region","region":"APAC","order":"dedup_first"}'
            ready = complete_csv_intent(cold['prepared'], reply, model_key=model_key,
                                        request_sha256=cold['prepared']['request_sha256'])
        else:
            require(recipe and pin, 'missing independently verified seed')
            reuse_args = dict(trusted_recipe_sha256=pin, source=source, goal=goal, columns=columns,
                              column_map={'customer_id': '编号', 'region': '区域'}, region='东',
                              order=params['order'])
            for bad in [dict(trusted_recipe_sha256='0'*64), dict(column_map={'region':'区域'})]:
                try:
                    prepare_csv_reuse(recipe, **{**reuse_args, **bad})
                except ValueError:
                    continue
                raise RuntimeError('invalid migration was admitted')
            ready = prepare_csv_reuse(recipe, **reuse_args)
            require(ready['local_model_invoked'] is False and not ready['planning_required'], ready)
        evidence = deliver(work, source, goal, ready)
        proof = verify_customer_workflow(workflow_id=name, **evidence, **params)
        require(proof['passed'] and proof['verified_handoff'], proof)
        alternative = 'filter_first' if params['order']=='dedup_first' else 'dedup_first'
        wrong = verify_customer_workflow(workflow_id=name, **evidence,
                                          **{**params, 'order': alternative})
        require(wrong['evidence_valid'] and not wrong['passed'], wrong)
        require(source.read_bytes() == original, 'source modified')
        with evidence['artifact'].open(encoding='utf-8-sig', newline='') as stream:
            require(list(csv.reader(stream)) == [columns, *golden], 'unexpected file contents')
        if name == 'seed':
            recipe = qualify_csv_reuse(ready, request=cold['request'], columns=columns,
                                       expected=params, **evidence)
            pin = recipe['recipe_sha256']
            preview = preview_csv_order(source, [params['key']], params['region_column'], 'APAC')
            branches = preview['branches']
            require(branches['dedup_then_filter']['rows'] == golden
                    and branches['filter_then_dedup']['rows'] == [['0041', 'APAC'], *golden], preview)
        for step in proof['steps']:
            runs.add(step['run_id'])
            approvals.add(step['confirmation_id'])
        rows.append(dict(case=name, order=params['order'], passed=True, wrong_order_rejected=True,
                         output=golden, handoff=proof['verified_handoff'], digests=proof['files_sha256'],
                         confirmations=[s['confirmation_id'] for s in proof['steps']],
                         runs=[s['run_id'] for s in proof['steps']],
                         seconds=round(time.perf_counter()-started, 4)))
    require(len(runs) == len(approvals) == 6, 'repeated operation or confirmation')
    return dict(cases=rows, approvals=len(approvals), runs=len(runs), recipe_sha256=pin,
                fixture_approvals=True, product_model_calls=0, synthetic=True, reused=2,
                invalid_migrations_rejected=4, seed_preview_difference=['0041', 'APAC'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--uaek', type=Path, default=ROOT.parent/'universal-agent-embedding-kit')
    args = parser.parse_args()
    sys.path.insert(0, str(args.uaek.resolve()))
    with TemporaryDirectory(prefix='rpe-stage-check-') as temporary:
        result = exercise(Path(temporary).resolve())
        result['script_sha256'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        print(json.dumps(result, ensure_ascii=False, indent=2))
