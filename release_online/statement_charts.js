'use strict';
(function excelCharts(){
 const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const quarterColors=['#4472c4','#ed7d31','#a5a5a5','#ffc000'],causeColors=new Map(),palette=['#1565a7','#c64f16','#087c67','#962880','#777014','#cb3152','#5152b2','#107f9c','#844622','#588535','#8748b5','#ae6200'];
 const titles = {
  "sites": [
    "Динамика остаточной стоимости по объектам",
    "Динамика количества списаний по объектам",
    "Динамика полной стоимости по объектам",
    "Изменение остаточной стоимости по объектам"
  ],
  "tools": [
    "Динамика остаточной стоимости по типам",
    "Динамика количества списаний по типам",
    "Динамика полной стоимости по типам",
    "Изменение остаточной стоимости по типам"
  ],
  "reasons": [
    "Динамика остаточной стоимости по причинам",
    "Динамика количества списаний по причинам",
    "Динамика полной стоимости по причинам",
    "Изменение остаточной стоимости по причинам"
  ]
};
 const periods=['I квартал','II квартал','III квартал','IV квартал'],deltas=['II − I','III − II','IV − III','IV − I'];
 const fmt=(v,key,short=false)=>v==null?'—':(key==='delta'&&Number(v)>0?'+':'')+new Intl.NumberFormat('ru-RU',{maximumFractionDigits:short&&Math.abs(Number(v))>=1000?2:key==='quantity'?6:4,...(short?{notation:'compact',compactDisplay:'short'}:{})}).format(v);
 const color=label=>{if(!causeColors.has(label))causeColors.set(label,causeColors.size<palette.length?palette[causeColors.size]:'hsl('+causeColors.size*137.508%360+' 65% 35%)');return causeColors.get(label)};
 const markerId=label=>{color(label);return Array.from(causeColors.keys()).indexOf(label)%4};
 const wrap=s=>{const result=[];let line='';for(const word of String(s).split(/\s+/)){for(const chunk of word.match(/.{1,9}/gu)||['']){if(line&&line.length+chunk.length+1>9){result.push(line);line=''}line+=(line?' ':'')+chunk;}}if(line)result.push(line);return result.length?result:[''];};
 function marker(x,y,i,c){if(i%4===1)return '<rect x="'+(x-4)+'" y="'+(y-4)+'" width="8" height="8" fill="'+c+'"/>';if(i%4===2)return '<path d="M'+x+','+(y-5)+'l5,9h-10z" fill="'+c+'"/>';if(i%4===3)return '<path d="M'+x+','+(y-5)+'l5,5l-5,5l-5,-5z" fill="'+c+'"/>';return '<circle cx="'+x+'" cy="'+y+'" r="4" fill="'+c+'"/>'}
 function chart(rows,key,group,show,title){
  const line=group==='reasons'&&key!=='delta',cats=line?periods:rows.map(r=>r.label),n=Math.max(1,cats.length),width=line?(rows.length>8?1040:520):Math.max(520,n*56+110);
  const wrapped=line?cats.map(s=>[s]):cats.map(wrap),top=show?(line?40+rows.length*16:100):30,bottom=line?65:140+Math.max(1,...wrapped.map(x=>x.length))*13,height=top+330+bottom,left=78,right=30,part=(width-left-right)/n;
  const values=rows.flatMap(r=>r[key]).filter(v=>v!=null).map(Number),lo=Math.min(0,...values),max=Math.max(0,...values),hi=max===lo?lo+1:max,span=hi-lo;
  const y=v=>top+(hi-Number(v))/span*330,zero=y(0),end=top+330;
  let svg='<svg viewBox="0 0 '+width+' '+height+'" style="width:'+width+'px;min-width:100%;max-width:none" role="img" aria-label="'+esc(title)+'">';
  for(let i=0;i<5;i++){const v=lo+span*i/4,yy=y(v);svg+='<line x1="'+left+'" x2="'+(width-right)+'" y1="'+yy+'" y2="'+yy+'" stroke="#e3eaf2"/><text x="'+(left-8)+'" y="'+(yy+4)+'" text-anchor="end" font-size="11">'+esc(fmt(v,key,true))+'</text>'}
  svg+='<line x1="'+left+'" x2="'+(width-right)+'" y1="'+zero+'" y2="'+zero+'" stroke="#667e91"/>';
  wrapped.forEach((parts,i)=>{svg+='<text data-ws-category="'+i+'" x="'+(left+part*(i+.5))+'" y="'+(end+(line?28:110))+'" text-anchor="middle" font-size="11">'+parts.map((p,j)=>'<tspan x="'+(left+part*(i+.5))+'" dy="'+(j?13:0)+'">'+esc(p)+'</tspan>').join('')+'</text>'});
  const occupied=[],annotations=[];
  function label(v,x,yy,c,partial){
   if(!show||v==null)return;
   const text=fmt(v,key,true)+(partial?' *':'');
   let lx=x,ly=yy+(Number(v)<0&&!line?18:-10);
   if(line){
    const textWidth=Math.max(18,text.length*6.2),shift=textWidth+8;
    const candidates=[];
    // Keep colliding values beside their own point, alternating sides and levels.
    for(let ring=0;ring<=rows.length+2;ring++){
     for(const offset of [0,-shift,shift]){
      candidates.push([x+offset,yy-10-ring*16],[x+offset,yy+18+ring*16]);
     }
    }
    const fit=candidates.find(([cx,cy])=>cx-textWidth/2>=left+4&&cx+textWidth/2<=width-right-4&&cy>=14&&cy<=end+14&&!occupied.some(p=>Math.abs(p.x-cx)<(p.width+textWidth)/2+5&&Math.abs(p.y-cy)<15));
    if(fit){[lx,ly]=fit}
    else{ly=Math.max(14,yy-10-occupied.filter(p=>Math.abs(p.x-x)<textWidth).length*16)}
    occupied.push({x:lx,y:ly,width:textWidth});
    annotations.push('<line x1="'+x+'" y1="'+yy+'" x2="'+lx+'" y2="'+(ly+(ly<yy?3:-8))+'" stroke="'+c+'" stroke-width=".7"/>');
   }
   annotations.push('<text class="ws-svg-value" data-value="'+v+'" data-point-x="'+x+'" data-point-y="'+yy+'" x="'+lx+'" y="'+ly+'" font-size="'+(line?11:10)+'" text-anchor="'+(line?'middle':'start')+'" '+(line?'':'transform="rotate('+(Number(v)<0?65:-65)+' '+lx+' '+ly+')" ')+'fill="'+c+'">'+esc(text)+'</text>');
  }
  if(line){
   rows.forEach((r,i)=>{const c=color(r.label),points=r[key].map((v,q)=>v==null?null:[left+part*(q+.5),y(v)]);
    for(let q=1;q<4;q++)if(points[q-1]&&points[q])svg+='<line x1="'+points[q-1][0]+'" y1="'+points[q-1][1]+'" x2="'+points[q][0]+'" y2="'+points[q][1]+'" stroke="'+c+'" stroke-width="2" '+(i%3?'stroke-dasharray="'+(i%3===1?'7 4':'2 4')+'"':'')+'/>';
    points.forEach((p,q)=>{if(p){svg+=marker(p[0],p[1],markerId(r.label),c);label(r[key][q],p[0],p[1],c,r.partial?.[key]?.[q])}})
   });
  }else{
   rows.forEach((r,i)=>{const bar=Math.min(16,part/5);r[key].forEach((v,q)=>{
    const x=left+part*(i+.5)+(q-1.5)*bar,c=quarterColors[q];
    if(v==null){svg+='<text data-ws-missing="true" x="'+x+'" y="'+(zero-5)+'" text-anchor="middle" font-size="11" fill="'+c+'">—</text>';return}
    const yy=y(v);svg+='<rect data-ws-bar="'+q+'" x="'+(x-bar*.42)+'" y="'+Math.min(yy,zero)+'" width="'+bar*.84+'" height="'+Math.max(1,Math.abs(yy-zero))+'" fill="'+c+'"><title>'+esc(r.label+' · '+(key==='delta'?deltas[q]:periods[q])+' · '+fmt(v,key))+'</title></rect>';
    label(v,x,yy,c,r.partial?.[key]?.[q]);
   })});
  }
  svg+=annotations.join('')+'</svg>';
  const legend=line?rows.map((r,i)=>({label:r.label,color:color(r.label),marker:['●','■','▲','◆'][markerId(r.label)]})):(key==='delta'?deltas:periods).map((label,i)=>({label,color:quarterColors[i],marker:''}));
  const accessible='<div class="ws-sr-only"><table><caption>'+esc(title)+'</caption><thead><tr><th>Категория</th>'+(key==='delta'?deltas:periods).map(v=>'<th>'+esc(v)+'</th>').join('')+'</tr></thead><tbody>'+rows.map(r=>'<tr><th>'+esc(r.label)+'</th>'+r[key].map((v,q)=>'<td>'+esc(fmt(v,key)+(r.partial?.[key]?.[q]?' · неполные данные':''))+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';
  return '<section class="card ws-chart" data-ws-chart="'+key+'" data-ws-kind="'+(line?'line':'bar')+'" data-ws-axis="'+(line?'quarters':'categories')+'"><h3>'+esc(title)+'</h3><div class="ws-excel-scroll" style="overflow:auto;max-width:100%;min-width:0">'+svg+'</div><div class="ws-legend" data-ws-legend="bottom">'+legend.map(l=>'<span><i style="background:'+l.color+'"></i>'+l.marker+' '+esc(l.label)+'</span>').join('')+'</div>'+accessible+'</section>';
 }
 function render(data,{group='sites',showValues=true}={}){
  const rows=data.groups[group]?.series||[];if(group==='reasons')rows.forEach(r=>color(r.label));
  return '<h3>Год инвентаризации '+data.year+'</h3><div class="ws-chart-grid'+(rows.length>5?' ws-chart-wide':'')+'">'+['residual','quantity','cost','delta'].map((k,i)=>chart(rows,k,group,showValues,titles[group][i])).join('')+'</div>';
 }
 window.WriteoffStatementCharts={render};
})();
