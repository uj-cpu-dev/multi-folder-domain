let chromium;
try { ({ chromium } = require('playwright')); }
catch (e) { console.log('\n  skipped: playwright is not installed here.\n');
            console.log('0 passed, 0 failed (skipped)'); process.exit(2); }
const BASE = process.env.BASE || 'http://127.0.0.1:8777';
let P=0,F=0;
const ok=(n,c,x='')=>{c?(P++,console.log('  ok   '+n)):(F++,console.log('  FAIL '+n+(x?'  — '+x:'')));};
(async () => {
  const b = await chromium.launch();
  const ctx = await b.newContext();
  const p = await ctx.newPage();
  const errs=[]; p.on('pageerror',e=>errs.push(e.message));
  const URL=BASE+'/p.html';
  await p.goto(URL); await p.waitForTimeout(300);
  ok('no console errors', errs.length===0, errs.join('|'));
  ok('the box starts empty', (await p.innerText('#editor')).trim()==='' ,
     await p.innerText('#editor'));
  ok('no restore notice on a genuinely fresh box', await p.isHidden('#restored'));

  // type something, then reload as if logged out and back in
  await p.fill('.subj input[name=subject]', 'Work in Hull');
  await p.click('#editor');
  await p.keyboard.type('Hello there, we cover the area.');
  await p.waitForTimeout(900);
  await p.goto(URL); await p.waitForTimeout(400);

  ok('the writing survives a reload',
     (await p.innerText('#editor')).includes('we cover the area'),
     await p.innerText('#editor'));
  ok('and so does the subject',
     (await p.inputValue('.subj input[name=subject]'))==='Work in Hull',
     await p.inputValue('.subj input[name=subject]'));
  ok('it says it put it back', await p.isVisible('#restored'));
  ok('and says where it was kept',
     (await p.innerText('#restored')).includes('this browser'),
     await p.innerText('#restored'));

  // discard
  await p.click('#restored button');
  ok('clearing empties the box', (await p.innerText('#editor')).trim()==='' ,
     await p.innerText('#editor'));
  ok('and hides the notice', await p.isHidden('#restored'));
  await p.goto(URL); await p.waitForTimeout(400);
  ok('and it stays gone after a reload', await p.isHidden('#restored'));
  ok('the box is still empty', (await p.innerText('#editor')).trim()==='');

  // arming clears the buffer
  await p.click('#editor'); await p.keyboard.type('about to arm');
  await p.waitForTimeout(900);
  await p.evaluate(() => {
    const f=document.getElementById('composeform');
    const btn=document.createElement('button');
    btn.type='submit'; btn.name='do'; btn.value='arm'; f.appendChild(btn);
    f.addEventListener('submit', e => e.preventDefault(), {once:true});
    btn.click();
  });
  await p.waitForTimeout(200);
  const left = await p.evaluate(() =>
    localStorage.getItem('sender-compose:mail'));
  ok('arming clears the kept copy', left===null, String(left).slice(0,60));

  ok('still no console errors', errs.length===0, errs.join('|'));
  await b.close();
  console.log(`\n${P} passed, ${F} failed`);
  process.exit(F?1:0);
})();
