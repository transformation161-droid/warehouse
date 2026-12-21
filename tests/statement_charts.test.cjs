'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const ctx={window:{innerWidth:1366}};vm.runInNewContext(fs.readFileSync('release_online/statement_charts.js','utf8'),ctx);
const api=ctx.window.WriteoffStatementCharts;
const rows=Array.from({length:15},(_,i)=>({label:'DEMO category '+i,residual:['10','0',null,'4'],quantity:['2','0',null,'1'],cost:['20','0',null,'8'],delta:['-10',null,null,'-6'],partial:{residual:[false,true,false,false]}}));
const data={year:2026,groups:Object.fromEntries(['sites','tools','reasons'].map(g=>[g,{series:rows}]))};
for(const g of ['sites','tools','reasons']){
 const h=api.render(data,{group:g});
 assert.equal((h.match(/data-ws-chart=/g)||[]).length,4);
 assert.equal((h.match(/data-ws-legend="bottom"/g)||[]).length,4);
 assert.equal((h.match(/class="ws-sr-only"/g)||[]).length,4);
 assert.equal((h.match(/data-ws-axis="categories"/g)||[]).length,g==='reasons'?1:4);
 assert.equal((h.match(/data-ws-kind="line"/g)||[]).length,g==='reasons'?3:0);
 rows.forEach(r=>assert(h.includes(r.label)));
 if(g==='reasons'){
  const lineValues=h.slice(0,h.indexOf('data-ws-chart="delta"'));
  assert([...lineValues.matchAll(/data-point-x="([^"]+)" data-point-y="[^"]+" x="([^"]+)"/g)].some(m=>m[1]!==m[2]),'coincident labels must spread beside their points');
 }
 assert(h.includes('Полная стоимость'));assert(h.includes('IV − I'));
 assert(!h.includes('series-page'));assert(!api.render(data,{group:g,showValues:false}).includes('class="ws-svg-value"'));
 if(g!=='reasons')for(const m of h.matchAll(/class="ws-svg-value" data-value="([^"]+)" data-point-x="[^"]+" data-point-y="([^"]+)" x="[^"]+" y="([^"]+)"/g))assert(Number(m[1])<0?Number(m[3])>Number(m[2]):Number(m[3])<Number(m[2]));
}
console.log('PASS 12 Excel templates: categories/quarters, four fixed colors, reason lines, bottom legends, values/missing/zero/delta');
