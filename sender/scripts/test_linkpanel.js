let chromium;
try { ({ chromium } = require('playwright')); }
catch (e) { console.log('\n  skipped: playwright is not installed here.\n');
            console.log('0 passed, 0 failed (skipped)'); process.exit(2); }
const PAGE = process.env.PAGE || '/tmp/lk/p.html';
let P=0,F=0;
const ok=(n,c,x='')=>{ c?(P++,console.log('  ok   '+n)) : (F++,console.log('  FAIL '+n+(x?'  — '+x:''))); };
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({viewport:{width:1400,height:1000}});
  const errs=[]; p.on('pageerror',e=>errs.push(e.message));
  await p.goto('file://' + PAGE); await p.waitForTimeout(300);

  const ed = '#editor', pop = '#linkpop';
  ok('no console errors on load', errs.length===0, errs.join('|'));
  ok('the panel starts hidden', await p.isHidden(pop));

  // --- select the word "here" and add a link
  await p.evaluate(() => {
    const ed=document.getElementById('editor');
    const t=ed.querySelector('p').firstChild;
    const i=t.textContent.indexOf('here');
    const r=document.createRange(); r.setStart(t,i); r.setEnd(t,i+4);
    const s=getSelection(); s.removeAllRanges(); s.addRange(r);
  });
  await p.click('[title="Link"]');
  ok('the panel opens', await p.isVisible(pop));
  ok('it is the panel, not a browser prompt',
     await p.isVisible('#linktext') && await p.isVisible('#linkurl'));
  ok('the selected words become the link text',
     (await p.inputValue('#linktext')) === 'here',
     await p.inputValue('#linktext'));
  ok('Remove is hidden for a new link', await p.isHidden('#linkremove'));

  // --- it refuses a bad address
  await p.fill('#linkurl', 'javascript:alert(1)');
  await p.click('#linkapply');
  ok('a javascript: address is refused', await p.isVisible('#linkerr'));
  ok('and nothing was inserted',
     (await p.innerHTML(ed)).indexOf('javascript') === -1);
  await p.fill('#linkurl', 'notaurl');
  await p.click('#linkapply');
  ok('a non-address is refused', await p.isVisible('#linkerr'));

  // --- a real one
  await p.fill('#linkurl', 'https://www.linkedin.com/in/uj');
  await p.click('#linkapply');
  await p.waitForTimeout(100);
  let html = await p.innerHTML(ed);
  ok('the link is inserted', html.includes('href="https://www.linkedin.com/in/uj"'), html);
  ok('with the right text', html.includes('>here</a>'), html);
  ok('the panel closes', await p.isHidden(pop));
  ok('the rest of the sentence survives', html.includes('and more'), html);

  // --- reopening on an existing link
  await p.evaluate(() => {
    const a=document.querySelector('#editor a');
    const r=document.createRange(); r.selectNodeContents(a);
    const s=getSelection(); s.removeAllRanges(); s.addRange(r);
  });
  await p.click('[title="Link"]');
  ok('it reopens as an edit', (await p.textContent('#linkhead')) === 'Edit link');
  ok('prefilled with the address',
     (await p.inputValue('#linkurl')) === 'https://www.linkedin.com/in/uj');
  ok('prefilled with the text', (await p.inputValue('#linktext')) === 'here');
  ok('and Remove is offered now', await p.isVisible('#linkremove'));

  // --- edit it
  await p.fill('#linktext', 'my LinkedIn');
  await p.fill('#linkurl', 'https://www.linkedin.com/in/ujdev');
  await p.click('#linkapply');
  await p.waitForTimeout(100);
  html = await p.innerHTML(ed);
  ok('the address updates', html.includes('/in/ujdev'), html);
  ok('the text updates', html.includes('>my LinkedIn</a>'), html);
  ok('there is still only one link',
     (html.match(/<a /g)||[]).length === 1, html);

  // --- remove it
  await p.evaluate(() => {
    const a=document.querySelector('#editor a');
    const r=document.createRange(); r.selectNodeContents(a);
    const s=getSelection(); s.removeAllRanges(); s.addRange(r);
  });
  await p.click('[title="Link"]');
  await p.click('#linkremove');
  await p.waitForTimeout(100);
  html = await p.innerHTML(ed);
  ok('Remove takes the link off', !html.includes('<a '), html);
  ok('but keeps the words', html.includes('my LinkedIn'), html);
  ok('and closes the panel', await p.isHidden(pop));

  // --- a link with no selection, and awkward text
  await p.evaluate(() => {
    const ed=document.getElementById('editor');
    const r=document.createRange(); r.selectNodeContents(ed);
    r.collapse(false);
    const s=getSelection(); s.removeAllRanges(); s.addRange(r);
  });
  await p.click('[title="Link"]');
  await p.fill('#linktext', 'Smith & <Sons>');
  await p.fill('#linkurl', 'https://example.com/a?x=1&y=2');
  await p.click('#linkapply');
  await p.waitForTimeout(100);
  html = await p.innerHTML(ed);
  ok('a link with no selection still inserts', html.includes('example.com'), html);
  ok('awkward text cannot become markup',
     html.includes('Smith &amp; &lt;Sons&gt;'), html);

  ok('still no console errors', errs.length===0, errs.join('|'));
  
  await b.close();
  console.log(`\n${P} passed, ${F} failed`);
  process.exit(F?1:0);
})();
