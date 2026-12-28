(() => {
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
        return ['view', 'tool'].every(key => url.searchParams.get(key) === current.searchParams.get(key));
    }) || links.find(link => link.pathname === current.pathname);
    if (active) {
        active.setAttribute('aria-current', 'page');
        active.closest('details').open = true;
    }
    async function refreshCounts() {
        if (document.hidden) return;
        try {
            const response = await fetch('/admin/control/counts', {cache: 'no-store'});
            if (!response.ok || response.redirected) return;
            const counts = await response.json();
            for (const badge of shell.querySelectorAll('[data-vb-count]')) {
                badge.textContent = counts[badge.dataset.vbCount];
            }
        } catch {
            // Keep the last confirmed counts during a connection loss.
        }
    }
    setInterval(refreshCounts, 60000);
    document.addEventListener('visibilitychange', refreshCounts);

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
