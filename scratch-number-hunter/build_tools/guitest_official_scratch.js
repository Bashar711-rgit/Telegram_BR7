const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch(); const p = await b.newPage({ viewport: { width: 1280, height: 800 }, deviceScaleFactor: 1 });
  const errs = []; p.on('pageerror', e => errs.push(String(e)));
  await p.goto('http://localhost:8765/index.html'); await p.waitForFunction(() => window.vm, null, { timeout: 60000 });
  await p.waitForTimeout(2500);
  await p.evaluate(async () => { const buf = await (await fetch('simple.sb3')).arrayBuffer(); await vm.loadProject(buf); });
  await p.waitForTimeout(2500);
  await p.evaluate(() => {
    window.V = n => vm.runtime.getTargetForStage().lookupVariableByNameAndType(n, '').value;
    window.sprite = n => vm.runtime.getSpriteTargetByName(n);
    window.st = () => ({ state: vm.runtime.getTargetForStage().getCostumes()[vm.runtime.getTargetForStage().currentCostume].name, score: +V('النقاط'), lives: +V('القلوب'), time: +V('الوقت'), backdrop: vm.runtime.getTargetForStage().getCostumes()[vm.runtime.getTargetForStage().currentCostume].name });
    window.pilot = { mode: 'idle' }; let held = null;
    const press = k => { if (held === k) return; if (held) vm.postIOData('keyboard', { key: held, isDown: false }); held = k; if (k) vm.postIOData('keyboard', { key: k, isDown: true }); };
    setInterval(() => { const ship = sprite('المركبة'); const cl = ['النجمة 1','النجمة 2','النجمة 3'].map(n => sprite(n)).filter(t => t.visible);
      if (!ship.visible || pilot.mode === 'idle' || !cl.length) return press(null);
      const a = V('الجواب'), val = c => c.lookupVariableByNameAndType('رقمي', '').value;
      const t = pilot.mode === 'right' ? cl.find(c => val(c) == a) : cl.find(c => val(c) != a); if (!t) return press(null);
      const dx = t.x - ship.x; press(Math.abs(dx) < 6 ? null : dx > 0 ? 'ArrowRight' : 'ArrowLeft'); }, 20);
  });
  const canvas = await p.$('canvas'); const box = await canvas.boundingBox();
  const clickStage = (x, y) => p.mouse.click(box.x + box.width / 2 + x * box.width / 480, box.y + box.height / 2 - y * box.height / 360);
  const st = () => p.evaluate(() => st());
  const out = [];
  await p.click('img[class*="green-flag"]'); await p.waitForTimeout(1000);
  out.push(['green flag (toolbar button) -> start screen', (await st()).backdrop === 'البداية']);
  await clickStage(0, -135); await p.waitForTimeout(800);
  out.push(['click start button on stage -> playing', (await st()).state === 'اللعب']);
  await p.evaluate(() => pilot.mode = 'right');
  let s; let shot = false;
  for (let i = 0; i < 400; i++) { await p.waitForTimeout(100); s = await st(); if (!shot && s.score >= 30) { shot = true; await p.screenshot({ path: 's_gui_playing.png' }); } if (s.state !== 'اللعب') break; }
  await p.waitForTimeout(2500); s = await st();
  out.push(['win at 100 points', s.backdrop === 'الفوز' && s.score === 100]);
  await p.evaluate(() => pilot.mode = 'idle');
  await clickStage(0, -135); await p.waitForTimeout(800); s = await st();
  out.push(['replay button resets game', s.state === 'اللعب' && s.score === 0 && s.lives === 3]);
  await p.evaluate(() => pilot.mode = 'wrong');
  for (let i = 0; i < 400; i++) { await p.waitForTimeout(100); s = await st(); if (s.state !== 'اللعب') break; }
  await p.waitForTimeout(1500); s = await st();
  out.push(['lose when hearts run out', s.backdrop === 'الخسارة' && s.lives === 0]);
  await p.evaluate(() => pilot.mode = 'idle');
  out.push(['no page errors', errs.length === 0]);
  // code screenshots for the report
  for (const [name, file] of [['النجمة 1', 's_code_star'], ['لوحة السؤال', 's_code_board'], ['المركبة', 's_code_ship']]) {
    await p.evaluate(n => vm.setEditingTarget(sprite(n).id), name); await p.waitForTimeout(1500);
    await p.screenshot({ path: file + '.png' });
  }
  await p.evaluate(() => vm.setEditingTarget(vm.runtime.getTargetForStage().id)); await p.waitForTimeout(1500);
  await p.screenshot({ path: 's_code_stage.png' });
  for (const [n, ok] of out) console.log((ok ? 'PASS ' : 'FAIL ') + n);
  if (errs.length) console.log(errs);
  await b.close();
})();
