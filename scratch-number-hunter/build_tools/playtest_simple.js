global.window = {};
const { chromium } = require('playwright');
const fs = require('fs');
const SHOTS = process.argv[3]; fs.mkdirSync(SHOTS, { recursive: true });
const STARS = ['النجمة 1', 'النجمة 2', 'النجمة 3'];
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 480, height: 360 }, deviceScaleFactor: 2 });
  const errors = [];
  page.on('pageerror', e => errors.push(String(e)));
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  await page.goto('file://' + process.cwd() + '/page.html');
  const b64 = fs.readFileSync(process.argv[2]).toString('base64');
  await page.evaluate(async ({ b64, STARS }) => {
    const s = new Scaffolding.Scaffolding();
    s.width = 480; s.height = 360; s.resizeMode = 'preserve-ratio';
    s.setup(); s.appendTo(document.getElementById('p'));
    const bin = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
    await s.loadProject(bin.buffer);
    window.S = s; window.vm = s.vm;
    window.V = (name) => { const v = vm.runtime.getTargetForStage().lookupVariableByNameAndType(name, ''); return v && v.value; };
    window.setV = (name, val) => { vm.runtime.getTargetForStage().lookupVariableByNameAndType(name, '').value = val; };
    window.sprite = (n) => vm.runtime.getSpriteTargetByName(n);
    window.stars = () => STARS.map(n => { const t = sprite(n); return { n, v: t.lookupVariableByNameAndType('رقمي', '').value, x: t.x, y: t.y, vis: t.visible }; });
    window.state = () => ({ score: +V('النقاط'), lives: +V('القلوب'), time: +V('الوقت'), speed: +V('السرعة'),
      ans: +V('الجواب'), n1: +V('العدد الأول'), n2: +V('العدد الثاني'), place: +V('مكان الصحيح'),
      backdrop: vm.runtime.getTargetForStage().getCostumes()[vm.runtime.getTargetForStage().currentCostume].name });
    window.pilot = { mode: 'idle', log: [] };
    let held = null;
    const press = (k) => { if (held === k) return; if (held) vm.postIOData('keyboard', { key: held, isDown: false }); held = k; if (k) vm.postIOData('keyboard', { key: k, isDown: true }); };
    setInterval(() => {
      const ship = sprite('المركبة');
      const vis = stars().filter(s => s.vis);
      if (!ship.visible || pilot.mode === 'idle' || !vis.length) { press(null); return; }
      const ans = V('الجواب');
      let target = pilot.mode === 'right' ? vis.find(c => c.v == ans) : pilot.mode === 'wrong' ? vis.find(c => c.v != ans) : null;
      if (pilot.mode === 'avoid') target = { x: -200 };   // stay away from all lanes (x=-200 is outside star reach)
      if (!target) { press(null); return; }
      const dx = target.x - ship.x;
      press(Math.abs(dx) < 6 ? null : (dx > 0 ? 'ArrowRight' : 'ArrowLeft'));
    }, 20);
    let last = '';
    setInterval(() => {
      const st = state(); const k = [st.backdrop, st.score, st.lives, st.n1, st.n2, st.place].join('|');
      if (k !== last) { last = k; pilot.log.push({ ...st, stars: stars().map(s => s.v) }); }
    }, 10);
    s.start();
  }, { b64, STARS });
  const sleep = ms => page.waitForTimeout(ms);
  const st = () => page.evaluate(() => state());
  const shot = async n => page.screenshot({ path: `${SHOTS}/${n}.png` });
  const click = async (x, y) => { await page.mouse.click(240 + x, 180 - y); };
  const results = [];
  const check = (name, ok, info) => { results.push({ name, ok: !!ok, info }); };
  const until = async (cond, ms) => { for (let i = 0; i < ms / 100; i++) { const s = await st(); if (cond(s)) return s; await sleep(100); } return st(); };

  // 1 start screen
  await page.evaluate(() => S.greenFlag()); await sleep(1200);
  let s = await st();
  check('شاشة البداية بعد العلم الأخضر', s.backdrop === 'البداية', s);
  check('زر البدء ظاهر والمركبة والنجوم مخفية', await page.evaluate(() => sprite('زر البدء').visible && !sprite('المركبة').visible && stars().every(x => !x.vis)));
  await shot('01_start');

  // 2 button
  await click(0, -135); await sleep(600);
  s = await st();
  check('الضغط على الزر يبدأ اللعب (نقاط 0، قلوب 3، وقت 60)', s.backdrop === 'اللعب' && s.score === 0 && s.lives === 3 && s.time >= 59, s);
  check('الجواب = العدد الأول × العدد الثاني (2..9)', s.ans === s.n1 * s.n2 && s.n1 >= 2 && s.n1 <= 9 && s.n2 >= 2 && s.n2 <= 9, s);
  let sv = (await page.evaluate(() => stars())).map(x => +x.v);
  check('3 نجوم: واحدة صحيحة واثنتان خاطئتان مختلفتان وموجبة', sv.filter(v => v === s.ans).length === 1 && new Set(sv).size === 3 && sv.every(v => v > 0), { sv, ans: s.ans, place: s.place });
  check('النجمة الصحيحة في المكان المختار', sv[s.place - 1] === s.ans, { sv, place: s.place });
  await sleep(900); await shot('02_question');

  // 3 many questions: distinctness + positions spread
  const places = new Set(); let bad = 0;
  for (let i = 0; i < 40; i++) {
    const r = await page.evaluate(() => { vm.runtime.startHats('event_whenbroadcastreceived', { BROADCAST_OPTION: 'سؤال جديد' }); return null; });
    await sleep(80);
    const q = await st(); const v = (await page.evaluate(() => stars())).map(x => +x.v);
    places.add(q.place);
    if (!(q.ans === q.n1 * q.n2 && v.filter(x => x === q.ans).length === 1 && new Set(v).size === 3 && v.every(x => x > 0) && v[q.place - 1] === q.ans)) bad++;
  }
  check('40 سؤالًا عشوائيًا كلها صحيحة، والإجابة الصحيحة تظهر في الأماكن الثلاثة', bad === 0 && places.size === 3, { bad, places: [...places] });

  // 4 play to win (autopilot with arrow keys)
  await page.evaluate(() => { pilot.log = []; pilot.mode = 'right'; });
  let shotMid = false;
  for (let i = 0; i < 600; i++) {
    await sleep(100); s = await st();
    if (!shotMid && s.score >= 40) {
      for (let j = 0; j < 40; j++) { const y = await page.evaluate(() => Math.min(...stars().map(x => x.y))); if (y < 10 && y > -30) break; await sleep(50); }
      await shot('03_playing'); shotMid = true;
    }
    if (s.backdrop !== 'اللعب') break;
  }
  await page.evaluate(() => { pilot.mode = 'idle'; });
  const log = await page.evaluate(() => pilot.log);
  const scores = [...new Set(log.map(l => l.score))];
  check('الفوز عند 100 نقطة', s.backdrop === 'الفوز' && s.score === 100, s);
  check('النقاط تزيد 10 في كل إجابة صحيحة', JSON.stringify(scores) === JSON.stringify([0,10,20,30,40,50,60,70,80,90,100].filter(x => x >= scores[0])), scores);
  check('القلوب لم تنقص عند الإجابات الصحيحة', log.every(l => l.lives === 3), log.map(l => l.lives));
  check('السرعة تزيد مع التقدّم', s.speed > 1.5, s.speed);
  await sleep(1300);
  const winUI = await page.evaluate(() => ({ card: sprite('بطاقة النتيجة').visible && sprite('بطاقة النتيجة').getCostumes()[sprite('بطاقة النتيجة').currentCostume].name,
    btn: sprite('زر البدء').visible && sprite('زر البدء').getCostumes()[sprite('زر البدء').currentCostume].name, ship: sprite('المركبة').visible, stars: stars().some(x => x.vis), robot: sprite('روبو').getCostumes()[sprite('روبو').currentCostume].name }));
  check('شاشة الفوز: بطاقة 100 + زر إعادة + روبو سعيد + اختفاء المركبة والنجوم', winUI.card === 'نتيجة100' && winUI.btn === 'إعادة' && !winUI.ship && !winUI.stars && winUI.robot === 'سعيد', winUI);
  await shot('04_win');
  const t1 = (await st()).time; await sleep(2200); const s2 = await st();
  check('المؤقت يتوقف بعد الفوز ولا يتحول إلى خسارة', s2.time === t1 && s2.backdrop === 'الفوز', { t1, s2 });

  // 5 replay -> lose by wrong answers
  await click(0, -135); await sleep(600);
  s = await st();
  check('إعادة اللعب تصفّر كل شيء', s.backdrop === 'اللعب' && s.score === 0 && s.lives === 3 && s.time >= 59 && s.speed === 1.5, s);
  await page.evaluate(() => { pilot.log = []; pilot.mode = 'wrong'; });
  for (let i = 0; i < 400; i++) { await sleep(100); s = await st(); if (s.backdrop !== 'اللعب') break; }
  await page.evaluate(() => { pilot.mode = 'idle'; });
  const lives = [...new Set([3, ...(await page.evaluate(() => pilot.log)).map(l => l.lives)])];
  check('الإجابات الخاطئة تنقص القلوب 3→2→1→0 ثم خسارة', s.backdrop === 'الخسارة' && JSON.stringify(lives) === '[3,2,1,0]', { lives, s });
  await sleep(1300);
  const loseUI = await page.evaluate(() => ({ card: sprite('بطاقة النتيجة').visible, btn: sprite('زر البدء').visible, hearts: sprite('عداد القلوب').visible }));
  check('شاشة الخسارة: بطاقة النتيجة وزر الإعادة', loseUI.card && loseUI.btn && !loseUI.hearts, loseUI);
  await shot('05_lose');

  // 6 missed correct star costs a heart and gives a new question
  await click(0, -135); await sleep(400);
  await page.evaluate(() => { pilot.mode = 'idle'; sprite('المركبة').setVisible(false); });  // ship out of the way: no star can be caught
  const q0 = await st();
  s = await until(x => x.lives < 3, 15000);
  await sleep(300); const q1 = await st(); await page.evaluate(() => sprite('المركبة').setVisible(true));
  check('فوات النجمة الصحيحة: ينقص قلب ويظهر سؤال جديد', s.lives === 2 && s.backdrop === 'اللعب' && (q1.n1 !== q0.n1 || q1.n2 !== q0.n2 || q1.place !== q0.place), { q0, q1 });

  // 7 timer: counts down, and timeout -> lose
  const ta = (await st()).time; await sleep(3100); const tb = (await st()).time;
  check('الوقت ينقص ثانية كل ثانية', ta - tb >= 2 && ta - tb <= 4, { ta, tb });
  await page.evaluate(() => { pilot.mode = 'idle'; setV('القلوب', 99); setV('الوقت', 3); });
  s = await until(x => x.backdrop !== 'اللعب', 6000);
  check('انتهاء الوقت يؤدي إلى الخسارة', s.backdrop === 'الخسارة' && s.time === 0, s);

  // 8 green flag mid-game resets
  await click(0, -135); await sleep(1500);
  await page.evaluate(() => S.greenFlag()); await sleep(800);
  s = await st();
  const mid = await page.evaluate(() => ({ ship: sprite('المركبة').visible, stars: stars().some(x => x.vis), btn: sprite('زر البدء').visible }));
  await sleep(1500); const s3 = await st();
  check('العلم الأخضر أثناء اللعب يعيد شاشة البداية ويوقف المؤقت', s.backdrop === 'البداية' && !mid.ship && !mid.stars && mid.btn && s3.time === s.time, { s, mid, s3 });

  // 9 mouse drag moves the ship
  await click(0, -135); await sleep(300);
  await page.mouse.move(240 + 120, 180 + 100); await page.mouse.down(); await sleep(250);
  const x1 = await page.evaluate(() => sprite('المركبة').x);
  await page.mouse.move(240 - 300, 180 + 100); await sleep(250);
  const x2 = await page.evaluate(() => sprite('المركبة').x);
  await page.mouse.up();
  check('الضغط بالفأرة يحرك المركبة إلى مكان المؤشر، مع حدود ±200', Math.abs(x1 - 120) < 2 && x2 === -200, { x1, x2 });

  check('لا أخطاء في وحدة التحكم', errors.length === 0, errors);
  await browser.close();
  let pass = 0; for (const r of results) { console.log((r.ok ? 'PASS ' : 'FAIL ') + r.name + (r.ok ? '' : '  ' + JSON.stringify(r.info))); if (r.ok) pass++; }
  console.log(`${pass}/${results.length} passed`);
})();
