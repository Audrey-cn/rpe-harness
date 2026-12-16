import { execFile } from 'node:child_process';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { promisify } from 'node:util';

const execFileAsync = promisify(execFile);

/**
 * Default Python interpreter for the bridge: RPE_HARNESS_PYTHON, else the
 * platform convention (Windows `python`, POSIX `python3`). Activate a venv or
 * point RPE_HARNESS_PYTHON at it rather than relying on a global install.
 */
export function platformPython() {
  return process.env.RPE_HARNESS_PYTHON || (process.platform === 'win32' ? 'python' : 'python3');
}

/**
 * Outer timeout must outlive the host CLI's own --timeout budget (executeTask
 * defaults to 60s while the old fixed 15s outer timeout killed it early).
 */
export function resolveTimeoutMs(args, explicitTimeoutMs) {
  if (explicitTimeoutMs !== undefined && explicitTimeoutMs !== null) {
    return explicitTimeoutMs;
  }
  for (let index = 0; index < args.length; index += 1) {
    const arg = args[index];
    let raw = null;
    if (arg === '--timeout' && index + 1 < args.length) {
      raw = args[index + 1];
    } else if (typeof arg === 'string' && arg.startsWith('--timeout=')) {
      raw = arg.slice('--timeout='.length);
    }
    if (raw !== null) {
      const budget = Number(raw);
      if (Number.isFinite(budget) && budget > 0) {
        return Math.ceil((budget + 15) * 1000);
      }
    }
  }
  return 15000;
}

/**
 * Invoke `python -m rpe_harness host <subcommand>` without shell interpolation.
 */
export async function runHostCli(args, { pythonPath = platformPython(), repoRoot, env = {}, timeoutMs } = {}) {
  const fullEnv = {
    ...process.env,
    PYTHONDONTWRITEBYTECODE: '1',
    ...env,
  };
  if (repoRoot) {
    const srcDir = path.join(repoRoot, 'src');
    fullEnv.PYTHONPATH = fullEnv.PYTHONPATH ? `${srcDir}${path.delimiter}${fullEnv.PYTHONPATH}` : srcDir;
  }
  try {
    const { stdout } = await execFileAsync(pythonPath, ['-B', '-m', 'rpe_harness', 'host', ...args], {
      env: fullEnv,
      timeout: resolveTimeoutMs(args, timeoutMs),
      maxBuffer: 2 * 1024 * 1024,
    });
    return { exitCode: 0, data: JSON.parse(stdout.trim()) };
  } catch (err) {
    if (err.stdout && err.stdout.trim()) {
      try {
        return { exitCode: typeof err.code === 'number' ? err.code : 1, data: JSON.parse(err.stdout.trim()) };
      } catch {
        // fall through
      }
    }
    throw new Error(`rpe host CLI failed: ${err.stderr || err.message}`);
  }
}

export async function withTempJsonFiles(fileMap, fn) {
  const dir = await mkdtemp(path.join(os.tmpdir(), 'rpe-dsh-'));
  try {
    const paths = {};
    for (const [key, value] of Object.entries(fileMap)) {
      const filePath = path.join(dir, `${key}.json`);
      await writeFile(filePath, JSON.stringify(value), 'utf8');
      paths[key] = filePath;
    }
    return await fn(paths);
  } finally {
    await rm(dir, { recursive: true, force: true });
  }
}
