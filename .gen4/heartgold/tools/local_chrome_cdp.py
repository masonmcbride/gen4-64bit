"""Small localhost-only Chrome test client using the Python standard library."""
import base64
import hashlib
import json
import os
import socket
import struct
import time
import urllib.request
import urllib.parse


class Chrome:
    def __init__(self):
        with urllib.request.urlopen('http://127.0.0.1:9229/json') as response:
            tab = next(tab for tab in json.load(response) if tab['type'] == 'page')
        address = urllib.parse.urlparse(tab['webSocketDebuggerUrl'])
        assert address.hostname in ('localhost', '127.0.0.1')
        self.socket = socket.create_connection((address.hostname, address.port), timeout=15)
        key = base64.b64encode(os.urandom(16)).decode()
        self.socket.sendall((f'GET {address.path} HTTP/1.1\r\nHost: 127.0.0.1:9229\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nOrigin: http://127.0.0.1:9229\r\n\r\n').encode())
        header = b''
        while not header.endswith(b'\r\n\r\n'): header += self.socket.recv(1)
        expected = base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest())
        assert header.split(b'\r\n', 1)[0].startswith(b'HTTP/1.1 101') and expected in header, header.split(b'\r\n', 1)[0]
        self.sequence = 0
        self.documents = []
        self.call('Page.enable')
        self.call('Network.enable')

    def read(self, size):
        data = b''
        while len(data) < size:
            part = self.socket.recv(size-len(data))
            if not part: raise ConnectionError('Local Chrome disconnected')
            data += part
        return data

    def send(self, data, opcode=1):
        mask = os.urandom(4); size = len(data)
        header = bytes([0x80|opcode, 0x80|size]) if size < 126 else bytes([0x80|opcode, 0xfe])+struct.pack('!H', size)
        self.socket.sendall(header+mask+bytes(value ^ mask[index%4] for index, value in enumerate(data)))

    def call(self, method, **parameters):
        self.sequence += 1; identifier = self.sequence
        self.send(json.dumps({'id': identifier, 'method': method, 'params': parameters}).encode())
        fragments = b''
        while True:
            first, second = self.read(2); size = second&127
            if size == 126: size = struct.unpack('!H', self.read(2))[0]
            elif size == 127: size = struct.unpack('!Q', self.read(8))[0]
            assert not second&128
            data = self.read(size); opcode = first&15
            if opcode == 9: self.send(data, 10); continue
            if opcode == 8: raise ConnectionError('Local Chrome closed its test socket')
            if opcode not in (0, 1): continue
            fragments += data
            if not first&128: continue
            message = json.loads(fragments); fragments = b''
            if message.get('method') == 'Network.responseReceived' and message.get('params', {}).get('type') == 'Document':
                response = message['params']['response']
                self.documents.append((response['url'], int(response['status'])))
            if message.get('id') != identifier: continue
            if 'error' in message: raise RuntimeError(message['error'])
            return message.get('result', {})

    def evaluate(self, expression):
        result = self.call('Runtime.evaluate', expression=expression, returnByValue=True)
        if 'exceptionDetails' in result: raise RuntimeError('Browser test expression failed')
        return result['result'].get('value')

    def navigate(self, url):
        assert urllib.parse.urlparse(url).hostname in ('localhost', '127.0.0.1')
        self.call('Page.navigate', url=url)

    def wait(self, expression, timeout=15):
        until = time.monotonic()+timeout
        while time.monotonic() < until:
            value = self.evaluate(expression)
            if value: return value
            time.sleep(.1)
        raise TimeoutError('Local browser page did not reach the expected state')

    def screenshot(self, path):
        result = self.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
        path.write_bytes(base64.b64decode(result['data']))
