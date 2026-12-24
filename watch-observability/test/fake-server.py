"""Fake status page and fake Arc webhook for test.sh (loopback only; the webhook path holds a fake token).

GET  /cgi-bin/status   -> the HTTP code written in <dir>/code, or no answer at all if <dir>/hang exists
POST /cgi-bin/beat     -> 200, appends to <dir>/beats
POST /hook/FAKETOKEN   -> the HTTP code in <dir>/hookcode; appends the JSON body (one line) to <dir>/posts.jsonl
POST /person           -> stands for Pushover: the HTTP code in <dir>/personcode; appends the form fields to <dir>/person.jsonl
"""
import http.server
import json
import os
import sys
import urllib.parse

D = sys.argv[2]


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, body=b"ok\n"):
        self.send_response(code)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/cgi-bin/status":
            return self._send(404)
        code = int(open(os.path.join(D, "code")).read().strip())
        text = b"grafana=ok prometheus=ready probe_age_s=7\n" if code == 200 else b"grafana=down prometheus=ready probe_age_s=7\n"
        self._send(code, text)

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n).decode()
        if self.path == "/cgi-bin/beat":
            open(os.path.join(D, "beats"), "a").write("b\n")
            return self._send(200)
        if self.path == "/hook/FAKETOKEN" and self.headers.get("Content-Type") == "application/json":
            code = int(open(os.path.join(D, "hookcode")).read().strip())
            open(os.path.join(D, "posts.jsonl"), "a").write(json.dumps(json.loads(body)) + "\t" + str(code) + "\n")
            return self._send(code)
        if self.path == "/person":
            code = int(open(os.path.join(D, "personcode")).read().strip())
            fields = dict(urllib.parse.parse_qsl(body, keep_blank_values=True))
            open(os.path.join(D, "person.jsonl"), "a").write(json.dumps(fields) + "\t" + str(code) + "\n")
            return self._send(code)
        self._send(404)


http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
