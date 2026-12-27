// ============================================================
// ОБЩИЕ ФУНКЦИИ
// ============================================================
function escapeHtml(value) {
    var box = document.createElement('div');
    box.textContent = value == null ? '' : String(value);
    return box.innerHTML;
}

function refreshMasterHome() {
    var grid = document.querySelector('.darks-grid');
    var title = document.querySelector('h1');
    if (!grid || !title || document.querySelector('.fast-ticket')) return;
    var name = title.textContent.trim();
    fetch('/api/master/' + encodeURIComponent(name) + '/home', {cache: 'no-store'})
        .then(function(r) { return r.json(); })
        .then(function(data) {
            if (!data || !data.success) return;
            var sub = document.querySelector('.sub-title');
            if (sub) sub.textContent = data.total + ' заявок';
            var html = '';
            var titledHigh = false;
            var titledRest = false;
            (data.groups || []).forEach(function(g) {
                if (g.priority === 'high' && !titledHigh) {
                    html += '<h2 class="prio-title">Сначала сюда</h2>';
                    titledHigh = true;
                }
                if (g.priority !== 'high' && titledHigh && !titledRest) {
                    html += '<h2 class="prio-title quiet">Остальные</h2>';
                    titledRest = true;
                }
                html += '<a class="darks-card' + (g.priority === 'high' ? ' high' : '') + '" href="/master/' + encodeURIComponent(name) + '/darks/' + encodeURIComponent(g.darks_number) + '">';
                html += '<div class="card-copy"><div class="address">' + escapeHtml(g.address || 'Адрес не указан') + '</div>';
                html += '<div class="number">Даркстор ' + escapeHtml(g.darks_number) + (g.priority === 'high' ? ' · высокий' : '') + '</div></div>';
                html += '<span class="count-pill">' + (g.pending || 0) + '</span></a>';
            });
            grid.innerHTML = html || '<p>Сейчас заявок нет.</p>';
        })
        .catch(function() {});
}

function showToast(message, isError) {
    var toast = document.getElementById('toast');
    if (!toast) return;
    toast.textContent = message;
    toast.className = 'toast' + (isError ? ' error' : '');
    toast.style.display = 'block';
    setTimeout(function() { toast.style.display = 'none'; }, 3000);
}

function logout(event) {
    if (event) event.preventDefault();
    localStorage.removeItem('master_login');
    localStorage.removeItem('master_name');
    window.location.href = '/logout';
}

function mountMasterChrome() {
    var name = document.body.getAttribute('data-master');
    if (!name) return;
    var page = document.body.getAttribute('data-page') || '';
    var brand = document.querySelector('.brand');
    if (brand && !brand.querySelector('.brand-out')) {
        var out = document.createElement('a');
        out.className = 'brand-out';
        out.href = '#';
        out.textContent = 'Выйти';
        out.addEventListener('click', logout);
        brand.appendChild(out);
    }
    var dock = document.querySelector('nav.dock');
    if (!dock || dock.dataset.ready === '1') return;
    var base = '/master/' + encodeURIComponent(name);
    var moreOn = page === 'plan' || page === 'history';
    function icon(path) {
        return '<span class="dock-ico"><svg viewBox="0 0 24 24" aria-hidden="true">' + path + '</svg></span>';
    }
    var icoRoute = icon('<circle cx="6" cy="6" r="2.2"/><circle cx="18" cy="18" r="2.2"/><path d="M8 7.2C12 7 14 10 16 16.2"/>');
    var icoMap = icon('<path d="M9 4.5l6 2 4-2v15l-4 2-6-2-4 2v-15l4-2z"/><path d="M9 4.5v15M15 6.5v15"/>');
    var icoBox = icon('<path d="M4 8l8-3 8 3-8 3-8-3z"/><path d="M4 8v8l8 3 8-3V8"/><path d="M12 11v8"/>');
    var icoMore = icon('<circle cx="6" cy="12" r="1.4"/><circle cx="12" cy="12" r="1.4"/><circle cx="18" cy="12" r="1.4"/>');
    dock.innerHTML = ''
        + '<a' + (page === 'route' ? ' class="on"' : '') + ' href="' + base + '">' + icoRoute + '<span>Маршрут</span></a>'
        + '<a href="/api/build_route_for_master?master=' + encodeURIComponent(name) + '">' + icoMap + '<span>Карта</span></a>'
        + '<a' + (page === 'trunk' ? ' class="on"' : '') + ' href="' + base + '/trunk">' + icoBox + '<span>Багаж</span></a>'
        + '<button type="button" class="dock-more' + (moreOn ? ' on' : '') + '">' + icoMore + '<span>Ещё</span></button>';
    var sheet = document.createElement('div');
    sheet.className = 'more-sheet';
    sheet.hidden = true;
    sheet.innerHTML = ''
        + '<a href="' + base + '/stats">Статистика</a>'
        + '<a href="' + base + '/report">Ежедневный отчёт</a>'
        + '<a href="' + base + '/supplies">Заказ расходников</a>'
        + '<a href="' + base + '/text_plan">План</a>'
        + '<a href="' + base + '/history">История</a>'
        + '<button type="button" class="sheet-out">Выйти</button>';
    document.body.appendChild(sheet);
    dock.querySelector('.dock-more').addEventListener('click', function() {
        sheet.hidden = !sheet.hidden;
    });
    sheet.querySelector('.sheet-out').addEventListener('click', logout);
    dock.dataset.ready = '1';
}

function floatSuggest(suggest) {
    if (!suggest) return;
    if (!suggest.innerHTML) {
        suggest.classList.remove('is-float');
        suggest.style.bottom = '';
        return;
    }
    suggest.classList.add('is-float');
    var view = window.visualViewport;
    var keyboard = 0;
    if (view) keyboard = Math.max(0, window.innerHeight - view.height - view.offsetTop);
    suggest.style.bottom = (keyboard + 8) + 'px';
}

// ============================================================
// КОНТАКТЫ (ТЕЛЕФОН ИЛИ ТЕЛЕГРАМ)
// ============================================================
function openContact(contact) {
    if (!contact) return;
    var trimmed = contact.trim();
    
    if (trimmed.startsWith('@')) {
        var username = trimmed.slice(1);
        window.open('https://t.me/' + username, '_blank');
        return;
    }
    
    if (trimmed.match(/[\d\(\)\-\+]/)) {
        var phone = trimmed.replace(/[^0-9+]/g, '');
        if (phone) {
            window.location.href = 'tel:' + phone;
        }
        return;
    }
    
    alert('Контакт: ' + contact);
}

// ============================================================
// ЗАКРЫТИЕ МОДАЛОК
// ============================================================
function closeModal(modalId) {
    var modal = document.getElementById(modalId);
    if (modal) modal.classList.remove('active');
}

document.addEventListener('DOMContentLoaded', function() {
    var modals = document.querySelectorAll('.modal');
    for (var i = 0; i < modals.length; i++) {
        (function(modal) {
            modal.addEventListener('click', function(e) {
                if (e.target === this) {
                    this.classList.remove('active');
                }
            });
        })(modals[i]);
    }
});

// ============================================================
// ФУНКЦИИ ДЛЯ ЭВАКУАЦИИ (ДЛЯ ВСЕХ МАСТЕРОВ)
// ============================================================

// Редактирование поля
function editField(uid, fieldId) {
    var input = document.getElementById(fieldId + '_' + uid);
    if (!input) return;
    input.readOnly = false;
    input.dataset.ok = '';
    input.classList.remove('valid');
    refreshNewBike(uid);
    input.focus();
}

function checkField(uid, fieldId) {
    var input = document.getElementById(fieldId + '_' + uid);
    if (!input) return;
    if (!input.value.trim()) {
        input.dataset.ok = '';
        input.classList.remove('valid');
        showToast('Поле пустое', true);
        refreshNewBike(uid);
        return;
    }
    input.dataset.ok = '1';
    input.readOnly = true;
    input.classList.add('valid');
    showToast('Цифры подтверждены');
    refreshNewBike(uid);
}

function refreshNewBike(uid) {
    var ready = ['oldSerial', 'oldGos', 'oldIot'].every(function(field) {
        var input = document.getElementById(field + '_' + uid);
        return input && input.dataset.ok === '1';
    });
    var group = document.getElementById('newGroup_' + uid);
    if (!group) return;
    group.querySelectorAll('input').forEach(function(input) {
        input.disabled = !ready;
    });
    var note = group.querySelector('.lock-note');
    if (note) note.hidden = ready;
    var button = document.getElementById('swapSend_' + uid);
    if (button) button.disabled = !ready || Boolean(window.swapLock && window.swapLock[uid]);
}

function refuseEvacuation(name, darks, uid) {
    if (!confirm('Закрыть заявку как выполненную? В комментарии будет «Отказ от эвакуации».')) return;
    var fd = new FormData();
    fd.append('parts', 'Отказ от эвакуации');
    sendOrQueue({
        url: '/master/' + name + '/darks/' + darks + '/done/' + uid,
        method: 'POST',
        body: formBody(fd),
        uid: uid
    });
}

// Отправка эвакуации (для всех мастеров)
function submitEvacuation(name, darksNumber, uid, gos) {
    // Проверяем поля старого велосипеда
    var oldSerial = document.getElementById('oldSerial_' + uid);
    var oldGos = document.getElementById('oldGos_' + uid);
    var oldIot = document.getElementById('oldIot_' + uid);
    
    // Проверяем поля нового велосипеда
    var newSerial = document.getElementById('newSerial_' + uid);
    var newGos = document.getElementById('newGos_' + uid);
    var newIot = document.getElementById('newIot_' + uid);
    
    // Проверка заполнения
    if (oldSerial.dataset.ok !== '1' || oldGos.dataset.ok !== '1' || oldIot.dataset.ok !== '1') {
        showToast('Сначала нажмите «Верно» на трёх полях старого велосипеда', true);
        return false;
    }
    if (!oldSerial.value.trim() || !oldGos.value.trim() || !oldIot.value.trim()) {
        showToast('Заполните все поля старого велосипеда', true);
        return false;
    }
    
    if (!newSerial.value.trim() || !newGos.value.trim() || !newIot.value.trim()) {
        showToast('❌ Заполните все поля НОВОГО велосипеда!', true);
        return false;
    }
    
    // Подтверждение
    var message = 'Отправить данные по замене велосипеда?\n\n';
    message += '📌 ЗАБРАТЬ:\n';
    message += '  Серийный: ' + oldSerial.value + '\n';
    message += '  Гос: ' + oldGos.value + '\n';
    message += '  Айот: ' + oldIot.value + '\n\n';
    message += '📌 ОТДАТЬ:\n';
    message += '  Серийный: ' + newSerial.value + '\n';
    message += '  Гос: ' + newGos.value + '\n';
    message += '  Айот: ' + newIot.value;
    
    if (!confirm(message)) return false;
    if (window.swapLock && window.swapLock[uid]) return false;
    window.swapLock = window.swapLock || {};
    window.swapLock[uid] = true;
    var button = document.getElementById('swapSend_' + uid);
    if (button) button.disabled = true;
    
    var data = {
        uid: uid,
        master: name,
        darks_number: darksNumber,
        address: (document.querySelector('#evacuationForm_' + uid + ' input[name="address"]') || {}).value || '',
        old_data: {
            serial: oldSerial.value.trim(),
            gos: oldGos.value.trim(),
            iot: oldIot.value.trim()
        },
        new_data: {
            serial: newSerial.value.trim(),
            gos: newGos.value.trim(),
            iot: newIot.value.trim()
        }
    };
    
    if (!sendOrQueue({
        url: '/master/evacuation/replace',
        method: 'POST',
        body: JSON.stringify(data),
        contentType: 'application/json',
        uid: uid
    })) {
        delete window.swapLock[uid];
        refreshNewBike(uid);
    }

    return false;
}

// ============================================================
// ОЧЕРЕДЬ НА ТЕЛЕФОНЕ
// ============================================================
var OUTBOX_KEY = 'master_outbox_v1';
var outboxFlushing = false;

function readOutbox() {
    try {
        return JSON.parse(localStorage.getItem(OUTBOX_KEY) || '[]');
    } catch (e) {
        return [];
    }
}

function writeOutbox(items) {
    localStorage.setItem(OUTBOX_KEY, JSON.stringify(items));
    renderOutboxBar();
    hideQueuedTickets();
}

function currentMaster() {
    return document.body.getAttribute('data-master') || '';
}

function masterOutbox() {
    var master = currentMaster();
    if (!master) return [];
    return readOutbox().filter(function(item) {
        return !item.master || item.master === master;
    });
}

function hideQueuedTickets() {
    var queued = new Set(masterOutbox().map(function(item) { return item.uid; }));
    document.querySelectorAll('[data-uid]').forEach(function(card) {
        if (queued.has(card.getAttribute('data-uid'))) card.style.display = 'none';
    });
}

function renderOutboxBar() {
    var items = masterOutbox();
    var bar = document.getElementById('outboxBar');
    if (!bar && !items.length) return;
    if (!bar) {
        bar = document.createElement('div');
        bar.id = 'outboxBar';
        bar.className = 'outbox-bar';
        bar.setAttribute('role', 'status');
        document.body.insertBefore(bar, document.body.firstChild);
    }
    bar.style.display = items.length ? 'block' : 'none';
    var review = items.filter(function(item) { return item.needsReview; }).length;
    var waiting = items.length - review;
    bar.textContent = items.length ? 'Сохранено на телефоне. '
        + (waiting ? 'Ждут подтверждения сервера: ' + waiting + '. ' : '')
        + (review ? 'Нужна сверка: ' + review + '.' : '') : '';
    if (items.length) {
        items.forEach(function(item) {
            if (!item.error) return;
            var detail = document.createElement('div');
            detail.style.color = item.needsReview ? '#9a1427' : '#654300';
            detail.textContent = (item.needsReview ? 'Сверка · ' : 'Повтор · ') + item.uid + ' · ' + item.error;
            bar.appendChild(detail);
        });
        var exportButton = document.createElement('button');
        exportButton.type = 'button';
        exportButton.className = 'btn btn-reset';
        exportButton.textContent = 'Показать сохранённые данные (' + items.length + ')';
        exportButton.addEventListener('click', showSavedOutbox);
        bar.append(document.createElement('br'), exportButton);
    }
}

function showSavedOutbox() {
    var items = masterOutbox().map(function(item) {
        var payload = item.body;
        if (item.contentType === 'application/json' && typeof payload === 'string') {
            try { payload = JSON.parse(payload); } catch (error) { /* Keep the original text. */ }
        }
        return { application: item.uid, endpoint: item.url, error: item.error || '', data: payload };
    });
    if (!items.length) return;
    var dialog = document.createElement('dialog');
    dialog.style.width = 'min(90vw, 40rem)';
    var title = document.createElement('h2');
    title.textContent = 'Сохранённые результаты';
    var field = document.createElement('textarea');
    field.readOnly = true;
    field.rows = 13;
    field.style.width = '100%';
    field.setAttribute('aria-label', 'Сохранённые результаты заявок');
    field.value = JSON.stringify(items, null, 2);
    var copy = document.createElement('button');
    copy.type = 'button';
    copy.textContent = 'Скопировать';
    var close = document.createElement('button');
    close.type = 'button';
    close.textContent = 'Закрыть';
    var status = document.createElement('p');
    status.setAttribute('role', 'status');
    copy.addEventListener('click', async function() {
        try {
            await navigator.clipboard.writeText(field.value);
            status.textContent = 'Скопировано. Отправьте данные руководителю в личном чате.';
        } catch (error) {
            field.focus();
            field.select();
            status.textContent = 'Скопируйте выделенный текст через меню телефона.';
        }
    });
    close.addEventListener('click', function() { dialog.close(); });
    dialog.addEventListener('close', function() { dialog.remove(); });
    dialog.append(title, field, copy, close, status);
    document.body.append(dialog);
    dialog.showModal();
}

function formBody(formData) {
    var params = new URLSearchParams();
    formData.forEach(function(value, key) { params.append(key, value); });
    return params.toString();
}

function readJsonResponse(response) {
    var type = response.headers.get('content-type') || '';
    if (type.indexOf('application/json') === -1) {
        throw new Error('not json');
    }
    return response.json();
}

async function flushOutbox() {
    if (outboxFlushing || !navigator.onLine) return;
    outboxFlushing = true;
    var attempted = new Set();
    var accepted = 0;
    try {
        while (navigator.onLine) {
            var item = masterOutbox().find(function(entry) {
                return (!entry.needsReview || !entry.reviewChecked) && !attempted.has(entry.id);
            });
            if (!item) break;
            attempted.add(item.id);
            var controller = new AbortController();
            var timeout = setTimeout(function() { controller.abort(); }, 30000);
            try {
                var opts = { method: item.method || 'POST', credentials: 'same-origin', signal: controller.signal,
                    headers: { 'X-Operation-ID': String(item.id) } };
                if (!item.receiptVersion || item.needsReview) opts.headers['X-Phone-Legacy'] = '1';
                if (item.needsReview) opts.headers['X-Phone-Review'] = '1';
                if (item.networkCode) opts.headers['X-Phone-Error'] = item.networkCode;
                if (item.body) {
                    opts.body = item.body;
                    opts.headers['Content-Type'] = item.contentType || 'application/x-www-form-urlencoded';
                }
                var target = new URL(item.url, location.href);
                if (target.origin === 'https://route-web-dzufear.waw0.amvera.tech') target.host = location.host;
                if (target.origin !== location.origin || !target.pathname.startsWith('/master/')) throw new Error('address');
                var response = await fetch(target.href, opts);
                if (response.redirected && new URL(response.url).pathname === '/login') throw new Error('login');
                if (!response.ok && response.status >= 500) throw new Error('HTTP ' + response.status);
                var data = await readJsonResponse(response);
                var pending = readOutbox();
                var saved = pending.find(function(action) { return action.id === item.id; });
                if (saved && response.ok && data && data.success === true) {
                    writeOutbox(pending.filter(function(action) { return action.id !== item.id; }));
                    accepted += 1;
                } else if (saved && data && data.error) {
                    saved.error = data.error;
                    saved.needsReview = data.needs_review === true;
                    saved.reviewChecked = saved.needsReview;
                    writeOutbox(pending);
                } else if (saved) throw new Error('HTTP ' + response.status);
            } catch (error) {
                var retry = readOutbox();
                var failed = retry.find(function(action) { return action.id === item.id; });
                if (failed) {
                    var code = controller.signal.aborted ? 'timeout' : error.message;
                    var reasons = {timeout:'Нет ответа за 30 секунд',login:'Войдите снова в этой вкладке',
                        address:'Проверьте адрес сервиса','not json':'Сервер вернул страницу вместо подтверждения'};
                    failed.networkCode = Object.hasOwn(reasons,code) || /^HTTP \d+$/.test(code) ? code : 'network';
                    failed.error = (reasons[code] || (failed.networkCode === 'network' ? 'Нет связи с сервером' : code))
                        + ' · ' + new Date().toLocaleString('ru-RU');
                    writeOutbox(retry);
                }
            } finally {
                clearTimeout(timeout);
            }
        }
    } finally {
        outboxFlushing = false;
        if (accepted) showToast(accepted === 1 ? 'Принято сервером' : 'Принято сервером: ' + accepted);
    }
}

function sendOrQueue(opts) {
    var master = currentMaster();
    if (!master) return false;
    var items = readOutbox();
    if (items.some(function(item) {
        return item.uid === opts.uid && (!item.master || item.master === master);
    })) return true;
    try {
        items.push(Object.assign({}, opts, {
            receiptVersion: 1,
            master: master,
            id: Date.now() + '-' + Math.random().toString(16).slice(2)
        }));
        writeOutbox(items);
    } catch (error) {
        showToast('Не удалось сохранить результат на телефоне. Повторите отправку.', true);
        return false;
    }
    showToast('Сохранено на телефоне');
    flushOutbox();
    return true;
}

function togglePanel(uid) {
    var panel = document.getElementById('panel-' + uid);
    var more = document.getElementById('more-' + uid);
    var card = document.getElementById('ticket-' + uid);
    var button = card ? card.querySelector('.fast-btns .fast-ok') : null;
    if (more) {
        more.hidden = true;
        more.classList.remove('is-open');
    }
    if (!panel) return;
    panel.hidden = !panel.hidden;
    if (button) button.classList.toggle('is-open', !panel.hidden);
    if (!panel.hidden) {
        renderPartList(panel);
        var input = panel.querySelector('.part-query, input[name="parts"], textarea');
        if (input) {
            input.focus();
            holdField(input);
        }
    }
}

function holdField(input) {
    if (!input) return;
    setTimeout(function() {
        if (document.activeElement !== input) return;
        var view = window.visualViewport;
        var height = view ? view.height : window.innerHeight;
        var top = view ? view.offsetTop : 0;
        var rect = input.getBoundingClientRect();
        var visibleBottom = top + height - 12;
        if (rect.bottom <= visibleBottom && rect.top >= top + 8) return;
        window.scrollBy(0, rect.top - (top + height * 0.28));
    }, 320);
}

function toggleMore(uid) {
    var panel = document.getElementById('panel-' + uid);
    var more = document.getElementById('more-' + uid);
    if (panel) panel.hidden = true;
    if (!more) return;
    more.hidden = !more.hidden;
    more.classList.toggle('is-open', !more.hidden);
}

document.addEventListener('DOMContentLoaded', function() {
    mountMasterChrome();
    renderOutboxBar();
    hideQueuedTickets();
    flushOutbox();
    refreshMasterHome();
    if ('serviceWorker' in navigator) {
        navigator.serviceWorker.register('/sw.js').catch(function() {});
    }
    if (navigator.onLine) {
        document.querySelectorAll('a.darks-card').forEach(function(link) {
            fetch(link.href, { credentials: 'same-origin' }).catch(function() {});
        });
    }
});
document.addEventListener('visibilitychange', function() {
    if (!document.hidden) {
        flushOutbox();
        refreshMasterHome();
    }
});
setInterval(refreshMasterHome, 20000);
window.addEventListener('pageshow', function(event) {
    var nav = performance.getEntriesByType && performance.getEntriesByType('navigation')[0];
    var back = event.persisted || (nav && nav.type === 'back_forward');
    if (!back) {
        sessionStorage.removeItem('route_reload');
        return;
    }
    if (sessionStorage.getItem('route_reload') === '1') {
        sessionStorage.removeItem('route_reload');
        return;
    }
    sessionStorage.setItem('route_reload', '1');
    location.reload();
});
if (window.visualViewport) {
    window.visualViewport.addEventListener('resize', function() {
        document.querySelectorAll('.part-suggest.is-float').forEach(floatSuggest);
    });
}
window.addEventListener('online', flushOutbox);
window.addEventListener('storage', function(event) {
    if (event.key === OUTBOX_KEY) {
        renderOutboxBar();
        hideQueuedTickets();
    }
});
setInterval(flushOutbox, 20000);

// ============================================================
// ФУНКЦИИ ДЛЯ ТРАНЗИТА (ЗАКРЫВАЕТ ВСЕ ЗАЯВКИ С ОДНИМ ГОСНОМЕРОМ)
// ============================================================

function transitCloseTicket(form, action) {
    var parts = form.querySelector('input[name="parts"]');
    if (!parts.value.trim()) {
        alert('Укажите запчасти!');
        return false;
    }
    
    var uid = form.action.split('/').pop();
    
    if (!confirm('Закрыть ВСЕ заявки на этот велосипед?')) {
        return false;
    }
    var fd = new FormData(form);
    sendOrQueue({
        url: form.action,
        method: 'POST',
        body: formBody(fd),
        uid: uid
    });
    return false;
}

// ============================================================
// АКБ И ЗАРЯДКИ
// ============================================================

function openTakenModal(name, darks, uid) {
    var modal = document.getElementById('takenModal');
    if (!modal) return;
    
    var form = document.getElementById('takenForm');
    var input = document.getElementById('takenInput');
    input.value = '';
    
    form.onsubmit = function(e) {
        e.preventDefault();
        var count = parseInt(input.value);
        if (!count || count <= 0) {
            alert('Укажите количество больше 0!');
            return false;
        }
        
        var fd = new FormData();
        fd.append('parts', count);
        sendOrQueue({
            url: '/master/' + name + '/darks/' + darks + '/taken_no_replace/' + uid,
            method: 'POST',
            body: formBody(fd),
            uid: uid + count + ' шт. без замены'
        });
        closeModal('takenModal');
        return false;
    };
    
    modal.classList.add('active');
}

function openReplaceNoModal(name, darks, uid) {
    var modal = document.getElementById('replaceNoModal');
    if (!modal) return;
    
    var form = document.getElementById('replaceNoForm');
    var textarea = document.getElementById('replaceNoInput');
    textarea.value = '';
    
    form.onsubmit = function(e) {
        e.preventDefault();
        
        var fd = new FormData();
        fd.append('reason', textarea.value || 'Куратор не предоставил');
        sendOrQueue({
            url: '/master/' + name + '/darks/' + darks + '/replace_no/' + uid,
            method: 'POST',
            body: formBody(fd),
            uid: uid
        });
        closeModal('replaceNoModal');
        return false;
    };
    
    modal.classList.add('active');
}

// ============================================================
// СТАНДАРТНЫЕ ФУНКЦИИ (велосипеды)
// ============================================================

function validateQuantity(form) {
    var input = form.querySelector('input[name="parts"]');
    if (parseInt(input.value) <= 0) {
        alert('Укажите количество больше 0!');
        return false;
    }
    return true;
}

function closeTicketInstant(name, darks, uid, action) {
    if (!confirm('Велосипеда нет на месте? Заявка останется у руководителя, таймер начнётся заново.')) return;
    sendOrQueue({
        url: '/master/' + name + '/darks/' + darks + '/' + action + '/' + uid,
        method: 'GET',
        uid: uid
    });
    return false;
}

var trunkCache = null;
var trunkName = '';
var partsCatalog = null;
var partStockNames = {};
var partDefaultQuantities = {};

function renderPartList(panel) {
    var box = panel.querySelector('.part-list');
    if (!box || box.dataset.ready === '1') return;
    var name = panel.dataset.master || box.dataset.master || '';
    var paint = function() {
        var stock = trunkCache || [];
        box.dataset.stock = JSON.stringify(stock);
        box.dataset.catalog = JSON.stringify(partsCatalog || []);
        box.innerHTML = '<div class="part-field"><input class="part-query" type="text" placeholder="Запчасть или слово нет" autocomplete="off" enterkeyhint="done"><div class="part-suggest"></div></div><div class="part-chosen"></div>';
        box.querySelector('.part-query').addEventListener('input', function(event) {
            showPartMatches(box, event.target.value);
        });
        box.querySelector('.part-query').addEventListener('focus', function(event) {
            holdField(event.target);
        });
        box.dataset.ready = '1';
    };
    var left = 2;
    var step = function() {
        left -= 1;
        if (left <= 0) paint();
    };
    if (partsCatalog) {
        step();
    } else {
        fetch('/api/parts_catalog', {cache: 'no-store'})
            .then(function(response) { return response.json(); })
            .then(function(data) {
                partsCatalog = data.parts || [];
                partStockNames = data.stock_names || {};
                partDefaultQuantities = data.default_quantities || {};
            })
            .catch(function() { partsCatalog = partsCatalog || []; })
            .then(step);
    }
    if (trunkCache && trunkName === name) {
        step();
    } else {
        fetch('/api/master/' + encodeURIComponent(name) + '/trunk')
            .then(function(response) { return response.json(); })
            .then(function(data) {
                trunkCache = data.parts || [];
                trunkName = name;
            })
            .catch(function() { trunkCache = trunkCache || []; })
            .then(step);
    }
}

function partKey(value) {
    return String(value || '').toLowerCase().replace(/ё/g, 'е');
}

function showPartMatches(box, query) {
    var suggest = box.querySelector('.part-suggest');
    if (!suggest) return;
    var stock = [];
    var catalog = [];
    try { stock = JSON.parse(box.dataset.stock || '[]'); } catch (e) { stock = []; }
    try { catalog = JSON.parse(box.dataset.catalog || '[]'); } catch (e) { catalog = []; }
    var have = {};
    stock.forEach(function(item) { have[item.name] = item.qty || 0; });
    var q = partKey(query).trim();
    if (q === 'нет') {
        suggest.innerHTML = '<div class="part-miss">Запчасти не использовал. Нажмите «Отправить».</div>';
        var send = box.closest('form');
        var button = send && send.querySelector('button[type="submit"]');
        if (button && button.scrollIntoView) button.scrollIntoView({block: 'nearest'});
        return;
    }
    if (q.length < 2) {
        suggest.innerHTML = '';
        return;
    }
    var hits = catalog.filter(function(name) { return partKey(name).indexOf(q) !== -1; });
    if (!hits.length) {
        suggest.innerHTML = '<div class="part-miss">Такой запчасти нет в списке</div>';
        return;
    }
    suggest.innerHTML = hits.slice(0, 8).map(function(name) {
        var qty = have[partStockNames[name] || name] || 0;
        var hint = qty ? ' · в багаже ' + qty : '';
        return '<button type="button" class="part-hit" data-name="' + name.replace(/"/g, '') + '">' + name + hint + '</button>';
    }).join('');
    suggest.querySelectorAll('.part-hit').forEach(function(button) {
        button.addEventListener('click', function() {
            addPartChip(box, button.getAttribute('data-name'));
        });
    });
}

function addPartChip(box, name) {
    var chosen = box.querySelector('.part-chosen');
    if (!chosen || chosen.querySelector('[data-name="' + name.replace(/"/g, '') + '"]')) {
        var query = box.querySelector('.part-query');
        if (query) query.value = '';
        var suggest = box.querySelector('.part-suggest');
        if (suggest) suggest.innerHTML = '';
        return;
    }
    var chip = document.createElement('div');
    chip.className = 'part-chip';
    chip.setAttribute('data-name', name);
    chip.innerHTML = '<span></span><input type="number" min="1"><button type="button">убрать</button>';
    chip.querySelector('span').textContent = name;
    chip.querySelector('input').value = partDefaultQuantities[name] || 1;
    chip.querySelector('button').addEventListener('click', function() { chip.remove(); });
    chosen.appendChild(chip);
    var query = box.querySelector('.part-query');
    if (query) {
        query.value = '';
        query.focus();
    }
    var suggest = box.querySelector('.part-suggest');
    if (suggest) {
        suggest.innerHTML = '';
    }
}

function closeTicket(form) {
    var hidden = form.querySelector('[name="parts_json"]');
    var comment = form.querySelector('[name="comment"]');
    var parts = form.querySelector('[name="parts"]');
    if (hidden) {
        var chosen = [];
        form.querySelectorAll('.part-chip').forEach(function(chip) {
            var qtyInput = chip.querySelector('input[type="number"]');
            var qty = parseInt(qtyInput.value, 10) || 1;
            if (qty < 1) qty = 1;
            chosen.push({name: chip.getAttribute('data-name'), qty: qty});
        });
        if (!chosen.length) {
            var typed = '';
            var query = form.querySelector('.part-query');
            if (query) typed = query.value.trim().toLowerCase();
            if (typed !== 'нет') {
                alert('Выберите запчасть или напишите «нет»');
                return false;
            }
        }
        hidden.value = JSON.stringify(chosen);
    } else if (!parts || !String(parts.value).trim()) {
        alert('Напишите, что сделали');
        return false;
    } else if (parts.type === 'number' && parseInt(parts.value, 10) <= 0) {
        alert('Укажите количество больше 0');
        return false;
    }
    var uid = form.action.split('/').filter(Boolean).pop();
    var fd = new FormData(form);
    if (hidden && hidden.value === '[]') {
        var typedNo = '';
        var queryNo = form.querySelector('.part-query');
        if (queryNo) typedNo = queryNo.value.trim().toLowerCase();
        if (typedNo === 'нет') fd.set('parts', 'нет');
    }
    sendOrQueue({
        url: form.action,
        method: 'POST',
        body: formBody(fd),
        uid: uid
    });
    return false;
}

function openModal(name, darks, uid, type, title) {
    var modal = document.getElementById('reasonModal');
    if (!modal) return;
    document.getElementById('modalTitle').textContent = title;
    var form = document.getElementById('reasonForm');
    var textarea = document.getElementById('reasonInput');
    textarea.value = '';
    
    if (type === 'evacuation') {
        textarea.placeholder = 'Укажите причину эвакуации...';
        form.onsubmit = function(e) {
            e.preventDefault();
            var reason = textarea.value;
            if (!reason.trim()) {
                alert('Укажите причину эвакуации!');
                return false;
            }
            var fd = new FormData();
            fd.append('reason', reason);
            sendOrQueue({
                url: '/master/' + name + '/darks/' + darks + '/evacuation/' + uid,
                method: 'POST',
                body: formBody(fd),
                uid: uid
            });
            closeModal('reasonModal');
            return false;
        };
    }
    if (type === 'redo') {
        textarea.placeholder = 'Почему не сделано';
        form.onsubmit = function(e) {
            e.preventDefault();
            var reason = textarea.value;
            if (!reason.trim()) {
                alert('Напишите, почему не сделано');
                return false;
            }
            var fd = new FormData();
            fd.append('reason', reason);
            sendOrQueue({
                url: '/master/' + name + '/darks/' + darks + '/redo/' + uid,
                method: 'POST',
                body: formBody(fd),
                uid: uid
            });
            closeModal('reasonModal');
            return false;
        };
    }
    
    form.action = '/master/' + name + '/darks/' + darks + '/' + type + '/' + uid;
    modal.classList.add('active');
}

function postTransit(url, body, uid) {
    sendOrQueue({
        url: url,
        method: 'POST',
        body: JSON.stringify(body),
        contentType: 'application/json',
        uid: uid
    });
}

function submitSupply(name, uid) {
    var input = document.getElementById('supplyQty_' + uid);
    var qty = parseInt(input && input.value, 10);
    if (!qty || qty < 1) {
        showToast('Укажите количество велосипедов', true);
        return;
    }
    if (!confirm('Поставка: ' + qty + ' вело. АКБ запишутся как ' + (qty * 2) + '.')) return;
    postTransit('/master/' + encodeURIComponent(name) + '/supply/' + encodeURIComponent(uid), { qty: qty }, uid);
}

function buildPickupSlots(uid) {
    var qtyInput = document.getElementById('pickupQty_' + uid);
    var qty = parseInt(qtyInput && qtyInput.value, 10);
    if (!qty || qty < 1 || qty > 80) {
        showToast('Укажите, сколько велосипедов забираете', true);
        return;
    }
    var box = document.getElementById('pickupSlots_' + uid);
    var body = document.getElementById('pickupBody_' + uid);
    if (!box || !body) return;
    var html = '';
    for (var i = 0; i < qty; i++) {
        html += '<div class="field-group" id="pickupSlot_' + uid + '_' + i + '">';
        html += '<div class="row"><label>Велосипед ' + (i + 1) + '. Госномер или IoT</label>';
        html += '<input type="text" class="pickup-token" placeholder="ре123р или 0301">';
        html += '<div class="tool-row"><button type="button" class="btn-icon" onclick="confirmPickupSlot(\'' + uid + '\',' + i + ')">Верно</button></div>';
        html += '<div class="pickup-edit" hidden>';
        html += '<label>Серийный номер</label><input type="text" class="pickup-frame">';
        html += '<label>Госномер</label><input type="text" class="pickup-gos">';
        html += '<label>IoT</label><input type="text" class="pickup-iot">';
        html += '</div>';
        html += '<div class="slot-note"></div></div></div>';
    }
    box.innerHTML = html;
    body.hidden = false;
}

function confirmPickupSlot(uid, index) {
    var slot = document.getElementById('pickupSlot_' + uid + '_' + index);
    if (!slot) return;
    var input = slot.querySelector('.pickup-token');
    var note = slot.querySelector('.slot-note');
    var token = (input.value || '').trim();
    if (token.length < 3) {
        showToast('Введите госномер или IoT', true);
        return;
    }
    var card = document.getElementById('ticket-' + uid);
    var darks = card ? (card.getAttribute('data-darks') || '') : '';
    fetch('/api/transit_bike?q=' + encodeURIComponent(token) + '&darks=' + encodeURIComponent(darks), { credentials: 'same-origin' })
        .then(readJsonResponse)
        .then(function(data) {
            if (!data.success) {
                showToast(data.error || 'Не нашёл', true);
                return;
            }
            var bike = data.bike || {};
            var gos = String(bike.gos || '').trim();
            var same = false;
            document.querySelectorAll('#pickupSlots_' + uid + ' .field-group').forEach(function(other) {
                if (other === slot) return;
                if (other.getAttribute('data-ok') === '1' && gos && other.getAttribute('data-gos') === gos) same = true;
            });
            if (same) {
                showToast('Этот госномер уже есть в этом вывозе', true);
                return;
            }
            slot.setAttribute('data-ok', '1');
            slot.setAttribute('data-frame', bike.frame || '');
            slot.setAttribute('data-gos', gos);
            slot.setAttribute('data-iot', bike.iot || '');
            slot.setAttribute('data-home', bike.darks || '');
            input.value = [bike.frame, gos, bike.iot].filter(Boolean).join(' · ');
            input.readOnly = true;
            input.hidden = true;
            var edit = slot.querySelector('.pickup-edit');
            if (edit) edit.hidden = false;
            var frameInput = slot.querySelector('.pickup-frame');
            var gosInput = slot.querySelector('.pickup-gos');
            var iotInput = slot.querySelector('.pickup-iot');
            if (frameInput) frameInput.value = bike.frame || '';
            if (gosInput) gosInput.value = gos;
            if (iotInput) iotInput.value = bike.iot || '';
            var button = slot.querySelector('.btn-icon');
            if (button) {
                button.textContent = 'Искать заново';
                button.onclick = function() { resetPickupSlot(uid, index); };
            }
            note.className = data.warning ? 'slot-warn' : 'slot-ok';
            note.textContent = data.warning || 'Сверено. Номера можно поправить';
        })
        .catch(function() {
            showToast('База не открылась', true);
        });
}

function resetPickupSlot(uid, index) {
    var slot = document.getElementById('pickupSlot_' + uid + '_' + index);
    if (!slot) return;
    slot.removeAttribute('data-ok');
    var input = slot.querySelector('.pickup-token');
    if (input) {
        input.hidden = false;
        input.readOnly = false;
        input.value = '';
        input.focus();
    }
    var edit = slot.querySelector('.pickup-edit');
    if (edit) edit.hidden = true;
    ['pickup-frame', 'pickup-gos', 'pickup-iot'].forEach(function(name) {
        var field = slot.querySelector('.' + name);
        if (field) field.value = '';
    });
    var note = slot.querySelector('.slot-note');
    if (note) note.textContent = '';
    var button = slot.querySelector('.btn-icon');
    if (button) {
        button.textContent = 'Верно';
        button.onclick = function() { confirmPickupSlot(uid, index); };
    }
}

function submitPickup(name, uid) {
    var slots = document.querySelectorAll('#pickupSlots_' + uid + ' .field-group');
    if (!slots.length) {
        showToast('Сначала укажите количество и нажмите «Дальше»', true);
        return;
    }
    var bikes = [];
    var seen = {};
    for (var i = 0; i < slots.length; i++) {
        if (slots[i].getAttribute('data-ok') !== '1') {
            showToast('Нажмите «Верно» на каждом велосипеде', true);
            return;
        }
        var frameInput = slots[i].querySelector('.pickup-frame');
        var gosInput = slots[i].querySelector('.pickup-gos');
        var iotInput = slots[i].querySelector('.pickup-iot');
        var frame = frameInput ? frameInput.value.trim() : (slots[i].getAttribute('data-frame') || '');
        var gos = gosInput ? gosInput.value.trim() : (slots[i].getAttribute('data-gos') || '');
        var iot = iotInput ? iotInput.value.trim() : (slots[i].getAttribute('data-iot') || '');
        if (!frame || !gos || !iot) {
            showToast('У велосипеда ' + (i + 1) + ' заполните серийный номер, госномер и IoT', true);
            return;
        }
        if (seen[gos]) {
            showToast('Госномер ' + gos + ' указан дважды', true);
            return;
        }
        seen[gos] = true;
        bikes.push({
            frame: frame,
            gos: gos,
            iot: iot,
            darks: slots[i].getAttribute('data-home') || ''
        });
    }
    var akbInput = document.getElementById('pickupAkb_' + uid);
    var akbText = akbInput ? String(akbInput.value).trim() : '';
    if (akbText === '' || isNaN(parseInt(akbText, 10)) || parseInt(akbText, 10) < 0) {
        showToast('Укажите количество АКБ. Если нет ни одной, напишите 0', true);
        return;
    }
    var akb = parseInt(akbText, 10);
    if (!confirm('Вывоз: ' + bikes.length + ' вело, АКБ ' + akb + '.')) return;
    postTransit('/master/' + encodeURIComponent(name) + '/pickup/' + encodeURIComponent(uid), { bikes: bikes, akb: akb }, uid);
}

function submitGai(name, uid) {
    var frame = (document.getElementById('gaiFrame_' + uid).value || '').trim();
    var gos = (document.getElementById('gaiGos_' + uid).value || '').trim();
    var iot = (document.getElementById('gaiIot_' + uid).value || '').trim();
    if (!frame || !gos || !iot) {
        showToast('Введите номер рамы, госномер и IoT', true);
        return;
    }
    if (!confirm('Отдать велосипед ' + gos + '? Старый в ГАИ подтверждать не нужно.')) return;
    postTransit('/master/' + encodeURIComponent(name) + '/gai/' + encodeURIComponent(uid), { serial: frame, gos: gos, iot: iot }, uid);
}
