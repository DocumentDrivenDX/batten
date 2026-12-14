// SD-010 slice 4: the desk assistant in a browser, over Tether's mounted API.
import {expect, test as base, type Browser, type Page} from '@playwright/test';
import {AgentHost} from './agent_host.js';

const test = base.extend<object, {agent: AgentHost}>({
  agent: [async ({}, use) => {
    const host = await AgentHost.create();
    try {await use(host);} finally {await host.stop();}
  }, {scope: 'worker', timeout: 300_000}],
});

async function assistant(browser: Browser, url: string, actor: string): Promise<Page> {
  const page = await browser.newPage();
  await page.goto(url + '/apps/approval-desk/');
  await page.locator('#actor').selectOption(actor);
  await page.locator('#refresh:enabled').waitFor();
  await page.goto(url + '/apps/approval-desk/assets/assistant.html');
  await page.locator('#send:enabled').waitFor();
  return page;
}

test('a streamed answer appears, a reload resumes, and other people are kept out', async ({agent, browser}) => {
  const blake = await assistant(browser, agent.url, 'blake');
  await blake.locator('#text').fill('Does anything wait for me?');
  await blake.locator('#send').click();
  await expect(blake.locator('#log li[data-role="assistant"]')).toHaveText(['Nothing waits for you.']);
  const session = await blake.evaluate(() => localStorage.getItem('batten.desk.assistant.blake'));
  expect(session).toBeTruthy();

  // A reload reads the conversation back and follows /events again.
  await blake.reload();
  await expect(blake.locator('#log li[data-role="user"]')).toHaveText(['Does anything wait for me?']);
  await expect(blake.locator('#log li[data-role="assistant"]')).toHaveText(['Nothing waits for you.']);

  // An actor change is refused.
  const changed = await blake.evaluate(async id => (await fetch(`../api/agent/sessions/${id}`, {headers: {'x-batten-actor': 'alex'}})).status, session);
  expect(changed).toBe(409);

  // Another person's session is not found.
  const alex = await assistant(browser, agent.url, 'alex');
  const foreign = await alex.evaluate(async id => (await fetch(`../api/agent/sessions/${id}`)).status, session);
  expect(foreign).toBe(404);
});
