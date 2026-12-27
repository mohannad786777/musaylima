#!/usr/bin/env python3
"""
بناء ثلاث قواعد بيانات SQLite مستقلة ومفهرسة (مسيلمة، عصيد، كُلاب) من بيانات الموقع، مع ملفات مساعدة.

الاستعمال:
  python3 tools/build_archive_dbs.py [مجلد_البيانات] [مجلد_الإخراج] [m,a,k] [full,compact]
  full    = الفهارس جاهزة (أكبر حجمًا، أسرع من أول لحظة)
  compact = بلا فهارس (أصغر بكثير، تصلح للرفع)، وتُبنى الفهارس وحدها عند أول بحث
  (الافتراضي: data/ في المستودع، والإخراج في dist/archive-dbs/)

لكل أرشيف مجلد فيه:
  <اسم>.sqlite   القاعدة: الحلقات والمقاطع + فهرسان للبحث
  schema.sql     تعريف الجداول والفهارس
  manifest.json  الأعداد ونسخة البيانات وبصمة الملف (للتحقق)
  episodes.csv   فهرس الحلقات (يُفتح في Excel)
  search.py      أداة بحث جاهزة بلا مكتبات خارجية
  اقرأني.md      دليل الاستعمال بالعربية

الفهرسان:
  segments_words : فهرس الكلمات (FTS5 unicode61) — كلمة كاملة، أو بداية كلمة بـ *، أو عبارة، أو AND/OR/NOT، أو NEAR
  segments_chars : فهرس الحروف (FTS5 trigram) — أي تتابع حروف من 3 فأكثر في أي موضع، ولو داخل كلمة (يجد «زيت» في «بزيت»)
كلاهما على النص بعد التوحيد: حذف التشكيل والتطويل، أ إ آ ٱ ← ا، ؤ ئ ← ء، ة ← ه، ى ← ي، وتصغير الحروف اللاتينية.
"""
import csv, gzip, hashlib, json, os, re, sqlite3, sys, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SLUG = {'m': 'musaylima', 'a': 'asid', 'k': 'kullab'}
WHO = {'m': 'مسيلمة العشاب (الدكتور محمد فائد)', 'a': 'أحمد عصيد', 'k': 'عبد الخالق كُلاب'}

_DIAC = re.compile('[\u064B-\u065F\u0670\u0640\u200B-\u200F\uFEFF]')
_ALEF = re.compile('[أإآٱ]')
_WS = re.compile(r'\s+')

def norm(t):
    """نفس توحيد خادم MCP والموقع، فتتطابق النتائج."""
    t = _DIAC.sub('', t or '')
    t = _ALEF.sub('ا', t)
    t = t.replace('ؤ', 'ء').replace('ئ', 'ء').replace('ة', 'ه').replace('ى', 'ي')
    return _WS.sub(' ', t).strip().lower()

def ts(s):
    return '%02d:%02d:%02d' % (s // 3600, s % 3600 // 60, s % 60)

def iso(d):
    return d[6:10] + '-' + d[3:5] + '-' + d[0:2] if re.match(r'^\d\d-\d\d-\d{4}$', d or '') else d

SCHEMA = '''
-- كلمات متقاربة (طبقة المعنى) تُتعلَّم من نصوص الأرشيفات: الصيغ والإملاءات وما يقاربها في المعنى
CREATE TABLE similar_words (word TEXT NOT NULL, similar TEXT NOT NULL, score REAL NOT NULL,
                            PRIMARY KEY (word, similar)) WITHOUT ROWID;
-- معلومات القاعدة (اسم الأرشيف، نسخة البيانات، تاريخ البناء، قواعد التوحيد)
CREATE TABLE info (key TEXT PRIMARY KEY, value TEXT);

-- الحلقات: n رقم الحلقة داخل الأرشيف (1 = الأقدم)
CREATE TABLE episodes (
  n INTEGER PRIMARY KEY, title TEXT, title_norm TEXT,
  date TEXT,      -- كما في الموقع DD-MM-YYYY
  date_iso TEXT,  -- YYYY-MM-DD للترتيب والتصفية
  video_id TEXT, url TEXT, segments INTEGER, pages INTEGER
);

-- المقاطع: نص كل مقطع مع ثانيته ورابط يوتيوب يبدأ منه
CREATE TABLE segments (
  id INTEGER PRIMARY KEY, n INTEGER REFERENCES episodes(n),
  sec INTEGER, ts TEXT, text TEXT, url_at TEXT
);
CREATE INDEX seg_ep ON segments (n, sec);
CREATE INDEX ep_date ON episodes (date_iso);

-- فهرس الكلمات: rowid = segments.id
CREATE VIRTUAL TABLE segments_words USING fts5(norm, content='', tokenize='unicode61 remove_diacritics 2', prefix='2 3');
-- فهرس الحروف (أي تتابع من 3 حروف فأكثر): rowid = segments.id
CREATE VIRTUAL TABLE segments_chars USING fts5(norm, content='', tokenize='trigram');
-- فهرس العناوين: rowid = episodes.n
CREATE VIRTUAL TABLE titles_chars USING fts5(norm, content='', tokenize='trigram');

-- عرض جاهز: المقطع مع عنوان حلقته وتاريخها
CREATE VIEW v_segments AS
  SELECT s.id, s.n, e.title, e.date, e.date_iso, s.sec, s.ts, s.text, s.url_at
  FROM segments s JOIN episodes e ON e.n = s.n;
'''

def build(arc, cat, data_dir, out_dir, version, compact=False, meaning=None):
    a = cat['archives'][arc]
    slug = SLUG[arc]
    folder = os.path.join(out_dir, slug + ('-compact' if compact else ''))
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, slug + '.sqlite')
    if os.path.exists(path):
        os.remove(path)
    t0 = time.time()
    db = sqlite3.connect(path)
    db.executescript('PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; PRAGMA page_size=8192;')
    db.executescript(SCHEMA)

    meta = {e[0]: e for e in a['eps']}  # [n, title, date, videoId, segCount, pages]
    for n, title, date, vid, nseg, pages in a['eps']:
        url = 'https://www.youtube.com/watch?v=' + vid if vid else None
        db.execute('INSERT INTO episodes VALUES (?,?,?,?,?,?,?,?,?)',
                   (n, title, norm(title), date, iso(date), vid, url, nseg, pages))
        if not compact:
            db.execute('INSERT INTO titles_chars (rowid, norm) VALUES (?,?)', (n, norm(title)))

    seg_count = 0
    for sh in a['shards']:
        part = json.load(gzip.open(os.path.join(data_dir, sh['f']), 'rt', encoding='utf-8'))
        rows, fts = [], []
        for ep in part['eps']:
            vid = meta[ep['n']][3]
            for sec, text in ep['s']:
                seg_count += 1
                rows.append((seg_count, ep['n'], sec, ts(sec), text,
                             'https://www.youtube.com/watch?v=%s&t=%ds' % (vid, sec) if vid else None))
                fts.append((seg_count, norm(text)))
        db.executemany('INSERT INTO segments VALUES (?,?,?,?,?,?)', rows)
        if not compact:
            db.executemany('INSERT INTO segments_words (rowid, norm) VALUES (?,?)', fts)
            db.executemany('INSERT INTO segments_chars (rowid, norm) VALUES (?,?)', fts)

    eps_sorted = sorted(a['eps'], key=lambda e: (iso(e[2]), e[0]))
    info = {
        'archive_code': arc, 'archive_label': a['label'], 'archive_name': a['name'], 'speaker': WHO[arc],
        'data_version': version, 'built_at': time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime()),
        'episodes': str(a['count']), 'segments': str(seg_count), 'pages': str(a['pages']),
        'first_date': eps_sorted[0][2], 'last_date': eps_sorted[-1][2],
        'indexed': '0' if compact else '1',
        'meaning': str(len(meaning)) if meaning else '0',
        'normalization': 'حذف التشكيل والتطويل؛ أ إ آ ٱ ← ا؛ ؤ ئ ← ء؛ ة ← ه؛ ى ← ي؛ تصغير اللاتيني',
    }
    db.executemany('INSERT INTO info VALUES (?,?)', info.items())
    if meaning:
        db.executemany('INSERT OR IGNORE INTO similar_words VALUES (?,?,?)', meaning)
    for t in ('segments_words', 'segments_chars', 'titles_chars'):
        db.execute("INSERT INTO %s(%s) VALUES ('optimize')" % (t, t))
    db.commit()
    db.execute('VACUUM')
    db.close()

    # الملفات المساعدة
    open(os.path.join(folder, 'schema.sql'), 'w', encoding='utf-8').write(SCHEMA.strip() + '\n')
    with open(os.path.join(folder, 'episodes.csv'), 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['رقم الحلقة', 'العنوان', 'التاريخ', 'عدد المقاطع', 'الصفحات', 'الرابط'])
        for n, title, date, vid, nseg, pages in sorted(a['eps'], key=lambda e: e[0]):
            w.writerow([n, title, date, nseg, pages, 'https://www.youtube.com/watch?v=' + vid if vid else ''])
    sha = hashlib.sha256(open(path, 'rb').read()).hexdigest()
    manifest = {**info, 'edition': 'مضغوطة: الفهارس تُبنى وحدها عند أول بحث' if compact else 'كاملة: الفهارس جاهزة', 'episodes': a['count'], 'segments': seg_count, 'pages': a['pages'],
                'file': slug + '.sqlite', 'bytes': os.path.getsize(path), 'sha256': sha,
                'newest_episode': {'n': eps_sorted[-1][0], 'title': eps_sorted[-1][1], 'date': eps_sorted[-1][2]}}
    json.dump(manifest, open(os.path.join(folder, 'manifest.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    open(os.path.join(folder, 'search.py'), 'w', encoding='utf-8').write(SEARCH_PY.replace('__DB__', slug + '.sqlite'))
    open(os.path.join(folder, 'اقرأني.md'), 'w', encoding='utf-8').write(readme(arc, a, manifest, compact))
    print('%s%s: %d حلقة، %d مقطعًا، %.0f ميغابايت، %.0f ثانية' %
          (slug, ' (مضغوطة)' if compact else '', a['count'], seg_count, os.path.getsize(path) / 1e6, time.time() - t0))
    return manifest


SEARCH_PY = r'''#!/usr/bin/env python3
"""أداة بحث في __DB__ بلا مكتبات خارجية (تحتاج Python 3.8+).

  python3 search.py "زيت الزيتون"               عبارة متتالية (افتراضي) — تجدها ولو داخل كلمة
  python3 search.py "السكري الانسولين" --all      كل الكلمات في نفس المقطع
  python3 search.py "زيت" --word                  كلمة كاملة فقط (لا «بزيت»)
  python3 search.py "الكرك*" --word               كل كلمة تبدأ بـ «الكرك»
  python3 search.py "زيت" --from 2025-01-01 --to 2025-12-31 --limit 50
  python3 search.py --episode 1146 --at 503       قراءة السياق حول الثانية 503 من الحلقة 1146
  python3 search.py --count "الكركم"              عدد المقاطع والحلقات فقط
  python3 search.py "كيف أخفض السكر في الدم" --meaning            بحث بالمعنى، مرتب بالصلة
  python3 search.py "العقل والنص" --meaning --episodes            أكثر الحلقات صلة بالموضوع
  python3 search.py --similar "الكركم"            صيغ الكلمة والكلمات القريبة منها
"""
import argparse, os, re, signal, sqlite3, sys
if hasattr(signal, 'SIGPIPE'): signal.signal(signal.SIGPIPE, signal.SIG_DFL)

DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), '__DB__')
_DIAC = re.compile('[\u064B-\u065F\u0670\u0640\u200B-\u200F\uFEFF]')

def norm(t):
    t = _DIAC.sub('', t)
    t = re.sub('[أإآٱ]', 'ا', t)
    t = t.replace('ؤ', 'ء').replace('ئ', 'ء').replace('ة', 'ه').replace('ى', 'ي')
    return re.sub(r'\s+', ' ', t).strip().lower()

def q(s):
    return '"' + s.replace('"', '""') + '"'

def ensure_index(db):
    """النسخة المضغوطة بلا فهارس: تُبنى هنا مرة واحدة (ثوانٍ) ثم تبقى في الملف."""
    if db.execute("SELECT value FROM info WHERE key='indexed'").fetchone() not in (('0',),):
        return
    sys.stderr.write('بناء فهارس البحث لأول مرة (مرة واحدة فقط)...\n')
    rows = [(i, norm(t)) for i, t in db.execute('SELECT id, text FROM segments')]
    db.executemany('INSERT INTO segments_words (rowid, norm) VALUES (?,?)', rows)
    db.executemany('INSERT INTO segments_chars (rowid, norm) VALUES (?,?)', rows)
    db.executemany('INSERT INTO titles_chars (rowid, norm) VALUES (?,?)',
                   [(n, norm(t)) for n, t in db.execute('SELECT n, title FROM episodes')])
    for t in ('segments_words', 'segments_chars', 'titles_chars'):
        db.execute("INSERT INTO %s(%s) VALUES ('optimize')" % (t, t))
    db.execute("UPDATE info SET value='1' WHERE key='indexed'")
    db.commit()
    sys.stderr.write('تم.\n')

STOP = set('في من الى علي عن ان او ما لا هذا هذه ذلك التي الذي هو هي كيف لماذا ماذا متى هل مع كل بين عند او ثم قد كان يكون'.split())

def core(w):
    """جذع تقريبي: حذف أدوات البداية (و ف ب ل ك ال) ونهايات شائعة، لتمييز صيغ الكلمة نفسها."""
    w = re.sub(r'^(?:[وف]?(?:بال|لل|كال|ال|ب|ل|ك)?)', '', w) if len(w) >= 4 else w
    return re.sub(r'(?:ات|ون|ين|يه|ه|ي)$', '', w) if len(w) > 4 else w

def same_word(c, cs):
    if c == cs: return True
    a, b = (c, cs) if len(c) <= len(cs) else (cs, c)
    return len(a) >= 2 and b.startswith(a) and len(b) - len(a) <= (1 if len(a) <= 3 else 2)

def expand(db, w, k=8):
    """الكلمة + صيغها (نفس الجذع، قرب 0.75 فأكثر) + كلمات قريبة المعنى جدًا (0.86 فأكثر)."""
    out, c = [w], core(w)
    for sim, sc in db.execute('SELECT similar, score FROM similar_words WHERE word=? AND score>=0.75 '
                              'ORDER BY score DESC', (w,)):
        if same_word(c, core(sim)) or sc >= 0.86:
            out.append(sim)
        if len(out) > k: break
    return out

def meaning_search(db, a):
    words = [w for w in norm(a.query).split() if w not in STOP and len(w) > 1] or norm(a.query).split()
    groups = [expand(db, w) for w in words]
    for w, g in zip(words, groups):
        sys.stderr.write('%s ← %s\n' % (w, '، '.join(g[1:]) or '—'))
    cond, extra = [], []
    if a.dfrom: cond.append('e.date_iso >= ?'); extra.append(a.dfrom)
    if a.dto: cond.append('e.date_iso <= ?'); extra.append(a.dto)
    def run(match):
        sql = ('SELECT f.rowid, bm25(segments_words) FROM segments_words f WHERE segments_words MATCH ?')
        if cond:
            sql = ('SELECT x.* FROM (' + sql + ') x JOIN segments s ON s.id=x.rowid JOIN episodes e ON e.n=s.n WHERE '
                   + ' AND '.join(cond))
        return db.execute(sql, [match] + extra).fetchall()
    grp = ['(' + ' OR '.join(q(x) for x in g) + ')' for g in groups]
    hits = run(' AND '.join(grp))
    if len(hits) < max(a.limit, 10) and len(grp) > 1:
        # قليل: نوسّع إلى المقاطع التي فيها بعض الكلمات، ونقدّم ما فيه أكثرها (bm25)
        seen = {i for i, _ in hits}
        hits += [(i, r * 0.5) for i, r in run(' OR '.join(grp)) if i not in seen]
    print('%d مقطعًا مرتبطًا' % len(hits))
    if a.count or not hits: return
    hits.sort(key=lambda x: x[1])          # bm25: الأصغر أقوى صلة
    if a.episodes:
        agg = {}
        ids = [i for i, _ in hits]
        ep_of = {}
        for k in range(0, len(ids), 900):
            ch = ids[k:k + 900]
            ep_of.update(db.execute('SELECT id, n FROM segments WHERE id IN (%s)' % ','.join('?' * len(ch)), ch).fetchall())
        for i, r in hits:
            c, sc = agg.get(ep_of[i], (0, 0.0)); agg[ep_of[i]] = (c + 1, sc - r)
        for n_, (c, sc) in sorted(agg.items(), key=lambda x: -x[1][1])[:a.limit]:
            title, date, url = db.execute('SELECT title, date, url FROM episodes WHERE n=?', (n_,)).fetchone()
            print('\n— الحلقة %d | %s | %d مقطعًا | صلة %.0f\n%s\n%s' % (n_, date, c, sc, title, url))
        return
    for i, r in hits[:a.limit]:
        n_, title, date, ts_, text, url = db.execute(
            'SELECT e.n, e.title, e.date, s.ts, s.text, s.url_at FROM segments s JOIN episodes e ON e.n=s.n WHERE s.id=?', (i,)).fetchone()
        print('\n— الحلقة %d | %s | %s | %s\n%s\n%s' % (n_, date, ts_, title, text, url))

def main():
    p = argparse.ArgumentParser(description='بحث في أرشيف التفريغات')
    p.add_argument('query', nargs='?')
    p.add_argument('--all', action='store_true', help='كل الكلمات في نفس المقطع')
    p.add_argument('--word', action='store_true', help='بحث بالكلمات الكاملة (يدعم * و AND OR NOT)')
    p.add_argument('--from', dest='dfrom'); p.add_argument('--to', dest='dto')
    p.add_argument('--limit', type=int, default=20)
    p.add_argument('--count', action='store_true')
    p.add_argument('--episode', type=int); p.add_argument('--at', type=int); p.add_argument('--window', type=int, default=90)
    p.add_argument('--index', action='store_true', help='بناء الفهارس فقط (للنسخة المضغوطة)')
    p.add_argument('--meaning', action='store_true', help='بحث بالمعنى: كل كلمة مع صيغها والكلمات القريبة منها، مرتبًا بالصلة')
    p.add_argument('--episodes', action='store_true', help='مع --meaning: أكثر الحلقات صلة بالموضوع')
    p.add_argument('--similar', help='اعرض الكلمات القريبة من كلمة')
    a = p.parse_args()
    db = sqlite3.connect(DB)
    ensure_index(db)
    if a.index: return
    if a.episode:
        t = db.execute('SELECT title, date, url FROM episodes WHERE n=?', (a.episode,)).fetchone()
        if not t: sys.exit('لا توجد حلقة بهذا الرقم')
        print('الحلقة %d: %s (%s)\n%s\n' % (a.episode, t[0], t[1], t[2]))
        lo, hi = ((a.at - a.window, a.at + a.window) if a.at is not None else (0, 10**9))
        for ts_, text, url in db.execute('SELECT ts, text, url_at FROM segments WHERE n=? AND sec BETWEEN ? AND ? ORDER BY sec', (a.episode, lo, hi)):
            print('[%s] %s\n  %s' % (ts_, text, url))
        return
    if a.similar:
        print('صيغ الكلمة والكلمات القريبة منها:', '، '.join(expand(db, norm(a.similar))[1:]) or '—')
        for w, sc in db.execute('SELECT similar, score FROM similar_words WHERE word=? ORDER BY score DESC', (norm(a.similar),)):
            print('%.2f  %s' % (sc, w))
        return
    if not a.query: p.error('اكتب عبارة البحث')
    if a.meaning:
        return meaning_search(db, a)
    nq = norm(a.query)
    words = nq.split()
    if a.word:
        table, match = 'segments_words', nq if a.all is False else ' AND '.join(words)
    else:
        if any(len(w) < 3 for w in words):
            # فهرس الحروف يحتاج 3 حروف على الأقل؛ للكلمات القصيرة نستعمل فهرس الكلمات
            table, match = 'segments_words', (' AND '.join(q(w) for w in words) if a.all else q(nq))
        else:
            table, match = 'segments_chars', (' AND '.join(q(w) for w in words) if a.all else q(nq))
    cond, params = ['s.id IN (SELECT rowid FROM %s WHERE %s MATCH ?)' % (table, table)], [match]
    if a.dfrom: cond.append('e.date_iso >= ?'); params.append(a.dfrom)
    if a.dto: cond.append('e.date_iso <= ?'); params.append(a.dto)
    where = ' AND '.join(cond)
    segs, eps = db.execute('SELECT COUNT(*), COUNT(DISTINCT s.n) FROM segments s JOIN episodes e ON e.n=s.n WHERE ' + where, params).fetchone()
    print('%d مقطعًا في %d حلقة' % (segs, eps))
    if a.count: return
    sql = ('SELECT e.n, e.title, e.date, s.ts, s.text, s.url_at FROM segments s JOIN episodes e ON e.n=s.n WHERE ' + where +
           ' ORDER BY e.date_iso DESC, s.sec LIMIT ?')
    for n, title, date, ts_, text, url in db.execute(sql, params + [a.limit]):
        print('\n— الحلقة %d | %s | %s | %s\n%s\n%s' % (n, date, ts_, title, text, url))

if __name__ == '__main__':
    main()
'''


def readme(arc, a, m, compact=False):
    slug = SLUG[arc]
    note = ('''
> **هذه النسخة المضغوطة**: فيها كل الحلقات والنصوص، والفهارس فارغة لتصغير الحجم (تصلح للرفع والإرسال).
> أول تشغيل لـ `python3 search.py --index` (أو أول بحث) يبنيها في ثوانٍ، ثم تصير مثل النسخة الكاملة تمامًا.
''' if compact else '')
    return f'''# قاعدة بيانات أرشيف {a['label']} — {WHO[arc]}

| | |
|---|---|
| عدد الحلقات | **{m['episodes']}** |
| عدد المقاطع | {m['segments']:,} |
| أقدم حلقة | {m['first_date']} |
| أحدث حلقة | {m['last_date']} — «{m['newest_episode']['title']}» |
| نسخة البيانات | `{m['data_version']}` (مطابقة للموقع وخادم MCP) |
| تاريخ البناء | {m['built_at']} |

## الملفات

| الملف | ما هو |
|---|---|
| `{slug}.sqlite` | **القاعدة نفسها**: الحلقات والمقاطع وفهارس البحث. هذا هو الملف الأساسي |
| `search.py` | أداة بحث جاهزة: `python3 search.py "زيت الزيتون"` |
| `schema.sql` | تعريف الجداول والفهارس، لمن يكتب برنامجًا عليها |
| `manifest.json` | الأعداد ونسخة البيانات وبصمة الملف `sha256` للتحقق من سلامته |
| `episodes.csv` | فهرس الحلقات، يُفتح في Excel |
| `اقرأني.md` | هذا الدليل |

الملف الأساسي يكفي وحده لأي برنامج؛ والبقية مساعدة.
{note}

## الجداول

- `episodes`: الحلقات (`n` رقم الحلقة، 1 = الأقدم، `title`، `date`، `date_iso`، `url`)
- `segments`: المقاطع (`n` رقم الحلقة، `sec` الثانية، `ts` التوقيت، `text` النص كما هو، `url_at` رابط يوتيوب بالتوقيت)
- `v_segments`: المقطع مع عنوان حلقته وتاريخها
- `info`: معلومات القاعدة

## فهارس البحث (الثلاثة على النص بعد التوحيد)

التوحيد: حذف التشكيل والتطويل، أ إ آ ٱ ← ا، ؤ ئ ← ء، ة ← ه، ى ← ي. فاكتب كلمة البحث بعد توحيدها بالطريقة نفسها
(أداة `search.py` تفعل ذلك وحدها).

| الفهرس | يصلح لـ | مثال |
|---|---|---|
| `segments_chars` (فهرس الحروف) | أي تتابع حروف من **3 فأكثر** في أي موضع، ولو داخل كلمة | «زيت» يجد «بزيت» و«الزيتون» |
| `segments_words` (فهرس الكلمات) | كلمات كاملة، بداية كلمة `*`، و`AND` `OR` `NOT`، و`NEAR` | `الكرك*`، `سكري AND انسولين` |
| `titles_chars` | عناوين الحلقات | |
| `similar_words` (طبقة المعنى) | لكل كلمة صيغها وإملاءاتها والكلمات القريبة منها، مع درجة القرب | الكركم ← الكركمين، كركم، والكركم |

### البحث بالمعنى

`python3 search.py "سؤالك بكلامك" --meaning` يحذف كلمات الربط (كيف، لماذا، في…)، ويوسّع كل كلمة إلى صيغها
والكلمات القريبة جدًا منها في المعنى، ثم يرتّب المقاطع بالصلة (bm25) لا بالتاريخ. وإضافة `--episodes` تعطي أكثر الحلقات
صلة بالموضوع. الكلمات القريبة تعلّمها نموذج FastText من نصوص الأرشيفات نفسها، فهي تعرف إملاء التفريغ العامي.

### أمثلة SQL

```sql
-- عبارة متتالية في أي موضع
SELECT n, title, date, ts, text, url_at FROM v_segments
WHERE id IN (SELECT rowid FROM segments_chars WHERE segments_chars MATCH '"زيت الزيتون"')
ORDER BY date_iso DESC LIMIT 20;

-- كلمتان في نفس المقطع
SELECT COUNT(*) FROM segments_chars WHERE segments_chars MATCH '"السكري" AND "الانسولين"';

-- كلمتان متقاربتان (في حدود 5 كلمات)
SELECT rowid FROM segments_words WHERE segments_words MATCH 'NEAR(زيت زيتون, 5)';

-- كم حلقة ذكر فيها «الكركم» في كل سنة
SELECT substr(e.date_iso,1,4) AS سنة, COUNT(DISTINCT s.n) AS حلقات
FROM segments s JOIN episodes e ON e.n = s.n
WHERE s.id IN (SELECT rowid FROM segments_chars WHERE segments_chars MATCH '"الكركم"')
GROUP BY سنة;

-- قراءة السياق حول الثانية 503 من الحلقة 1146
SELECT ts, text, url_at FROM segments WHERE n = 1146 AND sec BETWEEN 413 AND 593 ORDER BY sec;
```

## التحديث

القاعدة تُبنى من بيانات الموقع نفسها (`data/catalog.json` والأجزاء) بالأمر:

```
python3 tools/build_archive_dbs.py
```
'''


def main():
    data_dir = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, 'data')
    out_dir = sys.argv[2] if len(sys.argv) > 2 else os.path.join(ROOT, 'dist', 'archive-dbs')
    cat = json.load(open(os.path.join(data_dir, 'catalog.json'), encoding='utf-8'))
    version = cat.get('version', '')
    arcs = sys.argv[3].split(',') if len(sys.argv) > 3 else ['m', 'a', 'k']
    editions = sys.argv[4].split(',') if len(sys.argv) > 4 else ['full', 'compact']
    model = df = None
    try:
        import build_meaning
        model, df = build_meaning.train(data_dir, norm)
    except ImportError:
        print('تنبيه: gensim غير مثبت، فلن تُضاف طبقة المعنى (pip install gensim)')
    for arc in arcs:
        meaning = build_meaning.similar_rows(model, df[arc]) if model else None
        for ed in editions:
            build(arc, cat, data_dir, out_dir, version, compact=(ed == 'compact'), meaning=meaning)

if __name__ == '__main__':
    main()
