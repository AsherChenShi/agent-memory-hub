#!/usr/bin/env ruby
# frozen_string_literal: true

# Phase 3: the write / sedimentation loop.
#   memory.propose_write -> inbox/proposals/ (proposed, not recalled)
#   proposals approve     -> wiki/ (active, searchable)
#   proposals reject      -> inbox/rejected/
#
# This check creates uniquely-marked test proposals and cleans them up at the
# end (including a final reindex), so it is idempotent and leaves no residue.

require "json"
require "open3"

ROOT = File.expand_path("..", __dir__)
MCP = File.join(ROOT, "bin", "agent-memory-mcp")
CLI = File.join(ROOT, "bin", "agent-memory-cli")

CHECKS = []
CLEANUP = []

def check(name)
  yield
  CHECKS << [name, true, nil]
rescue StandardError => e
  CHECKS << [name, false, e.message]
end

def assert(cond, msg)
  raise msg unless cond
end

def run_soft(*cmd)
  Open3.capture3(*cmd)
end

def run_json(*cmd)
  out, err, status = Open3.capture3(*cmd)
  raise "#{cmd.join(' ')} failed: #{err.strip} #{out}" unless status.success?
  JSON.parse(out)
end

marker = "PHASE3_PROBE_#{Time.now.to_i}"
probe_id = nil

check("propose-write creates a proposed memory with session provenance") do
  res = run_json("python3", MCP, "propose-write",
                 "--title", "#{marker} prefer ripgrep",
                 "--type", "pitfall",
                 "--body", "Prefer ripgrep over find for vault scans. #{marker}",
                 "--project", "example-project",
                 "--task", "phase3 self-test",
                 "--agent", "codex")
  probe_id = res.fetch("proposal_id")
  path = File.join(ROOT, res.fetch("path"))
  CLEANUP << path
  assert(res.fetch("status") == "proposed", "status should be proposed")
  assert(File.file?(path), "proposal file should exist")
  body = File.read(path)
  assert(body.include?('status: "proposed"'), "frontmatter should mark proposed")
  assert(body.include?('source: "session"'), "should record session provenance")
end

check("propose-write refuses a real secret value in the body") do
  fake_key = "sk-proj-" + "aZ9qLm2P" + "vR7tKx4N" + "hY8sWd5B" + "cE6uJp3M"
  _out, _err, status = run_soft("python3", MCP, "propose-write",
                                "--title", "#{marker} leak",
                                "--type", "decision",
                                "--body", "key is #{fake_key} do not commit",
                                "--project", "example-project")
  assert(!status.success?, "a secret-bearing proposal must be refused")
end

check("proposals list shows the pending proposal with a dedup hint") do
  res = run_json("python3", CLI, "proposals", "list", "--project", "example-project")
  probe = res.fetch("proposals").find { |p| p["id"] == probe_id }
  assert(probe, "list should include #{probe_id}")
  assert(probe["similar"].is_a?(Array), "each proposal should carry a similar[] dedup hint")
end

check("proposed memory stays OUT of the active context pack") do
  pack = run_json("python3", MCP, "context-pack",
                  "--task", "known pitfalls when searching the vault",
                  "--project", "example-project")
  assert(!pack.fetch("content").include?(probe_id),
         "proposed memory must not appear in the context pack until approved")
end

check("approve promotes the proposal to the wiki and makes it searchable") do
  res = run_json("python3", CLI, "proposals", "approve", probe_id, "--target", "wiki/runbooks")
  to = res.fetch("to")
  CLEANUP << File.join(ROOT, to)
  assert(to.start_with?("wiki/"), "approved memory should land under wiki/, got #{to}")
  assert(res.fetch("status") == "active", "approved status should be active")
  assert(res.fetch("similar").is_a?(Array), "approve result should include a similar[] dedup hint")
  assert(!File.file?(File.join(ROOT, "inbox", "proposals", "#{probe_id}.md")),
         "proposal should be removed from inbox/proposals")
  search = run_json("python3", MCP, "search", marker, "--agent", "codex",
                    "--project", "example-project", "--limit", "5")
  assert(search.fetch("items").any? { |i| i["id"] == probe_id },
         "approved memory should be searchable")
end

check("approve refuses targets outside wiki") do
  res = run_json("python3", MCP, "propose-write",
                 "--title", "#{marker} unsafe target",
                 "--type", "decision",
                 "--body", "target validation note #{marker}",
                 "--project", "example-project")
  unsafe_id = res.fetch("proposal_id")
  CLEANUP << File.join(ROOT, res.fetch("path"))
  _out, _err, status = run_soft("python3", CLI, "proposals", "approve",
                                unsafe_id, "--target", "../outside-agent-memory")
  assert(!status.success?, "approve should reject targets outside wiki/")
  assert(File.file?(File.join(ROOT, "inbox", "proposals", "#{unsafe_id}.md")),
         "rejected target should leave proposal in inbox/proposals")
end

check("reject moves a proposal to inbox/rejected with a reason") do
  res = run_json("python3", MCP, "propose-write",
                 "--title", "#{marker} reject me",
                 "--type", "decision",
                 "--body", "a low-value note #{marker}",
                 "--project", "example-project")
  rid = res.fetch("proposal_id")
  CLEANUP << File.join(ROOT, res.fetch("path"))
  rej = run_json("python3", CLI, "proposals", "reject", rid, "--reason", "not durable")
  to = File.join(ROOT, rej.fetch("to"))
  CLEANUP << to
  assert(File.file?(to), "rejected proposal should exist under inbox/rejected")
  assert(rej.fetch("reason") == "not durable", "rejection reason should be recorded")
end

check("hygiene stale returns a structured, advisory report") do
  res = run_json("python3", CLI, "hygiene", "stale", "--status", "all", "--json")
  assert(res.key?("stale_count") && res.key?("scanned"), "report missing stale_count/scanned")
  assert(res.fetch("items").is_a?(Array), "report items should be an array")
  assert(res.fetch("scanned") >= 1, "expected at least one indexed memory to scan")
  res.fetch("items").each do |m|
    assert(m.key?("days_since") && m.key?("threshold_days"),
           "each stale item should carry days_since and threshold_days")
  end
end

check("session checkpoint persists and resume recalls it") do
  ck = run_json("python3", CLI, "session", "checkpoint",
                "--scope", "#{marker} phase3 self-test",
                "--thread", "open thread #{marker}",
                "--next", "next step #{marker}")
  path = File.join(ROOT, ck.fetch("path"))
  CLEANUP << path
  assert(File.file?(path), "checkpoint file should exist under reports/sessions")
  res = run_json("python3", CLI, "session", "resume", "--json")
  assert(res.fetch("id") == ck.fetch("id"), "resume should return the latest checkpoint id")
  assert(res.fetch("body").include?(marker), "resumed body should carry the open thread")
end

# --- cleanup: remove all test artifacts and reindex to a clean state ---
CLEANUP.uniq.each { |p| File.delete(p) if File.file?(p) }
system("python3", MCP, "index", out: File::NULL, err: File::NULL)

failures = CHECKS.reject { |(_, ok, _)| ok }
CHECKS.each do |name, ok, message|
  puts(ok ? "PASS #{name}" : "FAIL #{name}: #{message}")
end

if failures.empty?
  puts "\nPhase 3 write-loop validation passed (#{CHECKS.size} checks)."
else
  warn "\nPhase 3 write-loop validation failed (#{failures.size} failures)."
  exit 1
end
