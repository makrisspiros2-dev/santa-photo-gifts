"""WebSocket hub: tells the admin screen and the TV that something changed."""
import asyncio
import json


class Hub:
    def __init__(self):
        self.clients = {}  # websocket -> role
        self.loop = None

    def bind(self, loop):
        self.loop = loop

    async def add(self, ws, role):
        self.clients[ws] = role

    def remove(self, ws):
        self.clients.pop(ws, None)

    async def _send_all(self, msg):
        data = json.dumps(msg)
        for ws, role in list(self.clients.items()):
            if msg.get("to") and role not in msg["to"]:
                continue
            try:
                await ws.send_text(data)
            except Exception:
                self.remove(ws)

    def notify(self, type_, to=None, **payload):
        """Thread-safe: may be called from request threads or the event loop."""
        if self.loop is None:
            return
        msg = dict(payload, type=type_)
        if to:
            msg["to"] = to
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is self.loop:
            self.loop.create_task(self._send_all(msg))
        else:
            asyncio.run_coroutine_threadsafe(self._send_all(msg), self.loop)


hub = Hub()
