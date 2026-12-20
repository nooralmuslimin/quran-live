# -*- coding: utf-8 -*-
"""Render one surah into a ready-to-push segment: moving background + Quran text
timed to the recitation + the recitation audio itself.

Each page is rendered as its own short video with a still overlay (-loop 1), so
the text layer can never run out mid-surah, the pages are joined with -c copy,
and the recitation audio is muxed once at the end. Every page segment is checked
against the bare reel before it is accepted.

usage: python make_segment.py 1 2 3 ...
env: REEL_URL (background reel), GH_TOKEN/GITHUB_TOKEN (for gh release upload),
     TAG (release tag, default 'segments')
"""
import json, os, subprocess, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import render_lib as R

# a build config in the repo root lets one dispatch build a different reciter
# without touching the workflow file (the token has no workflow scope)
CFG = {}
try:
    CFG = json.load(open(os.path.join(HERE, '..', 'build_config.json'), encoding='utf-8'))
except Exception:
    CFG = {}
if not os.environ.get('DATA_FILE') and CFG.get('data_file'):
    os.environ['DATA_FILE'] = CFG['data_file']
TAG = os.environ.get('TAG') or CFG.get('tag') or 'segments'
FPS = 10
REEL = '/tmp/reel.mp4'
WORK = '/tmp/work'
os.makedirs(WORK, exist_ok=True)


def probe_duration(path):
    p = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                        '-of', 'default=noprint_wrappers=1:nokey=1', path],
                       capture_output=True, text=True)
    return float(p.stdout.strip())


def download(url, out):
    if os.path.exists(out) and os.path.getsize(out) > 50000:
        return out
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urllib.request.urlopen(req, timeout=300) as r, open(out, 'wb') as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
    return out


def ensure_reel():
    if os.path.exists(REEL) and os.path.getsize(REEL) > 1000000:
        return probe_duration(REEL)
    url = os.environ.get('REEL_URL')
    if not url:
        raise SystemExit('no reel')
    print('downloading reel', flush=True)
    download(url, REEL)
    return probe_duration(REEL)


def grab(path, t, out):
    subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin',
                    '-ss', '%.3f' % t, '-i', path, '-frames:v', '1',
                    '-vf', 'scale=160:90', '-y', out], check=True)
    return out


def diff_vs_expected(seg, t_seg, t_reel, page_png):
    """Compare the rendered frame with what it should be: the reel frame at the
    same moment with this page drawn over it. A frame missing the page differs
    by the page's own contribution; a correct one differs only by compression
    noise."""
    from PIL import Image, ImageChops, ImageStat
    got = Image.open(grab(seg, t_seg, f'{WORK}/chk_a.png')).convert('RGB')
    reel = Image.open(grab(REEL, t_reel, f'{WORK}/chk_b.png')).convert('RGBA')
    page = Image.open(page_png).convert('RGBA').resize(got.size, Image.LANCZOS)
    expected = Image.alpha_composite(reel, page).convert('RGB')
    return ImageStat.Stat(ImageChops.difference(got, expected)).mean[0]


def build(c, reel_dur):
    ch = R.chapter(c)
    audio = download(ch['audio_url'], f'{WORK}/audio_{c:03d}.mp3')
    dur = probe_duration(audio)
    dur_ms = int(dur * 1000)
    pdir = f'{WORK}/pages_{c:03d}'
    _, name, pages = R.render_surah(c, pdir, audio_duration_ms=dur_ms)
    offset = int((c * 149) % max(1, reel_dur - 120))

    segs = []
    t0 = 0.0
    for k, p in enumerate(pages):
        d = max(0.05, (p['end'] - p['start']) / 1000.0)
        if k == len(pages) - 1:
            d = max(0.05, dur - t0)
        frames = max(1, int(round(d * FPS)))
        seek = (offset + t0) % max(1.0, reel_dur - 1.0)
        out = f'{WORK}/pg-{c:03d}-{k:04d}.mp4'
        cmd = ['ffmpeg', '-hide_banner', '-loglevel', 'warning', '-nostdin',
               '-ss', '%.3f' % seek, '-stream_loop', '-1', '-i', REEL,
               '-loop', '1', '-i', '%s/%05d.png' % (pdir, k),
               '-filter_complex',
               '[1:v]format=rgba,fps=%d[pg];[0:v][pg]overlay=0:0:format=auto,format=yuv420p[v]' % FPS,
               '-map', '[v]', '-frames:v', str(frames), '-r', str(FPS),
               '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '31', '-g', '50',
               '-pix_fmt', 'yuv420p', out, '-y']
        subprocess.run(cmd, check=True)
        # the page must actually be drawn over the reel
        mt = max(0.2, d / 2.0)
        diff = diff_vs_expected(out, mt, (offset + t0 + mt) % max(1.0, reel_dur - 1.0),
                                '%s/%05d.png' % (pdir, k))
        if diff > 12.0:
            raise RuntimeError('page %d does not match its rendered frame (diff %.1f)' % (k, diff))
        segs.append(out)
        t0 += d
        if k % 10 == 0:
            print('page %d/%d diff=%.1f' % (k, len(pages), diff), flush=True)

    vlist = f'{WORK}/vlist-{c:03d}.txt'
    open(vlist, 'w').write('\n'.join("file '%s'" % s for s in segs) + '\n')
    vonly = f'{WORK}/video-{c:03d}.mp4'
    subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'warning', '-nostdin',
                    '-f', 'concat', '-safe', '0', '-i', vlist, '-c', 'copy',
                    '-movflags', '+faststart', vonly, '-y'], check=True)
    out = f'{WORK}/surah-{c:03d}.mp4'
    subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'warning', '-nostdin',
                    '-i', vonly, '-i', audio, '-map', '0:v:0', '-map', '1:a:0',
                    '-c:v', 'copy', '-c:a', 'aac', '-b:a', '96k', '-ac', '2',
                    '-shortest', '-movflags', '+faststart', out, '-y'], check=True)
    for s in segs:
        try:
            os.remove(s)
        except OSError:
            pass
    size = os.path.getsize(out)
    print('surah %d %s pages=%d dur=%.1fs size=%.1fMB kbps=%.0f'
          % (c, name, len(pages), dur, size / 1e6, size * 8 / dur / 1000), flush=True)
    subprocess.run(['gh', 'release', 'view', TAG], check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(['gh', 'release', 'create', TAG, '--title', 'Live segments ' + TAG,
                    '--notes', 'pre-rendered Quran segments'], check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(['gh', 'release', 'upload', TAG, out, '--clobber'], check=True)
    return {'surah': c, 'name': name, 'duration_ms': dur_ms, 'pages': len(pages),
            'bytes': size}


def main():
    nums = [int(a) for a in sys.argv[1:]]
    reel_dur = ensure_reel()
    print('reel', reel_dur, 'fps', FPS, flush=True)
    meta = []
    for c in nums:
        try:
            meta.append(build(c, reel_dur))
        except Exception as e:
            print('FAILED', c, repr(e)[:300], flush=True)
    json.dump(meta, open('/tmp/segments_meta.json', 'w'))


if __name__ == '__main__':
    main()
