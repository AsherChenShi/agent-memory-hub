#!/usr/bin/env ruby
# frozen_string_literal: true

require "json"
require "open3"
require "tempfile"
require "fileutils"

ROOT = File.expand_path("..", __dir__)
GATEWAY = File.join(ROOT, "bin", "agent-memory-message-gateway")
MCP = File.join(ROOT, "bin", "agent-memory-mcp")

CHECKS = []
CLEANUP_PATHS = []

at_exit do
  CLEANUP_PATHS.each { |path| FileUtils.rm_f(path) }
end

def check(name)
  yield
  CHECKS << [name, true, nil]
rescue StandardError => e
  CHECKS << [name, false, e.message]
end

def assert(condition, message)
  raise message unless condition
end

def run(*cmd)
  stdout, stderr, status = Open3.capture3(*cmd)
  raise "#{cmd.join(' ')} failed: #{stderr.strip}" unless status.success?

  stdout
end

def run_json(*cmd)
  JSON.parse(run(*cmd))
end

def with_json_file(payload)
  file = Tempfile.new(["agent-memory-message", ".json"])
  file.write(JSON.generate(payload))
  file.flush
  yield file.path
ensure
  file&.close
  file&.unlink
end

check("Phase 1 checks still pass") do
  output = run("ruby", File.join(ROOT, "scripts", "phase1_check.rb"))
  assert(output.include?("Phase 1 validation passed"), "Phase 1 validation did not pass")
end

check("gateway configuration files exist") do
  %w[gateway/trusted-users.yaml gateway/trusted-users.local.example.yaml gateway/command-routes.yaml].each do |path|
    assert(File.file?(File.join(ROOT, path)), "missing #{path}")
  end
end

check("local trusted-user override is gitignored") do
  local_path = File.join(ROOT, "gateway", "trusted-users.local.yaml")
  ignored = run("git", "-C", ROOT, "check-ignore", local_path)
  assert(ignored.include?("trusted-users.local.yaml"), "trusted-users.local.yaml should be gitignored")
end

check("memory.answer CLI returns source IDs") do
  result = run_json(MCP, "answer", "SQLite FTS5", "--agent", "local", "--project", "example-project", "--max-results", "3")
  assert(result.fetch("answer").include?("SQLite"), "answer missing query context")
  assert(result.fetch("source_ids").any?, "answer missing source IDs")
end

check("local /ask routes to memory.answer") do
  result = run_json(GATEWAY, "local", "--sender-id", "local_test", "--text", "/ask SQLite FTS5")
  assert(result.fetch("ok") == true, "local /ask was not ok")
  assert(result.fetch("route") == "memory.answer", "local /ask wrong route")
  assert(result.dig("result", "source_ids").any?, "local /ask missing source IDs")
end

check("local /search routes to memory.search") do
  result = run_json(GATEWAY, "local", "--sender-id", "local_test", "--text", "/search memory")
  assert(result.fetch("route") == "memory.search", "local /search wrong route")
  assert(result.dig("result", "items").any?, "local /search missing items")
end

check("local /context routes to memory.context_pack") do
  result = run_json(GATEWAY, "local", "--sender-id", "local_test", "--text", "/context Update Example Project docs")
  assert(result.fetch("route") == "memory.context_pack", "local /context wrong route")
  assert(result.dig("result", "content").include?("Agent Memory Context Pack"), "context pack missing content")
end

check("phone /ask reply is compact") do
  result = run_json(GATEWAY, "local", "--sender-id", "local_test", "--text", "/ask SQLite FTS5", "--phone-reply")
  reply = result.fetch("reply")
  assert(reply.include?("Refs:"), "phone /ask should include refs")
  assert(!reply.include?("Relevant memory:"), "phone /ask should not include raw memory dump")
  assert(reply.length < 900, "phone /ask reply is too long")
end

check("phone /context reply is summarized") do
  result = run_json(GATEWAY, "local", "--sender-id", "local_test", "--text", "/context Update Example Project docs", "--phone-reply")
  reply = result.fetch("reply")
  assert(reply.include?("已生成上下文包"), "phone /context missing compact status")
  assert(!reply.include?("## Hard Rules"), "phone /context should not include full context pack")
  assert(reply.length < 700, "phone /context reply is too long")
end

check("local /save queues capture and /status can read it") do
  result = run_json(GATEWAY, "local", "--sender-id", "local_test", "--text", "/save https://example.com/phase-15-test")
  capture_id = result.dig("result", "capture_id")
  assert(capture_id, "/save missing capture_id")
  capture_path = result.dig("result", "path")
  assert(File.exist?(capture_path), "capture file missing")
  CLEANUP_PATHS << capture_path
  ignored = run("git", "-C", ROOT, "check-ignore", capture_path)
  assert(ignored.include?(capture_id), "capture inbox file should be gitignored")

  status = run_json(GATEWAY, "local", "--sender-id", "local_test", "--text", "/status #{capture_id}")
  assert(status.dig("result", "status") == "queued", "/status did not return queued")

  status_with_punctuation = run_json(GATEWAY, "local", "--sender-id", "local_test", "--text", "/status #{capture_id}.")
  assert(status_with_punctuation.dig("result", "status") == "queued", "/status should ignore trailing punctuation")
end

check("local /retry reports not_found for unknown capture") do
  result = run_json(GATEWAY, "local", "--sender-id", "local_test", "--text", "/retry cap_00000000T000000_deadbeefdeadbeef")
  assert(result.fetch("ok") == true, "local /retry was not ok")
  assert(result.fetch("route") == "capture.retry", "local /retry wrong route")
  assert(result.dig("result", "status") == "not_found", "/retry unknown id should be not_found")
end

check("local /report summarizes today's captures without queuing") do
  result = run_json(GATEWAY, "local", "--sender-id", "local_test", "--text", "/report today")
  assert(result.fetch("route") == "report.daily_summary", "local /report wrong route")
  payload = result.fetch("result")
  assert(payload.fetch("date") == Time.now.strftime("%Y-%m-%d"), "/report today should target today")
  assert(payload.key?("total") && payload.key?("by_status"), "/report missing summary fields")

  reply = run_json(GATEWAY, "local", "--sender-id", "local_test", "--text", "/report not-a-date")
  assert(reply.fetch("ok") == false, "/report invalid date should return ok=false")
  assert(reply.fetch("status") == "error", "/report invalid date should surface an error status")
end

check("untrusted local sender is rejected") do
  result = run_json(GATEWAY, "local", "--sender-id", "not_trusted", "--text", "/ask memory")
  assert(result.fetch("ok") == false, "untrusted sender should be rejected")
  assert(result.fetch("status") == "unauthorized", "untrusted sender status should be unauthorized")
end

check("Telegram update connector parses trusted command") do
  payload = {
    "update_id" => 1001,
    "message" => {
      "from" => {"id" => "telegram_test_user"},
      "chat" => {"type" => "private"},
      "text" => "/ask SQLite FTS5"
    }
  }
  with_json_file(payload) do |path|
    result = run_json(GATEWAY, "telegram-update", "--json", path)
    assert(result.fetch("platform") == "telegram", "wrong platform")
    assert(result.fetch("route") == "memory.answer", "telegram /ask wrong route")
  end
end

check("Feishu event connector parses trusted command") do
  payload = {
    "event" => {
      "message_id" => "msg_test_1",
      "sender" => {"sender_id" => {"open_id" => "feishu_test_user"}},
      "message" => {"chat_type" => "p2p", "content" => JSON.generate({"text" => "/search memory"})}
    }
  }
  with_json_file(payload) do |path|
    result = run_json(GATEWAY, "feishu-event", "--json", path)
    assert(result.fetch("platform") == "feishu", "wrong platform")
    assert(result.fetch("route") == "memory.search", "feishu /search wrong route")
  end
end

check("group non-command messages are ignored") do
  result = run_json(GATEWAY, "local", "--sender-id", "local_test", "--chat-type", "group", "--text", "plain group chatter")
  assert(result.fetch("status") == "ignored", "group non-command should be ignored")
end

check("audit log is redacted and gitignored") do
  log_path = File.join(ROOT, "logs", "gateway-audit.ndjson")
  assert(File.exist?(log_path), "audit log was not written")
  content = File.read(log_path)
  assert(!content.include?("SQLite FTS5"), "audit log should not contain raw message text")
  ignored = run("git", "-C", ROOT, "check-ignore", log_path)
  assert(ignored.include?("gateway-audit.ndjson"), "audit log should be gitignored")
end

failures = CHECKS.reject { |(_, ok, _)| ok }
CHECKS.each do |name, ok, message|
  if ok
    puts "PASS #{name}"
  else
    puts "FAIL #{name}: #{message}"
  end
end

if failures.empty?
  puts "\nPhase 1.5 validation passed (#{CHECKS.size} checks)."
else
  warn "\nPhase 1.5 validation failed (#{failures.size} failures)."
  exit 1
end
