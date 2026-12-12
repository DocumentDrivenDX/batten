import {session, type Actor, type RequestRecord} from './api';
import listQuery, {type documentsRequestsQuery} from './generated/documentsRequestsQuery.graphql';
import oneQuery, {type documentsRequestQuery} from './generated/documentsRequestQuery.graphql';
import {Refused, read} from './graphql';
import {element, facts, fail, message, notice, row} from './view';

type Row = NonNullable<documentsRequestQuery['response']['request']>;
const PAGE = 10;
const WHY: Record<string, string> = {
  404: 'This installation has no GraphQL, so this page cannot show requests. Use the approval desk instead.',
  412: 'This page and the host do not match. Reload the page once. If this message stays, the installation needs an update.',
  DENIED: 'You may not read these requests.',
  LIMIT_EXCEEDED: 'The host is busy. Try again in a moment.',
};
const list = element<HTMLUListElement>('#requests');
const detail = element<HTMLElement>('#detail');
const refresh = element<HTMLButtonElement>('#refresh');
const next = element<HTMLButtonElement>('#next');
let actor: Actor | null = null;
let last = ''; // The person shown last, to say when that changes.
let rows: Row[] = [];
let start = 0;
let cursor: string | null = null;
let chosen = '';
let loading = false;
let known = false; // The list was answered.
let checking: Promise<unknown> | null = null; // The open question who is signed in.
let epoch = 0; // Each question raises it. An answer to an older one is dropped.

const record = ({decidedBy, ...rest}: Row): RequestRecord => ({...rest, decided_by: decidedBy});

function caption(): string {
  if (!actor) return 'Sign in at the approval desk to see requests.';
  if (checking) return 'Checking who is signed in…';
  if (loading) return 'Loading…';
  if (!known) return 'Requests could not be read.';
  return rows.length ? `Requests ${start + 1} to ${start + rows.length}` : 'No requests to show.';
}

function render(): void {
  list.replaceChildren(...(checking ? [] : rows).map(item => row(record(item), item.id === chosen, () => void open(item.id))));
  list.setAttribute('aria-busy', String(loading));
  detail.hidden = !!checking;
  element('#who').textContent = checking ? '…' : actor?.name || 'Nobody';
  element('#count').textContent = caption();
  refresh.disabled = !actor || loading || !!checking;
  next.disabled = loading;
  next.hidden = !cursor || !!checking;
}

function describe(text: string): void {
  const value = document.createElement('p');
  value.className = 'detail-placeholder'; value.textContent = text;
  detail.replaceChildren(value);
}

function clear(): void {
  rows = []; cursor = null; chosen = ''; start = 0; known = false;
  describe('');
}

async function again(): Promise<void> {
  await enter();
  if (notice.hidden) message('The host refused that, so the list was read again.', true);
}

async function ask<T>(question: (actor: string) => Promise<T>, show: (answer: T) => void, follow: boolean): Promise<void> {
  if (!actor) return;
  const current = ++epoch;
  render();
  try {
    const answer = await question(actor.id);
    await settled();
    if (current === epoch) show(answer);
  } catch (error) {
    await settled();
    if (current !== epoch) return;
    const code = error instanceof Refused ? error.code : '';
    if (follow && ['ACTOR_CHANGED', 'DENIED'].includes(code)) {await again(); return;}
    chosen = ''; describe('');
    fail(WHY[code] || 'The host did not answer. Try again.', !follow);
  }
  if (current === epoch) {loading = false; render();}
}

/** Without `follow`, a refusal is shown and not followed, so that entering never repeats itself. */
async function load(after: string | null, follow = true): Promise<void> {
  loading = true; chosen = ''; describe('');
  if (follow) notice.hidden = true;
  await ask(who => read<documentsRequestsQuery>(listQuery, {first: PAGE, after}, who), ({requests}) => {
    const from = after ? start + rows.length : 0;
    clear();
    start = from; rows = requests.edges.map(edge => edge.node);
    cursor = requests.pageInfo.hasNextPage ? requests.pageInfo.endCursor || null : null;
    known = true;
    if (rows.length) describe('Select a request to read its current record.');
  }, follow);
}

async function open(id: string): Promise<void> {
  if (loading) return;
  chosen = id; notice.hidden = true; describe('Loading…');
  await ask(who => read<documentsRequestQuery>(oneQuery, {id}, who), ({request}) => {
    if (request) {detail.replaceChildren(...facts(record(request))); detail.focus();}
    else describe('This request is no longer available to you.');
  }, true);
}

/** Drop every row, then show whoever the session says is signed in. */
async function enter(): Promise<void> {
  const current = ++epoch;
  actor = null; loading = false; notice.hidden = true; clear(); render();
  const value = await session().catch(() => undefined);
  if (current !== epoch) return;
  if (value === undefined) {message('The host did not answer. Reload the page to try again.', true); return;}
  if (last && last !== value?.id) message(value ? 'Another person signed in, in this browser.' : 'You are signed out in this browser.', true);
  actor = value; last = value?.id || ''; render();
  await load(null, false);
}

/** Another tab may have signed in or out. Until the host says who is signed in, nothing is shown or drawn. */
async function look(): Promise<void> {
  if (document.hidden) return;
  const answer = session().catch(() => undefined);
  checking = answer;
  render();
  const value = await answer;
  if (checking !== answer) return; // A newer look decides.
  checking = null;
  if (value === undefined || value?.id !== actor?.id) await enter();
  else render();
}

async function settled(): Promise<void> {
  while (checking) await checking;
}

refresh.addEventListener('click', () => void load(null));
next.addEventListener('click', () => void load(cursor));
document.addEventListener('visibilitychange', () => void look());
void enter();
