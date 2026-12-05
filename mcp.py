"""Read-only client for YooKassa's Streamable HTTP MCP endpoint."""
import itertools
import json
import urllib.request

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


HTTP = urllib.request.build_opener(NoRedirect())
TOOLS = {'get_payments_list', 'get_payment', 'get_refunds_list', 'get_refund'}
ALIASES = {'get_payments_list': 'get_payments', 'get_refunds_list': 'get_refunds'}

class MCP:
    def __init__(self, token, shop):
        self.headers = {
            'Authorization': f'Bearer {token}',
            'Content-Type': 'application/json',
            'Accept': 'application/json, text/event-stream',
        }
        self.shop = shop
        self.ids = itertools.count(1)
        result = self.rpc('initialize', {
            'protocolVersion': '2025-03-26', 'capabilities': {},
            'clientInfo': {'name': 'talk-to-budget', 'version': '1.0'},
        })
        self.headers['MCP-Protocol-Version'] = result['protocolVersion']
        self.rpc('notifications/initialized', notify=True)
        self.tools = {}
        cursor = None
        while True:
            page = self.rpc('tools/list', {'cursor': cursor} if cursor else {})
            self.tools.update({
                t['name']: t['inputSchema'] for t in page['tools'] if t['name'] in TOOLS or t['name'] in ALIASES.values()
            })
            cursor = page.get('nextCursor')
            if not cursor:
                break

    def rpc(self, method, params=None, notify=False):
        message = {'jsonrpc': '2.0', 'method': method}
        if params is not None:
            message['params'] = params
        if not notify:
            message['id'] = next(self.ids)
        request = urllib.request.Request('https://mcp.yookassa.ru/hackathon',
                                         json.dumps(message).encode(), self.headers)
        with HTTP.open(request, timeout=10) as response:
            session = response.headers.get('Mcp-Session-Id')
            if session:
                self.headers['Mcp-Session-Id'] = session
            if notify:
                return None
            if response.headers.get_content_type() == 'text/event-stream':
                data = []
                for raw in response:
                    line = raw.decode().rstrip('\r\n')
                    if line.startswith('data:'):
                        data.append(line[5:].lstrip())
                    elif not line and data:
                        reply = json.loads('\n'.join(data))
                        data.clear()
                        if isinstance(reply, dict) and reply.get('id') == message['id']:
                            break
                else:
                    raise ValueError('MCP response missing')
            else:
                reply = json.load(response)
        if 'error' in reply:
            raise ValueError(f'MCP RPC error in {method}, code {reply["error"].get("code")}')
        return reply['result']

    def tool_name(self, name):
        return name if name in self.tools else ALIASES.get(name, name)

    def call(self, name, args):
        if name not in TOOLS:
            raise ValueError('MCP read tool required')
        name = self.tool_name(name)
        if name not in self.tools:
            raise ValueError(f'MCP tool unavailable: {name}')
        properties = self.tools[name].get('properties', {})
        if 'shop_id' in properties:
            args = {**args, 'shop_id': int(self.shop) if properties['shop_id'].get('type') == 'integer' else self.shop}
        if args.keys() - properties.keys():
            raise ValueError(f'MCP schema mismatch: {name}, unsupported {sorted(args.keys() - properties.keys())}; advertised {sorted(properties)}')
        response = self.rpc('tools/call', {'name': name, 'arguments': args})
        if response.get('isError'):
            raise ValueError(f'MCP returned a tool error: {name}')
        if 'structuredContent' in response:
            return response['structuredContent']
        for item in response.get('content', []):
            if item.get('type') == 'text':
                return json.loads(item['text'])
        raise ValueError('MCP content missing')

    def history(self, name, start, end):
        args = {'created_at_gte': start, 'created_at_lte': end, 'limit': 100}
        schema = self.tools.get(self.tool_name(name), {})
        properties = schema.get('properties', {})
        cursor_key = 'cursor' if 'cursor' in properties and 'next_cursor' not in properties else 'next_cursor'
        seen = set()
        operations = {}
        for _ in range(100):
            page = self.call(name, args)
            operations.update((item['id'], item) for item in page['items'])
            cursor = page.get('next_cursor')
            if not cursor:
                return list(operations.values())
            if cursor in seen:
                break
            seen.add(cursor)
            args[cursor_key] = cursor
        raise ValueError('MCP pagination incomplete')
