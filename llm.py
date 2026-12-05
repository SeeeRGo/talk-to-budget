"""Language model interprets questions. An allowlisted plan drives deterministic analytics."""
import json
import os
import urllib.request
from datetime import date, datetime, timedelta
from urllib.error import URLError
from uuid import UUID

from agent import METHOD, STATUS, TZ
from mcp import HTTP

OPENAI_MODEL = 'gpt-6-luna'
ROUTER_URL = 'https://routerai.ru/api/v1'
DEFAULT_MODEL = 'Qwen3-4B-Instruct-2507'
PAYMENT_MODES = ('summary', 'average', 'largest', 'list', 'statuses', 'methods', 'pattern', 'compare', 'lookup')
FINANCE_MODES = ('overview', 'drivers', 'waiting')
BUSINESS_MODES = ('products', 'campaigns', 'drivers_by_product', 'suppliers')
WINDOWS = ('default', 'today', 'yesterday', 'day_before', 'last_days', 'this_week',
           'previous_week', 'this_month', 'previous_month', 'dates')


def choices(*values):
    return {'type': 'string', 'enum': list(values)}


PROPERTIES = {
    'mode': choices(*PAYMENT_MODES, *FINANCE_MODES, *BUSINESS_MODES, 'clarify'),
    'window': choices(*WINDOWS),
    'kind': choices('payment', 'refund'),
    'status': choices('', *STATUS),
    'method': choices('', *METHOD),
    'rank': choices('revenue', 'profit'),
    'code': choices('', 'WINTER', 'BUNDLE'),
    'days': {'type': 'integer', 'minimum': 1, 'maximum': 1095},
    'trim': {'type': 'integer', 'minimum': 0, 'maximum': 100},
    'min_hours': {'type': 'integer', 'minimum': 0, 'maximum': 26280},
    'start': {'type': 'string'}, 'end': {'type': 'string'}, 'id': {'type': 'string'},
}
SCHEMA = {'type': 'object', 'properties': PROPERTIES, 'required': ['mode', 'window', 'rank'],
          'additionalProperties': False}

PROMPT = """You plan READ-ONLY business analytics for a Russian voice assistant. Output one JSON object.
Use previous questions only as context. Answer the LAST question, inheriting its earlier period and filters on follow-up unless explicitly changed. Never execute or plan writes, guess identifiers, or calculate answers. Choose clarify if unsupported, ambiguous, or requesting a payment/refund action.
Modes:
summary = count/total; average = average successful amount; largest = highest successful amounts; list = recent records; statuses = breakdown or count by status; methods = breakdown by method; pattern = peak hours/weekdays; compare = compare to equal previous period; lookup = exact operation UUID.
overview = «сводка по кассе», вопрос об оплатах И возвратах в одном сообщении, разница после возвратов; drivers = «почему изменился оборот», «за счёт чего изменилась выручка», вклад числа оплат и среднего чека, убрать крупнейшие через trim; waiting = старые оплаты в ожидании, возраст min_hours.
products = SKU margin and profit; campaigns = rank promotions by revenue or profit; drivers_by_product = SKU breakdown of leading promotion, using preceding ranking; suppliers = supplier accounts.
kind is payment (default) or refund. For a share or breakdown across all statuses omit status. rank is REQUIRED. Use revenue whenever comparing выручка/оборот explicitly, profit when comparing прибыль/маржа. For modes where ranking does not apply set rank to revenue. code optionally WINTER or BUNDLE.
window default means last 7 calendar days; last_days requires days. today, yesterday, day_before, this_week, previous_week, this_month and previous_month are calendar windows. For exact dates use window dates and start/end YYYY-MM-DD. If the user asks for today versus yesterday, use today (compare uses the previous equal period). If asked for unsupported comparisons use clarify.
Examples:
"Сегодня сколько платежей прошло?" -> {"mode":"summary","window":"today","status":"succeeded"}
"Сводка по кассе за семь дней" -> {"mode":"overview","window":"last_days","days":7}
"Собери мне краткую сводку по кассе за сегодня: сколько оплат прошло и сколько денег вернули?" -> {"mode":"overview","window":"today"}
"Почему изменился оборот за 7 дней?" -> {"mode":"drivers","window":"last_days","days":7}
"Создай возврат на 100 рублей" -> {"mode":"clarify","window":"default"}
"А без двух самых крупных?" after turnover analysis for 7 days -> {"mode":"drivers","window":"last_days","days":7,"trim":2}
"Какие платежи дольше суток ждут оплаты?" -> {"mode":"waiting","window":"default","min_hours":24}
"Какая акция дала больше выручки за сегодня?" -> {"mode":"campaigns","window":"today","rank":"revenue"}
"По какой из двух акций выручка была выше за последние семь дней?" -> {"mode":"campaigns","window":"last_days","days":7,"rank":"revenue"}
"А какая из них оставила больше прибыли?" after campaign revenue ranking for 7 days -> {"mode":"campaigns","window":"last_days","days":7,"rank":"profit"}
"Какие именно товары дали основной вклад в этот результат?" after campaign profit ranking today -> {"mode":"drivers_by_product","window":"today","rank":"profit"}"""

HELP = ('Уточните вопрос о платежах, возвратах, обороте, товарах, акциях или счетах поставщиков. '
        'Агент читает историю операций.')


class ModelUnavailable(Exception):
    pass


def calendar_window(plan, today):
    window = plan['window']
    if window == 'dates':
        first, last = date.fromisoformat(plan['start']), date.fromisoformat(plan['end'])
    elif window in ('today', 'yesterday', 'day_before'):
        first = last = today - timedelta(days=('today', 'yesterday', 'day_before').index(window))
    elif window in ('this_week', 'previous_week'):
        monday = today - timedelta(days=today.weekday())
        first, last = (monday, today) if window == 'this_week' else (monday - timedelta(days=7), monday - timedelta(days=1))
    elif window in ('this_month', 'previous_month'):
        month = today.replace(day=1)
        last = today if window == 'this_month' else month - timedelta(days=1)
        first = last.replace(day=1)
    else:
        count = plan['days'] if window == 'last_days' else 7
        first, last = today - timedelta(days=count - 1), today
    if first > last or last > today or (last - first).days >= 1095:
        raise ValueError('Уточните диапазон до сегодняшней даты длительностью до трёх лет.')
    return {'start': first.isoformat(), 'end': last.isoformat()}


def validate(plan, today):
    if not isinstance(plan, dict) or not set(SCHEMA['required']) <= plan.keys():
        raise ModelUnavailable('Incomplete plan')
    for name, value in plan.items():
        schema = PROPERTIES.get(name)
        if (schema is None
                or ('enum' in schema and value not in schema['enum'])
                or (schema['type'] == 'string' and not isinstance(value, str))
                or (schema['type'] == 'integer' and
                    (type(value) is not int or not schema['minimum'] <= value <= schema['maximum']))):
            raise ModelUnavailable('Invalid plan')
    mode = plan['mode']
    if mode == 'clarify':
        raise ValueError(HELP)
    try:
        query = calendar_window(plan, today)
    except (KeyError, OverflowError):
        raise ValueError('Уточните дату или число дней.') from None
    if mode in FINANCE_MODES:
        return {**query, 'finance': mode, 'trim': plan.get('trim', 0), 'min_hours': plan.get('min_hours', 0)}
    if mode in BUSINESS_MODES:
        return {**query, 'business': True, 'view': 'drivers' if mode == 'drivers_by_product' else mode,
                'rank': plan.get('rank', 'profit'), 'code': plan.get('code', '')}
    identifier = ''
    if mode == 'lookup':
        try:
            identifier = str(UUID(plan['id']))
        except (KeyError, ValueError):
            raise ValueError('Назовите полный идентификатор платежа или возврата.') from None
    return {**query, 'kind': plan.get('kind', 'payment'), 'mode': mode,
            'status': plan.get('status', ''), 'method': plan.get('method', ''), 'id': identifier}


def interpret(question, history):
    today = datetime.now(TZ).date()
    transcript = [turn[:400] for turn in history[-5:] if isinstance(turn, str)]
    input_text = json.dumps({'today_samara': today.isoformat(), 'previous_questions': transcript,
                             'question': question}, ensure_ascii=False)
    headers = {'Content-Type': 'application/json'}
    openai_key = os.getenv('OPENAI_API_KEY')
    router_key = os.getenv('ROUTERAI_API_KEY') if not openai_key else None
    direct_openai = bool(openai_key)
    if router_key or direct_openai:
        properties = {name: rule if name in SCHEMA['required'] else {'anyOf': [rule, {'type': 'null'}]}
                      for name, rule in PROPERTIES.items()}
        schema = {**SCHEMA, 'properties': properties, 'required': list(properties)}
    if router_key:
        model = os.getenv('ROUTERAI_TEXT_MODEL', 'openai/' + OPENAI_MODEL)
        endpoint = f'{ROUTER_URL}/chat/completions'
        headers['Authorization'] = f'Bearer {router_key}'
        body = {'model': model, 'reasoning_effort': 'low', 'max_completion_tokens': 520,
                'response_format': {'type': 'json_schema', 'json_schema': {
                    'name': 'analytics_plan', 'strict': True, 'schema': schema}},
                'messages': [{'role': 'system', 'content': PROMPT},
                             {'role': 'user', 'content': input_text}]}
    elif direct_openai:
        model = os.getenv('OPENAI_TEXT_MODEL', OPENAI_MODEL)
        body = {'model': model, 'instructions': PROMPT, 'input': input_text,
                'store': False, 'reasoning': {'effort': 'low'}, 'max_output_tokens': 520,
                'text': {'format': {'type': 'json_schema', 'name': 'analytics_plan',
                                    'strict': True, 'schema': schema}}}
        endpoint = 'https://api.openai.com/v1/responses'
        headers['Authorization'] = f'Bearer {openai_key}'
    else:
        base_url = os.getenv('LLM_BASE_URL', '').rstrip('/')
        if not base_url:
            raise ModelUnavailable('Model endpoint missing')
        model = os.getenv('LLM_MODEL', DEFAULT_MODEL)
        body = {'model': model, 'temperature': 0, 'max_tokens': 230,
                'response_format': {'type': 'json_schema', 'json_schema': {
                    'name': 'analytics_plan', 'strict': True, 'schema': SCHEMA}},
                'messages': [{'role': 'system', 'content': PROMPT},
                             {'role': 'user', 'content': input_text}]}
        endpoint = f'{base_url}/chat/completions'
        if key := os.getenv('LLM_API_KEY'):
            headers['Authorization'] = f'Bearer {key}'
    request = urllib.request.Request(endpoint, json.dumps(body).encode(), headers)
    try:
        with HTTP.open(request, timeout=40) as response:
            result = json.load(response)
        if direct_openai:
            content = ''.join(part['text'] for item in result['output']
                              for part in item.get('content', []) if part.get('type') == 'output_text')
        else:
            content = result['choices'][0]['message']['content']
        output = json.loads(content)
        if isinstance(output, dict):
            output = {name: value for name, value in output.items() if value is not None}
    except (OSError, URLError, ValueError, KeyError, IndexError, TypeError) as error:
        label = f'HTTP {error.code}' if hasattr(error, 'code') else type(error).__name__
        raise ModelUnavailable(label) from None
    return validate(output, today), model
