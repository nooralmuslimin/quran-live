# -*- coding: utf-8 -*-
"""Render one surah into a ready-to-push segment: moving background + Quran text
timed to the recitation + the recitation audio itself.

The render is split into chunks of at most CHUNK_SECONDS so a long surah never
relies on one very long overlay run, and every finished segment is checked
against the background reel to prove the text layer is really there.

usage: python make_segment.py 1 2 3 ...
env: REEL_URL (background reel), GH_TOKEN/GITHUB_TOKEN (for gh release upload),
     TAG (release tag, default 'segments'), CHUNK_SECONDS (default 600)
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
CHUNK = float(os.environ.get('CHUNK_SECONDS') or 600)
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


def grab_frame(path, t, out):
    subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin',
                    '-ss', '%.3f' % t, '-i', path, '-frames:v', '1',
                    '-vf', 'scale=160:90', '-y', out], check=True)
    return out


def check_overlay(seg, reel_dur, reel_offset, dur):
    """The finished segment must differ from the bare reel everywhere we sample:
    the text scrim and panel are drawn over the whole frame, so a frame that
    matches the reel means the overlay layer is gone. Returns a list of failures."""
    from PIL import Image, ImageChops, ImageStat
    bad = []
    for frac in (0.15, 0.55, 0.90):
        t = min(dur * frac, max(1.0, dur - 2.0))
        rt = (reel_offset + t) % max(1.0, reel_dur - 1.0)
        a = grab_frame(seg, t, f'{WORK}/chk_seg.png')
        b = grab_frame(REEL, rt, f'{WORK}/chk_reel.png')
        ia = Image.open(a).convert('L')
        ib = Image.open(b).convert('L')
        m = ImageStat.Stat(ImageChops.difference(ia, ib)).mean[0]
        print('overlay check t=%.0fs diff=%.1f' % (t, m), flush=True)
        if m < 8.0:
            bad.append((int(t), round(m, 1)))
    return bad


def render_chunks(c, pdir, pages, audio, dur, offset, reel_dur):
    """Render the surah in CHUNK-second pieces, then join them losslessly."""
    durs = [max(0.001, (p['end'] - p['start']) / 1000.0) for p in pages]
    groups = []
    cur, acc = [], 0.0
    for k, d in enumerate(durs):
        cur.append(k)
        acc += d
        if acc >= CHUNK:
            groups.append((cur, acc))
            cur, acc = [], 0.0
    if cur:
        groups.append((cur, acc))
    print('chunks %d (%s)' % (len(groups), ','.join('%.0f' % g[1] for g in groups)), flush=True)

    files = []
    t0 = 0.0
    for i, (idx, clen) in enumerate(groups):
        clist = f'{pdir}/concat_{i:03d}.txt'
        lines = []
        for k in idx:
            lines.append("file '%s/%05d.png'" % (pdir, k))
            lines.append('duration %.3f' % durs[k])
        lines.append("file '%s/%05d.png'" % (pdir, idx[-1]))
        open(clist, 'w').write('\n'.join(lines) + '\n')
        seek = (offset + t0) % max(1.0, reel_dur - 1.0)
        out = f'{WORK}/surah-{c:03d}_p{i:03d}.mp4'
        cmd = ['ffmpeg', '-hide_banner', '-loglevel', 'warning', '-nostdin',
               '-ss', '%.3f' % seek, '-stream_loop', '-1', '-i', REEL,
               '-f', 'concat', '-safe', '0', '-i', clist,
               '-ss', '%.3f' % t0, '-i', audio,
               '-filter_complex', '[1:v]fps=10,format=rgba[pg];[0:v][pg]overlay=0:0:format=auto,format=yuv420p[v]',
               '-map', '[v]', '-map', '2:a', '-t', '%.3f' % clen, '-r', '10',
               '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '31', '-g', '50',
               '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '96k', '-ac', '2',
               out, '-y']
        subprocess.run(cmd, check=True)
        files.append(out)
        t0 += clen
    out = f'{WORK}/surah-{c:03d}.mp4'
    if len(files) == 1:
        os.replace(files[0], out)
        return out
    clist = f'{WORK}/surah-{c:03d}_chunks.txt'
    open(clist, 'w').write('\n'.join("file '%s'" % f for f in files) + '\n')
    subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'warning', '-nostdin',
                    '-f', 'concat', '-safe', '0', '-i', clist, '-c', 'copy',
                    '-movflags', '+faststart', out, '-y'], check=True)
    for f in files:
        try:
            os.remove(f)
        except OSError:
            pass
    return out


def build(c, reel_dur):
    ch = R.chapter(c)
    audio = download(ch['audio_url'], f'{WORK}/audio_{c:03d}.mp3')
    dur = probe_duration(audio)
    dur_ms = int(dur * 1000)
    pdir = f'{WORK}/pages_{c:03d}'
    _, name, pages = R.render_surah(c, pdir, audio_duration_ms=dur_ms)
    offset = int((c * 149) % max(1, reel_dur - 120))
    out = render_chunks(c, pdir, pages, audio, dur, offset, reel_dur)
    bad = check_overlay(out, reel_dur, offset, dur)
    if bad:
        raise RuntimeError('text overlay missing at %s' % bad)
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
    print('reel', reel_dur, 'chunk', CHUNK, flush=True)
    meta = []
    for c in nums:
        try:
            meta.append(build(c, reel_dur))
        except Exception as e:
            print('FAILED', c, repr(e)[:300], flush=True)
    json.dump(meta, open('/tmp/segments_meta.json', 'w'))


if __name__ == '__main__':
    main()
