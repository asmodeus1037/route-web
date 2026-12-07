from datetime import datetime


WAIT_SECONDS = 4 * 60 * 60


def track_routes(store, day, now, assigned, changes=None):
    """Track assignment changes without treating a completed job as an unassignment."""
    days = store.setdefault('days', {})
    current = days.get(day)
    if current is None:
        current = {'masters': {
            name: {'changed': now, 'tickets': dict(tickets)}
            for name, tickets in assigned.items() if tickets
        }}
        days[day] = current
    plans = []
    for candidate_day, entry in days.items():
        for master, candidate in entry['masters'].items():
            if candidate.get('frozen') or not candidate['tickets'] or now - candidate['changed'] < WAIT_SECONDS:
                continue
            candidate['frozen'] = True
            plans.append({'master': master, 'date': candidate_day, 'tickets': list(candidate['tickets'].values()),
                          'source': 'automatic'})
    if changes:
        masters = current['masters']
        for uid, owner, ticket in changes:
            for name, candidate in masters.items():
                if name != owner and not candidate.get('frozen') and uid in candidate['tickets']:
                    candidate['tickets'].pop(uid)
                    candidate['changed'] = now
            if owner:
                candidate = masters.setdefault(owner, {'changed': now, 'tickets': {}})
                if not candidate.get('frozen') and uid not in candidate['tickets']:
                    candidate['tickets'][uid] = ticket
                    candidate['changed'] = now
    for key in list(days):
        if (datetime.fromisoformat(day) - datetime.fromisoformat(key)).days > 3:
            del days[key]
    return plans
