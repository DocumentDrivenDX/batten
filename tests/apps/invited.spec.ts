import {test, expect, type APIRequestContext} from '@playwright/test';
import {InvitedHost} from './invited_host.js';

let host: InvitedHost;
test.beforeAll(async () => {test.setTimeout(300_000); host = await InvitedHost.create();});
test.afterAll(() => host.stop());

const app = () => host.url + '/apps/shared-requests';

async function signIn(request: APIRequestContext, actor: string): Promise<void> {
  const signed = await request.post(app() + '/api/local-session', {data: {actor}, headers: {origin: host.url}});
  expect(signed.status()).toBe(200);
}
async function call(request: APIRequestContext, operation: string, inputs: object): Promise<{status: number; body: any}> {
  const answer = await request.post(`${app()}/api/operations/${operation}`, {data: {inputs}, headers: {origin: host.url}});
  return {status: answer.status(), body: await answer.json()};
}

test('an outside person opens the link, joins, and decides only the invited request', async ({browser}) => {
  const rowan = await browser.newContext();
  await signIn(rowan.request, 'rowan');
  const issued = await call(rowan.request, 'invite', {request: 'r1', email: 'dana@example.org'});
  expect(issued.status).toBe(200);
  const token: string = issued.body.result.token;
  await rowan.close();

  const dana = await browser.newContext();
  const page = await dana.newPage();
  await signIn(dana.request, 'dana');
  expect((await call(dana.request, 'decide', {id: 'r1'})).status).toBe(403);
  await page.goto(`${app()}/_batten/join#${token}`);
  await page.waitForURL(app() + '/');
  await expect(page.locator('h1')).toHaveText('Shared requests');
  expect(page.url()).not.toContain(token);
  const decided = await call(dana.request, 'decide', {id: 'r1'});
  expect(decided.status).toBe(200);
  expect(decided.body.result).toEqual({id: 'r1'});
  const other = await call(dana.request, 'decide', {id: 'r2'});
  expect(other.body.code).toBe('not_entitled');
  await dana.close();
});

test('the link without its token asks for the email again, and another person cannot use it', async ({browser}) => {
  const rowan = await browser.newContext();
  await signIn(rowan.request, 'rowan');
  const issued = await call(rowan.request, 'invite', {request: 'r3', email: 'dana@example.org'});
  const token: string = issued.body.result.token;
  await rowan.close();

  const eli = await browser.newContext();
  const page = await eli.newPage();
  await signIn(eli.request, 'eli');
  await page.goto(`${app()}/_batten/join`);
  await expect(page.locator('#status')).toHaveText('This page needs the link from your invitation. Open the link in your email again.');
  const linked = await eli.newPage();
  await linked.goto(`${app()}/_batten/join#${token}`);
  await expect(linked.locator('#status')).toHaveText('This invitation cannot be used. Ask the person who invited you for a new one.');
  expect(linked.url()).not.toContain(token);
  expect((await call(eli.request, 'decide', {id: 'r3'})).status).toBe(403);
  await eli.close();
});
