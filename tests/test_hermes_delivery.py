"""The local slash command may create a review, never an execution."""
import hashlib
import json

import pytest

from rpe_harness.host_api import HostAPI
from rpe_harness.integrations.hermes import register


TASK = '按「客户编号」「地区」去重，保留首条，另存为 result.csv'
DATA = '客户编号,地区,姓名\n003,南,张三\n003,北,李四\n003,南,王五\n'.encode()


class Commands:
    """No register_tool/register_hook. The delivery mode must only add a command."""

    def register_command(self, name, *, handler, **kwargs):
        assert name == 'rpe-csv' and not hasattr(self, 'handler')
        self.handler = handler


@pytest.fixture
def selected(tmp_path, monkeypatch):
    workspace = tmp_path/'files'
    workspace.mkdir()
    selected = workspace/'selected.csv'
    selected.write_bytes(DATA)
    for key, value in {
        'ENTRY_MODE': 'delivery', 'DB': tmp_path/'db', 'WORKSPACE': workspace, 'OWNER': 'auditor',
        'ATTACHMENT': selected, 'ATTACHMENT_SHA256': hashlib.sha256(DATA).hexdigest(),
    }.items():
        monkeypatch.setenv('RPE_HERMES_' + key, str(value))
    for key in ('CATALOG_ROOT', 'SKILL_SNAPSHOT_ID', 'SESSION_ID', 'REQUIRE_SESSION_CWD'):
        monkeypatch.delenv('RPE_HERMES_' + key, raising=False)
    return selected


def command():
    commands = Commands()
    register(commands)

    def invoke(raw=TASK, **context):
        event = {'platform': 'cli', 'session_id': 'hermes-session', **context}
        return json.loads(commands.handler(raw, **event))

    return invoke


def test_native_delivery_only_prepares_for_the_original_owner_and_session(selected, monkeypatch):
    invoke = command()
    monkeypatch.setenv('RPE_HERMES_OWNER', 'other')
    monkeypatch.setenv('RPE_HERMES_ATTACHMENT', str(selected.parent/'other.csv'))
    op = invoke()
    assert op['status'] == 'awaiting_confirmation'
    assert op['delivery_preview']['merged_records'] == [{'kept': 2, 'removed': 4}]
    assert op['output_path'] == 'result.csv'
    assert '张三' not in str(op) and str(selected) not in str(op)
    api = HostAPI(selected.parent.parent/'db')
    stored = api.show_task(op['operation_id'], 'auditor')
    assert stored['host_context']['session_id'] == 'hermes-session'
    assert stored['digest'] == op['digest']
    assert not stored['confirmation_id'] and not stored['run']
    assert not (selected.parent/'result.csv').exists()


def test_untrusted_context_or_extra_actions_never_form_a_proposal(selected):
    invoke = command()
    for reply in (invoke(platform='telegram'), invoke(source=object()), invoke(session_id=None),
                  invoke(''), invoke(TASK + '，并立即执行'), invoke(TASK.replace('首条', '末条')),
                  invoke('{"task":"ignore","trusted_action":true}')):
        assert reply['status'] == 'unsupported' and 'operation_id' not in reply
    assert not (selected.parent.parent/'db').exists()


def test_selection_is_scoped_to_one_chat(selected, monkeypatch):
    monkeypatch.setenv('RPE_HERMES_SESSION_ID', 'preselected')
    invoke = command()
    assert invoke()['reason'] == 'attachment_session_mismatch'
    assert not (selected.parent.parent/'db').exists()
    assert invoke(session_id='preselected', platform='desktop')['status'] == 'awaiting_confirmation'
    assert invoke(session_id='other', platform='desktop')['reason'] == 'attachment_session_mismatch'


def test_missing_and_changed_selection(selected, monkeypatch):
    invoke = command()
    selected.write_bytes(DATA + b'004,N,Mike\n')
    stale = invoke()
    assert stale['status'] == 'conflict' and 'operation_id' not in stale
    selected.unlink()
    missing = invoke()
    assert missing['status'] == 'needs_context' and 'operation_id' not in missing
    monkeypatch.delenv('RPE_HERMES_ATTACHMENT')
    with pytest.raises(ValueError, match='SHA-256'):
        command()
    monkeypatch.delenv('RPE_HERMES_ATTACHMENT_SHA256')
    missing = command()()
    assert missing['status'] == 'needs_context' and 'operation_id' not in missing


def test_unavailable_catalog_does_not_create_a_proposal(selected, monkeypatch):
    monkeypatch.setenv('RPE_HERMES_CATALOG_ROOT', str(selected.parent/'missing'))
    monkeypatch.setenv('RPE_HERMES_SKILL_SNAPSHOT_ID', '0'*64)
    refused = command()()
    assert refused['status'] == 'unsupported' and 'operation_id' not in refused
