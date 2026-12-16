'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const context={window:{}};vm.runInNewContext(fs.readFileSync('release_online/statement_charts.js','utf8'),context);
const api=context.window.WriteoffStatementCharts;
const rows=Array.from({length:37},(_,i)=>({label:'ДЕМО · Категория '+i,
 residual:['0',null,'1000000.01','1000000.02'],quantity:['0',null,'2','3'],
 cost:['0',null,'1200000.01','1200000.02'],delta:[null,null,'0.01','1000000.02']}));
const data={year:2031,groups:{tools:{series:rows}}};
function legend(html){return [...html.matchAll(/<i style="background:(#[a-f0-9]+)"><\/i>[^<]*?([^<]*)<\/span>/g)].map(m=>m[1])}
function colors(html){return [...html.matchAll(/<i style="background:(#[a-f0-9]+)">/g)].map(m=>m[1])}
function rgb(c){return [1,3,5].map(i=>parseInt(c.slice(i,i+2),16))}
const groups=api.layout(data,'tools'),covered=groups.flat().map(s=>s.label);
assert.equal(covered.length,37);assert.equal(new Set(covered).size,37);
groups.forEach((group,page)=>{
 assert(group.length>=1&&group.length<=3);
 const html=api.render(data,{group:'tools',page,showValues:true});
 assert.equal((html.match(/data-ws-chart=/g)||[]).length,4);
 assert.equal((html.match(/data-ws-period=/g)||[]).length,16);
 const palette=colors(html);
 for(let i=0;i<palette.length;i++)for(let j=i+1;j<palette.length;j++)
  assert(Math.hypot(...rgb(palette[i]).map((v,k)=>v-rgb(palette[j])[k]))>=100);
 assert(!html.includes('ws-values'));assert(html.includes('ws-sr-only'));
});
const subset={...data,groups:{tools:{series:[rows[0],rows[12],rows[24],rows[36]]}}};
const filtered=api.layout(subset,'tools');assert.equal(filtered.flat().length,4);
assert(filtered.length>=2); // Equal palette assignments never share a visible page.
for(const group of filtered){
 const original=groups.findIndex(p=>p.some(s=>s.label===group[0].label));
 const firstColor=colors(api.render(subset,{group:'tools',page:filtered.indexOf(group)}))[0];
 const originalHtml=api.render(data,{group:'tools',page:original});
 assert(originalHtml.includes('background:'+firstColor));
}
const hidden=api.render(data,{group:'tools',page:0,showValues:false});
assert(!hidden.includes('class="ws-svg-value"'));assert.equal((hidden.match(/class="ws-sr-only"/g)||[]).length,4);
console.log('PASS: all categories once; stable contrasting visible series; four periods; labels and screen-reader data');

context.window.innerWidth=390;assert(api.render(data,{group:'tools'}).includes('viewBox="0 0 340 300"'));
