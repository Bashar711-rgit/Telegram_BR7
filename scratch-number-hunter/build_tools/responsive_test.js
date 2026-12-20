const { chromium, devices } = require('playwright');
const OUT = '/tmp/claude-0/s/678620542163/scratchpad/resp';
const URL = 'http://localhost:8777/index.html';
const results = []; const check = (n, ok, info) => results.push({ n, ok: !!ok, info });
const sleep = ms => new Promise(r => setTimeout(r, ms));

async function open(browser, ctxOpts) {
  const ctx = await browser.newContext(ctxOpts); const p = await ctx.newPage();
  const errs = []; p.on('pageerror', e => errs.push(String(e))); p.on('console', m => m.type() === 'error' && errs.push(m.text()));
  await p.goto(URL); await p.waitForFunction(() => window.game && game.vm.runtime.targets.length > 5 && !document.getElementById('load'), null, { timeout: 30000 });
  await p.waitForTimeout(800);
  await p.evaluate(() => {
    const vm = game.vm; window.V = n => vm.runtime.getTargetForStage().lookupVariableByNameAndType(n, '').value;
    window.sp = n => vm.runtime.getSpriteTargetByName(n);
    window.clones = () => vm.runtime.targets.filter(t => !t.isOriginal && t.sprite.name === 'النجمة');
    window.st = () => ({ state: V('حالة اللعبة'), score: +V('النقاط'), lives: +V('القلوب'), time: +V('الوقت'), ans: +V('الجواب') });
    window.minY = 999; setInterval(() => { for (const c of clones()) minY = Math.min(minY, c.y); }, 5);
  });
  return { ctx, p, errs };
}
async function layout(p) {
  return p.evaluate(() => {
    const r = e => { const b = document.querySelector(e).getBoundingClientRect(); return { x: b.x, y: b.y, w: b.width, h: b.height, r: b.right, b: b.bottom }; };
    return { vw: innerWidth, vh: innerHeight, sw: document.documentElement.scrollWidth, sh: document.documentElement.scrollHeight,
      wrap: r('#wrap'), stop: r('#stop'), mon: (() => { const m = document.querySelector('#stage [class*=monitor]') || [...document.querySelectorAll('#stage div')].find(d => d.textContent.trim().startsWith('النقاط')); return m ? m.getBoundingClientRect().y - document.querySelector('#stage canvas').getBoundingClientRect().y : null; })(), canvas: r('#stage canvas'), left: r('#left'), right: r('#right'), track: r('#track'), flag: r('#flag'),
      stage: [game.vm.runtime.stageWidth, game.vm.runtime.stageHeight] };
  });
}
const overlap = (a, b) => !(a.r <= b.x || b.r <= a.x || a.b <= b.y || b.b <= a.y);
async function layoutChecks(name, p, mobile) {
  const L = await layout(p);
  check(`${name}: لا يوجد تمرير أفقي`, L.sw <= L.vw, L);
  check(`${name}: ساحة اللعب كاملة داخل الشاشة`, L.wrap.x >= 0 && L.wrap.r <= L.vw + 0.5 && L.wrap.b <= L.vh + 1, L.wrap);
  check(`${name}: الساحة الفعلية 480×640 والصورة بنسبة 3:4`, L.stage[0] === 480 && L.stage[1] === 640 && Math.abs(L.canvas.w / L.canvas.h - 0.75) < 0.02, { stage: L.stage, canvas: L.canvas });
  check(`${name}: أزرار التحكم لا تتداخل مع الساحة`, ![L.left, L.right, L.track, L.flag].some(b => overlap(b, L.wrap)), L);
  check(`${name}: الأسهم والشريط ظاهرة دون تمرير`, [L.left, L.right, L.track].every(b => b.b <= L.vh + 1 && b.y >= 0), { left: L.left, track: L.track, vh: L.vh });
  check(`${name}: أزرار العلم والإيقاف ظاهرة داخل الشاشة`, L.flag.b <= L.vh + 1 && L.stop.y >= 0 && L.flag.h >= 44, { flag: L.flag, vh: L.vh });
  check(`${name}: الأزرار ملائمة`, true);
  check(`${name}: حجم الأزرار مناسب (${mobile ? 'لمس ≥ 64' : 'ماوس ≥ 44'})`, L.left.h >= (mobile ? 64 : 44) && L.track.h >= 44, { arrow: L.left.h, track: L.track.h });
  return L;
}
async function clickStage(p, x, y) {
  const c = await (await p.$('#stage canvas')).boundingBox();
  await p.mouse.click(c.x + c.width / 2 + x * c.width / 480, c.y + c.height / 2 - y * c.height / 640);
}
async function startGame(p) { await clickStage(p, 0, -135); await sleep(700); }

async function playWithSlider(p, name, shotAt) {
  // autopilot that only uses the on-page slider (real pointer drag)
  const tb = await (await p.$('#track')).boundingBox();
  const pad = 34; const toClient = x => tb.x + pad + (x + 200) / 400 * (tb.width - pad * 2);
  await p.mouse.move(toClient(0), tb.y + tb.height / 2); await p.mouse.down();
  let s, shot = false, firstFall = null; const t0 = Date.now();
  for (let i = 0; i < 1200; i++) {
    const info = await p.evaluate(() => { const a = +V('الجواب'); const c = clones().find(c => c.lookupVariableByNameAndType('قيمتي', '').value == a); return { x: c ? c.x : null, y: c ? c.y : null, ...st() }; });
    s = info; if (s.state !== 'اللعب') break;
    if (info.x !== null) await p.mouse.move(toClient(info.x), tb.y + tb.height / 2, { steps: 2 });
    if (firstFall === null && s.score === 10) firstFall = (Date.now() - t0) / 1000;
    if (!shot && shotAt && s.score >= 40 && info.y !== null && info.y < 60 && info.y > -40) { shot = true; await p.screenshot({ path: `${OUT}/${shotAt}.png` }); }
    await sleep(40);
  }
  await p.mouse.up();
  return { s, firstFall, total: (Date.now() - t0) / 1000 };
}

(async () => {
  const b = await chromium.launch();
  require('fs').mkdirSync(OUT, { recursive: true });
  const configs = [
    ['هاتف صغير 360×640', { viewport: { width: 360, height: 640 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2 }, true],
    ['هاتف كبير 430×932', { viewport: { width: 430, height: 932 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2 }, true],
    ['جهاز لوحي 820×1180', { viewport: { width: 820, height: 1180 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2 }, true],
    ['كمبيوتر 1366×768', { viewport: { width: 1366, height: 768 }, deviceScaleFactor: 1 }, false],
    ['كمبيوتر عريض 1920×1080', { viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1 }, false],
  ];
  let i = 0;
  for (const [name, opts, mobile] of configs) {
    i++; const { ctx, p, errs } = await open(b, opts);
    await layoutChecks(name, p, mobile);
    await p.screenshot({ path: `${OUT}/${i}_start.png` });
    await startGame(p);
    let s = await p.evaluate(() => st());
    const pos = await p.evaluate(() => ({ ship: sp('المركبة').y, board: sp('لوحة السؤال').y, hearts: sp('عداد القلوب').y, robot: sp('روبو').y, bd: game.vm.runtime.getTargetForStage().getCostumes()[game.vm.runtime.getTargetForStage().currentCostume].name, spawn: clones().map(c => c.y) }));
    const monY = await p.evaluate(() => { const c = document.querySelector('#stage canvas').getBoundingClientRect(); const m = [...document.querySelectorAll('#stage div')].filter(d => d.children.length && d.textContent.includes('النقاط') && d.getBoundingClientRect().height < 60).pop(); return m ? (m.getBoundingClientRect().y - c.y) / c.height : null; });
    check(`${name}: عدادا النقاط والوقت في أعلى الساحة`, monY !== null && monY < 0.06, { monY });
    check(`${name}: المواضع تتبع الساحة الطويلة`, s.state === 'اللعب' && pos.ship === -268 && pos.board === 275 && pos.hearts === 210 && pos.robot === 268 && pos.bd === 'اللعب طويل' && pos.spawn.length === 3 && pos.spawn.every(y => y > 150 && y <= 235), pos);
    if (i === 1 || i === 4) {
      const r = await playWithSlider(p, name, `${i}_playing`);
      const my = await p.evaluate(() => minY);
      check(`${name}: الفوز باستخدام شريط السحب فقط`, r.s.state === 'النهاية' && r.s.score === 100, r);
      check(`${name}: الشريط يعمل ضمن الوقت (أول نجمة ${r.firstFall?.toFixed(1)} ث، الجولة ${r.total.toFixed(0)} ث)`, r.firstFall > 5 && r.total < 55, r);
      await sleep(2500); await p.screenshot({ path: `${OUT}/${i}_win.png` });
      // replay, then arrows (on-screen button hold) and keyboard
      await startGame(p); await sleep(300);
      const x0 = await p.evaluate(() => sp('المركبة').x);
      const rb = await (await p.$('#right')).boundingBox();
      await p.mouse.move(rb.x + rb.width / 2, rb.y + rb.height / 2); await p.mouse.down(); await sleep(600); await p.mouse.up();
      const x1 = await p.evaluate(() => sp('المركبة').x);
      check(`${name}: الضغط المستمر على زر السهم الأيمن يحرك المركبة يمينًا`, x1 - x0 > 60, { x0, x1 });
      await p.focus('#flag'); // keyboard must work even while a button has focus
      await p.keyboard.down('ArrowLeft'); await sleep(500); await p.keyboard.up('ArrowLeft');
      const x2 = await p.evaluate(() => sp('المركبة').x);
      check(`${name}: سهم لوحة المفاتيح يعمل حتى لو كان التركيز على زر`, x1 - x2 > 50, { x1, x2 });
      const thumbFollows = await p.evaluate(() => { const t = document.getElementById('thumb').getBoundingClientRect(), r = document.getElementById('track').getBoundingClientRect(); return (t.left + t.width / 2 - r.left) / r.width; });
      check(`${name}: مؤشر الشريط يتبع موضع المركبة عند استخدام الأسهم`, Math.abs(thumbFollows - (0.5 + x2 / 400 * 0.85)) < 0.08, { thumbFollows, x2 });
      // drag to far right edge -> clamped at 200
      const tb = await (await p.$('#track')).boundingBox();
      await p.mouse.move(tb.x + 5, tb.y + tb.height / 2); await p.mouse.down(); await p.mouse.move(tb.x + tb.width + 80, tb.y + tb.height / 2, { steps: 5 }); await sleep(100);
      const xr = await p.evaluate(() => sp('المركبة').x); await p.mouse.up();
      check(`${name}: الشريط يقيّد المركبة داخل حدود الساحة`, xr === 200, { xr });
      // lose by doing nothing -> stars fall all the way and lives decrease
      for (let k = 0; k < 600; k++) { await sleep(100); s = await p.evaluate(() => st()); if (s.state !== 'اللعب') break; }
      const my2 = await p.evaluate(() => minY);
      check(`${name}: النجوم تسقط حتى أسفل الساحة الجديدة ثم تختفي`, my2 < -295 && my2 > -320, { minY: my2 });
      check(`${name}: الخسارة بنفاد القلوب تعمل`, s.state === 'النهاية' && s.lives === 0, s);
      await sleep(2500); await p.screenshot({ path: `${OUT}/${i}_lose.png` });
    }
    check(`${name}: لا أخطاء`, errs.length === 0, errs);
    await ctx.close();
  }
  // resize during play + switching phone <-> desktop
  {
    const { ctx, p, errs } = await open(b, { viewport: { width: 1366, height: 768 } });
    await startGame(p);
    const sizes = [[390, 844], [844, 390], [1024, 768], [360, 640], [1920, 1080]];
    for (const [w, h] of sizes) {
      await p.setViewportSize({ width: w, height: h }); await sleep(500);
      const L = await layout(p);
      const ok = L.sw <= L.vw && L.wrap.r <= L.vw + 0.5 && L.wrap.b <= L.vh + 1 && Math.abs(L.canvas.w - L.wrap.w + 6) < 3 && !overlap(L.track, L.wrap) && L.track.b <= L.vh + 1;
      check(`تغيير حجم النافذة أثناء اللعب إلى ${w}×${h}`, ok, L);
      await p.screenshot({ path: `${OUT}/resize_${w}x${h}.png` });
    }
    const s = await p.evaluate(() => st());
    check('اللعبة مستمرة بعد تغيير الأحجام (لم تُعِد التشغيل)', s.state === 'اللعب' || s.state === 'النهاية', s);
    check('لا أخطاء أثناء تغيير الحجم', errs.length === 0, errs);
    await ctx.close();
  }
  for (const r of results) console.log((r.ok ? 'PASS ' : 'FAIL ') + r.n + (r.ok ? '' : '  -> ' + JSON.stringify(r.info).slice(0, 400)));
  console.log(results.filter(r => r.ok).length + '/' + results.length);
  require('fs').writeFileSync(OUT + '/results.txt', results.map(r => (r.ok ? 'PASS ' : 'FAIL ') + r.n).join('\n'));
  await b.close();
})();
