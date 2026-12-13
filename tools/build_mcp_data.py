#!/usr/bin/env python3
"""
بناء data.json.gz لخادم MCP (أرشيف مسيلمة) من بيانات الموقع نفسها في data/.

الاستعمال (بعد tools/build_data.py):
  python3 tools/build_mcp_data.py

خادم MCP يقرأ هذا الملف من فرع main بالاسم نفسه (data.json.gz)، فلا يحتاج أي تعديل.
الصيغة: [{"id", "title", "date" (DD-MM-YYYY), "url", "segments": [{"ts", "sec", "txt"}]}]
والترقيم زمني: الأقدم = 1، كما في الموقع.
"""
import gzip, json, os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'data')

def ts(s): return '%02d:%02d:%02d' % (s // 3600, s % 3600 // 60, s % 60)

def main(arc='m'):
    cat = json.load(open(os.path.join(DATA, 'catalog.json'), encoding='utf-8'))['archives'][arc]
    segs = {}
    for sh in cat['shards']:
        for ep in json.load(gzip.open(os.path.join(DATA, sh['f']), 'rt', encoding='utf-8'))['eps']:
            segs[ep['n']] = ep['s']
    out = []
    for n, title, date, vid, _, _ in cat['eps']:
        out.append({'id': n, 'title': title, 'date': date,
                    'url': 'https://www.youtube.com/watch?v=' + vid,
                    'segments': [{'ts': ts(s), 'sec': s, 'txt': t} for s, t in segs[n]]})
    blob = json.dumps(out, ensure_ascii=False, separators=(',', ':')).encode()
    gz = gzip.compress(blob, 9, mtime=0)
    assert len(gz) < 24e6, 'data.json.gz أكبر من حد Cloudflare (25 ميغابايت)'
    open(os.path.join(ROOT, 'data.json.gz'), 'wb').write(gz)
    print('data.json.gz: %d حلقة، %d مقطع، %.1f ميغابايت' % (len(out), sum(len(e['segments']) for e in out), len(gz) / 1e6))

if __name__ == '__main__':
    main()
