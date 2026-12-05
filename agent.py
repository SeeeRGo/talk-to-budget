"""Interprets Russian questions and calculates answers from payment records."""
import re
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
SPOKEN_DAYS = {'три': 3, 'пять': 5, 'семь': 7, 'десять': 10,
               'четырнадцать': 14, 'тридцать': 30}
ID = re.compile(r'\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b', re.I)


def money(total, currency):
    return f'{total:,.2f}'.replace(',', ' ').replace('.', ',') + (' ₽' if currency == 'RUB' else f' {currency}')


def period(q, base):
    today = datetime.now(TZ).date()
    start = date.fromisoformat(base['start']) if base.get('start') else today - timedelta(days=6)
    end = date.fromisoformat(base['end']) if base.get('end') else today
    dates = re.findall(r'\b\d{4}-\d{2}-\d{2}\b|\b\d{2}\.\d{2}\.\d{4}\b', q)
    if dates:
        parsed = [date.fromisoformat(d) if '-' in d else datetime.strptime(d, '%d.%m.%Y').date() for d in dates]
        start, end = parsed[0], parsed[-1]
    elif 'позавчера' in q:
        start = end = today - timedelta(days=2)
    elif 'вчера' in q:
        start = end = today - timedelta(days=1)
    elif 'сегодня' in q:
        start = end = today
    elif re.search(r'прошл\w* месяц', q):
        end = today.replace(day=1) - timedelta(days=1)
        start = end.replace(day=1)
    elif re.search(r'(прошл|предыдущ)\w* недел', q):
        start = today - timedelta(days=today.weekday() + 7)
        end = start + timedelta(days=6)
    elif re.search(r'эт\w* месяц', q):
        start, end = today.replace(day=1), today
    elif re.search(r'эт\w* недел', q):
        start, end = today - timedelta(days=today.weekday()), today
    elif match := re.search(r'(\d+)\s*(?:дн|день)', q):
        start, end = today - timedelta(days=max(1, min(int(match[1]), 1095)) - 1), today
    elif 'месяц' in q:
        start, end = today - timedelta(days=29), today
    elif 'недел' in q:
        start, end = today - timedelta(days=6), today
    elif re.search(r'все время|за год|\d{1,2}[./]\d{1,2}|\b(январ|феврал|март|апрел|май|мая|июн|июл|август|сентябр|октябр|ноябр|декабр)', q):
        raise ValueError('Уточните период датами в формате ДД.ММ.ГГГГ или укажите число дней.')
    if start > end:
        raise ValueError('Начало периода должно быть раньше окончания.')
    return start, end


def date_bounds(start, end):
    lo = datetime.combine(start, time.min, TZ)
    hi = datetime.combine(end, time(23, 59, 59, 999000), TZ)
    return tuple(t.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z') for t in (lo, hi))


def plan(question, previous):
    q = question.lower().replace('ё', 'е')
    for word, number in SPOKEN_DAYS.items():
        q = re.sub(rf'\b{word}(?=\s+дн)', str(number), q)
    follow = bool(re.match(r'^(а\s|и\s|из них\b|теперь\b|подробнее\b)', q))
    base = previous if follow else {}
    start, end = period(q, base)
    kind = 'refund' if 'возврат' in q else 'payment' if 'платеж' in q else base.get('kind', 'payment')
    status = next((s for term, s in [('успеш', 'succeeded'), ('отмен', 'canceled'),
                                    ('ожидан', 'pending'), ('не прош', 'canceled')] if term in q), '')
    method = next((m for term, m in [('сбп', 'sbp'), ('карт', 'bank_card'), ('sberpay', 'sberbank')] if term in q), '')
    modes = [
        (r'сравн|динамик|изменил|вырос|снизил|прошл\w* период', 'compare'),
        (r'паттерн|пик|чаще|по час|день недели|дням недели|нагрузк', 'pattern'),
        (r'способ|метод|чем плат', 'methods'),
        (r'отмен|статус|конверси|дол[яю]', 'statuses'),
        (r'средн\w* чек|средн\w* сумм', 'average'),
        (r'крупн|максимальн|сам\w* дорог', 'largest'),
        (r'список|последн\w* (платеж|операц|возврат)|покажи операции', 'list'),
        (r'сумм|сколько|выручк|оборот|платеж|возврат|операци|оплат', 'summary'),
    ]
    mode = next((mode for pattern, mode in modes if re.search(pattern, q)), '')
    identifier = ID.search(q)
    if not (mode or identifier or follow):
        raise ValueError('Спросите о сумме, среднем чеке, статусах, способах оплаты или пиковых часах. Можно указать ID операции.')
    if re.search(r'^(создай|верни деньги|отмени|спиши|выстави)', q):
        raise ValueError('Здесь можно посмотреть историю операций и проверить статус по ID.')
    chosen_mode = mode or base.get('mode', 'summary')
    if chosen_mode == 'statuses' and re.search(r'разбивк|дол[яю]|конверси|по статус', q):
        status = ''
        base = {**base, 'status': ''}
    return {'kind': kind, 'mode': chosen_mode,
            'start': start.isoformat(), 'end': end.isoformat(),
            'status': status or base.get('status', ''), 'method': method or base.get('method', ''),
            'id': identifier[0] if identifier else ''}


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
