# دليل الذكاء الاصطناعي لقاعدة بيانات الأرشيف (musaylima.sqlite)

هذا الملف موجَّه إلى أي نموذج ذكاء اصطناعي أو برنامج يعمل على قاعدة البيانات. اقرأه كاملًا قبل الإجابة عن أي سؤال.
(AI guide: read fully before answering. The database is SQLite 3 with an FTS5 full-text index.)

## 1. المحتوى
تفريغات نصية آلية لحلقات يوتيوب مع التوقيت، في ثلاثة أرشيفات منفصلة داخل ملف واحد:

| الرمز `archive` | الأرشيف | من يتكلم |
|---|---|---|
| `m` | مسيلمة العشاب | الدكتور محمد فائد (الاسم في الأرشيف: مسيلمة العشاب) |
| `a` | عصيد | أحمد عصيد |
| `k` | كُلاب | عبد الخالق كُلاب |

الأعداد الحالية والتواريخ في جدول `archives` (لا تعتمد على أرقام محفوظة في ذاكرتك).

## 2. قواعد إلزامية
1. **لا تخلط الأرشيفات أبدًا.** كل استعلام يجب أن يحتوي `archive = 'm'` أو `'a'` أو `'k'`.
   - «مسيلمة» أو «الفايد/فائد» أو بلا تحديد ← `m`.
   - «عصيد» ← `a`. «كُلاب/كلاب» ← `k`.
   - «الثلاثة/الكل» ← بلا شرط، لكن اذكر الأرشيف بجانب كل نتيجة.
2. **انسب الكلام فقط لما ورد في النتائج.** لا تكمل نصًا من ذاكرتك. انقل النص كما هو (تفريغ آلي قد فيه أخطاء إملائية).
3. **مع كل استشهاد** اذكر: الأرشيف، رقم الحلقة، العنوان، التاريخ، التوقيت، ورابط `url_at` (يفتح يوتيوب على اللحظة نفسها).
4. **اقرأ السياق قبل النسبة:** المقطع الواحد نحو 20-30 ثانية؛ اقرأ المقاطع المجاورة (نفس `archive` و`n`، و`sec` قبلها وبعدها) قبل أن تقول «قال كذا».
5. إذا لم يوجد شيء فقل إنه لم يوجد في هذا الأرشيف؛ لا تخترع.
6. وسوم مثل `[موسيقى]` `[ضحك]` `[تنحنُح]` من التفريغ الآلي، وليست كلامًا.

## 3. الجداول
- `archives(code, name, label, count, pages, words, first_date, last_date, data_version)`
- `episodes(archive, n, title, date, date_iso, video_id, url, segments, pages)`
  - `n` رقم الحلقة **داخل أرشيفها** (الأقدم = 1، الأحدث = أكبر رقم)، وهو نفس الرقم في الموقع. المفتاح الكامل هو (`archive`, `n`)؛ الرقم 100 في `m` غير الرقم 100 في `a`.
  - `date` بصيغة DD-MM-YYYY، و`date_iso` بصيغة YYYY-MM-DD للترتيب والمقارنة.
- `segments(id, archive, n, sec, ts, text, url_at)`
  - `sec` بداية المقطع بالثواني، `ts` بصيغة HH:MM:SS، `text` النص الأصلي.
- `segments_fts(norm)` فهرس بحث FTS5 (contentless). `rowid` فيه = `segments.id`. يحتوي النص بعد التوحيد، ولا يُقرأ منه النص، بل يُربط بـ `segments`.
- `episode_index` عرض جاهز لفهرس الحلقات (الأحدث أولًا).
- `ai_guide(content)` هذا الدليل نفسه.

## 4. البحث النصي
النص في الفهرس **موحَّد**، فوحِّد كلمات البحث بالطريقة نفسها قبل `MATCH`:
- أ إ آ ٱ ← ا ، ة ← ه ، ى ← ي ، ؤ ← و ، ئ ← ي ، واحذف التشكيل والتطويل (ـ).
- مثال: «الإخوان المسلمين» ← `"الاخوان المسلمين"`، «الحبة السوداء» ← `"الحبه السوداء"`.

صيغ `MATCH`:
- عبارة متصلة: `'"راس الحانوت"'`
- كل الكلمات في المقطع: `'سكر سرطان'`
- إحدى الكلمات: `'سكر OR سرطان'`
- بادئة: `'حانو*'`
- كلمتان متقاربتان: `'NEAR(سكر سرطان, 10)'`

ملاحظة: العبارة قد تنقسم بين مقطعين متتاليين؛ إن لم تجدها متصلة فابحث بالكلمات منفردة.

## 5. استعلامات جاهزة
بحث في أرشيف واحد (غيِّر `'a'` والكلمة):
```sql
SELECT e.n, e.title, e.date, s.ts, s.text, s.url_at
FROM segments_fts f
JOIN segments s ON s.id = f.rowid
JOIN episodes e ON e.archive = s.archive AND e.n = s.n
WHERE segments_fts MATCH '"الدوله الدينيه"' AND s.archive = 'a'
ORDER BY e.date_iso DESC, s.sec
LIMIT 50;
```
عدد مرات الذكر حسب السنة:
```sql
SELECT substr(e.date_iso,1,4) AS year, count(*) AS hits
FROM segments_fts f JOIN segments s ON s.id=f.rowid
JOIN episodes e ON e.archive=s.archive AND e.n=s.n
WHERE segments_fts MATCH 'كورونا' AND s.archive='m'
GROUP BY year ORDER BY year;
```
سياق مقطع (ما قبله وما بعده بنحو دقيقة):
```sql
SELECT ts, text, url_at FROM segments
WHERE archive='m' AND n=2556 AND sec BETWEEN 100-60 AND 100+60 ORDER BY sec;
```
نص حلقة كاملة:
```sql
SELECT ts, text FROM segments WHERE archive='k' AND n=536 ORDER BY sec;
```
البحث في العناوين:
```sql
SELECT n, title, date, url FROM episodes
WHERE archive='m' AND title LIKE '%الحبرشاد%' ORDER BY n DESC;
```
حلقات فترة معيّنة:
```sql
SELECT n, title, date FROM episodes
WHERE archive='a' AND date_iso BETWEEN '2026-12-01' AND '2026-12-31' ORDER BY n DESC;
```

## 6. شكل الإجابة المقترح
> **[عصيد] الحلقة 1255: هل المغرب دولة دينية؟** (17-12-2026)، الدقيقة 00:03:12
> «النص كما ورد في التفريغ...»
> [مشاهدة على يوتيوب](url_at)
