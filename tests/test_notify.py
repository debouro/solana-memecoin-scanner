

def test_callback_button_uses_callback_data(tmp_path, monkeypatch):
    import memebot.notify as n
    captured = {}
    class R:
        status_code = 200
        def json(self): return {"ok": True}
        def raise_for_status(self): pass
    def fake_post(url, json=None, timeout=None):
        captured.update(json)
        return R()
    monkeypatch.setattr(n.requests, "post", fake_post)
    n.send_telegram_message("tok", -100, "hi", buttons=[[("Rug", "cb:rugtest:rug:M1"), ("X", "https://x.co")]])
    kb = captured["reply_markup"]["inline_keyboard"][0]
    assert kb[0] == {"text": "Rug", "callback_data": "rugtest:rug:M1"}
    assert kb[1] == {"text": "X", "url": "https://x.co"}
