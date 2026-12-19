# -*- coding: utf-8 -*-
"""Render one surah into a ready-to-push segment: moving background + Quran text
timed to Dosari's recitation + the recitation audio itself.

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


def build(c, reel_dur):
    ch = R.chapter(c)
    audio = download(ch['audio_url'], f'{WORK}/audio_{c:03d}.mp3')
    dur = probe_duration(audio)
    dur_ms = int(dur * 1000)
    pdir = f'{WORK}/pages_{c:03d}'
    _, name, pages = R.render_surah(c, pdir, audio_duration_ms=dur_ms)
    lines = []
    for k, p in enumerate(pages):
        lines.append("file '%s/%05d.png'" % (pdir, k))
        lines.append('duration %.3f' % ((p['end'] - p['start']) / 1000.0))
    lines.append("file '%s/%05d.png'" % (pdir, len(pages) - 1))
    open(f'{pdir}/concat.txt', 'w').write('\n'.join(lines) + '\n')
    offset = int((c * 149) % max(1, reel_dur - 120))
    out = f'{WORK}/surah-{c:03d}.mp4'
    cmd = ['ffmpeg', '-hide_banner', '-loglevel', 'warning', '-nostdin',
           '-ss', str(offset), '-stream_loop', '-1', '-i', REEL,
           '-f', 'concat', '-safe', '0', '-i', f'{pdir}/concat.txt',
           '-i', audio,
           '-filter_complex', '[1:v]fps=10,format=rgba[pg];[0:v][pg]overlay=0:0:format=auto,format=yuv420p[v]',
           '-map', '[v]', '-map', '2:a', '-t', '%.3f' % dur, '-r', '10',
           '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '31', '-g', '50',
           '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '96k', '-ac', '2',
           '-movflags', '+faststart', out, '-y']
    subprocess.run(cmd, check=True)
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
    print('reel', reel_dur, flush=True)
    meta = []
    for c in nums:
        try:
            meta.append(build(c, reel_dur))
        except Exception as e:
            print('FAILED', c, repr(e)[:300], flush=True)
    json.dump(meta, open('/tmp/segments_meta.json', 'w'))


if __name__ == '__main__':
    main()
