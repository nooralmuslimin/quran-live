#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Quran live: the streamer (server.py, untouched) with a private control panel in front.

Panel paths: /, /healthz, /login, /logout, /claim/<token>, /action, /settings, /key
Everything else, including /status and the streamer's /start and /stop, goes to server.py.
Settings persist as this Render service's own environment variables.
"""
import base64, hashlib, hmac, json, os, secrets, time, urllib.error, urllib.request
from urllib.parse import parse_qs, quote

API = "https://api.render.com/v1"
PBKDF_ROUNDS = 200000
SESSION_TTL = 7 * 86400
LOCK_WINDOW = 900
LOCK_AFTER = 8

SURAHS = [
    "الفاتحة","البقرة","آل عمران","النساء","المائدة","الأنعام","الأعراف","الأنفال","التوبة","يونس",
    "هود","يوسف","الرعد","إبراهيم","الحجر","النحل","الإسراء","الكهف","مريم","طه",
    "الأنبياء","الحج","المؤمنون","النور","الفرقان","الشعراء","النمل","القصص","العنكبوت","الروم",
    "لقمان","السجدة","الأحزاب","سبأ","فاطر","يس","الصافات","ص","الزمر","غافر",
    "فصلت","الشورى","الزخرف","الدخان","الجاثية","الأحقاف","محمد","الفتح","الحجرات","ق",
    "الذاريات","الطور","النجم","القمر","الرحمن","الواقعة","الحديد","المجادلة","الحشر","الممتحنة",
    "الصف","الجمعة","المنافقون","التغابن","الطلاق","التحريم","الملك","القلم","الحاقة","المعارج",
    "نوح","الجن","المزمل","المدثر","القيامة","الإنسان","المرسلات","النبأ","النازعات","عبس",
    "التكوير","الانفطار","المطففين","الانشقاق","البروج","الطارق","الأعلى","الغاشية","الفجر","البلد",
    "الشمس","الليل","الضحى","الشرح","التين","العلق","القدر","البينة","الزلزلة","العاديات",
    "القارعة","التكاثر","العصر","الهمزة","الفيل","قريش","الماعون","الكوثر","الكافرون","النصر",
    "المسد","الإخلاص","الفلق","الناس",
]

STYLE = """
*{box-sizing:border-box}body{font-family:-apple-system,"Segoe UI",Tahoma,sans-serif;background:#0f1115;color:#e8e8ea;margin:0;padding:18px;line-height:1.7}
.wrap{max-width:640px;margin:0 auto}h1{font-size:20px;margin:0 0 14px}
.card{background:#181b22;border:1px solid #262a33;border-radius:14px;padding:16px;margin-bottom:14px}
.row{display:flex;justify-content:space-between;gap:10px;padding:6px 0;border-bottom:1px solid #22262e}
.row:last-child{border:0}.k{color:#9aa0aa}
.ok{color:#4ade80}.bad{color:#f87171}.warn{color:#fbbf24}
button{font:inherit;border:0;border-radius:10px;padding:12px 16px;margin:4px 4px 4px 0;cursor:pointer;background:#2b3140;color:#e8e8ea}
button.go{background:#166534}button:disabled{opacity:.45;cursor:not-allowed}button.stop{background:#7f1d1d}button.save{background:#1e3a8a}
input,select{font:inherit;width:100%;padding:11px;border-radius:10px;border:1px solid #333a46;background:#11141a;color:#e8e8ea;margin:6px 0}
label{display:block;margin-top:10px;color:#9aa0aa;font-size:14px}
.err{color:#f87171;margin:8px 0}.muted{color:#6b7280;font-size:13px}
"""


def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def page(title, body):
    return ("""<!doctype html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%s</title><style>%s</style></head><body><div class="wrap">%s</div></body></html>"""
            % (esc(title), STYLE, body)).encode("utf-8")


def human_ar(seconds):
    seconds = int(max(0, seconds or 0))
    h, rem = divmod(seconds, 3600)
    m, _ = divmod(rem, 60)

    def unit(n, one, two, few, many):
        if n == 1:
            return one
        if n == 2:
            return two
        if 3 <= n <= 10:
            return "%d %s" % (n, few)
        return "%d %s" % (n, many)

    if h:
        out = unit(h, "ساعة", "ساعتين", "ساعات", "ساعة")
        if m:
            out += " و" + unit(m, "دقيقة", "دقيقتين", "دقايق", "دقيقة")
        return out
    if m:
        return unit(m, "دقيقة", "دقيقتين", "دقايق", "دقيقة")
    return "أقل من دقيقة"


def hash_pw(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF_ROUNDS).hex()


class Panel:
    """controller: object with start(), stop(), status() -> dict"""

    def __init__(self, controller, env=None):
        self.c = controller
        self.env = env if env is not None else os.environ
        self.api_key = (self.env.get("RENDER_API_KEY") or "").strip()
        self.service_id = (self.env.get("RENDER_SERVICE_ID") or "").strip()
        self.secret = (self.env.get("PANEL_SECRET") or "").strip() or secrets.token_hex(32)
        self.claim = (self.env.get("PANEL_CLAIM") or "").strip()
        self.store = (self.env.get("PANEL_STORE") or "/tmp/quran-panel-store.json").strip()
        self.fails = {}
        if not (self.api_key and self.service_id):
            # No Render API here: keep settings in a file so the panel still works
            # (a host with a real disk; on Render this branch is never used).
            for k, v in self._store_read().items():
                if not self.env.get(k):
                    self.env[k] = v

    # ---------- state ----------
    def pass_record(self):
        return (self.env.get("PANEL_PASS") or "").strip()

    def configured(self):
        return bool(self.pass_record())

    def reciter_options(self):
        raw = (self.env.get("RECITERS_JSON") or "").strip()
        if raw:
            try:
                d = json.loads(raw)
                if isinstance(d, dict) and d:
                    return {k: (v.get("label", k) if isinstance(v, dict) else str(v)) for k, v in d.items()}
            except Exception:
                pass
        return {"dosari": "ياسر الدوسري"}

    def current_reciter(self):
        r = (self.env.get("RECITER") or "dosari").strip()
        return r if r in self.reciter_options() else "dosari"

    def reciter_manifest(self, slug):
        raw = (self.env.get("RECITERS_JSON") or "").strip()
        try:
            d = json.loads(raw)
            v = d.get(slug) or {}
            return (v.get("manifest") or "").strip() if isinstance(v, dict) else ""
        except Exception:
            return ""

    def background_manifest(self, name):
        raw = (self.env.get("BACKGROUNDS_JSON") or "").strip()
        try:
            d = json.loads(raw)
            if isinstance(d, list):
                return ""
            v = d.get(name) or {}
            return (v.get("manifest") or "").strip() if isinstance(v, dict) else ""
        except Exception:
            return ""

    def backgrounds(self):
        raw = (self.env.get("BACKGROUNDS_JSON") or "").strip()
        try:
            d = json.loads(raw)
            if isinstance(d, list) and d:
                return d
        except Exception:
            pass
        return ["default"]

    def current_background(self):
        b = (self.env.get("BACKGROUND") or "default").strip()
        return b if b in self.backgrounds() else "default"

    def key_set(self):
        return bool((self.env.get("RTMP_URL") or "").strip())

    def _store_read(self):
        try:
            with open(self.store, "r", encoding="utf-8") as f:
                d = json.load(f)
                return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _store_write(self, key, value):
        d = self._store_read()
        d[key] = value
        tmp = self.store + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f)
        os.replace(tmp, self.store)
        try:
            os.chmod(self.store, 0o600)
        except Exception:
            pass

    def set_env(self, key, value):
        """Write one variable on this service only. Returns (ok, message)."""
        if not self.api_key or not self.service_id:
            try:
                self._store_write(key, value)
                self.env[key] = value
                return True, ""
            except Exception as e:
                return False, "مش قادر أحفظ الإعداد: %s" % e
        url = "%s/services/%s/env-vars/%s" % (API, quote(self.service_id, safe=""), quote(key, safe=""))
        req = urllib.request.Request(
            url, method="PUT",
            data=json.dumps({"value": value}).encode("utf-8"),
            headers={"Authorization": "Bearer %s" % self.api_key,
                     "Content-Type": "application/json",
                     "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                r.read()
            self.env[key] = value
            return True, ""
        except urllib.error.HTTPError as e:
            try:
                detail = e.read().decode("utf-8", "replace")[:200]
            except Exception:
                detail = ""
            return False, "السيرفر رفض الحفظ (%s) %s" % (e.code, detail)
        except Exception as e:
            return False, "مش قادر أوصل للسيرفر: %s" % e

    # ---------- auth ----------
    def _sign(self, msg):
        return hmac.new(self.secret.encode(), msg.encode(), hashlib.sha256).hexdigest()

    def new_session(self):
        exp = str(int(time.time()) + SESSION_TTL)
        return "%s.%s" % (exp, self._sign("sess:" + exp))

    def session_ok(self, cookie_header):
        for part in (cookie_header or "").split(";"):
            part = part.strip()
            if part.startswith("sid="):
                val = part[4:]
                if "." not in val:
                    return None
                exp, sig = val.split(".", 1)
                if not exp.isdigit() or int(exp) < time.time():
                    return None
                if hmac.compare_digest(sig, self._sign("sess:" + exp)):
                    return exp
        return None

    def csrf_for(self, exp):
        return hmac.new(self.secret.encode(), ("csrf:" + (exp or "")).encode(), hashlib.sha256).hexdigest()[:32]

    def cookie(self, exp, clear=False):
        if clear:
            return "sid=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Strict"
        val = self.new_session() if exp is None else "%s.%s" % (exp, self._sign("sess:" + exp))
        return "sid=%s; Path=/; Max-Age=%d; HttpOnly; Secure; SameSite=Strict" % (val, SESSION_TTL)

    def locked(self, ip):
        now = time.time()
        hits = [t for t in self.fails.get(ip, []) if now - t < LOCK_WINDOW]
        self.fails[ip] = hits
        return len(hits) >= LOCK_AFTER

    def note_fail(self, ip):
        if len(self.fails) > 5000:
            self.fails.clear()
        self.fails.setdefault(ip, []).append(time.time())

    # ---------- pages ----------
    def login_page(self, err=""):
        body = '<h1>لوحة تحكم البث</h1><div class="card">'
        if err:
            body += '<div class="err">%s</div>' % esc(err)
        body += """<form method="post" action="/login">
<label>كلمة السر</label><input type="password" name="pw" autocomplete="current-password" required>
<button class="save" type="submit">دخول</button></form></div>"""
        return page("دخول", body)

    def claim_page(self, err=""):
        body = '<h1>إعداد اللوحة</h1><div class="card">'
        if err:
            body += '<div class="err">%s</div>' % esc(err)
        body += """<p>حدّد كلمة سر للوحة. متبعتش لحد، وبتتخزن مشفرة.</p>
<form method="post" action="/claim/%s">
<label>كلمة السر</label><input type="password" name="pw" autocomplete="new-password" required>
<label>تأكيد كلمة السر</label><input type="password" name="pw2" autocomplete="new-password" required>
<button class="save" type="submit">حفظ</button></form></div>""" % esc(self.claim)
        return page("إعداد اللوحة", body)

    def dashboard(self, exp, msg=""):
        st = {}
        try:
            st = self.c.status() or {}
        except Exception as e:
            st = {"status": "unknown", "last_error": str(e)}
        status = str(st.get("status") or "")
        paused = bool(st.get("paused"))
        labels = {
            "live": ('<span class="ok">شغال</span>', "البث شغال"),
            "connecting": ('<span class="warn">بيتوصل</span>', "البث بيتوصل"),
            "restarting": ('<span class="warn">بيعيد التشغيل</span>', "البث بيعيد التشغيل"),
            "waiting": ('<span class="warn">مستني السورة الجديدة</span>', "البث مستني"),
            "paused": ('<span class="bad">واقف</span>', "البث واقف"),
            "no-key": ('<span class="bad">مفيش مفتاح بث</span>', "مفيش مفتاح بث"),
            "booting": ('<span class="warn">بيبدأ</span>', "بيبدأ"),
        }
        if paused:
            health, state_text = labels["paused"]
        else:
            health, state_text = labels.get(status, ('<span class="warn">%s</span>' % esc(status or "مش معروف"), "قيد التشغيل"))

        rows = [("حالة البث", health)]

        has_offset = "surah_offset_seconds" in st
        name = st.get("current_surah_name") if has_offset else None
        if has_offset and name:
            rows.append(("السورة الحالية", "سورة " + esc(name)))
            rows.append(("مشى من السورة", human_ar(st.get("surah_offset_seconds"))))
        else:
            rows.append(("السورة الحالية", '<span class="muted">%s</span>' % state_text))

        rows.append(("مدة البث", human_ar(st.get("position_seconds"))))
        if st.get("segments_total"):
            rows.append(("السور الجاهزة", "%s من %s" % (esc(st.get("segments_available", 0)), esc(st.get("segments_total")))))
        if st.get("queue_len"):
            rows.append(("في الانتظار", esc(st.get("queue_len"))))
        if st.get("waiting_for"):
            rows.append(("مستني سورة رقم", esc(st.get("waiting_for"))))
        if st.get("last_error"):
            rows.append(("آخر ملاحظة", '<span class="muted">%s</span>' % esc(str(st["last_error"])[:160])))

        body = '<h1>لوحة تحكم البث</h1>'
        if msg:
            body += '<div class="card">%s</div>' % msg
        body += '<div class="card">' + "".join(
            '<div class="row"><span class="k">%s</span><span>%s</span></div>' % (k, v) for k, v in rows
        ) + "</div>"

        csrf = self.csrf_for(exp)
        body += """<div class="card"><form method="post" action="/action">
<input type="hidden" name="csrf" value="%s">
<button class="go" name="do" value="start" disabled title="متوقف مؤقتًا">تشغيل البث (متوقف مؤقتًا)</button>
<button class="stop" name="do" value="stop">إيقاف البث</button>
</form></div>""" % csrf

        body += ('<div class="card"><div class="row"><span class="k">مفتاح البث</span>'
                 '<span class="%s">%s</span></div>'
                 '<form method="get" action="/key"><button type="submit">تغيير المفتاح</button></form></div>'
                 % ("ok" if self.key_set() else "bad", "متسجل" if self.key_set() else "مش متسجل"))

        recs = self.reciter_options()
        bgs = self.backgrounds()
        if len(recs) > 1 or len(bgs) > 1:
            opts = "".join('<option value="%s"%s>%s</option>' % (k, " selected" if k == self.current_reciter() else "", esc(v))
                           for k, v in recs.items())
            bgopts = "".join('<option value="%s"%s>%s</option>' % (esc(b), " selected" if b == self.current_background() else "",
                                                                   "الخلفية الأساسية" if b == "default" else esc(b))
                             for b in bgs)
            body += """<div class="card"><form method="post" action="/settings">
<input type="hidden" name="csrf" value="%s">
<label>القارئ</label><select name="reciter">%s</select>
<label>الخلفية</label><select name="background">%s</select>
<button class="save" type="submit">حفظ</button>
<div class="muted">الحفظ بيوقف البث شوية ويرجع لوحده على الإعداد الجديد.</div>
</form></div>""" % (csrf, opts, bgopts)

        body += ('<div class="card"><form method="post" action="/logout">'
                 '<input type="hidden" name="csrf" value="%s">'
                 '<button type="submit">خروج</button></form></div>' % csrf)
        return page("لوحة تحكم البث", body)

    def key_page(self, exp, err=""):
        csrf = self.csrf_for(exp)
        body = '<h1>مفتاح البث</h1><div class="card">'
        if err:
            body += '<div class="err">%s</div>' % esc(err)
        body += """<p>افتح يوتيوب ستوديو ← إنشاء بث ← إعدادات البث، وهتلاقي «رابط البث» و«مفتاح البث».</p>
<p>حطهم في سطر واحد بالشكل ده:</p><p class="muted" dir="ltr">rtmp://a.rtmp.youtube.com/live2/KEY</p>
<form method="post" action="/key"><input type="hidden" name="csrf" value="%s">
<label>رابط البث والمفتاح</label>
<input name="rtmp" value="" dir="ltr" style="text-align:left" placeholder="rtmp://a.rtmp.youtube.com/live2/..." autocomplete="off" spellcheck="false">
<button class="save" type="submit">حفظ</button></form>
<div class="muted">المفتاح بيتخزن في إعدادات السيرفر بس، ومش بيظهر في أي صفحة.</div>
<form method="get" action="/"><button type="submit">رجوع</button></form></div>""" % csrf
        return page("مفتاح البث", body)

    # ---------- routing ----------
    def handle(self, method, path, headers, body, ip):
        path = path.split("?", 1)[0]
        headers = {k.lower(): v for k, v in (headers or {}).items()}
        form = {}
        if method == "POST":
            try:
                form = {k: v[0] for k, v in parse_qs((body or b"").decode("utf-8", "replace")).items()}
            except Exception:
                form = {}
        exp = self.session_ok(headers.get("cookie", ""))

        if path == "/healthz":
            return 200, [("Content-Type", "text/plain; charset=utf-8")], b"ok"

        # first-run claim
        if path.startswith("/claim/"):
            if self.configured() or not self.claim or path != "/claim/" + self.claim:
                return 404, [("Content-Type", "text/plain; charset=utf-8")], b"not found"
            if method == "GET":
                return 200, [("Content-Type", "text/html; charset=utf-8")], self.claim_page()
            if method != "POST":
                return 405, [], b""
            pw, pw2 = form.get("pw", ""), form.get("pw2", "")
            if len(pw) < 8:
                return 400, [("Content-Type", "text/html; charset=utf-8")], self.claim_page("كلمة السر لازم ٨ حروف على الأقل.")
            if pw != pw2:
                return 400, [("Content-Type", "text/html; charset=utf-8")], self.claim_page("الكلمتين مش زي بعض.")
            salt = secrets.token_hex(16)
            ok, err = self.set_env("PANEL_PASS", "pbkdf2$%d$%s$%s" % (PBKDF_ROUNDS, salt, hash_pw(pw, salt)))
            if not ok:
                return 500, [("Content-Type", "text/html; charset=utf-8")], self.claim_page(err)
            return 303, [("Location", "/"), ("Set-Cookie", self.cookie(None))], b""

        if path == "/login":
            if method == "POST":
                if self.locked(ip):
                    return 429, [("Content-Type", "text/html; charset=utf-8")], self.login_page("محاولات كتير. استنى ربع ساعة.")
                rec = self.pass_record()
                good = False
                if rec.startswith("pbkdf2$"):
                    try:
                        _, rounds, salt, want = rec.split("$", 3)
                        got = hashlib.pbkdf2_hmac("sha256", form.get("pw", "").encode(), bytes.fromhex(salt), int(rounds)).hex()
                        good = hmac.compare_digest(got, want)
                    except Exception:
                        good = False
                if not good:
                    self.note_fail(ip)
                    return 401, [("Content-Type", "text/html; charset=utf-8")], self.login_page("كلمة السر غلط.")
                return 303, [("Location", "/"), ("Set-Cookie", self.cookie(None))], b""
            return 200, [("Content-Type", "text/html; charset=utf-8")], self.login_page()

        # everything below needs a session
        if not self.configured():
            # Nothing is set up yet. Answer the host's health check with a plain
            # page: no hint that a claim path exists, nothing to click.
            if path in ("/", "/healthz") and method == "GET":
                return 200, [("Content-Type", "text/html; charset=utf-8")], page(
                    "اللوحة", '<div class="card"><h1>اللوحة لسه متظبطتش</h1></div>')
            return 404, [("Content-Type", "text/plain; charset=utf-8")], b"not found"
        if not exp:
            # No session: show the login page itself, so a health check on "/" sees 200.
            if path == "/" and method == "GET":
                return 200, [("Content-Type", "text/html; charset=utf-8")], self.login_page()
            return 303, [("Location", "/login")], b""

        if path == "/logout":
            if method != "POST" or not hmac.compare_digest(form.get("csrf", ""), self.csrf_for(exp)):
                return 400, [], b""
            return 303, [("Location", "/login"), ("Set-Cookie", self.cookie(None, clear=True))], b""

        if method == "POST" and path in ("/action", "/settings", "/key"):
            if not hmac.compare_digest(form.get("csrf", ""), self.csrf_for(exp)):
                return 400, [("Content-Type", "text/html; charset=utf-8")], self.dashboard(exp, '<div class="err">الطلب مرفوض. جرّب تاني.</div>')

        if path == "/" and method == "GET":
            return 200, [("Content-Type", "text/html; charset=utf-8")], self.dashboard(exp)

        if path == "/action" and method == "POST":
            do = form.get("do", "")
            try:
                if do == "start":
                    return 200, [("Content-Type", "text/html; charset=utf-8")], self.dashboard(exp, '<div class="err">تشغيل البث متوقف مؤقتًا لحد ما نقرر موضوع تيك توك.</div>')
                elif do == "stop":
                    self.c.stop()
                elif do == "restart":
                    self.c.restart() if hasattr(self.c, "restart") else (self.c.stop(), self.c.start())
            except Exception as e:
                return 200, [("Content-Type", "text/html; charset=utf-8")], self.dashboard(exp, '<div class="err">%s</div>' % esc(e))
            return 303, [("Location", "/")], b""

        if path == "/settings" and method == "POST":
            r, b = form.get("reciter", ""), form.get("background", "")
            changed = False
            if r and r in self.reciter_options() and r != self.current_reciter():
                ok, err = self.set_env("RECITER", r)
                if not ok:
                    return 200, [("Content-Type", "text/html; charset=utf-8")], self.dashboard(exp, '<div class="err">%s</div>' % esc(err))
                man = self.reciter_manifest(r)
                if man:
                    ok, err = self.set_env("MANIFEST_URL", man)
                    if not ok:
                        return 200, [("Content-Type", "text/html; charset=utf-8")], self.dashboard(exp, '<div class="err">%s</div>' % esc(err))
                changed = True
            if b and b in self.backgrounds() and b != self.current_background():
                ok, err = self.set_env("BACKGROUND", b)
                if not ok:
                    return 200, [("Content-Type", "text/html; charset=utf-8")], self.dashboard(exp, '<div class="err">%s</div>' % esc(err))
                man = self.background_manifest(b)
                if man:
                    ok, err = self.set_env("MANIFEST_URL", man)
                    if not ok:
                        return 200, [("Content-Type", "text/html; charset=utf-8")], self.dashboard(exp, '<div class="err">%s</div>' % esc(err))
                changed = True
            msg = ('<span class="warn">اتحفظ. البث هيقف دقيقة ويرجع لوحده.</span>' if changed else "مفيش تغيير.")
            return 200, [("Content-Type", "text/html; charset=utf-8")], self.dashboard(exp, msg)

        if path == "/key":
            if method == "GET":
                return 200, [("Content-Type", "text/html; charset=utf-8")], self.key_page(exp)
            url = (form.get("rtmp") or "").strip()
            if not url.startswith("rtmp://"):
                return 400, [("Content-Type", "text/html; charset=utf-8")], self.key_page(exp, "الرابط لازم يبدأ بـ rtmp://")
            ok, err = self.set_env("RTMP_URL", url)
            if not ok:
                return 500, [("Content-Type", "text/html; charset=utf-8")], self.key_page(exp, err)
            return 200, [("Content-Type", "text/html; charset=utf-8")], self.dashboard(exp, '<span class="warn">المفتاح اتحفظ. البث هيقف دقيقة ويرجع لوحده.</span>')

        return None


SECURITY_HEADERS = [
    ("X-Frame-Options", "DENY"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("Strict-Transport-Security", "max-age=31536000"),
    ("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; form-action 'self'"),
]

import threading
from http.server import ThreadingHTTPServer

import server

PANEL_PATHS = ("/", "/healthz", "/login", "/logout", "/action", "/settings", "/key")


def public_status():
    """Same shape server.py serves at /status, without touching the socket."""
    s = dict(getattr(server, "state", {}) or {})
    s.pop("queue", None)
    s.pop("proc", None)
    s["uptime_seconds"] = int(time.time() - s["since"]) if s.get("since") else 0
    pos = s.get("stream_seconds", 0.0) or 0.0
    s["position_seconds"] = int(pos)
    s["position_hours"] = round(pos / 3600.0, 2)
    q = getattr(server, "state", {}).get("queue") or []
    acc = 0.0
    cur = s.get("current_surah")
    for c in q:
        acc += server.seg_duration(c) / 1000.0
        if pos < acc:
            cur = c
            break
    else:
        if q:
            cur = q[-1]
    if cur:
        s["current_surah"] = cur
        s["current_surah_name"] = server.seg_name(cur)
    return s


class Controller:
    """The streamer's own controls."""

    def start(self):
        server.state["paused"] = False

    def stop(self):
        server.state["paused"] = True
        proc = server.state.get("proc")
        if proc is not None and proc.poll() is None:
            proc.terminate()

    def restart(self):
        self.stop()
        time.sleep(1)
        self.start()

    def status(self):
        return public_status()


PANEL = Panel(Controller())


def client_ip(handler):
    fwd = handler.headers.get("X-Forwarded-For", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return handler.client_address[0]


class Handler(server.H):
    def _panel(self, method):
        path = (self.path or "").split("?", 1)[0]
        if not (path in PANEL_PATHS or path.startswith("/claim/")):
            return False
        body = b""
        if method == "POST":
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length:
                body = self.rfile.read(min(length, 8192))
        resp = PANEL.handle(method, self.path, dict(self.headers), body, client_ip(self))
        if resp is None:
            return False
        status, headers, payload = resp
        self.send_response(status)
        for k, v in list(headers) + SECURITY_HEADERS:
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
        return True

    def do_GET(self):
        if self._panel("GET"):
            return
        return super().do_GET()

    def do_POST(self):
        if self._panel("POST"):
            return
        return super().do_POST()

    def do_HEAD(self):
        path = (self.path or "").split("?", 1)[0]
        if path in PANEL_PATHS or path.startswith("/claim/"):
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        return super().do_HEAD()


def main():
    for name in ("stream", "keepalive", "count_available"):
        fn = getattr(server, name, None)
        if callable(fn):
            threading.Thread(target=fn, daemon=True).start()
    port = int(os.environ.get("PORT", 8080))
    print("quran-live + panel listening on %d" % port, flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
