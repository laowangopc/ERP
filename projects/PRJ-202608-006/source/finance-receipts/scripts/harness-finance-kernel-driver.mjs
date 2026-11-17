/** One new, durable finance Agent/Session; output belongs only to the fd3 pipe.
 * The controller owns the fresh private Harness home, process limits and relay.
 * No prompt, session copy, diagnostic or raw exception is written by this driver.
 */
import { randomUUID } from 'node:crypto';
import { createWriteStream } from 'node:fs';
import { TextDecoder } from 'node:util';
import { createUserMessage } from '@deepseek-ai/dsh-llm';
import { installModelSelection } from '@deepseek-ai/dsh-agent';
import { SessionId } from '@deepseek-ai/dsh-session';
import { scopeOf } from '@deepseek-ai/dsh-scope';

export const name = 'finance-session-kernel-driver';
export const inject = ['agents', 'sessions', 'sessionPersistence', 'agentPresets', 'agentDefaultModel', 'tools'];

const PROVIDER = 'finance-siliconflow-loopback';
const MODEL = 'Qwen/Qwen3.5-9B';
const MAX_INPUT_JSON_BYTES = 32 * 1024;
const MAX_PROMPT_BYTES = 16 * 1024;
const MAX_PROMPT_CHARACTERS = 4096;
const MAX_FINAL_BYTES = 64 * 1024;
const MAX_RESULT_BYTES = 128 * 1024;
const MAX_DURABLE_BYTES = 4 * 1024 * 1024;
const EXPECTED_TOOLS = Object.freeze([
  'finance.list_pending_reviews',
  'finance.get_receipt_summary',
  'finance.propose_classification',
  'finance.explain_validation_errors',
  'finance.preview_monthly_package',
  'finance.search_policies',
  'finance.get_budget_status',
].sort());
const FAILURE = Object.freeze({ status: 'failed', code: 'kernel_failure' });
let started = false;

function requireCondition(condition) {
  if (!condition) throw new Error('kernel_failure');
}

async function readPrompt() {
  requireCondition(process.stdin.isTTY !== true && process.stdin.readableEncoding === null);
  const chunks = [];
  let bytes = 0;
  for await (const chunk of process.stdin) {
    requireCondition(Buffer.isBuffer(chunk));
    bytes += chunk.length;
    requireCondition(bytes <= MAX_INPUT_JSON_BYTES);
    chunks.push(chunk);
  }
  requireCondition(bytes > 0);
  const decoded = new TextDecoder('utf-8', { fatal: true }).decode(Buffer.concat(chunks, bytes));
  const input = JSON.parse(decoded);
  requireCondition(input !== null && typeof input === 'object' && !Array.isArray(input));
  requireCondition(Object.keys(input).length === 1 && Object.hasOwn(input, 'prompt'));
  requireCondition(typeof input.prompt === 'string' && input.prompt.trim().length > 0);
  requireCondition(Buffer.byteLength(input.prompt, 'utf8') <= MAX_PROMPT_BYTES);
  requireCondition(Array.from(input.prompt).length <= MAX_PROMPT_CHARACTERS);
  return input.prompt;
}

function requireToolSurface(ctx, agent) {
  requireCondition(ctx.tools.schemas().length === 0);
  const names = ctx.tools.schemas(scopeOf(agent.ctx)).map(item => item.name).sort();
  requireCondition(names.length === EXPECTED_TOOLS.length);
  requireCondition(names.every((value, index) => value === EXPECTED_TOOLS[index]));
}

function finalText(events) {
  const message = events.filter(event => event.type === 'assistant/message').at(-1)?.data?.message;
  requireCondition(Array.isArray(message?.content));
  const blocks = message.content.filter(item => item.type === 'text');
  requireCondition(blocks.every(item => typeof item.text === 'string'));
  const text = blocks.map(item => item.text).join('');
  requireCondition(text.trim().length > 0 && Buffer.byteLength(text, 'utf8') <= MAX_FINAL_BYTES);
  return text;
}

function requireCompletedTurn(events) {
  const endings = events.filter(event => event.type === 'turn/end');
  requireCondition(endings.length === 1 && endings[0]?.data?.reason?.kind === 'completed');
}

async function run(ctx) {
  const prompt = await readPrompt();
  await ctx.get('loader')?.await();
  const configured = ctx.agentDefaultModel.currentSelection();
  requireCondition(configured?.provider === PROVIDER && configured?.model === MODEL);
  requireCondition(ctx.tools.schemas().length === 0);

  const selection = Object.freeze({ provider: PROVIDER, model: MODEL });
  const sessionId = SessionId(randomUUID());
  let mounted;
  const { agent } = await ctx.agents.create({
    sessionId,
    meta: { cwd: process.cwd() },
    agentOptions: { provider: PROVIDER, model: MODEL, maxTokens: 2048 },
    setup: async agentCtx => {
      installModelSelection(agentCtx, { current: selection, assembled: undefined });
      mounted = await ctx.agentPresets.mount(agentCtx, 'finance');
    },
  });
  requireCondition(agent.id === sessionId && mounted?.id === 'finance');
  requireCondition(ctx.agentPresets.composedPreset(agent.ctx) === 'finance');
  requireToolSurface(ctx, agent);
  await agent.whenIdle();
  agent.followup(createUserMessage({
    source: { kind: 'user' },
    content: [{ type: 'text', text: prompt }],
  }));
  await agent.whenIdle();
  requireToolSurface(ctx, agent);
  requireCompletedTurn(agent.session.events);
  const text = finalText(agent.session.events);
  const toolCalls = agent.session.events.filter(event => event.type === 'tool/call').length;

  await ctx.sessions.flush(agent.session);
  const raw = await ctx.sessionPersistence.readRaw(agent.id, AbortSignal.timeout(10000));
  requireCondition(raw?.meta?.id === agent.id && typeof raw.content === 'string');
  requireCondition(Buffer.byteLength(raw.content, 'utf8') <= MAX_DURABLE_BYTES);
  const rows = raw.content.split('\n').filter(line => line.trim().length > 0).map(line => JSON.parse(line));
  requireCondition(rows.every(row => row !== null && typeof row === 'object' && !Array.isArray(row)));
  requireCompletedTurn(rows);
  requireCondition(finalText(rows) === text);
  requireCondition(rows.filter(row => row.type === 'tool/call').length === toolCalls);
  const storedPrompts = rows.filter(row => row.type === 'user/message').map(row => row.data);
  requireCondition(storedPrompts.some(message => Array.isArray(message?.content)
    && message.content.filter(block => block.type === 'text').map(block => block.text).join('') === prompt));
  requireToolSurface(ctx, agent);
  return { status: 'completed', text, session_id: agent.id, tool_calls: toolCalls, durable_verified: true };
}

function encodedResult(result) {
  const body = Buffer.from(JSON.stringify(result) + '\n', 'utf8');
  requireCondition(body.length <= MAX_RESULT_BYTES);
  return body;
}

async function writeResult(body) {
  // The controller gives fd3 an anonymous pipe; never open a path or fall back
  // to stdout/stderr. Waiting for finish lets it receive the complete JSON.
  const output = createWriteStream(null, { fd: 3, autoClose: false });
  await new Promise((resolve, reject) => {
    output.once('error', reject);
    output.once('finish', resolve);
    output.end(body);
  });
}

async function runAndExit(ctx) {
  let outputAttempted = false;
  let exitCode = 1;
  try {
    const result = encodedResult(await run(ctx));
    outputAttempted = true;
    await writeResult(result);
    exitCode = 0;
  } catch {
    // A partially failed pipe write must not be followed by a second JSON value.
    if (!outputAttempted) {
      outputAttempted = true;
      try { await writeResult(encodedResult(FAILURE)); } catch { /* Controller detects pipe/exit failure. */ }
    }
  } finally {
    try { await ctx.appExit(exitCode); } catch { process.exitCode = 1; }
  }
}

export function apply(ctx) {
  if (started) {
    try { Promise.resolve(ctx.appExit(1)).catch(() => { process.exitCode = 1; }); }
    catch { process.exitCode = 1; }
    return;
  }
  started = true;
  // Returning this promise would make the loader await the driver while the
  // driver awaits the loader. The task itself contains all failure handling.
  void runAndExit(ctx);
}
