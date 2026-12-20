global.window = {};
const { chromium } = require('playwright');
const fs = require('fs');
const SHOTS = process.argv[3];
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 480, height: 360 }, deviceScaleFactor: 2 });
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  await page.goto('file://' + process.cwd() + '/page.html');
  const b64 = fs.readFileSync(process.argv[2]).toString('base64');
  await page.evaluate(async (b64) => {
    const s = new Scaffolding.Scaffolding();
    s.width = 480; s.height = 360; s.resizeMode = 'preserve-ratio';
    s.setup(); s.appendTo(document.getElementById('p'));
    const bin = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
    await s.loadProject(bin.buffer);
    window.S = s; window.vm = s.vm;
    window.V = (name) => { const v = vm.runtime.getTargetForStage().lookupVariableByNameAndType(name, ''); return v && v.value; };
    window.setV = (name, val) => { vm.runtime.getTargetForStage().lookupVariableByNameAndType(name, '').value = val; };
    window.sprite = (n) => vm.runtime.getSpriteTargetByName(n);
    window.state = () => ({ state: V('حالة اللعبة'), score: +V('النقاط'), lives: +V('القلوب'), time: +V('الوقت'),
      ans: +V('الجواب'), n1: +V('العدد الأول'), n2: +V('العدد الثاني'), backdrop: vm.runtime.getTargetForStage().getCostumes()[vm.runtime.getTargetForStage().currentCostume].name });
    // auto-pilot: mode 'right' -> chase correct star, 'wrong' -> chase a wrong star, 'idle'
    window.pilot = { mode: 'idle', log: [] };
    let held = null;
    const press = (k) => { if (held === k) return; if (held) vm.postIOData('keyboard', { key: held, isDown: false }); held = k; if (k) vm.postIOData('keyboard', { key: k, isDown: true }); };
    setInterval(() => {
      const ship = sprite('المركبة');
      const clones = vm.runtime.targets.filter(t => !t.isOriginal && t.sprite.name === 'النجمة' && t.visible);
      if (!ship || !ship.visible || pilot.mode === 'idle' || !clones.length) { press(null); return; }
      const ans = V('الجواب');
      const val = c => c.lookupVariableByNameAndType('قيمتي', '').value;
      const target = pilot.mode === 'right' ? clones.find(c => val(c) == ans) : clones.find(c => val(c) != ans);
      if (!target) { press(null); return; }
      const dx = target.x - ship.x;
      press(Math.abs(dx) < 6 ? null : (dx > 0 ? 'ArrowRight' : 'ArrowLeft'));
    }, 20);
    // record every change of score/lives/question
    let last = '';
    setInterval(() => {
      const st = state(); const k = [st.state, st.score, st.lives, st.n1, st.n2].join('|');
      if (k !== last) { last = k; pilot.log.push({ ...st, clones: vm.runtime.targets.filter(t => !t.isOriginal && t.sprite.name === 'النجمة').map(c => c.lookupVariableByNameAndType('قيمتي', '').value) }); }
    }, 10);
    s.start();
  }, b64);
  const sleep = ms => page.waitForTimeout(ms);
  const st = () => page.evaluate(() => state());
  const shot = async n => page.screenshot({ path: `${SHOTS}/${n}.png` });
  const click = async (x, y) => { await page.mouse.click(240 + x, 180 - y); };
  const results = [];
  const check = (name, ok, info) => { results.push({ name, ok: !!ok, info }); };

  // ---- Test 1: start screen
  await page.evaluate(() => S.greenFlag()); await sleep(1200);
  let s = await st();
  check('شاشة البداية تظهر بعد العلم الأخضر', s.backdrop === 'البداية' && s.state === 'البداية', s);
  check('زر البدء ظاهر', await page.evaluate(() => sprite('زر البدء').visible));
  await shot('01_start');

  // ---- Test 2: start the game via the button (real mouse click)
  await click(0, -135); await sleep(700);
  s = await st();
  check('الضغط على زر البدء يبدأ اللعب', s.backdrop === 'اللعب' && s.state === 'اللعب' && s.score === 0 && s.lives === 3, s);
  check('سؤال صحيح: الجواب = العدد الأول × العدد الثاني', s.ans === s.n1 * s.n2 && s.n1 >= 2 && s.n1 <= 9 && s.n2 >= 1 && s.n2 <= 9, s);
  let clones = await page.evaluate(() => vm.runtime.targets.filter(t => !t.isOriginal && t.sprite.name === 'النجمة').map(c => c.lookupVariableByNameAndType('قيمتي','').value));
  check('3 نجوم: واحدة صحيحة واثنتان خاطئتان مختلفتان وموجبة', clones.length === 3 && clones.filter(v => v === s.ans).length === 1 && new Set(clones).size === 3 && clones.every(v => v > 0 && v < 100), clones);
  await sleep(1000); await shot('02_question');

  // ---- Test 3: play to win
  await page.evaluate(() => { pilot.log = []; pilot.mode = 'right'; });
  let shotMid = false;
  for (let i = 0; i < 400; i++) {
    await sleep(100); s = await st();
    if (!shotMid && s.score >= 40) {
      // wait until stars are mid-screen for a nice picture
      for (let j = 0; j < 30; j++) { const y = await page.evaluate(() => { const c = vm.runtime.targets.find(t => !t.isOriginal && t.sprite.name === 'النجمة'); return c ? c.y : 999; }); if (y < 0 && y > -40) break; await sleep(50); }
      await shot('03_playing'); shotMid = true;
    }
    if (!window.fb && s.score === 70) { window.fb = 1; await sleep(250); await shot('04a_feedback'); }
    if (s.state !== 'اللعب') break;
  }
  await sleep(2500);
  s = await st();
  const log = await page.evaluate(() => pilot.log);
  const scores = log.map(l => l.score).filter((v, i, a) => i === 0 || v !== a[i - 1]);
  check('الفوز عند الوصول إلى 100 نقطة', s.state === 'النهاية' && s.backdrop === 'الفوز' && s.score === 100, s);
  check('النقاط تزيد 10 لكل إجابة صحيحة', scores.every((v, i) => i === 0 || v - scores[i - 1] === 10), scores);
  check('لا تُفقد قلوب عند الإجابة الصحيحة دائمًا', log.every(l => l.lives === 3 || l.state !== 'اللعب'), log.map(l => l.lives));
  check('بطاقة النتيجة تعرض 100', await page.evaluate(() => { const c = sprite('بطاقة النتيجة'); return c.visible && c.getCostumes()[c.currentCostume].name; }) === 'نتيجة100');
  check('زر الإعادة ظاهر بعد الفوز', await page.evaluate(() => { const b = sprite('زر البدء'); return b.visible && b.getCostumes()[b.currentCostume].name; }) === 'إعادة');
  check('لا توجد نسخ متبقية بعد النهاية', await page.evaluate(() => vm.runtime.targets.filter(t => !t.isOriginal).length) === 0);
  await page.evaluate(() => { pilot.mode = 'idle'; });
  await shot('04_win');
  // all questions asked during the game were valid
  const qs = log.filter(l => l.state === 'اللعب');
  check('كل الأسئلة صحيحة الحساب', qs.every(l => l.ans === l.n1 * l.n2), qs.length + ' records');

  // ---- Test 4: replay, then lose by catching wrong answers
  await click(0, -135); await sleep(600);
  s = await st();
  check('إعادة اللعب تصفّر النقاط والقلوب والوقت', s.state === 'اللعب' && s.score === 0 && s.lives === 3 && s.time >= 59, s);
  await page.evaluate(() => { pilot.log = [state()]; pilot.mode = 'wrong'; });
  for (let i = 0; i < 400; i++) { await sleep(100); s = await st(); if (s.state !== 'اللعب') break; }
  await sleep(2500);
  s = await st();
  const log2 = await page.evaluate(() => pilot.log);
  const lives = log2.map(l => l.lives).filter((v, i, a) => i === 0 || v !== a[i - 1]);
  check('الخسارة عند نفاد القلوب', s.state === 'النهاية' && s.backdrop === 'الخسارة' && s.lives === 0, s);
  check('كل إجابة خاطئة تُنقص قلبًا واحدًا', JSON.stringify(lives) === JSON.stringify([3, 2, 1, 0]), lives);
  check('الإجابة الخاطئة لا تغيّر النقاط (كل تغيير إما +10 أو -قلب)', log2.every((l, i) => i === 0 || (l.score - log2[i-1].score === 0 || (l.score - log2[i-1].score === 10 && l.lives === log2[i-1].lives))), log2.map(l => [l.score, l.lives]));
  await page.evaluate(() => { pilot.mode = 'idle'; });
  await shot('05_lose');

  // ---- Test 5: replay, miss the correct star (do nothing) -> lives lost by missing
  await click(0, -135); await sleep(500);
  await page.evaluate(() => { pilot.log = []; pilot.mode = 'idle'; });
  for (let i = 0; i < 300; i++) { await sleep(100); s = await st(); if (s.lives < 3) break; }
  s = await st();
  check('ترك الإجابة الصحيحة تسقط يُنقص قلبًا ويأتي سؤال جديد', s.lives === 2 && s.state === 'اللعب', s);

  // ---- Test 6: time runs out -> lose screen (give many lives so only the clock can end it)
  await page.evaluate(() => setV('القلوب', 99));
  const t0 = (await st()).time; await sleep(3050); const t1 = (await st()).time;
  check('المؤقت ينقص ثانية كل ثانية', t0 - t1 >= 2 && t0 - t1 <= 4, { t0, t1 });
  await page.evaluate(() => setV('الوقت', 3));
  for (let i = 0; i < 80; i++) { await sleep(100); s = await st(); if (s.state !== 'اللعب') break; }
  await sleep(300); s = await st();
  check('انتهاء الوقت يُنهي اللعبة بشاشة الخسارة', s.state === 'النهاية' && s.backdrop === 'الخسارة' && s.time === 0, s);

  // ---- Test 7: green flag mid-game returns to start screen cleanly
  await click(0, -135); await sleep(1500);
  await page.evaluate(() => S.greenFlag()); await sleep(800);
  s = await st();
  check('العلم الأخضر أثناء اللعب يعيد لشاشة البداية', s.backdrop === 'البداية' && s.state === 'البداية' && await page.evaluate(() => !sprite('المركبة').visible && !sprite('لوحة السؤال').visible && vm.runtime.targets.filter(t => !t.isOriginal).length === 0), s);

  check('لا توجد أخطاء في وحدة التحكم', errors.length === 0, errors);
  for (const r of results) console.log((r.ok ? 'PASS' : 'FAIL') + '  ' + r.name + (r.ok ? '' : '  -> ' + JSON.stringify(r.info)));
  fs.writeFileSync(`${SHOTS}/results.json`, JSON.stringify(results, null, 1));
  await browser.close();
})();
