"""Zero-dependency local approval inbox (CLI + loopback Web UI) for RPE-Harness.

Closes the MCP human-in-the-loop last mile: models draft proposals via MCP
(`rpe_start_task`), and the human reviews and approves/cancels them out-of-band
from this trusted host process.

Web approval requires a one-time pairing code printed to the trusted TTY (or
preset in a 0600 file for explicit headless operation) exchanged for an
HttpOnly session cookie plus a per-session CSRF token. Loopback and CSRF alone
are never authentication. An optional 0600 bearer token is experimental only
(it protects against other OS users, not same-UID code) and is never counted as
trusted human confirmation.
"""
from __future__ import annotations

import hmac
import html
import json
import secrets
import socket
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .host_api import HostAPI, TrustedHostAction
from .proposal import render_review
from .runtime import default_db_path
from .storage import read_private_secret_file

_LOOPBACK_HOSTS = frozenset({'127.0.0.1', 'localhost', '::1'})
_SESSION_COOKIE = 'rpe_inbox_session'
_FAILURE_STATUSES = frozenset({'forbidden', 'stale', 'conflict', 'revoked', 'unsupported',
                               'needs_context', 'rejected', 'too_late', 'error'})


def _error_payload(exc: Exception) -> dict[str, Any]:
    return {'status': 'error',
            'error_code': 'database_error' if isinstance(exc, sqlite3.Error) else 'runtime_error',
            'error': str(exc)}


def _localized_en(document: Any) -> str | None:
    if not isinstance(document, dict) or 'source' not in document:
        return None
    try:
        return render_review(document, locale='en')
    except (KeyError, TypeError, ValueError):
        return None


def _outcome_details(result: dict[str, Any]) -> dict[str, Any]:
    run = result.get('run') if isinstance(result.get('run'), dict) else {}
    execution = (result.get('execution_result')
                 if isinstance(result.get('execution_result'), dict) else {})
    verification = run.get('verification') or execution.get('verification')
    artifact = result.get('artifact') or run.get('artifact')
    error = execution.get('error') or result.get('error')
    status = result.get('status')
    if error is None and status not in ('succeeded', 'cancelled', 'confirmed', 'awaiting_confirmation'):
        error = result.get('reason') or result.get('error_code')
    return {'status': status, 'artifact': artifact, 'verification': verification,
            'delivery_verdict': result.get('delivery_verdict'), 'error': error}


def _print_outcome(result: dict[str, Any]) -> None:
    details = _outcome_details(result)
    print(f"-> status: {details['status']}")
    artifact = details['artifact']
    if isinstance(artifact, dict) and artifact.get('path'):
        print(f"   artifact: {artifact['path']}")
        if artifact.get('sha256'):
            print(f"   artifact_sha256: {artifact['sha256']}")
    else:
        print('   artifact: none')
    verification = details['verification']
    if isinstance(verification, dict):
        print('   verification: ' + json.dumps(verification, ensure_ascii=False, sort_keys=True))
    else:
        print('   verification: none')
    if details['delivery_verdict'] is not None:
        print('   delivery_verdict: ' + json.dumps(details['delivery_verdict'], ensure_ascii=False,
                                                    sort_keys=True))
    error = details['error']
    print('   error: ' + ('null' if error is None else json.dumps(error, ensure_ascii=False, sort_keys=True)))


def list_pending(api: HostAPI, *, owner: str | None = None) -> list[dict[str, Any]]:
    """Return all operations currently awaiting human confirmation."""
    with api._connect() as db:
        if owner is not None:
            rows = db.execute(
                'SELECT * FROM rpe_operations WHERE owner=? AND cancelled=0 AND confirmation_id IS NULL '
                'ORDER BY rowid DESC',
                (owner,),
            ).fetchall()
        else:
            rows = db.execute(
                'SELECT * FROM rpe_operations WHERE cancelled=0 AND confirmation_id IS NULL '
                'ORDER BY rowid DESC'
            ).fetchall()
    pending: list[dict[str, Any]] = []
    for row in rows:
        view = api._view(dict(row))
        if view.get('status') != 'awaiting_confirmation':
            continue
        proposal = view.get('proposal') or {}
        draft = view.get('draft') or {}
        execution = draft.get('execution') if isinstance(draft, dict) else {}
        pending.append({
            'operation_id': view['operation_id'],
            'owner': view['owner'],
            'generation': view['generation'],
            'digest': view['digest'],
            'status': view['status'],
            'capability': draft.get('capability') if isinstance(draft, dict) else None,
            'input_path': execution.get('input_path') if isinstance(execution, dict) else None,
            'output_path': execution.get('output_path') if isinstance(execution, dict) else None,
            'summary': proposal.get('summary') or (view.get('source') or {}).get('raw') or '',
            'summary_en': _localized_en(proposal),
            'host_context': view.get('host_context') or {},
        })
    return pending


def list_recent(api: HostAPI, *, owner: str | None = None) -> list[dict[str, Any]]:
    """Keep approved and terminal operations visible after they leave the pending list."""
    with api._connect() as db:
        # Filter pending work before the bounded history window. Confirmation
        # receipts also cover a crash before the operation linkage was repaired.
        query = ("SELECT o.* FROM rpe_operations o JOIN rpe_proposals p "
                 "ON p.proposal_id=o.proposal_id WHERE (o.cancelled=1 "
                 "OR o.confirmation_id IS NOT NULL OR EXISTS "
                 "(SELECT 1 FROM rpe_confirmations c WHERE c.proposal_id=o.proposal_id) "
                 "OR json_extract(CAST(p.document AS TEXT), '$.status') "
                 "<> 'awaiting_confirmation')")
        parameters = ()
        if owner is not None:
            query += ' AND o.owner=?'
            parameters = (owner,)
        rows = db.execute(query + ' ORDER BY o.rowid DESC LIMIT 50', parameters).fetchall()
    recent = []
    for row in rows:
        view = api._view(dict(row))
        if view['status'] == 'awaiting_confirmation':
            continue
        draft = view.get('draft') or {}
        proposal = view.get('proposal') or {}
        run = view.get('run') or {}
        result = run or view.get('execution_result') or {}
        execution = view.get('execution_result') if isinstance(view.get('execution_result'), dict) else {}
        recent.append({
            'operation_id': view['operation_id'], 'owner': view['owner'],
            'generation': view['generation'], 'digest': view['digest'], 'status': view['status'],
            'capability': draft.get('capability'),
            'summary': proposal.get('summary') or (view.get('source') or {}).get('raw') or '',
            'summary_en': _localized_en(proposal),
            'artifact': view.get('artifact'),
            'verification': run.get('verification') or execution.get('verification'),
            'delivery_verdict': view.get('delivery_verdict'),
            'error': result.get('error'),
        })
    return recent


def approve_and_execute(
    api: HostAPI,
    *,
    operation_id: str,
    owner: str,
    digest: str,
    generation: int,
    actor: str = 'local-inbox',
    timeout: int = 60,
) -> dict[str, Any]:
    """Host-side trusted confirmation followed by deterministic verified execution."""
    action = TrustedHostAction(
        owner=owner,
        operation_id=operation_id,
        generation=generation,
        digest=digest,
        actor=actor,
        action='confirm',
    )
    confirmed = api.confirm_task(operation_id, digest, action)
    if confirmed.get('status') != 'confirmed':
        return confirmed
    return api.execute_task(
        operation_id,
        owner,
        confirmation_id=confirmed['confirmation_id'],
        timeout=timeout,
    )


def reject_operation(
    api: HostAPI,
    *,
    operation_id: str,
    owner: str,
    generation: int,
    reason: str = 'rejected-in-inbox',
) -> dict[str, Any]:
    return api.cancel_task(operation_id, generation, owner=owner, reason=reason)


class InboxAuth:
    """One-time pairing codes, short-lived sessions and per-session CSRF tokens."""

    def __init__(
        self,
        *,
        owner: str | None = None,
        pairing_code: str | None = None,
        pairing_ttl: float = 120.0,
        session_ttl: float = 3600.0,
        max_attempts: int = 5,
        rate_limit: int = 10,
        rate_window: float = 60.0,
        experimental_token: str | None = None,
        clock=time.monotonic,
    ) -> None:
        if not 0 < float(pairing_ttl) <= 600:
            raise ValueError('pairing TTL must be between 0 and 600 seconds')
        if type(max_attempts) is not int or max_attempts < 1:
            raise ValueError('max_attempts must be a positive integer')
        if type(rate_limit) is not int or rate_limit < 1 or float(rate_window) <= 0:
            raise ValueError('rate limit configuration is invalid')
        if experimental_token is not None and (type(experimental_token) is not str or not experimental_token):
            raise ValueError('experimental token must be nonempty text')
        self.owner = owner
        self.pairing_ttl = float(pairing_ttl)
        self.session_ttl = float(session_ttl)
        self.max_attempts = max_attempts
        self.rate_limit = rate_limit
        self.rate_window = float(rate_window)
        self.experimental_token = experimental_token
        self.clock = clock
        self._lock = threading.Lock()
        self._pairing_code: str | None = None
        self._pairing_expires = 0.0
        self._failures = 0
        self._attempts: list[float] = []
        self._sessions: dict[str, dict[str, Any]] = {}
        if pairing_code is not None:
            self.issue_pairing_code(pairing_code)

    def issue_pairing_code(self, code: str | None = None) -> str:
        value = secrets.token_urlsafe(12) if code is None else code
        if type(value) is not str or not 8 <= len(value) <= 256:
            raise ValueError('pairing code must be 8 to 256 characters')
        with self._lock:
            self._pairing_code = value
            self._pairing_expires = self.clock() + self.pairing_ttl
            self._failures = 0
        return value

    def _prune_sessions(self, now: float) -> None:
        expired = [token for token, session in self._sessions.items() if session['expires'] <= now]
        for token in expired:
            del self._sessions[token]

    def pair(self, code: Any) -> tuple[str, dict[str, Any] | None]:
        with self._lock:
            now = self.clock()
            self._attempts = [stamp for stamp in self._attempts if now - stamp < self.rate_window]
            if len(self._attempts) >= self.rate_limit:
                return 'rate_limited', None
            self._attempts.append(now)
            if self._pairing_code is None:
                return 'invalid', None
            if now >= self._pairing_expires:
                self._pairing_code = None
                return 'invalid', None
            if (type(code) is not str or
                    not hmac.compare_digest(code.encode('utf-8'), self._pairing_code.encode('utf-8'))):
                self._failures += 1
                if self._failures >= self.max_attempts:
                    self._pairing_code = None
                return 'invalid', None
            self._pairing_code = None
            self._failures = 0
            self._prune_sessions(now)
            token = secrets.token_urlsafe(32)
            session = {'token': token, 'csrf': secrets.token_urlsafe(24),
                       'owner': self.owner, 'expires': now + self.session_ttl}
            self._sessions[token] = session
            return 'paired', session

    def session_from_cookie(self, cookie_header: str | None) -> dict[str, Any] | None:
        if not isinstance(cookie_header, str) or not cookie_header:
            return None
        presented = None
        for part in cookie_header.split(';'):
            name, _, value = part.strip().partition('=')
            if name == _SESSION_COOKIE:
                if presented is not None:
                    return None
                presented = value
        if not presented:
            return None
        with self._lock:
            session = self._sessions.get(presented)
            if session is None:
                return None
            if session['expires'] <= self.clock():
                del self._sessions[presented]
                return None
            return dict(session)

    @staticmethod
    def verify_csrf(session: dict[str, Any], provided: str | None) -> bool:
        return (type(provided) is str and bool(provided) and
                hmac.compare_digest(provided.encode('utf-8'), session['csrf'].encode('utf-8')))

    def experimental_authorized(self, authorization: str | None) -> bool:
        if self.experimental_token is None or not isinstance(authorization, str):
            return False
        expected = 'Bearer ' + self.experimental_token
        return hmac.compare_digest(authorization.encode('utf-8'), expected.encode('utf-8'))


def _render_pair_html() -> str:
    return """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>RPE-Harness Local Approval Inbox - Pairing</title>
<style>
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif; background:#090d16; color:#f8fafc; padding:24px; }
  .wrap { max-width:520px; margin:48px auto; border:1px solid #1e293b; border-radius:12px; padding:24px; background:#0f172a; }
  input { width:100%; box-sizing:border-box; padding:10px; margin:12px 0; border-radius:8px; border:1px solid #334155; background:#060a12; color:#f8fafc; }
  button { border:none; border-radius:8px; padding:9px 16px; font-weight:600; cursor:pointer; background:#22d3ee; color:#042f2e; }
  .meta { font-family:ui-monospace,Menlo,monospace; font-size:12px; color:#94a3b8; }
</style>
</head>
<body>
<div class="wrap">
  <h1>RPE-Harness · Approval Inbox Pairing</h1>
  <div class="meta">Enter the one-time pairing code shown in the trusted terminal.</div>
  <input id="code" autocomplete="off" spellcheck="false" />
  <button onclick="pair()">Pair this browser</button>
  <div id="status" class="meta"></div>
</div>
<script>
async function pair() {
  const status = document.getElementById('status');
  try {
    const res = await fetch('/api/pair', {method:'POST', headers:{'Content-Type':'application/json'},
      body: JSON.stringify({code: document.getElementById('code').value.trim()})});
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
    location.reload();
  } catch (error) {
    status.textContent = 'Pairing failed: ' + error.message;
  }
}
</script>
</body>
</html>"""


def _render_html(csrf_token: str, db_path: Path) -> str:
    escaped_db = html.escape(str(db_path))
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>RPE-Harness Local Approval Inbox</title>
<style>
  :root {{ color-scheme: dark; --bg:#090d16; --card:#0f172a; --line:#1e293b; --fg:#f8fafc; --muted:#94a3b8; --cyan:#22d3ee; --green:#10b981; --red:#f43f5e; }}
  body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif; background:var(--bg); color:var(--fg); padding:24px; }}
  .wrap {{ max-width:920px; margin:0 auto; }}
  header {{ display:flex; justify-content:space-between; align-items:center; border-bottom:1px solid var(--line); padding-bottom:16px; margin-bottom:20px; }}
  h1 {{ margin:0; font-size:20px; color:var(--cyan); }}
  .meta {{ font-family:ui-monospace,Menlo,monospace; font-size:12px; color:var(--muted); }}
  .card {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:16px; margin-bottom:14px; }}
  .row {{ display:flex; justify-content:space-between; gap:12px; flex-wrap:wrap; margin-bottom:8px; }}
  .badge {{ font-family:ui-monospace,Menlo,monospace; font-size:12px; padding:2px 8px; border-radius:999px; background:#111c33; border:1px solid #334155; color:var(--cyan); }}
  pre {{ background:#060a12; border:1px solid var(--line); padding:10px; border-radius:8px; overflow:auto; font-size:12px; color:#cbd5e1; white-space:pre-wrap; }}
  .actions {{ display:flex; gap:10px; margin-top:12px; }}
  button {{ border:none; border-radius:8px; padding:8px 14px; font-weight:600; cursor:pointer; font-size:13px; }}
  .btn-ok {{ background:var(--green); color:#042f2e; }}
  .btn-no {{ background:var(--red); color:#fff1f2; }}
  .empty {{ text-align:center; padding:48px; color:var(--muted); border:1px dashed var(--line); border-radius:12px; }}
  #toast {{ position:fixed; bottom:20px; right:20px; background:#111827; border:1px solid var(--cyan); padding:10px 14px; border-radius:8px; display:none; font-size:13px; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div>
      <h1>⚡ RPE-Harness · Local Approval Inbox</h1>
      <div class="meta">DB: {escaped_db} · Loopback-only · Paired Session</div>
    </div>
    <button onclick="refresh()" style="background:#1e293b;color:#e2e8f0">Refresh</button>
  </header>
  <div id="list"></div>
  <h2 style="font-size:16px">Recent operations</h2>
  <div id="recent"></div>
</div>
<div id="toast"></div>
<script>
const CSRF = {json.dumps(csrf_token)};
function toast(msg) {{
  const el = document.getElementById('toast');
  el.textContent = msg; el.style.display = 'block';
  setTimeout(() => el.style.display = 'none', 3500);
}}
async function act(endpoint, payload) {{
  try {{
    const res = await fetch(endpoint, {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json', 'X-RPE-CSRF': CSRF }},
      body: JSON.stringify(payload),
    }});
    const data = await res.json();
    const error = typeof data.error === 'string' ? data.error : data.error && (data.error.message || JSON.stringify(data.error));
    if (!res.ok) throw new Error(error || `HTTP ${{res.status}}`);
    const verification = data.verification && typeof data.verification === 'object'
      ? ' · verification=' + (data.verification.passed === true ? 'passed' : 'failed') : '';
    toast((data.status || 'done') + verification + (error ? ': ' + error : '') + (data.artifact && data.artifact.path ? ' → ' + data.artifact.path : ''));
    await refresh();
  }} catch (error) {{
    toast('Error: ' + error.message);
  }}
}}
function renderItems(id, items, pending) {{
  const root = document.getElementById(id);
  root.innerHTML = '';
  if (!items || !items.length) {{
    root.innerHTML = '<div class="empty">' + (pending ? 'No pending tasks awaiting confirmation.' : 'No recent operations.') + '</div>';
    return;
  }}
  for (const item of items) {{
    const card = document.createElement('div'); card.className = 'card';
    card.innerHTML = `
      <div class="row">
        <strong></strong>
        <span class="badge"></span>
      </div>
      <div class="meta"></div>
      <pre></pre>
      ${{pending ? `<div class="actions">
        <button class="btn-ok">Approve &amp; Execute</button>
        <button class="btn-no">Cancel</button>
      </div>` : ''}}`;
    card.querySelector('strong').textContent = item.capability || 'task';
    card.querySelector('.badge').textContent = `owner: ${{item.owner}} · gen ${{item.generation}} · ${{item.status}}`;
    card.querySelector('.meta').textContent = `op: ${{item.operation_id}} · digest: ${{String(item.digest || '').slice(0,16)}}…`;
    const detail = [item.summary || '(no summary)'];
    if (item.error) detail.push(typeof item.error === 'string' ? item.error : JSON.stringify(item.error));
    if (item.verification) detail.push('Verification: ' + (item.verification.passed === true ? 'passed' : 'failed'));
    if (item.delivery_verdict) detail.push('Delivery verdict: ' + (item.delivery_verdict.passed === true ? 'passed' : 'failed'));
    if (item.artifact && item.artifact.path) detail.push('Artifact: ' + item.artifact.path);
    card.querySelector('pre').textContent = detail.join('\\n');
    if (pending) {{
      card.querySelector('.btn-ok').onclick = () => act('/api/approve', {{
        operation_id: item.operation_id, owner: item.owner, digest: item.digest, generation: item.generation
      }});
      card.querySelector('.btn-no').onclick = () => act('/api/cancel', {{
        operation_id: item.operation_id, owner: item.owner, generation: item.generation
      }});
    }}
    root.appendChild(card);
  }}
}}
async function refresh() {{
  try {{
    const res = await fetch('/api/pending');
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || `HTTP ${{res.status}}`);
    renderItems('list', data.pending, true);
    renderItems('recent', data.recent, false);
  }} catch (error) {{
    toast('Error: ' + error.message);
  }}
}}
refresh();
setInterval(refresh, 3000);
</script>
</body>
</html>"""


class InboxHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], api: HostAPI, *, owner: str | None = None,
                 pairing_code: str | None = None, pairing_ttl: float = 120.0,
                 session_ttl: float = 3600.0, max_attempts: int = 5,
                 rate_limit: int = 10, rate_window: float = 60.0,
                 experimental_token: str | None = None, clock=time.monotonic) -> None:
        if address[0] not in _LOOPBACK_HOSTS:
            raise ValueError('local approval inbox must bind to loopback only (127.0.0.1 / localhost / ::1)')
        self.api = api
        self.owner_filter = owner
        self.auth = InboxAuth(owner=owner, pairing_code=pairing_code, pairing_ttl=pairing_ttl,
                              session_ttl=session_ttl, max_attempts=max_attempts,
                              rate_limit=rate_limit, rate_window=rate_window,
                              experimental_token=experimental_token, clock=clock)
        # Keep the requested name: binding localhost may resolve to 127.0.0.1.
        self.bind_host = address[0]
        self.address_family = socket.AF_INET6 if address[0] == '::1' else socket.AF_INET
        super().__init__(address, InboxHandler)


class InboxHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return

    def end_headers(self) -> None:
        # Applies to JSON, HTML, and BaseHTTPRequestHandler's own error responses.
        self.send_header('Content-Security-Policy', "frame-ancestors 'none'")
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Cache-Control', 'no-store')
        super().end_headers()

    def _trusted_request(self, *, post: bool = False) -> bool:
        hosts = self.headers.get_all('Host', [])
        try:
            if len(hosts) != 1 or any(char.isspace() for char in hosts[0]):
                raise ValueError('invalid Host')
            host = urlsplit('//' + hosts[0])
            bound_host = getattr(self.server, 'bind_host', self.server.server_address[0])
            if (host.hostname not in _LOOPBACK_HOSTS or host.hostname != bound_host.lower()
                    or host.username is not None
                    or host.password is not None or host.path or host.query or host.fragment
                    or host.netloc != hosts[0]
                    or (host.port if host.port is not None else 80) != self.server.server_port):
                raise ValueError('invalid Host')
            if post:
                fetch_sites = self.headers.get_all('Sec-Fetch-Site', [])
                if (len(fetch_sites) > 1 or any(value.strip().lower() not in
                        {'same-origin', 'same-site', 'none'} for value in fetch_sites)):
                    raise ValueError('cross-site or invalid fetch metadata')
                origins = self.headers.get_all('Origin', [])
                if origins:
                    if len(origins) != 1 or any(char.isspace() for char in origins[0]):
                        raise ValueError('invalid Origin')
                    origin = urlsplit(origins[0])
                    if (origin.scheme != 'http' or origin.hostname != host.hostname
                            or origin.username is not None or origin.password is not None
                            or origin.path or origin.query or origin.fragment
                            or (origin.port if origin.port is not None else 80) != self.server.server_port):
                        raise ValueError('cross-origin request')
        except ValueError:
            self._send_json(403, {'error': 'untrusted Host or request origin'})
            return False
        return True

    def _send_json(self, code: int, payload: Any, headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, code: int, page: str) -> None:
        body = page.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get('Content-Length') or '0')
        if length <= 0 or length > 65536:
            raise ValueError('invalid request body size')
        data = json.loads(self.rfile.read(length).decode('utf-8'))
        if not isinstance(data, dict):
            raise ValueError('request body must be a JSON object')
        return data

    def _session(self) -> dict[str, Any] | None:
        auth = getattr(self.server, 'auth', None)
        if auth is None:
            return None
        return auth.session_from_cookie(self.headers.get('Cookie'))

    def do_GET(self) -> None:
        if not self._trusted_request():
            return
        try:
            self._handle_get()
        except (sqlite3.Error, RuntimeError) as exc:
            self._send_json(500, _error_payload(exc))

    def _handle_get(self) -> None:
        if self.path == '/':
            session = self._session()
            if session is None:
                self._send_html(200, _render_pair_html())
                return
            self._send_html(200, _render_html(session['csrf'], self.server.api.db_path))
            return
        if self.path == '/api/pending':
            if self._session() is None:
                self._send_json(401, {'error': 'pairing required'})
                return
            self._send_json(200, {
                'pending': list_pending(self.server.api, owner=self.server.owner_filter),
                'recent': list_recent(self.server.api, owner=self.server.owner_filter),
            })
            return
        self._send_json(404, {'error': 'not found'})

    def do_POST(self) -> None:
        if not self._trusted_request(post=True):
            return
        try:
            if self.path == '/api/pair':
                body = self._read_json()
                status, session = self.server.auth.pair(body.get('code'))
                if status == 'paired' and session is not None:
                    cookie = (f'{_SESSION_COOKIE}={session["token"]}; HttpOnly; SameSite=Strict; '
                              f'Path=/; Max-Age={int(self.server.auth.session_ttl)}')
                    self._send_json(200, {'status': 'paired', 'csrf_token': session['csrf']},
                                    headers={'Set-Cookie': cookie})
                elif status == 'rate_limited':
                    self._send_json(429, {'error': 'pairing rate limit exceeded; retry later'})
                else:
                    self._send_json(403, {'error': 'invalid, expired, or exhausted pairing code'})
                return
            session = self._session()
            experimental = False
            if session is None:
                if self.server.auth.experimental_authorized(self.headers.get('Authorization')):
                    experimental = True
                else:
                    self._send_json(401, {'error': 'pairing required'})
                    return
            elif not self.server.auth.verify_csrf(session, self.headers.get('X-RPE-CSRF')):
                self._send_json(403, {'error': 'missing or invalid CSRF token'})
                return
            if self.path not in ('/api/approve', '/api/cancel'):
                self._send_json(404, {'error': 'not found'})
                return
            body = self._read_json()
            owner = body.get('owner')
            if not isinstance(owner, str) or not owner:
                raise ValueError('owner must be nonempty text')
            if self.server.owner_filter is not None and owner != self.server.owner_filter:
                self._send_json(403, {'error': 'owner does not match this inbox filter'})
                return
            actor = 'local-inbox-experimental-token' if experimental else 'local-inbox-web'
            if self.path == '/api/approve':
                res = approve_and_execute(
                    self.server.api,
                    operation_id=body['operation_id'],
                    owner=owner,
                    digest=body['digest'],
                    generation=int(body['generation']),
                    actor=actor,
                )
            else:
                res = reject_operation(
                    self.server.api,
                    operation_id=body['operation_id'],
                    owner=owner,
                    generation=int(body['generation']),
                    reason=body.get('reason') or 'rejected-in-web-inbox',
                )
            if experimental:
                res = {**res, 'experimental_auth': True, 'trusted_human_confirmation': False}
            self._send_json(200, res)
        except (KeyError, ValueError, TypeError) as exc:
            self._send_json(400, {'error': str(exc)})
        except (sqlite3.Error, RuntimeError) as exc:
            self._send_json(500, _error_payload(exc))


def _read_pairing_file(path: str) -> str:
    return read_private_secret_file(path, min_length=8, max_bytes=4096)


def register_inbox(subparsers) -> None:
    inbox = subparsers.add_parser(
        'inbox',
        help='review and approve/cancel pending MCP/HostAPI tasks from the trusted host',
    )
    inbox.add_argument('--db', help='SQLite path; default ~/.local/share/rpe-harness/runs.sqlite')
    inbox.add_argument('--owner', help='optional filter by owner')
    inbox.add_argument('--json', action='store_true', help='list pending operations as JSON and exit')
    inbox.add_argument('--web', action='store_true', help='launch zero-dep loopback Web Approval UI')
    inbox.add_argument('--host', default='127.0.0.1', help='loopback bind host (default 127.0.0.1)')
    inbox.add_argument('--port', type=int, default=18401, help='loopback bind port (default 18401)')
    inbox.add_argument('--allow-headless', action='store_true',
                       help='explicit no-TTY ops mode; authentication is still required')
    inbox.add_argument('--pairing-file',
                       help='0600 file with a preset short-TTL one-time pairing code (headless only)')
    inbox.add_argument('--experimental-token-file',
                       help='experimental 0600 bearer token file; NOT trusted human confirmation')
    inbox.add_argument('--pairing-ttl', type=float, default=120.0,
                       help='pairing code lifetime in seconds (max 600)')
    inbox.add_argument('--locale', choices=('zh', 'en'), default='zh',
                       help='review summary language for interactive CLI (presentation only)')


def dispatch_inbox(args) -> dict[str, Any] | int:
    try:
        return _dispatch_inbox(args)
    except (sqlite3.Error, RuntimeError) as exc:
        print(json.dumps(_error_payload(exc), ensure_ascii=False))
        return 2


def _dispatch_inbox(args) -> dict[str, Any] | int:
    db_path = Path(args.db) if args.db else default_db_path()
    api = HostAPI(db_path)
    if args.web:
        pairing_ttl = float(getattr(args, 'pairing_ttl', 120.0))
        if not 0 < pairing_ttl <= 600:
            print('pairing TTL must be between 0 and 600 seconds', file=sys.stderr)
            return 2
        experimental_token = None
        experimental_file = getattr(args, 'experimental_token_file', None)
        if experimental_file:
            try:
                experimental_token = read_private_secret_file(experimental_file, min_length=16)
            except ValueError as error:
                print(f'invalid experimental token file: {error}', file=sys.stderr)
                return 2
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
        preset_code = None
        allow_headless = bool(getattr(args, 'allow_headless', False))
        pairing_file = getattr(args, 'pairing_file', None)
        if not interactive:
            if not allow_headless:
                print('no TTY: pass --allow-headless with --pairing-file (short TTL) or '
                      '--experimental-token-file; refusing to start', file=sys.stderr)
                return 2
            if pairing_file:
                try:
                    preset_code = _read_pairing_file(pairing_file)
                except ValueError as error:
                    print(f'invalid pairing file: {error}', file=sys.stderr)
                    return 2
            elif experimental_token is None:
                print('headless approval requires --pairing-file or --experimental-token-file; '
                      'refusing to start', file=sys.stderr)
                return 2
        server = InboxHTTPServer((args.host, args.port), api, owner=args.owner,
                                 pairing_code=preset_code, pairing_ttl=pairing_ttl,
                                 experimental_token=experimental_token)
        url_host = f'[{args.host}]' if ':' in args.host else args.host
        print(f'RPE-Harness Local Approval Inbox listening on http://{url_host}:{server.server_port}/', flush=True)
        if interactive:
            code = server.auth.issue_pairing_code()
            print(f'Pairing code: {code} (one-time, expires in {int(pairing_ttl)}s)', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0
    pending = list_pending(api, owner=args.owner)
    if args.json or not sys.stdin.isatty():
        return {'status': 'ok', 'pending': pending}
    if not pending:
        print('No pending operations awaiting confirmation.')
        return {'status': 'ok', 'pending': []}
    locale = getattr(args, 'locale', 'zh')
    outcomes = []
    failure = 0
    for item in pending:
        print(f"\n[{item['capability'] or 'task'}] op={item['operation_id']} owner={item['owner']} gen={item['generation']}")
        print(f"digest: {item['digest']}")
        print((item.get('summary_en') if locale == 'en' else None) or item['summary'])
        try:
            choice = input('Action [a=approve&execute / c=cancel / s=skip / q=quit]: ').strip().lower()
        except EOFError:
            break
        if choice == 'q':
            break
        if choice == 'a':
            try:
                res = approve_and_execute(
                    api,
                    operation_id=item['operation_id'],
                    owner=item['owner'],
                    digest=item['digest'],
                    generation=item['generation'],
                    actor='local-inbox-cli',
                )
            except (sqlite3.Error, RuntimeError) as exc:
                error = _error_payload(exc)
                print(json.dumps(error, ensure_ascii=False))
                outcomes.append(error)
                failure = max(failure, 1)
                continue
            _print_outcome(res)
            outcomes.append(res)
            if res.get('status') != 'succeeded':
                failure = max(failure, 2 if res.get('status') in _FAILURE_STATUSES else 1)
        elif choice == 'c':
            try:
                res = reject_operation(
                    api,
                    operation_id=item['operation_id'],
                    owner=item['owner'],
                    generation=item['generation'],
                )
            except (sqlite3.Error, RuntimeError) as exc:
                error = _error_payload(exc)
                print(json.dumps(error, ensure_ascii=False))
                outcomes.append(error)
                failure = max(failure, 1)
                continue
            _print_outcome(res)
            outcomes.append(res)
            if res.get('status') != 'cancelled':
                failure = max(failure, 2 if res.get('status') in _FAILURE_STATUSES else 1)
    if failure:
        return failure
    return {'status': 'ok', 'processed': len(outcomes), 'outcomes': outcomes}
