"""Server-side GPT-Live session setup with a single read-only analytics tool."""
import base64
import io
import json
import os
import time
import urllib.request
import wave

from websockets.sync.client import connect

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


def render_speech(text):
    key = os.environ['OPENAI_API_KEY']
    model = 'gpt-realtime-2.1-mini'
    chunks = []
    deadline = time.monotonic() + 40
    with connect(f'wss://api.openai.com/v1/realtime?model={model}',
                 additional_headers={'Authorization': f'Bearer {key}'},
                 open_timeout=10, close_timeout=2, proxy=None) as connection:
        events = [
            {'type': 'session.update', 'session': {
                'type': 'realtime', 'output_modalities': ['audio'],
                'instructions': ('Ты озвучиваешь готовый ответ. Прочитай текст по-русски, '
                                 'сохрани числа, суммы и даты, ничего не добавляй.'),
                'audio': {'output': {'voice': 'marin', 'format': {'type': 'audio/pcm', 'rate': 24000}}}}},
            {'type': 'conversation.item.create', 'item': {
                'type': 'message', 'role': 'user',
                'content': [{'type': 'input_text', 'text': text}]}},
            {'type': 'response.create'},
        ]
        for event in events:
            connection.send(json.dumps(event))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('Speech response exceeded deadline')
            event = json.loads(connection.recv(timeout=remaining))
            if event['type'] == 'response.output_audio.delta':
                chunks.append(base64.b64decode(event['delta']))
            elif event['type'] == 'error':
                raise ValueError('Realtime speech failed')
            elif event['type'] == 'response.done':
                if event['response']['status'] != 'completed' or not chunks:
                    raise ValueError('Incomplete speech response')
                break
    buffer = io.BytesIO()
    with wave.open(buffer, 'wb') as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(24000)
        output.writeframes(b''.join(chunks))
    return buffer.getvalue()
