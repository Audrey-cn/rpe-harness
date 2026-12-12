"""Offer a local Hermes slash command for a host-selected CSV. No model tool."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sqlite3
from threading import Lock

from ..delivery import parse_delivery_request, prepare_delivery


_GUIDANCE = {
    'missing_attachment': '请在宿主中选择工作区内的 CSV，再发起去重。',
    'attachment_changed': '所选文件内容已变，请重新选择并核对原件。',
    'attachment_session_mismatch': '请回到选择文件的会话，或为当前会话重新选择文件。',
    'workspace_changed': '请切回选定文件所在的工作区。',
    'output_exists': '目标文件已存在，请换一个新文件名。',
    'invalid_csv_or_key': '请核对 CSV 表头、行宽和去重列，键值不能为空。',
    'catalog_unavailable': '宿主无法加载指定的能力目录，请核对目录和快照。',
    'not_executable': '当前宿主无法执行 CSV 去重，请检查可用合约。',
}


def _reply(status, **fields):
    if message := _GUIDANCE.get(fields.get('reason')):
        fields['message'] = message
    return json.dumps({'status': status, **fields}, ensure_ascii=False)


def _local_session(platform, source, session_key):
    if platform in ('cli', 'desktop'):
        return source is None
    # Electron also routes slash commands through the session authority.
    # Only the local DM transport qualifies, never a messaging adapter.
    if platform != 'local' or not session_key or source is None:
        return False
    try:
        from gateway.config import Platform
        from gateway.session import SessionSource, build_session_key
    except ImportError:
        return False
    return (isinstance(source, SessionSource) and source.platform is Platform.LOCAL
            and source.chat_type == 'dm' and bool(source.chat_id) and not source.is_bot
            and build_session_key(source) == session_key)


def register_delivery(ctx):
    """Freeze the local host's selection at registration, outside command text."""
    db = Path(os.environ['RPE_HERMES_DB'])
    workspace = Path(os.environ['RPE_HERMES_WORKSPACE'])
    owner = os.environ['RPE_HERMES_OWNER']
    attachment = os.environ.get('RPE_HERMES_ATTACHMENT') or None
    expected = os.environ.get('RPE_HERMES_ATTACHMENT_SHA256') or None
    catalog = os.environ.get('RPE_HERMES_CATALOG_ROOT') or None
    snapshot = os.environ.get('RPE_HERMES_SKILL_SNAPSHOT_ID') or None
    bound_session = os.environ.get('RPE_HERMES_SESSION_ID')
    check_workspace = os.environ.get('RPE_HERMES_REQUIRE_SESSION_CWD') == '1'
    session_lock = Lock()
    if not (db.is_absolute() and workspace.is_absolute() and workspace.is_dir()
            and owner.strip() and len(owner.encode()) <= 512):
        raise ValueError('delivery requires an absolute DB, existing workspace and local owner')
    if bool(attachment) != bool(expected) or (attachment and not (
        Path(attachment).is_absolute() and re.fullmatch('[0-9a-f]{64}', expected)
    )):
        raise ValueError('select an absolute CSV path and its SHA-256 together')

    def propose(raw_args, *, session_id=None, platform=None, source=None, session_key=None):
        nonlocal bound_session
        if (not _local_session(platform, source, session_key) or not isinstance(session_id, str)
                or not session_id.strip() or len(session_id.encode()) > 512):
            return _reply('unsupported', reason='local_hermes_session_required')
        try:
            keys, output = parse_delivery_request(raw_args)
        except ValueError:
            return _reply('unsupported', reason='unsupported_request',
                          example='/rpe-csv 按「客户编号」去重，保留首条，另存为 result.csv')
        # A local gateway can multiplex chats. Pin the session at registration or
        # at its first accepted command. Desktop's default cwd may be the user's home.
        if check_workspace and ctx.session_cwd() != str(workspace):
            return _reply('conflict', reason='workspace_changed')
        with session_lock:
            if bound_session is None:
                bound_session = session_id
            if session_id != bound_session:
                return _reply('conflict', reason='attachment_session_mismatch')
        try:
            op = prepare_delivery(
                db_path=db, workspace=workspace, owner=owner, session_id=session_id,
                task=raw_args, attachment=attachment, expected_sha256=expected,
                key_columns=keys, output_path=output, catalog_root=catalog,
                skill_snapshot_id=snapshot,
            )
        except (OSError, ValueError, sqlite3.Error):
            return _reply('conflict', reason='check_host_configuration_and_selection')
        if op['status'] != 'awaiting_confirmation':
            return _reply(op['status'], reason=op.get('reason', 'review_required'))
        # Do not surface the host context, full proposal, or any authority to the chat.
        return _reply(op['status'], operation_id=op['operation_id'], generation=op['generation'],
                      digest=op['digest'], output_path=output, delivery_preview=op['delivery_preview'],
                      message='文件尚未写入。请在独立的宿主审批端核对原件、去重列和输出路径。')

    ctx.register_command('rpe-csv', handler=propose,
                         description='为本地选定的 CSV 创建去重提案，等待宿主确认',
                         args_hint='按「客户编号」去重，保留首条，另存为 result.csv')
