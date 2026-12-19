'use strict';
(function compactCharts(){
 const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const palette=['#1565a7','#b64c16','#007d66','#922c80','#6d6411','#cf3150','#4646aa','#087c94','#704021','#4d7032','#8240b4','#a65200'],colors={sites:new Map(),tools:new Map(),reasons:new Map()};
 const labels={residual:'Остаточная стоимость, ₽',quantity:'Количество списанных единиц, ед.',cost:'Первоначальная стоимость, ₽',delta:'Изменение остаточной стоимости, ₽'};
 const fmt=(v,k,compact=false)=>v==null?'—':(k==='delta'&&Number(v)>0?'+':'')+new Intl.NumberFormat('ru-RU',{maximumFractionDigits:compact?2:k==='quantity'?6:4,...(compact?{notation:'compact',compactDisplay:'short'}:{})}).format(v);
 function color(group,label){const map=colors[group];if(!map.has(label))map.set(label,map.size<palette.length?palette[map.size]:`hsl(${(map.size*137.508)%360} 65% 35%)`);return map.get(label)}
 function marker(x,y,index,c){if(index%4===1)return `<rect x="${x-4}" y="${y-4}" width="8" height="8" fill="${c}"/>`;if(index%4===2)return `<path d="M${x},${y-5}l5,9h-10z" fill="${c}"/>`;if(index%4===3)return `<path d="M${x},${y-5}l5,5l-5,5l-5,-5z" fill="${c}"/>`;return `<circle cx="${x}" cy="${y}" r="4" fill="${c}"/>`}
 function chart(series,key,xlabels,group,show,year){
  const mobile=typeof window.innerWidth==='number'&&window.innerWidth<760,width=mobile?340:series.length>6?1040:520,top=show?(group==='reasons'&&key!=='delta'?25+series.length*16:100):25,height=top+(mobile?280:380)+130,left=74,right=16,bottom=130,ph=height-top-bottom,part=(width-left-right)/4,bar=Math.min(18,part/(series.length+1));
  const nums=series.flatMap(s=>s[key]).filter(v=>v!=null).map(Number),lo=Math.min(0,...nums),max=Math.max(0,...nums),hi=max===lo?lo+1:max,span=hi-lo;
  const y=v=>top+(hi-Number(v))/span*ph,zero=y(0);
  if(!(group==='reasons'&&key!=='delta')&&bar<12)return denseBars(series,key,xlabels,group,show,year,width);
  const occupied=[];let annotations='';
  let svg=`<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="${esc(labels[key])}">`;
  for(let i=0;i<5;i++){const v=lo+span*i/4;svg+=`<line x1="${left}" x2="${width-right}" y1="${y(v)}" y2="${y(v)}" stroke="#e4ebf2"/><text x="${left-7}" y="${y(v)+4}" text-anchor="end" font-size="11">${esc(fmt(v,key,true))}</text>`}
  svg+=`<line x1="${left}" x2="${width-right}" y1="${zero}" y2="${zero}" stroke="#697c8e"/>`;
  xlabels.forEach((l,i)=>{svg+=`<text data-ws-period="${i}" x="${left+part*(i+.5)}" y="${height-15}" font-size="12" text-anchor="middle">${esc(l)}</text>`});
  series.forEach((s,index)=>{
   const c=color(group,s.label),points=[];
   s[key].forEach((v,q)=>{
    const center=left+part*(q+.5),x=group==='reasons'&&key!=='delta'?center:center+(index-(series.length-1)/2)*bar;
    if(v==null){points.push(null);return}const yy=y(v);points.push([x,yy]);
    if(show){const line=group==='reasons'&&key!=='delta';let ly=yy+(Number(v)<0?16:-9),lx=x;
     if(line){while(occupied.some(p=>Math.abs(p.x-lx)<54&&Math.abs(p.y-ly)<14))ly-=15;ly=Math.max(12,ly);occupied.push({x:lx,y:ly});annotations+=`<line x1="${x}" y1="${yy}" x2="${lx}" y2="${ly+3}" stroke="${c}" stroke-width=".7"/>`;}
     annotations+=`<text class="ws-svg-value" data-value="${v}" data-point-y="${yy}" x="${lx}" y="${ly}" font-size="${line?10:11}" text-anchor="${line?'middle':'start'}"${line?'':` transform="rotate(${Number(v)<0?65:-65} ${lx} ${ly})"`} style="fill:${c}">${esc(fmt(v,key,true)+(s.partial?.[key]?.[q]?' *':''))}</text>`;
    }
    if(group==='reasons'&&key!=='delta')svg+=marker(x,yy,index,c);
    else svg+=`<rect x="${x-bar*.43}" y="${Math.min(yy,zero)}" width="${bar*.86}" height="${Math.max(1,Math.abs(yy-zero))}" fill="${c}" rx="2"><title>${esc(s.label+' · '+xlabels[q]+' · '+fmt(v,key))}</title></rect>`;
   });
   if(group==='reasons'&&key!=='delta')for(let q=1;q<4;q++)if(points[q-1]&&points[q])svg+=`<line x1="${points[q-1][0]}" y1="${points[q-1][1]}" x2="${points[q][0]}" y2="${points[q][1]}" stroke="${c}" stroke-width="2"${index?` stroke-dasharray="${index===1?'7 4':'2 4'}"`:''}/>`;
  });
  svg+=annotations+'</svg>';
  const accessible=`<div class="ws-sr-only"><table role="table"><caption>${esc(labels[key])} · ${year}</caption><thead><tr><th>Серия</th>${xlabels.map(l=>`<th>${esc(l)}</th>`).join('')}</tr></thead><tbody>${series.map(s=>`<tr><th>${esc(s.label)}</th>${s[key].map((v,q)=>`<td>${esc(fmt(v,key)+(v!=null&&s.partial?.[key]?.[q]?' · неполные данные':''))}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  return `<section class="card ws-chart" data-ws-chart="${key}"><h3>${esc(labels[key])}</h3>${svg}${accessible}</section>`;
 }

 function denseBars(series,key,periods,group,show,year,width){
  const left=74,right=58,row=34,gap=38,block=series.length*row+gap,height=block*4+50,plot=width-left-right;
  const nums=series.flatMap(s=>s[key]).filter(v=>v!=null).map(Number),lo=Math.min(0,...nums),hi=Math.max(0,...nums),span=hi-lo||1,x=v=>left+(Number(v)-lo)/span*plot;
  let svg='<svg viewBox="0 0 '+width+' '+height+'" role="img" aria-label="'+esc(labels[key])+'">';
  periods.forEach((period,q)=>{
   const start=q*block+40;svg+='<text data-ws-period="'+q+'" x="10" y="'+start+'" font-size="13">'+esc(period)+'</text>';
   for(let t=0;t<5;t++){const v=lo+span*t/4,xx=x(v);svg+='<line x1="'+xx+'" x2="'+xx+'" y1="'+(start+2)+'" y2="'+(start+series.length*row+8)+'" stroke="#e4ebf2"/><text x="'+xx+'" y="'+(start-20)+'" text-anchor="middle" font-size="9">'+esc(fmt(v,key,true))+'</text>';}
   series.forEach((s,i)=>{const v=s[key][q],yy=start+i*row+20,c=color(group,s.label);
    svg+='<line x1="'+x(0)+'" x2="'+x(0)+'" y1="'+(yy-16)+'" y2="'+(yy+10)+'" stroke="#697c8e"/>';
    if(v==null){svg+='<text x="'+x(0)+'" y="'+yy+'" font-size="11" fill="'+c+'">—</text>';return}
    const end=x(v);svg+='<rect x="'+Math.min(end,x(0))+'" y="'+yy+'" width="'+Math.max(1,Math.abs(end-x(0)))+'" height="8" fill="'+c+'"><title>'+esc(s.label+' · '+period+' · '+fmt(v,key))+'</title></rect>';
    if(show)svg+='<text class="ws-svg-value" data-value="'+v+'" data-point-y="'+yy+'" x="'+end+'" y="'+(Number(v)<0?yy+23:yy-4)+'" text-anchor="'+(Number(v)<0?'start':'end')+'" font-size="11" fill="'+c+'">'+esc(fmt(v,key,true)+(s.partial?.[key]?.[q]?' *':''))+'</text>';
   });
  });svg+='</svg>';
  return '<section class="card ws-chart" data-ws-chart="'+key+'"><h3>'+esc(labels[key])+'</h3>'+svg+'<div class="ws-sr-only"><table><caption>'+esc(labels[key])+'</caption><tbody>'+series.map(s=>'<tr><th>'+esc(s.label)+'</th>'+s[key].map(v=>'<td>'+esc(fmt(v,key))+'</td>').join('')+'</tr>').join('')+'</tbody></table></div></section>';
 }
 function render(data,{group='sites',showValues=true,page=0}={}){
  const all=data.groups[group]?.series||[];all.forEach(s=>color(group,s.label));
  const series=all,quarters=['I','II','III','IV'];
  return `<h3 class="ws-graph-year">Отчётный год ${data.year}</h3><div class="ws-legend">${series.map((s,i)=>`<span><i style="background:${color(group,s.label)}"></i>${['●','■','▲','◆'][i%4]} ${esc(s.label)}</span>`).join('')}</div><div class="ws-chart-grid${series.length>6?' ws-chart-wide':''}">${['residual','quantity','cost','delta'].map(k=>chart(series,k,k==='delta'?['II − I','III − II','IV − III','IV − I']:quarters,group,showValues,data.year)).join('')}</div>`;
 }
 window.WriteoffStatementCharts={render};
})();
