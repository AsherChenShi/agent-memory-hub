from concurrent.futures import ThreadPoolExecutor
import datetime as dt
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def load_entry_point(name, path):
    loader = SourceFileLoader(name, str(path))
    spec = spec_from_loader(name, loader)
    module = module_from_spec(spec)
    loader.exec_module(module)
    return module


gateway = load_entry_point("bookmark_gateway", ROOT / "bin/agent-memory-message-gateway")
memory = load_entry_point("bookmark_memory", ROOT / "bin/agent-memory-mcp")

KNOWLEDGE_NOTE = """缓存失效设计

缓存用于降低后端数据库的压力，但应用必须明确何时允许用户看到旧数据。商品介绍可以接受短时间延迟，库存扣减与价格结算需要读取有明确一致性保障的数据。
过期时间应根据业务容忍度分别设置。给不同缓存键增加随机过期偏移，可以避免一批缓存同时过期后把查询集中打到数据库。
热点键失效时，先让一个请求刷新缓存，再让其余请求等待结果。也可以在返回旧值的同时后台刷新，前提是业务允许短暂读到旧内容。
主动删除缓存通常安排在数据库事务提交之后，避免其他请求在事务未提交时把旧值重新写入缓存。删除失败时需要可重试，并监控刷新延迟。
例如，使用命中率、回源量和缓存年龄三个指标联合判断策略是否有效。命中率升高时也要检查慢查询和错误率，以免掩盖回源压力。
参考 https://example.com/cache-guide
"""


class FeishuBookmarkTests(unittest.TestCase):
    def setUp(self):
        scratch = self.enter_temp_directory()
        allowlist = scratch / "trusted.yaml"
        allowlist.write_text(
            "users:\n"
            "  - platform: feishu\n"
            "    sender_id: ou_reader\n"
            "    name: reader\n"
            "    weekly_review: true\n"
            "    default_project: reading\n"
            "    permissions: [save, status, retry, review]\n"
            "  - platform: telegram\n"
            "    sender_id: '1001'\n"
            "    name: reader-telegram\n"
            "    default_project: reading\n"
            "    permissions: [save]\n"
            "  - platform: wechat\n"
            "    sender_id: owner@im.wechat.test\n"
            "    name: reader-wechat\n"
            "    default_project: reading\n"
            "    permissions: [save, status, retry, review]\n",
            encoding="utf-8",
        )
        self.patch_values(gateway, {
            "CAPTURE_INBOX": scratch / "captures/inbox",
            "AUDIT_LOG": scratch / "logs/audit.ndjson",
            "RATE_COUNTERS": scratch / "logs/rates.json",
            "TRUSTED_USERS": allowlist,
            "TRUSTED_USERS_LOCAL": scratch / "no-local-config.yaml",
            "process_capture": self.process_capture,
        })
        self.patch_values(memory, {
            "ROOT": scratch,
            "DB_PATH": scratch / "indexes/memory.sqlite",
            "SOURCE_INDEX_PATH": scratch / "indexes/source-index.json",
            "fetch_web_content": self.fetch,
        })
        self.scratch = scratch
        self.fetches = []
        self.blocked = False

    def enter_temp_directory(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return Path(directory.name)

    def patch_values(self, module, values):
        patches = patch.multiple(module, **values)
        patches.start()
        self.addCleanup(patches.stop)

    def fetch(self, url, **_):
        self.fetches.append(url)
        if self.blocked:
            raise memory.FetchBlockedError("fixture verification wall")
        return {"url": url, "title": "Sample public article", "markdown": "Public fixture body.",
                "parser": "fixture", "fetched_at": "2026-11-24T09:00:00",
                "content_type": "text/markdown", "truncated": False}

    def process_capture(self, capture_id, agent, project):
        return memory.run_gateway_capable_cli_command(
            "process-captures", {"capture_id": capture_id, "agent": agent, "project": project},
        )

    def feishu(self, content, *, message_id="om_1", sender_id="ou_reader", chat_type="p2p",
               message_type="text", sender_type="user"):
        message = SimpleNamespace(message_id=message_id, message_type=message_type,
                                  chat_type=chat_type, content=json.dumps(content))
        sender = SimpleNamespace(sender_id=SimpleNamespace(open_id=sender_id), sender_type=sender_type)
        return gateway.feishu_command(SimpleNamespace(event=SimpleNamespace(message=message, sender=sender)))

    def send(self, text, **kwargs):
        return gateway.handle_command(self.feishu({"text": text}, **kwargs))

    def wechat(self, text, message_id="wx_1"):
        return gateway.handle_wechat_event({"sender_id": "owner@im.wechat.test", "direct": True,
                                            "text": text, "message_id": message_id})

    def test_ack_then_recover_queued_capture_and_send_body_receipt(self):
        queued = self.send("https://mp.weixin.qq.com/s/article 阅读理由")
        capture_id = queued["result"]["capture_id"]
        self.assertIn("已存入收藏", gateway.format_phone_reply(queued))
        self.assertEqual(self.fetches, [])
        replies = []

        def send_reply(message_id, body):
            replies.append((message_id, body))
            return True

        gateway.process_feishu_inbox(send_reply)
        gateway.process_feishu_inbox(send_reply)
        self.assertEqual(replies, [("om_1", f"已收录正文：{capture_id}")])
        self.assertEqual(len(self.fetches), 1)
        item = gateway.review_captures("reading")["items"][0]
        self.assertEqual(item["title"], "Sample public article")
        self.assertEqual(item["note"], "阅读理由")
        self.assertIn("Public fixture body.", item["summary"])
        self.assertEqual(len(list((self.scratch / "sources/web").glob("*.md"))), 1)
        self.assertFalse((self.scratch / "wiki").exists())

    def test_post_extracts_anchor_and_never_treats_forwarded_text_as_command(self):
        content = {"title": "/retry not-a-command", "content": [[
            {"tag": "img", "image_key": "https://example.com/image"},
            {"tag": "a", "text": "文章", "href": "https://example.com/article"},
        ]]}
        command = self.feishu({"zh_cn": content}, message_type="post")
        result = gateway.handle_command(command)
        self.assertEqual(result["command"], "save")
        self.assertNotIn("example.com/image", command["raw_text"])
        self.assertIn("example.com/article", command["raw_text"])
        unsupported = gateway.handle_command(self.feishu({"text": "/review"}, message_type="merge_forward"))
        self.assertIn("复制文章链接", unsupported["reply"])
        self.assertEqual(len(list(gateway.CAPTURE_INBOX.glob("cap_*.json"))), 1)

    def test_cross_channel_duplicate_and_message_replay(self):
        original = self.send("https://x.com/someone/status/123?s=20")
        first_id = original["result"]["capture_id"]
        replay = self.send("https://x.com/someone/status/123?s=20")
        self.assertTrue(replay["result"]["replayed"])
        telegram = gateway.normalize_telegram({
            "update_id": 991,
            "message": {"from": {"id": 1001}, "chat": {"type": "private"},
                        "text": "https://twitter.com/someone/status/123?utm_source=test"},
        })
        duplicate = gateway.handle_command(telegram)
        self.assertEqual(duplicate["result"]["capture_id"], first_id)
        self.assertEqual(duplicate["result"]["status"], "duplicate")
        self.assertEqual(self.fetches, [])

    def test_wechat_and_feishu_share_bookmarks_and_use_local_capture(self):
        event = {"sender_id": "owner@im.wechat.test", "direct": True,
                 "text": "/save https://mp.weixin.qq.com/s/sample", "message_id": "wx_1"}
        first = gateway.handle_wechat_event(event)
        self.assertIn("已收录正文", gateway.format_phone_reply(first))
        capture_id = first["result"]["capture_id"]
        duplicate = self.send("https://mp.weixin.qq.com/s/sample", message_id="om_9")
        self.assertEqual(duplicate["result"]["capture_id"], capture_id)
        self.assertEqual(duplicate["result"]["status"], "duplicate")
        review = gateway.handle_wechat_event({**event, "text": "/review"})
        self.assertEqual(review["result"]["items"][0]["capture_id"], capture_id)
        self.assertEqual(len(self.fetches), 1)

    def test_wechat_retains_long_text_and_creates_reviewable_digest(self):
        saved = self.wechat(KNOWLEDGE_NOTE)
        capture = saved["result"]
        self.assertEqual(capture["status"], "processed")
        self.assertEqual(capture["capture_type"], "text")
        self.assertEqual(capture["title"], "缓存失效设计")
        self.assertEqual(len(capture["key_points"]), 3)
        self.assertEqual(self.fetches, [])
        record = json.loads(Path(capture["path"]).read_text(encoding="utf-8"))
        self.assertEqual(record["payload"]["text"], KNOWLEDGE_NOTE)
        source = (self.scratch / capture["source_path"]).read_text(encoding="utf-8")
        self.assertIn(KNOWLEDGE_NOTE, source)
        node = (self.scratch / capture["node_paths"][0]).read_text(encoding="utf-8")
        self.assertIn('status: "proposed"', node)
        self.assertIn("## Key Points", node)
        self.assertIn(capture["summary"], node)
        for point in capture["key_points"]:
            self.assertIn(point.rstrip("…"), KNOWLEDGE_NOTE)
            self.assertIn(point, node)
        reply = gateway.format_phone_reply(saved)
        self.assertIn("已收藏长文｜缓存失效设计", reply)
        self.assertIn(capture["summary"], reply)
        self.assertNotIn(capture["capture_id"], reply)
        repeated = self.wechat(KNOWLEDGE_NOTE.strip(), "wx_2")
        self.assertEqual(repeated["result"]["capture_id"], capture["capture_id"])
        self.assertIn("已在收藏中｜缓存失效设计", gateway.format_phone_reply(repeated))
        self.assertIn(capture["summary"], gateway.format_phone_reply(repeated))
        self.assertEqual(len(list((self.scratch / "sources/conversations").glob("*.md"))), 1)
        self.assertFalse((self.scratch / "wiki").exists())
        review = self.wechat("/review")
        self.assertIn("缓存失效设计", gateway.format_phone_reply(review))
        self.assertEqual(review["result"]["items"][0]["url"], "")
        self.wechat(f"/review read {capture['capture_id']}")
        self.assertEqual(self.wechat("/review")["result"]["items"], [])

    def test_wechat_only_auto_saves_text_with_several_knowledge_points(self):
        chat = "今天下班之后我大概七点半到地铁站，你看到消息就给我打个电话。"
        for text in ("今天下班几点？", chat * 15, f"/ask {KNOWLEDGE_NOTE}", "甲" * 24_001, "/save"):
            with self.subTest(text=text[:40]):
                self.assertFalse(self.wechat(text)["ok"])
        self.assertEqual(list(gateway.CAPTURE_INBOX.glob("cap_*.json")), [])
        saved = self.wechat("/save 出差报销凭证要保留原件。")
        self.assertIn("出差报销凭证要保留原件。", gateway.format_phone_reply(saved))
        self.assertEqual(saved["result"]["capture_type"], "text")

    def test_wechat_short_inline_heading_is_distinct_from_the_summary(self):
        single_line = KNOWLEDGE_NOTE.strip().replace("\n\n", "。", 1).replace("\n", "")
        result = self.wechat(single_line)
        capture = result["result"]
        self.assertEqual(capture["title"], "缓存失效设计")
        self.assertIn("已收藏长文｜缓存失效设计\n内容概括：", gateway.format_phone_reply(result))
        self.assertNotEqual(capture["summary"].rstrip("。"), capture["title"])

    def test_wechat_knowledge_text_checks_for_credentials_before_queueing(self):
        dummy_key_marker = "-----BEGIN " + "PRIVATE KEY-----"
        result = self.wechat(f"{KNOWLEDGE_NOTE}\n{dummy_key_marker}")
        self.assertFalse(result["ok"])
        self.assertIn("可能含有凭据", result["reply"])
        self.assertEqual(list(gateway.CAPTURE_INBOX.glob("cap_*.json")), [])

    def test_wechat_text_can_retry_without_leaving_an_extra_source(self):
        with patch.object(memory, "refresh_index", side_effect=OSError("fixture index failure")):
            failed = self.wechat(KNOWLEDGE_NOTE)["result"]
        self.assertEqual(failed["status"], "failed")
        retried = self.wechat(f"/retry {failed['capture_id']}", "wx_2")
        self.assertEqual(retried["result"]["status"], "processed")
        self.assertIn("已收藏长文｜缓存失效设计", gateway.format_phone_reply(retried))
        self.assertEqual(len(list((self.scratch / "sources/conversations").glob("*.md"))), 1)

    def test_link_receipt_uses_article_body_and_omits_capture_id(self):
        article = {
            "url": "https://example.com/cache-guide", "title": "缓存失效设计",
            "markdown": "# 缓存失效设计\n\n作者：平台团队\n\n点击上方关注公众号\n\n"
                        + KNOWLEDGE_NOTE.split("\n\n", 1)[1],
            "parser": "fixture", "fetched_at": "2026-11-24T09:00:00", "content_type": "text/markdown",
            "truncated": False,
        }
        with patch.object(memory, "fetch_web_content", return_value=article) as fetch:
            saved = self.wechat("https://example.com/cache-guide\n我的备注是下周有空再读")
        fetch.assert_called_once()
        reply = gateway.format_phone_reply(saved)
        self.assertIn("已收录正文｜缓存失效设计", reply)
        self.assertIn("内容概括", reply)
        self.assertEqual(reply.count("• "), 3)
        for value in ("作者", "关注公众号", "下周有空再读", saved["result"]["capture_id"]):
            self.assertNotIn(value, reply)

    def test_technical_article_keeps_code_in_source_and_summarizes_prose(self):
        html = """<title>Time zone data</title><main>
        <p>The module provides access to the IANA time zone database.</p>
        <pre><span>zone</span><span> </span><span>=</span> zoneinfo.ZoneInfo("Europe/Berlin")
    describe(zone, format="The time zone data for the selected time zone.")
        </pre>
        <dl><dt>reset_time_zone_data ( to = None , reset = True ) ¶</dt></dl>
        <p>On systems without bundled zone data, the library falls back to the tzdata package.</p>
        <p>Cache entries preserve object identity across calls to the same constructor.</p>
        </main>"""
        article = {**self.fetch("https://example.com/zoneinfo"), **memory.html_to_markdown(html)}
        with patch.object(memory, "fetch_web_content", return_value=article):
            result = self.wechat(article["url"])
        source = (self.scratch / result["result"]["source_path"]).read_text(encoding="utf-8")
        self.assertIn('zone = zoneinfo.ZoneInfo("Europe/Berlin")', source)
        self.assertIn('    describe(zone, format=', source)
        reply = gateway.format_phone_reply(result)
        self.assertIn("IANA time zone database", reply)
        self.assertIn("tzdata package", reply)
        self.assertNotIn("Europe/Berlin", reply)
        self.assertNotIn("selected time zone", reply)
        self.assertNotIn("reset_time_zone_data", reply)

    def test_blocked_wechat_url_never_reports_a_body_summary(self):
        self.blocked = True
        url = "https://mp.weixin.qq.com/s/unavailable"
        saved = self.wechat(url)
        reply = gateway.format_phone_reply(saved)
        self.assertIn("正文待补", reply)
        self.assertNotIn("内容概括", reply)
        self.assertNotIn(saved["result"]["capture_id"], reply)
        self.blocked = False
        retried = self.wechat(f"/retry {saved['result']['capture_id']}")
        self.assertIn("Public fixture body.", gateway.format_phone_reply(retried))

    def test_wechat_requires_trusted_private_sender_and_forbids_other_projects(self):
        valid = {"sender_id": "owner@im.wechat.test", "direct": True,
                 "message_id": "wx_1", "text": "https://example.com/read"}
        for override in ({"direct": False}, {"sender_id": "stranger@im.wechat.test"}):
            self.assertEqual(gateway.handle_wechat_event({**valid, **override})["status"], "unauthorized")
        result = gateway.handle_wechat_event({**valid, "text": "/context read my memory"})
        self.assertEqual(result["status"], "error")
        self.assertEqual(list(gateway.CAPTURE_INBOX.glob("cap_*.json")), [])
        unrelated = {"platform": "local", "payload": {"text": "https://example.com/private"}}
        other = gateway.queue_capture(unrelated, {"name": "reader", "default_project": "another-project"})
        for command in ("/retry", "/status"):
            result = gateway.handle_wechat_event({**valid, "text": f"{command} {other['capture_id']}"})
            self.assertEqual(result["reply"], "没有找到这条收藏。")
        self.assertEqual(self.fetches, [])

    def test_concurrent_submissions_share_one_capture(self):
        with ThreadPoolExecutor(max_workers=5) as executor:
            results = list(executor.map(
                lambda i: self.send(f"https://example.com/article?utm_source={i}", message_id=f"om_{i}"),
                range(8),
            ))
        self.assertEqual(len({r["result"]["capture_id"] for r in results}), 1)
        self.assertEqual(len(list(gateway.CAPTURE_INBOX.glob("cap_*.json"))), 1)

    def test_blocked_fetch_can_be_retried_without_duplicate_sources(self):
        self.blocked = True
        queued = self.send("https://mp.weixin.qq.com/s/blocked")["result"]
        replies = []
        gateway.process_feishu_inbox(lambda _message, body: replies.append(body) or True)
        self.assertIn("已存链接，正文待补", replies[0])
        capture_id = queued["capture_id"]
        blocked = gateway.capture_status(capture_id)
        self.blocked = False
        retry = self.send(f"/retry {capture_id}", message_id="om_2")["result"]
        self.assertEqual(retry["fetch_status"], "fetched")
        self.assertEqual(retry["source_id"], blocked["source_id"])
        self.assertEqual(len(list((self.scratch / "sources/web").glob("*.md"))), 1)

    def test_review_defers_reads_archives_and_limits_to_three(self):
        ids = [self.send(f"https://example.com/{i}", message_id=f"om_{i}")["result"]["capture_id"]
               for i in range(5)]
        today = dt.date(2026, 11, 24)
        self.assertEqual(len(gateway.review_captures("reading", today=today)["items"]), 3)
        self.assertEqual(gateway.review_captures("other", f"archive {ids[0]}")["message"], "未找到这条收藏。")
        for action, capture_id in zip(("read", "archive", "later"), ids):
            gateway.review_captures("reading", f"{action} {capture_id}", today=today)
        items = gateway.review_captures("reading", today=today)["items"]
        self.assertEqual({item["capture_id"] for item in items}, set(ids[3:]))
        next_week = gateway.review_captures("reading", today=today + dt.timedelta(days=7))["items"]
        self.assertEqual({item["capture_id"] for item in next_week}, set(ids[2:]))

    def test_weekly_digest_once_and_only_for_opted_in_user(self):
        self.send("https://example.com/article")
        messages = []

        def send_message(*args):
            messages.append(args)
            return True

        monday = dt.datetime(2026, 11, 23, tzinfo=dt.timezone.utc)
        gateway.send_weekly_reviews(send_message, monday)
        self.assertEqual(messages, [])
        gateway.send_weekly_reviews(send_message, monday + dt.timedelta(hours=1))
        gateway.send_weekly_reviews(send_message, monday + dt.timedelta(days=1))
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0][0], "ou_reader")
        self.assertIn("https://example.com/article", messages[0][1])

    def test_untrusted_sender_and_bot_events_never_save_and_group_review_is_denied(self):
        self.assertEqual(self.send("https://example.com", sender_id="ou_unknown")["status"], "unauthorized")
        self.assertEqual(self.send("https://example.com", sender_type="app")["status"], "ignored")
        self.assertEqual(self.send("/review", chat_type="group")["status"], "forbidden")
        self.assertEqual(self.send("/status ../../outside")["status"], "error")
        self.assertEqual(list(gateway.CAPTURE_INBOX.glob("cap_*.json")), [])
