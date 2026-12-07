(function () {
    const demo = document.querySelector('[data-battery-demo]');
    const state = demo.querySelector('#battery-state');
    const historyList = demo.querySelector('#battery-history');
    const empty = demo.querySelector('#battery-empty');
    const reset = demo.querySelector('#battery-reset');
    const actions = Array.from(demo.querySelectorAll('[data-action]'));
    const labels = {
        received: 'Принята',
        repair: 'В ремонте',
        waiting: 'Ждёт запчасть',
        ready: 'Готова'
    };
    const storageKey = 'route-web-battery-nfc-demo-v1';
    let events = [];

    try {
        const saved = JSON.parse(localStorage.getItem(storageKey) || '[]');
        if (Array.isArray(saved)) events = saved.filter(event => event &&
            Object.prototype.hasOwnProperty.call(labels, event.status) && Number.isFinite(event.at)).slice(0, 20);
    } catch (error) {
        // The demo also works for the current page if browser storage is disabled.
    }

    function render() {
        const current = events.length ? events[0].status : '';
        state.dataset.status = current || '';
        state.textContent = current ? labels[current] : 'Ждёт приёмки';
        empty.hidden = events.length > 0;
        historyList.hidden = reset.hidden = !events.length;
        historyList.replaceChildren();
        for (const event of events) {
            const row = document.createElement('li');
            const time = document.createElement('time');
            time.dateTime = new Date(event.at).toISOString();
            time.textContent = new Date(event.at).toLocaleString('ru-RU', {
                day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'
            });
            row.append(labels[event.status] + ' · ', time);
            historyList.append(row);
        }
        actions.forEach(button => { button.disabled = button.dataset.action === current; });
    }

    function save() {
        try {
            localStorage.setItem(storageKey, JSON.stringify(events));
        } catch (error) {
            demo.querySelector('#battery-storage').textContent = 'История сохраняется до закрытия страницы.';
        }
        render();
    }

    for (const button of actions) {
        button.addEventListener('click', () => {
            events = [{status: button.dataset.action, at: Date.now()}, ...events].slice(0, 20);
            save();
        });
    }
    reset.addEventListener('click', () => {
        events = [];
        save();
    });
    render();
})();
