import unittest
from unittest import mock

from memebot import rpcclient


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise rpcclient.RpcError(f"HTTP {self.status_code}")


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, json=None, timeout=None):
        self.calls.append(url)
        return self.responses.pop(0)


def fast_client(session, urls=("https://a", "https://b")):
    return rpcclient.RpcClient(urls, session, min_interval=0.0)


class TestRpcClient(unittest.TestCase):
    def test_round_robin(self):
        session = FakeSession([FakeResponse(), FakeResponse(), FakeResponse(), FakeResponse()])
        client = fast_client(session)
        for _ in range(4):
            client.post("getBlockHeight", [])
        self.assertEqual(session.calls, ["https://a", "https://b", "https://a", "https://b"])

    def test_429_then_success_retries_on_other_url(self):
        session = FakeSession([FakeResponse(429), FakeResponse(200)])
        client = fast_client(session)
        with mock.patch.object(rpcclient.time, "sleep"):
            result = client.post("getSignaturesForAddress", ["x", {"limit": 5}])
        self.assertEqual(result, {"ok": True})
        self.assertEqual(session.calls, ["https://a", "https://b"])

    def test_jsonrpc_error_raises_immediately_without_retry(self):
        session = FakeSession([FakeResponse(200, {"jsonrpc": "2.0", "id": 1,
                                                   "error": {"code": -32601, "message": "Method not found"}})])
        client = fast_client(session)
        with self.assertRaises(rpcclient.RpcError):
            client.post("badMethod", [])
        self.assertEqual(len(session.calls), 1)

    def test_all_429_raises_after_retries(self):
        session = FakeSession([FakeResponse(429)] * 10)
        client = rpcclient.RpcClient(["https://a", "https://b"], session, max_retries=2, min_interval=0.0)
        with mock.patch.object(rpcclient.time, "sleep"):
            with self.assertRaises(rpcclient.RpcError):
                client.post("m", [])
        self.assertEqual(len(session.calls), 3)  # 1 + 2 retries

    def test_connection_error_retried(self):
        class FlakySession:
            def __init__(self):
                self.n = 0

            def post(self, url, json=None, timeout=None):
                self.n += 1
                if self.n == 1:
                    raise ConnectionError("boom")
                return FakeResponse(200)

        session = FlakySession()
        client = rpcclient.RpcClient(["https://a"], session, min_interval=0.0)
        with mock.patch.object(rpcclient.time, "sleep"):
            self.assertEqual(client.post("m", []), {"ok": True})
        self.assertEqual(session.n, 2)


if __name__ == "__main__":
    unittest.main()
