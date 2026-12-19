import json
import os
import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

RTMP = os.environ.get("RTMP_URL", "").strip()
MANIFEST_URL = os.environ.get(
    "MANIFEST_URL",
    "https://raw.githubusercontent.com/nooralmuslimin/quran-live/main/manifest.json",
)
LIST = "/tmp/list.txt"
HERE = os.path.dirname(os.path.abspath(__file__))

state = {
    "status": "booting",
    "version": "3-text",
    "stream_seconds": 0.0,
    "current_surah": None,
    "current_surah_name": None,
    "segments_total": 0,
    "segments_available": 0,
    "since": None,
    "restarts": 0,
    "position_seconds": 0,
    "last_error": None,
}

segments = []  # manifest entries in order
cum = []       # cumulative ms


def log(*a):
    print(*a, flush=True)


def redact(text):
    if RTMP:
        key = RTMP.rsplit("/", 1)[-1]
        if key and key in text:
            text = text.replace(key, "***KEY***")
    return text


def load_manifest():
    global segments, cum
    data = None
    try:
        req = urllib.request.Request(MANIFEST_URL, headers={"User-Agent": "quran-live"})
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode("utf-8"))
    except Exception as e:
        log("manifest fetch failed", repr(e)[:200])
        try:
            data = json.load(open(os.path.join(HERE, "manifest.json")))
        except Exception as e2:
            log("local manifest failed", repr(e2)[:200])
    if not data:
        raise SystemExit("no manifest")
    segments = sorted(data["segments"], key=lambda s: s["surah"])
    cum = []
    total = 0
    for s in segments:
        total += s["duration_ms"]
        cum.append(total)
    state["segments_total"] = len(segments)
    state["reel_seconds"] = data.get("reel_seconds")
    log("manifest", len(segments), "segments", round(total / 3.6e6, 2), "hours")


def url_ok(url, timeout=20):
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "quran-live"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def check_available():
    ok = []
    lock = threading.Lock()

    def work(s):
        if url_ok(s["url"]):
            with lock:
                ok.append(s)

    threads = [threading.Thread(target=work, args=(s,)) for s in segments]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    ok.sort(key=lambda s: s["surah"])
    state["segments_available"] = len(ok)
    log("available", len(ok), "of", len(segments))
    return ok


def surah_at_ms(ms):
    for i, c in enumerate(cum):
        if ms < c:
            return segments[i]
    return segments[-1] if segments else None


def write_list(entries):
    with open(LIST, "w") as f:
        for s in entries:
            f.write("file '%s'\n" % s["url"])


def start_surah():
    try:
        n = int(os.environ.get("START_SURAH", "1"))
    except ValueError:
        n = 1
    return min(max(n, 1), 114)


def stream():
    load_manifest()
    avail = check_available()
    if not avail:
        state["status"] = "no-segments"
        log("no segments available")
        while True:
            time.sleep(60)
    if not RTMP:
        state["status"] = "no-key"
        while True:
            time.sleep(60)

    start = start_surah()
    queue = [s for s in avail if s["surah"] >= start]
    if not queue:
        queue = avail
    # audio already delivered before this surah
    base_ms = sum(s["duration_ms"] for s in segments if s["surah"] < queue[0]["surah"])

    while True:
        write_list(queue)
        state["current_surah"] = queue[0]["surah"]
        state["current_surah_name"] = queue[0].get("name")
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "warning", "-nostdin",
            "-re",
            "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
            "-f", "concat", "-safe", "0", "-i", LIST,
            "-map", "0:v:0", "-map", "0:a:0",
            "-c", "copy",
            "-flvflags", "no_duration_filesize",
            "-progress", "pipe:1", "-nostats",
            "-f", "flv", RTMP,
        ]
        log("push start at surah", queue[0]["surah"], "restarts", state["restarts"])
        state["status"] = "connecting"
        started = time.time()
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             bufsize=1, universal_newlines=True)
        state["since"] = started

        def pump_out(proc):
            for line in proc.stdout:
                line = line.strip()
                if line.startswith("out_time_ms="):
                    try:
                        secs = int(line.split("=", 1)[1]) / 1000000.0
                        state["stream_seconds"] = max(0.0, secs)
                    except ValueError:
                        pass

        def pump_err(proc):
            for line in proc.stderr:
                line = line.strip()
                if line:
                    log("ffmpeg:", redact(line))
                    state["last_error"] = redact(line)[:300]

        threading.Thread(target=pump_out, args=(p,), daemon=True).start()
        threading.Thread(target=pump_err, args=(p,), daemon=True).start()

        time.sleep(20)
        if p.poll() is None:
            state["status"] = "live"
            state["restarts"] += 1
            log("live")
        p.wait()
        ran = time.time() - started
        state["status"] = "restarting"
        log("ffmpeg exit", p.returncode, "after", int(ran), "s")
        reached = base_ms + int(ran * 1000)
        s = surah_at_ms(reached)
        if s:
            idx = [i for i, q in enumerate(avail) if q["surah"] == s["surah"]]
            if idx:
                queue = avail[idx[0]:] or avail
                base_ms = sum(x["duration_ms"] for x in segments if x["surah"] < queue[0]["surah"])
        time.sleep(5)


class H(BaseHTTPRequestHandler):
    def _send(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        s = dict(state)
        s["uptime_seconds"] = int(time.time() - s["since"]) if s.get("since") else 0
        pos = s.get("stream_seconds", 0.0)
        s["position_seconds"] = int(pos)
        s["position_hours"] = round(pos / 3600.0, 2)
        seg = surah_at_ms(int(pos * 1000)) if segments else None
        if seg:
            s["current_surah"] = seg["surah"]
            s["current_surah_name"] = seg.get("name")
        s["server_time"] = int(time.time())
        self._send(json.dumps(s, ensure_ascii=False).encode("utf-8"))

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):
        pass


def keepalive():
    """Render's free plan spins a web service down after 15 idle minutes; an
    inbound request to our own public URL resets that timer."""
    url = os.environ.get("RENDER_EXTERNAL_URL", "").strip()
    if not url:
        log("no RENDER_EXTERNAL_URL; keepalive off")
        return
    while True:
        time.sleep(240)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "quran-live-keepalive"})
            with urllib.request.urlopen(req, timeout=30) as r:
                log("keepalive", r.status)
        except Exception as e:
            log("keepalive failed", repr(e)[:150])


if __name__ == "__main__":
    threading.Thread(target=stream, daemon=True).start()
    threading.Thread(target=keepalive, daemon=True).start()
    port = int(os.environ.get("PORT", 8080))
    log("listening on", port)
    HTTPServer(("0.0.0.0", port), H).serve_forever()
