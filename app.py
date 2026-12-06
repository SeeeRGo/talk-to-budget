"""Local HTTP entry point. Run with Python 3.10+."""
import argparse
import base64
import hmac
import json
import logging
import os
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError

from agent import TZ, analyze
from business import business_answer
from finance import finance_answer
from llm import ModelUnavailable, interpret
from mcp import MCP
from research import Snapshots, cohort, daily, exclusions
from voice import create_session, stream_speech
from websockets.exceptions import WebSocketException

ROOT = Path(__file__).resolve().parent
if (ROOT / '.env').exists():
    for line in (ROOT / '.env').read_text().splitlines():
        key, sep, value = line.partition('=')
        if sep and key.strip() in {'YOOKASSA_SHOP_ID', 'YOOKASSA_MCP_TOKEN', 'YOOKASSA_API_KEY', 'LLM_BASE_URL', 'LLM_MODEL', 'LLM_API_KEY',
                                    'OPENAI_API_KEY', 'OPENAI_TEXT_MODEL', 'OPENAI_LIVE_MODEL',
                                    'ROUTERAI_API_KEY', 'ROUTERAI_TEXT_MODEL'}:
            os.environ.setdefault(key.strip(), value.strip().strip('"\''))


HELP_GUIDE = {
    'start': ('Нажмите микрофон и задайте вопрос обычными словами. Например: почему изменился оборот за неделю? '
              'Когда появится ответ, спросите: а без двух самых крупных оплат? '
              'Скажите «открой список», чтобы увидеть операции, или «прочитай первые три», чтобы их услышать. '
              'Чтобы вернуться к выводу позже, скажите «сохрани этот вывод». '
              'В любой момент спросите, откуда взялись данные, как посчитан показатель или где найти заметки.'),
    'agent': ('Языковая модель понимает вопрос и выбирает период, фильтры и вид отчёта. '
              'Приложение получает операции из выбранного источника и считает показатели. '
              'Метка под ответом показывает источник. Можно уточнять запрос, например: «А по вчерашним платежам были возвраты?»'),
    'calculation': ('Оборот — сумма успешных оплат. Средний чек — оборот, делённый на число успешных оплат. '
                    'Разница оплат и возвратов учитывает успешные операции за указанный период. '
                    'Для оценки прибыли нужны себестоимость и расходы. Учебные показатели товаров и акций основаны на моделируемых затратах. '
                    'Назовите конкретный показатель, например «Средний чек за вчера», и я посчитаю его.'),
    'comparison': ('При сравнении недель я беру два периода одинаковой длины. '
                   'Можно попросить сравнить сегодня и вчера по одинаковое время или исключить крупнейшие оплаты. '
                   'Чтобы проверить выборку, скажите «Какие платежи исключили?». Снимок сравнения хранится до тридцати минут.'),
    'notes': ('Скажите «Сохрани этот вывод», чтобы сохранить ответ с источником и таблицами, '
              'или «Запиши заметку» и продиктуйте текст. Команда «Открой заметки» покажет список. '
              'Заметки остаются в этом браузере после перезагрузки. Их можно скопировать и передать коллеге.'),
    'voice': ('Нажмите микрофон, разрешите доступ и дождитесь надписи «GPT-Live слушает». '
              'Говорите короткими репликами. Переключатель «Озвучивать ответы» включает звук. '
              'Чтобы завершить разговор, нажмите микрофон ещё раз. Если микрофон недоступен, можно писать вопросы.'),
}


def help_text(topic, demo):
    if topic == 'source':
        if demo:
            return 'Сейчас открыто историческое демо. Платежи и возвраты в нём синтетические. Под ответом указано, какая выборка использовалась.'
        return ('Оплаты и возвраты поступают из подключённого магазина через MCP ЮKassa. '
                'Агент читает операции. Каталог, промо и расчёты с поставщиками в этой версии используют учебные данные.')
    return HELP_GUIDE[topic]


def report_conclusion(query, answer, headline):
    if headline:
        return headline
    lines = answer.splitlines()
    if len(lines) < 2:
        return answer
    if query.get('finance') == 'drivers':
        changes = [line for line in lines if 'изменение оборота' in line]
        return '\n'.join(changes) if changes else lines[-1]
    if query.get('finance') == 'overview':
        return '\n'.join(line for line in lines if line.startswith(('Оплаты ·', 'Оплат успешно ·')))
    if query.get('research') == 'cohort_refunds':
        return '\n'.join(line for line in lines if line.startswith(('Успешных возвратов', 'Возвращено')))
    if query.get('research') == 'daily':
        return lines[1] if 'Нет оплат с датой для группировки.' not in lines else lines[-1]
    if query.get('view') == 'suppliers':
        return lines[2]
    if query.get('business'):
        return lines[-1] if lines[-1].startswith(('За этот период нет', 'В этом периоде нет')) else lines[1]
    if query.get('mode') == 'compare':
        return '\n'.join(lines[3:] or lines[2:])
    sums = [line for line in lines if line.startswith(('Сумма успешных', 'Средняя сумма'))]
    if sums:
        counts = lines[1:2] if query.get('mode') == 'summary' else []
        return '\n'.join([*counts, *sums])
    if query.get('mode') in {'list', 'largest'}:
        return lines[1].rsplit(' · ', 1)[0] if lines[1].count(' · ') > 1 else lines[1]
    return lines[1]


class Demo:
    """Deterministic examples, selected explicitly at startup."""
    def history(self, tool, start, end):
        today = datetime.now(TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        lo, hi = datetime.fromisoformat(start.replace('Z', '+00:00')), datetime.fromisoformat(end.replace('Z', '+00:00'))
        rows = []
        for n in range(180):
            stamp = today - timedelta(days=n // 6 + 1) + timedelta(hours=(9 + n * 7) % 24)
            if 'refund' in tool:
                if n % 13 != 0 or n % 9 == 0:
                    continue
                stamp += timedelta(days=2 + n % 5)
                if stamp > datetime.now(TZ):
                    continue
            if lo <= stamp <= hi:
                payment_id = f'00000000-0000-4000-8000-{n:012d}'
                if 'refund' in tool:
                    rows.append({'id': f'00000000-0000-4000-9000-{n:012d}',
                                 'payment_id': payment_id, 'created_at': stamp.isoformat(),
                                 'amount': {'value': f'{50 + n % 45}.00', 'currency': 'RUB'},
                                 'status': 'succeeded'})
                    continue
                rows.append({'id': payment_id,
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

    def authorized(self):
        if self.server.authorization is None or hmac.compare_digest(
            self.headers.get('Authorization', '').encode(), self.server.authorization
        ):
            return True
        self.send_response(401)
        self.send_header('WWW-Authenticate', 'Basic realm="Talk to Budget", charset="UTF-8"')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', '0')
        self.end_headers()
        return False

    def do_GET(self):
        if self.path == '/healthz':
            self.reply(200, {'ok': True})
            return
        if not self.authorized():
            return
        assets = {'/': ('index.html', 'text/html'), '/style.css': ('style.css', 'text/css'),
                  '/app.js': ('app.js', 'text/javascript'), '/voice.js': ('voice.js', 'text/javascript'),
                  '/store-editorial.webp': ('store-editorial.webp', 'image/webp')}
        if self.path == '/api/help':
            self.reply(200, {'text': help_text('start', self.server.demo)})
        elif self.path == '/api/source':
            self.reply(200, {'demo': self.server.demo, 'live': bool(os.getenv('OPENAI_API_KEY')),
                             'speech': bool(os.getenv('ROUTERAI_API_KEY') or os.getenv('OPENAI_API_KEY'))})
        elif self.path in assets:
            name, mime = assets[self.path]
            content_type = mime if mime.startswith('image/') else mime + '; charset=utf-8'
            self.send_payload(200, (ROOT / 'static' / name).read_bytes(), content_type)
        else:
            self.send_error(404)

    def do_POST(self):
        if not self.authorized():
            return
        if self.path not in {'/api/ask', '/api/live', '/api/speech'}:
            self.send_error(404)
            return
        origin = self.headers.get('Origin')
        public_domain = os.environ.get('RAILWAY_PUBLIC_DOMAIN')
        allowed_origin = f'https://{public_domain}' if public_domain else f'http://{self.headers.get("Host")}'
        if origin and origin != allowed_origin:
            self.reply(403, {'error': 'Откройте приложение с локального адреса.'})
            return
        if self.path == '/api/speech':
            self.do_speech()
            return
        if self.path == '/api/live':
            self.do_live()
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 8192:
                raise ValueError()
            data = json.loads(self.rfile.read(length))
            question = data['question'].strip()
            history = data.get('history', [])
            context = data.get('context')
            if context is not None and (not isinstance(context, str) or len(context) > 64):
                raise ValueError()
            if not question or len(question) > 800 or not isinstance(history, list):
                raise ValueError()
        except (ValueError, KeyError, AttributeError, TypeError):
            self.reply(400, {'error': 'Введите вопрос длиной до 800 символов.'})
            return
        snapshot = self.server.snapshots.get(context)
        metadata = {key: snapshot[key] for key in ('start', 'end', 'previous_start', 'trim', 'same_time')} if snapshot else None
        try:
            query, model = interpret(question, history, metadata)
        except ModelUnavailable as error:
            logging.warning('Language model unavailable: %s', error)
            self.reply(503, {'error': 'Языковая модель недоступна. Повторите запрос позже.'})
            return
        except ValueError as error:
            self.reply(200, {'text': str(error), 'tools': [], 'metrics': []})
            return
        if query.get('help'):
            self.reply(200, {'text': help_text(query['help'], self.server.demo)})
            return
        if query.get('workspace'):
            self.reply(200, {'action': query})
            return
        try:
            supplier_view = query.get('view') == 'suppliers'
            research = query.get('research')
            from_snapshot = research == 'excluded_details' or (research == 'cohort_refunds' and query['scope'] == 'excluded')
            tables, evidence = [], {}
            if supplier_view or research == 'excluded_details' or (from_snapshot and not snapshot):
                client = None
            elif self.server.demo:
                client = Demo()
            else:
                token, shop = [os.environ.get(key) for key in ('YOOKASSA_MCP_TOKEN', 'YOOKASSA_SHOP_ID')]
                if not token or not shop:
                    self.reply(503, {'error': 'Добавьте Shop ID и MCP-токен в .env и перезапустите сервер.'})
                    return
                client = MCP(token, shop)
            if research:
                if research == 'excluded_details':
                    answer, tools, tables = exclusions(snapshot)
                elif research == 'cohort_refunds':
                    answer, tools, tables = cohort(client, query, snapshot)
                else:
                    answer, tools, tables = daily(client, query)
                metrics = []
            elif query.get('finance'):
                answer, tools, metrics = finance_answer(client, query, evidence)
                if evidence:
                    context = self.server.snapshots.save(evidence)
                    if evidence['trim']:
                        _, _, tables = exclusions(evidence)
            elif query.get('business'):
                answer, tools, metrics = business_answer(client, query, self.server.demo)
            else:
                answer, tools, metrics = analyze(client, query)
        except HTTPError as error:
            message = ('ЮKassa отклонила токен. Проверьте доступ MCP для тестового магазина.'
                       if error.code in {401, 403} else f'ЮKassa вернула HTTP {error.code}. Повторите запрос позже.')
            self.reply(502, {'error': message})
        except (TimeoutError, URLError):
            self.reply(502, {'error': 'MCP ЮKassa недоступен. Проверьте соединение и повторите запрос.'})
        except (ValueError, KeyError, TypeError, ArithmeticError) as error:
            detail = str(error) if type(error) is ValueError and str(error).startswith('MCP ') else type(error).__name__
            logging.warning('YooKassa read failed: %s', detail)
            self.reply(502, {'error': 'Источник не вернул полные данные по запросу. Попробуйте уточнить период или ID.'})
        else:
            source = None
            if supplier_view:
                source = 'Учебный реестр поставщиков'
            elif from_snapshot:
                source = 'Сохранённое сравнение · учебные операции' if self.server.demo else 'Сохранённое сравнение · ЮKassa MCP'
                if tools:
                    source += ' · актуальная проверка возвратов'
            elif query.get('business'):
                source = ('Учебные оплаты, возвраты и заказы' if self.server.demo
                          else 'ЮKassa MCP · оплаты и возвраты + учебные SKU, себестоимость и промо')
            self.reply(200, {'text': answer, 'tools': [client.tool_name(tool) for tool in tools] if not self.server.demo else [],
                             'metrics': metrics, 'demo': self.server.demo, 'source': source, 'model': model,
                             'context': context, 'tables': tables, 'headline': evidence.get('headline'),
                             'conclusion': report_conclusion(query, answer, evidence.get('headline'))})

    def do_speech(self):
        if not (os.getenv('ROUTERAI_API_KEY') or os.getenv('OPENAI_API_KEY')):
            self.reply(503, {'error': 'Сервис озвучивания не настроен.'})
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 24000:
                raise ValueError()
            text = json.loads(self.rfile.read(length))['text']
            if not isinstance(text, str) or not text.strip() or len(text) > 2400:
                raise ValueError()
        except (ValueError, KeyError, TypeError):
            self.reply(400, {'error': 'Нужен текст для озвучивания.'})
            return
        try:
            audio = stream_speech(text)
            first = next(audio)
        except (OSError, WebSocketException, ValueError, KeyError, TypeError, StopIteration) as error:
            logging.warning('Streaming speech setup failed: %s', type(error).__name__)
            self.reply(502, {'error': 'Не удалось озвучить ответ.'})
            return
        try:
            self.send_response(200)
            self.send_header('Content-Type', 'audio/pcm; rate=24000; channels=1')
            self.send_header('Cache-Control', 'no-store, no-transform')
            self.send_header('X-Accel-Buffering', 'no')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.close_connection = True
            self.wfile.write(first)
            self.wfile.flush()
            for chunk in audio:
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (OSError, WebSocketException, ValueError, KeyError, TypeError) as error:
            logging.warning('Speech stream interrupted: %s', type(error).__name__)
        finally:
            audio.close()

    def do_live(self):
        if not os.getenv('OPENAI_API_KEY'):
            self.reply(503, {'error': 'Голосовой сервис GPT-Live не настроен.'})
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 32768:
                raise ValueError()
            sdp = json.loads(self.rfile.read(length))['sdp']
            if not isinstance(sdp, str) or not sdp.startswith('v=0'):
                raise ValueError()
        except (ValueError, KeyError, TypeError):
            self.reply(400, {'error': 'Браузер не передал корректные параметры голосового соединения.'})
            return
        try:
            result = create_session(sdp)
        except (OSError, ValueError, KeyError, TypeError) as error:
            logging.warning('GPT-Live setup failed: %s', error.code if isinstance(error, HTTPError) else type(error).__name__)
            self.reply(502, {'error': 'Не удалось подключить GPT-Live. Можно продолжить текстом.'})
            return
        self.reply(201, result)


if __name__ == '__main__':
    cli = argparse.ArgumentParser()
    cli.add_argument('--port', type=int, default=int(os.environ.get('PORT', '8000')))
    cli.add_argument('--host', default='127.0.0.1')
    cli.add_argument('--demo', action='store_true')
    args = cli.parse_args()
    public = os.environ.get('APP_PUBLIC') == '1'
    password = None if public else os.environ.get('APP_PASSWORD')
    hosted = args.host not in {'127.0.0.1', '::1', 'localhost'} or os.environ.get('RAILWAY_ENVIRONMENT')
    if hosted and not (password or public):
        cli.error('Set APP_PASSWORD or explicitly enable public access with APP_PUBLIC=1')
    with ThreadingHTTPServer((args.host, args.port), Handler) as server:
        server.snapshots = Snapshots()
        server.authorization = b'Basic ' + base64.b64encode(f'cashier:{password}'.encode()) if password else None
        server.demo = args.demo or os.environ.get('APP_DEMO') == '1'
        print(f'http://{args.host}:{args.port}', flush=True)
        server.serve_forever()
