"""Bind a reviewed plan to one audited dispatch decision, including the built-in case.

Only the trusted proposal lifecycle produces these records. Neither event options
nor discovery metadata select a candidate. The worker consumes the very bytes
verified under the activation lock and never resolves a mutable pointer again.
"""
from __future__ import annotations

import json
import re
import sqlite3

from .evolution.candidates import _certificate, _preflight, _prepare_code, _recipe_valid, quarantine_candidate
from .evolution.store import EvolutionStore, digest
from .storage import canonical_json, is_transient_sqlite_error

_SLOTS = {
    ('tabular.deduplicate', 'csv'): ('executor:csv_executor', 'recipe:recipe'),
    ('json.normalize', 'json'): ('executor:json_executor', 'recipe:json_recipe'),
}


class SelectionChanged(ValueError):
    """A reviewed dispatch decision is unavailable, revoked or no longer exact."""

    def __init__(self):
        super().__init__('Execution selection changed or is unavailable. Review a fresh proposal.')


def _inspect(plan, database, db):
    # The caller holds BEGIN IMMEDIATE through the last certificate/byte read
    # and, for confirmation, through the receipt insert. Certificate helpers use
    # read-only connections; no migration, quarantine or activation runs here.
    if not db.in_transaction:
        raise RuntimeError('execution selection requires an activation fence')
    snapshot = {
        'plan_sha256': plan.sha256, 'executor_id': plan.executor_id,
        'executor_revision': plan.executor_revision, 'verifier_revision': plan.verifier_revision,
        'kind': 'registered', 'version_id': None,
        'scope_sha256': digest([str(database), plan.session_id, plan.source_ref]),
        'fallback': None,
    }
    slots = _SLOTS.get((plan.capability, plan.input_format))
    if not slots:
        return snapshot, None
    snapshot.update(kind='builtin', generations={})
    initialized = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                             "AND name='evolution_active'").fetchone()
    for slot in slots:
        pointer = db.execute('SELECT version_id,generation FROM evolution_active WHERE slot=?',
                             (slot,)).fetchone() if initialized else None
        version_id, generation = pointer if pointer else (None, 0)
        if type(generation) is not int or generation < int(bool(pointer)):
            raise SelectionChanged()
        snapshot['generations'][slot] = generation
        if version_id is None:
            continue
        store = EvolutionStore.read_only(database)
        selected = store.get_version(version_id)
        if (selected['state'] != 'active' or selected['version_id'] != version_id
                or selected['component'] + ':' + selected['kind'] != slot):
            raise SelectionChanged()
        content = _certificate(store, selected)
        if plan.contract_version != selected['validation']['revisions']['contract_version']:
            raise SelectionChanged()
        if selected['component'] == 'recipe':
            recipe = json.loads(content)
            _recipe_valid(recipe, selected['kind'])
            actual = plan.verification_parameters()
            fields = ('style', 'constraints') if selected['kind'] == 'json_recipe' else (
                'key_columns', 'constraints', 'sheet', 'keep', 'encoding', 'delimiter')
            if any(recipe.get(key) != actual.get(key) for key in fields):
                return snapshot, None
        snapshot.update(kind='candidate' if selected['component'] == 'executor' else 'recipe',
                        version_id=version_id, content_sha256=selected['content_hash'],
                        certificate_sha256=selected['validation_hash'],
                        fallback='independently_verified_builtin_on_failure')
        if selected.get('provenance'):
            source = selected['provenance']
            snapshot['source'] = {key: source[key] for key in
                                  ('asset_id', 'key_id', 'trust_policy_sha256', 'manifest_sha256')}
        return snapshot, (content, store.owned_root)
    return snapshot, None


def _selection_fault(error):
    """Only structure/digest/state mismatches invalidate a selection. Busy,
    locked and I/O failures are transient: they propagate for a retry instead
    of being burned into a rejected receipt."""
    if isinstance(error, OSError) or is_transient_sqlite_error(error):
        raise error
    raise SelectionChanged() from error


def inspect_selection(plan, database, db):
    try:
        return _inspect(plan, database, db)
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error) as exc:
        _selection_fault(exc)


def check_selection(plan, database, db, expected):
    current, material = inspect_selection(plan, database, db)
    if canonical_json(current) != canonical_json(expected):
        raise SelectionChanged()
    return material


def request_digest(payload):
    # The confirmation and recovery protocol replace the event id only.
    return digest({key: value for key, value in payload.items() if key != 'event_id'})


def review_claim_guard(event_id, source, payload, database=None):
    """A cancelled/consumed review must not gain another claim under a different source."""
    if not re.fullmatch(r'review-[a-f0-9]{64}', event_id):
        return None

    def check(db):
        from .proposal import claim_lease_active as _live_claim_lease
        try:
            row = db.execute('SELECT document FROM rpe_confirmations WHERE confirmation_id=?',
                             (event_id[7:],)).fetchone()
            if not row:
                raise SelectionChanged()
            approval = json.loads(row[0])
            if (digest(approval) != event_id[7:] or approval.get('request_sha256') != request_digest(payload)):
                raise SelectionChanged()
            claim = db.execute('SELECT event_id,result,lease FROM rpe_proposal_executions '
                               'WHERE confirmation_id=?', (event_id[7:],)).fetchone()
            if claim and (claim[0] != event_id or claim[1] is not None or source != 'hermes'):
                raise SelectionChanged()
            if claim and not (claim[2] == 'active'
                              and database and _live_claim_lease(database, event_id[7:])):
                # A claim whose owner lease died is converged, never replayed.
                raise SelectionChanged()
            if db.execute('SELECT 1 FROM events WHERE event_id=?', (event_id,)).fetchone():
                raise SelectionChanged()
        except (sqlite3.Error, TypeError, json.JSONDecodeError) as exc:
            _selection_fault(exc)
    return check


def approval_for_event(store, payload, retry_of):
    """Follow trusted retry reservations back to the content-addressed receipt."""
    event_id = payload['event_id']
    if retry_of is not None:
        with store.connect() as db:
            root = db.execute('SELECT e.event_id FROM recovery_attempts a '
                              'JOIN runs r ON r.run_id=a.root_run_id JOIN events e ON e.id=r.event_fk '
                              'WHERE a.retry_of=? AND a.retry_event_id=?', (retry_of, event_id)).fetchone()
        if not root:
            raise SelectionChanged()
        event_id = root[0]
    if not re.fullmatch(r'review-[a-f0-9]{64}', event_id):
        return None
    from .proposal import ProposalStore
    from .intent import MinimalStateStore
    try:
        proposals = ProposalStore(store.path)
        approval = proposals._get(event_id[7:], confirmation=True)
        proposal = proposals.show(approval['proposal_id'], session_id=approval['session_id'])
        expected = approval.get('execution_selection')
        if (not expected or approval['proposal_sha256'] != proposal['proposal_sha256']
                or canonical_json(expected) != canonical_json(proposal.get('execution_selection'))):
            raise SelectionChanged()
        minimal = MinimalStateStore(store.path).resolve(
            proposal['minimal_state_id'], session_id=approval['session_id'],
            catalog_sha256=proposal['catalog_sha256'])
        if canonical_json({**minimal['request'], 'event_id': payload['event_id']}) != canonical_json(payload):
            raise SelectionChanged()
        return expected
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error) as exc:
        _selection_fault(exc)


def prepare_reviewed(plan, selection, material, store, run_id):
    """Use only the captured bytes. Receipts follow the usual production schema."""
    if material is None:
        return None
    _preflight(plan)
    content, owned_root = material
    if selection['kind'] == 'candidate':
        try:
            prepared = _prepare_code(plan, content, owned_root)
        except (ValueError, OSError, RuntimeError, KeyError) as error:
            # Only a failure of the already authorized producer can take this
            # branch. A revoked policy or changed pointer fails before dispatch.
            quarantine = quarantine_candidate(selection['version_id'], store.path,
                                              'reviewed candidate preparation failed')
            store.step(run_id, 'candidate_fallback', {
                'plan_sha256': plan.sha256, 'quarantine': quarantine,
                'actual_executor': {'kind': 'candidate', 'executor_id': plan.executor_id,
                                    'candidate_version_id': selection['version_id'],
                                    'code_sha256': selection['content_sha256'], 'plan_sha256': plan.sha256},
                'stage': 'execute', 'error': {'type': type(error).__name__}})
            return None
        prepared.update(candidate_version_id=selection['version_id'],
                        candidate_code_sha256=selection['content_sha256'])
    else:
        from .tasks import prepare_plan
        prepared = prepare_plan(plan)
        prepared.update(recipe_version_id=selection['version_id'],
                        recipe_content_sha256=selection['content_sha256'])
    return prepared
