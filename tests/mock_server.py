"""A stand-in for the radiance server, used only by the tests. Argument: the generated config.yaml."""
import http.server, json, os, re, sys

conf = open(sys.argv[1]).read()
D = os.environ["FAKE_DIR"]
DECODE = 100 * (1.2 if "num-speculative-tokens: 7" in conf else 1)       # depth 7 is the one real win for `tune`


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def rep(self, o, code=200):
        b = json.dumps(o).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/metrics":
            b = "".join('radiance:%s{model_name="qwen4",engine="0"} %s\n' % x for x in (
                ("decode_tokens_total", 984), ("engine_step_seconds_decode_total", "1.0e+01"), ("draft_tokens_total", 100), ("draft_accepted_total", 61))).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            return self.wfile.write(b)
        if self.path != "/stats":
            return self.rep({"status": "ok"})
        G = 1 << 30
        self.rep({"uptime_s": 7500, "running": 1, "waiting": 0, "total_requests": 12,
                  "experts": {"bytes": 16 * G, "tiers": [{"name": "vram", "bytes": 6 * G}, {"name": "pinned", "bytes": 10 * G}]}})

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        with open(D + "/requests.log", "ab") as f:
            f.write(self.path.encode() + b" " + body + b"\n")
        if self.path == "/reset_prefix_cache":
            return self.rep({"entries_dropped": 1})
        r = json.loads(body)
        n = len(str(r["messages"][0]["content"]).split())
        t = {"prompt_n": n, "prompt_ms": n / 2, "predicted_n": 384, "predicted_ms": 383000 / DECODE,
             "predicted_per_second": DECODE, "draft_n": 300, "draft_n_accepted": 180}
        last = str(r["messages"][-1]["content"])
        if "REFUSE" in last:
            return self.rep({"error": {"message": "image too large"}}, 400)
        if not r.get("stream"):
            return self.rep({"choices": [{"message": {"content": "OK"}}], "timings": t})
        self.send_response(200)
        self.end_headers()
        think = r.get("chat_template_kwargs", {}).get("enable_thinking", True)
        said = ["a\x1b", "[2J\x9b1mb\x1b]52;c;eA==\x07\r\n\tcaf\u00e9"] if "CODES" in last else ["Pa", "ris."]
        for d in ([{"reasoning_content": "hmm" + said[0]}] if think else []) + [{"content": x} for x in said]:
            self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": d}]}).encode() + b"\n\n")
        self.wfile.write(b"data: " + json.dumps({"choices": [], "timings": t}).encode() + b"\n\ndata: [DONE]\n\n")


http.server.ThreadingHTTPServer(("127.0.0.1", int(re.search(r"port: (\d+)", conf).group(1))), H).serve_forever()
