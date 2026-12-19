# -*- coding: utf-8 -*-
"""Split the 114 surahs into balanced groups for parallel rendering."""
import gzip, json, os, sys

HERE = os.path.dirname(os.path.abspath(__file__))
data = json.load(gzip.open(os.path.join(HERE, 'data.json.gz'), 'rt', encoding='utf-8'))

groups = int(sys.argv[1]) if len(sys.argv) > 1 else 8
only = sys.argv[2].strip() if len(sys.argv) > 2 else ''

if only:
    nums = [int(x) for x in only.replace(' ', ',').split(',') if x.strip()]
else:
    nums = list(range(1, 115))

weight = {c: data['chapters'][str(c)]['duration'] for c in nums}
bins = [{'load': 0, 'items': []} for _ in range(groups)]
for c in sorted(nums, key=lambda x: -weight[x]):
    b = min(bins, key=lambda b: b['load'])
    b['load'] += weight[c]
    b['items'].append(c)

matrix = [sorted(b['items']) for b in bins if b['items']]
out = json.dumps(matrix)
print('groups', [(len(m), round(sum(weight[c] for c in m) / 3.6e6, 1)) for m in matrix])
if 'GITHUB_OUTPUT' in os.environ:
    with open(os.environ['GITHUB_OUTPUT'], 'a') as f:
        f.write('matrix=%s\n' % out)
else:
    print(out)
