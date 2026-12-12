import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {resolve} from 'node:path';
import {test, expect, api} from './fixtures.js';

const digest = createHash('sha256').update(readFileSync(resolve('examples/approval-desk/src/approval_desk/schema.graphql'))).digest('hex');

test('a second tab cannot use the first tab actor', async ({app, browser}) => {
  const context = await browser.newContext();
  const [alex, blake] = await Promise.all([context.newPage(), context.newPage()]);
  for (const [page, actor] of [[alex, 'alex'], [blake, 'blake']] as const) {
    await page.goto(app.url);
    await page.getByRole('link', {name: 'Open Approval desk', exact: true}).click();
    await page.locator('#actor').selectOption(actor);
    await page.locator('#actor:enabled').waitFor();
  }
  const stale = await alex.evaluate(async digest => {
    const response = await fetch('./api/graphql', {method: 'POST', headers: {'content-type': 'application/json', 'x-batten-actor': 'alex', 'x-lintel-api': digest}, body: JSON.stringify({query: '{ requests(first: 1) { edges { node { id } } } }'})});
    return response.status;
  }, digest);
  expect(stale).toBe(409);
  const changed = await alex.evaluate(async digest => {
    const response = await fetch('./api/graphql', {method: 'POST', headers: {'content-type': 'application/json', 'x-batten-actor': 'alex', 'x-lintel-api': digest}, body: JSON.stringify({query: 'mutation { submitRequest(title: "Fabricated", invocationKey: "' + crypto.randomUUID() + '") { status } }'})});
    return response.status;
  }, digest);
  expect(changed).toBe(409);
  expect((await api(blake, 'list', {})).status).toBe('succeeded');
  expect(await alex.evaluate(async () => (await fetch('./api/operations/submit', {method: 'POST', headers: {'content-type': 'application/json', 'x-batten-actor': 'alex'}, body: JSON.stringify({inputs: {title: 'Fabricated stale request'}, key: crypto.randomUUID()})})).status)).toBe(409);
  await context.close();
});
