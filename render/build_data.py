# -*- coding: utf-8 -*-
"""Build a reciter data bundle in the same shape as data.json.gz.

The Uthmani text and word lists are reciter independent and are copied from the
verified Dosari bundle; only the audio URL and the verse timings are replaced,
so a second reciter cannot introduce a text difference.

usage: python render/build_data.py <reciter_id> <out_path>
"""
import gzip
import json
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = 'https://api.qurancdn.com/api/qdc/audio/reciters/%d/audio_files?chapter=%d&segments=true'
SRC = os.path.join(HERE, 'data.json.gz')


def get(url, tries=4):
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'quran-live'})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read().decode('utf-8'))
        except Exception as e:
            if k == tries - 1:
                raise
            print('retry', k + 1, url, repr(e)[:120], flush=True)
            time.sleep(2 + 3 * k)


def main():
    reciter = int(sys.argv[1])
    out = sys.argv[2]
    src = json.load(gzip.open(SRC))
    chapters = {}
    problems = []
    for c in range(1, 115):
        old = src['chapters'][str(c)]
        d = get(BASE % (reciter, c))
        af = (d.get('audio_files') or [{}])[0]
        vt = af.get('verse_timings') or []
        verses = old['verses']
        if len(vt) != len(verses):
            problems.append((c, len(vt), len(verses)))
            print('MISMATCH surah', c, 'timings', len(vt), 'verses', len(verses), flush=True)
            continue
        new_verses = []
        for v, t in zip(verses, vt):
            new_verses.append({
                'key': v['key'],
                'from': int(t['timestamp_from']),
                'to': int(t['timestamp_to']),
                'segments': t.get('segments') or [],
                'words': v['words'],
                'text': v['text'],
            })
        dur = int(af.get('duration') or 0)  # already milliseconds
        last = max(v['to'] for v in new_verses)
        chapters[str(c)] = {
            'audio_url': af.get('audio_url'),
            'duration': max(dur, last),
            'verses': new_verses,
        }
        if c % 10 == 0:
            print('done', c, flush=True)
    if problems:
        print('FAILED surahs', problems, flush=True)
        raise SystemExit('timings do not line up with verses')
    bundle = {'names': src['names'], 'chapters': chapters}
    with gzip.open(out, 'wt', encoding='utf-8') as f:
        json.dump(bundle, f, ensure_ascii=False)
    total = sum(v['duration'] for v in chapters.values()) / 3.6e6
    print('wrote', out, 'chapters', len(chapters), 'hours', round(total, 2), flush=True)


if __name__ == '__main__':
    main()
