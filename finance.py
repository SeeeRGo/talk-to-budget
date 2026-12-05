"""Operational summaries and reproducible explanations of turnover changes."""
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal

from agent import SPOKEN_DAYS, STATUS, TZ, date_bounds, money, period

PAYMENTS = 'get_payments_list'
REFUNDS = 'get_refunds_list'


def finance_plan(question, previous):
    q = question.lower().replace('ё', 'е')
    if re.match(r'^(?:пожалуйста,?\s+)?(?:отмени|создай|верни|спиши|подтверди)\b', q):
        return None
    follow = bool(re.match(r'^(а\s|и\s|теперь\b|за счет\b|почему\b)', q))
    base = previous if follow else {}
    if re.search(r'акци[яиюей]|промо|поставщик|себестоим|товар|прибыл|марж', q):
        return None
    without_top = bool(re.search(r'(?:без|исключ|убер).{0,24}(?:крупн|больш)', q))
    if (re.search(r'почему|за счет чего|числ[ао] оплат или средн|разложи', q) or without_top) and (base or re.search(r'оплат|платеж|оборот|выручк|продаж|сумм', q)):
        mode = 'drivers'
    elif re.search(r'зависл|неоплачен|ожидани.{0,30}(?:дольш|старш|более|провери)|(?:дольш|старш|более).{0,30}(?:ождани|час)', q):
        mode = 'waiting'
    elif re.search(r'сводк|итоги продаж|что с кассой|сколько осталось после возврат|сколько денег после возврат', q):
        mode = 'overview'
    elif base.get('finance') and re.match(r'^(а|и|теперь)\s+(?:за|с|вчера|сегодня|позавчера)\b', q):
        mode = base['finance']
    else:
        return None
    for word, number in SPOKEN_DAYS.items():
        q = re.sub(rf'\b{word}(?=\s+дн)', str(number), q)
    age = (re.search(r'(?:дольш\w*|старш\w*|более|от)\s+(\d+)\s*(час|дн|день)', q)
           if mode == 'waiting' else None)
    min_hours = int(age[1]) * (1 if age[2] == 'час' else 24) if age else base.get('min_hours', 0)
    period_text = q[:age.start()] + q[age.end():] if age else q
    first, last = period(period_text, base)
    trim = base.get('trim', 0)
    if without_top:
        top = re.search(r'(\d+|одной|одного|двух|трех|четырех|пяти)\s+(?:сам\w*\s+)?(?:крупн|больш)', q)
        numbers = {'одной': 1, 'одного': 1, 'двух': 2, 'трех': 3, 'четырех': 4, 'пяти': 5}
        trim = (min(int(top[1]), 100) if top[1].isdigit() else numbers[top[1]]) if top else 3
    return {'finance': mode, 'start': first.isoformat(), 'end': last.isoformat(),
            'trim': trim, 'min_hours': min_hours}


def successful(rows):
    amounts = defaultdict(list)
    for row in rows:
        if row['status'] == 'succeeded':
            amount = row['amount']
            amounts[amount['currency']].append(Decimal(amount['value']))
    return amounts


def finance_answer(client, query):
    start, end = (date.fromisoformat(query[key]) for key in ('start', 'end'))
    tools = [PAYMENTS]
    rows = client.history(PAYMENTS, *date_bounds(start, end))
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
        old_rows = client.history(PAYMENTS, *date_bounds(previous_start, previous_end))
        old = successful(old_rows)
        lines = [heading, f'Предыдущий период · {previous_start:%d.%m.%Y} — {previous_end:%d.%m.%Y}']
        trim = query['trim']
        if trim:
            lines.append(f'Исключены до {trim} крупнейших оплат в каждой валюте и каждом периоде.')
        for currency in sorted(current.keys() | old.keys()):
            before = sorted(old[currency], reverse=True)[trim:]
            after = sorted(current[currency], reverse=True)[trim:]
            delta = sum(after) - sum(before)
            lines.append(f'{currency} · успешных оплат {len(before)} → {len(after)} · изменение оборота {money(delta, currency)}')
            if not before or not after:
                lines.append('Для разложения нужны успешные оплаты в обоих периодах.')
                continue
            first_avg = sum(before) / len(before)
            last_avg = sum(after) / len(after)
            volume = ((len(after) - len(before)) * (first_avg + last_avg) / 2).quantize(Decimal('.01'))
            lines.append(f'Средний чек · {money(first_avg, currency)} → {money(last_avg, currency)}')
            lines.append(f'Вклад числа оплат · {money(volume, currency)} · вклад среднего чека · {money(delta - volume, currency)}')
        if not (current or old):
            lines.append('Успешных оплат в обоих периодах нет.')
        if end == datetime.now(TZ).date():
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
