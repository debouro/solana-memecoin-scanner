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

    def test_default_max_retries_is_1(self):
        # un seul retry par défaut : un 429 coûte peu cher (le coin sera revu au cycle suivant)
        import inspect
        sig = inspect.signature(rpcclient.RpcClient.__init__)
        self.assertEqual(sig.parameters["max_retries"].default, 1)

    def test_concurrent_posts_round_robin_sans_casse(self):
        # appels parallèles depuis plusieurs threads : pas de crash, urls réparties
        import threading
        session = FakeSession([FakeResponse(200, {"result": 1})] * 64)
        client = rpcclient.RpcClient(["https://a", "https://b"], session, min_interval=0.0)
        errors = []

        def worker():
            try:
                for _ in range(8):
                    client.post("x", [])
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(session.calls), 64)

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

    def test_http_403_retried_on_other_url(self):
        # RÉGRESSION : un 403 (blocage IP, page HTML) ne devait pas faire échouer
        # l'appel alors qu'un autre endpoint aurait répondu
        session = FakeSession([FakeResponse(403), FakeResponse(200)])
        client = fast_client(session)
        with mock.patch.object(rpcclient.time, "sleep"):
            result = client.post("getTransaction", ["sig"])
        self.assertEqual(result, {"ok": True})
        self.assertEqual(session.calls, ["https://a", "https://b"])

    def test_non_json_body_retried_on_other_url(self):
        # RÉGRESSION : corps non-JSON (réponse vide / HTML) -> retry endpoint suivant
        # (c'est l'erreur "Expecting value: line 1 column 1 (char 0)" vue en prod)
        class HtmlResponse(FakeResponse):
            def json(self):
                raise ValueError("Expecting value: line 1 column 1 (char 0)")

        session = FakeSession([HtmlResponse(200), FakeResponse(200)])
        client = fast_client(session)
        with mock.patch.object(rpcclient.time, "sleep"):
            result = client.post("getSignaturesForAddress", ["x"])
        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(session.calls), 2)


if __name__ == "__main__":
    unittest.main()


class TestRpcUsageCounters(unittest.TestCase):
    def test_usage_counted_per_method_and_host(self):
        session = FakeSession([FakeResponse(), FakeResponse(), FakeResponse(200, {
            "jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "Method not found"}})])
        client = rpcclient.RpcClient(
            ["https://rpc.helius.xyz/x", "https://solana-mainnet.g.alchemy.com/y"],
            session, min_interval=0.0,
        )
        client.post("getBlockHeight", [])
        client.post("getTransaction", ["sig1"], prefer="alchemy")
        with self.assertRaises(rpcclient.RpcError):
            client.post("badMethod", [])
        self.assertEqual(client.usage.get("getBlockHeight@helius"), 1)
        self.assertEqual(client.usage.get("getTransaction@alchemy"), 1)
        self.assertEqual(client.usage.get("badMethod@alchemy#rpc_error"), 1)

    def test_usage_counts_total_failures(self):
        session = FakeSession([FakeResponse(429), FakeResponse(500)])
        client = fast_client(session, urls=("https://rpc.helius.xyz/x",))
        with mock.patch.object(rpcclient.time, "sleep"):
            with self.assertRaises(rpcclient.RpcError):
                client.post("getSignaturesForAddress", ["x"])
        self.assertEqual(client.usage.get("getSignaturesForAddress@helius#fail"), 1)
        self.assertNotIn("getSignaturesForAddress@helius", client.usage)
