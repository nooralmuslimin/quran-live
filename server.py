import os, subprocess, threading, time, json, re, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

RTMP = os.environ.get("RTMP_URL", "").strip()
BASE = "https://download.quranicaudio.com/quran/yasser_ad-dussary/%03d.mp3"
LIST = "/tmp/list.txt"
BG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bg.mp4")
N = 114
BITRATE = 128000.0  # quranicaudio Dosari mp3s are 128 kbps CBR

state = {
    "status": "booting",
    "stream_seconds": 0.0,
    "audio_track": True,
    "surahs": 0,
    "since": None,
    "restarts": 0,
    "audio_seconds": 0.0,
    "current_surah": None,
    "last_error": None,
    "version": "2",
}
durations = [0.0] * (N + 1)  # index 1..114


def log(*a):
    print(*a, flush=True)


def redact(text):
    """Keep the stream key out of logs."""
    if RTMP:
        key = RTMP.rsplit("/", 1)[-1]
        if key and key in text:
            text = text.replace(key, "***KEY***")
    return text


def probe(i):
    """Estimate each surah's length from its size (CBR 128 kbps)."""
    try:
        req = urllib.request.Request(BASE % i, method="HEAD")
        with urllib.request.urlopen(req, timeout=20) as r:
            size = int(r.headers.get("content-length", 0))
        if size > 10000:
            durations[i] = size * 8.0 / BITRATE
            return True
    except Exception as e:
        log("probe failed", i, e)
    durations[i] = 900.0  # fallback ~15 min
    return False


def start_offset():
    """Resume from a surah set by START_SURAH (used to continue after YouTube's 12h cap)."""
    try:
        n = int(os.environ.get("START_SURAH", "1"))
    except ValueError:
        n = 1
    n = min(max(n, 1), N)
    return n


def prepare():
    ok = 0
    for i in range(1, N + 1):
        if probe(i):
            ok += 1
        state["surahs"] = i
    log("audio probed", ok, "of", N, "total hours", round(sum(durations) / 3600.0, 2))
    start = start_offset()
    if start > 1:
        state["audio_seconds"] = sum(durations[1:start])
        state["current_surah"] = start
        log("resuming from surah", start, "at", int(state["audio_seconds"]), "s")
    state["status"] = "ready"


def write_list(start_index):
    """Concat list in Mushaf order, wrapping around from start_index."""
    order = list(range(start_index, N + 1)) + list(range(1, start_index))
    with open(LIST, "w") as f:
        for i in order:
            f.write("file '%s'\n" % (BASE % i))
    return order


def surah_at(seconds):
    """Which surah the stream has reached after `seconds` of audio."""
    acc = 0.0
    for i in range(1, N + 1):
        acc += durations[i]
        if seconds < acc:
            return i
    return N


def stream():
    while state["surahs"] < N:
        time.sleep(2)
    if not RTMP:
        state["status"] = "no-key"
        log("RTMP_URL is empty; nothing to push")
        while True:
            time.sleep(60)

    while True:
        start = surah_at(state["audio_seconds"]) if state["audio_seconds"] else 1
        write_list(start)
        state["current_surah"] = start
        cmd = [
            "ffmpeg", "-hide_banner", "-loglevel", "warning", "-nostdin",
            "-re", "-stream_loop", "-1", "-i", BG,
            "-protocol_whitelist", "file,http,https,tcp,tls,crypto",
            "-re", "-f", "concat", "-safe", "0", "-i", LIST,
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "96k", "-ar", "44100", "-ac", "2",
            "-flvflags", "no_duration_filesize",
            "-progress", "pipe:1", "-nostats",
            "-f", "flv", RTMP,
        ]
        log("push start at surah", start, "restarts", state["restarts"])
        started = time.time()
        state["status"] = "connecting"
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
        threading.Thread(target=pump_out, args=(p,), daemon=True).start()

        def pump(proc):
            for line in proc.stderr:
                line = line.strip()
                if line:
                    log("ffmpeg:", redact(line))
                    state["last_error"] = redact(line)[:300]
        threading.Thread(target=pump, args=(p,), daemon=True).start()

        time.sleep(20)
        if p.poll() is None:
            state["status"] = "live"
            state["restarts"] += 1
            log("live")
        p.wait()
        ran = time.time() - started
        state["audio_seconds"] += ran
        state["status"] = "restarting"
        log("ffmpeg exit", p.returncode, "after", int(ran), "s")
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
        pos = s.get("audio_seconds", 0.0) + s.get("stream_seconds", 0.0)
        s["position_seconds"] = int(pos)
        s["position_hours"] = round(pos / 3600.0, 2)
        s["current_surah"] = surah_at(pos) if pos else s.get("current_surah")
        s["audio_hours"] = round(s.get("audio_seconds", 0) / 3600.0, 2)
        s["server_time"] = int(time.time())
        self._send(json.dumps(s).encode())

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    threading.Thread(target=prepare, daemon=True).start()
    threading.Thread(target=stream, daemon=True).start()
    port = int(os.environ.get("PORT", 8080))
    log("listening on", port)
    HTTPServer(("0.0.0.0", port), H).serve_forever()
