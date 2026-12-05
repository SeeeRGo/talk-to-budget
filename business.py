"""Demo commerce records reconciled against the selected payment source."""
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

from agent import SPOKEN_DAYS, TZ, date_bounds, money, period

CATALOG = {
    'TEA': ('Чайный набор', 78),
    'COF': ('Кофе в дрип-пакетах', 145),
    'MUG': ('Керамическая кружка', 230),
    'KIT': ('Набор для заваривания', 510),
    'BOX': ('Подарочный бокс', 820),
}
CAMPAIGNS = {
    'WINTER': ('Зимняя витрина', Decimal('0.15'), Decimal('38')),
    'BUNDLE': ('Подарочные наборы', Decimal('0.10'), Decimal('84')),
}
FIXTURE_ORDER = re.compile(r'^Talk to Budget test \d{4}-\d{2}-\d{2} (C0[123]) #(\d+)(?:\s|$)')
CENT = Decimal('.01')


def business_plan(question, previous):
    q = question.lower().replace('ё', 'е')
    follow = bool(re.match(r'^(а\s|и\s|из них\b|теперь\b|подробнее\b|за счет\b)', q))
    base = previous if follow and previous.get('business') else {}
    explicit = re.search(r'промо|акци[яиюей]|поставщик|себестоим|прибыл|марж|рентабель|артикул|\bsku\b|\b(?:winter|bundle)\b|за счет каких товар', q)
    if not explicit and not base:
        return None
    if base and not explicit and re.search(r'платеж|возврат|оплат', q):
        return None
    if re.match(r'^(?:пожалуйста,?\s+)?(?:отправь|создай|переведи|оплати|отмени)\b', q):
        raise ValueError('В аналитике можно посмотреть счета и учебные выплаты поставщикам.')
    for word, number in SPOKEN_DAYS.items():
        q = re.sub(rf'\b{word}(?=\s+дн)', str(number), q)
    start, end = period(q, base)
    code = next((code for code in CAMPAIGNS if code.lower() in q), '')
    is_products = bool(re.search(r'товар|позиц|sku|артикул', q))
    if re.search(r'поставщик|закупк|счет[аов]* к оплате', q):
        view = 'suppliers'
    elif is_products and (base.get('view') in {'campaigns', 'drivers'} or code or re.search(r'акци|промо', q)):
        view = 'drivers'
    elif re.search(r'акци|промо', q) or code:
        view = 'campaigns'
    elif is_products:
        view = 'products'
    else:
        view = base.get('view', 'products')
    rank = ('revenue' if re.search(r'выручк|оборот', q) else
            'profit' if re.search(r'прибыл|марж|результат|окуп', q) else base.get('rank', 'profit'))
    return {'business': True, 'view': view, 'rank': rank, 'code': code or base.get('code', ''),
            'start': start.isoformat(), 'end': end.isoformat()}


@dataclass
class Totals:
    revenue: Decimal = Decimal('0')
    refund: Decimal = Decimal('0')
    cost: Decimal = Decimal('0')
    promo_cost: Decimal = Decimal('0')
    discount: Decimal = Decimal('0')
    count: int = 0

    @property
    def profit(self):
        return self.revenue - self.cost - self.promo_cost

    def add(self, payment, refund, cost, promo, discount):
        self.count += 1
        self.revenue += payment - refund
        self.refund += refund
        self.cost += cost
        self.promo_cost += promo
        self.discount += discount


def fixture(row, demo):
    if demo:
        index = int(row['id'].rsplit('-', 1)[1]) + 1
    else:
        match = FIXTURE_ORDER.match(row.get('description') or '')
        if not match:
            return None
        index = int(match[2]) + 151 * (int(match[1][-1]) - 1)
    code = ('WINTER' if index % 7 < 4 else 'BUNDLE') if index % 5 else ''
    amount = Decimal(row['amount']['value'])
    eligible = [sku for sku, (_, cost) in CATALOG.items() if Decimal(cost) * (Decimal('1.15') if code == 'BUNDLE' else Decimal('1.45')) <= amount]
    sku = eligible[(index // 2) % len(eligible)] if eligible else 'TEA'
    _, rate, budget = CAMPAIGNS.get(code, ('Без промокода', Decimal('0'), Decimal('0')))
    discount = (amount / (1 - rate) - amount).quantize(CENT)
    return sku, code, amount, Decimal(CATALOG[sku][1]), budget, discount


def currency(amount):
    return money(amount, 'RUB')


def describe(name, stat):
    gross = stat.revenue - stat.cost
    margin = f'{gross / stat.revenue:.1%}' if stat.revenue else '—'
    return (f'{name} · заказов {stat.count} · выручка {currency(stat.revenue)} · '
            f'валовая прибыль {currency(gross)} · валовая маржа {margin} · '
            f'прибыль после проморасходов {currency(stat.profit)}')


def suppliers(start, end, demo):
    today = datetime.now(TZ).date()
    anchor = today if demo else date(2026, 12, 5)
    invoices = [
        ('Северный чай', 'SUP-101', 2, 4800, 4800),
        ('Керамика Волги', 'SUP-102', -1, 7200, 3600),
        ('Подарочная упаковка', 'SUP-103', 7, 3950, 0),
        ('Северный чай', 'SUP-104', 10, 5500, 0),
    ]
    rows = [(name, ref, anchor + timedelta(days=offset), due, paid)
            for name, ref, offset, due, paid in invoices if start <= anchor <= end]
    if not rows:
        return 'За этот период в учебном реестре нет счетов поставщиков.', [], []
    lines = [f'Учебные счета поставщиков за {start:%d.%m.%Y} — {end:%d.%m.%Y}',
             f'Оплачено · {currency(sum(row[4] for row in rows))}',
             f'Осталось к оплате · {currency(sum(row[3] - row[4] for row in rows))}',
             f'Просрочено на {today:%d.%m.%Y} · {currency(sum(row[3] - row[4] for row in rows if row[2] < today))}']
    for name, ref, deadline, amount, paid in rows:
        lines.append(f'{name} · {ref} · остаток {currency(amount - paid)} · срок {deadline:%d.%m.%Y}')
    return '\n'.join(lines), [], []


def business_answer(client, query, demo):
    start, end = (date.fromisoformat(query[key]) for key in ('start', 'end'))
    if query['view'] == 'suppliers':
        return suppliers(start, end, demo)

    tools = ['get_payments_list', 'get_refunds_list']
    bounds = date_bounds(start, end)
    payments = client.history(tools[0], *bounds)
    refunds = client.history(tools[1], *date_bounds(start, datetime.now(TZ).date())) if start <= datetime.now(TZ).date() else []
    refunded = defaultdict(Decimal)
    for row in refunds:
        if row.get('payment_id') and row['status'] == 'succeeded' and row['amount']['currency'] == 'RUB':
            refunded[row['payment_id']] += Decimal(row['amount']['value'])
    campaigns = defaultdict(Totals)
    products = defaultdict(Totals)
    drivers = defaultdict(lambda: defaultdict(Totals))
    successful = matched = 0
    for row in payments:
        if row['status'] != 'succeeded' or row['amount']['currency'] != 'RUB':
            continue
        successful += 1
        order = fixture(row, demo)
        if not order:
            continue
        matched += 1
        sku, code, paid, cost, budget, discount = order
        refund = min(paid, refunded[row['id']])
        products[sku].add(paid, refund, cost, budget, discount)
        if code:
            campaigns[code].add(paid, refund, cost, budget, discount)
            drivers[code][sku].add(paid, refund, cost, budget, discount)

    heading = f'{start:%d.%m.%Y} — {end:%d.%m.%Y} · рублёвые оплаты'
    coverage = f'Связано с учебными заказами: {matched} из {successful} успешных оплат в RUB.'
    method = 'Выручка указана после возвратов к этим заказам. Прибыль учитывает учебную себестоимость и проморасходы.'
    if not matched:
        return '\n'.join([heading, coverage, 'За этот период нет данных для расчёта по товарам и акциям.']), tools, []

    def ranked(mapping):
        return sorted(mapping.items(), key=lambda pair: (-getattr(pair[1], query['rank']), pair[0]))

    code = query['code']
    if query['view'] == 'products':
        rows = ranked(products)
    else:
        promo_rows = ranked({key: value for key, value in campaigns.items() if not code or key == code})
        if not promo_rows:
            return '\n'.join([heading, coverage, 'В этом периоде нет успешных заказов по выбранной акции.']), tools, []
        if query['view'] == 'drivers':
            code = promo_rows[0][0]
            heading += f' · Товары акции {code}'
            rows = ranked(drivers[code])
        else:
            leader = promo_rows[0]
            title, metric = ('выручке', 'revenue') if query['rank'] == 'revenue' else ('прибыли', 'profit')
            if len(promo_rows) > 1:
                delta = getattr(leader[1], metric) - getattr(promo_rows[1][1], metric)
                heading += (f'\nЛидер по {title} · {leader[0]}, разница {currency(delta)}'
                            if delta else f'\nУ {leader[0]} и {promo_rows[1][0]} одинаковый результат по {title}.')
            rows = promo_rows
    lines = [heading]
    for key, stat in rows:
        name = f'{key} · {(CAMPAIGNS[key] if key in CAMPAIGNS else CATALOG[key])[0]}'
        lines.append(describe(name, stat))
        if key in CAMPAIGNS:
            lines.append(f'Скидки {currency(stat.discount)} · возвраты {currency(stat.refund)} · проморасходы {currency(stat.promo_cost)}')
    lines.extend([coverage, method])
    return '\n'.join(lines), tools, []
