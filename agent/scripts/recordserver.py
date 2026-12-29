"""The EdgeMason server of the install tests: it records who asked for what, one
request per line, and refuses everything as a dead link.

The log file appears, empty, once the server is listening.

Usage: recordserver.py <log file>
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer
import sys


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        with open(sys.argv[1], "a", encoding="utf-8") as log:
            log.write(f"{self.command} {self.path} {self.headers.get('Authorization')}\n")
        self.send_response(401)
        self.send_header("Content-Length", "0")
        self.end_headers()


class Server(ThreadingHTTPServer):
    def server_bind(self) -> None:
        # HTTPServer also looks up this computer's name here, which took 35 s on
        # a macOS 26 runner. Nothing needs the name.
        TCPServer.server_bind(self)


server = Server(("127.0.0.1", 8000), Handler)
open(sys.argv[1], "a", encoding="utf-8").close()
server.serve_forever()
