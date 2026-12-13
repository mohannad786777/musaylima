#!/usr/bin/env node
// خادم MCP لأرشيف مسيلمة — بحث مباشر في تفريغات الحلقات من أي مساعد ذكاء اصطناعي.
// بلا أي مكتبات خارجية. يعمل بطريقتين:
//   node server.js --stdio        ← للبرامج المحلية (Claude Desktop, Cursor ...)
//   node server.js                ← خادم HTTP (Streamable HTTP) على المسار /mcp للربط عن بُعد (claude.ai connectors ...)
//
// متغيرات البيئة:
//   PORT       منفذ HTTP (افتراضي 8787)
//   MCP_TOKEN  رمز سري اختياري (أو عدة رموز مفصولة بفواصل، رمز لكل شخص). إن وُضع: يُقبل الطلب على /mcp/<الرمز> أو مع ترويسة Authorization: Bearer <الرمز>
//   DATA_DIR       مجلد بيانات محلي اختياري فيه catalog.json والأجزاء (مثل ../data)
//   DATA_BASE_URL  رابط مجلد البيانات للتنزيل (افتراضيًا مجلد data في فرع main على GitHub)

'use strict';
const fs = require('fs');
const path = require('path');
const zlib = require('zlib');
const http = require('http');

const SERVER_INFO = { name: 'musaylima-archive', version: '2.0.0' };
const SUPPORTED_PROTOCOLS = ['2025-06-18', '2025-03-26', '2024-11-05'];
const STDIO = process.argv.includes('--stdio');
const log = (...a) => console.error('[musaylima-mcp]', ...a); // stderr فقط حتى لا يفسد stdio

// ==================== تحميل البيانات ====================
// البيانات: data/catalog.json (فهرس خفيف) + أجزاء مضغوطة data/<أرشيف>-NN.<hash>.json.gz
// الأرشيفات: m = مسيلمة، a = عصيد، k = كُلاب
const ARC_KEYS = ['m', 'a', 'k'];
const ARCHIVES = {};      // arc → { key, label, name, eps: [...] , ready }
const BY_KEY = new Map(); // "m:12" → episode
let CATALOG = null;
let loadingCatalog = null;
const loadingArc = {};

// ترميز مضغوط: كل حرف (ASCII أو عربي من U+0600 إلى U+067F) في بايت واحد → سلسلة latin1 في V8
// يقلّل ذاكرة النصوص إلى النصف تقريبًا، فيتسع الأرشيف كله في خادم مجاني بذاكرة 512 ميغابايت
function pack(s, lossy) {
  const b = Buffer.allocUnsafe(s.length);
  for (let i = 0; i < s.length; i++) {
    const k = s.charCodeAt(i);
    if (k < 0x80) b[i] = k;
    else if (k >= 0x0600 && k <= 0x067F) b[i] = k - 0x0600 + 0x80;
    else if (lossy) b[i] = 0x20;
    else return null; // حرف خارج النطاق: يُحفظ النص كما هو
  }
  return b.toString('latin1');
}
function unpack(s) {
  let out = '';
  for (let i = 0; i < s.length; i++) {
    const k = s.charCodeAt(i);
    out += k < 0x80 ? s[i] : String.fromCharCode(k - 0x80 + 0x0600);
  }
  return out;
}

function normAr(s) {
  if (!s) return '';
  return pack(s
    .replace(/[ً-ٰٟـ​-‏﻿]/g, '')
    .replace(/[أإآٱ]/g, 'ا')
    .replace(/[ؤئ]/g, 'ء')
    .replace(/ة/g, 'ه')
    .replace(/ى/g, 'ي')
    .replace(/\s+/g, ' ')
    .toLowerCase(), true);
}

const fmtTs = sec => { const t = Math.floor(sec); return [t / 3600, (t % 3600) / 60, t % 60].map(x => String(Math.floor(x)).padStart(2, '0')).join(':'); };
const segText = s => (s.p ? unpack(s.t) : s.t);

// "DD-MM-YYYY" → رقم YYYYMMDD للمقارنة
function dateKey(d) {
  if (!d) return 0;
  let m = /^(\d{1,2})-(\d{1,2})-(\d{4})$/.exec(d);
  if (m) return +m[3] * 10000 + +m[2] * 100 + +m[1];
  m = /^(\d{4})-(\d{1,2})-(\d{1,2})$/.exec(d);
  if (m) return +m[1] * 10000 + +m[2] * 100 + +m[3];
  return 0;
}

const DEFAULT_BASE = 'https://raw.githubusercontent.com/mohannad786777/musaylima/main/data/';

// يقرأ ملفًا من مجلد محلي (DATA_DIR) إن وُجد، وإلا ينزّله من DATA_BASE_URL (فرع main على GitHub افتراضيًا)
async function readData(name) {
  const dir = process.env.DATA_DIR;
  if (dir && fs.existsSync(path.join(dir, name))) {
    const buf = fs.readFileSync(path.join(dir, name));
    return name.endsWith('.gz') ? zlib.gunzipSync(buf) : buf;
  }
  let base = process.env.DATA_BASE_URL || DEFAULT_BASE;
  if (!base.endsWith('/')) base += '/';
  let lastErr;
  for (let attempt = 1; attempt <= 3; attempt++) {
    try {
      const res = await fetch(base + name);
      if (!res.ok) throw new Error('فشل تنزيل ' + name + ': HTTP ' + res.status);
      const buf = Buffer.from(await res.arrayBuffer());
      return buf[0] === 0x1f && buf[1] === 0x8b ? zlib.gunzipSync(buf) : buf;
    } catch (e) { lastErr = e; await new Promise(r => setTimeout(r, 1000 * attempt)); }
  }
  throw lastErr;
}

function ensureCatalog() {
  if (CATALOG) return Promise.resolve(CATALOG);
  if (!loadingCatalog) {
    loadingCatalog = readData('catalog.json').then(buf => {
      CATALOG = JSON.parse(buf.toString('utf8'));
      for (const arc of ARC_KEYS) {
        const c = CATALOG.archives[arc];
        if (c) ARCHIVES[arc] = { key: arc, label: c.label, name: c.name, eps: [], ready: false };
      }
      log('catalog', CATALOG.version, Object.keys(CATALOG.archives).join(','));
      return CATALOG;
    }).catch(e => { loadingCatalog = null; throw e; });
  }
  return loadingCatalog;
}

function ensureArchive(arc) {
  if (ARCHIVES[arc] && ARCHIVES[arc].ready) return Promise.resolve();
  if (!loadingArc[arc]) {
    loadingArc[arc] = (async () => {
      await ensureCatalog();
      const c = CATALOG.archives[arc];
      if (!c) throw new Error('أرشيف غير معروف: ' + arc);
      const t = Date.now();
      const meta = new Map(c.eps.map(e => [e[0], e])); // [n, title, date, videoId, segCount, pages]
      const eps = [];
      for (const sh of c.shards) {
        const part = JSON.parse((await readData(sh.f)).toString('utf8'));
        for (const ep of part.eps) {
          const m = meta.get(ep.n) || [ep.n, '', '', ''];
          eps.push({
            arc, id: ep.n,
            title: m[1], titleNorm: normAr(m[1]),
            date: m[2], dk: dateKey(m[2]),
            url: m[3] ? 'https://www.youtube.com/watch?v=' + m[3] : null,
            segments: ep.s.map(([sec, txt]) => { const pk = pack(txt); return { sec, t: pk ?? txt, p: pk !== null, n: normAr(txt) }; }),
          });
        }
      }
      for (const ep of eps) BY_KEY.set(arc + ':' + ep.id, ep);
      ARCHIVES[arc].eps = eps;
      ARCHIVES[arc].ready = true;
      const segs = eps.reduce((a, e) => a + e.segments.length, 0);
      log(`ready ${arc}: ${eps.length} episodes, ${segs} segments in ${Date.now() - t}ms`);
    })().catch(e => { loadingArc[arc] = null; throw e; });
  }
  return loadingArc[arc];
}

// تحميل كل الأرشيفات بالتتابع (مسيلمة أولًا فيصبح جاهزًا أسرع)
async function ensureAll() { for (const arc of ARC_KEYS) await ensureArchive(arc); }
function preload() { ensureAll().catch(e => log('load error', e.message)); }

// ==================== التحديث التلقائي ====================
// كل 5 دقائق (عند وصول طلب) يقارن رقم نسخة البيانات في version.json على GitHub بالنسخة المحمّلة؛
// فإن تغيّرت أعاد تحميل الأرشيفات واحدًا واحدًا (يُفرَّغ القديم قبل تحميل الجديد فلا تتضاعف الذاكرة).
const CHECK_EVERY_MS = (+process.env.REFRESH_MINUTES || 5) * 60 * 1000;
let lastCheck = Date.now();
let refreshing = null;

async function remoteVersion() {
  const dir = process.env.DATA_DIR;
  if (dir) {
    const f = path.join(dir, 'catalog.json');
    return fs.existsSync(f) ? JSON.parse(fs.readFileSync(f, 'utf8')).version : null;
  }
  const base = process.env.DATA_BASE_URL || DEFAULT_BASE;
  const res = await fetch(new URL('../version.json', base.endsWith('/') ? base : base + '/'), { cache: 'no-store' });
  if (!res.ok) return null;
  return (await res.json()).version || null;
}

async function reloadAll(newVersion) {
  log('data changed', CATALOG && CATALOG.version, '→', newVersion, '— reloading');
  // انتظر أي تحميل جارٍ ثم ابدأ من جديد
  await Promise.allSettled([loadingCatalog, ...Object.values(loadingArc)]);
  CATALOG = null; loadingCatalog = null;
  for (const arc of ARC_KEYS) {
    if (ARCHIVES[arc]) { ARCHIVES[arc].eps = []; ARCHIVES[arc].ready = false; }
    loadingArc[arc] = null;
  }
  BY_KEY.clear();
  if (global.gc) global.gc();
  await ensureAll();
  log('reloaded', CATALOG.version);
}

function maybeRefresh() {
  if (refreshing || Date.now() - lastCheck < CHECK_EVERY_MS) return;
  lastCheck = Date.now();
  refreshing = (async () => {
    const v = await remoteVersion();
    if (v && CATALOG && v !== CATALOG.version) await reloadAll(v);
  })().catch(e => log('refresh error', e.message)).finally(() => { refreshing = null; });
}

function arcList(a) {
  if (!a || a === 'm') return ['m'];
  if (a === 'all') return ARC_KEYS.slice();
  if (ARC_KEYS.includes(a)) return [a];
  throw new Error('قيمة archive غير صحيحة: ' + a + ' (m أو a أو k أو all)');
}
async function ensureArcs(list) { for (const a of list) await ensureArchive(a); }

function link(ep, sec) {
  if (!ep.url) return null;
  return ep.url + '&t=' + Math.max(0, Math.floor(sec || 0)) + 's';
}
const arcInfo = ep => ({ archive: ep.arc, archive_label: ARCHIVES[ep.arc].label });

// ==================== الأدوات ====================
const ARCHIVE_PROP = {
  type: 'string', enum: ['m', 'a', 'k', 'all'], default: 'm',
  description: 'الأرشيف: m = مسيلمة (مسيلمة العشاب، الافتراضي)، a = عصيد (أحمد عصيد)، k = كُلاب (عبد الخالق كُلاب)، all = الثلاثة معًا',
};

const TOOLS = [
  {
    name: 'search_transcripts',
    title: 'البحث في تفريغات الحلقات',
    description:
      'يبحث في نصوص تفريغات حلقات الأرشيف ويعيد المقاطع المطابقة مع عنوان الحلقة وتاريخها ورابط يوتيوب يبدأ من لحظة المقطع. ' +
      'ثلاثة أرشيفات: مسيلمة (الافتراضي، مسيلمة العشاب)، وعصيد (أحمد عصيد)، وكُلاب (عبد الخالق كُلاب)؛ اختر بـ archive. ' +
      'البحث يتجاهل التشكيل والهمزات والتاء المربوطة/الهاء والألف المقصورة. ' +
      'mode: "phrase" = العبارة متتالية (افتراضي)، "all" = كل الكلمات في نفس المقطع، "any" = أي كلمة. ' +
      'التفريغ آلي (من الكلام المنطوق) فقد ترد الكلمة بإملاء عامي أو مختلف؛ جرّب صيغًا مرادفة إن قلّت النتائج.',
    inputSchema: {
      type: 'object',
      properties: {
        query: { type: 'string', description: 'كلمة أو عبارة البحث (حرفان على الأقل)' },
        archive: ARCHIVE_PROP,
        mode: { type: 'string', enum: ['phrase', 'all', 'any'], default: 'phrase' },
        limit: { type: 'integer', minimum: 1, maximum: 100, default: 20, description: 'أقصى عدد للمقاطع المعادة' },
        offset: { type: 'integer', minimum: 0, default: 0, description: 'لتصفح الصفحات التالية من النتائج' },
        sort: { type: 'string', enum: ['relevance', 'newest', 'oldest'], default: 'relevance' },
        episode_ids: { type: 'array', items: { type: 'integer' }, description: 'حصر البحث في حلقات معيّنة (أرقامها داخل الأرشيف المختار)' },
        date_from: { type: 'string', description: 'من تاريخ DD-MM-YYYY' },
        date_to: { type: 'string', description: 'إلى تاريخ DD-MM-YYYY' },
        include_titles: { type: 'boolean', default: true, description: 'البحث في عناوين الحلقات أيضًا' },
      },
      required: ['query'],
    },
    annotations: { readOnlyHint: true, openWorldHint: false },
  },
  {
    name: 'get_transcript',
    title: 'قراءة تفريغ حلقة',
    description:
      'يقرأ نص تفريغ حلقة معيّنة مع التوقيتات. استعمله بعد البحث لقراءة سياق المقطع كاملًا: ' +
      'أعطِ archive وepisode_id كما جاءا في نتيجة البحث، ثم around_sec (ثانية المقطع) مع window، أو start_sec/end_sec، أو لا شيء لبداية الحلقة. النتائج مقسّمة بصفحات (next_start_sec).',
    inputSchema: {
      type: 'object',
      properties: {
        archive: { ...ARCHIVE_PROP, enum: ['m', 'a', 'k'] },
        episode_id: { type: 'integer', description: 'رقم الحلقة داخل الأرشيف (1 = الأقدم)' },
        around_sec: { type: 'number', description: 'ثانية مركزية لعرض ما قبلها وبعدها' },
        window: { type: 'integer', default: 120, description: 'عدد الثواني قبل وبعد around_sec' },
        start_sec: { type: 'number' },
        end_sec: { type: 'number' },
        max_segments: { type: 'integer', minimum: 1, maximum: 400, default: 80 },
      },
      required: ['episode_id'],
    },
    annotations: { readOnlyHint: true, openWorldHint: false },
  },
  {
    name: 'list_episodes',
    title: 'فهرس الحلقات',
    description: 'يعرض فهرس الحلقات (الرقم، العنوان، التاريخ، عدد المقاطع، الرابط) مع تصفية اختيارية بكلمة في العنوان أو بمدة زمنية.',
    inputSchema: {
      type: 'object',
      properties: {
        archive: ARCHIVE_PROP,
        title_query: { type: 'string', description: 'كلمة في عنوان الحلقة' },
        date_from: { type: 'string', description: 'DD-MM-YYYY' },
        date_to: { type: 'string', description: 'DD-MM-YYYY' },
        sort: { type: 'string', enum: ['newest', 'oldest', 'id'], default: 'newest' },
        limit: { type: 'integer', minimum: 1, maximum: 500, default: 50 },
        offset: { type: 'integer', minimum: 0, default: 0 },
      },
    },
    annotations: { readOnlyHint: true, openWorldHint: false },
  },
  {
    name: 'archive_stats',
    title: 'إحصائيات الأرشيف',
    description: 'لكل أرشيف (مسيلمة، عصيد، كُلاب): عدد الحلقات والمقاطع وأقدم حلقة وأحدثها، ونسخة البيانات.',
    inputSchema: { type: 'object', properties: {} },
    annotations: { readOnlyHint: true, openWorldHint: false },
  },
];

function dateFilter(args) {
  const from = dateKey(args.date_from), to = dateKey(args.date_to);
  return ep => (!from || ep.dk >= from) && (!to || ep.dk <= to);
}

function countOcc(hay, needle) {
  let c = 0, i = 0;
  while ((i = hay.indexOf(needle, i)) !== -1) { c++; i += needle.length; }
  return c;
}

async function searchTranscripts(args) {
  const q = String(args.query || '').trim();
  const nq = normAr(q);
  if (nq.trim().length < 2) throw new Error('عبارة البحث قصيرة جدًا');
  const arcs = arcList(args.archive);
  await ensureArcs(arcs);
  const mode = args.mode || 'phrase';
  const words = nq.split(' ').filter(Boolean);
  const limit = Math.min(Math.max(args.limit || 20, 1), 100);
  const offset = Math.max(args.offset || 0, 0);
  const ids = Array.isArray(args.episode_ids) && args.episode_ids.length ? new Set(args.episode_ids) : null;
  const inRange = dateFilter(args);
  const includeTitles = args.include_titles !== false;

  const score = text => {
    if (mode === 'phrase') return countOcc(text, nq);
    let total = 0, found = 0;
    for (const w of words) { const c = countOcc(text, w); if (c) { found++; total += c; } }
    if (mode === 'all') return found === words.length ? total : 0;
    return found ? total + found * 10 : 0; // any: تفضيل المقاطع التي فيها كلمات أكثر
  };

  const hits = [];
  const epScore = new Map(); // ep → مجموع الدرجات
  const titleMatches = [];
  for (const arc of arcs) {
    for (const ep of ARCHIVES[arc].eps) {
      if (ids && !ids.has(ep.id)) continue;
      if (!inRange(ep)) continue;
      if (includeTitles && score(ep.titleNorm)) titleMatches.push(ep);
      for (const s of ep.segments) {
        const sc = score(s.n);
        if (!sc) continue;
        hits.push({ ep, s, sc });
        epScore.set(ep, (epScore.get(ep) || 0) + sc);
      }
    }
  }

  if (args.sort === 'newest') hits.sort((a, b) => b.ep.dk - a.ep.dk || a.s.sec - b.s.sec);
  else if (args.sort === 'oldest') hits.sort((a, b) => a.ep.dk - b.ep.dk || a.s.sec - b.s.sec);
  else hits.sort((a, b) => (epScore.get(b.ep) - epScore.get(a.ep)) || b.sc - a.sc || b.ep.dk - a.ep.dk || a.s.sec - b.s.sec);

  const page = hits.slice(offset, offset + limit).map(({ ep, s }) => ({
    ...arcInfo(ep),
    episode_id: ep.id,
    episode_title: ep.title,
    date: ep.date,
    timestamp: fmtTs(s.sec),
    sec: s.sec,
    text: segText(s),
    youtube: link(ep, s.sec),
  }));

  const topEpisodes = [...epScore.entries()].sort((a, b) => b[1] - a[1]).slice(0, 15)
    .map(([ep, sc]) => ({ ...arcInfo(ep), episode_id: ep.id, title: ep.title, date: ep.date, score: sc }));

  return {
    query: q, mode, archives: arcs.map(a => ARCHIVES[a].label),
    total_segments: hits.length,
    total_episodes: epScore.size,
    returned: page.length,
    offset,
    next_offset: offset + page.length < hits.length ? offset + page.length : null,
    title_matches: titleMatches.slice(0, 20).map(ep => ({ ...arcInfo(ep), episode_id: ep.id, title: ep.title, date: ep.date, youtube: ep.url })),
    top_episodes: topEpisodes,
    results: page,
    note: 'نصوص التفريغ آلية من الكلام المنطوق؛ استشهد بالنص كما ورد وأرفق رابط يوتيوب بالتوقيت.',
  };
}

async function getTranscript(args) {
  const arc = args.archive || 'm';
  if (!ARC_KEYS.includes(arc)) throw new Error('قيمة archive غير صحيحة: ' + arc);
  await ensureArchive(arc);
  const ep = BY_KEY.get(arc + ':' + Number(args.episode_id));
  if (!ep) throw new Error('لا توجد حلقة بالرقم ' + args.episode_id + ' في أرشيف ' + ARCHIVES[arc].label);
  const max = Math.min(Math.max(args.max_segments || 80, 1), 400);
  let start = 0, end = Infinity;
  if (args.around_sec != null) {
    const w = args.window != null ? args.window : 120;
    start = args.around_sec - w; end = args.around_sec + w;
  } else {
    if (args.start_sec != null) start = args.start_sec;
    if (args.end_sec != null) end = args.end_sec;
  }
  const inRange = ep.segments.filter(s => s.sec >= start && s.sec <= end);
  const page = inRange.slice(0, max);
  const next = inRange.length > max ? inRange[max].sec : null;
  return {
    ...arcInfo(ep),
    episode_id: ep.id, title: ep.title, date: ep.date, youtube: ep.url,
    total_segments_in_episode: ep.segments.length,
    returned: page.length,
    next_start_sec: next,
    segments: page.map(s => ({ timestamp: fmtTs(s.sec), sec: s.sec, text: segText(s), youtube: link(ep, s.sec) })),
  };
}

// الفهرس يُبنى من catalog.json وحده، فلا ينتظر تحميل النصوص
async function listEpisodes(args) {
  await ensureCatalog();
  const arcs = arcList(args.archive);
  const tq = args.title_query ? normAr(args.title_query) : '';
  const from = dateKey(args.date_from), to = dateKey(args.date_to);
  let list = [];
  for (const arc of arcs) {
    for (const [n, title, date, vid, segs] of CATALOG.archives[arc].eps) {
      const dk = dateKey(date);
      if ((from && dk < from) || (to && dk > to)) continue;
      if (tq && !normAr(title).includes(tq)) continue;
      list.push({ arc, n, title, date, dk, vid, segs });
    }
  }
  if (args.sort === 'oldest') list.sort((a, b) => a.dk - b.dk || a.n - b.n);
  else if (args.sort === 'id') list.sort((a, b) => a.arc.localeCompare(b.arc) || a.n - b.n);
  else list.sort((a, b) => b.dk - a.dk || b.n - a.n);
  const limit = Math.min(Math.max(args.limit || 50, 1), 500);
  const offset = Math.max(args.offset || 0, 0);
  const page = list.slice(offset, offset + limit);
  return {
    total: list.length, returned: page.length, offset,
    next_offset: offset + page.length < list.length ? offset + page.length : null,
    episodes: page.map(e => ({
      archive: e.arc, archive_label: CATALOG.archives[e.arc].label,
      episode_id: e.n, title: e.title, date: e.date, segments: e.segs,
      youtube: e.vid ? 'https://www.youtube.com/watch?v=' + e.vid : null,
    })),
  };
}

async function stats(args = {}) {
  await ensureCatalog();
  const out = { data_version: CATALOG.version, archives: [] };
  for (const arc of (args.archive && args.archive !== 'all' ? arcList(args.archive) : ARC_KEYS)) {
    const c = CATALOG.archives[arc];
    if (!c) continue;
    const eps = c.eps.slice().sort((x, y) => dateKey(x[2]) - dateKey(y[2]) || x[0] - y[0]);
    out.archives.push({
      archive: arc, label: c.label, name: c.name,
      episodes: c.count, segments: c.segments,
      loaded: !!(ARCHIVES[arc] && ARCHIVES[arc].ready),
      oldest: { episode_id: eps[0][0], title: eps[0][1], date: eps[0][2] },
      newest: { episode_id: eps.at(-1)[0], title: eps.at(-1)[1], date: eps.at(-1)[2] },
    });
  }
  return out;
}

// ==================== رابط مستقل لكل أرشيف ====================
// /mcp/<الرمز>/m  أو /a أو /k  (أو /mcp/m ... بلا رمز): خادم خاص بأرشيف واحد،
// أدواته بلا خيار archive، واسمه وتعليماته باسم ذلك الأرشيف. الرابط /mcp/<الرمز> الجامع باقٍ كما هو.
const ARC_ALIAS = { m: 'm', musaylima: 'm', a: 'a', asid: 'a', k: 'k', kullab: 'k' };
const ARC_META = {
  m: { slug: 'musaylima', label: 'مسيلمة', who: 'مسيلمة العشاب (الدكتور محمد فائد)' },
  a: { slug: 'asid', label: 'عصيد', who: 'أحمد عصيد' },
  k: { slug: 'kullab', label: 'كُلاب', who: 'عبد الخالق كُلاب' },
};
const LOCKED = {};
function lockedView(arc) {
  if (LOCKED[arc]) return LOCKED[arc];
  const M = ARC_META[arc];
  const tools = TOOLS.map(t => {
    const props = { ...t.inputSchema.properties };
    delete props.archive;
    let d = t.description
      .replace(/ثلاثة أرشيفات:[^؛]*؛ اختر بـ archive\. /, '')
      .replace('أعطِ archive وepisode_id', 'أعطِ episode_id')
      .replace(/لكل أرشيف \(مسيلمة، عصيد، كُلاب\)/, 'للأرشيف');
    return { ...t, description: 'أرشيف ' + M.label + ' (' + M.who + '): ' + d, inputSchema: { ...t.inputSchema, properties: props } };
  });
  return LOCKED[arc] = {
    arc, tools,
    info: { name: M.slug + '-archive', title: 'أرشيف ' + M.label, version: SERVER_INFO.version },
    instructions:
      'أرشيف ' + M.label + ': تفريغات نصية آلية لحلقات يوتيوب ' + M.who + ' مع التوقيتات. ' +
      'ابدأ بـ search_transcripts، ثم اقرأ السياق بـ get_transcript (around_sec) قبل نسبة كلام إليه. ' +
      'انقل النص كما ورد في التفريغ، وأرفق مع كل استشهاد عنوان الحلقة وتاريخها ورابط يوتيوب بالتوقيت. لا تنسب إليه ما لم يرد في نتائج الأدوات.',
  };
}

const HANDLERS = { search_transcripts: searchTranscripts, get_transcript: getTranscript, list_episodes: listEpisodes, archive_stats: stats };

// ==================== بروتوكول MCP (JSON-RPC 2.0) ====================
const INSTRUCTIONS =
  'أرشيف تفريغات نصية آلية لحلقات يوتيوب مع التوقيتات، في ثلاثة أرشيفات: ' +
  'مسيلمة (مسيلمة العشاب، أكثر من 2500 حلقة، وهو الافتراضي)، وعصيد (أحمد عصيد)، وكُلاب (عبد الخالق كُلاب). ' +
  'ابدأ بـ search_transcripts (واختر archive إن سأل المستخدم عن غير مسيلمة، أو all للثلاثة)، ثم اقرأ السياق بـ get_transcript (بنفس archive وepisode_id) قبل نسبة كلام إلى أحد. ' +
  'انقل النص كما ورد في التفريغ، وأرفق مع كل استشهاد عنوان الحلقة وتاريخها ورابط يوتيوب بالتوقيت. لا تنسب إلى أحد ما لم يرد في نتائج الأدوات.';

async function handle(msg, lock = null) {
  const view = lock ? lockedView(lock) : null;
  const { id, method, params = {} } = msg;
  const isNotification = id === undefined || id === null;
  const ok = result => ({ jsonrpc: '2.0', id, result });
  const err = (code, message) => ({ jsonrpc: '2.0', id: id ?? null, error: { code, message } });

  try {
    switch (method) {
      case 'initialize': {
        preload(); // ابدأ التحميل مبكرًا
        const v = SUPPORTED_PROTOCOLS.includes(params.protocolVersion) ? params.protocolVersion : SUPPORTED_PROTOCOLS[0];
        return ok({ protocolVersion: v, capabilities: { tools: { listChanged: false } }, serverInfo: view ? view.info : SERVER_INFO, instructions: view ? view.instructions : INSTRUCTIONS });
      }
      case 'ping': return ok({});
      case 'tools/list': return ok({ tools: view ? view.tools : TOOLS });
      case 'tools/call': {
        const fn = HANDLERS[params.name];
        if (!fn) return err(-32602, 'أداة غير معروفة: ' + params.name);
        try {
          maybeRefresh();
          if (refreshing) await refreshing; // إن بدأ تحديث للبيانات فانتظره لتأتي النتيجة من أحدث نسخة
          const args = { ...(params.arguments || {}) };
          if (view) args.archive = view.arc; // الرابط الخاص بأرشيف لا يرى غيره
          const data = await fn(args);
          return ok({ content: [{ type: 'text', text: JSON.stringify(data, null, 1) }], structuredContent: data, isError: false });
        } catch (e) {
          return ok({ content: [{ type: 'text', text: 'خطأ: ' + e.message }], isError: true });
        }
      }
      case 'resources/list': return ok({ resources: [] });
      case 'prompts/list': return ok({ prompts: [] });
      default:
        if (isNotification) return null; // notifications/initialized وغيرها
        return err(-32601, 'Method not found: ' + method);
    }
  } catch (e) {
    return isNotification ? null : err(-32603, e.message);
  }
}

async function handleBody(body, lock = null) {
  if (Array.isArray(body)) {
    const out = (await Promise.all(body.map(m => handle(m, lock)))).filter(Boolean);
    return out.length ? out : null;
  }
  return handle(body, lock);
}

// ==================== stdio ====================
function runStdio() {
  // node server.js --stdio --archive=a  ← أرشيف واحد فقط
  const opt = (process.argv.find(x => x.startsWith('--archive=')) || '').split('=')[1];
  const lock = opt ? ARC_ALIAS[opt.toLowerCase()] : null;
  if (opt && !lock) { log('قيمة --archive غير صحيحة: ' + opt); process.exit(1); }
  let buf = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', async chunk => {
    buf += chunk;
    let nl;
    while ((nl = buf.indexOf('\n')) !== -1) {
      const line = buf.slice(0, nl).trim();
      buf = buf.slice(nl + 1);
      if (!line) continue;
      let msg;
      try { msg = JSON.parse(line); } catch { process.stdout.write(JSON.stringify({ jsonrpc: '2.0', id: null, error: { code: -32700, message: 'Parse error' } }) + '\n'); continue; }
      const res = await handleBody(msg, lock);
      if (res) process.stdout.write(JSON.stringify(res) + '\n');
    }
  });
  log('stdio mode');
}

// ==================== HTTP (Streamable HTTP) ====================
function runHttp() {
  const PORT = +process.env.PORT || 8787;
  const TOKENS = new Set((process.env.MCP_TOKEN || '').split(',').map(t => t.trim()).filter(Boolean));
  const TOKEN = TOKENS.size > 0;
  const cors = {
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Methods': 'GET, POST, DELETE, OPTIONS',
    'Access-Control-Allow-Headers': 'Content-Type, Authorization, Mcp-Session-Id, Mcp-Protocol-Version',
    'Access-Control-Expose-Headers': 'Mcp-Session-Id',
  };
  const send = (res, code, obj, extra = {}) => {
    res.writeHead(code, { ...cors, 'Content-Type': 'application/json; charset=utf-8', ...extra });
    res.end(obj === undefined ? '' : JSON.stringify(obj));
  };

  http.createServer((req, res) => {
    const url = new URL(req.url, 'http://x');
    if (req.method === 'OPTIONS') { res.writeHead(204, cors); return res.end(); }
    if (url.pathname === '/' || url.pathname === '/health') {
      return send(res, 200, { ok: true, server: SERVER_INFO, data_version: CATALOG ? CATALOG.version : null, archives_loaded: Object.values(ARCHIVES).filter(a => a.ready).map(a => a.key), mcp_endpoint: TOKEN ? '/mcp/<token>' : '/mcp', per_archive: ['m', 'a', 'k'].map(a => (TOKEN ? '/mcp/<token>/' : '/mcp/') + a) });
    }
    const parts = url.pathname.split('/').filter(Boolean);
    if (parts[0] !== 'mcp') return send(res, 404, { error: 'not found' });
    const rest = parts.slice(1);
    if (TOKEN) {
      const bearer = (req.headers.authorization || '').replace(/^Bearer\s+/i, '');
      if (TOKENS.has(rest[0])) rest.shift();
      else if (!TOKENS.has(bearer)) return send(res, 401, { error: 'unauthorized' });
    }
    // ما بقي بعد الرمز: لا شيء = الجامع، أو m/a/k (أو musaylima/asid/kullab) = أرشيف واحد
    let lock = null;
    if (rest.length) {
      lock = ARC_ALIAS[rest[0].toLowerCase()];
      if (!lock || rest.length > 1) return send(res, 404, { error: 'not found' });
    }
    if (req.method === 'GET') return send(res, 405, { error: 'SSE stream not offered; use POST' }, { Allow: 'POST' });
    if (req.method === 'DELETE') return send(res, 200, {});
    if (req.method !== 'POST') return send(res, 405, { error: 'method not allowed' });

    let raw = '';
    req.setEncoding('utf8');
    req.on('data', c => { raw += c; if (raw.length > 1e6) req.destroy(); });
    req.on('end', async () => {
      let body;
      try { body = JSON.parse(raw); } catch { return send(res, 400, { jsonrpc: '2.0', id: null, error: { code: -32700, message: 'Parse error' } }); }
      const out = await handleBody(body, lock);
      if (!out) { res.writeHead(202, cors); return res.end(); }
      send(res, 200, out);
    });
  }).listen(PORT, () => {
    log(`HTTP on :${PORT}  →  POST /mcp${TOKEN ? '/<token>' : ''}`);
    preload();
  });
}

STDIO ? runStdio() : runHttp();
