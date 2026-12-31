(function () {
    var schedule = document.getElementById('schedule');
    var grid = schedule.querySelector('.sheet-scroll');
    if (!grid) return;

    var reportStatus = document.getElementById('report-status');
    var detail = document.getElementById('cell-detail');
    var cells = Array.from(grid.querySelectorAll('.cell'));
    var selected = null;
    var reportsTask = null;
    var activityTask = null;
    var reportsVerified = false;
    var activity = null;

    function cellInfo(cell) {
        var row = cell.closest('[data-person]');
        var date = cell.dataset.date;
        return {
            person: row.dataset.person,
            name: row.querySelector('.name').textContent.trim(),
            date: date,
            day: Number(date.slice(-2)),
            field: row.closest('tbody').dataset.group === 'field'
        };
    }

    function key(person, day) {
        return person + '/' + day;
    }

    function statusText(cell, info) {
        if (cell.dataset.state === 'report') return 'Смена и отчёт';
        if (cell.dataset.state === 'conflict') return 'Расхождение: отчёт вне смены';
        if (cell.dataset.working !== '1') return 'Нет смены';
        if (!info.field || info.date > schedule.dataset.today) return 'Смена по графику';
        if (!reportsVerified) return 'Смена · статус отчёта уточняется';
        return info.date === schedule.dataset.today ? 'Смена сегодня · отчёта пока нет' : 'Смена без отчёта';
    }

    function description(cell, info) {
        var text = cell.dataset.mark==='Ц' ? 'Смена в цеху'+(cell.dataset.state==='conflict'?' · Есть выездной отчёт':'') : statusText(cell, info);
        if(cell.dataset.note)text+=' · '+cell.dataset.note;
        if (cell.dataset.start && cell.dataset.end) {
            text += ' · ' + cell.dataset.start + '–' + cell.dataset.end;
        }
        if (info.field && info.date <= schedule.dataset.today && activity) {
            var entry = activity.rows.get(key(info.person, info.day));
            if (entry || !activity.partial) text += ' · ремонтов ' + (entry ? entry.repairs : 0) +
                (info.person === 'коновалов евгений' ? ', замен ' + (entry ? entry.replacements : 0) : '');
            if (activity.partial) text += ' · архив работ недоступен';
        }
        return text;
    }

    function updateCell(cell) {
        var info = cellInfo(cell);
        var text = description(cell, info);
        cell.title = text;
        cell.setAttribute('aria-label', info.name + ', ' + info.date.split('-').reverse().join('.') + ', ' + text);
    }

    function showDetail() {
        detail.hidden = !selected;
        if (!selected) return;
        var info = cellInfo(selected);
        document.querySelector('#shift-summary').textContent=description(selected,info);
        detail.textContent = info.name + ' · ' + info.date.split('-').reverse().join('.') + ' · ' + description(selected, info);
    }

    const edit=document.getElementById('shift-edit'), form=edit.querySelector('form');
    const save=form.querySelector('[type=submit]'),error=document.getElementById('shift-error');
    let saving=false;
    const until=form.elements.until, pattern=form.elements.pattern;
    const minField=document.querySelector('#field-min'),minShop=document.querySelector('#shop-min');
    function minutes(text){
        const m=/(?:^|\s)(\d{1,2}):(\d\d)/.exec(text);
        return m?Number(m[1])*60+Number(m[2]):null;
    }
    function summary(){
        const groups={field:{},shop:{}},out=document.querySelector('#hours');
        out.replaceChildren();
        for(const row of grid.querySelectorAll('[data-person]')){
            let plan=0,total=0,reports=0;
            const team=row.closest('tbody').dataset.group;
            for(const c of row.querySelectorAll('.cell')){
                const d=Number(c.dataset.date.slice(-2)),type=c.dataset.mark==='Ц'?'shop':team;
                if(c.dataset.working==='1'||c.dataset.mark==='Ц'){
                    groups[type][d]=(groups[type][d]||0)+1;
                    plan+=c.dataset.mark==='Ц'?10:10*Number(c.dataset.mark.replace(',','.'));
                }
                const a=minutes(c.dataset.start),b=minutes(c.dataset.end);
                if(a!==null&&b!==null&&a!==b){total+=(b-a+1440)%1440;reports++}
            }
            const span=document.createElement('span');
            span.textContent=row.querySelector('.name').textContent.trim()+' · план '+plan+' ч · факт '+(reports?(total/60).toLocaleString('ru-RU',{maximumFractionDigits:2})+' ч':'—');
            out.append(span);
        }
        const warnings=[];
        for(const [team,min,title] of [['field',minField,'Выезд'],['shop',minShop,'Цех']]){
            const days=Array.from(grid.querySelectorAll('thead [data-day]')).map(th=>th.dataset.day).filter(d=>(groups[team][d]||0)<Number(min.value));
            if(days.length)warnings.push(title+' · не хватает людей в дни '+days.join(', '));
        }
        document.querySelector('#shortage').textContent=warnings.join(' / ')||'Минимум обеспечен на весь месяц';
    }
    for(const input of [minField,minShop]){
        input.value=localStorage.getItem('vb-'+input.id)||'1';
        input.onchange=()=>{if(input.value===''||!input.checkValidity())input.value='1';localStorage.setItem('vb-'+input.id,input.value);summary()};
    }
    function batch(){
        const list=Array.from(selected.closest('tr').querySelectorAll('.cell')).filter(c=>c.dataset.date>=selected.dataset.date&&c.dataset.date<=until.value);
        const n=Number(pattern.value);
        return list.map((c,i)=>{
            let mark=form.elements.mark.value;
            if(n>0){
                const work=n===5?((new Date(c.dataset.date+'T12:00:00Z').getUTCDay()+6)%7<5):i%(2*n)<n;
                mark=work?(mark==='Ц'?'Ц':'1'):'В';
            }
            return {date:c.dataset.date,mark,revision:c.dataset.revision,note:i===0||form.elements.allnotes.checked?form.elements.note.value:c.dataset.note};
        });
    }
    function preview(){
        const changes=batch();
        const multi=changes.length>1;
        document.querySelector('#allnotes').hidden=!multi;
        document.querySelector('#shift-preview').textContent=changes.map(r=>r.date.slice(-2)+' '+(r.mark||'—')).join(' · ');
        for(const opt of form.elements.mark.options)opt.disabled=pattern.value!=='same'&&!['1','Ц'].includes(opt.value);
        if(pattern.value!=='same'&&form.elements.mark.value!=='Ц')form.elements.mark.value='1';
        save.disabled=saving||!changes.length||changes.some(c=>!c.revision)||form.elements.mark.selectedIndex<0;
    }
    form.onchange=preview;
    const logbox=document.querySelector('#logbox'),log=document.querySelector('#shift-log');
    logbox.ontoggle=async()=>{
        if(!logbox.open)return;
        const info=cellInfo(selected);
        log.textContent='Загрузка…';
        try{
            const data=await getJson('/api/admin/field-schedule/history?'+new URLSearchParams({person:info.person,month:info.date.slice(0,7)}));
            log.textContent=data.rows.map(r=>r.date.slice(-2)+' · '+(r.before||'—')+' → '+(r.after||'—')+' · '+r.actor+' · '+r.at+' '+(r.note||'')).join('\n')||'Изменений через редактор пока нет';
        }catch(e){log.textContent='История недоступна'}
    };
    function applyCell(c,r,rev){
        const mark=r.mark;
        c.dataset.mark=mark;c.dataset.note=r.note.trim();c.dataset.revision=rev;
        c.dataset.working=mark==='1'||(mark==='Ц'&&!cellInfo(c).field)?'1':'0';
        c.querySelector('.mark').textContent=mark||'—';
        const td=c.closest('td');
        td.classList.toggle('off',mark==='В');td.classList.toggle('absence',['НН','Б','ОТ'].includes(mark));
        c.querySelector('sup')?.remove();
        if(c.dataset.note){const dot=document.createElement('sup');dot.textContent='●';dot.style.color='#0073be';c.append(dot)}
        const report=['report','conflict'].includes(c.dataset.state);
        const state=report?(c.dataset.working==='1'?'report':'conflict'):(reportsVerified&&cellInfo(c).field&&mark==='1'&&r.date<schedule.dataset.today?'missing':'');
        c.dataset.state=state;c.classList.remove('missing','conflict','report');
        if(state)c.classList.add(state);
        c.querySelector('.flag').textContent=state==='report'?'✓':state?'!':'';
        updateCell(c);
    }

    edit.querySelector('[type=button]').onclick=()=>edit.close();
    function openEdit(cell){
        if(saving)return;
        const info=cellInfo(cell);
        edit.querySelector('h3').textContent=info.name+' · '+info.date.split('-').reverse().join('.');
        form.elements.mark.value=cell.dataset.mark==='Н/Н'?'НН':cell.dataset.mark;
        form.elements.note.value=cell.dataset.note;
        save.disabled=!cell.dataset.revision || form.elements.mark.selectedIndex<0;
        error.textContent=save.disabled?'Просмотр без редактирования. Проверь доступность графика и код смены.':'';
        form.elements.allnotes.checked=false;
        pattern.value='same';logbox.open=false;
        until.min=until.value=info.date;
        until.max=cell.closest('tr').querySelector('td:last-child .cell').dataset.date;
        preview();edit.showModal();
    }
    form.onsubmit=async e=>{
        e.preventDefault();
        if(saving||save.disabled)return;
        const changes=batch();
        if(changes.length>1&&!confirm('Записать '+changes.length+' дней для '+cellInfo(selected).name+'? Существующие смены будут заменены.'))return;
        saving=true;save.disabled=true;edit.oncancel=e=>e.preventDefault();
        edit.querySelector('[type=button]').disabled=true;
        const info=cellInfo(selected);
        try{
            const r=await fetch('/api/admin/field-schedule/edit',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF':schedule.dataset.csrf},
                body:JSON.stringify({person:info.person,changes})});
            const response=await r.json();
            if(!response.ok){error.textContent=response.error||'Изменение не подтверждено';return}
            for(const row of response.rows){
                const change=changes.find(r=>r.date===row.date);
                applyCell(selected.closest('tr').querySelector('[data-date="'+row.date+'"]'),change,row.revision);
            }
            summary();showDetail();edit.close();
            document.querySelector('#shift-saved').textContent='Сохранено · '+info.name+' · дней '+changes.length;
        }catch(err){error.textContent='Нет подтверждения. Обнови страницу и проверь смену.'}
        finally{saving=false;save.disabled=false;edit.oncancel=null;edit.querySelector('[type=button]').disabled=false}
    };
    function select(cell) {
        if (selected) selected.removeAttribute('aria-pressed');
        selected = cell;
        if (selected) selected.setAttribute('aria-pressed', 'true');
        showDetail();
    }

    function getJson(url) {
        return fetch(url, {cache: 'no-store'}).then(function (response) {
            if (!response.ok) throw new Error('Данные недоступны');
            return response.json();
        });
    }

    function loadReports() {
        if (reportsTask) return;
        reportStatus.textContent = 'Сверяем отчёты выездных…';
        reportsTask = getJson(schedule.dataset.reports).then(function (data) {
            var reports = new Map(data.reports.map(function (row) { return [key(row.person, row.day), row]; }));
            reportsVerified = data.verified;
            cells.forEach(function (cell) {
                var info = cellInfo(cell);
                if (!info.field) return;
                var entry = reports.get(key(info.person, info.day));
                var state = cell.dataset.state;
                if (entry) {
                    state = cell.dataset.working === '1' ? 'report' : 'conflict';
                    cell.dataset.start = entry.start || '';
                    cell.dataset.end = entry.end || '';
                } else if (!state && reportsVerified && cell.dataset.working === '1' && info.date < schedule.dataset.today) {
                    state = 'missing';
                }
                cell.dataset.state = state;
                if (state) cell.classList.add(state);
                cell.querySelector('.flag').textContent = state === 'report' ? '✓' : state ? '!' : '';
                updateCell(cell);
            });
            summary();reportStatus.textContent = reportsVerified ? '' : 'Архив отчётов недоступен. Показаны подтверждённые записи.';
            showDetail();
        }).catch(function () {
            reportStatus.textContent = 'Не удалось сверить отчёты выездных.';
        });
    }

    function loadActivity(cell) {
        var info = cellInfo(cell);
        if (!info.field || info.date > schedule.dataset.today || activityTask) return;
        activityTask = getJson(schedule.dataset.activity).then(function (data) {
            activity = {
                partial: data.partial,
                rows: new Map(data.activity.map(function (row) { return [key(row.person, row.day), row]; }))
            };
            cells.forEach(updateCell);
            showDetail();
        }).catch(function () {
            activity = {partial: true, rows: new Map()};
            cells.forEach(updateCell);
            showDetail();
        });
    }

    function setTeam(team) {
        grid.querySelectorAll('[data-group]').forEach(function (group) {
            group.hidden = team !== 'all' && group.dataset.group !== team;
        });
        schedule.querySelectorAll('[data-filter]').forEach(function (button) {
            button.setAttribute('aria-pressed', button.dataset.filter === team ? 'true' : 'false');
        });
        schedule.querySelectorAll('.field-legend').forEach(function (item) { item.hidden = team === 'shop'; });
        reportStatus.hidden = team === 'shop';
        if (selected && selected.closest('tbody').hidden) select(null);
        if (team !== 'shop') loadReports();
    }

    schedule.querySelectorAll('[data-filter]').forEach(function (button) {
        button.addEventListener('click', function () {
            var team = button.dataset.filter;
            setTeam(team);
            var current = new URL(location.href);
            current.searchParams.set('team', team);
            history.replaceState(null, '', current);
            schedule.querySelectorAll('[data-month]').forEach(function (link) {
                var url = new URL(link.href);
                url.searchParams.set('team', team);
                link.href = url.href;
            });
        });
    });
    cells.forEach(function (cell) {
        updateCell(cell);
        cell.addEventListener('mouseenter', function () { loadActivity(cell); }, {once: true});
        cell.addEventListener('focus', function () { loadActivity(cell); }, {once: true});
        cell.addEventListener('click', function () { select(cell); loadActivity(cell); openEdit(cell); });
    });
    summary();setTeam(schedule.dataset.team);
    var today = grid.querySelector('thead .current');
    if (today && today.offsetLeft + today.offsetWidth > grid.clientWidth) {
        grid.scrollLeft = today.offsetLeft - grid.querySelector('.name').offsetWidth - 8;
    }
})();
