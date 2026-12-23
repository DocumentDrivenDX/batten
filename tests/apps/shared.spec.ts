import {test, expect, type APIRequestContext} from '@playwright/test';
import {InvitedHost} from './invited_host.js';

let host: InvitedHost;
test.beforeAll(async () => {test.setTimeout(300_000); host = await InvitedHost.create('shared_host.py');});
test.afterAll(() => host.stop());

const app = () => host.url + '/apps/notebook';

async function signIn(request: APIRequestContext, actor: string): Promise<void> {
  const signed = await request.post(app() + '/api/local-session', {data: {actor}, headers: {origin: host.url}});
  expect(signed.status()).toBe(200);
}
async function call(request: APIRequestContext, operation: string, inputs: object, key?: string): Promise<{status: number; body: any}> {
  const answer = await request.post(`${app()}/api/operations/${operation}`, {data: {inputs, key}, headers: {origin: host.url}});
  return {status: answer.status(), body: await answer.json()};
}
const text = (values: Record<string, string>) => Object.fromEntries(Object.entries(values).map(([name, value]) => [name, {string: value}]));
let keys = 0;
const key = () => (++keys).toString(16).padStart(32, '0');

async function add(request: APIRequestContext, note: string, owner: string): Promise<number> {
  const added = await call(request, 'add_note', text({note_id: note, note_owner: owner, note_body: 'fabricated'}), key());
  return added.status;
}
async function notes(request: APIRequestContext): Promise<string[]> {
  const listed = await call(request, 'list_notes', {});
  expect(listed.status).toBe(200);
  return listed.body.result.rows.map((row: {note_id: string}) => row.note_id);
}
async function whoami(request: APIRequestContext): Promise<string> {
  return (await call(request, 'whoami', {})).body.result.id;
}

test('a development identity and an invited person each keep only their own notes on a shared installation', async ({browser}) => {
  const rowan = await browser.newContext();
  await signIn(rowan.request, 'rowan');
  const rowanId = await whoami(rowan.request);
  expect(rowanId).toMatch(/^local:[0-9a-f]{32}$/);
  expect(await add(rowan.request, 'r1', rowanId)).toBe(200);
  const issued = await call(rowan.request, 'invite', {notebook: 'nb1', email: 'dana@example.org'}, key());
  expect(issued.status).toBe(200);
  const token: string = issued.body.result.token;

  const dana = await browser.newContext();
  const page = await dana.newPage();
  await signIn(dana.request, 'dana');
  expect((await call(dana.request, 'list_notes', {})).status).toBe(403);
  await page.goto(`${app()}/_batten/join#${token}`);
  await page.waitForURL(app() + '/');
  await expect(page.locator('h1')).toHaveText('Notebook');
  expect(await notes(dana.request)).toEqual([]);
  const danaId = await whoami(dana.request);
  expect(danaId).toMatch(/^invited:[0-9a-f]{32}$/);
  expect(await add(dana.request, 'd1', danaId)).toBe(200);
  expect(await notes(dana.request)).toEqual(['d1']);
  expect(await add(dana.request, 'd2', rowanId)).not.toBe(200);

  const sasha = await browser.newContext();
  await signIn(sasha.request, 'sasha');
  const sashaId = await whoami(sasha.request);
  expect(sashaId).not.toBe(rowanId);
  expect(await add(sasha.request, 's1', sashaId)).toBe(200);
  expect(await notes(sasha.request)).toEqual(['s1']);
  expect(await notes(rowan.request)).toEqual(['r1']);
  for (const context of [rowan, dana, sasha]) await context.close();
});
