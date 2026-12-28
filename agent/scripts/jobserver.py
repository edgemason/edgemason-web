"""The EdgeMason server of the update tests: one test that expects a newer agent.
It accepts every upload and logs each request with the agent version it names.

The log file appears, empty, once the server is listening.

Usage: jobserver.py <port> <expected agent version> <log file>
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from socketserver import TCPServer
import sys

PORT, EXPECTED, LOG = int(sys.argv[1]), sys.argv[2], sys.argv[3]
JOB = {
    "account_email": "ci@example.com",
    "device_name": "ci pi",
    "preprocess_mode": "imagenet_meanstd",
    "expected_agent_version": EXPECTED,
    "inputs_uploaded": False,
    "candidates": [
        {"recipe": recipe, "status": "pending", "uploaded": False}
        for recipe in ("fp32", "int8_k1", "int8_k2", "int8_k4", "int8_full")
    ],
}


class Handler(BaseHTTPRequestHandler):
    # Uploads wait for "100 Continue", which HTTP/1.0 does not have.
    protocol_version = "HTTP/1.1"

    def answer(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with open(LOG, "a", encoding="utf-8") as log:
            version = self.headers.get("EdgeMason-Agent-Version")
            log.write(f"{self.command} {self.path} {version}\n")
        body = json.dumps(JOB if self.command == "GET" else {}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = do_PUT = answer


class Server(ThreadingHTTPServer):
    def server_bind(self) -> None:
        # See recordserver.py.
        TCPServer.server_bind(self)


server = Server(("127.0.0.1", PORT), Handler)
open(LOG, "a", encoding="utf-8").close()
server.serve_forever()
