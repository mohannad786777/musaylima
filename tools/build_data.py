#!/usr/bin/env python3
"""
بناء قاعدة بيانات الأرشيف من ملفات TXT المنظفة.

الاستعمال:
  # إعادة بناء كاملة من الصفر (تحذف البيانات السابقة):
  python3 tools/build_data.py --fresh --m "أرشيف مسيلمة" --a "أرشيف عصيد" --k "أرشيف كلاب"

  # إضافة حلقات جديدة إلى البيانات الموجودة (يعاد الترقيم والترتيب تلقائيًا):
  python3 tools/build_data.py --m "مجلد_الحلقات_الجديدة"

كل ملف TXT يبدأ بـ:
  العنوان: ...
  التاريخ: DD-MM-YYYY
  الرابط: https://www.youtube.com/watch?v=...
  ========================================
  [00:00:00]
  نص ...

المخرجات في data/:
  catalog.json        : فهرس خفيف (العناوين والتواريخ والأعداد والصفحات) يُحمَّل فورًا
  <arc>-NN.<hash>.json.gz : أجزاء مضغوطة (250 حلقة لكل جزء) بأسماء تتغير مع المحتوى
"""
import argparse, glob, gzip, hashlib, json, os, re, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'data')
ARCHIVES = {
    'm': {'label': 'مسيلمة', 'name': 'مسيلمة العشاب'},
    'a': {'label': 'عصيد', 'name': 'أحمد عصيد'},
    'k': {'label': 'كُلاب', 'name': 'عبد الخالق كُلاب'},
}
SHARD_SIZE = 250        # حلقة لكل جزء مضغوط (~1-3 ميغابايت)
WORDS_PER_PAGE = 300    # تعريف "الصفحة": 300 كلمة (صفحة كتاب عادية)
MAX_FILE_MB = 40        # حد أمان أقل بكثير من حد GitHub (50 تحذير / 100 منع)

TS = re.compile(r'^\[(\d{1,2}):(\d{2}):(\d{2})\]\s*(.*)$')

# ---------- تنظيف العنوان: حذف «الدكتور محمد فائد» والفواصل المصاحبة ----------
SEP = r'(?:=|ll|II|\|\||\||//|/|\\|-|–|—|:|ـ|اا|،|\.|`)'
NAME = r'\d?(?:ال)?(?:دكتور+|دكتو|كتور|د\.?)\s*(?:المهندس\s*)?(?:س?محمد|ممد)?\s*(?:فائد|الفايد|فايد)(?:\s*محمد)?'
LEAD = re.compile(r'^\s*' + NAME + r'\s*(?:' + SEP + r'\s*)+')
TRAIL = re.compile(r'\s*(?:' + SEP + r'\s*)+' + NAME + r'\s*$')
BARE = re.compile(r'^\s*' + NAME + r'\s+')
MID = re.compile(r'\s*(?:' + SEP + r')+\s*' + NAME + r'\s*(?:' + SEP + r')+\s*')

def clean_title(t):
    t = re.sub(r'\s+', ' ', t).strip()
    orig = t
    t = LEAD.sub('', t); t = TRAIL.sub('', t); t = MID.sub(' - ', t)
    # Name am Anfang ohne Trennzeichen: entfernen, außer der Titel ist ein Satz über ihn
    # (nächstes Wort ein Verb mit ي… oder eine Verneinung, z. B. «الدكتور فائد يوضح…»)
    m = BARE.match(t)
    if m:
        rest = t[m.end():]
        first = rest.split(' ', 1)[0] if rest else ''
        if rest and not first.startswith('ي') and first not in ('لا', 'ليس', 'لم', 'لن', 'لكم'):
            t = rest
    t = re.sub(r'\s+', ' ', t).strip(' -|/:`')
    return t or orig

def video_id(url):
    m = re.search(r'(?:v=|youtu\.be/|embed/|shorts/)([\w-]{6,})', url or '')
    return m.group(1) if m else (url or '')

def parse_txt(path, arc='m'):
    raw = open(path, encoding='utf-8-sig').read().replace('\r\n', '\n')
    head, _, body = raw.partition('\n' + '=' * 40)
    meta = {}
    for line in head.split('\n'):
        if ':' in line:
            k, v = line.split(':', 1); meta[k.strip()] = v.strip()
    date = meta.get('التاريخ', '')
    if not re.match(r'^\d{2}-\d{2}-\d{4}$', date):
        raise ValueError('تاريخ غير صالح: %s' % path)
    segs, cur = [], None
    for line in body.lstrip('=\n').split('\n'):
        m = TS.match(line.strip())
        if m:
            h, mi, s = map(int, m.groups()[:3]); cur = [h * 3600 + mi * 60 + s, []]; segs.append(cur)
            if m.group(4).strip(): cur[1].append(m.group(4).strip())
        elif line.strip():
            if cur is None: cur = [0, []]; segs.append(cur)
            cur[1].append(line.strip())
    segs = [[s, ' '.join(t)] for s, t in segs if t]
    t = meta.get('العنوان', os.path.basename(path))
    # «الدكتور محمد فائد» wird nur im Archiv مسيلمة entfernt (bei عصيد/كُلاب ist er Thema des Titels)
    return {'t': clean_title(t) if arc == 'm' else re.sub(r'\s+', ' ', t).strip(), 'd': date,
            'v': video_id(meta.get('الرابط', '')), 's': segs}

def date_key(d):
    return d[6:10] + d[3:5] + d[0:2]

def load_existing(arc):
    eps = []
    for f in sorted(glob.glob(os.path.join(OUT, arc + '-*.json.gz'))):
        eps.extend(json.load(gzip.open(f, 'rt', encoding='utf-8'))['eps'])
    return eps

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--fresh', action='store_true', help='احذف البيانات القديمة وابدأ من الصفر')
    for a in ARCHIVES: ap.add_argument('--' + a, action='append', default=[], help='مجلد ملفات TXT')
    args = ap.parse_args()

    catalog = {'archives': {}, 'wordsPerPage': WORDS_PER_PAGE}
    old_cat = {}
    if not args.fresh and os.path.exists(os.path.join(OUT, 'catalog.json')):
        old_cat = json.load(open(os.path.join(OUT, 'catalog.json'), encoding='utf-8'))['archives']
    os.makedirs(OUT, exist_ok=True)
    written = set()

    for arc, info in ARCHIVES.items():
        by_vid = {}
        if not args.fresh:
            # البيانات الحالية: الفهرس + الأجزاء
            meta = {e[0]: e for e in old_cat.get(arc, {}).get('eps', [])}
            for ep in load_existing(arc):
                c = meta.get(ep['n'])
                if c: by_vid[c[3]] = {'t': clean_title(c[1]) if arc == 'm' else c[1], 'd': c[2], 'v': c[3], 's': ep['s'], 'old': ep['n']}
        for folder in getattr(args, arc):
            files = sorted(glob.glob(os.path.join(folder, '*.txt')))
            for f in files:
                ep = parse_txt(f, arc)
                if ep['v'] in by_vid and 'old' in by_vid[ep['v']]:
                    ep['old'] = by_vid[ep['v']]['old']
                by_vid[ep['v']] = ep
            print('%s: %d ملفًا من %s' % (arc, len(files), folder))
        # الترتيب الزمني: الأقدم = 1. في اليوم نفسه تحافظ الحلقات الموجودة على ترتيبها (فلا تتغير أرقامها)،
        # وتأتي الحلقات الجديدة بعدها مرتبة حسب العنوان.
        eps = sorted(by_vid.values(), key=lambda e: (date_key(e['d']), 0 if 'old' in e else 1,
                                                     e.get('old', 0), e['t'], e['v']))
        cat_eps, shards = [], []
        pages_total = words_total = segs_total = 0
        for i, ep in enumerate(eps, 1):
            words = sum(len(t.split()) for _, t in ep['s'])
            pages = max(1, -(-words // WORDS_PER_PAGE))
            pages_total += pages; words_total += words; segs_total += len(ep['s'])
            cat_eps.append([i, ep['t'], ep['d'], ep['v'], len(ep['s']), pages])
        for si in range(0, len(eps), SHARD_SIZE):
            part = [{'n': si + j + 1, 's': e['s']} for j, e in enumerate(eps[si:si + SHARD_SIZE])]
            blob = json.dumps({'arc': arc, 'eps': part}, ensure_ascii=False, separators=(',', ':')).encode()
            gz = gzip.compress(blob, 9, mtime=0)
            name = '%s-%02d.%s.json.gz' % (arc, si // SHARD_SIZE + 1, hashlib.sha1(gz).hexdigest()[:8])
            assert len(gz) < MAX_FILE_MB * 1e6, name
            open(os.path.join(OUT, name), 'wb').write(gz); written.add(name)
            shards.append({'f': name, 'from': si + 1, 'to': si + len(part), 'bytes': len(gz)})
        catalog['archives'][arc] = {
            'label': info['label'], 'name': info['name'], 'count': len(eps), 'pages': pages_total,
            'words': words_total, 'segments': segs_total,
            'first': eps[0]['d'] if eps else '', 'last': eps[-1]['d'] if eps else '',
            'shards': shards, 'eps': cat_eps}
        print('%s: %d حلقة، %d صفحة، %d جزءًا' % (arc, len(eps), pages_total, len(shards)))

    # حذف الأجزاء القديمة التي لم تعد مستخدمة
    for f in glob.glob(os.path.join(OUT, '*.json.gz')):
        if os.path.basename(f) not in written: os.remove(f)
    blob = json.dumps(catalog, ensure_ascii=False, separators=(',', ':'))
    ver = hashlib.sha1(blob.encode()).hexdigest()[:10]
    catalog['version'] = ver
    open(os.path.join(OUT, 'catalog.json'), 'w', encoding='utf-8').write(json.dumps(catalog, ensure_ascii=False, separators=(',', ':')))
    json.dump({'version': ver, **{a: {'count': v['count'], 'pages': v['pages']} for a, v in catalog['archives'].items()}},
              open(os.path.join(ROOT, 'version.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    print('version', ver)

if __name__ == '__main__':
    main()
