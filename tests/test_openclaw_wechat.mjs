import assert from "node:assert/strict";
import test from "node:test";
import { makeHandler, registerCapture } from "../gateway/openclaw-wechat/capture.js";

const context = { channelId: "openclaw-weixin", senderId: "openclaw-weixin:reader" + "@" + "im.wechat", messageId: "msg-1" };

test("uses the verified channel, direct sender, and message ID for the local capture", async () => {
  const handler = makeHandler("/local/gateway", async (path, payload) => {
    assert.equal(path, "/local/gateway");
    assert.deepEqual(payload, {
      sender_id: "reader" + "@" + "im.wechat",
      message_id: "msg-1",
      text: "https://mp.weixin.qq.com/s/test",
      direct: true,
    });
    return "已收录正文";
  });
  const result = await handler({ content: "https://mp.weixin.qq.com/s/test", body: "Channel wrapper" }, context);
  assert.deepEqual(result, { handled: true, text: "已收录正文" });
});

test("Tencent's direct channel supplies the owner as the conversation when SenderId is absent", async () => {
  const handler = makeHandler("/local/gateway", async (_path, payload) => {
    assert.equal(payload.sender_id, "reader" + "@" + "im.wechat");
    assert.equal(payload.text, "/review");
    return "待回顾收藏";
  });
  const direct = { channelId: "openclaw-weixin", conversationId: "reader" + "@" + "im.wechat", messageId: "msg-2" };
  assert.deepEqual(await handler({ content: "/review" }, direct), { handled: true, text: "待回顾收藏" });
  assert.deepEqual(await handler({ content: "/review", isGroup: true }, direct), { handled: true });
  assert.deepEqual(await handler({ content: "/review" }, { ...direct, conversationId: "channel-group" }), { handled: true });
});

test("does not dispatch other channels or group messages to the gateway", async () => {
  const handler = makeHandler("/local/gateway", () => assert.fail("Must not call the gateway"));
  assert.equal(await handler({}, { ...context, channelId: "telegram" }), undefined);
  assert.deepEqual(await handler({ isGroup: true }, context), { handled: true });
  assert.deepEqual(await handler({}, { channelId: "openclaw-weixin" }), { handled: true });
});

test("claims WeChat turns even when capture is denied or the local gateway fails", async () => {
  const denied = makeHandler("/local/gateway", async () => "");
  assert.deepEqual(await denied({ content: "/review" }, context), { handled: true });
  const failed = makeHandler("/local/gateway", async () => { throw new Error("internal detail"); });
  const result = await failed({ content: "/review" }, context);
  assert.equal(result.handled, true);
  assert.match(result.text, /\/review/);
  assert.doesNotMatch(result.text, /internal detail/);
});

test("registers an inbound dispatch handler and checks that the gateway path is absolute", () => {
  assert.throws(() => makeHandler("./gateway"), /absolute/);
  let registered;
  registerCapture({
    pluginConfig: { gatewayPath: "/local/gateway" },
    on(hook, handler) {
      registered = hook;
      assert.equal(typeof handler, "function");
    },
  });
  assert.equal(registered, "before_dispatch");
});
