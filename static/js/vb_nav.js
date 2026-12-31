(() => {
    window.refreshAdminSection=async function(selector){
        try{
            const r=await fetch(location.href,{cache:'no-store'});
            if(!r.ok||r.redirected)throw Error();
            const page=new DOMParser().parseFromString(await r.text(),'text/html');
            const next=page.querySelector(selector),current=document.querySelector(selector);
            if(!next||!current)throw Error();
            next.querySelectorAll('#vb-shell,script,link[rel=stylesheet]').forEach(el=>el.remove());
            const y=scrollY;
            current.replaceWith(next);
            window.scrollTo(0,y);
            return next;
        }catch(e){alert('Изменение принято. Обновить список не удалось, проверь страницу перед повтором.');return null}
    };
    const shell = document.getElementById('vb-shell');
    document.body.prepend(shell);
    const toggle = shell.querySelector('#vb-toggle');
    const side = shell.querySelector('nav');
    const dialog = shell.querySelector('dialog');
    const input = dialog.querySelector('input');
    const results = dialog.querySelector('#vb-results');
    const links = [...side.querySelectorAll('a')];
    const current = new URL(location.href);
    const active = links.find(link => {
        const url = new URL(link.href);
        if (url.pathname !== current.pathname) return false;
        return ['view', 'tool','warehouse'].every(key => url.searchParams.get(key) === current.searchParams.get(key));
    }) || links.find(link => link.pathname === current.pathname);
    if (active) {
        active.setAttribute('aria-current', 'page');
        active.closest('details').open = true;
    }
    const inbox=shell.querySelector('#vb-inbox'),feed=shell.querySelector('#vb-feed');
    const msg=shell.querySelector('#vb-msg'),clear=shell.querySelector('#vb-clear');
    let seenItems=[],controller;
    function badge(el,n){el.hidden=!n;el.textContent=n||''}
    function paint(data){
        seenItems=data.items;
        clear.disabled=!seenItems.length;
        msg.textContent=data.errors.length?'Часть источников недоступна. Повторим проверку.':seenItems.length?'':'Новых уведомлений нет';
        badge(shell.querySelector('#vb-bell b'),seenItems.length|| (data.errors.length?'!':0));
        shell.querySelector('#vb-bell').setAttribute('aria-label','Уведомления · '+seenItems.length);
        badge(shell.querySelector('.vb-count b'),seenItems.filter(x=>x.path.startsWith('/admin/control')).length);
        for(const a of links){
            const n=seenItems.filter(x=>x.path===a.getAttribute('href')).length;
            badge(a.querySelector('b'),n);
            if(a.getAttribute('href')==='/admin'&&n){a.querySelector('b').textContent=n+' без мастера';a.title='Заявки без назначенного мастера'}
            a.dataset.total=n;
        }
        for(const group of side.querySelectorAll('details')){
            let b=group.querySelector('summary b');
            if(!b){b=document.createElement('b');group.querySelector('summary').append(b)}
            badge(b,[...group.querySelectorAll('a')].reduce((n,x)=>n+Number(x.dataset.total),0));
        }
        feed.replaceChildren();
        for(const item of seenItems){
            const row=document.createElement('div'),a=document.createElement('a'),btn=document.createElement('button');
            a.href=item.path;a.textContent=item.kind+' · '+item.title;
            btn.type='button';btn.textContent='Стереть';btn.onclick=()=>refreshCounts([item.id]);
            row.append(a,btn);feed.append(row);
        }
    }
    async function refreshCounts(ids){
        if(!ids&&(document.hidden||controller))return;
        if(controller)controller.abort();
        const c=controller=new AbortController();
        if(ids)feed.inert=clear.disabled=true;
        const timer=setTimeout(()=>c.abort(),15000);
        try{
            const opts={cache:'no-store',signal:c.signal};
            if(ids)Object.assign(opts,{method:'POST',headers:{'Content-Type':'application/json','X-CSRF':shell.dataset.csrf},body:JSON.stringify({ids})});
            const r=await fetch('/api/admin/inbox',opts);
            if(!r.ok||r.redirected)throw Error();
            const data=await r.json();
            if(controller===c){shell.dataset.csrf=data.csrf;paint(data)}
        }catch(e){if(controller===c){msg.textContent='Не удалось обновить уведомления. Повтори попытку.';badge(shell.querySelector('#vb-bell b'),'!')}}
        finally{clearTimeout(timer);if(controller===c){controller=null;feed.inert=false;clear.disabled=!seenItems.length}}
    }
    shell.querySelector('#vb-bell').onclick=()=>{menu(false);inbox.showModal();refreshCounts()};
    shell.querySelector('#vb-dismiss').onclick=()=>inbox.close();
    clear.onclick=()=>{if(seenItems.length&&confirm('Скрыть все показанные уведомления?'))refreshCounts(seenItems.map(x=>x.id))};
    refreshCounts();
    window.addEventListener('pageshow',event=>{if(event.persisted)refreshCounts()});
    setInterval(()=>refreshCounts(),30000);
    document.addEventListener('visibilitychange',()=>refreshCounts());

    function menu(open) {
        shell.classList.toggle('vb-open', open);
        toggle.setAttribute('aria-expanded', String(open));
    }
    toggle.onclick = () => menu(!shell.classList.contains('vb-open'));
    shell.querySelector('#vb-shade').onclick = () => menu(false);
    shell.addEventListener('click', event => {
        const link = event.target.closest('a[data-tool]');
        if (!link || event.ctrlKey || event.metaKey || event.shiftKey) return;
        event.preventDefault();
        menu(false);
        dialog.close();
        if (link.dataset.tool === 'docs') window.openDocs();
        else window.openBikeSearch();
    });
    function filter() {
        results.replaceChildren();
        const term = input.value.toLowerCase().trim();
        for (const link of links) {
            const group = link.closest('details').querySelector('summary').textContent;
            if (!(group + ' ' + link.textContent).toLowerCase().includes(term)) continue;
            const copy = document.createElement('a');
            copy.href = link.href;
            if (link.dataset.tool) copy.dataset.tool = link.dataset.tool;
            copy.textContent = link.textContent.trim();
            const hint = document.createElement('small');
            hint.textContent = group;
            copy.append(hint);
            results.append(copy);
        }
        if (!results.childElementCount) results.textContent = 'Ничего не найдено';
    }
    function search() {
        menu(false);
        input.value = '';
        filter();
        dialog.showModal();
        input.focus();
    }
    shell.querySelector('#vb-find').onclick = search;
    shell.querySelector('#vb-close').onclick = () => dialog.close();
    input.oninput = filter;
    document.addEventListener('keydown', event => {
        if (event.key === 'Escape') menu(false);
        if ((event.ctrlKey || event.metaKey) && event.code === 'KeyK') {
            event.preventDefault();
            search();
        }
    });
})();
