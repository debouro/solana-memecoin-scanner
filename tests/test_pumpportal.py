import asyncio
import inspect
import json
import unittest

import websockets

from memebot.sources.pumpportal_ws import PumpPortalSource


class FakeWs:
    def __init__(self, messages):
        self._messages = messages
        self.sent = []

    async def send(self, data):
        self.sent.append(json.loads(data))

    def __aiter__(self):
        async def gen():
            for m in self._messages:
                yield m
        return gen()


class FakeConnect:
    def __init__(self, ws):
        self._ws = ws

    async def __aenter__(self):
        return self._ws

    async def __aexit__(self, *exc):
        return False


class TestPumpPortal(unittest.TestCase):
    def test_default_topics_include_trade(self):
        topics = inspect.signature(PumpPortalSource.subscribe).parameters["topics"].default
        self.assertIn("subscribeNewToken", topics)
        self.assertIn("subscribeTrade", topics)
        self.assertIn("subscribeMigration", topics)

    def test_subscribe_sends_topics_and_yields_events(self):
        ws = FakeWs([json.dumps({"txType": "buy", "mint": "M", "signature": "s1"})])
        orig = websockets.connect
        websockets.connect = lambda url: FakeConnect(ws)
        try:
            async def collect():
                out = []
                async for ev in PumpPortalSource("wss://example.invalid").subscribe():
                    out.append(ev)
                return out

            events = asyncio.run(collect())
        finally:
            websockets.connect = orig
        self.assertEqual(
            [m["method"] for m in ws.sent],
            ["subscribeNewToken", "subscribeTrade", "subscribeMigration"],
        )
        self.assertEqual(events, [{"txType": "buy", "mint": "M", "signature": "s1"}])


if __name__ == "__main__":
    unittest.main()
