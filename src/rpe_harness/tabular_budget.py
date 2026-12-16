"""Bounded built-in tabular budgets (C-25).

CSV/XLSX processing enforces input, output and archive budgets before any
parser runs. Archive limits count the bytes actually decompressed while
reading, never ``ZipInfo.file_size``; a forged header cannot bypass them.
"""
from __future__ import annotations

import csv
import io
import os
import zipfile

MIB = 1048576
_READ_CHUNK = 65536
_ENV_NAMES = {
    'input_bytes': 'RPE_MAX_INPUT_BYTES',
    'output_bytes': 'RPE_MAX_OUTPUT_BYTES',
    'decompressed_bytes': 'RPE_MAX_DECOMPRESSED_BYTES',
    'compression_ratio': 'RPE_MAX_COMPRESSION_RATIO',
    'archive_members': 'RPE_MAX_ARCHIVE_MEMBERS',
}
_DEFAULTS = {
    'input_bytes': 16 * MIB,
    'output_bytes': 16 * MIB,
    'decompressed_bytes': 64 * MIB,
    'compression_ratio': 100,
    'archive_members': 2048,
}
_UNLIMITED_WARNING = ('csv_input_budget_unlimited: RPE_CSV_MAX_INPUT_BYTES '
                      'disables the 16 MiB CSV input cap at explicit user risk')


class BudgetExceeded(ValueError):
    error_code = 'tabular_budget_exceeded'


def _positive(name, value):
    if type(value) is not int or value < 1:
        raise ValueError(f'{name} must be a positive integer')
    return value


def _env_limit(key):
    raw = os.environ.get(_ENV_NAMES[key])
    if raw is None or raw.strip() == '':
        return _DEFAULTS[key]
    try:
        return _positive(_ENV_NAMES[key], int(raw))
    except ValueError as error:
        raise ValueError(f'{_ENV_NAMES[key]} must be a positive integer') from error


def limits():
    return {key: _env_limit(key) for key in _DEFAULTS}


def csv_input_limit():
    """(limit or None, warnings). Only an explicit user setting lifts the cap."""
    raw = os.environ.get('RPE_CSV_MAX_INPUT_BYTES')
    if raw is None or raw.strip() == '':
        return _env_limit('input_bytes'), []
    if raw.strip().lower() == 'unlimited':
        return None, [_UNLIMITED_WARNING]
    try:
        return _positive('RPE_CSV_MAX_INPUT_BYTES', int(raw)), []
    except ValueError as error:
        raise ValueError('RPE_CSV_MAX_INPUT_BYTES must be a positive integer '
                         "or 'unlimited'") from error


def input_limit(fmt):
    if fmt == 'csv':
        return csv_input_limit()[0]
    return _env_limit('input_bytes')


def check_input(fmt, data):
    """Reject over-budget input before any parser sees it."""
    limit = input_limit(fmt)
    if limit is not None and len(data) > limit:
        raise BudgetExceeded(f'input exceeds the {limit}-byte budget')
    if fmt == 'xlsx':
        check_archive(data)


def check_output(size):
    limit = _env_limit('output_bytes')
    if size > limit:
        raise BudgetExceeded(f'output exceeds the {limit}-byte budget')
    return size


def check_archive(data):
    """Stream every member; reject before openpyxl can inflate anything."""
    limits_ = limits()
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as error:
        raise ValueError('invalid xlsx archive') from error
    with archive:
        members = archive.infolist()
        if len(members) > limits_['archive_members']:
            raise BudgetExceeded(
                f'archive exceeds the {limits_["archive_members"]}-member budget')
        total = 0
        for member in members:
            try:
                with archive.open(member) as stream:
                    while True:
                        chunk = stream.read(_READ_CHUNK)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > limits_['decompressed_bytes']:
                            raise BudgetExceeded(
                                'archive exceeds the '
                                f'{limits_["decompressed_bytes"]}-byte decompression budget')
            except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as error:
                raise ValueError('invalid xlsx archive') from error
        if data and total / len(data) > limits_['compression_ratio']:
            raise BudgetExceeded(
                f'archive exceeds the {limits_["compression_ratio"]}:1 compression-ratio budget')


def iter_csv(data, encoding, delimiter):
    """Streaming row reader over already-bounded bytes (no full record list)."""
    text = io.TextIOWrapper(io.BytesIO(data), encoding=encoding, newline='')
    return csv.reader(text, delimiter=delimiter, strict=True)
