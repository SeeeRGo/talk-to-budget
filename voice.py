"""Server-side GPT-Live session setup with a single read-only analytics tool."""
import json
import os
import urllib.request

from llm import OPENAI_MODEL
from mcp import HTTP

DEFAULT_VOICE_MODEL = 'gpt-live-1.1'
ANALYTICS_TOOL = 'ask_store_analytics'


def create_session(sdp):
    key = os.environ['OPENAI_API_KEY']
    model = os.getenv('OPENAI_LIVE_MODEL', DEFAULT_VOICE_MODEL)
    session = {
        'model': model,
        'store': False,
        'instructions': ('Говори по-русски. Если пользователь спрашивает о магазине, '
                         'передай вопрос в делегирование. Опирайся на полученный расчёт, '
                         'сохраняй суммы и даты. Коротко озвучь итог. При ошибке скажи, '
                         'что данные недоступны. Не придумывай операции и не обещай их проводить.'),
        'delegation': {
            'type': 'responses',
            'responses': {
                'model': os.getenv('OPENAI_TEXT_MODEL', OPENAI_MODEL),
                'instructions': ('Для каждого вопроса о магазине вызови ask_store_analytics. '
                                 'Передай последнюю реплику пользователя на русском, сохрани '
                                 'уточнения и числовые параметры. Предыдущие вопросы уже есть у приложения. '
                                 'После результата используй его данные и не вызывай инструмент повторно.'),
                'tools': [{'type': 'function', 'name': ANALYTICS_TOOL,
                           'description': 'Read payment history and calculate the requested store report.',
                           'strict': True, 'parameters': {'type': 'object',
                               'properties': {'question': {'type': 'string'}},
                               'required': ['question'], 'additionalProperties': False}}],
                'tool_choice': 'auto',
                'parallel_tool_calls': False,
            },
        },
    }
    payload = {'session': session, 'transport': {'type': 'webrtc', 'sdp': sdp}}
    request = urllib.request.Request('https://api.openai.com/v1/live/sessions',
        json.dumps(payload).encode(), {'Authorization': f'Bearer {key}', 'Content-Type': 'application/json'})
    with HTTP.open(request, timeout=25) as response:
        result = json.load(response)
    return {'sdp': result['transport']['sdp'], 'model': model}
