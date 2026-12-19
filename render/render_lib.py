# -*- coding: utf-8 -*-
"""Quran page renderer for the @sowar_kamla live.

Text: Quran Foundation API (quran.com) `text_uthmani`, verse level, stored verbatim
in data.json.gz. Word timings: same API `verse_timings[].segments` for the exact
audio file (download.quranicaudio.com/.../yasser_ad-dussary/NNN.mp3).
Nothing is retyped, normalised or OCR'd.
"""
import gzip, json, os, re
from PIL import Image, ImageDraw, ImageFont

W, H = 1080, 1920
HERE = os.path.dirname(os.path.abspath(__file__))
FONT = os.path.join(HERE, 'fonts/AmiriQuran-Regular.ttf')
FONT_TITLE = os.path.join(HERE, 'fonts/Amiri-Bold.ttf')
FONT_UI = os.path.join(HERE, 'fonts/Amiri-Regular.ttf')
DATA = os.path.join(HERE, 'data.json.gz')
PANEL = (44, 258, 1036, 1704)
PAD = 40
TEXT_W = PANEL[2] - PANEL[0] - 2 * PAD
GOLD = (236, 203, 126)
TEXT_COL = (255, 253, 247)
VERSE_FONT_SIZE = 64
LINE_RATIO = 2.05
AR_DIGITS = '٠١٢٣٤٥٦٧٨٩'
WAQF = set('\u06D6\u06D7\u06D8\u06D9\u06DA\u06DB\u06DC\u06DD\u06DE\u06DF\u06E0\u06E1'
           '\u06E2\u06E3\u06E4\u06E5\u06E6\u06E7\u06E8\u06E9\u06EA\u06EB\u06EC\u06ED')

_bundle = None


def bundle():
    global _bundle
    if _bundle is None:
        _bundle = json.load(gzip.open(DATA, 'rt', encoding='utf-8'))
    return _bundle


def ar_num(n):
    return ''.join(AR_DIGITS[int(d)] for d in str(n))


def is_waqf(tok):
    return bool(tok) and all(ch in WAQF for ch in tok)


def chapter(c):
    return bundle()['chapters'][str(c)]


def surah_name(c):
    return bundle()['names'][str(c)]


def verse_tokens(ch):
    """Display tokens (text, start, end) from the verse's own Uthmani text."""
    out = []
    for vt in ch['verses']:
        disp = vt['text'].split()
        words = [w for w in vt['words'] if not re.fullmatch(r'[٠-٩]+', w.strip())]
        segs = vt.get('segments') or []
        seg_by_idx = {s[0]: (s[1], s[2]) for s in segs}
        v_start, v_end = vt['from'], vt['to']
        idxs = [i for i, tok in enumerate(disp) if not is_waqf(tok)]
        times = {}
        if len(idxs) == len(words) and segs:
            for pos, i in enumerate(idxs):
                st, en = seg_by_idx.get(pos + 1, (v_start, v_end))
                times[i] = (st, en)
        else:
            n = max(1, len(idxs))
            span = (v_end - v_start) / float(n)
            for pos, i in enumerate(idxs):
                times[i] = (v_start + pos * span, v_start + (pos + 1) * span)
        prev_end = v_start
        for i, tok in enumerate(disp):
            if i in times:
                st, en = times[i]
                prev_end = en
            else:
                st, en = prev_end, prev_end + 120
            out.append({'text': tok, 'start': int(st), 'end': int(en), 'verse': vt['key']})
        num = int(vt['key'].split(':')[1])
        out[-1]['text'] = out[-1]['text'] + ' ' + '﴿' + ar_num(num) + '﴾'
        out[-1]['end'] = v_end
    return out


class Layout:
    def __init__(self, size=VERSE_FONT_SIZE):
        self.font = ImageFont.truetype(FONT, size)
        self.line_h = int(size * LINE_RATIO)
        self.max_lines = (PANEL[3] - PANEL[1] - 2 * PAD) // self.line_h
        self.lines = []
        self.cur = []
        self.cur_w = 0

    def tw(self, s):
        return self.font.getlength(s, direction='rtl', language='ar')

    def flush(self):
        if self.cur:
            self.lines.append(self.cur)
            self.cur = []
            self.cur_w = 0

    def add(self, tok):
        space = self.tw(' ')
        w = self.tw(tok['text'])
        add_w = w + (space if self.cur else 0)
        if self.cur and self.cur_w + add_w > TEXT_W:
            self.flush()
            add_w = w
        if not self.cur and w > TEXT_W:
            return False
        if len(self.lines) >= self.max_lines:
            return False
        self.cur.append(tok)
        self.cur_w += add_w
        return True


def build_pages(c, audio_duration_ms=None):
    ch = chapter(c)
    toks = verse_tokens(ch)
    dur = audio_duration_ms or ch['duration']
    pages = []
    v1_start = ch['verses'][0]['from']
    if c not in (1, 9) and v1_start >= 900:
        pages.append({'kind': 'basmala', 'start': 0, 'end': v1_start})
    i = 0
    while i < len(toks):
        lay = Layout()
        page_toks = []
        while i < len(toks):
            if not lay.add(toks[i]):
                break
            page_toks.append(toks[i])
            i += 1
        if not page_toks:
            page_toks = [toks[i]]
            i += 1
            lay = Layout()
            lay.add(page_toks[0])
        lay.flush()
        pages.append({'kind': 'verses', 'start': page_toks[0]['start'],
                      'end': page_toks[-1]['end'],
                      'lines': [[tk['text'] for tk in ln] for ln in lay.lines]})
    for k in range(len(pages) - 1):
        pages[k]['end'] = max(pages[k]['end'], pages[k + 1]['start'])
    for p in pages:
        p['start'] = int(round(p['start'] / 100.0) * 100)
        p['end'] = int(round(p['end'] / 100.0) * 100)
    for k in range(len(pages) - 1):
        if pages[k]['end'] <= pages[k]['start']:
            pages[k]['end'] = pages[k]['start'] + 100
    pages[-1]['end'] = max(pages[-1]['end'], dur)
    return ch, surah_name(c), pages


def base_canvas():
    img = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for y in range(0, H, 2):
        if y < 320:
            a = int(190 * (1 - y / 320.0)) + 45
        elif y > 1580:
            a = int(185 * ((y - 1580) / 340.0)) + 45
        else:
            a = 45
        d.rectangle([0, y, W, y + 2], fill=(5, 9, 16, min(235, a)))
    d.rounded_rectangle(PANEL, radius=40, fill=(9, 13, 21, 176), outline=(236, 203, 126, 115), width=3)
    d.rounded_rectangle((PANEL[0] + 10, PANEL[1] + 10, PANEL[2] - 10, PANEL[3] - 10),
                        radius=32, outline=(236, 203, 126, 48), width=2)
    return img, d


def render_page(name, page, out_path):
    img, d = base_canvas()
    f_title = ImageFont.truetype(FONT_TITLE, 88)
    f_small = ImageFont.truetype(FONT_UI, 38)
    d.text((W // 2, 88), 'القرآن الكريم', font=f_small, fill=(236, 203, 126, 205),
           anchor='mm', direction='rtl', language='ar')
    title = 'سورة ' + name
    tw = f_title.getlength(title, direction='rtl', language='ar')
    d.rounded_rectangle([W // 2 - tw / 2 - 60, 128, W // 2 + tw / 2 + 60, 244], radius=26,
                        fill=(9, 13, 21, 130), outline=(236, 203, 126, 125), width=2)
    d.text((W // 2, 186), title, font=f_title, fill=GOLD + (255,), anchor='mm',
           direction='rtl', language='ar')
    d.line([(70, 252), (1010, 252)], fill=(236, 203, 126, 80), width=2)
    f_foot = ImageFont.truetype(FONT_UI, 40)
    d.text((W - 56, 1770), 'بصوت الشيخ ياسر الدوسري', font=f_foot, fill=(236, 203, 126, 230),
           anchor='ra', direction='rtl', language='ar')
    d.text((56, 1774), '@sowar_kamla', font=f_foot, fill=(236, 203, 126, 185), anchor='la')
    if page['kind'] == 'basmala':
        f_b = ImageFont.truetype(FONT, 76)
        d.text((W // 2, (PANEL[1] + PANEL[3]) // 2), 'بِسْمِ ٱللَّهِ ٱلرَّحْمَـٰنِ ٱلرَّحِيمِ',
               font=f_b, fill=TEXT_COL + (242,), anchor='mm', direction='rtl', language='ar')
    else:
        lay = Layout()
        block_h = len(page['lines']) * lay.line_h
        avail = PANEL[3] - PANEL[1] - 2 * PAD
        y = PANEL[1] + PAD + max(0, (avail - block_h) // 2)
        cx = (PANEL[0] + PANEL[2]) // 2
        for ln in page['lines']:
            d.text((cx, y), ' '.join(ln), font=lay.font, fill=TEXT_COL + (245,),
                   anchor='ma', direction='rtl', language='ar')
            y += lay.line_h
    img.save(out_path)
    return out_path


def render_surah(c, outdir, audio_duration_ms=None):
    ch, name, pages = build_pages(c, audio_duration_ms)
    os.makedirs(outdir, exist_ok=True)
    for k, p in enumerate(pages):
        render_page(name, p, os.path.join(outdir, '%05d.png' % k))
    return ch, name, pages
