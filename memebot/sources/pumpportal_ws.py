"""PumpPortal (WebSocket) : créations de nouveaux tokens pump.fun, trades et migrations."""

import json

import websockets


class PumpPortalSource:
    def __init__(self, ws_url: str):
        self.ws_url = ws_url

    async def subscribe(self, topics=("subscribeNewToken", "subscribeTrade", "subscribeMigration")):
        async with websockets.connect(self.ws_url) as ws:
            for topic in topics:
                await ws.send(json.dumps({"method": topic}))
            async for raw in ws:
                yield json.loads(raw)
