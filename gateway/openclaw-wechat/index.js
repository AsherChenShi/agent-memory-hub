import { definePluginEntry } from "openclaw/plugin-sdk/plugin-entry";
import { registerCapture } from "./capture.js";

export default definePluginEntry({
  id: "agent-memory-wechat-capture",
  name: "Agent Memory WeChat Capture",
  description: "Save links shared privately through WeChat.",
  register: registerCapture,
});
