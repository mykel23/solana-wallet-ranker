import pytest

from ranker import notify, state, telegram
from ranker.telegram import Telegram, TelegramError, chat_id_from_updates


class FakeSession:
    def __init__(self, replies):
        self.replies, self.calls = replies, []

    def post(self, url, json=None, timeout=None, headers=None):
        method = url.rsplit("/", 1)[1]
        self.calls.append((method, json))
        result = self.replies.get(method, True)

        class R:
            status_code = 200

            def json(self_inner):
                if isinstance(result, Exception):
                    return {"ok": False, "description": str(result)}
                return {"ok": True, "result": result}
        return R()


@pytest.fixture(autouse=True)
def tmp_state(tmp_path, monkeypatch):
    monkeypatch.setenv("RANKER_STATE_DIR", str(tmp_path))
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)


def updates(*chats):
    return [{"update_id": i, "message": {"chat": c, "text": "hi"}} for i, c in enumerate(chats)]


def test_newest_private_chat_wins():
    u = updates({"id": 1, "type": "private"}, {"id": -5, "type": "group"}, {"id": 7, "type": "private"})
    assert chat_id_from_updates(u) == 7
    assert chat_id_from_updates(updates({"id": -5, "type": "group"})) is None


def test_env_chat_id_used_first(monkeypatch):
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "42")
    tg = Telegram("t", session=FakeSession({}))
    assert tg.chat_id() == "42"
    assert tg.session.calls == []


def test_chat_id_detected_then_remembered():
    tg = Telegram("t", session=FakeSession({"getUpdates": updates({"id": 99, "type": "private"})}))
    assert tg.chat_id() == 99
    assert state.load(telegram.STATE_FILE)["chat_id"] == 99
    # a later run doesn't need getUpdates, and a stranger can't take over
    tg2 = Telegram("t", session=FakeSession({"getUpdates": updates({"id": 666, "type": "private"})}))
    assert tg2.chat_id() == 99
    assert tg2.session.calls == []


def test_no_chat_yet_explains_what_to_do():
    tg = Telegram("t", session=FakeSession({"getUpdates": []}))
    with pytest.raises(TelegramError, match="send it any message"):
        tg.chat_id()


def test_direct_delivery_when_bot_not_connected():
    sess = FakeSession({"getWebhookInfo": {"url": ""}, "getUpdates": updates({"id": 5, "type": "private"})})
    how = notify.deliver("ranking", {"top": [], "finished_ts": 1}, Telegram("t", session=sess))
    assert how == "direct"
    sent = [j for m, j in sess.calls if m == "sendMessage"]
    assert sent and sent[0]["chat_id"] == 5 and "Top wallets" in sent[0]["text"]


def test_delivery_through_bot(monkeypatch):
    posted = {}

    class R:
        status_code = 200
        text = "ok"

        def json(self):
            return {"sent": True}

    def fake_post(url, json=None, timeout=None, headers=None):
        posted.update(url=url, json=json, headers=headers)
        return R()
    monkeypatch.setattr(notify.requests, "post", fake_post)
    sess = FakeSession({"getWebhookInfo": {"url": "https://bot.example.workers.dev/telegram"}})
    how = notify.deliver("test", {"ts": 1}, Telegram("tok", session=sess))
    assert how == "bot"
    assert posted["url"] == "https://bot.example.workers.dev/ingest"
    assert posted["headers"]["X-Ranker-Auth"] == notify.derived_secret("tok", "ranker-ingest")
    assert not [m for m, _ in sess.calls if m == "sendMessage"]


def test_derived_secret_known_value():
    # worker/test/auth.test.ts checks the Cloudflare bot computes the same values
    assert notify.derived_secret("123:abc", "ranker-ingest") == \
        "ea73d2f852971a969e3aaaf55c4aa0655f195849e5db0f49b89f40a4ca457849"
    assert notify.derived_secret("123:abc", "telegram-webhook") == \
        "1c778037f1e30a10c6c5c5f54e278ecdbc1ba1e26539780f3b003ccffe4b23b3"
