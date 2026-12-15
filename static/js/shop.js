const catalog = JSON.parse(document.getElementById('workshop-parts').textContent);

document.querySelectorAll('[data-part-picker]').forEach((picker) => {
    const query = picker.querySelector('.part-query');
    const results = picker.querySelector('.part-results');
    const selected = picker.querySelector('.part-selected');
    const noParts = picker.closest('form').elements.no_parts;
    const items = new Map();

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
        qty.value = '1';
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
