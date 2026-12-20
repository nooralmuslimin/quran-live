import json
import os
import subprocess
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

RTMP = os.environ.get("RTMP_URL", "").strip()
RTMP2 = os.environ.get("RTMP_URL_2", "").strip()
OUTPUTS = os.environ.get("OUTPUTS", "youtube").strip().lower()
MANIFEST_URL = os.environ.get(
    "MANIFEST_URL",
    "https://raw.githubusercontent.com/nooralmuslimin/quran-live/main/manifest.json",
)
LIST = "/tmp/list.txt"
MAX_WAIT = 900
HERE = os.path.dirname(os.path.abspath(__file__))

state = {
    "status": "booting",
    "version": "3-text",
    "stream_seconds": 0.0,
    "current_surah": None,
    "current_surah_name": None,
    "segments_total": 0,
    "segments_available": 0,
    "waiting_for": None,
    "skipped": [],
    "queue_len": 0,
    "queue": [],
    # the encoder boots paused: it must never resume pushing on its own after a
    # deploy or a crash. Something has to press start on the panel or /start.
    "paused": True,
    "proc": None,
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
    for url in (RTMP, RTMP2):
        if url:
            key = url.rsplit("/", 1)[-1]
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


def seg_url(c):
    for s in segments:
        if s["surah"] == c:
            return s["url"]
    return ""


def seg_name(c):
    for s in segments:
        if s["surah"] == c:
            return s.get("name")
    return None


def seg_duration(c):
    for s in segments:
        if s["surah"] == c:
            return s["duration_ms"]
    return 0


def surah_at_ms(ms):
    for i, c in enumerate(cum):
        if ms < c:
            return segments[i]
    return segments[-1] if segments else None


def write_list(nums):
    with open(LIST, "w") as f:
        for c in nums:
            u = seg_url(c)
            if u:
                f.write("file '%s'\n" % u)


def start_surah():
    try:
        n = int(os.environ.get("START_SURAH", "1"))
    except ValueError:
        n = 1
    return min(max(n, 1), 114)


def stream():
    load_manifest()
    if not RTMP and not RTMP2:
        state["status"] = "no-key"
        while True:
            time.sleep(60)

    nxt = start_surah()
    last = None
    while True:
        pending = nxt
        repeat = False
        # the playlist follows the manifest order, which may skip surahs
        # (for example while long ones are being re-rendered)
        order = [s["surah"] for s in segments] or [1]
        if nxt not in order:
            nxt = order[0]
        i = order.index(nxt)
        url = seg_url(nxt)
        waited = 0
        while not url_ok(url):
            state["status"] = "waiting"
            state["waiting_for"] = nxt
            if waited >= 120 and last is not None:
                # keep the stream alive by repeating the last surah rather than
                # going silent while this one is still being rendered
                log("waiting for", nxt, "- repeating", last)
                queue = [last]
                repeat = True
                break
            time.sleep(20)
            waited += 20
            if waited >= MAX_WAIT:
                log("giving up on", nxt, "for now, skipping")
                state["skipped"].append(nxt)
                i = (i + 1) % len(order)
                nxt = order[i]
                url = seg_url(nxt)
                waited = 0
        else:
            queue = []
            j = i
            while j < len(order) and url_ok(seg_url(order[j])):
                queue.append(order[j])
                j += 1
            if not queue:
                queue = [nxt]

        write_list(queue)
        state["waiting_for"] = None
        state["current_surah"] = queue[0]
        state["current_surah_name"] = seg_name(queue[0])
        state["queue_len"] = len(queue)
        state["queue"] = queue
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "warning", "-nostdin",
            "-re",
            "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
            "-f", "concat", "-safe", "0", "-i", LIST,
            "-map", "0:v:0", "-map", "0:a:0",
            "-c", "copy",
            "-progress", "pipe:1", "-nostats",
        ]
        dests = []
        if "youtube" in OUTPUTS and RTMP:
            dests.append(RTMP)
        if "restream" in OUTPUTS and RTMP2:
            dests.append(RTMP2)
        if not dests:
            dests = [RTMP or RTMP2]
        if len(dests) > 1:
            # one remux, several RTMP destinations: the segments are already
            # encoded, so this is a copy, not a second encode. onfail=ignore
            # keeps the other outputs alive if one destination rejects us.
            slaves = "|".join(
                "[f=flv:onfail=ignore:flvflags=no_duration_filesize]" + u
                for u in dests
            )
            cmd += ["-tag:v", "7", "-tag:a", "10", "-f", "tee", slaves]
        else:
            cmd += ["-flvflags", "no_duration_filesize", "-f", "flv", dests[0]]
        state["outputs"] = len(dests)
        while state.get("paused"):
            state["status"] = "paused"
            time.sleep(2)
        log("push start at surah", queue[0], "queue", len(queue), "restarts", state["restarts"])
        state["status"] = "connecting"
        state["stream_seconds"] = 0.0
        started = time.time()
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             bufsize=1, universal_newlines=True)
        state["since"] = started
        state["proc"] = p

        def pump_out(proc):
            for line in proc.stdout:
                line = line.strip()
                if line.startswith("out_time_ms="):
                    try:
                        state["stream_seconds"] = max(0.0, int(line.split("=", 1)[1]) / 1000000.0)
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
        # how far through the queue did it get?
        reached_ms = int(state.get("stream_seconds", 0) * 1000)
        acc = 0
        done = 0
        for c in queue:
            acc += seg_duration(c)
            if reached_ms >= acc:
                done += 1
            else:
                break
        if done == 0:
            done = 1  # at least the first one started
        last = queue[max(0, done - 1)]
        if repeat:
            nxt = pending
        else:
            idx = order.index(queue[0]) if queue[0] in order else 0
            nxt = order[(idx + done) % len(order)]
        log("next surah", nxt, "last", last)
        time.sleep(3)


class H(BaseHTTPRequestHandler):
    def _send(self, body):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?")[0] not in ("/", "/status"):
            self._json(404, {"error": "not found"})
            return
        s = dict(state)
        q = list(s.get("queue") or [])
        s.pop("queue", None)
        s.pop("proc", None)
        s["uptime_seconds"] = int(time.time() - s["since"]) if s.get("since") else 0
        pos = s.get("stream_seconds", 0.0)
        s["position_seconds"] = int(pos)
        s["position_hours"] = round(pos / 3600.0, 2)
        acc = 0.0
        cur = s.get("current_surah")
        offset = None
        for c in q:
            d = seg_duration(c) / 1000.0
            if pos < acc + d:
                cur = c
                offset = pos - acc
                break
            acc += d
        else:
            if q:
                cur = q[-1]
                offset = pos - acc
        if cur:
            s["current_surah"] = cur
            s["current_surah_name"] = seg_name(cur)
        s["surah_offset_seconds"] = int(offset) if offset is not None else None
        s["server_time"] = int(time.time())
        self._send(json.dumps(s, ensure_ascii=False).encode("utf-8"))

    def do_POST(self):
        path = self.path.split("?")[0]
        if path == "/stop":
            state["paused"] = True
            proc = state.get("proc")
            if proc and proc.poll() is None:
                proc.terminate()
            self._json(200, {"paused": True})
        elif path == "/start":
            state["paused"] = False
            self._json(200, {"paused": False})
        else:
            self._json(404, {"error": "not found"})

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):
        pass


def count_available():
    while True:
        if not segments:
            time.sleep(5)
            continue
        try:
            ok = 0
            lock = threading.Lock()

            def work(x):
                nonlocal ok
                if url_ok(x["url"], timeout=15):
                    with lock:
                        ok += 1

            threads = [threading.Thread(target=work, args=(x,)) for x in segments]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            state["segments_available"] = ok
            log("available", ok, "of", len(segments))
        except Exception as e:
            log("count failed", repr(e)[:120])
        time.sleep(300)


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
    threading.Thread(target=count_available, daemon=True).start()
    port = int(os.environ.get("PORT", 8080))
    log("listening on", port)
    HTTPServer(("0.0.0.0", port), H).serve_forever()
