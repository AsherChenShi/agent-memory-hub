import functools
from http.server import SimpleHTTPRequestHandler
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.request

from http_fixture import FixtureServer


class HTTPFixtureTests(unittest.TestCase):
    def test_serves_actual_page_without_reverse_dns(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, 'index.html').write_text('fixture content', encoding='utf-8')
            handler = functools.partial(SimpleHTTPRequestHandler, directory=directory)
            with patch('socket.getfqdn', side_effect=AssertionError('DNS must not be needed')):
                with FixtureServer(('127.0.0.1', 0), handler) as server:
                    worker = threading.Thread(target=server.serve_forever, daemon=True)
                    worker.start()
                    try:
                        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                        with opener.open('http://127.0.0.1:%d/index.html' % server.server_port, timeout=2) as response:
                            self.assertEqual(response.read(), b'fixture content')
                        self.assertEqual(server.server_name, 'localhost')
                    finally:
                        server.shutdown()
                        worker.join(timeout=2)
                    self.assertFalse(worker.is_alive())

    def test_occupied_port_fails_instead_of_silently_rebinding(self):
        with FixtureServer(('127.0.0.1', 0), SimpleHTTPRequestHandler) as server:
            with self.assertRaises(OSError):
                FixtureServer(server.server_address, SimpleHTTPRequestHandler)
