"""Local HTTP entry point. Run with Python 3.10+."""
import argparse
import json
import os
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError

from agent import TZ, analyze, plan
from mcp import MCP

ROOT = Path(__file__).resolve().parent
if (ROOT / '.env').exists():
    for line in (ROOT / '.env').read_text().splitlines():
        key, sep, value = line.partition('=')
        if sep and key.strip() in {'YOOKASSA_SHOP_ID', 'YOOKASSA_MCP_TOKEN', 'YOOKASSA_API_KEY'}:
            os.environ.setdefault(key.strip(), value.strip().strip('"\''))


class Demo:
    """Deterministic examples, selected explicitly at startup."""
    def history(self, tool, start, end):
        today = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        lo, hi = datetime.fromisoformat(start.replace('Z', '+00:00')), datetime.fromisoformat(end.replace('Z', '+00:00'))
        rows = []
        for n in range(180):
            stamp = today - timedelta(days=n // 6 + 1) + timedelta(hours=(9 + n * 7) % 24)
            if lo <= stamp <= hi and ('refund' not in tool or n % 13 == 0):
                rows.append({'id': f'00000000-0000-4000-8000-{n:012d}',
                             'created_at': stamp.isoformat(),
                             'amount': {'value': f'{250 + n * 37}.50', 'currency': 'RUB'},
                             'status': 'canceled' if n % 9 == 0 else 'succeeded',
                             'payment_method': 'sbp' if n % 3 == 0 else 'bank_card'})
        return rows

    def call(self, tool, args):
        now = datetime.now(TZ)
        rows = self.history(tool, (now - timedelta(days=32)).isoformat(), now.isoformat())
        for row in rows:
            if row['id'] == args['id']:
                return row
        raise ValueError('Demo record unavailable')


class Handler(BaseHTTPRequestHandler):
    def send_payload(self, status, body, content_type):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', len(body))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self'; script-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(body)

    def reply(self, status, value):
        self.send_payload(status, json.dumps(value, ensure_ascii=False).encode(), 'application/json; charset=utf-8')

    def do_GET(self):
        assets = {'/': ('index.html', 'text/html'), '/style.css': ('style.css', 'text/css'),
                  '/app.js': ('app.js', 'text/javascript')}
        if self.path == '/api/source':
            self.reply(200, {'demo': self.server.demo})
        elif self.path in assets:
            name, mime = assets[self.path]
            self.send_payload(200, (ROOT / 'static' / name).read_bytes(), mime + '; charset=utf-8')
        else:
            self.send_error(404)

    def do_POST(self):
        if self.path != '/api/ask':
            self.send_error(404)
            return
        origin = self.headers.get('Origin')
        if origin and origin != f'http://{self.headers.get("Host")}':
            self.reply(403, {'error': 'Откройте приложение с локального адреса.'})
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 8192:
                raise ValueError()
            data = json.loads(self.rfile.read(length))
            question = data['question'].strip()
            history = data.get('history', [])
            if not question or len(question) > 800 or not isinstance(history, list):
                raise ValueError()
        except (ValueError, KeyError, AttributeError, TypeError):
            self.reply(400, {'error': 'Введите вопрос длиной до 800 символов.'})
            return
        previous = {}
        for turn in history[-8:]:
            if isinstance(turn, str):
                try:
                    previous = plan(turn[:800], previous)
                except ValueError:
                    continue
        try:
            query = plan(question, previous)
        except ValueError as error:
            self.reply(200, {'text': str(error), 'tools': [], 'metrics': []})
            return
        try:
            if self.server.demo:
                client = Demo()
            else:
                token, shop = [os.environ.get(key) for key in ('YOOKASSA_MCP_TOKEN', 'YOOKASSA_SHOP_ID')]
                if not token or not shop:
                    self.reply(503, {'error': 'Добавьте Shop ID и MCP-токен в .env и перезапустите сервер.'})
                    return
                client = MCP(token, shop)
            answer, tools, metrics = analyze(client, query)
        except HTTPError as error:
            message = ('ЮKassa отклонила токен. Проверьте доступ MCP для тестового магазина.'
                       if error.code in {401, 403} else f'ЮKassa вернула HTTP {error.code}. Повторите запрос позже.')
            self.reply(502, {'error': message})
        except (TimeoutError, URLError):
            self.reply(502, {'error': 'MCP ЮKassa недоступен. Проверьте соединение и повторите запрос.'})
        except (ValueError, KeyError, TypeError, ArithmeticError):
            self.reply(502, {'error': 'Источник не вернул полные данные по запросу. Попробуйте уточнить период или ID.'})
        else:
            self.reply(200, {'text': answer, 'tools': tools if not self.server.demo else [],
                             'metrics': metrics, 'demo': self.server.demo})


if __name__ == '__main__':
    cli = argparse.ArgumentParser()
    cli.add_argument('--port', type=int, default=8000)
    cli.add_argument('--demo', action='store_true')
    args = cli.parse_args()
    with ThreadingHTTPServer(('127.0.0.1', args.port), Handler) as server:
        server.demo = args.demo
        print(f'http://127.0.0.1:{args.port}', flush=True)
        server.serve_forever()
