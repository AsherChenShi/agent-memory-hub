"""Loopback-only HTTP fixture without host-name discovery or external DNS."""
import argparse
from functools import partial
from http.server import HTTPServer, SimpleHTTPRequestHandler
from socketserver import TCPServer
import time


class FixtureServer(HTTPServer):
    def server_bind(self):
        # HTTPServer normally calls getfqdn here. CI reverse DNS can stall;
        # this fixture always binds the literal loopback address instead.
        TCPServer.server_bind(self)
        self.server_name = 'localhost'
        self.server_port = self.server_address[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('port', type=int)
    parser.add_argument('directory')
    parser.add_argument('--startup-delay', type=float, default=0)
    args = parser.parse_args()
    time.sleep(args.startup_delay)
    handler = partial(SimpleHTTPRequestHandler, directory=args.directory)
    with FixtureServer(('127.0.0.1', args.port), handler) as server:
        server.serve_forever()


if __name__ == '__main__':
    main()
