/* Shared four-chart view of exact server aggregations. */
'use strict';
(function statementCharts(){
 const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const color=s=>{let h=[...s].reduce((n,c)=>(n*31+c.codePointAt(0))>>>0,0);h=Math.imul(h^(h>>>16),0x45d9f3b);h=Math.imul(h^(h>>>16),0x45d9f3b);h=(h^(h>>>16))>>>0;return 'hsl('+(h%36000)/100+' 62% '+(35+(h>>>16)%10)+'%)'};
 const labels={residual:'Остаточная стоимость, ₽',quantity:'Количество списанных единиц, ед.',cost:'Первоначальная стоимость, ₽',delta:'Изменение остаточной стоимости, ₽'};
 const fmt=(v,k)=>v==null?'—':(k==='delta'&&Number(v)>0?'+':'')+new Intl.NumberFormat('ru-RU',{maximumFractionDigits:k==='quantity'?6:4}).format(v);
 function chart(series,metric,xlabels,lines,show){
  const values=series.flatMap(s=>s[metric]).filter(v=>v!=null).map(Number);
  const low=Math.min(0,...values),rawHigh=Math.max(0,...values),high=rawHigh===low?low+1:rawHigh,span=high-low;
  const maxLabel=Math.max(8,...values.map(v=>fmt(v,metric).length));
  const step=Math.max(70,maxLabel*7+12),width=Math.max(600,4*(series.length*step+35)),height=Math.max(300,lines?series.length*16+110:300);
  const left=Math.max(65,maxLabel*6+14),right=20,top=32,bottom=52,plotH=height-top-bottom;
  const y=v=>top+(high-Number(v))/span*plotH,zero=y(0),part=(width-left-right)/4;
  const annotations=[[],[],[],[]];
  let svg=`<svg role="img" aria-label="${esc(labels[metric])}" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}"><line x1="${left}" x2="${width-right}" y1="${zero}" y2="${zero}" stroke="#63778a"/>`;
  for(let n=0;n<5;n++){const v=low+span*n/4,yy=y(v);svg+=`<line x1="${left}" x2="${width-right}" y1="${yy}" y2="${yy}" stroke="#e1e8ef"/><text x="4" y="${yy-3}" font-size="10" fill="#65798c">${esc(fmt(v,metric))}</text>`}
  for(let q=0;q<4;q++)svg+=`<text x="${left+part*(q+.5)}" y="${height-12}" text-anchor="middle" font-size="12">${esc(xlabels[q])}</text>`;
  series.forEach((s,index)=>{
   const c=color(s.label),points=[];
   for(let q=0;q<4;q++){
    const v=s[metric][q];if(v==null){points.push(null);continue}
    const x=lines?left+part*(q+.5):left+part*q+35+index*step+step/2;
    const yy=y(v),label=fmt(v,metric)+(s.partial?.[metric]?.[q]?' *':'');points.push([x,yy]);
    if(lines){if(show)annotations[q].push({x,y:yy,text:label,color:c});svg+=`<circle cx="${x}" cy="${yy}" r="4" fill="${c}"><title>${esc(s.label+' · '+xlabels[q]+' · '+fmt(v,metric))}</title></circle>`;}
    else{
     svg+=`<rect x="${x-16}" y="${Math.min(yy,zero)}" width="32" height="${Math.max(1,Math.abs(zero-yy))}" fill="${c}" rx="2"><title>${esc(s.label+' · '+xlabels[q]+' · '+fmt(v,metric))}</title></rect>`;
     if(show)svg+=`<text x="${x}" y="${Number(v)<0?yy+15:yy-8}" text-anchor="middle" font-size="11">${esc(label)}</text>`;
    }
   }
   if(lines)for(let q=1;q<4;q++)if(points[q-1]&&points[q])svg+=`<line x1="${points[q-1][0]}" y1="${points[q-1][1]}" x2="${points[q][0]}" y2="${points[q][1]}" stroke="${c}" stroke-width="2"/>`;
  });
  if(lines&&show)for(const labels of annotations){
   labels.sort((a,b)=>a.y-b.y);let last=top-16;
   for(const a of labels){a.ly=Math.max(a.y,last+15);last=a.ly;}
   if(last>height-bottom-5){let next=height-bottom+10;for(let i=labels.length-1;i>=0;i--){labels[i].ly=Math.min(labels[i].ly,next-15);next=labels[i].ly;}}
   for(const a of labels)svg+=`<line x1="${a.x+4}" y1="${a.y}" x2="${a.x+8}" y2="${a.ly}" stroke="${a.color}" opacity=".5"/><text x="${a.x+10}" y="${a.ly+4}" font-size="11" fill="${a.color}">${esc(a.text)}</text>`;
  }
  svg+='</svg>';
  const numbers=show?`<div class="table-wrap ws-values"><table class="table"><caption>Значения по кварталам · ${esc(labels[metric])}</caption><thead><tr><th>Серия</th>${xlabels.map(l=>`<th>${esc(l)}</th>`).join('')}</tr></thead><tbody>${series.map(s=>`<tr><th><span style="color:${color(s.label)}">●</span> ${esc(s.label)}</th>${s[metric].map((v,i)=>`<td>${esc(fmt(v,metric)+(v!=null&&s.partial?.[metric]?.[i]?' *':''))}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`:'';
  return `<section class="card ws-chart" data-ws-chart="${metric}"><h3 class="card-title">${esc(labels[metric])}</h3>${!values.length?'<p class="muted">Нет данных для расчёта. Нужны оба периода для сравнения.</p>':`<div class="ws-svg-scroll">${svg}</div>`}${numbers}</section>`;
 }
 function render(data,{group='sites',showValues=true}={}){
  const series=data.groups[group]?.series||[],quarters=data.quarters.map(p=>p.slice(-2)+' · '+p.slice(0,4));
  return `<p class="small muted">Суммы по отчётным кварталам ${data.year} года. «—» — нет данных; 0 — подтверждённый ноль. «*» — известная сумма при неполном заполнении; разница также может быть неполной. Изменение: II − I, III − II, IV − III; итог года IV − I. Все категории доступны горизонтальной прокруткой.</p><div class="ws-legend">${series.map(s=>`<span><i style="background:${color(s.label)}"></i>${esc(s.label)}</span>`).join('')}</div><div class="ws-chart-grid">${['residual','quantity','cost','delta'].map(k=>chart(series,k,k==='delta'?data.deltaLabels:quarters,group==='reasons'&&k!=='delta',showValues)).join('')}</div>`;
 }
 window.WriteoffStatementCharts={render};
})();
