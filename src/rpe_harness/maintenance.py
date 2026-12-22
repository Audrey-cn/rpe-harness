"""Operational inspection and consistent snapshots of the shared state database.

``doctor`` never writes. ``snapshot`` holds the database write lock, checks
integrity, copies through SQLite's backup API and records the digest and schema
watermark. Legacy (user_version=0) databases are reported, never silently
migrated by these commands.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import tempfile
import time
import uuid
from pathlib import Path

from .file_lock import NOFOLLOW, lock_exclusive
from .storage import (STATE_SCHEMA_VERSION, StateSchemaTooNew, _read_only_database_path,
                      connect_read_only)


def _lock_entries(directory, kind):
    entries = []
    try:
        children = sorted(directory.iterdir())
    except OSError:
        return entries
    for child in children:
        state = 'unsafe'
        try:
            if child.is_symlink() or not child.is_file():
                raise ValueError('not a regular lock file')
            descriptor = os.open(child, os.O_RDONLY | NOFOLLOW)
            try:
                if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                    raise ValueError('not a regular lock file')
                lock_exclusive(descriptor, blocking=False)
                state = 'stale'
            finally:
                os.close(descriptor)
        except BlockingIOError:
            state = 'active'
        except (OSError, ValueError):
            state = 'unsafe'
        entries.append({'kind': kind, 'path': str(child), 'state': state})
    return entries


def _residuals(db_path):
    db_path = Path(db_path)
    leases, staging = [], []
    for suffix, kind in (('.leases', 'run_lease'), ('.execution-leases', 'execution_lease'),
                         ('.operations', 'operation_lock'), ('.recovery', 'recovery_lock')):
        directory = db_path.parent / ('.' + db_path.name + suffix)
        if directory.is_dir() and not directory.is_symlink():
            leases += _lock_entries(directory, kind)
    try:
        for child in sorted(db_path.parent.iterdir()):
            name = child.name
            if name.startswith('.rpe-') and child.is_file() and not child.is_symlink():
                staging.append({'path': str(child), 'kind': 'file',
                                'size': child.stat().st_size})
            elif name.startswith('rpe-review-') and child.is_dir() and not child.is_symlink():
                staging.append({'path': str(child), 'kind': 'directory'})
    except OSError:
        pass
    sidecars = [str(Path(str(db_path) + suffix)) for suffix in ('-wal', '-shm', '-journal')
                if Path(str(db_path) + suffix).exists()]
    return leases, staging, sidecars


def _pending_claims(db):
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                        "AND name='rpe_proposal_executions'").fetchone()
    if not exists:
        return []
    columns = {row[1] for row in db.execute('PRAGMA table_info(rpe_proposal_executions)')}
    fields = ['confirmation_id', 'claimant', 'lease', 'admitted_at'] if {'claimant', 'lease',
              'admitted_at'} <= columns else ['confirmation_id', 'NULL', 'NULL', 'NULL']
    rows = db.execute('SELECT %s FROM rpe_proposal_executions WHERE result IS NULL LIMIT 100'
                      % ','.join(fields)).fetchall()
    return [{'confirmation_id': row[0], 'claimant': row[1], 'lease': row[2],
             'admitted_at': row[3]} for row in rows]


def _claim_layout(db):
    columns = tuple(row[1] for row in db.execute('PRAGMA table_info(rpe_proposal_executions)'))
    legacy = ('confirmation_id', 'event_id', 'result')
    if not columns:
        return 'absent'
    if columns == legacy:
        return 'legacy'
    if columns == legacy + ('claimant', 'lease', 'admitted_at'):
        return 'current'
    return 'unknown'


def doctor_database(db_path):
    """Return (report, exit_code) without creating or modifying any file."""
    path = Path(db_path)
    report = {'status': 'ok', 'db': str(path), 'supported_version': STATE_SCHEMA_VERSION,
              'user_version': None, 'legacy': False, 'integrity': 'not_checked',
              'residual_leases': [], 'residual_staging': [], 'sidecars': [],
              'pending_execution_claims': []}
    try:
        with connect_read_only(path) as db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            report['user_version'] = version
            report['legacy'] = version == 0
            integrity = [row[0] for row in db.execute('PRAGMA integrity_check').fetchall()]
            if integrity == ['ok']:
                report['integrity'] = 'ok'
            else:
                report['integrity'] = 'failed'
                report['integrity_errors'] = integrity[:20]
            layout = report['execution_layout'] = _claim_layout(db)
            if (layout == 'unknown' or (version and layout == 'legacy')
                    or (not version and layout == 'current')
                    or (layout == 'absent' and db.execute(
                        "SELECT 1 FROM sqlite_schema WHERE name='rpe_operations'").fetchone())):
                report.update(status='incomplete', error_code='incomplete_state_schema')
                return report, 1
            report['pending_execution_claims'] = _pending_claims(db)
    except StateSchemaTooNew as exc:
        report.update(exc.to_dict())
        report['status'] = 'state_schema_too_new'
        report['error_code'] = 'state_schema_too_new'
        report['user_version'] = exc.found
        report['legacy'] = False
        return report, 1
    except FileNotFoundError:
        report.update(status='error', error_code='database_missing',
                      error='database file does not exist')
        return report, 2
    except ValueError as exc:
        report.update(status='error', error_code='database_unavailable', error=str(exc))
        return report, 1
    except sqlite3.Error as exc:
        report.update(status='corrupt', error_code='database_corrupt', integrity='failed',
                      error=str(exc))
        return report, 1
    leases, staging, sidecars = _residuals(path)
    report.update(residual_leases=leases, residual_staging=staging, sidecars=sidecars)
    if report['integrity'] != 'ok':
        report['status'] = 'corrupt'
        return report, 1
    if report['legacy']:
        report['status'] = 'legacy'
    return report, 0


def _digest_file(path):
    hasher = hashlib.sha256()
    size = 0
    with open(path, 'rb') as stream:
        while True:
            chunk = stream.read(1024 * 1024)
            if not chunk:
                return hasher.hexdigest(), size
            hasher.update(chunk)
            size += len(chunk)


def _check_integrity(db):
    rows = [row[0] for row in db.execute('PRAGMA integrity_check').fetchall()]
    return rows


def snapshot_database(db_path, out_path):
    """Hold the write lock, verify integrity and copy through the SQLite Backup API."""
    db = Path(db_path)
    out = Path(out_path)
    report = {'status': 'ok', 'db': str(db), 'out': str(out),
              'supported_version': STATE_SCHEMA_VERSION, 'backup_method': 'sqlite_backup_api',
              'user_version': None, 'legacy': False, 'integrity': 'not_checked'}
    try:
        source = _read_only_database_path(db)
    except FileNotFoundError:
        report.update(status='error', error_code='database_missing',
                      error='database file does not exist')
        return report, 2
    except (ValueError, OSError) as exc:
        report.update(status='error', error_code='database_unavailable', error=str(exc))
        return report, 1
    if out.exists() or out.is_symlink():
        report.update(status='error', error_code='output_exists',
                      error='snapshot output already exists')
        return report, 2
    if not out.parent.is_dir():
        report.update(status='error', error_code='output_parent_missing',
                      error='snapshot output parent directory does not exist')
        return report, 2
    if os.path.abspath(out) == os.path.abspath(source):
        report.update(status='error', error_code='output_conflicts_source',
                      error='snapshot output must differ from the database')
        return report, 2
    lock = sqlite3.connect(source, timeout=10)
    try:
        try:
            version = lock.execute('PRAGMA user_version').fetchone()[0]
            if version > STATE_SCHEMA_VERSION:
                raise StateSchemaTooNew(version)
            lock.execute('BEGIN IMMEDIATE')
        except StateSchemaTooNew as exc:
            report.update(exc.to_dict())
            report['status'] = 'state_schema_too_new'
            report['error_code'] = 'state_schema_too_new'
            report['user_version'] = exc.found
            return report, 1
        except sqlite3.Error as exc:
            report.update(status='corrupt' if 'not a database' in str(exc).lower() else 'error',
                          error_code='database_unavailable', integrity='failed', error=str(exc))
            return report, 1
        temporary = out.parent / ('.' + out.name + '.' + uuid.uuid4().hex + '.tmp')
        try:
            reader = sqlite3.connect(source.as_uri() + '?mode=ro', uri=True, timeout=10)
            try:
                reader.execute('PRAGMA query_only=ON')
                integrity = _check_integrity(reader)
                if integrity != ['ok']:
                    report.update(status='corrupt', error_code='database_corrupt',
                                  integrity='failed', integrity_errors=integrity[:20])
                    return report, 1
                report['integrity'] = 'ok'
                copy = sqlite3.connect(temporary)
                try:
                    reader.backup(copy)
                finally:
                    copy.close()
            finally:
                reader.close()
            with connect_read_only(temporary) as copied:
                copied_version = copied.execute('PRAGMA user_version').fetchone()[0]
                if copied_version != version:
                    raise sqlite3.DatabaseError('snapshot schema watermark differs from source')
                copied_integrity = _check_integrity(copied)
                if copied_integrity != ['ok']:
                    raise sqlite3.DatabaseError('snapshot integrity check failed')
            os.chmod(temporary, 0o600)
            os.link(temporary, out)
            temporary.unlink(missing_ok=True)
        except sqlite3.Error as exc:
            temporary.unlink(missing_ok=True)
            report.update(status='corrupt', error_code='database_corrupt', error=str(exc))
            return report, 1
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        finally:
            lock.rollback()
        sha256, size = _digest_file(out)
        report.update(sha256=sha256, size=size, user_version=version, legacy=version == 0,
                      snapshot_user_version=version, created_at=time.time())
        return report, 0
    finally:
        lock.close()


def _host_fingerprint(path):
    # Compare the original projection, excluding only the three new claim fields.
    with connect_read_only(path) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        if db.execute("SELECT 1 FROM sqlite_schema WHERE type IN ('trigger','view')").fetchone():
            raise ValueError('unexpected schema')
        if db.execute('PRAGMA foreign_key_check').fetchone() or _pending_claims(db):
            raise ValueError('unresolved state')
        if db.execute("SELECT 1 FROM runs WHERE status IN ('running','received')").fetchone():
            raise ValueError('active run')
        fingerprints = {}
        for table in ('runs', 'events', 'rpe_operations', 'rpe_proposals',
                      'rpe_confirmations', 'rpe_proposal_executions'):
            fields = 'confirmation_id,event_id,result' if table == 'rpe_proposal_executions' else '*'
            digest = hashlib.sha256()
            for row in db.execute(f'SELECT {fields} FROM {table} ORDER BY rowid'):
                digest.update(repr(row).encode('utf-8') + b'\n')
            fingerprints[table] = digest.hexdigest()
        return fingerprints


def upgrade_copy(db_path, out_path):
    """Prepare an offline Host generation. Never migrate the source or replace a destination."""
    from .host_api import HostAPI
    out = Path(out_path).absolute()
    if out.exists() or out.is_symlink():
        return {'status': 'error', 'error_code': 'output_exists'}, 2
    try:
        with tempfile.TemporaryDirectory(dir=out.parent, prefix='.upgrade-') as folder:
            work = Path(folder) / 'new.sqlite'
            saved, code = snapshot_database(db_path, work)
            if code:
                return saved, code
            before, code = doctor_database(work)
            if code or before.get('execution_layout') not in ('legacy', 'current'):
                raise ValueError('unsupported Host schema')
            records = _host_fingerprint(work)
            HostAPI(work)
            with sqlite3.connect(work) as writer:
                if writer.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0]:
                    raise ValueError('busy ledger')
            writer.close()
            report, code = doctor_database(work)
            if (code or report.get('execution_layout') != 'current'
                    or report['user_version'] != STATE_SCHEMA_VERSION
                    or records != _host_fingerprint(work)):
                raise ValueError('incomplete migration')
            digest, size = _digest_file(work)
            with work.open('r+b') as stream:
                os.fsync(stream.fileno())
            if any(Path(str(out) + suffix).exists() for suffix in ('-wal', '-shm', '-journal')):
                raise ValueError('destination has sidecars')
            os.link(work, out)
            return {'status': 'ok', 'from_version': saved['user_version'],
                    'user_version': STATE_SCHEMA_VERSION, 'sha256': digest,
                    'source_sha256': saved['sha256'], 'size': size, 'integrity': 'ok'}, 0
    except (ValueError, OSError, sqlite3.Error):
        return {'status': 'error', 'error_code': 'upgrade_copy_failed'}, 1


def register_maintenance(commands):
    doctor = commands.add_parser('doctor', help='read-only database integrity and residual state check')
    doctor.add_argument('--db', required=True, help='SQLite database path')
    snapshot = commands.add_parser('snapshot', help='consistent database snapshot under the write lock')
    snapshot.add_argument('--db', required=True, help='SQLite database path')
    snapshot.add_argument('--upgrade-copy', action='store_true',
                          help='create a migrated Host copy for a new generation, with all writers stopped')
    snapshot.add_argument('--out', required=True, help='new snapshot file path')


def dispatch_maintenance(args):
    if args.command == 'doctor':
        report, code = doctor_database(args.db)
    else:
        operation = upgrade_copy if args.upgrade_copy else snapshot_database
        report, code = operation(args.db, args.out)
    print(json.dumps(report, ensure_ascii=False, allow_nan=False))
    return code
