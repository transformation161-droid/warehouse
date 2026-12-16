'use strict';
(function compactCharts(){
 const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const palette=['#1565a7','#b64c16','#007d66','#922c80','#6d6411','#cf3150','#4646aa','#087c94','#704021','#4d7032','#8240b4','#a65200'],colors={sites:new Map(),tools:new Map(),reasons:new Map()};
 const labels={residual:'Остаточная стоимость, ₽',quantity:'Количество списанных единиц, ед.',cost:'Первоначальная стоимость, ₽',delta:'Изменение остаточной стоимости, ₽'};
 const fmt=(v,k,compact=false)=>v==null?'—':(k==='delta'&&Number(v)>0?'+':'')+new Intl.NumberFormat('ru-RU',{maximumFractionDigits:compact?2:k==='quantity'?6:4,...(compact?{notation:'compact',compactDisplay:'short'}:{})}).format(v);
 function color(group,label){const map=colors[group];if(!map.has(label))map.set(label,palette[map.size%palette.length]);return map.get(label)}
 function marker(x,y,index,c){if(index===1)return `<rect x="${x-4}" y="${y-4}" width="8" height="8" fill="${c}"/>`;if(index===2)return `<path d="M${x},${y-5}l5,9h-10z" fill="${c}"/>`;return `<circle cx="${x}" cy="${y}" r="4" fill="${c}"/>`}
 function chart(series,key,xlabels,group,show,year){
  const width=typeof window.innerWidth==='number'&&window.innerWidth<760?340:520,height=300,left=62,right=12,top=75,bottom=43,ph=height-top-bottom,part=(width-left-right)/4;
  const nums=series.flatMap(s=>s[key]).filter(v=>v!=null).map(Number),lo=Math.min(0,...nums),max=Math.max(0,...nums),hi=max===lo?lo+1:max,span=hi-lo;
  const y=v=>top+(hi-Number(v))/span*ph,zero=y(0);
  let svg=`<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="${esc(labels[key])}">`;
  for(let i=0;i<5;i++){const v=lo+span*i/4;svg+=`<line x1="${left}" x2="${width-right}" y1="${y(v)}" y2="${y(v)}" stroke="#e4ebf2"/><text x="${left-7}" y="${y(v)+4}" text-anchor="end" font-size="11">${esc(fmt(v,key,true))}</text>`}
  svg+=`<line x1="${left}" x2="${width-right}" y1="${zero}" y2="${zero}" stroke="#697c8e"/>`;
  xlabels.forEach((l,i)=>{svg+=`<text data-ws-period="${i}" x="${left+part*(i+.5)}" y="${height-15}" font-size="12" text-anchor="middle">${esc(l)}</text>`});
  series.forEach((s,index)=>{
   const c=color(group,s.label),points=[];
   s[key].forEach((v,q)=>{
    const center=left+part*(q+.5),x=group==='reasons'&&key!=='delta'?center:center+(index-(series.length-1)/2)*24;
    if(show)svg+=`<text class="ws-svg-value" x="${center}" y="${17+index*16}" font-size="12" text-anchor="middle" style="fill:${c}">${esc(fmt(v,key,true)+(v!=null&&s.partial?.[key]?.[q]?' *':''))}</text>`;
    if(v==null){points.push(null);return}const yy=y(v);points.push([x,yy]);
    if(group==='reasons'&&key!=='delta')svg+=marker(x,yy,index,c);
    else svg+=`<rect x="${x-9}" y="${Math.min(yy,zero)}" width="18" height="${Math.max(1,Math.abs(yy-zero))}" fill="${c}" rx="2"><title>${esc(s.label+' · '+xlabels[q]+' · '+fmt(v,key))}</title></rect>`;
   });
   if(group==='reasons'&&key!=='delta')for(let q=1;q<4;q++)if(points[q-1]&&points[q])svg+=`<line x1="${points[q-1][0]}" y1="${points[q-1][1]}" x2="${points[q][0]}" y2="${points[q][1]}" stroke="${c}" stroke-width="2"${index?` stroke-dasharray="${index===1?'7 4':'2 4'}"`:''}/>`;
  });
  svg+='</svg>';
  const accessible=`<div class="ws-sr-only"><table role="table"><caption>${esc(labels[key])} · ${year}</caption><thead><tr><th>Серия</th>${xlabels.map(l=>`<th>${esc(l)}</th>`).join('')}</tr></thead><tbody>${series.map(s=>`<tr><th>${esc(s.label)}</th>${s[key].map((v,q)=>`<td>${esc(fmt(v,key)+(v!=null&&s.partial?.[key]?.[q]?' · неполные данные':''))}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  return `<section class="card ws-chart" data-ws-chart="${key}"><h3>${esc(labels[key])}</h3>${svg}${accessible}</section>`;
 }
 function layout(data,group){
 const all=data.groups[group]?.series||[],buckets=new Map();
 all.forEach((s,index)=>{const c=color(group,s.label);if(!buckets.has(c))buckets.set(c,{color:c,rows:[],index:0});buckets.get(c).rows.push({series:s,position:index})});
 const rgb=c=>[1,3,5].map(i=>parseInt(c.slice(i,i+2),16));
 const distinct=(a,b)=>Math.hypot(...rgb(a).map((v,i)=>v-rgb(b)[i]))>=100;
 const result=[];
 while(true){
  const available=[...buckets.values()].filter(b=>b.index<b.rows.length).sort((a,b)=>a.rows[a.index].position-b.rows[b.index].position);
  if(!available.length)break;const page=[],used=[];
  for(const bucket of available)if(page.length<3&&used.every(c=>distinct(c,bucket.color))){page.push(bucket.rows[bucket.index++].series);used.push(bucket.color)}
  result.push(page);
 }
 return result;
}
 function render(data,{group='sites',showValues=true,page=0}={}){
  const all=data.groups[group]?.series||[];all.forEach(s=>color(group,s.label));
  const series=layout(data,group)[page]||[],quarters=['I','II','III','IV'];
  return `<h3 class="ws-graph-year">Отчётный год ${data.year}</h3><div class="ws-legend">${series.map((s,i)=>`<span><i style="background:${color(group,s.label)}"></i>${['●','■','▲'][i]} ${esc(s.label)}</span>`).join('')}</div><div class="ws-chart-grid">${['residual','quantity','cost','delta'].map(k=>chart(series,k,k==='delta'?['II − I','III − II','IV − III','IV − I']:quarters,group,showValues,data.year)).join('')}</div>`;
 }
 window.WriteoffStatementCharts={render,layout};
})();
