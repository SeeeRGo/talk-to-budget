"""Run the same read-only analytics through REST or MCP and time the response."""
import argparse
import base64
import json
import os
import urllib.parse
import urllib.request
from time import perf_counter
from datetime import date, datetime, timedelta
from urllib.error import HTTPError, URLError

from agent import TZ, analyze
from app import Demo
from mcp import MCP, HTTP

QUESTIONS = {
    'summary': 'Сколько успешных платежей и на какую сумму за 7 дней?',
    'peaks': 'В какие часы платят чаще за 7 дней?',
}


class REST:
    def __init__(self, shop, api_key):
        encoded = base64.b64encode(f'{shop}:{api_key}'.encode()).decode()
        self.headers = {'Authorization': f'Basic {encoded}', 'Accept': 'application/json'}

    def history(self, tool, start, end):
        if tool != 'get_payments_list':
            raise ValueError('The benchmark only reads payments')
        params = {'created_at.gte': start, 'created_at.lte': end, 'limit': 100}
        seen = set()
        operations = {}
        for _ in range(100):
            query = urllib.parse.urlencode(params)
            request = urllib.request.Request(f'https://api.yookassa.ru/v3/payments?{query}', headers=self.headers)
            with HTTP.open(request, timeout=10) as response:
                page = json.load(response)
            operations.update((row['id'], row) for row in page['items'])
            cursor = page.get('next_cursor')
            if not cursor:
                return list(operations.values())
            if cursor in seen:
                break
            seen.add(cursor)
            params['cursor'] = cursor
        raise ValueError('REST pagination incomplete')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', choices=['rest', 'mcp', 'demo'])
    parser.add_argument('scenario', choices=QUESTIONS)
    parser.add_argument('--from', dest='start')
    parser.add_argument('--to', dest='end')
    args = parser.parse_args()
    if bool(args.start) != bool(args.end):
        parser.error('Укажите обе даты в формате YYYY-MM-DD.')
    try:
        today = datetime.now(TZ).date()
        first = date.fromisoformat(args.start) if args.start else today - timedelta(days=6)
        last = date.fromisoformat(args.end) if args.end else today
        if first > last:
            parser.error('Начало периода должно быть раньше окончания.')
        query = {'kind': 'payment', 'mode': 'summary' if args.scenario == 'summary' else 'pattern',
                 'start': first.isoformat(), 'end': last.isoformat(), 'id': '',
                 'status': 'succeeded' if args.scenario == 'summary' else '', 'method': ''}
        started = perf_counter()
        if args.source == 'demo':
            client = Demo()
        else:
            key_name = 'YOOKASSA_API_KEY' if args.source == 'rest' else 'YOOKASSA_MCP_TOKEN'
            key, shop = os.getenv(key_name), os.getenv('YOOKASSA_SHOP_ID')
            if not key or not shop:
                parser.error(f'Задайте YOOKASSA_SHOP_ID и {key_name}.')
            client = REST(shop, key) if args.source == 'rest' else MCP(key, shop)
        answer, _, _ = analyze(client, query)
        elapsed = perf_counter() - started
    except HTTPError as error:
        parser.exit(1, f'{args.source.upper()} · HTTP {error.code}\n')
    except (URLError, TimeoutError):
        parser.exit(1, f'{args.source.upper()} · истекло время ожидания или источник недоступен\n')
    except (ValueError, KeyError, TypeError, ArithmeticError):
        parser.exit(1, f'{args.source.upper()} · не удалось получить полные данные\n')
    print(f'{args.source.upper()}\n{answer}\nВремя от подключения до готового расчёта: {elapsed:.3f} с')


if __name__ == '__main__':
    main()
