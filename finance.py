"""Operational summaries and reproducible explanations of turnover changes."""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from agent import STATUS, TZ, date_bounds, money

PAYMENTS = 'get_payments_list'
REFUNDS = 'get_refunds_list'


def successful(rows):
    amounts = defaultdict(list)
    for row in rows:
        if row['status'] == 'succeeded':
            amount = row['amount']
            amounts[amount['currency']].append(Decimal(amount['value']))
    return amounts


def finance_answer(client, query, evidence=None):
    start, end = (date.fromisoformat(query[key]) for key in ('start', 'end'))
    tools = [PAYMENTS]
    now = datetime.now(TZ)
    matched_clock = query.get('same_time') and end == now.date()
    def bounds(first, last):
        lo, hi = date_bounds(first, last)
        if matched_clock:
            hi = datetime.combine(last, now.timetz()).astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        return lo, hi
    rows = client.history(PAYMENTS, *bounds(start, end))
    heading = f'{start:%d.%m.%Y} — {end:%d.%m.%Y} · Самара'
    mode = query['finance']
    if mode == 'waiting':
        now = datetime.now(TZ)
        threshold = timedelta(hours=query['min_hours'])
        waiting = []
        missing = 0
        for row in rows:
            if row['status'] != 'pending':
                continue
            if not row.get('created_at'):
                missing += 1
                continue
            stamp = datetime.fromisoformat(row['created_at'].replace('Z', '+00:00'))
            if now - stamp >= threshold:
                waiting.append((stamp, row))
        label = f'В ожидании от {query["min_hours"]} ч' if threshold else 'В ожидании'
        lines = [heading, f'{label} · {len(waiting)}']
        if waiting:
            lines.append('Самые давние платежи:')
        for stamp, row in sorted(waiting, key=lambda entry: entry[0])[:5]:
            amount = row['amount']
            age = int((now - stamp).total_seconds() // 3600)
            lines.append(f'{max(0, age)} ч · {money(Decimal(amount["value"]), amount["currency"])} · {row["id"]}')
        if missing:
            lines.append(f'Без даты создания · {missing}')
        return '\n'.join(lines), tools, []

    current = successful(rows)
    if mode == 'drivers':
        previous_start = start - (end - start + timedelta(days=1))
        previous_end = start - timedelta(days=1)
        old_rows = client.history(PAYMENTS, *bounds(previous_start, previous_end))
        old = successful(old_rows)
        lines = [heading, f'Предыдущий период · {previous_start:%d.%m.%Y} — {previous_end:%d.%m.%Y}']
        trim = query['trim']
        if matched_clock:
            lines.append(f'Последний день обоих периодов ограничен временем {now:%H:%M} по Самаре.')
        if trim:
            lines.append(f'Исключены до {trim} крупнейших оплат в каждой валюте и каждом периоде.')
        removed = [[], []]
        headline = ''

        def partition(records, currency):
            paid = [row for row in records if row['status'] == 'succeeded'
                    and row['amount']['currency'] == currency]
            ranked = sorted(paid, key=lambda row: (-Decimal(row['amount']['value']), row['id']))
            return ranked[:trim], [Decimal(row['amount']['value']) for row in ranked[trim:]]

        for currency in sorted(current.keys() | old.keys()):
            old_excluded, before = partition(old_rows, currency)
            new_excluded, after = partition(rows, currency)
            removed[0].extend(old_excluded)
            removed[1].extend(new_excluded)
            delta = sum(after) - sum(before)
            lines.append(f'{currency} · успешных оплат {len(before)} → {len(after)} · изменение оборота {money(delta, currency)}')
            if not before or not after:
                lines.append('Для разложения нужны успешные оплаты в обоих периодах.')
                continue
            first_avg = sum(before) / len(before)
            last_avg = sum(after) / len(after)
            volume = ((len(after) - len(before)) * (first_avg + last_avg) / 2).quantize(Decimal('.01'))
            if len(current.keys() | old.keys()) == 1:
                factor = 'число оплат' if abs(volume) > abs(delta - volume) else 'средний чек'
                headline = 'Оборот не изменился' if not delta else (
                    f'Оборот {"вырос" if delta > 0 else "снизился"} на {money(abs(delta), currency)}'
                    f' · наибольший вклад: {factor}')
            lines.append(f'Средний чек · {money(first_avg, currency)} → {money(last_avg, currency)}')
            lines.append(f'Вклад числа оплат · {money(volume, currency)} · вклад среднего чека · {money(delta - volume, currency)}')
        if not (current or old):
            lines.append('Успешных оплат в обоих периодах нет.')
        if evidence is not None:
            evidence.update(start=query['start'], end=query['end'], previous_start=previous_start.isoformat(),
                trim=trim, same_time=bool(matched_clock), headline=headline, excluded=[(f'Предыдущий период · {previous_start:%d.%m.%Y} — {previous_end:%d.%m.%Y}', removed[0]),
                                     (f'Текущий период · {start:%d.%m.%Y} — {end:%d.%m.%Y}', removed[1])])
        if end == now.date() and not matched_clock:
            lines.append('Текущий период включает незавершённый день.')
        return '\n'.join(lines), tools, []

    tools.append(REFUNDS)
    refunds = successful(client.history(REFUNDS, *date_bounds(start, end)))
    statuses = Counter(row['status'] for row in rows)
    lines = [heading, f'Оплат успешно · {statuses["succeeded"]} из {len(rows)}',
             f'В ожидании · {statuses["pending"]} · отменено · {statuses["canceled"]}',
             f'Успешных возвратов · {sum(map(len, refunds.values()))}']
    for currency in sorted(current.keys() | refunds.keys()):
        incoming, returned = sum(current[currency]), sum(refunds[currency])
        lines.append(f'Оплаты · {money(incoming, currency)} · возвраты · {money(returned, currency)}')
        lines.append(f'Разница оплат и возвратов · {money(incoming - returned, currency)}')
        if current[currency]:
            lines.append(f'Средний успешный платёж · {money(incoming / len(current[currency]), currency)}')
    if statuses['waiting_for_capture']:
        lines.append(f'Ожидают подтверждения · {statuses["waiting_for_capture"]}')
    lines.append('Оплаты отобраны по дате создания, возвраты — по дате создания возврата. Комиссии и выплаты отдельно.')
    metrics = [[STATUS.get(status, status), count] for status, count in statuses.most_common()]
    return '\n'.join(lines), tools, metrics
