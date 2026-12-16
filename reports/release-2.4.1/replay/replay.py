"""Replay the December engineering corpus against an installed 2.4.1 wheel, offline."""
import argparse
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
_BUNDLED = HERE / 'inputs'
_LEGACY = HERE.parents[1] / 'engineering-stress-2026-12-12'
ORIGINAL = _BUNDLED if (_BUNDLED / 'stress.py').is_file() else _LEGACY
ROOT = HERE.parents[2]
sys.path.insert(0, str(ORIGINAL))
_draft_path = ORIGINAL / 'compare_delivery_stage.py'
if _draft_path.is_file():
    _spec = importlib.util.spec_from_file_location('compare_delivery_stage', _draft_path)
    _draft = importlib.util.module_from_spec(_spec)
    sys.modules.setdefault('compare_delivery_stage', _draft)
    _spec.loader.exec_module(_draft)
from stress import (MATRIX, VERSIONS, batch, ci_paths, digest, identity,  # noqa: E402
                    inventory, json_case, require, results)
from faults import check as fault  # noqa: E402

OLD = json.loads((ORIGINAL / 'matrix.json').read_text())
INJECTIONS = json.loads((ORIGINAL / 'faults/attempt-2.json').read_text())
MATERIAL = json.loads((ORIGINAL / 'candidate.json').read_text())['source_commit']


def git(root, *args):
    return subprocess.check_output(['git', '-C', root, '--no-pager', *args], timeout=60)


def freeze(directory, uaek):
    """Use Git objects, never current UAEK checkout bytes or a regenerated package descriptor."""
    paths = [name for project, name in fault.FILES if project == 'rpe']
    raw = git(ROOT, 'archive', MATERIAL, '--', 'tests', '.github/workflows/ci.yml', *paths)
    with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
        tar.extractall(directory, filter='data')
    frozen = []
    for project, name in fault.FILES:
        path = directory / name
        if project == 'uaek':
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(git(uaek, 'cat-file', 'blob', VERSIONS['uaek'][0] + ':' + name))
        frozen.append(path.read_bytes())
    inputs = [inventory(ROOT, 'rpe'), inventory(uaek, 'uaek'), ci_paths(directory),
              json_case('skills', directory / 'data/skill_index.json', 'minify'),
              json_case('audit', directory / 'benchmarks/results/audit.json', 'pretty'),
              json_case('hermes', directory / 'reports/v1.2.0/evidence/hermes-repeated-comparison.json',
                        'minify')]
    require([(n, digest(b), v) for n, b, v, _ in inputs] ==
            [(i['name'], i['sha256'], i['options']) for i in OLD['inputs']], 'matrix input changed')
    require([(proj, name, digest(b)) for (proj, name), b in zip(fault.FILES, frozen, strict=True)] ==
            [(i['project'], i['file'], i['sha256']) for i in INJECTIONS['inputs']], 'fault input changed')
    return inputs, [(b, fault.compact(b)) for b in frozen]


def verify_wheel(wheel, source, rc):
    require(wheel.name == 'rpe_harness-2.4.1-py3-none-any.whl' and rc['version'] == '2.4.1',
            'unexpected candidate version')
    with ZipFile(wheel) as z:
        hashes = {n.removeprefix('rpe_harness/'): digest(z.read(n)) for n in z.namelist()
                  if n.endswith('.py')}
    require(hashes == fault.source_map(source / 'src/rpe_harness')
            and digest(json.dumps(hashes, sort_keys=True).encode()) == rc['package_py_sha256'],
            'wheel, installation or checkout mismatch')
    return dict(wheel=wheel.name, sha256=digest(wheel.read_bytes()),
                source_head=git(source, 'rev-parse', 'HEAD').decode().strip(),
                tracked_source_matches_head=not git(source, 'diff', 'HEAD', '--name-only', '--', 'src'))


def run(args, inputs, corpus, report):
    rc = report['installations']['rc'] = identity(Path(sys.executable), args.source)
    report['candidate'] = verify_wheel(args.wheel, args.source, rc)
    require(all(rc[k] == report['installations']['base'][k] for k in ('python', 'deps')),
            'runtime mismatch')
    interpreters = dict(base=args.base.absolute(), rc=Path(sys.executable))
    expected = {r['case']: r['output'] for b in OLD['batches'] for r in b['rows']}
    report.update(inputs=OLD['inputs'], fault_inputs=INJECTIONS['inputs'], batches=[], faults=[], passed=False)
    with args.out.open('x') as stream:
        def save():
            stream.seek(0)
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.truncate()
            stream.flush()

        save()
        for repeat in range(1, 4):
            for i, (width, shared) in enumerate(MATRIX):
                for arm in (('base', 'rc') if (i+repeat) % 2 else ('rc', 'base')):
                    item = batch(interpreters[arm], arm, inputs, width, shared, repeat)
                    report['batches'].append(item)
                    save()
                    print(repeat, width, shared, arm, item['seconds'], item['passed'], flush=True)
                    require(item['passed'] and item['audited_dbs'] == (1 if shared else 6)
                            and all(r['output'] == expected[r['case']] for r in item['rows']),
                            'delivery, historical output or database mismatch')
        report['summary'] = results(report['batches'])
        for scenario in fault.FAULTS:
            item = fault.batch(scenario, corpus)
            report['faults'].append(item)
            save()
            print(scenario, item['wall_s'], item['passed'], flush=True)
            require(item['passed'], 'fault isolation failed')
        all_rows = [r for b in report['batches'] + report['faults'] for r in b['rows']]
        for key, count in [('operation', 161), ('confirmation', 161), ('run', 160)]:
            values = [r[key] for r in all_rows if key in r]
            require(len(values) == len(set(values)) == count, 'inconsistent ' + key)
        final = verify_wheel(args.wheel, args.source, rc)
        require(report['candidate']['sha256'] == final['sha256'], 'wheel drift')
        report['candidate_after_run'] = final
        report['passed'] = True
        save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', required=True, type=Path)
    parser.add_argument('--uaek', type=Path, default=ROOT.parent / 'universal-agent-embedding-kit')
    parser.add_argument('--preflight', action='store_true')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--wheel', type=Path)
    parser.add_argument('--out', type=Path, default=HERE / 'results.json')
    args = parser.parse_args()
    hashes = {p: digest((ORIGINAL / p).read_bytes()) for p in ('stress.py', 'faults/check.py', 'PLAN.md')}
    require(hashes['stress.py'] == OLD['script_sha256'] and hashes['PLAN.md'] == OLD['plan_sha256']
            and hashes['faults/check.py'] == INJECTIONS['script_sha256'], 'old protocol drift')
    base = identity(args.base, None)
    require(base == OLD['installations']['base'], 'baseline drift')
    with TemporaryDirectory(prefix='replay-241-') as temp:
        fault.HERE = Path(temp).resolve()
        inputs, corpus = freeze(fault.HERE, args.uaek)
        report = dict(script_sha256=digest(Path(__file__).read_bytes()), protocol=hashes,
                      draft_helper_sha256=digest((ORIGINAL / 'compare_delivery_stage.py').read_bytes()),
                      trees=VERSIONS, material_commit=MATERIAL, installations=dict(base=base))
        if args.preflight:
            print('Baseline and all 12 material fingerprints checked. No workload executed.')
            return
        require(args.source and args.wheel, '--source and --wheel required')
        run(args, inputs, corpus, report)


if __name__ == '__main__':
    main()
