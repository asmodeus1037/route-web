const catalog = JSON.parse(document.getElementById('workshop-parts').textContent);

document.querySelectorAll('[data-part-picker]').forEach((picker) => {
    const query = picker.querySelector('.part-query');
    const results = picker.querySelector('.part-results');
    const selected = picker.querySelector('.part-selected');
    const noParts = picker.closest('form').elements.no_parts;
    const items = new Map();
    const fields = picker.closest('form').querySelector('[data-iot-fields]');
    function updateIot() {
        if (!fields) return;
        const show = [...items.keys()].some(n => /^(iot|иот)$/i.test(n));
        fields.hidden = !show;
        fields.querySelectorAll('input,textarea').forEach(el => {el.required = show; el.disabled = !show;});
    }

    function partButton(text, handler, label) {
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = text;
        if (label) button.setAttribute('aria-label', label);
        button.addEventListener('click', handler);
        return button;
    }

    function choose(name) {
        if (items.has(name)) return;
        noParts.checked = false;
        const row = document.createElement('div');
        row.className = 'part-choice';
        const label = document.createElement('span');
        label.textContent = name;
        const qty = document.createElement('input');
        qty.type = 'number';
        qty.name = 'part_' + name;
        qty.min = '1';
        qty.max = '1000';
        qty.value = /подшипник|пружин/i.test(name) ? '2' : '1';
        qty.inputMode = 'numeric';
        qty.required = true;
        qty.setAttribute('aria-label', 'Количество: ' + name);
        const remove = () => {
            row.remove();
            items.delete(name);
            suggest();
        };
        const less = partButton('−', () => {
            if (Number(qty.value) <= 1) remove();
            else qty.stepDown();
        }, 'Уменьшить: ' + name);
        const more = partButton('+', () => qty.stepUp(), 'Увеличить: ' + name);
        row.append(label, less, qty, more, partButton('×', remove, 'Убрать: ' + name));
        const articles = JSON.parse(document.getElementById('warehouse-options').textContent);
        const nonStock = JSON.parse(document.getElementById('non-stock-parts').textContent);
        if (articles.length && !nonStock.includes(name)) {
            const select = document.createElement('select');
            select.name = 'article_' + name;
            select.required = true;
            select.add(new Option('Выберите артикул цех-склада', ''));
            for (const article of articles.filter(a => a.qty > 0)) {
                select.add(new Option(article.article + ' · ' + article.name + ' · ' + article.qty + ' шт.', article.key));
            }
            row.appendChild(select);
        }
        selected.appendChild(row);
        items.set(name, row);
        query.value = '';
        suggest();
        query.focus();
    }

    function normalized(value) {
        return value.trim().toLowerCase().replace(/ё/g, 'е');
    }

    function suggest() {
        updateIot();
        const value = normalized(query.value);
        results.replaceChildren();
        if (!value) return;
        const matches = catalog.filter((name) => !items.has(name) && normalized(name).includes(value)).slice(0, 8);
        results.append(...matches.map((name) => partButton(name, () => choose(name))));
        if (!matches.length) results.textContent = 'Запчасть не найдена';
    }

    query.addEventListener('input', suggest);
    query.addEventListener('keydown', (event) => {
        if (event.key !== 'Enter') return;
        event.preventDefault();
        results.querySelector('button')?.click();
    });
    noParts.addEventListener('change', () => {
        if (!noParts.checked) return;
        items.clear();
        selected.replaceChildren();
        query.value = '';
        suggest();
    });
});

document.querySelectorAll('[data-open-parts]').forEach((button) => {
    const dialog = button.nextElementSibling;
    button.addEventListener('click', () => dialog.showModal());
    dialog.querySelector('[data-close-parts]').addEventListener('click', () => dialog.close());
});

// Preserve repair submissions until this account can verify a server receipt.
(() => {
    const prefix = 'shop:pending:' + encodeURIComponent(document.body.dataset.user) + ':';
    const notice = document.createElement('p');
    notice.className = 'card';
    notice.hidden = true;
    document.querySelector('.top,.phone-head').after(notice);
    function show(text) {
        notice.hidden = false;
        notice.textContent = text;
    }
    const forms = [...document.querySelectorAll('form[action="/shop/finish"],form[action="/shop/wait-parts"]')];
    const busy = new Set();
    async function send(key) {
        if (busy.has(key)) return;
        busy.add(key);
        try {
            const item = JSON.parse(localStorage.getItem(key));
            if (!item || !['/shop/finish','/shop/wait-parts'].includes(item.path)) return;
            const data = new URLSearchParams(item.data);
            const id = key.slice(prefix.length);
            const confirmed = async () => {
                const r = await fetch('/shop/receipt/' + encodeURIComponent(id), {cache:'no-store'});
                if (!r.ok || r.redirected) throw Error();
                return (await r.json()).received;
            };
            data.set('csrf',document.body.dataset.token);
            data.set('receipt',id);
            if (!await confirmed()) {
                const r = await fetch(item.path,{method:'POST',body:data});
                if (r.status === 422) {
                    const error = await r.json();
                    show(error.error);
                    forms.filter(f=>f.elements.sn.value===data.get('sn')).forEach(f=>f.querySelector('[type=submit]').disabled=false);
                    localStorage.removeItem(key);
                    return;
                }
                if (!r.ok) throw Error();
                if (!await confirmed()) {
                    show('Не принято · ' + data.get('sn') + '. Проверьте карточку и запчасти. Запись сохранена на телефоне.');
                    const details = document.createElement('details');
                    const title = document.createElement('summary');
                    title.textContent = 'Показать данные';
                    details.append(title,document.createTextNode([...new URLSearchParams(item.data)].map(([k,v])=>k+' '+v).join(' · ')));
                    notice.append(details);
                    return;
                }
            }
            localStorage.removeItem(key);
            location.assign(data.has('iot') ? '/shop?view=mine' : '/shop?view=queue');
        } catch {
            show('Ожидаем подтверждения. Запись осталась на телефоне. Повторим при подключении.');
        } finally {busy.delete(key);}
    }
    for (const form of forms) form.addEventListener('submit',event=>{
        event.preventDefault();
        const data = new URLSearchParams(new FormData(form));
        data.delete('csrf');
        try {
            const key = prefix + crypto.randomUUID();
            localStorage.setItem(key,JSON.stringify({path:form.getAttribute('action'),data:data.toString()}));
            form.querySelector('[type=submit]').disabled=true;
            show('Сохранено на телефоне. Отправляем…');
            send(key);
        } catch {show('Телефон не сохранил копию. Отправка через сайт…');form.submit();}
    });
    function retry() {
        try {for (const key of Object.keys(localStorage)) if(key.startsWith(prefix)) send(key);} catch {}
    }
    window.addEventListener('online',retry);
    retry();
})();
