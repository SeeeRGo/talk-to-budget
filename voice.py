"""Server-side GPT-Live session setup with a single read-only analytics tool."""
import base64
import json
import os
import time
import urllib.request
from urllib.error import HTTPError

from websockets.sync.client import connect

from llm import OPENAI_MODEL, ROUTER_URL
from mcp import HTTP

DEFAULT_VOICE_MODEL = 'gpt-live-1.1'
ANALYTICS_TOOL = 'ask_store_analytics'


def create_session(sdp):
    key = os.environ['OPENAI_API_KEY']
    model = os.getenv('OPENAI_LIVE_MODEL', DEFAULT_VOICE_MODEL)
    session = {
        'model': model,
        'store': False,
        'audio': {'output': {'voice': 'cedar'}},
        'instructions': ('Говори на естественном русском, в спокойном разговорном темпе. '
                         'Делай короткую паузу после главного вывода. Цифры, даты и валюты '
                         'произноси полностью и с правильным склонением. Читай UUID только при явной просьбе пользователя. '
                         'Вопросы о магазине и о работе сервиса делегируй. Если пользователь просит без подробностей, произнеси только вывод из результата инструмента. Для отчёта озвучивай только подтверждённый итог расчёта '
                         'и одну важную деталь. Для команды чтения списка озвучь все запрошенные строки из результата инструмента. При сбое прямо скажи, что данные недоступны.'),
        'delegation': {
            'type': 'responses',
            'responses': {
                'model': os.getenv('OPENAI_TEXT_MODEL', OPENAI_MODEL),
                'instructions': ('Для каждого вопроса о магазине и каждого запроса справки, инструкции, пояснения или команды для таблиц и заметок вызови ask_store_analytics. '
                                 'Передай последнюю реплику пользователя на русском, сохрани '
                                 'уточнения и числовые параметры. Предыдущие вопросы уже есть у приложения. '
                                 'Для справки используй факты из результата и приведи пример, если он дан. После результата не вызывай инструмент повторно.'),
                'tools': [{'type': 'function', 'name': ANALYTICS_TOOL,
                           'description': 'Read payment history, navigate displayed operations or save and open browser notes.',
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


_router_retry_at = 0.0


def stream_speech(text):
    global _router_retry_at
    router_key = os.getenv('ROUTERAI_API_KEY')
    if router_key and time.monotonic() >= _router_retry_at:
        payload = {'model': 'google/gemini-3.8-flash-tts', 'voice': 'Charon',
                   'input': text, 'response_format': 'pcm',
                   'provider': {'options': {'google-ai-studio': {'speech_metadata': {
                       'style': ('Носитель русского языка. Спокойная разговорная подача '
                                 'делового помощника. Чёткое произношение, умеренный темп, '
                                 'короткие паузы после смысловых групп. Суммы и даты произноси полностью.')
                   }}}}}
        request = urllib.request.Request(f'{ROUTER_URL}/audio/speech', json.dumps(payload).encode(),
            {'Authorization': f'Bearer {router_key}', 'Content-Type': 'application/json'})
        try:
            with HTTP.open(request, timeout=35) as response:
                if response.headers.get_content_type() not in {'audio/pcm', 'application/octet-stream'}:
                    raise ValueError('Unexpected RouterAI audio format')
                total = 0
                while chunk := response.read1(8192):
                    total += len(chunk)
                    if total > 5_000_000:
                        raise ValueError('RouterAI audio exceeds size limit')
                    yield chunk
                if not total or total % 2:
                    raise ValueError('Incomplete RouterAI speech')
                return
        except HTTPError as error:
            if not os.getenv('OPENAI_API_KEY') or error.code not in {402, 429}:
                raise
            error.close()
            _router_retry_at = time.monotonic() + 60
    key = os.environ['OPENAI_API_KEY']
    model = 'gpt-realtime-2.1'
    sent_audio = False
    deadline = time.monotonic() + 40
    with connect(f'wss://api.openai.com/v1/realtime?model={model}',
                 additional_headers={'Authorization': f'Bearer {key}'},
                 open_timeout=10, close_timeout=2, proxy=None) as connection:
        events = [
            {'type': 'session.update', 'session': {
                'type': 'realtime', 'output_modalities': ['audio'],
                'instructions': ('Озвучь готовый ответ естественным русским голосом. '
                                 'Говори спокойно, со смысловыми паузами. Суммы и даты произноси полностью '
                                 'и с правильным склонением. Не меняй факты и ничего не добавляй.'),
                'audio': {'output': {'voice': 'cedar', 'format': {'type': 'audio/pcm', 'rate': 24000}}}}},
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
                pcm = base64.b64decode(event['delta'])
                if pcm:
                    sent_audio = True
                    yield pcm
            elif event['type'] == 'error':
                raise ValueError('Realtime speech failed')
            elif event['type'] == 'response.done':
                if event['response']['status'] != 'completed' or not sent_audio:
                    raise ValueError('Incomplete speech response')
                break
