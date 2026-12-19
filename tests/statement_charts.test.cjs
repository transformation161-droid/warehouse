'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const context={window:{innerWidth:1366}};vm.runInNewContext(fs.readFileSync('release_online/statement_charts.js','utf8'),context);
const api=context.window.WriteoffStatementCharts;
const rows=Array.from({length:37},(_,i)=>({label:'ДЕМО · Категория '+i,residual:['0',null,'1000000.01','1000000.02'],quantity:['0',null,'2','3'],cost:['0',null,'1200000.01','1200000.02'],delta:[null,null,'-0.01','1000000.02']}));
const data={year:2031,groups:Object.fromEntries(['sites','tools','reasons'].map(k=>[k,{series:rows}]))};
for(const group of ['sites','tools','reasons']){
 const html=api.render(data,{group});
 assert.equal((html.match(/data-ws-chart=/g)||[]).length,4);
 assert.equal((html.match(/data-ws-period=/g)||[]).length,16);
 assert.equal((html.match(/<i style="background:/g)||[]).length,37);
 assert.equal((html.match(/class="ws-svg-value"/g)||[]).length,37*11);
 if(group!=='reasons')for(const m of html.matchAll(/class="ws-svg-value" data-value="([^"]+)" data-point-y="([^"]+)" x="[^"]+" y="([^"]+)"/g)){assert(Number(m[1])<0?Number(m[3])>Number(m[2]):Number(m[3])<Number(m[2]));}
 assert(!html.includes('ws-values'));assert(!html.includes('series-page'));
 const subset={...data,groups:{[group]:{series:[rows[12],rows[24]]}}};
 const filtered=api.render(subset,{group});
 const colors=h=>[...h.matchAll(/<i style="background:([^"]+)">/g)].map(m=>m[1]);
 assert.equal(colors(filtered)[0],colors(html)[12]);assert.equal(colors(filtered)[1],colors(html)[24]);
 const hidden=api.render(data,{group,showValues:false});
 assert(!hidden.includes('class="ws-svg-value"'));assert.equal((hidden.match(/class="ws-sr-only"/g)||[]).length,4);
 context.window.innerWidth=390;assert(api.render(data,{group}).includes('viewBox="0 0 340 '));context.window.innerWidth=1366;
}
console.log('PASS: all 37 series simultaneously in every group, four periods, stable colors, labels and accessible data');
