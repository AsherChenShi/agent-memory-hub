#!/usr/bin/env ruby
# frozen_string_literal: true

require "json"
require "open3"
require "fileutils"
require "socket"
require "tmpdir"

ROOT = File.expand_path("..", __dir__)
BIN = File.join(ROOT, "bin", "agent-memory-mcp")
GATEWAY = File.join(ROOT, "bin", "agent-memory-message-gateway")

CHECKS = []
CLEANUP_PATHS = []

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

def cleanup_result_paths(result)
  CLEANUP_PATHS << File.join(ROOT, result.fetch("source_path"))
  result.fetch("node_paths").each { |path| CLEANUP_PATHS << File.join(ROOT, path) }
end

def free_port
  server = TCPServer.new("127.0.0.1", 0)
  server.addr[1]
ensure
  server&.close
end

def wait_for_server(port, pid, timeout: 10)
  deadline = Process.clock_gettime(Process::CLOCK_MONOTONIC) + timeout
  loop do
    raise "fixture HTTP server exited before becoming ready" if Process.waitpid(pid, Process::WNOHANG)
    begin
      Socket.tcp("127.0.0.1", port, connect_timeout: 0.1) { |socket| socket.close }
      return
    rescue SystemCallError, IOError
      raise "fixture HTTP server did not become ready on port #{port}" if Process.clock_gettime(Process::CLOCK_MONOTONIC) >= deadline
      sleep 0.05
    end
  end
end

def with_test_web_page
  Dir.mktmpdir("agent-memory-web") do |dir|
    unique = "phase25web#{Time.now.to_i}"
    File.write(
      File.join(dir, "article.html"),
      <<~HTML
        <!doctype html>
        <html>
          <head><title>Phase 2.5 Web Capture</title></head>
          <body>
            <nav>Navigation should be low-value text.</nav>
            <article>
              <h1>Phase 2.5 Web Capture</h1>
              <p>This article proves HTML fetch and clean works for #{unique}.</p>
              <ul><li>Extracted bullet survives markdown conversion.</li></ul>
              <script>doNotCaptureSecret()</script>
            </article>
          </body>
        </html>
      HTML
    )
    port = free_port
    pid = Process.spawn(
      "python3",
      File.join(ROOT, "tests", "http_fixture.py"),
      port.to_s,
      dir,
      out: File::NULL,
      err: $stderr
    )
    wait_for_server(port, pid)
    yield "http://127.0.0.1:#{port}/article.html", unique
  ensure
    if pid
      Process.kill("TERM", pid) rescue nil
      Process.wait(pid) rescue nil
    end
  end
end

def with_test_html_page(html_text)
  Dir.mktmpdir("agent-memory-web") do |dir|
    File.write(File.join(dir, "index.html"), html_text)
    port = free_port
    pid = Process.spawn(
      "python3",
      File.join(ROOT, "tests", "http_fixture.py"),
      port.to_s,
      dir,
      out: File::NULL,
      err: $stderr
    )
    wait_for_server(port, pid)
    yield "http://127.0.0.1:#{port}/index.html"
  ensure
    if pid
      Process.kill("TERM", pid) rescue nil
      Process.wait(pid) rescue nil
    end
  end
end

at_exit do
  CLEANUP_PATHS.each { |path| FileUtils.rm_f(path) }
end

check("fixture readiness waits for slow startup and rejects unavailable servers") do
  port = free_port
  pid = Process.spawn("python3", File.join(ROOT, "tests", "http_fixture.py"), port.to_s, ROOT, "--startup-delay", "0.8", out: File::NULL, err: $stderr)
  wait_for_server(port, pid)
  begin
    wait_for_server(free_port, pid, timeout: 0.1)
    raise "unavailable fixture unexpectedly became ready"
  rescue RuntimeError => e
    assert(e.message.include?("did not become ready"), "unavailable fixture must fail with a readiness diagnostic")
  end
ensure
  if pid
    Process.kill("TERM", pid) rescue nil
    Process.wait(pid) rescue nil
  end
end

check("Phase 1.5 checks still pass") do
  output = run("ruby", File.join(ROOT, "scripts", "phase1_5_check.rb"))
  assert(output.include?("Phase 1.5 validation passed"), "Phase 1.5 validation did not pass")
end

check("MCP lists Phase 2.5 capture tools") do
  Open3.popen3(BIN, "serve") do |stdin, stdout, _stderr, wait_thr|
    write_mcp_request(stdin, 1, "initialize", {"protocolVersion" => "2024-11-05", "capabilities" => {}})
    read_mcp_response(stdout)
    write_mcp_request(stdin, 2, "tools/list")
    tools = read_mcp_response(stdout)
    names = tools.dig("result", "tools").map { |tool| tool.fetch("name") }
    %w[memory.capture_link memory.capture_text memory.process_captures].each do |name|
      assert(names.include?(name), "missing MCP tool #{name}")
    end
    stdin.close
    Process.kill("TERM", wait_thr.pid) rescue nil
  end
end

check("capture-text creates proposed source and review node") do
  unique = "phase25text#{Time.now.to_i}"
  result = run_json(
    BIN,
    "capture-text",
    "Phase 2.5 text capture #{unique}",
    "--title",
    "Phase 2.5 Text Capture",
    "--agent",
    "codex",
    "--project",
    "example-project",
    "--tags",
    "phase25,test"
  )
  cleanup_result_paths(result)
  assert(result.fetch("status") == "processed", "capture-text should be processed")
  assert(result.fetch("source_path").start_with?("sources/conversations/"), "text source should be under sources/conversations")
  assert(result.fetch("node_paths").first.start_with?("inbox/needs-review/"), "node should be under inbox/needs-review")
  source = File.read(File.join(ROOT, result.fetch("source_path")))
  node = File.read(File.join(ROOT, result.fetch("node_paths").first))
  assert(source.include?("status: \"proposed\""), "source should be proposed")
  assert(node.include?("type: \"knowledge_node\""), "node should be a knowledge_node")

  search = run_json(BIN, "search", unique, "--agent", "codex", "--project", "example-project", "--limit", "5")
  # Proposed private sources must not be discoverable through body matches.
  assert(search.fetch("items").empty?, "proposed private capture should stay hidden")

  visible = run_json(BIN, "capture-text", "Shared capture #{unique}", "--title", "Shared Capture",
                     "--agent", "codex", "--project", "example-project", "--sensitivity", "project-public")
  cleanup_result_paths(visible)
  search = run_json(BIN, "search", unique, "--agent", "codex", "--project", "example-project", "--limit", "5")
  assert(search.fetch("items").any? { |item| item.fetch("id") == visible.fetch("source_id") }, "captured source should be searchable")
end

check("capture-link fetches HTML and cleans markdown") do
  with_test_web_page do |url, unique|
    result = run_json(
      BIN,
      "capture-link",
      url,
      "--note",
      "Phase 2.5 link capture note",
      "--agent",
      "codex",
      "--project",
      "example-project",
      "--tags",
      "phase25,link",
      "--allow-private-fetch"
    )
    cleanup_result_paths(result)
    assert(result.fetch("status") == "processed", "capture-link should be processed")
    assert(result.fetch("fetch_status") == "fetched", "capture-link should fetch HTML")
    assert(result.fetch("source_path").start_with?("sources/web/"), "link source should be under sources/web")
    source = File.read(File.join(ROOT, result.fetch("source_path")))
    node = File.read(File.join(ROOT, result.fetch("node_paths").first))
    assert(source.include?("source_trust: \"external\""), "link source should be external")
    assert(source.include?("This article proves HTML fetch and clean works for #{unique}"), "source should contain extracted article text")
    assert(source.include?("- Extracted bullet survives markdown conversion."), "source should contain markdown bullet")
    assert(!source.include?("doNotCaptureSecret"), "script contents should be removed")
    assert(node.include?(unique), "review node should contain extracted summary")
  end
end

check("capture-link uses wechat-article-to-markdown helper for WeChat URLs") do
  Dir.mktmpdir("agent-memory-wechat-helper") do |dir|
    # The real published wechat-article-to-markdown CLI has no -o flag: it
    # reads only argv[1] (the URL) and always writes under its own package's
    # output/ directory. This stub mirrors that exact contract (see
    # resolve_wechat_output_dir in bin/agent-memory-mcp) instead of the old
    # (incorrect) -o interface.
    fake_cli = File.join(dir, "wechat-article-to-markdown")
    output_dir = File.join(dir, "output")
    File.write(
      fake_cli,
      <<~PY
        #!/usr/bin/env python3
        import pathlib
        import sys
        url = sys.argv[1]
        out = pathlib.Path(#{output_dir.inspect})
        article_dir = out / "WeChat Helper Article"
        article_dir.mkdir(parents=True)
        (article_dir / "WeChat Helper Article.md").write_text(
            "# WeChat Helper Article\\n\\n"
            "> 公众号: Test Account\\n"
            "> 原文链接: " + url + "\\n\\n"
            "---\\n\\n"
            "This article came from the Camoufox helper.\\n\\n"
            "![diagram](images/img_001.png)\\n",
            encoding="utf-8",
        )
      PY
    )
    File.chmod(0o755, fake_cli)
    previous_cmd = ENV["AGENT_MEMORY_WECHAT_ARTICLE_CMD"]
    previous_output = ENV["AGENT_MEMORY_WECHAT_OUTPUT_DIR"]
    ENV["AGENT_MEMORY_WECHAT_ARTICLE_CMD"] = fake_cli
    ENV["AGENT_MEMORY_WECHAT_OUTPUT_DIR"] = output_dir
    url = "https://mp.weixin.qq.com/s/phase25-helper"
    result = run_json(
      BIN,
      "capture-link",
      url,
      "--agent",
      "codex",
      "--project",
      "example-project"
    )
    cleanup_result_paths(result)
    assert(result.fetch("status") == "processed", "WeChat helper capture should be processed")
    assert(result.fetch("fetch_status") == "fetched", "WeChat helper should fetch article Markdown")
    source = File.read(File.join(ROOT, result.fetch("source_path")))
    node = File.read(File.join(ROOT, result.fetch("node_paths").first))
    assert(source.include?("parser: \"wechat_article_to_markdown\""), "source should record WeChat helper parser")
    assert(source.include?("WeChat Helper Article"), "source should include helper title")
    assert(source.include?("This article came from the Camoufox helper."), "source should include helper body")
    assert(source.include?("[Image omitted: diagram]"), "source should not keep temporary local image paths")
    assert(node.include?("This article came from the Camoufox helper."), "node should summarize helper body")
    # The tool's own output/ dir is unmanaged; a successful fetch should clean
    # up the article folder it just produced (see fetch_wechat_article_content).
    assert(!Dir.exist?(File.join(output_dir, "WeChat Helper Article")), "processed WeChat helper output should be cleaned up")
  ensure
    ENV["AGENT_MEMORY_WECHAT_ARTICLE_CMD"] = previous_cmd
    ENV["AGENT_MEMORY_WECHAT_OUTPUT_DIR"] = previous_output
  end
end

check("capture-link marks verification pages as blocked") do
  html = <<~HTML
    <!doctype html>
    <html>
      <head><title>环境异常</title></head>
      <body>
        <main>
          <h1>环境异常</h1>
          <p>当前环境异常，完成验证后即可继续访问。</p>
          <a>去验证</a>
        </main>
      </body>
    </html>
  HTML
  with_test_html_page(html) do |url|
    sensitive_key = ["poc", "token"].join("_")
    sensitive_url = "#{url}?#{sensitive_key}=super-secret-token&visible=1"
    result = run_json(
      BIN,
      "capture-link",
      sensitive_url,
      "--agent",
      "codex",
      "--project",
      "example-project",
      "--allow-private-fetch"
    )
    cleanup_result_paths(result)
    assert(result.fetch("status") == "processed", "blocked pages should still save URL evidence")
    assert(result.fetch("fetch_status") == "blocked", "verification page should be marked blocked: #{result['fetch_error']}")
    assert(result.fetch("fetch_error").include?("verification page"), "blocked fetch should explain verification page")
    assert(result.fetch("warnings").any? { |warning| warning.include?("Fetch blocked") }, "warnings should explain blocked fetch")
    source = File.read(File.join(ROOT, result.fetch("source_path")))
    node = File.read(File.join(ROOT, result.fetch("node_paths").first))
    assert(source.include?("source_kind: \"web_link\""), "blocked page should remain URL-only evidence")
    assert(source.include?("fetch_status: \"blocked\""), "source should record blocked status")
    assert(source.include?("fetched_url:"), "source should record the fetched URL for debugging")
    assert(source.include?("redacted=1"), "stored URLs should mark removed token-like query params")
    assert(!source.include?("#{sensitive_key}="), "stored URLs should remove token-like query params")
    assert(!source.include?("super-secret-token"), "source should not store token-like query values")
    assert(!node.include?("super-secret-token"), "node should not store token-like query values")
    assert(!source.include?("当前环境异常"), "source should not store verification page text as content")
    assert(!node.include?("当前环境异常"), "node should not summarize verification page text")

    previous = ENV["AGENT_MEMORY_ALLOW_PRIVATE_FETCH"]
    ENV["AGENT_MEMORY_ALLOW_PRIVATE_FETCH"] = "1"
    phone = run_json(GATEWAY, "local", "--sender-id", "local_test", "--text", url, "--phone-reply")
    reply = phone.fetch("reply")
    phone_capture_id = reply[/cap_\d{8}T\d{6}_[0-9a-f]+/]
    phone_source_id = reply[/src_\d{8}T\d{6}_[0-9a-f]+/]
    phone_node_id = reply[/node_src_\d{8}T\d{6}_[0-9a-f]+_01/]
    assert(phone_capture_id, "phone reply should include capture id")
    CLEANUP_PATHS << File.join(ROOT, "captures", "inbox", "#{phone_capture_id}.json")
    CLEANUP_PATHS << File.join(ROOT, "sources", "web", "#{phone_source_id}.md") if phone_source_id
    CLEANUP_PATHS << File.join(ROOT, "inbox", "needs-review", "#{phone_node_id}.md") if phone_node_id
    processed = run_json(GATEWAY, "local", "--sender-id", "local_test", "--text", "/status #{phone_capture_id}", "--phone-reply")
    assert(reply.include?("Saved URL only"), "phone reply should say URL-only for blocked fetch")
    assert(reply.include?("Fetch: blocked"), "phone reply should include blocked fetch status")
    assert(reply.include?("Reason: Fetch blocked"), "phone reply should include blocked reason")
    assert(processed.fetch("reply").include?("Fetch: blocked"), "phone status should include blocked fetch status")
  ensure
    ENV["AGENT_MEMORY_ALLOW_PRIVATE_FETCH"] = previous
  end
end

check("capture-link can explicitly skip fetch") do
  unique_url = "https://example.com/phase25-link-#{Time.now.to_i}"
  result = run_json(
    BIN,
    "capture-link",
    unique_url,
    "--note",
    "Phase 2.5 link capture note",
    "--agent",
    "codex",
    "--project",
    "example-project",
    "--tags",
    "phase25,link",
    "--no-fetch"
  )
  cleanup_result_paths(result)
  assert(result.fetch("status") == "processed", "capture-link --no-fetch should still be processed")
  assert(result.fetch("fetch_status") == "skipped", "capture-link --no-fetch should skip fetch")
  assert(result.fetch("warnings").any? { |warning| warning.include?("not fetched") }, "link capture should warn that URL body was not fetched")
end

check("process-captures turns queued phone save into source and node") do
  with_test_web_page do |url, unique|
    capture_id = "cap_phase25_test_#{Time.now.to_i}"
    capture_path = File.join(ROOT, "captures", "inbox", "#{capture_id}.json")
    File.write(
      capture_path,
      JSON.pretty_generate(
        {
          "capture_id" => capture_id,
          "status" => "queued",
          "capture_type" => "link",
          "project" => "example-project",
          "sensitivity" => "local-private",
          "payload" => {"text" => "#{url} queued from phone"}
        }
      )
    )
    CLEANUP_PATHS << capture_path
    result = run_json(BIN, "process-captures", "--capture-id", capture_id, "--agent", "codex", "--allow-private-fetch")
    processed = result.fetch("results").first
    cleanup_result_paths(processed)
    assert(result.fetch("processed_count") == 1, "expected one processed capture")

    updated = JSON.parse(File.read(capture_path))
    assert(updated.fetch("status") == "processed", "capture file should be marked processed")
    assert(updated.fetch("source_id") == processed.fetch("source_id"), "capture should record source_id")
    assert(updated.fetch("node_ids").any?, "capture should record node_ids")
    assert(processed.fetch("fetch_status") == "fetched", "queued link should be fetched: #{processed['fetch_error']}")
    source = File.read(File.join(ROOT, processed.fetch("source_path")))
    assert(source.include?(unique), "processed queued link should contain fetched content")
  end
end

check("/retry re-queues a saved capture and fetches it") do
  with_test_web_page do |url, unique|
    previous = ENV["AGENT_MEMORY_ALLOW_PRIVATE_FETCH"]
    ENV["AGENT_MEMORY_ALLOW_PRIVATE_FETCH"] = "1"
    saved = run_json(GATEWAY, "local", "--sender-id", "local_test", "--text", "/save #{url} retry test")
    capture_id = saved.dig("result", "capture_id")
    assert(capture_id, "/save missing capture_id")
    CLEANUP_PATHS << saved.dig("result", "path")

    retried = run_json(GATEWAY, "local", "--sender-id", "local_test", "--text", "/retry #{capture_id}")
    processed = retried.fetch("result")
    cleanup_result_paths(processed)
    assert(retried.fetch("route") == "capture.retry", "/retry wrong route")
    assert(processed.fetch("status") == "processed", "/retry should process the capture")
    assert(processed.fetch("fetch_status") == "fetched", "/retry should fetch the URL body: #{processed['fetch_error']}")
    assert(processed.fetch("retry_count") == 1, "first retry should record retry_count 1")
    source = File.read(File.join(ROOT, processed.fetch("source_path")))
    assert(source.include?(unique), "retried capture should contain fetched content")
  ensure
    ENV["AGENT_MEMORY_ALLOW_PRIVATE_FETCH"] = previous
  end
end

check("private plain URL auto-saves and processes through gateway") do
  with_test_web_page do |url, unique|
    previous = ENV["AGENT_MEMORY_ALLOW_PRIVATE_FETCH"]
    ENV["AGENT_MEMORY_ALLOW_PRIVATE_FETCH"] = "1"
    result = run_json(GATEWAY, "local", "--sender-id", "local_test", "--text", "#{url} from direct phone message")
    processed = result.fetch("result")
    cleanup_result_paths(processed)
    CLEANUP_PATHS << processed.fetch("path")
    assert(result.fetch("command") == "save", "plain private URL should route to save")
    assert(processed.fetch("status") == "processed", "plain private URL should be processed")
    assert(processed.fetch("fetch_status") == "fetched", "plain private URL should fetch HTML: #{processed['fetch_error']}")
    source = File.read(File.join(ROOT, processed.fetch("source_path")))
    assert(source.include?(unique), "gateway auto-save should contain fetched content")
  ensure
    ENV["AGENT_MEMORY_ALLOW_PRIVATE_FETCH"] = previous
  end
end

check("phone status explains blocked fetch reason") do
  result = run_json(GATEWAY, "local", "--sender-id", "local_test", "--text", "http://127.0.0.1/blocked-by-default")
  processed = result.fetch("result")
  cleanup_result_paths(processed)
  CLEANUP_PATHS << processed.fetch("path")
  assert(processed.fetch("status") == "processed", "blocked private URL should still be saved")
  assert(processed.fetch("fetch_status") == "failed", "blocked private URL should report fetch failure")
  assert(processed.fetch("warnings").any? { |warning| warning.include?("private or local") }, "fetch failure should explain private/local block")

  status = run_json(GATEWAY, "local", "--sender-id", "local_test", "--text", "/status #{processed.fetch('capture_id')}", "--phone-reply")
  reply = status.fetch("reply")
  assert(reply.include?("Fetch: failed"), "phone status should include fetch failure")
  assert(reply.include?("Reason: Fetch failed"), "phone status should include fetch failure reason")
end

check("proxy fake-ip range is allowed while localhost is blocked") do
  source = File.read(BIN)
  probe = <<~PY
    import importlib.machinery
    import importlib.util
    loader = importlib.machinery.SourceFileLoader("agent_memory_mcp", "#{BIN}")
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    assert not mod.is_private_address("198.18.0.1")
    assert not mod.is_private_address("198.19.255.254")
    assert mod.is_private_address("127.0.0.1")
    assert mod.is_private_address("10.0.0.1")
  PY
  stdout, stderr, status = Open3.capture3("python3", "-c", probe)
  assert(status.success?, "fake-ip probe failed: #{stderr} #{stdout}")
  assert(source.include?("198.18.0.0/15"), "fake-ip range should be documented in code")
end

check("source index is derived and gitignored") do
  index_path = File.join(ROOT, "indexes", "source-index.json")
  assert(File.exist?(index_path), "source-index.json should exist after captures")
  ignored = run("git", "-C", ROOT, "check-ignore", index_path)
  assert(ignored.include?("source-index.json"), "source-index.json should be gitignored")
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
  puts "\nPhase 2.5-lite validation passed (#{CHECKS.size} checks)."
else
  warn "\nPhase 2.5-lite validation failed (#{failures.size} failures)."
  exit 1
end
