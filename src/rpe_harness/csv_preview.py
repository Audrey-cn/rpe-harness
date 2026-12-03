"""Run two CSV contract orders against private copies of one bounded input."""
from __future__ import annotations

import codecs
import csv
import hashlib
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .execution import cleanup_staging
from .path_binding import read_regular_file
from .tasks import plan_from_request, prepare_plan, verify_plan


MAX_SOURCE_BYTES = 65_536


def _verified_step(directory, step, data, capability, options):
    source = directory / f'input-{step}.csv'
    source.write_bytes(data)
    plan = plan_from_request({
        'schema_version': 2, 'event_id': f'preview-{step}', 'capability': capability,
        'goal': 'Preview CSV order', 'constraints': ['preserve_original', 'preserve_order'],
        'execution': {'input_path': str(source), 'output_path': str(directory / f'output-{step}.csv'),
                      'encoding': 'utf-8', 'delimiter': ',', **options},
    })
    prepared = prepare_plan(plan)
    try:
        verdict = verify_plan(prepared, plan)
        if verdict.get('passed') is not True:
            raise ValueError(f'{capability} preview failed contract verification')
        staged = Path(prepared['staging_path']).read_bytes()
        if hashlib.sha256(staged).hexdigest() != verdict['output_sha256']:
            raise ValueError('preview artifact changed after verification')
        return staged
    finally:
        cleanup_staging(prepared)


def preview_csv_order(source: Path, key_columns: list[str], filter_column: str, filter_value: str) -> dict:
    source = Path(source).expanduser().absolute()
    if source.suffix.lower() != '.csv':
        raise ValueError('CSV order preview requires a .csv source')
    raw = read_regular_file(source, max_bytes=MAX_SOURCE_BYTES)
    if raw.startswith(codecs.BOM_UTF8):
        raise ValueError('CSV order preview requires UTF-8 without a BOM')
    try:
        header = next(csv.reader(io.StringIO(raw.decode('utf-8'), newline=''), strict=True), None)
    except csv.Error as exc:
        raise ValueError('invalid CSV header') from exc
    if not header:
        raise ValueError('CSV order preview requires a header')
    dedup = ('tabular.deduplicate', {'key_columns': key_columns, 'keep': 'first'})
    selection = ('tabular.filter', {'column': filter_column, 'operator': 'equals', 'value': filter_value})
    # Each branch starts from the exact same bytes, even if the caller replaces the original.
    # Contract outputs stay in staging. The temporary tree also owns all intermediate inputs.
    branches = {}
    with TemporaryDirectory(prefix='rpe-csv-order-') as tmp:
        for name, steps in (('dedup_then_filter', (dedup, selection)),
                            ('filter_then_dedup', (selection, dedup))):
            directory = Path(tmp).resolve() / name
            directory.mkdir()
            data = raw
            for index, (capability, options) in enumerate(steps):
                data = _verified_step(directory, index, data, capability, options)
            records = csv.reader(io.StringIO(data.decode('utf-8'), newline=''), strict=True)
            if next(records, None) != header:
                raise ValueError('preview output header differs from the snapshot')
            rows = list(records)
            canonical = json.dumps({'header': header, 'rows': rows}, ensure_ascii=False, sort_keys=True,
                                   separators=(',', ':'), allow_nan=False).encode('utf-8')
            branches[name] = {'rows': rows, 'row_count': len(rows),
                              'rows_sha256': hashlib.sha256(canonical).hexdigest()}
    return {'schema': 'rpe.csv-order-preview/v1', 'status': 'preview_only',
            'source_sha256': hashlib.sha256(raw).hexdigest(), 'key_columns': key_columns,
            'filter_column': filter_column, 'filter_value': filter_value, 'header': header,
            'branches': branches}
