import { checkSnippets } from './snippets.mjs';
import {execFileSync} from 'node:child_process';
import assert from 'node:assert/strict';
import { resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { createRequire } from 'node:module';
import { chromium } from 'playwright-core';
const axePath = createRequire(import.meta.url).resolve('axe-core/axe.min.js');
async function checkAccessibility(page) {
  const violations = await page.evaluate(async () => {
    const {violations} = await window.axe.run();
    return violations.map(({id, nodes}) => ({id, targets:nodes.map(n=>n.target)}));
  });
  assert.deepEqual(violations, []);
}

const browser=await chromium.launch({channel:'chrome'});
try {
  for(const width of [320,390,1280]){
    const page=await browser.newPage({viewport:{width,height:width<500?568:960},isMobile:width<500,hasTouch:width<500,offline:true});
    await page.addInitScript({path: axePath});
    const issues=[];
    page.on('pageerror',e=>issues.push(e.message));
    page.on('request',r=>{if(/^https?:/.test(r.url()))issues.push(r.url())});
    await page.goto(pathToFileURL(resolve('dist/stream-lab.html')).href);
    await page.waitForFunction(()=>document.querySelector('#stage').textContent.startsWith('Finished'),null,{timeout:7000});
    assert.match(await page.title(), /Streaming redaction.*StreamRedact/);
    assert.equal(await page.locator('link[rel=canonical]').getAttribute('href'),
      'https://anencore94.github.io/streamredact/');
    assert.match(await page.locator('meta[name=description]').getAttribute('content'), /Python/);
    assert.equal(await page.locator('#guide a').count(), 3);
    assert.equal(await page.textContent('#out'),'job=72  customer=  status=ready');
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await checkAccessibility(page);
    await page.screenshot({path:'dist/lab/preview-'+width+'.png',fullPage:true});
    const jumps=page.getByRole('navigation',{name:'Jump to'});
    assert.equal(await jumps.getByRole('link').count(),3);
    await page.keyboard.press('Tab');
    assert(await jumps.getByRole('link',{name:'Settings'}).evaluate(e=>e===document.activeElement));
    assert.deepEqual(await page.locator('footer a[download]').evaluateAll(links=>links.map(a=>a.download)),
      ['LICENSE','NOTICE.txt','RUST-STANDARD-LIBRARY-COPYRIGHT.html']);
    for(const link of await page.locator('nav a,footer a').all()){
      const box=await link.boundingBox();
      assert(box.width>=44 && box.height>=44 && box.x>=0 && box.x+box.width<=width);
    }
    for(const [name,id,first] of [
      ['Output','output','prev'],['Python','python','copy'],['Settings','settings',null]
    ]){
      const link=jumps.getByRole('link',{name,exact:true});
      if(width<500)await link.tap();
      else await link.press('Enter');
      assert.equal(await page.evaluate(()=>document.activeElement.id),id);
      assert(await page.locator('#'+id).evaluate(e=>{
        const top=e.getBoundingClientRect().top;
        return top>=0 && top<innerHeight;
      }));
      await page.keyboard.press('Tab');
      const control=page.locator(first?'#'+first:'#examples button:first-child');
      assert(await control.evaluate(e=>document.activeElement===e));
    }
    await page.getByRole('link',{name:'Back to settings'}).press('Enter');
    assert.equal(await page.evaluate(()=>document.activeElement.id),'settings');
    // Enlarge only the root font. Fixed pixel text would ignore this preference.
    await page.evaluate(()=>{document.documentElement.style.fontSize='32px'});
    for(const selector of ['body','#field','#rule','#mode','#play','#code']){
      assert.equal(await page.locator(selector).evaluate(e=>getComputedStyle(e).fontSize),'32px');
    }
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    const fitsCode=()=>page.locator('#code').evaluate(el=>el.scrollWidth<=el.clientWidth+1);
    assert(await fitsCode());
    for(const selector of ['#field','#rule']){
      assert(await page.locator(selector).evaluate(e=>
        !CSS.supports('field-sizing','content') || e.scrollHeight<=e.clientHeight+1));
    }
    await page.selectOption('#mode','Replace');
    assert.equal(await page.textContent('#out'),'job=72  customer=[ID]  status=ready');
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await page.evaluate(()=>{document.documentElement.style.removeProperty('font-size')});
    await page.getByRole('button',{name:'Log line'}).click();
    const checkPython = async expected => {
      const code = await page.inputValue('#code');
      assert(code.includes('policy = Scanner('));
      if (process.env.LAB_PYTHON) {
        const actual = execFileSync(process.env.LAB_PYTHON, ['-I','-c',code]);
        assert.deepEqual(actual, Buffer.from(expected));
      }
    };
    await checkPython('job=72  customer=  status=ready');
    await page.press('#step','Home');
    assert.equal(await page.textContent('#read'),'0');
    await page.press('#step','ArrowRight');
    await page.press('#prev','Enter');
    assert(await page.locator('#prev').evaluate(el=>el===document.activeElement));
    assert(await page.isDisabled('#prev'));
    await page.press('#step','ArrowRight');
    assert.equal(await page.textContent('#read'),'8');
    await page.press('#next','Enter');
    assert.equal(await page.textContent('#read'),'16');
    await page.press('#prev','Space');
    assert.equal(await page.textContent('#read'),'8');
    await page.press('#play','Enter');
    assert.equal(await page.textContent('#play'),'Pause');
    await page.press('#play','Enter');
    assert.equal(await page.textContent('#play'),'Resume');
    await page.press('#step','End');
    assert.match(await page.textContent('#status'),/31 sent/);
    await page.getByRole('button',{name:'Model reply'}).click();
    assert.equal(await page.textContent('#out'),'Your case  is open.');
    await checkPython('Your case  is open.');
    await page.fill('#field','가 "REF-1234"\n🙂');
    await checkPython('가 ""\n🙂');
    await page.getByRole('button',{name:'Block request'}).click();
    assert.equal(await page.textContent('#stage'),'Blocked');
    assert.equal(await page.textContent('#sent'),'0');
    await checkPython('Blocked 0 bytes sent\n');
    await page.fill('#field','DEMO-12345X');
    await checkPython('Allowed 11 bytes sent\n');
    await page.fill('#field','🙂'.repeat(1025));
    assert.equal(await page.getAttribute('#field','aria-invalid'),'true');
    assert.equal(await page.inputValue('#code'),'');
    assert(await page.isDisabled('#copy'));
    await page.getByRole('button',{name:'Log line'}).click();
    assert(await page.isEnabled('#copy'));
    // Only the display wraps. Capture clipboard requests without touching the system clipboard.
    await page.fill('#field','x'.repeat(4096));
    assert(await fitsCode());
    await page.evaluate(()=>{
      Object.defineProperty(navigator,'clipboard',{configurable:true,value:{
        writeText:async text=>{window.copied=text}
      }});
    });
    await page.press('#copy','Enter');
    assert.equal(await page.evaluate(()=>window.copied),await page.inputValue('#code'));
    assert.match(await page.textContent('#feedback'),/copied/);
    for(const fail of [false,true]){
      await page.evaluate(()=>{
        navigator.clipboard.writeText=()=>new Promise((resolve,reject)=>{
          window.completeCopy=fail=>fail?reject(new Error()):resolve();
        });
      });
      await page.press('#copy','Enter');
      await page.fill('#field',fail?'updated':'changed');
      await page.evaluate(fail=>window.completeCopy(fail),fail);
      assert.equal(await page.textContent('#feedback'),'');
      assert.equal(await page.evaluate(()=>document.activeElement.id),'field');
    }
    await page.getByRole('button',{name:'Log line'}).click();
    await page.evaluate(()=>{
      Object.defineProperty(navigator,'clipboard',{value:undefined});
    });
    await page.click('#copy');
    assert.match(await page.textContent('#feedback'),/Code selected/);
    assert(await page.locator('#code').evaluate(e=>e.selectionEnd-e.selectionStart===e.value.length));
    for(const n of ['1','4','8','16','32','256']){
      await page.selectOption('#size',n);
      assert.equal(await page.textContent('#out'),'job=72  customer=  status=ready');
    }
    await page.selectOption('#mode','Replace');
    for(const width of ['1','4','8','16','32','256']){
      await page.selectOption('#size',width);
      assert.equal(await page.textContent('#out'),'job=72  customer=[ID]  status=ready');
      assert.equal(await page.textContent('#sent'),'35');
      await checkPython('job=72  customer=[ID]  status=ready');
    }
    await page.fill('#field','한글 DEMO-123456 🙂');
    await checkPython('한글 [ID] 🙂');
    await page.fill('#rule','x');
    await page.fill('#field','xxx');
    assert.equal(await page.textContent('#sent'),'12');
    await checkPython('[ID][ID][ID]');
    await page.getByRole('button',{name:'Log line'}).click();
    await page.selectOption('#mode','Block');
    assert.equal(await page.textContent('#sent'),'0');
    await page.fill('#field','DEMO-12345X');
    assert.equal(await page.textContent('#out'),'DEMO-12345X');
    await page.selectOption('#size','1');
    await page.selectOption('#mode','Remove');
    const unicode = '\uFEFF한🙂 DEMO-123456!';
    const clean = '\uFEFF한🙂 !';
    await page.fill('#field',unicode);
    assert.equal(await page.textContent('#out'),clean);
    await checkPython(clean);
    const snippet=await page.inputValue('#code');
    await page.press('#step','Home');
    await page.press('#step','ArrowRight');
    await page.press('#hex','Space');
    assert.equal(await page.textContent('#packets'),'ef');
    assert.equal(await page.textContent('#read'),'1');
    await page.press('#step','End');
    const asHex=text=>Array.from(Buffer.from(text),b=>b.toString(16).padStart(2,'0'));
    assert.deepEqual(await page.locator('#packets span').allTextContents(),asHex(unicode));
    assert.equal(await page.textContent('#out'),asHex(clean).join(' '));
    assert.equal(await page.inputValue('#code'),snippet);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await checkAccessibility(page);
    await page.selectOption('#mode','Block');
    assert.equal(await page.textContent('#sent'),'0');
    assert.equal(await page.textContent('#out'),'');
    assert(await page.isHidden('#out'));
    assert.equal(await page.textContent('#empty-output'),'Request blocked. No bytes sent.');
    await checkAccessibility(page);
    await page.press('#prev','Enter');
    assert.equal(await page.textContent('#empty-output'),'No bytes sent yet.');
    await page.press('#next','Enter');
    assert(await page.locator('#next').evaluate(el=>el===document.activeElement));
    assert(await page.isDisabled('#next'));
    // Simulate a paste that used to silently drop the final character.
    const longRule='x'.repeat(256)+'y';
    await page.fill('#rule','');
    await page.keyboard.insertText(longRule);
    assert.equal(await page.inputValue('#rule'),longRule);
    assert.equal(await page.getAttribute('#rule','aria-invalid'),'true');
    assert.match(await page.textContent('#err'),/256/);
    assert.equal(await page.inputValue('#code'),'');
    assert(await page.isDisabled('#copy'));
    assert.equal(await page.textContent('#stage'),'Stopped');
    await page.fill('#rule','DEMO-\n123456');
    assert.match(await page.textContent('#err'),/one line/);
    assert.equal(await page.textContent('#sent'),'');
    await page.fill('#rule','x'.repeat(256));
    assert.equal(await page.textContent('#stage'),'Allowed');
    await checkPython('Allowed '+Buffer.byteLength(unicode)+' bytes sent\n');
    await page.fill('#rule','[');
    assert(await page.isHidden('#empty-output'));
    assert.equal(await page.textContent('#empty-output'),'');
    assert(await page.isDisabled('#hex'));
    assert(await page.isDisabled('#play'));
    assert(await page.isDisabled('#slow'));
    assert.equal(await page.textContent('#out'),'');
    await checkAccessibility(page);
    // The two broken outputs below both look like U+FFFD when decoded.
    await page.getByRole('button',{name:'Log line'}).click();
    await page.selectOption('#size','1');
    await page.fill('#field','é');
    for(const [rule,byte] of [['\\xC3',0xa9],['\\xA9',0xc3]]){
      await page.selectOption('#mode','Remove');
      await page.fill('#rule',rule);
      assert.equal(await page.textContent('#out'),byte.toString(16));
      assert.equal(await page.textContent('#stage'),'Finished · 1 byte removed');
      await checkPython(Buffer.from([byte]));
      assert.match(await page.textContent('#status'),/not valid UTF-8/);
      await page.uncheck('#hex');
      assert.equal(await page.textContent('#out'),'�');
      assert.match(await page.textContent('#byte-hint'),/not valid UTF-8/);
      await page.press('#step','Home');
      assert.doesNotMatch(await page.textContent('#byte-hint'),/not valid UTF-8/);
      await page.press('#step','End');
      await page.check('#hex');
      await page.selectOption('#mode','Replace');
      const marker=Buffer.from('[ID]'), remaining=Buffer.from([byte]);
      const marked=Buffer.concat(byte===0xa9?[marker,remaining]:[remaining,marker]);
      await checkPython(marked);
      assert.equal(await page.textContent('#out'),marked.toString('hex').match(/../g).join(' '));
      assert.match(await page.textContent('#byte-hint'),/not valid UTF-8/);
      await page.selectOption('#mode','Block');
      assert.equal(await page.textContent('#sent'),'0');
      await checkPython('Blocked 0 bytes sent\n');
      assert.doesNotMatch(await page.textContent('#status'),/not valid UTF-8/);
    }
    await page.fill('#rule','\\xC3\\xA9');
    await page.selectOption('#mode','Remove');
    assert.equal(await page.textContent('#sent'),'0');
    assert.doesNotMatch(await page.textContent('#status'),/not valid UTF-8/);
    await checkPython('');
    assert.equal(await page.textContent('#empty-output'),'All input removed. No bytes sent.');
    await page.fill('#field','');
    for(const mode of ['Remove','Replace','Block']){
      await page.selectOption('#mode',mode);
      assert.equal(await page.textContent('#out'),'');
      assert(await page.isVisible('#empty-output'));
      assert.equal(await page.textContent('#empty-output'),'Empty input. No bytes sent.');
      await checkPython(mode==='Block'?'Allowed 0 bytes sent\n':'');
    }
    await page.fill('#field','—');
    assert.equal(await page.textContent('#sent'),'3');
    assert.equal(await page.textContent('#out'),'e2 80 94');
    assert(await page.isHidden('#empty-output'));
    await page.uncheck('#hex');
    await page.selectOption('#mode','Remove');
    assert(await page.isVisible('#out'));
    assert.equal(await page.textContent('#out'),'—');
    await checkPython('—');
    await page.fill('#rule','absent');
    await page.fill('#field','�');
    await page.selectOption('#mode','Remove');
    await page.uncheck('#hex');
    assert.equal(await page.textContent('#out'),'�');
    assert.doesNotMatch(await page.textContent('#byte-hint'),/not valid UTF-8/);
    await checkPython('�');
    // Packet styling must not turn the rule label into a chip.
    const border=el=>getComputedStyle(el).borderTopWidth;
    assert.equal(await page.locator('#ruleLabel').evaluate(border),'0px');
    assert.notEqual(await page.locator('#packets span').first().evaluate(border),'0px');
    const literal=page.getByRole('checkbox',{name:'Match exact text (case-sensitive)'});
    await literal.press('Space');
    await page.fill('#field','A.+[1] a.+[1]');
    await page.fill('#rule','A.+[1]');
    await page.selectOption('#mode','Replace');
    await page.selectOption('#size','1');
    assert.equal(await page.textContent('#out'),'[ID] a.+[1]');
    await checkAccessibility(page);
    await page.fill('#rule','🙂'.repeat(65));
    assert.match(await page.textContent('#err'),/256 UTF-8 bytes/);
    await page.fill('#field','🙂!');
    assert.equal(await page.textContent('#limit'),'5 / 4,096 UTF-8 bytes');
    assert.equal(await page.inputValue('#code'),'');
    assert.equal(await page.textContent('#sent'),'');
    assert(await page.isDisabled('#copy'));
    await page.getByRole('button',{name:'Log line'}).click();
    assert.equal(await literal.isChecked(),false);
    assert.equal(await page.textContent('#out'),'job=72  customer=  status=ready');
    // A long field normally advances multiple reads per tick.
    await page.getByRole('button',{name:'Block request'}).click();
    await page.fill('#field','.'.repeat(80)+'DEMO-123456');
    await page.selectOption('#size','1');
    const replayCode=await page.inputValue('#code');
    const slow=page.getByRole('checkbox',{name:'One read per second'});
    if(width<500)await slow.tap();
    else await slow.press('Space');
    assert(await slow.isChecked());
    await page.clock.install({time:new Date('2026-01-01T00:00:00Z')});
    await page.clock.pauseAt(new Date('2026-01-01T00:00:10Z'));
    await page.press('#play','Enter');
    await page.clock.runFor(999);
    assert.equal(await page.textContent('#read'),'0');
    await page.clock.runFor(1);
    assert.equal(await page.textContent('#read'),'1');
    await page.keyboard.press('Escape');
    assert.equal(await page.evaluate(()=>document.activeElement.id),'play');
    assert.equal(await page.textContent('#play'),'Resume');
    await page.clock.runFor(2000);
    assert.equal(await page.textContent('#read'),'1');
    await page.press('#play','Enter');
    await page.clock.runFor(1000);
    assert.equal(await page.textContent('#read'),'2');
    await page.evaluate(()=>{
      Object.defineProperty(document,'hidden',{value:true,configurable:true});
      document.dispatchEvent(new Event('visibilitychange'));
      delete document.hidden;
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await page.clock.runFor(1000);
    assert.equal(await page.textContent('#play'),'Resume');
    assert.equal(await page.textContent('#read'),'2');
    await page.press('#play','Enter');
    await slow.press('Space');
    await page.clock.runFor(1000);
    assert.equal(await page.textContent('#read'),'2');
    await page.press('#play','Enter');
    await page.clock.runFor(5000);
    assert.equal(await page.textContent('#stage'),'Blocked');
    assert.equal(await page.textContent('#sent'),'0');
    assert.equal(await page.inputValue('#code'),replayCode);
    if(width===320 && process.env.LAB_PYTHON)await checkSnippets(page, process.env.LAB_PYTHON);
    assert.deepEqual(issues,[]);
    console.log(width,'OK');
    await page.close();
  }
} finally {await browser.close()}
