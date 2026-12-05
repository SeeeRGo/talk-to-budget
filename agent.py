"""Interprets Russian questions and calculates answers from payment records."""
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

TZ = ZoneInfo('Europe/Samara')
STATUS = {'succeeded': 'Успешные', 'canceled': 'Отменённые',
          'pending': 'В ожидании', 'waiting_for_capture': 'Ожидают подтверждения'}
METHOD = {'bank_card': 'Банковская карта', 'sbp': 'СБП', 'yoo_money': 'ЮMoney',
          'sberbank': 'SberPay', 'tinkoff_bank': 'T-Pay', 'mir_pay': 'Mir Pay'}
DAYS = 'Пн Вт Ср Чт Пт Сб Вс'.split()
def money(total, currency):
    return f'{total:,.2f}'.replace(',', ' ').replace('.', ',') + (' ₽' if currency == 'RUB' else f' {currency}')


def date_bounds(start, end):
    lo = datetime.combine(start, time.min, TZ)
    hi = datetime.combine(end, time(23, 59, 59, 999000), TZ)
    return tuple(t.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z') for t in (lo, hi))


def analyze(client, p):
    kind, mode = p['kind'], p['mode']
    label = 'Возвраты' if kind == 'refund' else 'Платежи'
    if p['id']:
        tool = f'get_{kind}'
        row = client.call(tool, {'id': p['id']})
        amount = row['amount']
        return f'{label} · {row["id"]}\n{money(Decimal(amount["value"]), amount["currency"])} · {STATUS.get(row["status"], row["status"])}', [tool], []
    tool = f'get_{kind}s_list'
    start, end = date.fromisoformat(p['start']), date.fromisoformat(p['end'])

    def fetch(first, last):
        lo, hi = date_bounds(first, last)
        return [r for r in client.history(tool, lo, hi)
                if (not p['status'] or r['status'] == p['status'])
                and (not p['method'] or r.get('payment_method') == p['method'])]

    rows = fetch(start, end)
    caption = f'{label} за {start:%d.%m.%Y} — {end:%d.%m.%Y}'
    filters = [STATUS.get(p['status']), METHOD.get(p['method'])]
    if any(filters):
        caption += ' · ' + ', '.join(filter(None, filters))
    metrics = []

    def totals(records):
        pool = defaultdict(list)
        for r in records:
            if r['status'] == 'succeeded':
                a = r['amount']
                pool[a['currency']].append(Decimal(a['value']))
        return pool

    sums = totals(rows)
    if mode == 'compare':
        span = end - start + timedelta(days=1)
        old = fetch(start - span, start - timedelta(days=1))
        previous = totals(old)
        lines = [f'Операций · {len(old)} → {len(rows)}']
        for cur in sorted(sums.keys() | previous.keys()):
            before, after = sum(previous[cur]), sum(sums[cur])
            lines.append(f'{money(before, cur)} → {money(after, cur)} · изменение {money(after - before, cur)}')
        return '\n'.join([caption, f'Предыдущий период · {start - span:%d.%m.%Y} — {start - timedelta(days=1):%d.%m.%Y}', *lines]), [tool], []
    if not rows:
        return caption + '\nОпераций по этому запросу нет.', [tool], []
    if mode in {'list', 'largest'}:
        if mode == 'largest':
            top = []
            for cur in sorted(sums):
                matches = [r for r in rows if r['status'] == 'succeeded' and r['amount']['currency'] == cur]
                top.extend(sorted(matches, key=lambda r: Decimal(r['amount']['value']), reverse=True)[:3])
        else:
            top = sorted(rows, key=lambda r: r.get('created_at', ''), reverse=True)[:5]
        lines = [f'{money(Decimal(r["amount"]["value"]), r["amount"]["currency"])} · {STATUS.get(r["status"], r["status"])} · {r["id"]}' for r in top]
        return '\n'.join([caption, *(lines or ['Успешных операций нет.'])]), [tool], []
    if mode == 'pattern':
        timestamps = [datetime.fromisoformat(r['created_at'].replace('Z', '+00:00')).astimezone(TZ) for r in rows if r.get('created_at')]
        if not timestamps:
            return caption + '\nВ ответе ЮKassa нет времени создания операций.', [tool], []
        hours = Counter(x.hour for x in timestamps)
        weekdays = Counter(x.weekday() for x in timestamps)
        metrics = [[f'{h:02d}:00', hours[h]] for h in range(24)]
        peaks = ', '.join(f'{h:02d}:00 ({count})' for h, count in sorted(hours.items()) if count == max(hours.values()))
        peak_days = ', '.join(DAYS[d] for d, count in sorted(weekdays.items()) if count == max(weekdays.values()))
        return f'{caption}\nПиковые часы по числу операций · {peaks}\nДни с наибольшим числом операций · {peak_days}\nОпераций с указанным временем · {len(timestamps)}', [tool], metrics
    if mode in {'statuses', 'methods'}:
        if mode == 'methods':
            counts = Counter(METHOD.get(r.get('payment_method'), r.get('payment_method') or 'Способ не указан') for r in rows)
        else:
            counts = Counter(STATUS.get(r['status'], r['status']) for r in rows)
        metrics = [list(pair) for pair in counts.most_common()]
        lines = [f'{name} · {n} из {len(rows)} ({n / len(rows):.1%})' for name, n in metrics]
        return '\n'.join([caption, *lines]), [tool], metrics
    lines = [f'Операций · {len(rows)}', f'Успешных · {sum(map(len, sums.values()))}']
    for cur, values in sorted(sums.items()):
        if mode == 'average':
            lines.append(f'Средняя сумма успешной операции · {money(sum(values) / len(values), cur)}')
        else:
            lines.append(f'Сумма успешных операций · {money(sum(values), cur)}')
    return '\n'.join([caption, *lines]), [tool], []
