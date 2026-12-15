// The desk assistant: Tether's API, mounted by the host at ../api/agent (CONTRACT-033).
import {session, type Actor} from './api';
import {element, fail, message} from './view';

type Text = {role: string; content: string};
type Slot = {value: {record?: {message?: Text | null} | null}};
type Pending = {invocation_id: string; tool: string; arguments: Record<string, unknown> | null; history_status?: string};
type Delta = {attempt_id: string; offset: number | string; text: string};
const PAGE = 100;

const AGENT = new URL('../api/agent/', import.meta.url).href;
const SPEC = 'desk-assistant';
const log = element<HTMLOListElement>('#log');
const live = element<HTMLElement>('#live');
const form = element<HTMLFormElement>('#ask');
const text = element<HTMLTextAreaElement>('#text');
const send = element<HTMLButtonElement>('#send');
const fresh = element<HTMLButtonElement>('#new');
const pending = element<HTMLElement>('#pending');
let actor: Actor | null = null;
let current: string | null = null;
let events: EventSource | null = null;
let waiting: Pending | null = null;
// Provisional reply text per model attempt, assembled by offset; the newest attempt shows.
const replies = new Map<string, string>();
let attempt = '';

const remembered = (): string => 'batten.desk.assistant.' + (actor?.id ?? '');

async function call(method: string, path: string, body?: unknown): Promise<Response> {
  return await fetch(AGENT + path, {
    method,
    cache: 'no-store',
    headers: {'content-type': 'application/json', 'x-batten-actor': actor?.id ?? ''},
    ...(body === undefined ? {} : {body: JSON.stringify(body)}),
  });
}

function line(item: Text): HTMLLIElement {
  const entry = document.createElement('li');
  entry.dataset.role = item.role;
  entry.textContent = item.content;
  return entry;
}

async function history(): Promise<Text[]> {
  const texts: Text[] = [];
  let start: number | null = 0;
  while (start !== null) {
    const page = await call('GET', `sessions/${current}/history?start=${start}&limit=${PAGE}`);
    if (!page.ok) throw new Error('The conversation could not be read.');
    const body: {items: Slot[]; next_start: number | string | null} = await page.json();
    for (const slot of body.items) {
      const said = slot.value.record?.message;
      if (said && said.content && said.role !== 'tool') texts.push(said);
    }
    start = body.next_start === null || body.next_start === undefined ? null : Number(body.next_start);
  }
  return texts;
}

// What an approval will execute: the tool and its bound arguments, shown before the choice.
function describe(asked: Pending): void {
  const shown = element('#pending-text');
  const args = asked.arguments;
  const ready = (asked.history_status ?? 'ready') === 'ready' && args !== null;
  element<HTMLButtonElement>('#approve').disabled = !ready;
  if (!ready) {
    shown.textContent = `The assistant wants to ${asked.tool}, but what it would do cannot be shown. Decline it, or reload.`;
    return;
  }
  const list = document.createElement('dl');
  list.id = 'pending-arguments';
  for (const [name, value] of Object.entries(args)) {
    const term = document.createElement('dt');
    term.textContent = name;
    const detail = document.createElement('dd');
    detail.textContent = typeof value === 'string' ? value : JSON.stringify(value);
    list.append(term, detail);
  }
  shown.replaceChildren(`The assistant wants to ${asked.tool} with:`, list, 'Approve it?');
}

async function render(): Promise<void> {
  if (!current) { log.replaceChildren(); pending.hidden = true; return; }
  log.replaceChildren(...(await history()).map(line));
  const asked = await call('GET', `sessions/${current}/pending`);
  waiting = asked.ok ? await asked.json() : null;
  pending.hidden = !waiting;
  if (waiting) describe(waiting);
}

function show(): void {
  live.textContent = replies.get(attempt) ?? '';
  live.hidden = !live.textContent;
}

function delta(value: Delta): void {
  const offset = Number(value.offset);
  const before = replies.get(value.attempt_id) ?? '';
  // Offsets count code points, as Python does; a string's own slice counts UTF-16 units.
  replies.set(value.attempt_id, Array.from(before).slice(0, offset).join('') + value.text);
  attempt = value.attempt_id;
  document.dispatchEvent(new CustomEvent('assistant-delta', {detail: replies.get(attempt)}));
  show();
}

function settle(): void {
  replies.clear();
  attempt = '';
  show();
}

function follow(): void {
  events?.close();
  if (!current) return;
  events = new EventSource(`${AGENT}events?session_id=${encodeURIComponent(current)}`);
  events.addEventListener('reply_text', event => delta(JSON.parse((event as MessageEvent<string>).data)));
  events.addEventListener('reply_reset', event => {
    replies.delete(JSON.parse((event as MessageEvent<string>).data).attempt_id);
    show();
  });
  events.addEventListener('entries_appended', () => void render().catch(error => fail(String(error))));
}

async function open(id: string | null): Promise<void> {
  current = id;
  if (id) localStorage.setItem(remembered(), id); else localStorage.removeItem(remembered());
  await render();
  follow();
}

async function create(): Promise<string> {
  const response = await call('POST', 'sessions', {request_id: crypto.randomUUID(), spec: SPEC});
  if (response.status !== 201) throw new Error('The assistant is unavailable.');
  return (await response.json()).id;
}

async function result(url: string): Promise<void> {
  for (let attempt = 0; attempt < 200; attempt += 1) {
    const response = await fetch(url, {cache: 'no-store', headers: {'x-batten-actor': actor?.id ?? ''}});
    if (response.ok && (await response.json()) !== null) return;
    await new Promise(done => setTimeout(done, 150));
  }
  throw new Error('The assistant did not answer in time.');
}

async function ask(event: SubmitEvent): Promise<void> {
  event.preventDefault();
  const said = text.value.trim();
  if (!said || !actor) return;
  send.disabled = true;
  try {
    if (!current) await open(await create());
    log.append(line({role: 'user', content: said}));
    text.value = '';
    const accepted = await call('POST', `sessions/${current}/turns`, {request_id: crypto.randomUUID(), text: said});
    if (accepted.status !== 202) throw new Error(accepted.status === 409 ? 'You are no longer signed in as this person. Reload the page.' : 'The assistant could not take that message.');
    await result((await accepted.json()).result_url);
    settle();
    await render();
    document.dispatchEvent(new CustomEvent('assistant-complete'));
  } catch (error) {
    fail(error instanceof Error ? error.message : String(error));
  } finally {
    send.disabled = false;
  }
}

async function answer(approved: boolean): Promise<void> {
  if (!waiting || !current) return;
  const response = await call('POST', `sessions/${current}/confirmations/${waiting.invocation_id}`, {answer: {approved}});
  if (!response.ok) { fail('The answer was not recorded.'); return; }
  const body = await response.json();
  if (body.result_url) await result(body.result_url);
  settle();
  await render();
}

async function start(): Promise<void> {
  actor = await session();
  element('#who').textContent = actor?.name ?? 'Nobody';
  if (!actor) { message('Sign in at the approval desk to use the assistant.'); return; }
  const known = localStorage.getItem(remembered());
  const found = known ? await call('GET', `sessions/${known}`) : null;
  await open(found?.ok ? known : null);
  send.disabled = false;
  fresh.disabled = false;
}

form.addEventListener('submit', event => void ask(event));
fresh.addEventListener('click', () => void open(null));
element('#approve').addEventListener('click', () => void answer(true));
element('#decline').addEventListener('click', () => void answer(false));
void start().catch(error => fail(error instanceof Error ? error.message : String(error)));
