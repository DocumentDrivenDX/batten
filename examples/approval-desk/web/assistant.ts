// The desk assistant: Tether's API, mounted by the host at ../api/agent (CONTRACT-033).
import {session, type Actor} from './api';
import {element, fail, message} from './view';

type Text = {role: string; content: string};
type Slot = {value: {record?: {message?: Text | null} | null}};
type Pending = {invocation_id: string; tool: string; arguments: Record<string, unknown> | null};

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

async function render(): Promise<void> {
  if (!current) { log.replaceChildren(); pending.hidden = true; return; }
  const history = await call('GET', `sessions/${current}/history?limit=100`);
  if (!history.ok) throw new Error('The conversation could not be read.');
  const slots: Slot[] = (await history.json()).items;
  const texts = slots.map(slot => slot.value.record?.message).filter((m): m is Text => !!m && !!m.content && m.role !== 'tool');
  log.replaceChildren(...texts.map(line));
  live.hidden = true;
  const asked = await call('GET', `sessions/${current}/pending`);
  waiting = asked.ok ? await asked.json() : null;
  pending.hidden = !waiting;
  if (waiting) element('#pending-text').textContent = `The assistant wants to ${waiting.tool}. Approve it?`;
}

function follow(): void {
  events?.close();
  if (!current) return;
  events = new EventSource(`${AGENT}events?session_id=${encodeURIComponent(current)}`);
  events.addEventListener('reply_text', event => {
    live.textContent = JSON.parse((event as MessageEvent<string>).data).text;
    live.hidden = false;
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
    await render();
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
