"""Isolated, single-turn local Claude Code transport and provider routing."""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time


_TURN_TIMEOUT_SECONDS = 180
_CLEANUP_TIMEOUT_SECONDS = 2


def _terminal_result(stdout, observed):
    result = json.loads(stdout)
    if not isinstance(result, dict) or result.get('type') != 'result':
        raise ValueError('expected a single Claude Code terminal result')
    usage = result.get('usage')
    if isinstance(usage, dict):
        observed['usage'] = {key: usage[key] for key in ('input_tokens', 'output_tokens',
            'cache_creation_input_tokens', 'cache_read_input_tokens')
            if type(usage.get(key)) is int and usage[key] >= 0}
    models = result.get('modelUsage')
    if isinstance(models, dict):
        observed['reported_models'] = sorted(models)
    observed.update(session_id=result.get('session_id'), num_turns=result.get('num_turns'),
                    subtype=result.get('subtype'))
    return result


def _run_claude(argv, *, input, text, capture_output, cwd, env, timeout, observed):
    """Own one process group; every exit has a bounded cleanup and a direct-child wait."""
    process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=text, cwd=cwd, env=env, start_new_session=os.name == 'posix')
    observed.update(pid=process.pid, pgid=process.pid if os.name == 'posix' else None,
                    timeout_seconds=timeout, waited=False)
    stdout = stderr = None
    failure = None
    try:
        stdout, stderr = process.communicate(input, timeout=timeout)
    except BaseException as error:
        failure = error
        if isinstance(error, subprocess.TimeoutExpired):
            stdout, stderr = error.stdout, error.stderr
        raise
    finally:
        deadline = time.monotonic() + _CLEANUP_TIMEOUT_SECONDS
        try:
            if os.name == 'posix':
                # start_new_session makes this PID the group we alone created.
                os.killpg(process.pid, signal.SIGKILL)
            elif process.poll() is None:
                process.kill()
        except ProcessLookupError:
            pass
        except OSError as error:
            observed['cleanup_error_type'] = type(error).__name__
            if process.poll() is None:
                process.kill()
        try:
            if failure is not None:
                try:
                    stdout, stderr = process.communicate(timeout=max(0, deadline - time.monotonic()))
                except subprocess.TimeoutExpired as error:
                    stdout, stderr = error.stdout, error.stderr
                    observed['cleanup_error_type'] = 'TimeoutExpired'
                except (OSError, ValueError) as error:
                    observed['cleanup_error_type'] = type(error).__name__
            try:
                process.wait(timeout=max(0, deadline - time.monotonic()))
                observed['waited'] = True
            except subprocess.TimeoutExpired:
                observed['cleanup_error_type'] = 'TimeoutExpired'
            observed['exit_code'] = process.returncode
        finally:
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None:
                    stream.close()
        if isinstance(failure, subprocess.TimeoutExpired):
            failure.stdout, failure.stderr = stdout, stderr
        # Even cancellation or timeout may have received a complete terminal receipt.
        if stdout:
            try:
                _terminal_result(stdout, observed)
            except (ValueError, TypeError, RecursionError):
                pass
        if failure is None and not observed['waited']:
            raise RuntimeError('Claude Code child could not be reaped within the cleanup budget')
    return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)


def claude_provider_route():
    keys = ('ANTHROPIC_BASE_URL', 'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN')
    values = {k: os.environ.get(k) for k in keys}
    if not any(values.values()):
        config = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home() / '.claude')
        try:
            settings = json.loads((config / 'settings.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raise ValueError('Claude Code needs a provider route in its environment or user settings') from None
        values = settings.get('env') if isinstance(settings, dict) else None
    if not isinstance(values, dict):
        raise ValueError('Claude Code user settings must define an env object for the provider route')
    route = {k: values[k] for k in keys if isinstance(values.get(k), str) and values[k].strip()}
    if 'ANTHROPIC_BASE_URL' not in route or len(route) < 2:
        raise ValueError('the provider endpoint and credential must be configured together')
    return route


def claude_reply(executable, model, prompt, directory, session, *, route=None, system_prompt=None):
    """Run one headless turn and retain CLI-reported usage separately from the draft."""
    if system_prompt is not None and not isinstance(system_prompt, str):
        raise ValueError('Claude Code system prompt must be text')
    argv = [executable, '-p', '--safe-mode', '--restricted', '--setting-sources', '',
            '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}', '--tools', '',
            '--disable-slash-commands', '--permission-mode', 'dontAsk', '--permission-prompts', 'none',
            '--no-session-persistence', '--max-turns', '1', '--model', model, '--output-format', 'json']
    if system_prompt is not None:
        argv.extend(['--system-prompt', system_prompt])
    # The caller supplies the provider route. A planner sees only the synthetic prompt.
    env = {k: os.environ[k] for k in ('PATH', 'LANG', 'LC_ALL', 'LC_CTYPE') if k in os.environ}
    env.update(claude_provider_route() if route is None else route)
    observed = {'host': 'claude-code', 'requested_model': model, 'status': 'failed', 'usage': None,
                'reported_models': [], 'session_id': None}
    started = time.monotonic()
    try:
        with tempfile.TemporaryDirectory() as isolated:
            env.update(CLAUDE_CONFIG_DIR=str(Path(isolated) / 'config'),
                       CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1')
            run = _run_claude(argv, input=prompt, text=True, capture_output=True, cwd=isolated,
                              env=env, timeout=_TURN_TIMEOUT_SECONDS, observed=observed)
        observed['exit_code'] = run.returncode
        result = _terminal_result(run.stdout, observed)
        if (run.returncode or result.get('subtype') != 'success' or result.get('is_error') is not False
                or type(result.get('num_turns')) is not int or result['num_turns'] != 1
                or not isinstance(result.get('result'), str)):
            raise ValueError('Claude Code did not complete a single planning turn')
        observed['status'] = 'turn_completed'
        return result['result']
    except subprocess.TimeoutExpired as error:
        observed['status'] = 'timeout'
        observed['error_type'] = type(error).__name__
        if error.stdout:
            try:
                _terminal_result(error.stdout, observed)
            except (ValueError, TypeError, RecursionError):
                pass
        raise
    except BaseException as error:
        if isinstance(error, (KeyboardInterrupt, SystemExit)):
            observed['status'] = 'cancelled'
        observed['error_type'] = type(error).__name__
        raise
    finally:
        observed['elapsed_seconds'] = round(time.monotonic() - started, 3)
        (directory / f'{session}-usage.json').write_text(
            json.dumps(observed, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
