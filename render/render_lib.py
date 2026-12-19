# -*- coding: utf-8 -*-
"""Quran page renderer for the @sowar_kamla live.

Text: Quran Foundation API (quran.com) `text_uthmani`, verse level, stored verbatim
in data.json.gz. Word timings: same API `verse_timings[].segments` for the exact
audio file (download.quranicaudio.com/.../yasser_ad-dussary/NNN.mp3).
Nothing is retyped, normalised or OCR'd.
"""
import gzip, json, os, re
from PIL import Image, ImageDraw, ImageFont

W, H = 1920, 1080
HERE = os.path.dirname(os.path.abspath(__file__))
FONT = os.path.join(HERE, 'fonts/AmiriQuran-Regular.ttf')
FONT_TITLE = os.path.join(HERE, 'fonts/Amiri-Bold.ttf')
FONT_UI = os.path.join(HERE, 'fonts/Amiri-Regular.ttf')
_DATA_ENV = os.environ.get('DATA_FILE', '').strip()
DATA = ((_DATA_ENV if os.path.isabs(_DATA_ENV) else os.path.join(HERE, '..', _DATA_ENV))
        if _DATA_ENV else os.path.join(HERE, 'data.json.gz'))
PANEL = (238, 182, 1682, 918)
PAD = 44
TEXT_W = PANEL[2] - PANEL[0] - 2 * PAD
GOLD = (236, 203, 126)
TEXT_COL = (255, 253, 247)
VERSE_FONT_SIZE = 60
LINE_RATIO = 1.92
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


def panel_box(nlines):
    """Panel sized to the text it holds, centred in the safe area."""
    lay_h = int(VERSE_FONT_SIZE * LINE_RATIO)
    lines = max(3, nlines)
    h = lines * lay_h + 2 * PAD + 16
    top = 190 + max(0, (730 - h) // 2)
    return (PANEL[0], top, PANEL[2], top + h)


def base_canvas(nlines=4):
    img = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    for y in range(0, H, 2):
        if y < 170:
            a = int(90 * (1 - y / 170.0)) + 30
        elif y > 930:
            a = int(85 * ((y - 930) / 150.0)) + 30
        else:
            a = 30
        d.rectangle([0, y, W, y + 2], fill=(4, 8, 14, min(190, a)))
    box = panel_box(nlines)
    d.rounded_rectangle(box, radius=30, fill=(7, 11, 18, 158), outline=(236, 203, 126, 135), width=3)
    d.rounded_rectangle((box[0] + 9, box[1] + 9, box[2] - 9, box[3] - 9),
                        radius=24, outline=(236, 203, 126, 58), width=2)
    return img, d, box


def render_page(name, page, out_path):
    nlines = len(page.get('lines') or []) if page['kind'] == 'verses' else 3
    img, d, box = base_canvas(nlines)
    f_title = ImageFont.truetype(FONT_TITLE, 66)
    f_small = ImageFont.truetype(FONT_UI, 30)
    d.text((W // 2, 30), 'القرآن الكريم', font=f_small, fill=(236, 203, 126, 215),
           anchor='mm', direction='rtl', language='ar')
    title = 'سورة ' + name
    tw = f_title.getlength(title, direction='rtl', language='ar')
    tbox = [W // 2 - tw / 2 - 56, 58, W // 2 + tw / 2 + 56, 152]
    d.rounded_rectangle(tbox, radius=22, fill=(7, 11, 18, 170), outline=(236, 203, 126, 150), width=2)
    d.text((W // 2, 106), title, font=f_title, fill=GOLD + (255,), anchor='mm',
           direction='rtl', language='ar')
    f_foot = ImageFont.truetype(FONT_UI, 34)
    foot_r = 'بصوت الشيخ ياسر الدوسري'
    foot_l = '@sowar_kamla'
    for dx in (-1, 1):
        d.text((W - 70 + dx, 966), foot_r, font=f_foot, fill=(0, 0, 0, 170), anchor='ra',
               direction='rtl', language='ar')
        d.text((70 + dx, 970), foot_l, font=f_foot, fill=(0, 0, 0, 170), anchor='la')
    d.text((W - 70, 966), foot_r, font=f_foot, fill=(238, 208, 138, 240), anchor='ra',
           direction='rtl', language='ar')
    d.text((70, 970), foot_l, font=f_foot, fill=(238, 208, 138, 210), anchor='la')
    if page['kind'] == 'basmala':
        f_b = ImageFont.truetype(FONT, 78)
        d.text((W // 2, (box[1] + box[3]) // 2), 'بِسْمِ ٱللَّهِ ٱلرَّحْمَـٰنِ ٱلرَّحِيمِ',
               font=f_b, fill=TEXT_COL + (245,), anchor='mm', direction='rtl', language='ar')
    else:
        lay = Layout()
        block_h = len(page['lines']) * lay.line_h
        avail = box[3] - box[1] - 2 * PAD
        y = box[1] + PAD + max(0, (avail - block_h) // 2)
        cx = (PANEL[0] + PANEL[2]) // 2
        for ln in page['lines']:
            d.text((cx, y), ' '.join(ln), font=lay.font, fill=TEXT_COL + (248,),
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
