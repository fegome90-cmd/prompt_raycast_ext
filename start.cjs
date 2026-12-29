/**
 * PM2 wrapper for FastAPI backend
 * Delegates configuration and binding validation to api.launcher
 */
const { spawn } = require('child_process');

const proc = spawn(
  'uv',
  ['run', 'python', '-m', 'api.launcher'],
  {
    cwd: __dirname,
    stdio: 'inherit',
    windowsHide: true,
  }
);

proc.on('close', (code) => process.exit(code));
proc.on('error', (err) => {
  console.error('Failed to start backend launcher:', err);
  process.exit(1);
});
