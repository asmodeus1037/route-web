const query = document.getElementById('query');
const cards = [...document.querySelectorAll('article[data-group]')];
const categories = [...document.querySelectorAll('button[data-category]')];
let group = '';
function filterCards() {
    const needle = query.value.toLowerCase().trim();
    for (const card of cards) {
        card.hidden = (group && card.dataset.group !== group) || !card.dataset.text.toLowerCase().includes(needle);
    }
    document.getElementById('empty').hidden = cards.some(card => !card.hidden);
    categories.forEach(button => button.classList.toggle('active', button.dataset.category === group));
}
query.oninput = filterCards;
for (const button of categories) {
    button.onclick = () => {
        group = button.dataset.category;
        filterCards();
    };
}
filterCards();
for (const button of document.querySelectorAll('[data-open]')) {
    button.onclick = () => document.getElementById(button.dataset.open).showModal();
}
for (const button of document.querySelectorAll('[data-close]')) {
    button.onclick = () => button.closest('dialog').close();
}

for (const form of document.querySelectorAll('.product-editor')) {
    const fields = form.elements;
    const hint = form.querySelector('small');
    const image = form.querySelector('img');
    const clear = form.querySelector('.clear-photo');
    const file = form.querySelector('[type=file]');
    let revision = 0;
    function setPhoto(value) {
        fields.photo.value = value;
        image.hidden = clear.hidden = !value;
        if (value) image.src = value;
        else image.removeAttribute('src');
    }
    const initialPhoto = fields.photo.value;
    form.closest('dialog').addEventListener('close', () => {
        revision++;
        form.reset();
        setPhoto(initialPhoto);
        hint.textContent = '';
    });
    clear.onclick = () => {
        revision++;
        file.value = '';
        setPhoto('');
    };
    setPhoto(fields.photo.value);
    fields.url.oninput = async () => {
        const version = ++revision;
        const url = fields.url.value.trim();
        if (!url.startsWith('https://') || !fields.url.validity.valid) return;
        hint.textContent = 'Ищем название и фото…';
        const data = new FormData();
        data.set('csrf', fields.csrf.value);
        data.set('action', 'preview');
        data.set('url', url);
        try {
            const response = await fetch(location.pathname, {method:'POST', body:data});
            const info = await response.json();
            if (version !== revision) return;
            if (!fields.name.value && info.name) fields.name.value = info.name;
            if (!fields.photo.value && info.photo) setPhoto(info.photo);
        } catch {
            if (version !== revision) return;
        }
        hint.textContent = fields.name.value && fields.photo.value ? '' : 'Можно вписать название и выбрать своё фото.';
    };
    file.onchange = async () => {
        if (!file.files.length) return;
        const version = ++revision;
        const save = form.querySelector('.primary');
        save.disabled = true;
        try {
            const bitmap = await createImageBitmap(file.files[0]);
            const canvas = document.createElement('canvas');
            const scale = Math.min(1, 480 / Math.max(bitmap.width, bitmap.height));
            canvas.width = Math.max(1, Math.round(bitmap.width * scale));
            canvas.height = Math.max(1, Math.round(bitmap.height * scale));
            const ctx = canvas.getContext('2d');
            ctx.fillStyle = 'white';
            ctx.fillRect(0, 0, canvas.width, canvas.height);
            ctx.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
            bitmap.close();
            if (version === revision) setPhoto(canvas.toDataURL('image/jpeg', 0.8));
        } catch {
            hint.textContent = 'Не удалось прочитать фото. Попробуйте JPG или PNG.';
        } finally {
            save.disabled = false;
        }
    };
}
