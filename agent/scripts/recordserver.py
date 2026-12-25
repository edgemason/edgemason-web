"""The EdgeMason server of the install tests: it records who asked for what, one
request per line, and refuses everything as a dead link.

Usage: recordserver.py <log file>
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import sys
import time


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        with open(sys.argv[1], "a", encoding="utf-8") as log:
            log.write(f"{self.command} {self.path} {self.headers.get('Authorization')}\n")
        self.send_response(401)
        self.send_header("Content-Length", "0")
        self.end_headers()


print(f"recordserver: starting at {time.time():.1f}", file=sys.stderr, flush=True)
server = ThreadingHTTPServer(("127.0.0.1", 8000), Handler)
print(f"recordserver: listening at {time.time():.1f}", file=sys.stderr, flush=True)
server.serve_forever()
