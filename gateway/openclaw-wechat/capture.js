import { spawn } from "node:child_process";
import { isAbsolute } from "node:path";

const WECHAT_CHANNEL = "openclaw-weixin";

function runCapture(gatewayPath, event) {
  return new Promise((resolve, reject) => {
    const child = spawn(gatewayPath, ["wechat-event"], {
      stdio: ["pipe", "pipe", "ignore"],
      timeout: 120_000,
      shell: false,
    });
    let output = "";
    child.stdout.setEncoding("utf8");
    child.stdout.on("data", (chunk) => {
      output += chunk;
      if (output.length > 16_000) {
        child.kill();
        reject(new Error("Capture response exceeds the limit."));
      }
    });
    child.on("error", reject);
    child.stdin.on("error", reject);
    child.once("close", (code) => {
      if (code !== 0) {
        reject(new Error("Capture gateway failed."));
        return;
      }
      try {
        const response = JSON.parse(output);
        if (typeof response.reply !== "string") {
          throw new Error("Invalid capture response.");
        }
        resolve(response.reply);
      } catch (error) {
        reject(error);
      }
    });
    child.stdin.end(JSON.stringify(event));
  });
}

export function makeHandler(gatewayPath, capture = runCapture) {
  if (typeof gatewayPath !== "string" || !isAbsolute(gatewayPath)) {
    throw new Error("Agent Memory requires an absolute gatewayPath.");
  }
  return async (event, context) => {
    if ((context.channelId || event.channel) !== WECHAT_CHANNEL) {
      return undefined;
    }
    if (event.isGroup) {
      return { handled: true };
    }
    // Tencent's direct channel sets OriginatingTo to the sender, but can omit SenderId.
    const senderId = context.senderId || event.senderId || context.conversationId;
    const owner = typeof senderId === "string" ? senderId.replace(/^openclaw-weixin:/, "") : "";
    if (!/^[A-Za-z0-9_.-]+@im\.wechat$/.test(owner)) {
      return { handled: true };
    }
    try {
      const text = await capture(gatewayPath, {
        sender_id: owner,
        message_id: context.messageId || event.messageId,
        text: event.content || event.body,
        direct: true,
      });
      return text ? { handled: true, text } : { handled: true };
    } catch {
      return { handled: true, text: "暂时无法读取收藏处理结果，可发 /review 核对后再试。" };
    }
  };
}

export function registerCapture(api) {
  api.on("before_dispatch", makeHandler(api.pluginConfig?.gatewayPath), { timeoutMs: 125_000 });
}
