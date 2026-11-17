/** FC-HAR-003: real installed CLI + preset + Agent/Session, local scripted model only.
 * Re-runnable; creates one project-owned .runtime root, never deletes files or
 * touches installed configuration. Only child handles created here are stopped.
 */
import assert from 'node:assert/strict';
import { createHash, randomUUID } from 'node:crypto';
import { spawn } from 'node:child_process';
import fs from 'node:fs/promises';
import http from 'node:http';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { createInterface } from 'node:readline';

const project = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const token = 'synthetic-harness-session-token-not-a-real-secret';
const modelKey = 'synthetic-model-key-not-a-real-secret';
const expectedTools = ['finance.list_pending_reviews', 'finance.get_receipt_summary',
  'finance.propose_classification', 'finance.explain_validation_errors',
  'finance.preview_monthly_package', 'finance.search_policies', 'finance.get_budget_status'].sort();
const model = 'finance-session-scripted-model';
const provider = 'finance-session-scripted';
const finalText = 'FC-HAR-003 SYNTHETIC SESSION COMPLETE';
const args = process.argv.slice(2);
assert.equal(args.length % 2, 0, 'arguments must be named pairs');
const options = {};
for (let i = 0; i < args.length; i += 2) {
  assert(['--python', '--harness-root', '--inject-failure'].includes(args[i]) && !options[args[i]], 'invalid option');
  options[args[i]] = args[i + 1];
}
assert(options['--inject-failure'] === undefined || options['--inject-failure'] === 'after-first-tool-result', 'invalid failure scenario');
const python = path.resolve(options['--python'] ?? path.join(project, 'app/.venv/Scripts/python.exe'));
const defaultAssets = [path.resolve(project, '../..'), path.resolve(project, '../../../../..')]
  .map(role => path.join(role, '技术资产/deepseek-harness'));
let harness = options['--harness-root'] && path.resolve(options['--harness-root']);
if (!harness) for (const candidate of defaultAssets) {
  if (await fs.stat(path.join(candidate, 'node_modules/@deepseek-ai/dsh/lib/bin.js')).catch(() => false)) {
    harness = candidate;
    break;
  }
}
assert(harness, 'installed Harness rc.7 not found; pass --harness-root');
const modules = path.join(harness, 'node_modules');
const cli = path.join(modules, '@deepseek-ai/dsh/lib/bin.js');
const packageVersion = async name => JSON.parse(await fs.readFile(path.join(modules, name, 'package.json'), 'utf8')).version;
assert.equal(await packageVersion('@deepseek-ai/dsh'), '0.1.0-rc.7');
const hash = async file => createHash('sha256').update(await fs.readFile(file)).digest('hex');
const protectedFiles = ['package.json', 'package-lock.json', 'dsh.ps1',
  'node_modules/@deepseek-ai/dsh/lib/bin.js',
  'node_modules/@deepseek-ai/dsh-base/cordis.patch.yml',
  'node_modules/@deepseek-ai/dsh-headless/lib/index.js'];
const protectedHashes = Object.fromEntries(await Promise.all(protectedFiles.map(async file => [file, await hash(path.join(harness, file))])));
const runtimeParent = path.join(project, '.runtime');
await fs.mkdir(runtimeParent, { recursive: true });
assert(!(await fs.lstat(runtimeParent)).isSymbolicLink(), '.runtime may not be a link');
assert.equal(await fs.realpath(runtimeParent), runtimeParent, 'runtime path must not traverse a link');
const runRoot = await fs.mkdtemp(path.join(runtimeParent, 'harness-session-'));
const coreRoot = path.join(runRoot, 'core');
const workspace = path.join(runRoot, 'workspace');
const home = path.join(runRoot, 'home');
const agentsHome = path.join(runRoot, 'agents-home');
for (const directory of [coreRoot, workspace, home, agentsHome]) await fs.mkdir(directory);
const write = (name, value) => fs.writeFile(path.join(runRoot, name), value, { encoding: 'utf8', flag: 'wx' });
const cleanEnvironment = {};
for (const name of ['SystemRoot', 'WINDIR', 'COMSPEC', 'PATH', 'PATHEXT', 'TEMP', 'TMP']) {
  if (process.env[name]) cleanEnvironment[name] = process.env[name];
}
Object.assign(cleanEnvironment, { PYTHONUTF8: '1', PYTHONUNBUFFERED: '1', UV_OFFLINE: '1',
  WZ_FINANCE_LIVE_CLOUD: '0', DSH_HOME: home, DSH_AGENTS_HOME: agentsHome,
  DSH_TELEMETRY_DISABLED: '1', DSH_TELEMETRY_MODE: 'disabled', DSH_PERMISSION_MODE: 'read-only',
  NO_PROXY: '127.0.0.1,localhost', WZ_FINANCE_HARNESS_TOKEN: token,
  DSH_SMOKE_MODEL_KEY: modelKey, DSH_SMOKE_ROOT: runRoot });

function ownedChild(executable, argv, cwd, env) {
  const child = spawn(executable, argv, { cwd, env, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'] });
  let stdout = '', stderr = '';
  child.stdout.on('data', chunk => { stdout += chunk; if (stdout.length > 2_000_000) child.kill(); });
  child.stderr.on('data', chunk => { stderr += chunk; if (stderr.length > 2_000_000) child.kill(); });
  const ended = new Promise((resolve, reject) => {
    child.once('error', reject);
    child.once('close', (code, signal) => resolve({ code, signal, stdout, stderr }));
  });
  ended.catch(() => {});
  return { child, ended, output: () => ({ stdout, stderr }) };
}
async function within(promise, milliseconds, label) {
  let timer;
  try { return await Promise.race([promise, new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error(`${label} timed out`)), milliseconds);
  })]); } finally { clearTimeout(timer); }
}
async function stopOwned(owner, graceful = false) {
  if (!owner) return;
  if (owner.child.exitCode === null && owner.child.signalCode === null) {
    if (graceful) owner.child.stdin.end('shutdown\n');
    else owner.child.kill();
    try { await within(owner.ended, 5000, 'owned child cleanup'); }
    catch { owner.child.kill(); await within(owner.ended, 5000, 'owned child stop'); }
  } else await owner.ended;
}

// The preload denies ALL non-allowlisted socket connections before CLI imports.
const guardSource = String.raw`
import net from 'node:net';
import dns from 'node:dns';
import fs from 'node:fs';
import path from 'node:path';
import { syncBuiltinESMExports } from 'node:module';
const allowed = new Set(JSON.parse(process.env.DSH_SMOKE_PORTS).map(Number));
const evidence = path.join(process.env.DSH_SMOKE_ROOT, 'network.jsonl');
const original = net.Socket.prototype.connect;
net.Socket.prototype.connect = function (...args) {
  if (Array.isArray(args[0])) args = args[0];
  const options = typeof args[0] === 'object' ? args[0] : { port: args[0], host: args[1] };
  const host = options.host ?? 'localhost';
  const port = Number(options.port);
  const accepted = host === '127.0.0.1' && allowed.has(port) && !options.path;
  fs.appendFileSync(evidence, JSON.stringify({host, port: Number.isFinite(port) ? port : null, accepted})+'\n');
  if (!accepted) throw new Error('smoke outbound connection denied');
  return original.apply(this, args);
};
const lookup = dns.lookup;
dns.lookup = function(host, ...rest) {
  if (host !== '127.0.0.1') throw new Error('smoke DNS lookup denied');
  return lookup.call(this, host, ...rest);
};
syncBuiltinESMExports();
`;

// This is a driver only; it does not execute tools itself or replace the core loop.
const runnerSource = String.raw`
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import path from 'node:path';
import { randomUUID } from 'node:crypto';
import { createUserMessage } from '@deepseek-ai/dsh-llm';
import { installModelSelection } from '@deepseek-ai/dsh-agent';
import { SessionId } from '@deepseek-ai/dsh-session';
import { scopeOf } from '@deepseek-ai/dsh-scope';
export const name = 'finance-session-smoke-runner';
export const inject = ['agents', 'sessions', 'sessionPersistence', 'agentPresets', 'agentDefaultModel', 'tools'];
export function apply(ctx) {
  run(ctx).then(() => ctx.appExit(0), async error => {
    await fs.writeFile(path.join(process.env.DSH_SMOKE_ROOT, 'runner-error.txt'), String(error.stack));
    ctx.appExit(1);
  });
}
async function run(ctx) {
  await ctx.get('loader')?.await();
  const selection = ctx.agentDefaultModel.currentSelection();
  assert.equal(selection.provider, 'finance-session-scripted');
  assert.equal(ctx.tools.schemas().length, 0, 'finance tools must not be global');
  let selected;
  const { agent } = await ctx.agents.create({
    sessionId: SessionId('fc-har003-' + randomUUID()), meta: { cwd: process.cwd() },
    agentOptions: { provider: selection.provider, model: selection.model, maxTokens: 128 },
    setup: async agentCtx => {
      installModelSelection(agentCtx, { current: selection, assembled: undefined });
      selected = await ctx.agentPresets.mount(agentCtx, 'finance');
    },
  });
  assert.equal(selected.id, 'finance');
  assert.equal(ctx.agentPresets.composedPreset(agent.ctx), 'finance');
  assert.equal(ctx.tools.schemas().length, 0, 'preset registrations leaked globally');
  const names = ctx.tools.schemas(scopeOf(agent.ctx)).map(item => item.name).sort();
  assert.deepEqual(names, JSON.parse(process.env.DSH_SMOKE_EXPECTED_TOOLS));
  await agent.whenIdle();
  agent.followup(createUserMessage({ source: {kind: 'user'}, content: [{type:'text', text:
    '仅核对合成预算，并查询已批准制度中合成预算的资料。不生成分类候选或待办。'}] }));
  await agent.whenIdle();
  await ctx.sessions.flush(agent.session);
  const raw = await ctx.sessionPersistence.readRaw(agent.id, AbortSignal.timeout(10000));
  assert.equal(raw.meta.id, agent.id);
  const storedRows = raw.content.trim().split('\n').map(JSON.parse);
  assert(storedRows.some(row => row.type === 'turn/end'), 'completed turn must exist in actual stored bytes');
  await fs.writeFile(path.join(process.env.DSH_SMOKE_ROOT, 'durable-session.jsonl'), raw.content);
  const events = agent.session.events;
  const calls = events.filter(event => event.type === 'tool/call');
  const results = events.filter(event => event.type === 'tool/result');
  const ending = events.filter(event => event.type === 'turn/end').at(-1);
  const assistant = events.filter(event => event.type === 'assistant/message').at(-1);
  const text = assistant?.data.message.content.filter(item => item.type === 'text').map(item => item.text).join('');
  const evidence = { session_id: agent.id, preset: selected.id, global_tools: [], tools: names,
    event_types: events.map(event => event.type), calls: calls.map(event => event.data),
    results: results.map(event => event.data), ending: ending?.data, final_text: text, durable_verified: true };
  await fs.writeFile(path.join(process.env.DSH_SMOKE_ROOT, 'session-evidence.json'), JSON.stringify(evidence, null, 2));
  assert.equal(calls.length, 2);
  assert.equal(results.length, 2);
  assert(results.every(event => !event.data.error && event.data.message.content.every(block =>
    block.type === 'tool-result' && block.isError === false)));
  assert.equal(ending?.data.reason.kind, 'completed');
  assert.equal(text, 'FC-HAR-003 SYNTHETIC SESSION COMPLETE');
}
`;

let core, kernel, modelServer;
let failure;
const modelRequests = [];
let result;
let cleanup;
try {
  core = ownedChild(python, [path.join(project, 'app/tests/e2e/test_harness_session_smoke.py'), 'serve', coreRoot], path.join(project, 'app'), cleanEnvironment);
  const coreReady = new Promise((resolve, reject) => {
    const lines = createInterface({ input: core.child.stdout });
    lines.on('line', line => { try { const value = JSON.parse(line); if (value.ready) resolve(value); } catch {} });
    core.ended.then(value => reject(new Error(`synthetic core exited: ${value.stderr}`)), reject);
  });
  const { port: corePort } = await within(coreReady, 20000, 'synthetic core start');
  const coreBase = `http://127.0.0.1:${corePort}`;
  // Readiness is emitted during lifespan startup, before accept; bounded retry
  // applies only to local server readiness, never to model or business calls.
  for (let count = 0; ; count++) {
    try {
      const response = await fetch(coreBase + '/api/v1/harness/get_budget_status', { signal: AbortSignal.timeout(1000), redirect: 'error' });
      assert.equal(response.status, 401);
      break;
    } catch (error) {
      if (count === 20) throw error;
      await new Promise(resolve => setTimeout(resolve, 50));
    }
  }
  const wrong = await fetch(coreBase + '/api/v1/harness/get_budget_status', { headers: { authorization: 'Bearer synthetic-wrong-token' }, redirect: 'error' });
  assert.equal(wrong.status, 401);
  const good = await fetch(coreBase + '/api/v1/harness/list_pending_reviews', { headers: { authorization: `Bearer ${token}` }, redirect: 'error' });
  assert.equal(good.status, 200);
  assert.equal((await good.json()).total, 0);

  modelServer = http.createServer(async (request, response) => {
    try {
      assert.equal(request.method, 'POST');
      assert.equal(request.url, '/v1/chat/completions');
      assert.equal(request.headers.authorization, `Bearer ${modelKey}`);
      let body = '';
      for await (const chunk of request) { body += chunk; assert(body.length <= 128 * 1024); }
      const payload = JSON.parse(body);
      assert.equal(payload.model, model);
      assert.equal(payload.stream, true);
      assert.deepEqual(payload.tools.map(tool => tool.function.name).sort(), expectedTools);
      assert(modelRequests.length < 3, 'no retries, title calls or extra steps allowed');
      modelRequests.push(payload);
      const number = modelRequests.length;
      if (number >= 2) {
        const toolMessages = payload.messages.filter(message => message.role === 'tool');
        assert.equal(toolMessages.length, number - 1, 'actual tool results must reach next model step');
        const latest = JSON.parse(toolMessages.at(-1).content);
        if (number === 2) assert.equal(latest.used_fen, 0);
        else { assert.equal(latest.status, 'no_registered_sources'); assert.deepEqual(latest.candidates, []); }
      }
      if (number === 2 && options['--inject-failure'] === 'after-first-tool-result') {
        throw new Error('FC-HAR-003 intentional failure after verified tool result');
      }
      const delta = number === 3 ? { role: 'assistant', content: finalText } : {
        role: 'assistant', tool_calls: [{ index: 0, id: `smoke-call-${number}`, type: 'function', function: {
          name: number === 1 ? 'finance.get_budget_status' : 'finance.search_policies',
          arguments: number === 1 ? '{}' : JSON.stringify({ query: '合成预算', domain: 'approved_policy' }),
        } }],
      };
      const frame = (delta, finish, usage) => ({ id: `smoke-${number}`, object: 'chat.completion.chunk',
        created: 0, model, choices: [{ index: 0, delta, finish_reason: finish }], ...(usage ? { usage } : {}) });
      response.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-store' });
      response.write(`data: ${JSON.stringify(frame(delta, null))}\n\n`);
      response.write(`data: ${JSON.stringify(frame({}, number === 3 ? 'stop' : 'tool_calls', { prompt_tokens: 10, completion_tokens: 5, total_tokens: 15 }))}\n\n`);
      response.end('data: [DONE]\n\n');
    } catch (error) {
      failure ??= error;
      response.writeHead(400, { 'content-type': 'application/json' });
      response.end(JSON.stringify({ error: { message: 'synthetic model contract rejected' } }));
    }
  });
  await new Promise((resolve, reject) => { modelServer.once('error', reject); modelServer.listen(0, '127.0.0.1', resolve); });
  const modelPort = modelServer.address().port;

  const profileRoot = path.join(home, 'profiles/finance-smoke');
  const runnerRoot = path.join(profileRoot, 'node_modules/@weizhi/finance-session-smoke');
  const pluginRoot = path.join(profileRoot, 'node_modules/@weizhi/finance-tools');
  const presetRoot = path.join(home, '.agent-presets/finance');
  await fs.mkdir(runnerRoot, { recursive: true });
  await fs.mkdir(path.join(pluginRoot, 'lib'), { recursive: true });
  await fs.mkdir(presetRoot, { recursive: true });
  const pluginHashes = {};
  for (const file of ['package.json', 'lib/index.js', 'lib/index.d.ts']) {
    const source = path.join(project, 'harness-profile/finance-tools', file);
    assert(!(await fs.lstat(source)).isSymbolicLink());
    await fs.copyFile(source, path.join(pluginRoot, file), 1);
    pluginHashes[file] = await hash(source);
  }
  const presetSource = await fs.readFile(path.join(project, 'harness-profile/agent-preset/finance/agent.cordis.yml'), 'utf8');
  assert(presetSource.includes("name: '@weizhi/finance-tools'"));
  const preset = presetSource.replace("name: '@weizhi/finance-tools'", "name: '@weizhi/finance-tools'\n  config:\n    coreBaseURL: " + JSON.stringify(coreBase));
  await fs.writeFile(path.join(presetRoot, 'agent.cordis.yml'), preset, { flag: 'wx' });
  await fs.writeFile(path.join(runnerRoot, 'package.json'), JSON.stringify({ name: '@weizhi/finance-session-smoke', type: 'module', main: './index.mjs' }), { flag: 'wx' });
  await fs.writeFile(path.join(runnerRoot, 'index.mjs'), runnerSource, { flag: 'wx' });
  await fs.writeFile(path.join(profileRoot, 'package.json'), JSON.stringify({ name: 'finance-smoke', private: true, type: 'module', dsh: { profile: { bundles: ['@deepseek-ai/dsh-base', '@deepseek-ai/dsh-headless'] } } }), { flag: 'wx' });
  const basePatch = await fs.readFile(path.join(modules, '@deepseek-ai/dsh-base/cordis.patch.yml'), 'utf8');
  const disabled = new Set([...basePatch.matchAll(/^\s*- id: (tool-[\w-]+)\s*$/gm)].map(match => match[1]));
  for (const id of ['llm-deepseek', 'llm-retry', 'session-title-llm', 'agent-instructions', 'skill-filesystem',
    'web', 'web-search-deepseek', 'code-runtime', 'goal-round-driver', 'compaction-basic', 'command-compact',
    'plan-mode', 'headless-runner']) disabled.add(id);
  const patches = [...disabled].map(id => ({ id, disabled: true }));
  patches.push({ id: 'tools', config: { mode: 'native' } },
    { id: 'system-prompt', config: { persona: '' } },
    { id: 'agent-default-model', config: { provider, model } },
    { id: 'llm-pi-ai', config: { providers: { [provider]: { api: 'openai-completions',
      apiKeyEnv: 'DSH_SMOKE_MODEL_KEY', baseURL: `http://127.0.0.1:${modelPort}/v1`,
      timeoutMs: 10000, streamIdleTimeoutMs: 10000, retryPolicy: { mode: 'normal', maxRetries: 0 },
      models: [{ id: model, name: 'Synthetic local model', contextWindow: 65536, maxTokens: 128 }] } } } },
    { insert: [{ id: 'agent-presets', name: '@deepseek-ai/dsh-agent-presets', config: { default: 'finance', roots: [], includeUserRoot: true } },
      { id: 'finance-session-runner', name: '@weizhi/finance-session-smoke' }] });
  await fs.writeFile(path.join(profileRoot, 'cordis.patch.yml'), JSON.stringify(patches, null, 2), { flag: 'wx' });
  await write('network-guard.mjs', guardSource);
  await write('provenance.json', JSON.stringify({ harness, cli_version: await packageVersion('@deepseek-ai/dsh'),
    headless_version: await packageVersion('@deepseek-ai/dsh-headless'), protectedHashes, pluginHashes,
    source_preset_sha256: createHash('sha256').update(presetSource).digest('hex'), corePort, modelPort,
    isolated_preset_change: 'coreBaseURL only; same three registered preset plugins', disabled_rows: [...disabled] }, null, 2));
  kernel = ownedChild(process.execPath, ['--import', pathToFileURL(path.join(runRoot, 'network-guard.mjs')).href, cli, '--profile', 'finance-smoke', 'synthetic finance session'], workspace,
    { ...cleanEnvironment, DSH_SMOKE_PORTS: JSON.stringify([corePort, modelPort]), DSH_SMOKE_EXPECTED_TOOLS: JSON.stringify(expectedTools) });
  const ended = await within(kernel.ended, 90000, 'actual Harness session');
  await write('kernel-stdout.txt', ended.stdout);
  await write('kernel-stderr.txt', ended.stderr);
  assert.equal(ended.code, 0, `real Harness exit failed; see ${runRoot}`);
  if (failure) throw failure;
  assert.equal(modelRequests.length, 3);
  await stopOwned(core, true);
  const coreEvidence = JSON.parse(await fs.readFile(path.join(runRoot, 'core-evidence.json'), 'utf8'));
  assert.deepEqual(coreEvidence.after, coreEvidence.before);
  assert(Object.values(coreEvidence.after).every(count => count === 0));
  assert.deepEqual(coreEvidence.credential_accounts, ['harness-api-token', 'session-signing-key']);
  const network = (await fs.readFile(path.join(runRoot, 'network.jsonl'), 'utf8')).trim().split('\n').map(JSON.parse);
  assert(network.length > 0 && network.every(item => item.accepted && item.host === '127.0.0.1'));
  assert.equal(coreEvidence.requests.filter(request => request.status === 401).length, 2);
  assert.deepEqual(coreEvidence.requests.filter(request => request.status === 200).map(request => request.path),
    ['/api/v1/harness/list_pending_reviews', '/api/v1/harness/get_budget_status', '/api/v1/harness/search_policies']);
  for (const file of protectedFiles) assert.equal(await hash(path.join(harness, file)), protectedHashes[file]);
  result = { status: 'passed', preset: 'finance', kernel_session: true, durable_verified: true, tool_roundtrips: 2,
    model_requests: 3, tools_count: 7, core_auth_rejections: 2, business_rows_before: coreEvidence.before,
    business_rows_after: coreEvidence.after, runtime_unchanged: true, real_cloud_verified: false, evidence_root: runRoot };
} catch (error) {
  failure ??= error;
} finally {
  await stopOwned(kernel).catch(error => { failure ??= error; });
  await stopOwned(core, true).catch(error => { failure ??= error; });
  if (modelServer) { modelServer.closeAllConnections(); await new Promise(resolve => modelServer.close(resolve)); }
  const stopped = owner => !owner || owner.child.exitCode !== null || owner.child.signalCode !== null;
  cleanup = { core_stopped: stopped(core), kernel_stopped: stopped(kernel), model_closed: !modelServer?.listening };
  await write('cleanup.json', JSON.stringify(cleanup, null, 2));
  await write('model-evidence.json', JSON.stringify(modelRequests.map(request => ({
    model: request.model, tools: request.tools.map(tool => tool.function.name), messages: request.messages,
  })), null, 2));
}
const ownedStopped = Object.values(cleanup).every(Boolean);
if (failure) {
  await write('failure.txt', String(failure.stack ?? failure));
  console.error(`FC-HAR-003 failed; preserved evidence: ${runRoot}`);
  console.log(JSON.stringify({ status: 'failed', evidence_root: runRoot, model_requests: modelRequests.length,
    owned_processes_stopped: ownedStopped, real_cloud_verified: false }));
  process.exitCode = 1;
} else {
  assert(ownedStopped, 'owned processes were not stopped');
  result.owned_processes_stopped = ownedStopped;
  await write('result.json', JSON.stringify(result, null, 2));
  console.log(JSON.stringify(result));
}
