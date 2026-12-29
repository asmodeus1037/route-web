const $ = selector => document.querySelector('.dashboard '+selector);
const names = ['Обзор парка','Заявки','Дарксторы','Кураторы','Транзит и логистика','Запчасти и расходы','Качество и SLA'];
const colors = ['#2168ed','#12ab94','#8064dc','#ed9636'];
const sources = ['Кураторы','Сайт','М4','Менеджмент'];
const periods = ['Ноябрь','Декабрь','Оба месяца'];
let period = 2, page = 0, snapshot;
const fmt = n => n.toLocaleString('ru-RU',{maximumFractionDigits:2});
const rub = n => fmt(n)+' ₽';
const sum = (rows,key) => rows.reduce((a,r)=>a+(typeof key==='function'?key(r):r[key]||0),0);
const pct = (a,b) => b ? Math.round(100*a/b)+'%' : '—';
const rate = r => pct(sum(r,'measured')-sum(r,'late'),sum(r,'measured'));
const group = (rows,key) => [...new Set(rows.map(r=>r[key]))].map(v=>[v,rows.filter(r=>r[key]===v)]);
const label = day => day>30 ? (day-30)+' дек' : day+' ноя';
function filtered(){
    return snapshot.events.filter(r=>(period===2 || (period===0 ? r.day<=30 : r.day>30))
        && (!$('#store').value || r.ds===$('#store').value));
}
function go(index){
    page=index;
    render();
    window.scrollTo(0,0);
}
function safe(value){
    const span=document.createElement('span');
    span.textContent=value;
    return span.innerHTML;
}
function table(headers, rows, total, clickable=false){
    const cells=row=>row.map(v=>'<td>'+safe(v)+'</td>').join('');
    const body=rows.map(row=>{
        const link=clickable?' data-store onclick="openStore(this)"':'';
        return '<tr'+link+'>'+cells(row)+'</tr>';
    }).join('');
    return '<div class="scroll"><table><thead><tr>'+headers.map(h=>'<th>'+h+'</th>').join('')+
        '</tr></thead><tbody>'+body+'</tbody><tfoot><tr>'+cells(total)+'</tr></tfoot></table></div>';
}
function panel(title,content,link=''){
    return '<section><div class="row"><h2>'+title+'</h2>'+link+'</div>'+content+'</section>';
}
function card(label,value,sub,index,icon,c){return '<button class="card" onclick="go('+index+')" style="--c:'+c+'"><div class="left"><span class="chip">'+icon+'</span>'+label+'</div><strong>'+value+'</strong><small>'+sub+'</small></button>'}
function stats(r){
 const t=r.filter(v=>v.transit);
 return '<div class="grid">'+card('Создано заявок',fmt(sum(r,'count')),'От кураторов <b>'+fmt(sum(r,x=>x.src[0]))+'</b>',1,'☷',colors[0])+
 ['incoming','outgoing'].map((k,i)=>card(i?'Вывозы':'Поставки',sum(r,k)+' <small>операций</small>','Транзит <b>'+sum(t,k)+'</b> · Вело <b>'+sum(r,i?'outB':'inB')+'</b>',4,i?'↗':'↙',colors[i+1])).join('')+
 card('Запчасти',rub(sum(r,'cost')),'Израсходовано <b>'+fmt(sum(r,'qty'))+' шт.</b>',5,'₽',colors[3])+'</div>'
}
function sourcesPanel(r){
 let start=0,stops='',list='';
 sources.forEach((s,i)=>{let n=sum(r,v=>v.src[i]),end=start+n/Math.max(1,sum(r,'count'))*100;
 stops+= (i?',':'')+colors[i]+' '+start+'% '+end+'%';start=end;
 list+='<button class="source" onclick="go('+(i?1:3)+')"><span><span class="dot" style="background:'+colors[i]+'"></span>'+s+'</span><b>'+fmt(n)+'</b><small>'+pct(n,sum(r,'count'))+'</small></button>'});
 return panel('Источники заявок','<div class="ring" style="background:conic-gradient('+(start?stops:'#ddd 0% 100%')+')"><div class="hole"><b>'+fmt(sum(r,'count'))+'</b><small>заявок</small></div></div>'+list)
}
function plot(){
 let c=$('canvas');if(!c)return;
 const rows=filtered(),days=[];
 for(let d=period===1?31:1;d<=(period===0?30:snapshot.last);d++) days.push([d,rows.filter(r=>r.day===d)]);
 let w=c.clientWidth,h=215;c.width=w*2;c.height=h*2;
 let ctx=c.getContext('2d');ctx.scale(2,2);ctx.font='12px Segoe UI, Arial';
 let max=Math.max(4,...days.map(([,r])=>Math.max(sum(r,'count'),sum(r,'closed'))));max=Math.ceil(max/4)*4;
 const x=i=>days.length===1?w/2:32+(w-48)*i/(days.length-1),y=n=>185-166*n/max;
 for(let i=0;i<=4;i++){let n=i*max/4;ctx.fillStyle='#74859a';ctx.fillText(n,2,y(n)+4);ctx.fillStyle='#ebeff5';ctx.fillRect(30,y(n),w-44,1)}
 days.forEach(([d],i)=>{if(i%Math.ceil(days.length/(w/55))===0){ctx.fillStyle='#74859a';ctx.fillText(label(d),x(i)-14,207)}});
 ['count','closed'].forEach((key,j)=>{
 let pts=days.map(([,r],i)=>[x(i),y(sum(r,key))]);
 ctx.beginPath();pts.forEach(([a,b],i)=>i?ctx.lineTo(a,b):ctx.moveTo(a,b));ctx.lineJoin='round';ctx.strokeStyle=colors[j];ctx.lineWidth=2.7;ctx.stroke();
 if(!j){let g=ctx.createLinearGradient(0,10,0,185);g.addColorStop(0,'#246fed30');g.addColorStop(1,'#246fed02');ctx.lineTo(x(days.length-1),185);ctx.lineTo(x(0),185);ctx.fillStyle=g;ctx.fill()}
 pts.forEach(([a,b])=>{ctx.beginPath();ctx.arc(a,b,days.length<10?4:2,0,7);ctx.fillStyle=colors[j];ctx.fill()})
 });
 c.onpointermove=e=>{let [d,r]=days[Math.max(0,Math.min(days.length-1,Math.round((e.offsetX-32)/(w-48)*(days.length-1))))];let t=$('#tip');t.textContent=label(d)+' · Создано '+sum(r,'count')+' · Закрыто '+sum(r,'closed');t.style.left=Math.min(innerWidth-245,e.clientX+10)+'px';t.style.top=e.clientY-52+'px';t.hidden=false};
 c.onpointerleave=()=>$('#tip').hidden=true
}
function breakdown(rows,index){
    let key='ds', headers, values;
    if(index===5){
        rows=rows.filter(r=>r.part);
        key='part';
        headers=['Запчасть','Расход, шт.','Средняя цена','Строк без цены','Стоимость'];
        values=r=>{
            const priced=sum(r.filter(x=>!x.unpriced),'qty');
            return [fmt(sum(r,'qty')),priced>0?rub(sum(r,'cost')/priced):'—',sum(r,'unpriced'),rub(sum(r,'cost'))];
        };
    }else if(index===4){
        rows=rows.filter(r=>r.move||r.act);
        headers=['ДС','Поставки','Транзит ↓','Вело ↓','Вывозы','Транзит ↑','Вело ↑','По актам ↓ вело','По актам ↑ вело'];
        values=r=>[sum(r,'incoming'),sum(r.filter(x=>x.transit),'incoming'),sum(r,'inB'),
            sum(r,'outgoing'),sum(r.filter(x=>x.transit),'outgoing'),sum(r,'outB'),
            r.filter(x=>x.act==='поставка').length,r.filter(x=>x.act==='вывоз').length];
    }else if(index===3){
        key='author';
        rows=rows.filter(r=>r.source===0);
        headers=['Куратор','Число ДС','Заявки','Доля'];
        values=r=>[new Set(r.map(x=>x.ds)).size,r.length,pct(r.length,rows.length)];
    }else if(index===1){
        headers=['ДС','Заявки',...sources];
        values=r=>[sum(r,'count'),...sources.map((_,i)=>sum(r,v=>v.src[i]))];
    }else if(index===6){
        headers=['ДС','Закрыто','До 24 ч','Более 24 ч','Без длительности','SLA'];
        values=r=>[sum(r,'closed'),sum(r,'measured')-sum(r,'late'),sum(r,'late'),sum(r,'closed')-sum(r,'measured'),rate(r)];
    }else{
        headers=['Даркстор','Заявки','От кураторов','Закрыто','SLA 24 ч','Детали, шт.','Расходы'];
        values=r=>[fmt(sum(r,'count')),sum(r,x=>x.src[0]),sum(r,'closed'),rate(r),fmt(sum(r,'qty')),rub(sum(r,'cost'))];
    }
    const groups=group(rows,key);
    const score=r=>index===4?r.length:sum(r,index===5?'cost':index===6?'closed':'count');
    groups.sort((a,b)=>score(b[1])-score(a[1]));
    const lines=groups.map(([name,r])=>[(key==='ds'?'ДС ':'')+name,...values(r)]);
    return table(headers,lines,['Всего',...values(rows)],key==='ds');
}
function logistics(rows){
    const moves=rows.filter(r=>r.move).sort((a,b)=>b.day-a.day);
    return panel('Выполненные перевозки',table(['Дата','Заявка','ДС','Исполнитель','Операция','Вело','АКБ'],
        moves.map(r=>[label(r.day),r.uid,r.ds,r.master,r.move,r.bikes,r.batteries]),
        ['Всего',moves.length,'','','',sum(moves,'bikes'),sum(moves,'batteries')]));
}
function openStore(tr){
    const id=tr.cells[0].textContent.slice(3);
    const rows=filtered().filter(r=>r.ds===id);
    $('#detail').innerHTML='<h2>ДС '+safe(id)+'</h2><p class="foot">'+periods[period]+' · 2026</p>'+
        '<p>Заявок '+sum(rows,'count')+' · Закрыто '+sum(rows,'closed')+' · SLA '+rate(rows)+'</p>'+
        '<p>Поставлено '+sum(rows,'inB')+' вело · Вывезено '+sum(rows,'outB')+' вело</p>'+
        breakdown(rows,5)+'<button class="link">Все показатели ДС →</button>';
    $('#detail button').onclick=()=>{
        $('#storeDetails').close();
        $('#store').value=id;
        go(0);
    };
    $('#storeDetails').showModal();
}
function render(){
    const rows=filtered();
    $('h1').textContent=names[page];
    $('#range').textContent='2026 · '+new Set(rows.map(r=>r.ds)).size+' ДС · Обновлено '+snapshot.updated+' МСК';
    $('.period').innerHTML=periods.map((name,i)=>'<button class="'+(period===i?'on':'')+'" onclick="period='+i+';render()">'+name+'</button>').join('');
    $('.sections').innerHTML=names.map((name,i)=>'<button class="'+(page===i?'on':'')+'" onclick="go('+i+')">'+name+'</button>').join('');
    const graph=panel('Динамика заявок','<div class="legend"><span><span class="dot" style="background:#2168ed"></span>Создано　<b>'+
        fmt(sum(rows,'count'))+'</b></span><span><span class="dot" style="background:#12ab94"></span>Закрыто　<b>'+
        fmt(sum(rows,'closed'))+'</b></span></div><canvas></canvas>');
    const notes=[];
    if(sum(rows,'unpriced')) notes.push('Списания с нулевой стоимостью · '+sum(rows,'unpriced'));
    if(sum(rows,'closed')>sum(rows,'measured')) notes.push('Вне расчёта SLA · '+(sum(rows,'closed')-sum(rows,'measured')));
    $('#body').innerHTML=stats(rows)+'<p class="muted">'+notes.join('　 /　 ')+'</p>'+
        (page<2?'<div class="pair">'+graph+sourcesPanel(rows)+'</div>':'')+
        panel(page?names[page]:'Заявки и расходы по дарксторам',breakdown(rows,page))+
        (page===4?logistics(rows):'');
    plot();
}
function downloadTable(){
    const quote=cell=>{
        let text=cell.textContent;
        if(/^[=+@-]/.test(text)) text="'"+text;
        return '"'+text.replaceAll('"','""')+'"';
    };
    const csv=[...$('#body table').rows].map(row=>[...row.cells].map(quote).join(';')).join('\r\n');
    const link=document.createElement('a');
    link.href=URL.createObjectURL(new Blob(['\ufeff'+csv],{type:'text/csv;charset=utf-8'}));
    link.download=names[page]+' '+periods[period]+' 2026.csv';
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),1000);
}
async function start(){
    const response=await fetch('/api/admin/analytics',{cache:'no-store'});
    if(!response.ok) throw Error();
    snapshot=await response.json();
    for(const row of snapshot.events){
        row.count=Number(row.source!==undefined);
        row.src=sources.map((_,i)=>Number(row.source===i));
        row.incoming=Number(row.move==='поставка');
        row.outgoing=Number(row.move==='вывоз');
        row.inB=row.incoming?row.bikes:0;
        row.outB=row.outgoing?row.bikes:0;
    }
    const stores=[...new Set(snapshot.events.map(r=>r.ds))].sort((a,b)=>Number(a)-Number(b));
    for(const id of stores) $('#store').add(new Option('ДС '+id,id));
    $('#store').onchange=render;
    $('#repeat').textContent=snapshot.repeated;
    $('#status').hidden=!snapshot.stale;
    $('#status').textContent='Источник недоступен. Показан последний успешный снимок.';
    $('#content').hidden=false;
    render();
    window.addEventListener('resize',plot);
}
start().catch(()=>{
    $('#status').hidden=false;
    $('#status').innerHTML='Данные недоступны. <button onclick="location.reload()">Повторить загрузку</button>';
});
