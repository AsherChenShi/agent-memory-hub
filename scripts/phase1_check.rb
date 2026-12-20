#!/usr/bin/env ruby
# frozen_string_literal: true

require "json"
require "open3"

ROOT = File.expand_path("..", __dir__)
BIN = File.join(ROOT, "bin", "agent-memory-mcp")
CODEX_CONFIG = File.join(Dir.home, ".codex", "config.toml")

CHECKS = []
# See phase0_check.rb: CI runners can't satisfy machine-specific assertions
# (installed Codex CLI, ~/.codex/config.toml), so those skip under CI.
CI = ENV["CI"] == "true" || ENV["GITHUB_ACTIONS"] == "true"

def check(name, skip_in_ci: false)
  if skip_in_ci && CI
    CHECKS << [name, :skip, "machine-specific; skipped under CI"]
    return
  end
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

def read_mcp_response(stdout)
  headers = {}
  loop do
    line = stdout.gets
    raise "MCP server closed stdout" if line.nil?

    line = line.strip
    break if line.empty?

    key, value = line.split(":", 2)
    headers[key.downcase] = value.strip
  end
  length = headers.fetch("content-length").to_i
  JSON.parse(stdout.read(length))
end

def write_mcp_request(stdin, id, method, params = nil)
  payload = {"jsonrpc" => "2.0", "id" => id, "method" => method}
  payload["params"] = params if params
  body = JSON.generate(payload)
  stdin.write("Content-Length: #{body.bytesize}\r\n\r\n#{body}")
  stdin.flush
end

check("Phase 0 checks still pass") do
  output = run("ruby", File.join(ROOT, "scripts", "phase0_check.rb"))
  assert(output.include?("Phase 0 validation passed"), "Phase 0 validation did not pass")
end

check("index command builds SQLite FTS index") do
  result = run_json(BIN, "index")
  assert(result.fetch("total") >= 15, "expected at least 15 indexed memories")
  db = File.join(ROOT, "indexes", "memory.sqlite")
  assert(File.exist?(db), "memory.sqlite was not created")
end

check("search command returns policy-filtered results") do
  result = run_json(BIN, "search", "SQLite FTS5", "--agent", "codex", "--limit", "5")
  assert(result.fetch("count") > 0, "expected search results")
  paths = result.fetch("items").map { |item| item.fetch("path") }
  assert(paths.none? { |path| path.start_with?("evals/") }, "eval files must not be indexed")
end

check("get command reads project rules") do
  result = run_json(BIN, "get", "project_example_rules", "--agent", "codex")
  item = result.fetch("item")
  assert(item.fetch("access") == "allow", "project rules should be readable")
  assert(item.fetch("body").include?("Do not store secrets"), "project rules body missing expected safety rule")
end

check("antigravity, workbuddy and gemini_cli read project rules while gemini web/app is denied") do
  %w[antigravity agy workbuddy workbuddy-ai gemini_cli gemini-cli].each do |agent_id|
    res = run_json(BIN, "get", "project_example_rules", "--agent", agent_id)
    assert(res.dig("item", "access") == "allow", "#{agent_id} should read project-public rules")
  end
  denied = run_json(BIN, "get", "project_example_rules", "--agent", "gemini")
  assert(denied.fetch("access") == "deny", "gemini (App/Web) must be denied project-public rules")
  _out, _err, status = Open3.capture3(
    "python3", BIN, "propose-write",
    "--title", "Denied probe",
    "--type", "decision",
    "--body", "Should be refused for write_mode none",
    "--agent", "gemini"
  )
  assert(!status.success?, "gemini (App/Web) with write_mode=none must be refused on propose-write")
end

check("context-pack command is scoped and redacts private profile") do
  # Unlogged packs still consult prior exposures. Exercise redaction even
  # when repeated runs have demoted the profile from ordinary recall.
  result = run_json(
    BIN,
    "context-pack",
    "--task",
    "Update Example Project architecture docs for User Profile",
    "--cwd",
    "/work/example-project",
    "--agent",
    "codex",
    "--budget-tokens",
    "6000",
    "--include-demoted",
    "--no-record-log"
  )
  content = result.fetch("content")
  assert(result.fetch("project") == "example-project", "context pack resolved the wrong project")
  assert(content.include?("Project Rules"), "context pack missing project rules")
  assert(result.fetch("source_ids").include?("profile_user"), "missing profile reference")
  profile = result.fetch("items").find { |item| item.fetch("id") == "profile_user" }
  assert(profile && profile.values_at("access", "render_kind") == %w[reference reference],
         "profile must be rendered as a reference only")
  assert(!content.include?("Name / handle:"), "context pack leaked private profile text")
  assert(content.include?("Reference available"), "context pack should reference local-private profile content")
  assert(!content.include?("recall-tests"), "context pack must not include eval test files")
  assert(!content.include?("policies/agent-permissions.yaml"), "context pack should not include raw policy YAML by default")
end

check("MCP stdio lists memory tools and calls read-only tools") do
  Open3.popen3(BIN, "serve") do |stdin, stdout, _stderr, wait_thr|
    write_mcp_request(stdin, 1, "initialize", {"protocolVersion" => "2024-11-05", "capabilities" => {}})
    init = read_mcp_response(stdout)
    assert(init.dig("result", "serverInfo", "name") == "agent-memory", "unexpected MCP server name")

    write_mcp_request(stdin, 2, "tools/list")
    tools = read_mcp_response(stdout)
    names = tools.dig("result", "tools").map { |tool| tool.fetch("name") }
    %w[memory.search memory.get memory.context_pack memory.answer].each do |name|
      assert(names.include?(name), "missing MCP tool #{name}")
    end

    write_mcp_request(
      stdin,
      3,
      "tools/call",
      {
        "name" => "memory.context_pack",
        "arguments" => {
          "agent" => "codex",
          "task" => "Update Example Project architecture docs",
          "cwd" => "/work/example-project",
          "budget_tokens" => 1000
        }
      }
    )
    call = read_mcp_response(stdout)
    text = call.dig("result", "content", 0, "text")
    assert(text.include?("Agent Memory Context Pack"), "MCP context_pack response missing content")

    write_mcp_request(
      stdin,
      4,
      "tools/call",
      {
        "name" => "memory.answer",
        "arguments" => {
          "agent" => "codex",
          "query" => "SQLite FTS5",
          "max_results" => 3
        }
      }
    )
    answer = read_mcp_response(stdout)
    answer_text = answer.dig("result", "content", 0, "text")
    assert(answer_text.include?("source_ids"), "MCP answer response missing source IDs")
    stdin.close
    Process.kill("TERM", wait_thr.pid) rescue nil
  end
end

check("Codex config includes agent_memory MCP server", skip_in_ci: true) do
  config = File.read(CODEX_CONFIG)
  assert(config.include?("[mcp_servers.agent_memory]"), "Codex config missing agent_memory MCP server")
  assert(config.include?(BIN), "Codex config missing agent-memory-mcp command")
  assert(config.include?('args = ["serve"]'), "Codex config missing serve arg")
end

check("Codex CLI lists agent_memory MCP server", skip_in_ci: true) do
  output = run("codex", "mcp", "list")
  assert(output.include?("agent_memory"), "codex mcp list missing agent_memory")
  assert(output.include?(BIN), "codex mcp list missing agent-memory-mcp command")
  assert(output.include?("enabled"), "codex mcp list does not show enabled status")
end

failures = CHECKS.select { |(_, ok, _)| ok == false }
skipped = CHECKS.count { |(_, ok, _)| ok == :skip }
CHECKS.each do |name, ok, message|
  case ok
  when :skip then puts "SKIP #{name} (#{message})"
  when true  then puts "PASS #{name}"
  else            puts "FAIL #{name}: #{message}"
  end
end

if failures.empty?
  suffix = skipped.zero? ? "" : ", #{skipped} skipped"
  puts "\nPhase 1 validation passed (#{CHECKS.size - skipped} checks#{suffix})."
else
  warn "\nPhase 1 validation failed (#{failures.size} failures)."
  exit 1
end
