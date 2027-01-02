#!/usr/bin/env python3
"""
بناء نسخة SQLite من قاعدة بيانات الموقع (الأرشيفات الثلاثة) مع فهرس بحث نصي سريع FTS5.

الاستعمال (بعد tools/build_data.py):
  python3 tools/build_sqlite.py [مسار_الملف.sqlite]

الملف الناتج لا يُرفع إلى المستودع (أكبر من حدود GitHub)، بل يُسلَّم نسخة للحفظ.
يُفتح ببرنامج «DB Browser for SQLite» أو أي أداة SQLite.

الجداول:
  archives (code, name, label, count, pages, words, first_date, last_date)
  episodes (archive, n, title, date, date_iso, video_id, url, segments, pages)
  segments (id, archive, n, sec, ts, text, url_at)  : url_at رابط يوتيوب بالتوقيت
  segments_fts : فهرس بحث FTS5 على النص بعد توحيد الهمزات والتاء المربوطة والياء
  ai_guide (content) : دليل الذكاء الاصطناعي (tools/AI_GUIDE.md)، ويُكتب أيضًا بجانب الملف باسم AI_GUIDE.md
"""
import gzip, json, os, re, sqlite3, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, 'data')

def norm(t):
    """توحيد الكتابة للبحث: أ إ آ ٱ ← ا ، ة ← ه ، ى ← ي ، حذف التشكيل والتطويل."""
    t = re.sub('[\u064B-\u065F\u0670\u0640]', '', t)
    t = re.sub('[أإآٱ]', 'ا', t)
    return t.replace('ة', 'ه').replace('ى', 'ي').replace('ؤ', 'و').replace('ئ', 'ي')

def ts(s): return '%02d:%02d:%02d' % (s // 3600, s % 3600 // 60, s % 60)

def main(out):
    cat = json.load(open(os.path.join(DATA, 'catalog.json'), encoding='utf-8'))
    if os.path.exists(out): os.remove(out)
    db = sqlite3.connect(out)
    db.executescript('''
      PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;
      CREATE TABLE archives (code TEXT PRIMARY KEY, name TEXT, label TEXT, count INT, pages INT,
                             words INT, first_date TEXT, last_date TEXT, data_version TEXT);
      CREATE TABLE episodes (archive TEXT, n INT, title TEXT, date TEXT, date_iso TEXT,
                             video_id TEXT, url TEXT, segments INT, pages INT, PRIMARY KEY (archive, n));
      CREATE TABLE segments (id INTEGER PRIMARY KEY, archive TEXT, n INT, sec INT, ts TEXT,
                             text TEXT, url_at TEXT);
      CREATE VIRTUAL TABLE segments_fts USING fts5(norm, content='', tokenize='unicode61 remove_diacritics 2');
    ''')
    iso = lambda d: d[6:10] + '-' + d[3:5] + '-' + d[0:2]
    for code, a in cat['archives'].items():
        db.execute('INSERT INTO archives VALUES (?,?,?,?,?,?,?,?,?)',
                   (code, a['name'], a['label'], a['count'], a['pages'], a['words'],
                    iso(a['first']), iso(a['last']), cat.get('version', '')))
        meta = {e[0]: e for e in a['eps']}
        for n, title, date, vid, nseg, pages in a['eps']:
            db.execute('INSERT INTO episodes VALUES (?,?,?,?,?,?,?,?,?)',
                       (code, n, title, date, iso(date), vid, 'https://www.youtube.com/watch?v=' + vid, nseg, pages))
        for sh in a['shards']:
            for ep in json.load(gzip.open(os.path.join(DATA, sh['f']), 'rt', encoding='utf-8'))['eps']:
                vid = meta[ep['n']][3]
                for sec, text in ep['s']:
                    cur = db.execute('INSERT INTO segments (archive,n,sec,ts,text,url_at) VALUES (?,?,?,?,?,?)',
                                     (code, ep['n'], sec, ts(sec), text,
                                      'https://www.youtube.com/watch?v=%s&t=%ds' % (vid, sec)))
                    db.execute('INSERT INTO segments_fts (rowid, norm) VALUES (?,?)', (cur.lastrowid, norm(text)))
    db.executescript('''
      CREATE INDEX seg_ep ON segments (archive, n, sec);
      CREATE INDEX ep_date ON episodes (archive, date_iso);
      CREATE VIEW episode_index AS
        SELECT a.label AS archive, e.n, e.title, e.date, e.url
        FROM episodes e JOIN archives a ON a.code = e.archive ORDER BY e.archive, e.n DESC;
      INSERT INTO segments_fts(segments_fts) VALUES ('optimize');
      CREATE TABLE ai_guide (content TEXT);
    ''')
    guide = open(os.path.join(ROOT, 'tools', 'AI_GUIDE.md'), encoding='utf-8').read()
    db.execute('INSERT INTO ai_guide VALUES (?)', (guide,))
    open(os.path.join(os.path.dirname(os.path.abspath(out)), 'AI_GUIDE.md'), 'w', encoding='utf-8').write(guide)
    db.commit(); db.execute('VACUUM'); db.close()
    print('%s: %.1f ميغابايت' % (out, os.path.getsize(out) / 1e6))

if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, 'musaylima.sqlite'))
