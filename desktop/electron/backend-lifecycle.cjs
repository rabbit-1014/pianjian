'use strict';
const fs = require('node:fs');
const path = require('node:path');
const { spawn } = require('node:child_process');

function discoverResources({ isPackaged, resourcesPath, appPath, userData }) {
  const root = path.resolve(isPackaged ? resourcesPath : appPath);
  const resources = {
    root,
    python: path.join(root, 'backend', 'python', 'python.exe'),
    service: path.join(root, 'backend', 'desktop_service.py'),
    reader: path.join(root, 'reader'),
    data: path.join(userData, 'backend'),
  };
  for (const [label, filename] of Object.entries({ python: resources.python, service: resources.service, reader: path.join(resources.reader, 'index.html') })) {
    if (!fs.existsSync(filename) || !fs.statSync(filename).isFile()) throw new Error(`resource_missing:${label}`);
  }
  return resources;
}

function backendCommand(resources) {
  fs.mkdirSync(resources.data, { recursive: true });
  return {
    executable: resources.python,
    args: ['-B', '-X', 'utf8', resources.service, '--data-dir', resources.data, '--reader-dir', resources.reader, '--port', '0'],
    cwd: path.dirname(resources.service),
  };
}

function validateBaseUrl(value) {
  let url;
  try { url = new URL(value); } catch { throw new Error('backend_invalid_url'); }
  if (url.protocol !== 'http:' || !['127.0.0.1', '[::1]'].includes(url.hostname) || !url.port || Number(url.port) < 1 ||
      url.username || url.password || url.pathname !== '/' || url.search || url.hash) throw new Error('backend_invalid_url');
  return url.href;
}

function startBackend(command, { timeoutMs = 60000, graceMs = 2000, onExit = () => {} } = {}) {
  const child = spawn(command.executable, command.args, {
    cwd: command.cwd, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'],
    env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONDONTWRITEBYTECODE: '1' },
  });
  let finished = false, ready = false, stopping = false, pending = '', stopPromise;
  const exited = new Promise(resolve => child.once('close', resolve));
  // Never forward backend logs, which can contain model credentials or user content.
  child.stderr.resume();
  child.stdin.on('error', () => {});
  function stop({ graceMs: waitMs = graceMs } = {}) {
    if (stopPromise) return stopPromise;
    stopping = true;
    stopPromise = (async () => {
      if (child.exitCode !== null || child.signalCode !== null) return;
      child.stdin.end();
      let timer;
      await Promise.race([exited, new Promise(resolve => { timer = setTimeout(resolve, waitMs); })]);
      clearTimeout(timer);
      if (child.exitCode === null && child.signalCode === null) {
        // Signal only the process returned by our spawn; never find/kill by name or port.
        child.kill();
        await exited;
      }
    })();
    return stopPromise;
  }
  const readiness = new Promise((resolve, reject) => {
    const timer = setTimeout(() => fail('backend_start_timeout'), timeoutMs);
    async function fail(code) {
      if (finished) return;
      finished = true; clearTimeout(timer);
      await stop(); reject(new Error(code));
    }
    child.once('error', () => fail('backend_start_failed'));
    child.once('exit', () => {
      if (!ready) fail('backend_exited');
      else if (!stopping) onExit('backend_exited');
    });
    child.stdout.on('data', chunk => {
      if (finished) return;
      pending += chunk.toString('utf8');
      if (pending.length > 65536) { fail('backend_invalid_readiness'); return; }
      let newline;
      while ((newline = pending.indexOf('\n')) !== -1) {
        const line = pending.slice(0, newline); pending = pending.slice(newline + 1);
        let message;
        try { message = JSON.parse(line); } catch { continue; }
        if (!message || typeof message.base_url !== 'string') continue;
        let baseUrl;
        try { baseUrl = validateBaseUrl(message.base_url); } catch { fail('backend_invalid_url'); return; }
        ready = true; finished = true; clearTimeout(timer);
        resolve({ child, baseUrl, stop }); return;
      }
    });
  });
  readiness.stop = stop;
  return readiness;
}
module.exports = { discoverResources, backendCommand, validateBaseUrl, startBackend };
