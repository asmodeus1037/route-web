(() => {
    const links = [...document.querySelectorAll('[data-alert]')];
    if (!links.length) return;
    const names = {iot:'Замены IoT',disposal:'Утилизация',supplies:'Расходники'};
    async function check() {
        if (document.hidden) return;
        try {
            const r = await fetch('/shop/alerts', {cache:'no-store'});
            if (!r.ok || r.redirected) return;
            const data = await r.json();
            for (const link of links) {
                const key = link.dataset.alert;
                const count = data[key];
                link.style.display = count || link.dataset.always ? 'inline-flex' : 'none';
                link.hidden = !count && !link.dataset.always;
                link.textContent = names[key] + ' · ' + count;
                link.style.background = count ? '#ffe4df' : '';
                link.style.color = count ? '#981b12' : '';
            }
        } catch { /* Leave the last successful counts visible. */ }
    }
    check();
    setInterval(check,30000);
    document.addEventListener('visibilitychange',check);
})();
