'use strict';
// Run with playwright-core on NODE_PATH and RF_CHROME pointing to a local Chromium binary.
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

test('search stays editable across empty and populated monitor updates', {
  skip: !process.env.RF_CHROME && 'requires RF_CHROME and playwright-core',
  timeout: 20000
}, async t => {
  const {chromium} = require('playwright-core');
  const browser = await chromium.launch({executablePath:process.env.RF_CHROME});
  t.after(() => browser.close());
  const page = await browser.newPage();
  page.setDefaultTimeout(7000);
  await page.evaluate(html => {
    const app = document.createElement('iframe');
    app.sandbox = 'allow-scripts allow-forms';
    app.width = 728;
    app.height = 900;
    window.rows = [];
    window.reads = 0;
    window.addEventListener('message', ({source,data:{method,id,params}}) => {
      if (source !== app.contentWindow || id == null) return;
      let result = {};
      if (method === 'resources/read') {
        const board = {project:'Test',updated:new Date().toISOString(),experiments:window.rows};
        window.reads++;
        result = {contents:[{uri:params.uri,text:JSON.stringify({ok:true,board})}]};
      } else if (method !== 'ui/initialize') return;
      source.postMessage({jsonrpc:'2.0',id,result},'*');
    });
    app.srcdoc = html;
    document.body.appendChild(app);
  }, fs.readFileSync(path.join(__dirname,'..','monitor.html'),'utf8'));
  const panel = page.frameLocator('iframe');
  const input = panel.getByRole('searchbox');
  const visibleIds = () => panel.locator('.item:visible .id').allTextContents();
  await panel.locator('#empty').waitFor();
  assert.ok(await input.isEnabled());
  await panel.locator('.search').click({position:{x:17,y:15}});
  assert.ok(await input.evaluate(el => document.activeElement === el));
  await page.keyboard.insertText('基线');
  await panel.locator('#searchhint').waitFor();
  const before = await page.evaluate(() => {
    window.rows = [
      {id:'E001',title:'基线',status:'running',gpu:'10'},
      {id:'E002',title:'消融',status:'running',gpu:'1,3'},
      {id:'E003',title:'对照',status:'ready',gpu:''}
    ];
    return window.reads;
  });
  await page.waitForFunction(n => window.reads >= n+2, before);
  await panel.locator('.item:visible').first().waitFor();
  assert.ok(await input.evaluate(el => document.activeElement === el));
  assert.equal(await input.inputValue(),'基线');
  assert.deepEqual(await visibleIds(),['E001']);
  for (const term of ['GPU 1','gpu3','GPU 1,3','e002']) {
    await input.fill(term);
    assert.deepEqual(await visibleIds(),['E002']);
  }
  await input.fill('GPU 0');
  await panel.locator('#reset').click();
  assert.equal(await input.inputValue(),'');
  assert.deepEqual(await visibleIds(),['E001','E002','E003']);
});
