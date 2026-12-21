const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const ctx = await b.newContext({ viewport: { width: 1280, height: 800 }, hasTouch: true });
  const p = await ctx.newPage(); const errs = []; p.on('pageerror', e => errs.push(String(e)));
  await p.goto('http://localhost:8765/index.html?player'); await p.waitForFunction(() => window.vm, null, { timeout: 60000 }); await p.waitForTimeout(2500);
  await p.evaluate(async () => { const buf = await (await fetch('simple.sb3')).arrayBuffer(); await vm.loadProject(buf); });
  await p.waitForTimeout(2500);
  const box = await (await p.$('canvas')).boundingBox();
  const at = (x, y) => ({ x: box.x + box.width / 2 + x * box.width / 480, y: box.y + box.height / 2 - y * box.height / 360 });
  const shipX = () => p.evaluate(() => vm.runtime.getSpriteTargetByName('المركبة').x);
  const st = () => p.evaluate(() => { const s = vm.runtime.getTargetForStage(); return s.getCostumes()[s.currentCostume].name; });
  const cdp = await ctx.newCDPSession(p);
  const touch = async (type, pt) => cdp.send('Input.dispatchTouchEvent', { type, touchPoints: pt ? [{ x: pt.x, y: pt.y }] : [] });
  const out = [];
  await p.click('img[class*="green-flag"]'); await p.waitForTimeout(1000);
  // start with a finger tap on the start button
  const s = at(0, -135); await touch('touchStart', s); await p.waitForTimeout(80); await touch('touchEnd'); await p.waitForTimeout(800);
  out.push(['finger tap on «ابدأ اللعب» starts the game', (await st()) === 'اللعب']);
  // drag with a finger across the stage
  let pt = at(-150, -60); await touch('touchStart', pt); await p.waitForTimeout(200);
  out.push(['touching the stage moves the ship under the finger', Math.abs((await shipX()) + 150) < 3]);
  for (const x of [-100, -20, 60, 140, 190]) { pt = at(x, -60); await touch('touchMove', pt); await p.waitForTimeout(80); }
  out.push(['dragging the finger: ship follows to x=190', Math.abs((await shipX()) - 190) < 3]);
  pt = at(239, -60); await touch('touchMove', pt); await p.waitForTimeout(120);
  out.push(['ship is clamped at the edge (200)', (await shipX()) === 200]);
  await touch('touchEnd'); await p.waitForTimeout(100);
  // arrow keys still work after releasing
  const x0 = await shipX(); await p.keyboard.down('ArrowLeft'); await p.waitForTimeout(500); await p.keyboard.up('ArrowLeft');
  out.push(['arrow keys still work after touch', x0 - (await shipX()) > 50]);
  // mouse drag (computer)
  pt = at(-80, 0); await p.mouse.move(pt.x, pt.y); await p.mouse.down(); await p.waitForTimeout(150);
  pt = at(100, 0); await p.mouse.move(pt.x, pt.y, { steps: 6 }); await p.waitForTimeout(150);
  out.push(['mouse drag moves the ship', Math.abs((await shipX()) - 100) < 3]); await p.mouse.up();
  // play to win using only touch
  let down = false;
  for (let i = 0; i < 900; i++) {
    const info = await p.evaluate(() => { const a = vm.runtime.getTargetForStage().lookupVariableByNameAndType('الجواب', '').value; const c = ['النجمة 1','النجمة 2','النجمة 3'].map(n => vm.runtime.getSpriteTargetByName(n)).find(t => t.visible && t.lookupVariableByNameAndType('رقمي', '').value == a); return c ? c.x : null; });
    if ((await st()) !== 'اللعب') break;
    if (info !== null) { await touch(down ? 'touchMove' : 'touchStart', at(info, -60)); down = true; }
    await p.waitForTimeout(50);
  }
  await touch('touchEnd'); await p.waitForTimeout(2000);
  const fin = await p.evaluate(() => ({ score: vm.runtime.getTargetForStage().lookupVariableByNameAndType('النقاط', '').value, bd: vm.runtime.getTargetForStage().getCostumes()[vm.runtime.getTargetForStage().currentCostume].name }));
  out.push(['win using only the finger (100 points)', fin.score == 100 && fin.bd === 'الفوز']); console.log(JSON.stringify(fin));
  out.push(['no page errors', errs.length === 0]);
  for (const [n, ok] of out) console.log((ok ? 'PASS ' : 'FAIL ') + n);
  await p.screenshot({ path: 'simple_player_win.png' }); await b.close();
})();
