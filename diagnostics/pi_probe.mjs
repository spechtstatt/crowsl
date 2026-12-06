// Credential-free, local RPC and writable-mount probe inside a disposable instance.
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
import { join } from 'node:path';

if (readFileSync('/workspace/input.txt', 'utf8') !== 'CroWSL deep check\n') process.exit(1);
for (const directory of ['/workspace', '/opt/crowsl-dev', join(process.env.HOME, '.pi')]) {
  mkdirSync(directory, { recursive: true });
  writeFileSync(join(directory, 'crowsl-deep-probe.txt'), 'ok\n');
}
const child = spawn('pi', ['--mode', 'rpc', '--no-session'], {
  cwd: '/workspace', env: { ...process.env, PI_SKIP_VERSION_CHECK: '1' },
  stdio: ['pipe', 'pipe', 'ignore'],
});
let success = false;
const timer = setTimeout(() => child.kill('SIGKILL'), 10000);
child.on('error', () => { clearTimeout(timer); process.exitCode = 1; });
child.stdin.on('error', () => {});
const lines = createInterface({ input: child.stdout });
lines.on('line', (line) => {
  try {
    const value = JSON.parse(line);
    if (value.id === 'crowsl-deep' && value.type === 'response' && value.command === 'get_state') {
      success = value.success === true && typeof value.data === 'object' && value.data !== null;
      child.kill('SIGKILL');
    }
  } catch { /* Ignore non-protocol startup notices. */ }
});
child.on('close', () => {
  clearTimeout(timer);
  process.exitCode = success ? 0 : 1;
});
child.stdin.end(JSON.stringify({ id: 'crowsl-deep', type: 'get_state' }) + '\n');
