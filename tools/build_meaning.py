#!/usr/bin/env python3
"""
طبقة «المعنى» لقواعد البيانات: كلمات متقاربة تُتعلَّم من نصوص الأرشيفات نفسها.

يدرّب نموذج FastText (gensim) على تفريغات الأرشيفات الثلاثة معًا، ثم يحفظ لكل كلمة
أقرب الكلمات إليها (صيغها وإملاءاتها العامية وما يرد معها في المعنى)، مثل:
  السكري ← والسكري، للسكري، سكري ...    الكركم ← الكركمين، الزنجبيل، الخلنجان ...
فيوسّع البحث بالمعنى كل كلمة إلى أقاربها ثم يرتّب النتائج بالصلة (bm25).

الاستعمال (يستدعيه tools/build_archive_dbs.py وحده إن وُجد gensim):
  pip install gensim
  python3 tools/build_meaning.py [مجلد_البيانات] [ملف_النموذج]
"""
import collections, glob, gzip, json, os, re, sys, time

TOKEN = re.compile(r'[\u0621-\u064a]{2,}|[a-z]{3,}')
TOPN, MIN_SCORE, MIN_DF = 12, 0.62, 5


def corpus(data_dir, norm):
    for f in sorted(glob.glob(os.path.join(data_dir, '*-*.json.gz'))):
        arc = os.path.basename(f).split('-')[0]
        for ep in json.load(gzip.open(f, 'rt', encoding='utf-8'))['eps']:
            for _, t in ep['s']:
                w = TOKEN.findall(norm(t))
                if w:
                    yield arc, w


def train(data_dir, norm, model_path=None):
    from gensim.models import FastText
    t0 = time.time()
    sents, df = [], {a: collections.Counter() for a in 'mak'}
    for arc, w in corpus(data_dir, norm):
        sents.append(w)
        df.setdefault(arc, collections.Counter()).update(set(w))
    m = FastText(vector_size=100, window=6, min_count=MIN_DF, workers=os.cpu_count() or 2,
                 sg=1, min_n=3, max_n=5, epochs=5, seed=1)
    m.build_vocab(sents)
    m.train(sents, total_examples=len(sents), epochs=5)
    if model_path:
        m.save(model_path)
    print('نموذج المعنى: %d كلمة، %.0f ثانية' % (len(m.wv), time.time() - t0))
    return m, df


def similar_rows(model, df_arc):
    """أقرب الكلمات لكل كلمة ترد في الأرشيف (5 مقاطع على الأقل)."""
    import numpy as np
    wv = model.wv
    words = [w for w in wv.index_to_key if df_arc.get(w, 0) >= MIN_DF]
    idx = np.array([wv.key_to_index[w] for w in words])
    V = wv.vectors[idx]
    V = V / (np.linalg.norm(V, axis=1, keepdims=True) + 1e-9)
    rows = []
    for i in range(0, len(words), 2048):
        S = V[i:i + 2048] @ V.T
        top = np.argpartition(-S, TOPN + 1, axis=1)[:, :TOPN + 1]
        for r, cand in enumerate(top):
            w = words[i + r]
            for j in sorted(cand, key=lambda j: -S[r, j]):
                if j != i + r and S[r, j] >= MIN_SCORE:
                    rows.append((w, words[j], round(float(S[r, j]), 3)))
    return rows


if __name__ == '__main__':
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from build_archive_dbs import norm, ROOT
    data = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, 'data')
    m, df = train(data, norm, sys.argv[2] if len(sys.argv) > 2 else None)
    for w in ['السكري', 'الكركم', 'الكهنوت', 'الضغط']:
        print(w, '←', [x for x, _ in m.wv.most_similar(norm(w), topn=8)])
