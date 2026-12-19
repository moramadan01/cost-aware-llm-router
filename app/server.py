"""Router web server for the EC2 Auto Scaling group behind the Application Load Balancer.
Reuses the exact Lambda routing code (handler.py + features.py), so EC2 and Lambda give identical answers.
GET /health -> 200 once the model is loaded from S3.   POST / or /route  {"prompt": "...", "mode": "balanced"}
Standard library + boto3. Logs one JSON line per request (shipped to CloudWatch Logs by the agent).
"""
import argparse, json, socket, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import handler

INSTANCE = socket.gethostname()


def instance_id():
    try:
        tok = urllib.request.Request("http://169.254.169.254/latest/api/token", method="PUT",
                                     headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"})
        t = urllib.request.urlopen(tok, timeout=2).read().decode()
        r = urllib.request.Request("http://169.254.169.254/latest/meta-data/instance-id",
                                   headers={"X-aws-ec2-metadata-token": t})
        return urllib.request.urlopen(r, timeout=2).read().decode()
    except Exception:
        return INSTANCE


class Router(BaseHTTPRequestHandler):
    log_file = None

    def _send(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith("/health"):
            self._send(200, {"status": "ok", "instance": INSTANCE})
        else:
            self._send(200, {"service": "cs489 cost-aware LLM router", "instance": INSTANCE,
                             "usage": "POST / with {\"prompt\": \"...\", \"mode\": \"balanced\"}"})

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        body = self.rfile.read(n).decode() if n else "{}"
        out = handler.lambda_handler({"body": body}, None)
        res = json.loads(out["body"])
        if isinstance(res, dict):
            res["served_by"] = INSTANCE
        self._send(out["statusCode"], res)
        if self.log_file:
            self.log_file.write(json.dumps({"ts": time.time(), "status": out["statusCode"], "model": res.get("model"),
                                            "router_ms": res.get("router_ms"), "instance": INSTANCE}) + "\n")
            self.log_file.flush()

    def log_message(self, *args):
        pass


def main():
    global INSTANCE
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--log", default="/var/log/router-app.log")
    a = ap.parse_args()
    INSTANCE = instance_id()
    handler._load()
    Router.log_file = open(a.log, "a")
    Router.log_file.write(json.dumps({"ts": time.time(), "event": "model_loaded", "instance": INSTANCE}) + "\n")
    Router.log_file.flush()
    ThreadingHTTPServer(("0.0.0.0", a.port), Router).serve_forever()


if __name__ == "__main__":
    main()
