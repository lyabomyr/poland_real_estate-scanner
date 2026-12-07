"""A group that became a supergroup must stop costing every run.

Telegram gives an upgraded group a new id and refuses the old one forever
("group chat was upgraded to a supergroup chat", with the new id attached).
From 2 Nov the chat from TG_CHAT_ID failed ~200 messages a run — logged only
as "400 Bad Request" — while the same group, under its new id, received
everything. The old row was still scanned and its queue retried every run.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from scanner.filters import ListingFilter
from scanner.models import Listing
from scanner.pipeline import ChatContext, MultiChatPipeline
from scanner.telegram import TelegramNotifier

_MOVED = {
    "ok": False,
    "error_code": 400,
    "description": "Bad Request: group chat was upgraded to a supergroup chat",
    "parameters": {"migrate_to_chat_id": -1004445294674},
}


def _response(status: int, body: dict):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = body
    return r


def _listing(i: int) -> Listing:
    return Listing(source="morizon", id=str(i), url=f"https://morizon.test/{i}",
                   title=f"flat {i}", price=500_000 + i * 10_000, area=45.0,
                   location=f"Street {i}, District {i}, Kraków, małopolskie")


class NotifierTests(unittest.TestCase):
    def setUp(self) -> None:
        self.notifier = TelegramNotifier(bot_token="123:ABC", chat_id="-5411379431", send_interval=0)

    def test_the_new_id_is_noted_and_nothing_more_is_sent(self) -> None:
        with patch("scanner.telegram.requests.post", return_value=_response(400, _MOVED)) as post:
            self.assertFalse(self.notifier.send(_listing(1)))
            self.assertFalse(self.notifier.send(_listing(2)))
        self.assertEqual("-1004445294674", self.notifier.moved_to)
        self.assertEqual(1, post.call_count, "the old id is not asked again")

    def test_any_other_refusal_says_why(self) -> None:
        body = {"ok": False, "description": "Bad Request: can't parse entities"}
        with patch("scanner.telegram.requests.post", return_value=_response(400, body)):
            with self.assertLogs("scanner.telegram", "ERROR") as logs:
                self.assertFalse(self.notifier.send(_listing(1)))
        self.assertIn("can't parse entities", logs.output[0])
        self.assertIsNone(self.notifier.moved_to, "one bad message is not a dead chat")


class _Repo:
    def __init__(self):
        self.recorded, self.disabled = [], []

    def record_emission(self, chat_id, key, price=None): self.recorded.append(key)
    def set_enabled(self, chat_id, enabled): self.disabled.append((chat_id, enabled))


class PipelineTests(unittest.TestCase):
    def _emit(self, notifier, listings):
        repo = _Repo()
        ctx = ChatContext(
            chat_id="-5411379431", title="t", city="krakow",
            filter=ListingFilter(min_area=0, max_price=10**9),
            scorer=None, sources=[], min_group_size=99, notifier=notifier,
        )
        pipe = MultiChatPipeline([ctx], store=None, repo=repo, dry_run=False)
        pipe._emit(ctx, {"morizon": listings})
        return repo, pipe.stats

    def test_the_old_chat_is_disabled_after_the_first_refusal(self) -> None:
        notifier = TelegramNotifier(bot_token="123:ABC", chat_id="-5411379431", send_interval=0)
        with patch("scanner.telegram.requests.post", return_value=_response(400, _MOVED)) as post:
            repo, stats = self._emit(notifier, [_listing(i) for i in range(5)])
        self.assertEqual([("-5411379431", False)], repo.disabled)
        self.assertEqual(1, post.call_count)
        self.assertEqual(1, stats.send_failed, "the rest of the queue is not even tried")
        self.assertEqual([], repo.recorded, "nothing counts as delivered")

    def test_a_chat_that_works_stays_enabled(self) -> None:
        notifier = TelegramNotifier(bot_token="123:ABC", chat_id="-1004445294674", send_interval=0)
        with patch("scanner.telegram.requests.post", return_value=_response(200, {"ok": True})):
            repo, stats = self._emit(notifier, [_listing(i) for i in range(3)])
        self.assertEqual([], repo.disabled)
        self.assertEqual(3, stats.sent)


if __name__ == "__main__":
    unittest.main()
