# -*- coding: utf-8 -*-
"""Build the moving background reel: many free nature clips (Mixkit free licence),
cropped to 1080x1920, slowed to fill a 16 s slot, softly blurred and dimmed so the
Quran text always reads on top. Two passes (the second mirrored / differently
cropped) so no shot comes round again for ~50 minutes."""
import json, math, os, subprocess, sys, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = '/tmp/reel'
SLOT = 16          # seconds per clip
XFADE = 1.0
GROUP = 8
CRF = 21
WORKERS = int(os.environ.get('WORKERS', '4'))
os.makedirs(TMP, exist_ok=True)

clips = json.load(open(os.path.join(HERE, 'clips.json')))


def fetch(i):
    out = f'{TMP}/src_{i}.mp4'
    if os.path.exists(out) and os.path.getsize(out) > 100000:
        return out
    for res in ('1080', '720'):
        url = f'https://assets.mixkit.co/videos/{i}/{i}-{res}.mp4'
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=180) as r, open(out, 'wb') as f:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
            if os.path.getsize(out) > 100000:
                print('got', i, res, os.path.getsize(out), flush=True)
                return out
        except Exception as e:
            print('fail', i, res, repr(e)[:100], flush=True)
    return None


def probe(path):
    p = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                        '-of', 'default=noprint_wrappers=1:nokey=1', path],
                       capture_output=True, text=True)
    try:
        return float(p.stdout.strip())
    except Exception:
        return 0.0


def normalize(src, out, mirror=False, crop_side='center'):
    dur = probe(src)
    if dur <= 0.5:
        return None
    factor = max(1.0, math.ceil(SLOT / dur))
    x = crop_side
    vf = (f"scale=1920:1080:force_original_aspect_ratio=increase:flags=lanczos,"
          f"crop=1920:1080,{'hflip,' if mirror else ''}setpts=PTS*{factor},fps=10,"
          f"eq=brightness=-0.03:contrast=1.03:saturation=1.02,boxblur=2:1,format=yuv420p")
    cmd = ['ffmpeg', '-hide_banner', '-loglevel', 'error', '-i', src, '-vf', vf,
           '-t', str(SLOT), '-an', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', str(CRF),
           '-g', '50', out, '-y']
    if subprocess.run(cmd).returncode != 0 or not os.path.exists(out):
        return None
    return out


def xfade_group(paths, out):
    if len(paths) == 1:
        subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-i', paths[0],
                        '-c', 'copy', out, '-y'], check=True)
        return out
    inputs = []
    for p in paths:
        inputs += ['-i', p]
    fc = []
    prev = '[0:v]'
    offset = SLOT - XFADE
    for k in range(1, len(paths)):
        label = f'[x{k}]'
        fc.append(f'{prev}[{k}:v]xfade=transition=fade:duration={XFADE}:offset={offset:.3f}{label}')
        prev = label
        offset += SLOT - XFADE
    cmd = ['ffmpeg', '-hide_banner', '-loglevel', 'error'] + inputs + \
          ['-filter_complex', ';'.join(fc), '-map', prev, '-an', '-c:v', 'libx264',
           '-preset', 'veryfast', '-crf', str(CRF), '-g', '50', '-r', '10', out, '-y']
    subprocess.run(cmd, check=True)
    return out


def main():
    passes = [(False, 'center', clips), (True, 'left', list(reversed(clips)))]
    group_files = []
    from concurrent.futures import ThreadPoolExecutor
    for pno, (mirror, side, order) in enumerate(passes):
        def one(i):
            src = fetch(i)
            if not src:
                return None
            out = normalize(src, f'{TMP}/norm_{pno}_{i}.mp4', mirror=mirror, crop_side=side)
            try:
                os.remove(src)
            except OSError:
                pass
            return out
        with ThreadPoolExecutor(max_workers=WORKERS) as ex:
            results = list(ex.map(one, order))
        norm = [r for r in results if r]
        print('pass', pno, 'clips', len(norm), flush=True)
        for g in range(0, len(norm), GROUP):
            part = norm[g:g + GROUP]
            gf = f'{TMP}/group_{pno}_{g // GROUP}.mp4'
            xfade_group(part, gf)
            group_files.append(gf)
            for p in part:
                os.remove(p)
            print('group', gf, probe(gf), flush=True)
    with open(f'{TMP}/list.txt', 'w') as f:
        for g in group_files:
            f.write("file '%s'\n" % g)
    subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-f', 'concat', '-safe', '0',
                    '-i', f'{TMP}/list.txt', '-c', 'copy', '/tmp/reel.mp4', '-y'], check=True)
    dur = probe('/tmp/reel.mp4')
    json.dump({'duration': dur, 'clips': len(clips), 'passes': len(passes)},
              open('/tmp/reel_info.json', 'w'))
    print('reel seconds', dur, 'size MB', os.path.getsize('/tmp/reel.mp4') / 1e6, flush=True)


if __name__ == '__main__':
    main()
