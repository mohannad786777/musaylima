// Search Web Worker – sucht im Hintergrund, getrennt nach Archiv (m = مسيلمة, a = عصيد, k = كُلاب)
// Daten kommen teilweise (je Teildatei) per 'ADD'; Normalisierung (Hamza/Ta marbuta) einmalig vorab.

const ARCHIVES = { m: [], a: [], k: [] };

self.onmessage = function (e) {
  const { type, data } = e.data;
  if (type === 'ADD') {
    const list = ARCHIVES[data.arc] || (ARCHIVES[data.arc] = []);
    for (const ep of data.episodes) {
      list.push({
        id: ep.id, n: ep.n, title: ep.title, titleNorm: normAr(ep.title), date: ep.date, url: ep.url,
        segments: ep.s.map(([sec, txt]) => ({ sec, txt, txtNorm: normAr(txt) }))
      });
    }
  } else if (type === 'SEARCH') {
    self.postMessage({ type: 'SEARCH_RESULTS', data: performSearch(data.query, data.smartMode, data.arc || 'm') });
  }
};

// Arabische Text-Normalisierung (identisch zur Seite)
function normAr(s) {
  if (!s) return '';
  return s
    .replace(/[ً-ٰٟـ​-‏﻿]/g, '')
    .replace(/[أإآٱ]/g, 'ا')
    .replace(/[ؤئ]/g, 'ء')
    .replace(/ة/g, 'ه')
    .replace(/ى/g, 'ي')
    .toLowerCase();
}

function fmtSec(sec) {
  const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
  return [h, m, s].map(n => String(n).padStart(2, '0')).join(':');
}

function performSearch(query, smartMode, arc) {
  if (!query || query.length < 2) return { results: [], totalHits: 0, totalEpisodes: 0, searchTime: 0 };
  const startTime = performance.now();
  const results = [];
  const normQ = normAr(query);
  let totalHits = 0;

  for (const ep of (ARCHIVES[arc] || [])) {
    let hits = 0;
    const snippets = [];
    let firstMatchSec = -1;
    for (const seg of ep.segments) {
      let c = 0;
      if (smartMode) { if (seg.txtNorm.includes(normQ)) c = seg.txtNorm.split(normQ).length - 1; }
      else if (seg.txt.includes(query)) c = seg.txt.split(query).length - 1;
      if (c) {
        hits += c;
        if (firstMatchSec < 0) firstMatchSec = seg.sec;
        if (snippets.length < 3) snippets.push({ ts: fmtSec(seg.sec), sec: seg.sec, text: seg.txt.substring(0, 200) });
      }
    }
    if (smartMode ? ep.titleNorm.includes(normQ) : ep.title.includes(query)) hits++;
    if (hits > 0) {
      totalHits += hits;
      results.push({ id: ep.id, n: ep.n, title: ep.title, date: ep.date, url: ep.url, hits, snippets, firstMatchSec: Math.max(0, firstMatchSec) });
    }
  }
  results.sort((a, b) => b.hits - a.hits || b.n - a.n);
  const endTime = performance.now();
  return { results: results.slice(0, 50), totalHits, totalEpisodes: results.length, searchTime: endTime - startTime };
}
