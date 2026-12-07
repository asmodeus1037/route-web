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
        var text = statusText(cell, info);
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
        detail.textContent = info.name + ' · ' + info.date.split('-').reverse().join('.') + ' · ' + description(selected, info);
    }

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
            reportStatus.textContent = reportsVerified ? '' : 'Архив отчётов недоступен. Показаны подтверждённые записи.';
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
        cell.addEventListener('click', function () { select(cell); loadActivity(cell); });
    });
    setTeam(schedule.dataset.team);
    var today = grid.querySelector('thead .current');
    if (today && today.offsetLeft + today.offsetWidth > grid.clientWidth) {
        grid.scrollLeft = today.offsetLeft - grid.querySelector('.name').offsetWidth - 8;
    }
})();
