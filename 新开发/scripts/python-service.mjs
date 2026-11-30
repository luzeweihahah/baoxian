import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const command = process.argv[2];
const modules = {
  api: 'baoxian_api.serve',
  worker: 'baoxian_api.worker_runtime',
  'association-detail': 'baoxian_api.association_operator',
};
const moduleName = modules[command];
if (!moduleName) {
  console.error('Usage: python-service.mjs <api|worker|association-detail>');
  process.exit(2);
}
const workspace = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const python = process.platform === 'win32'
  ? path.join(workspace, '.venv-python', 'Scripts', 'python.exe')
  : path.join(workspace, '.venv-python', 'bin', 'python');
const handlesWindowsSignals = process.platform === 'win32' && (command === 'worker' || command === 'association-detail');
const args = command === 'association-detail' ? process.argv.slice(3) : [];
const child = spawn(python, ['-m', moduleName, ...args], {
  cwd: path.join(workspace, 'apps', 'backend-python'),
  stdio: 'inherit',
  windowsHide: true,
});
for (const name of ['SIGINT', 'SIGTERM', 'SIGBREAK']) {
  process.on(name, () => {
    // Windows broadcasts console control events to the attached Python process.
    if (handlesWindowsSignals) return;
    if (child.exitCode !== null || child.signalCode !== null) return;
    child.kill(name);
  });
}
child.on('error', error => { console.error('Python 启动失败:', error.message); process.exitCode = 1; });
child.on('exit', (code, signal) => { process.exitCode = code ?? (signal ? 1 : 0); });
