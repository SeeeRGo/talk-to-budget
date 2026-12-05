"""Session-scoped comparison evidence and follow-up reports."""
from collections import OrderedDict, defaultdict
from datetime import date, datetime
from decimal import Decimal
from secrets import token_urlsafe
from threading import Lock
from time import monotonic

from agent import METHOD, STATUS, TZ, date_bounds, money
from finance import PAYMENTS, REFUNDS


class Snapshots:
    def __init__(self):
        self.entries = OrderedDict()
        self.lock = Lock()

    def save(self, evidence):
        key = token_urlsafe(24)
        with self.lock:
            self.entries[key] = (monotonic(), evidence)
            while len(self.entries) > 128:
                self.entries.popitem(last=False)
        return key

    def get(self, key):
        with self.lock:
            record = self.entries.get(key)
            if record is None:
                return None
            if monotonic() - record[0] > 1800:
                del self.entries[key]
                return None
            return record[1]


def operation_time(row):
    stamp = row.get('created_at')
    return datetime.fromisoformat(stamp.replace('Z', '+00:00')).astimezone(TZ) if stamp else None


def table(title, rows, refund=False):
    columns = ['Дата · Самара', 'Сумма', 'ID возврата' if refund else 'ID платежа']
    if refund:
        columns.append('ID платежа')
    columns.append('Статус')
    data = []
    for row in rows:
        stamp = operation_time(row)
        amount = row['amount']
        cells = [stamp.strftime('%d.%m.%Y %H:%M') if stamp else '—',
                 money(Decimal(amount['value']), amount['currency']), row['id']]
        if refund:
            cells.append(row.get('payment_id') or '—')
        cells.append(STATUS.get(row.get('status'), '—'))
        data.append(cells)
    return {'title': title, 'columns': columns, 'rows': data}


def exclusions(snapshot):
    if snapshot is None:
        return 'Сохранённая выборка недоступна. Повторите сравнение с исключением крупнейших оплат.', [], []
    groups = [(label, rows) for label, rows in snapshot['excluded'] if rows]
    total = sum(len(rows) for _, rows in groups)
    if not total:
        return 'В сохранённом сравнении оплаты не исключались.', [], []
    return (f'Платежи, исключённые из сравнения · {total}',
            [], [table(label, rows) for label, rows in groups])


def cohort(client, query, snapshot):
    start, end = (date.fromisoformat(query[key]) for key in ('start', 'end'))
    today = datetime.now(TZ).date()
    tools = []
    if query['scope'] == 'excluded':
        if snapshot is None:
            return 'Сохранённая выборка недоступна. Повторите сравнение с исключением крупнейших оплат.', [], []
        groups = snapshot['excluded']
        selected = [row for _, rows in groups for row in rows]
        position = query.get('position')
        if position:
            if position > len(selected):
                return f'В выборке только {len(selected)} платежей.', [], []
            selected = [selected[position - 1]]
        if not selected:
            return 'В сохранённом сравнении оплаты не исключались.', [], []
        first_day = min(date.fromisoformat(snapshot['start']), date.fromisoformat(snapshot['previous_start']))
        title = (f'Возвраты по исключённому платежу №{position}' if position
                 else 'Возвраты по исключённым платежам')
    else:
        selected = client.history(PAYMENTS, *date_bounds(start, end))
        first_day = start
        tools.append(PAYMENTS)
        title = f'Возвраты по платежам, созданным с {start:%d.%m.%Y} по {end:%d.%m.%Y}'
    ids = {row['id'] for row in selected if row['status'] == 'succeeded'}
    matches = []
    if ids:
        tools.append(REFUNDS)
        matches = [row for row in client.history(REFUNDS, *date_bounds(first_day, today))
                   if row.get('payment_id') in ids and row['status'] == 'succeeded']
    totals = defaultdict(Decimal)
    for row in matches:
        amount = row['amount']
        totals[amount['currency']] += Decimal(amount['value'])
    lines = [title, f'Успешных платежей в выборке · {len(ids)}',
             f'Успешных возвратов по ним · {len(matches)}',
             f'Возвраты учтены по {today:%d.%m.%Y}, в том числе после периода оплат.']
    lines.extend(f'Возвращено · {money(total, cur)}' for cur, total in sorted(totals.items()))
    records = [table('Связанные возвраты', matches[:100], refund=True)] if matches else []
    if len(matches) > 100:
        lines.append('В таблице показаны первые 100 возвратов. Итог учитывает все операции.')
    return '\n'.join(lines), tools, records


def daily(client, query):
    start, end = (date.fromisoformat(query[key]) for key in ('start', 'end'))
    by_method = query['breakdown'] == 'method'
    rows = client.history(PAYMENTS, *date_bounds(start, end))
    groups = defaultdict(lambda: [0, Decimal('0')])
    missing_method = missing_date = count = 0
    for row in rows:
        if row['status'] != 'succeeded':
            continue
        count += 1
        method = row.get('payment_method')
        if isinstance(method, dict):
            method = method.get('type')
        if not method:
            missing_method += 1
        stamp = operation_time(row)
        if stamp is None:
            missing_date += 1
            continue
        amount = row['amount']
        group = METHOD.get(method, method) if method else 'Не указан'
        key = (stamp.date(), group if by_method else '', amount['currency'])
        groups[key][0] += 1
        groups[key][1] += Decimal(amount['value'])
    lines = [f'Оборот успешных оплат по дням · {start:%d.%m.%Y} — {end:%d.%m.%Y}',
             f'Успешных оплат · {count}']
    if by_method:
        lines.append(f'Способ указан у {count - missing_method} из {count}.')
    if missing_date:
        lines.append(f'Без даты создания · {missing_date}. Эти записи не распределены по дням.')
    if not groups:
        lines.append('Нет оплат с датой для группировки.')
    cells = [[day.strftime('%d.%m.%Y'), method, str(n), money(total, cur)]
             for (day, method, cur), (n, total) in sorted(groups.items())]
    if len(cells) > 100:
        lines.append('В таблице показаны последние 100 групп. Уточните период для полной детализации.')
    if by_method:
        columns = ['День · Самара', 'Способ', 'Оплат', 'Сумма']
    else:
        columns = ['День · Самара', 'Оплат', 'Сумма']
        cells = [[day, n, amount] for day, _, n, amount in cells]
    return '\n'.join(lines), [PAYMENTS], [{'title': 'Разбивка оборота', 'columns': columns, 'rows': cells[-100:]}]
