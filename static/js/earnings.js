/* ═══════════════════════════════════════════════════════════════
   earnings.js — 실적발표 탭
   ═══════════════════════════════════════════════════════════════ */

let _earnPeriod  = 'week';
let _earnInited  = false;
let _earnData    = [];
let _earnKrData  = null;

// ── 12-10 Gemini 실적 중요 종목 (⭐ 내 종목 · 🔥 대형주) ─────────────────────
const _EARN_KEY_LS        = 'ERK';
const _EARN_US_MAJOR_CAP  = 200; // 미국 시가총액 $200B 이상 (API market_cap 단위: $B)
const _EARN_KR_MAJOR_RANK = 30;  // 국내 시총 상위 30위 (일반 종목 기준)

let _earnKeyOnly    = false;
let _earnPaperCodes = new Set();
let _earnPaperLoaded = false;
let _earnKrTop30    = null;
let _earnKrTop30Src = null;
let _earnLastMySig  = '';

function _loadEarnKeyOnly() {
  try { return localStorage.getItem(_EARN_KEY_LS) === '1'; } catch { return false; }
}
function _saveEarnKeyOnly(on) {
  try { localStorage.setItem(_EARN_KEY_LS, on ? '1' : '0'); } catch {}
}

function _normEarnTicker(tk) {
  const full = String(tk || '').trim().toUpperCase();
  const m = /^(\d{6})(?:\.(KS|KQ))?$/.exec(full);
  return { full, code: m ? m[1] : '' };
}

// 관심종목·포트폴리오(localStorage 읽기만)·모의투자 보유 종목 조회 맵
function _getMyEarnMap() {
  const byFull = new Map();
  const byCode = new Map();
  const mark = (tk, field) => {
    const { full, code } = _normEarnTicker(tk);
    if (!full) return;
    const put = (map, k) => {
      if (!k) return;
      let v = map.get(k);
      if (!v) { v = { watch: false, hold: false }; map.set(k, v); }
      v[field] = true;
    };
    put(byFull, full);
    if (code) put(byCode, code);
  };

  let wlRaw = '', ptRaw = '';
  try {
    wlRaw = localStorage.getItem('stockview_watchlist') || '';
    const wl = JSON.parse(wlRaw || '[]');
    if (Array.isArray(wl)) wl.forEach(t => mark(t, 'watch'));
  } catch {}
  try {
    ptRaw = localStorage.getItem('stockview_portfolio') || '';
    const pt = JSON.parse(ptRaw || '{}');
    if (pt && typeof pt === 'object' && !Array.isArray(pt)) {
      Object.keys(pt).forEach(t => {
        const h = pt[t];
        if (!h || h.qty == null || Number(h.qty) > 0) mark(t, 'hold');
      });
    }
  } catch {}

  // 모의투자 보유 종목 (이미 불러온 전역 상태 + 자체 조회 결과)
  const paperPos = (_earnPaperLoaded ? [] : (
    (typeof _pp !== 'undefined' && _pp && _pp.state && _pp.state.positions) ||
    (typeof _bf !== 'undefined' && _bf && _bf.paper && _bf.paper.positions) || []
  ));
  paperPos.forEach(p => { if (p && p.code && !(Number(p.qty) <= 0)) mark(p.code, 'hold'); });
  _earnPaperCodes.forEach(code => mark(code, 'hold'));

  _earnLastMySig = `${wlRaw}|${ptRaw}|${[..._earnPaperCodes].sort().join(',')}`;

  return {
    lookup(tk) {
      const { full, code } = _normEarnTicker(tk);
      const a = byFull.get(full);
      const b = code ? byCode.get(code) : null;
      if (!a && !b) return null;
      return {
        watch: Boolean((a && a.watch) || (b && b.watch)),
        hold:  Boolean((a && a.hold)  || (b && b.hold)),
      };
    },
  };
}

function _getKrTop30Set() {
  const src = window._krStocks || [];
  if (_earnKrTop30Src === src && _earnKrTop30) return _earnKrTop30;
  const stocks = src
    .filter(s => s && s.kind === 'stock' && Number(s.market_cap) > 0)
    .sort((a, b) => (Number(b.market_cap) || 0) - (Number(a.market_cap) || 0))
    .slice(0, _EARN_KR_MAJOR_RANK);
  const set = new Set();
  stocks.forEach(s => {
    const { full, code } = _normEarnTicker(s.ticker || s.code);
    if (full) set.add(full);
    if (code) set.add(code);
  });
  _earnKrTop30 = set;
  _earnKrTop30Src = src;
  return set;
}

function _classifyEarnItem(tk, marketCap, isKr, myMap, krTop30) {
  const my = myMap ? myMap.lookup(tk) : null;
  if (my && (my.hold || my.watch)) {
    const label = my.hold && my.watch ? '보유·관심' : my.hold ? '보유' : '관심';
    return { tier: 0, kind: 'mine', icon: '⭐', label };
  }
  if (isKr) {
    if (krTop30 && krTop30.size) {
      const { full, code } = _normEarnTicker(tk);
      if (krTop30.has(full) || (code && krTop30.has(code))) {
        return { tier: 1, kind: 'major', icon: '🔥', label: '대형' };
      }
    }
  } else {
    const cap = Number(marketCap) || Number((_earnStock(tk) || {}).market_cap) || 0;
    if (cap >= _EARN_US_MAJOR_CAP) {
      return { tier: 1, kind: 'major', icon: '🔥', label: '대형' };
    }
  }
  return { tier: 2, kind: null, icon: '', label: '' };
}

async function _ensureKrStocksLoaded() {
  if (window._krStocks && window._krStocks.length) return;
  try {
    const kr = await api('/api/kr-stocks');
    if (Array.isArray(kr) && kr.length) window._krStocks = kr;
  } catch (e) {
    console.warn('earnings: kr-stocks load failed', e);
  }
}

async function _ensurePaperLoaded(force) {
  if (document.body.classList.contains('sv-guest')) return;
  if (_earnPaperLoaded && !force) return;
  try {
    const st = await api('/api/paper/state');
    const next = new Set();
    ((st && st.positions) || []).forEach(p => {
      if (p && p.code && !(Number(p.qty) <= 0)) next.add(String(p.code).trim());
    });
    _earnPaperCodes = next;
    _earnPaperLoaded = true;
  } catch {
    // 모의투자 비활성/권한 없음 시 조용히 무시
  }
}

function _syncKeyFilterBtn() {
  const btn = document.getElementById('earn-filter-key-btn');
  if (!btn) return;
  btn.classList.toggle('active', _earnKeyOnly);
  btn.setAttribute('aria-pressed', _earnKeyOnly ? 'true' : 'false');
}

function _ensureKeyFilterBtn() {
  const bar = document.querySelector('#view-earnings .earnings-filter-bar');
  if (!bar) return;
  let btn = document.getElementById('earn-filter-key-btn');
  if (!btn) {
    btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'earn-filter-key-btn';
    btn.className = 'earn-key-toggle';
    btn.textContent = '⭐ 중요 종목만';
    btn.title = '내 종목(관심·보유)과 시장 영향 큰 대형주만 보기';
    btn.addEventListener('click', () => {
      _earnKeyOnly = !_earnKeyOnly;
      _saveEarnKeyOnly(_earnKeyOnly);
      _syncKeyFilterBtn();
      if (_earnMkt === 'kr') renderKrEarnings();
      else renderEarnings();
    });
    bar.insertBefore(btn, bar.firstChild);
  }
  _syncKeyFilterBtn();
}

function _updateFilterBarVisibility() {
  const bar = document.querySelector('#view-earnings .earnings-filter-bar');
  if (bar) bar.style.display = '';
  ['earn-filter-sector', 'earn-filter-cap'].forEach(id => {
    const el = document.getElementById(id);
    if (el) el.style.display = _earnMkt === 'kr' ? 'none' : '';
  });
}

function _formatChipDate(dateStr) {
  if (!dateStr || dateStr.length < 10) return dateStr || '';
  const d = new Date(dateStr + 'T00:00:00');
  const dow = isNaN(d.getTime()) ? '' : `(${'일월화수목금토'[d.getDay()]})`;
  return `${dateStr.slice(5)}${dow}`;
}

function _shortEarnTime(t) {
  if (t === 'Before Open') return '장전';
  if (t === 'After Close') return '장후';
  return '';
}

function _keyCountsHtml(mineCnt, majorCnt) {
  const parts = [];
  if (mineCnt > 0) parts.push(`<span class="earn-cnt-mine">⭐ ${mineCnt}</span>`);
  if (majorCnt > 0) parts.push(`<span class="earn-cnt-major">🔥 ${majorCnt}</span>`);
  if (!parts.length) return '';
  return `<span class="earn-date-key-counts">${parts.join('<span class="earn-cnt-dot"> · </span>')}</span>`;
}

function _keyBadgeHtml(info) {
  if (!info || info.tier >= 2) return '';
  return `<span class="earn-key-badge ${info.kind}">${info.icon} ${_escHtml(info.label)}</span>`;
}

function _renderKeySummaryBar(chips) {
  if (!chips || !chips.length) return '';
  const chipHtml = chips.map(c => {
    const dt = _formatChipDate(c.date) + (c.timeTag ? ` ${c.timeTag}` : '');
    const title = `${dt} ${c.icon}${c.name} (${c.label}) — 누르면 해당 날짜로 이동`;
    return `<button type="button" class="earn-key-chip ${c.kind}" data-scroll-id="${_escHtml(c.scrollId)}" title="${_escHtml(title)}">` +
      `<span class="earn-chip-dt">${_escHtml(dt)}</span>` +
      `<span class="earn-chip-nm">${c.icon}${_escHtml(c.name)}</span>` +
      `</button>`;
  }).join('');
  return `<div class="earn-key-bar" role="region" aria-label="이번 기간 중요 실적">` +
    `<span class="earn-key-bar-label">이번 기간 중요 실적</span>` +
    `<div class="earn-key-chips">${chipHtml}</div>` +
    `</div>`;
}

function _bindKeySummaryClicks(content) {
  if (!content) return;
  content.querySelectorAll('.earn-key-chip[data-scroll-id]').forEach(btn => {
    btn.addEventListener('click', () => {
      const target = document.getElementById(btn.dataset.scrollId);
      if (!target) return;
      target.scrollIntoView({ behavior: 'smooth', block: 'start' });
      target.classList.remove('earn-date-flash');
      void target.offsetWidth;
      target.classList.add('earn-date-flash');
      setTimeout(() => target.classList.remove('earn-date-flash'), 1400);
    });
  });
  const resetBtn = content.querySelector('.earn-key-reset-btn');
  if (resetBtn) {
    resetBtn.addEventListener('click', () => {
      _earnKeyOnly = false;
      _saveEarnKeyOnly(false);
      _syncKeyFilterBtn();
      if (_earnMkt === 'kr') renderKrEarnings();
      else renderEarnings();
    });
  }
}

function _watchEarningsViewActive() {
  const view = document.getElementById('view-earnings');
  if (!view || view._earnObsBound) return;
  view._earnObsBound = true;
  const obs = new MutationObserver(() => {
    if (!view.classList.contains('active')) return;
    const prev = _earnLastMySig;
    _getMyEarnMap();
    if (_earnLastMySig !== prev) {
      if (_earnMkt === 'kr') renderKrEarnings();
      else renderEarnings();
    }
  });
  obs.observe(view, { attributes: true, attributeFilter: ['class'] });
}

async function initEarnings() {
  if (_earnInited) {
    _ensureKeyFilterBtn();
    _updateFilterBarVisibility();
    if (_earnMkt === 'kr') {
      if (_earnKrData) renderKrEarnings();
      else loadKrEarnings();
    } else {
      renderEarnings();
    }
    return;
  }
  _earnInited = true;
  _earnKeyOnly = _loadEarnKeyOnly();
  _ensureKeyFilterBtn();
  _updateFilterBarVisibility();
  _watchEarningsViewActive();

  document.querySelectorAll('.earn-period-btn[data-period]').forEach(btn => {   // 시장 전환 버튼(data-mkt)과 구분 (11-25)
    btn.addEventListener('click', () => {
      document.querySelectorAll('.earn-period-btn[data-period]').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      _earnPeriod = btn.dataset.period;
      loadEarnings();
    });
  });

  ['earn-filter-sector', 'earn-filter-cap'].forEach(id => {
    document.getElementById(id)?.addEventListener('change', renderEarnings);
  });

  await Promise.all([loadEarnings(), _ensureScStocksLoaded(), _ensurePaperLoaded()]);
  _populateEarnSectorFilter();
  // 초기 진입 시 서버 동기화(_udSync)가 직후에 끝나 localStorage가 바뀌었으면 한 번 반영
  setTimeout(() => {
    if (!document.getElementById('view-earnings')?.classList.contains('active')) return;
    const prev = _earnLastMySig;
    _getMyEarnMap();
    if (_earnLastMySig !== prev) {
      if (_earnMkt === 'kr') renderKrEarnings();
      else renderEarnings();
    }
  }, 900);
}

// 섹터 옵션은 실제 종목 데이터의 섹터 값으로 만든다 (예전 고정 목록의 Communication·Materials는
// 데이터에 없는 값이라 고르면 0건이었음 — 종목검색 3단계와 같은 문제)
function _populateEarnSectorFilter() {
  const sel = document.getElementById('earn-filter-sector');
  const secs = [...new Set((window._scStocks || []).map(s => s.sector).filter(Boolean))];
  if (!sel || !secs.length) return;
  const cur = sel.value;
  secs.sort((a, b) => koSector(a).localeCompare(koSector(b), 'ko'));
  sel.innerHTML = '<option value="all">전체 섹터</option>' +
    secs.map(v => `<option value="${v}"${v === cur ? ' selected' : ''}>${koSector(v)}</option>`).join('');
}

// 업종 필터가 window._scStocks(스크리너 탭 방문 시에만 채워짐)에 의존하므로,
// 스크리너를 거치지 않고 Earnings에 바로 들어온 경우를 위해 직접 로드
async function _ensureScStocksLoaded() {
  if (window._scStocks && window._scStocks.length) return;
  try {
    window._scStocks = await api('/api/stocks');
    if (_earnMkt === 'us') renderEarnings();
  } catch (e) {
    console.warn('earnings: sector data load failed', e);
  }
}

// 티커 → 종목 행 (1,600여 건 × 5,000종목 find 반복을 피하려고 Map으로 한 번 만든다)
let _earnStockMap = null, _earnStockSrc = null;
function _earnStock(symbol) {
  const src = window._scStocks || [];
  if (_earnStockSrc !== src) { _earnStockMap = new Map(src.map(s => [s.ticker, s])); _earnStockSrc = src; }
  return _earnStockMap.get(symbol) || null;
}

function _getEarnSector(symbol) {
  const s = _earnStock(symbol);
  return s ? s.sector : null;
}

// 🇰🇷 국내 (11-25) — DART 잠정실적(최근 7·30일)과 IR(기업설명회) 공시
let _earnMkt = 'us';
function _bindEarnMkt() {
  _ensureKeyFilterBtn();
  document.querySelectorAll('#earn-mkt-bar button').forEach(b => {
    if (b._bound) return;
    b._bound = true;
    b.onclick = () => {
      document.querySelectorAll('#earn-mkt-bar button').forEach(x => x.classList.toggle('active', x === b));
      _earnMkt = b.dataset.mkt;
      _updateFilterBarVisibility();
      document.querySelectorAll('.earn-period-btn[data-period]').forEach(x => {
        x.style.display = _earnMkt === 'kr' && x.dataset.period === 'next_week' ? 'none' : '';
      });
      loadEarnings();
    };
  });
}

function _krIrRowHtml(r, info) {
  const t = (typeof _DART_TONE !== 'undefined' && _DART_TONE[r.tone]) || ['', ''];
  const rowCls = info.tier === 0 ? ' earn-row-mine' : info.tier === 1 ? ' earn-row-major' : '';
  return `<div class="dart-row${rowCls}" onclick="window.open('${_escHtml(r.url)}','_blank')" title="DART 원문 보기">
    <span class="br-op ${t[1]}">${t[0]}</span>
    <span class="br-stock" onclick="event.stopPropagation();navigateToChart('${_escHtml(r.tk)}')">${_escHtml(r.name || r.corp)}</span>${_keyBadgeHtml(info)}
    <span class="dart-title">${_escHtml(r.title)}</span><span class="dart-day">${r.day.slice(5).replace('-', '/')}</span></div>`;
}

async function loadKrEarnings() {
  const content = document.getElementById('earnings-content');
  const days = _earnPeriod === 'today' ? 1 : 7;
  content.innerHTML = '<div class="loading-msg">국내 잠정실적을 불러오는 중…</div>';
  let pre = [], ir = [];
  try {
    [pre, ir] = await Promise.all([
      api(`/api/dart-feed?days=${days}&kind=prelim`),
      api(`/api/dart-feed?days=14&kind=ir`),
      _ensureKrStocksLoaded(),
      _ensurePaperLoaded(),
    ]);
  } catch {}
  const rows = (pre || []).filter(r => krHasNum(r.data));   // 금액이 비어 있는 월간 수주 보고 등은 뺌
  _earnKrData = { days, prelim: rows, ir: ir || [] };
  if (_earnMkt === 'kr') renderKrEarnings();
}

function renderKrEarnings() {
  const content = document.getElementById('earnings-content');
  if (!content || !_earnKrData) return;

  const { days, prelim, ir } = _earnKrData;
  const myMap = _getMyEarnMap();
  const krTop30 = _getKrTop30Set();

  const preTagged = prelim.map((r, idx) => ({
    r, idx, info: _classifyEarnItem(r.tk, null, true, myMap, krTop30),
  }));
  const irTagged = ir.map((r, idx) => ({
    r, idx, info: _classifyEarnItem(r.tk, null, true, myMap, krTop30),
  }));

  // 맨 위 한 줄 요약 칸 칩 (날짜 오름차순, 같은 날짜는 ⭐ → 🔥, 잠정 → IR)
  const chipSeen = new Set();
  const chips = [];
  const pushChip = (entry, timeTag, scrollPrefix) => {
    if (entry.info.tier >= 2) return;
    const key = `${entry.r.day}|${timeTag}|${entry.r.tk || entry.r.corp}`;
    if (chipSeen.has(key)) return;
    chipSeen.add(key);
    chips.push({
      date: entry.r.day,
      timeTag,
      icon: entry.info.icon,
      kind: entry.info.kind,
      label: entry.info.label,
      tier: entry.info.tier,
      ord: timeTag === '잠정' ? 0 : 1,
      name: entry.r.name || entry.r.corp || entry.r.tk,
      scrollId: `${scrollPrefix}-${entry.r.day}`,
    });
  };
  preTagged.forEach(e => pushChip(e, '잠정', 'earn-kr-pre'));
  irTagged.forEach(e => pushChip(e, 'IR', 'earn-kr-date'));
  chips.sort((a, b) => a.date.localeCompare(b.date) || a.tier - b.tier || a.ord - b.ord);

  // 필터: 중요 종목만 켜짐이면 tier < 2만 남김
  const preShow = _earnKeyOnly ? preTagged.filter(e => e.info.tier < 2) : preTagged;

  // 잠정실적 정렬: 날짜 내림차순, 같은 날짜 안에서는 ⭐ → 🔥 → 기존 순서
  const preSorted = [...preShow].sort((a, b) =>
    b.r.day.localeCompare(a.r.day) || a.info.tier - b.info.tier || a.idx - b.idx
  );

  // IR 표시 대상: 중요 종목만이면 전체 14일 중 tier < 2만, 기본이면 최근 날짜(최소 40건까지 날짜 단위로) + 이전 날짜의 중요 종목 유지
  let irShow;
  if (_earnKeyOnly) {
    irShow = irTagged.filter(e => e.info.tier < 2);
  } else {
    const byDayAll = new Map();
    irTagged.forEach(e => {
      if (!byDayAll.has(e.r.day)) byDayAll.set(e.r.day, []);
      byDayAll.get(e.r.day).push(e);
    });
    const allDays = [...byDayAll.keys()].sort((a, b) => b.localeCompare(a));
    irShow = [];
    let kept = 0;
    for (const day of allDays) {
      const list = byDayAll.get(day);
      if (kept < 40) {
        irShow.push(...list);
        kept += list.length;
      } else {
        list.forEach(e => { if (e.info.tier < 2) irShow.push(e); });
      }
    }
  }

  if (_earnKeyOnly && !preSorted.length && !irShow.length) {
    content.innerHTML = `<div class="loading-msg">이번 기간에 표시할 중요 국내 공시(내 종목·시총 상위 30위)가 없어요.<br><button type="button" class="earn-key-reset-btn">전체 종목 보기</button></div>`;
    _bindKeySummaryClicks(content);
    return;
  }

  // 잠정실적 카운트 & 테이블
  const preMine = preSorted.filter(e => e.info.tier === 0).length;
  const preMajor = preSorted.filter(e => e.info.tier === 1).length;
  const preSeenDay = new Set();
  const preRow = entry => {
    const { r, info } = entry;
    const d = r.data;
    const rowCls = info.tier === 0 ? 'earn-row-mine' : info.tier === 1 ? 'earn-row-major' : '';
    const anchorId = !preSeenDay.has(r.day) ? (preSeenDay.add(r.day), ` id="earn-kr-pre-${_escHtml(r.day)}"`) : '';
    return `<tr${anchorId}${rowCls ? ` class="${rowCls}"` : ''} onclick="window.open('${_escHtml(r.url)}','_blank')" style="cursor:pointer">
      <td>${r.day.slice(5).replace('-', '/')}</td>
      <td><span class="earn-ticker" data-ticker="${_escHtml(r.tk)}">${_escHtml(r.name || r.corp)}</span>${_keyBadgeHtml(info)}</td>
      <td>${_escHtml(d.period || '')}${d.consolidated ? '' : ' <small>별도</small>'}</td>
      <td class="num">${krAmt(d.sales?.cur)}</td><td class="num">${krYoy(d.sales) || '—'}</td>
      <td class="num">${krAmt(d.op?.cur)}</td><td class="num">${krYoy(d.op) || '—'}</td>
      <td class="num">${krAmt(d.net?.cur)}</td><td class="num">${krYoy(d.net) || '—'}</td></tr>`;
  };

  // IR 날짜별 묶음 + 각 날짜 안에서 ⭐ → 🔥 → 기존 순서
  const irByDay = {};
  irShow.forEach(e => {
    if (!irByDay[e.r.day]) irByDay[e.r.day] = [];
    irByDay[e.r.day].push(e);
  });
  const irDays = Object.keys(irByDay).sort((a, b) => b.localeCompare(a));
  const irMineTotal = irShow.filter(e => e.info.tier === 0).length;
  const irMajorTotal = irShow.filter(e => e.info.tier === 1).length;

  let irGroupsHtml = '';
  for (const day of irDays) {
    const items = irByDay[day].sort((a, b) => a.info.tier - b.info.tier || a.idx - b.idx);
    const mineCnt = items.filter(e => e.info.tier === 0).length;
    const majorCnt = items.filter(e => e.info.tier === 1).length;
    irGroupsHtml += `<div class="earn-kr-day-group" id="earn-kr-date-${_escHtml(day)}">
      <div class="earn-kr-day-head">${_formatDate(day)} <span class="earn-date-count">${items.length}개</span>${_keyCountsHtml(mineCnt, majorCnt)}</div>
      ${items.map(e => _krIrRowHtml(e.r, e.info)).join('')}
    </div>`;
  }

  const preEmptyMsg = _earnKeyOnly
    ? '이 기간에 중요한 잠정실적 공시가 없어요'
    : '이 기간에 잠정실적 공시가 없어요 (분기 실적 시즌: 1·4·7·10월 말~다음 달 중순)';
  const irEmptyMsg = _earnKeyOnly
    ? '최근 14일간 중요한 IR 공시가 없어요'
    : 'IR 공시가 없어요';

  content.innerHTML = `${_renderKeySummaryBar(chips)}
    <div class="earn-date-group"><div class="earn-date-header">🇰🇷 잠정실적 공시 · 최근 ${days}일 <span class="earn-date-count">${preSorted.length}개</span>${_keyCountsHtml(preMine, preMajor)}</div>
    ${preSorted.length ? `<div class="earn-table-wrap"><table class="earn-table"><thead><tr><th>공시</th><th>종목</th><th>기간</th><th class="num">매출</th><th class="num">전년 대비</th><th class="num">영업이익</th><th class="num">전년 대비</th><th class="num">순이익</th><th class="num">전년 대비</th></tr></thead>
      <tbody>${preSorted.map(preRow).join('')}</tbody></table></div>` : `<div class="loading-msg">${preEmptyMsg}</div>`}</div>
    <div class="earn-date-group"><div class="earn-date-header">📣 기업설명회(IR) 공시 · 최근 14일 <span class="earn-date-count">${_earnKeyOnly ? irShow.length : ir.length}개</span>${_keyCountsHtml(irMineTotal, irMajorTotal)}</div>
      ${irDays.length ? irGroupsHtml : `<div class="loading-msg">${irEmptyMsg}</div>`}</div>
    <div class="er-note">DART(금융감독원) 영업(잠정)실적 공시 · 전년 대비는 공시에 적힌 전년 같은 기간 대비 · ⭐ 내 종목(관심·보유) · 🔥 국내 시총 상위 30위 · 행을 누르면 원문</div>`;

  content.querySelectorAll('.earn-ticker').forEach(el => el.addEventListener('click', e => { e.stopPropagation(); navigateToChart(el.dataset.ticker); }));
  _bindKeySummaryClicks(content);
}

async function loadEarnings() {
  _bindEarnMkt();
  _updateFilterBarVisibility();
  if (_earnMkt === 'kr') return loadKrEarnings();
  const content = document.getElementById('earnings-content');
  content.innerHTML = '<div class="loading-msg">불러오는 중…</div>';
  try {
    _earnData = await api(`/api/earnings?period=${_earnPeriod}`);
    if (_earnMkt === 'us') renderEarnings();
  } catch (e) {
    content.innerHTML = '<div class="loading-msg">데이터를 불러올 수 없습니다.</div>';
  }
}

function renderEarnings() {
  const content = document.getElementById('earnings-content');
  if (!content) return;
  if (!_earnData || _earnData.length === 0) {
    content.innerHTML = '<div class="loading-msg">이번 기간 실적 발표 일정이 없습니다.</div>';
    return;
  }

  const sectorF = document.getElementById('earn-filter-sector')?.value || 'all';
  const capF    = document.getElementById('earn-filter-cap')?.value || 'all';
  let filtered = _earnData;
  if (sectorF !== 'all') filtered = filtered.filter(item => _getEarnSector(item.symbol) === sectorF);
  if (capF !== 'all') filtered = filtered.filter(item => {
    const cap = item.market_cap;
    if (!cap) return false;
    if (capF === 'mega')  return cap >= 500;
    if (capF === 'large') return cap >= 100 && cap < 500;
    if (capF === 'mid')   return cap >= 10  && cap < 100;
    if (capF === 'small') return cap < 10;
    return true;
  });

  if (!filtered.length) {
    content.innerHTML = '<div class="loading-msg">필터 조건에 맞는 실적 발표 일정이 없습니다.</div>';
    return;
  }

  const myMap = _getMyEarnMap();
  const tagged = filtered.map((item, idx) => ({
    item,
    idx,
    info: _classifyEarnItem(item.symbol, item.market_cap, false, myMap, null),
  }));

  // 맨 위 「이번 기간 중요 실적」 요약 칩 (날짜순, 같은 날짜는 ⭐ → 🔥 → 시총 큰 순)
  const chips = tagged
    .filter(e => e.info.tier < 2)
    .sort((a, b) =>
      a.item.date.localeCompare(b.item.date) ||
      a.info.tier - b.info.tier ||
      (Number(b.item.market_cap) || 0) - (Number(a.item.market_cap) || 0) ||
      a.idx - b.idx
    )
    .map(e => {
      const ko = (_earnStock(e.item.symbol) || {}).name_ko;
      return {
        date: e.item.date,
        timeTag: _shortEarnTime(e.item.time),
        icon: e.info.icon,
        kind: e.info.kind,
        label: e.info.label,
        name: ko || e.item.symbol,
        scrollId: `earn-date-${e.item.date}`,
      };
    });

  const display = _earnKeyOnly ? tagged.filter(e => e.info.tier < 2) : tagged;
  if (!display.length) {
    content.innerHTML = '<div class="loading-msg">이번 기간에 표시할 중요 실적(내 종목·시총 $200B 이상)이 없습니다.<br><button type="button" class="earn-key-reset-btn">전체 종목 보기</button></div>';
    _bindKeySummaryClicks(content);
    return;
  }

  // 날짜별로 그룹핑
  const byDate = {};
  display.forEach(e => {
    const d = e.item.date;
    if (!byDate[d]) byDate[d] = [];
    byDate[d].push(e);
  });

  const dates = Object.keys(byDate).sort();

  let html = _renderKeySummaryBar(chips);
  for (const date of dates) {
    // 각 날짜 묶음 안에서 ⭐ → 🔥 → 나머지 기존 순서
    const entries = byDate[date].sort((a, b) => a.info.tier - b.info.tier || a.idx - b.idx);
    const mineCnt = entries.filter(e => e.info.tier === 0).length;
    const majorCnt = entries.filter(e => e.info.tier === 1).length;
    const dateLabel = _formatDate(date);
    html += `
      <div class="earn-date-group" id="earn-date-${_escHtml(date)}">
        <div class="earn-date-header">${dateLabel} <span class="earn-date-count">${entries.length}개</span>${_keyCountsHtml(mineCnt, majorCnt)}</div>
        <div class="earn-table-wrap">
          <table class="earn-table">
            <thead>
              <tr>
                <th>티커</th>
                <th>종목명</th>
                <th>발표 시점</th>
                <th class="num">예상 EPS</th>
                <th class="num">실제 EPS</th>
                <th class="num" title="실제 EPS가 예상보다 몇 % 높거나 낮은지">서프라이즈</th>
                <th class="num" title="발표 전 종가 → 발표 다음 거래일 종가 (시총 $10B 이상)">주가 반응</th>
                <th class="num">전년 EPS</th>
                <th class="num">시가총액</th>
                <th>회계 분기</th>
              </tr>
            </thead>
            <tbody>
              ${entries.map(e => _earnRow(e.item, e.info)).join('')}
            </tbody>
          </table>
        </div>
      </div>`;
  }
  content.innerHTML = html;

  // 티커 클릭 → 차트 이동
  content.querySelectorAll('.earn-ticker').forEach(el => {
    el.addEventListener('click', () => navigateToChart(el.dataset.ticker));
  });
  _bindKeySummaryClicks(content);
}

function _earnRow(r, info) {
  const timeClass = r.time === 'Before Open' ? 'earn-time-before'
                  : r.time === 'After Close'  ? 'earn-time-after'
                  : '';
  const cap = r.market_cap ? fmtCap(r.market_cap) : '—';
  const ko  = (_earnStock(r.symbol) || {}).name_ko;
  const rowCls = info && info.tier === 0 ? ' class="earn-row-mine"'
               : info && info.tier === 1 ? ' class="earn-row-major"'
               : '';
  return `
    <tr${rowCls}>
      <td><span class="earn-ticker" data-ticker="${_escHtml(r.symbol)}">${_escHtml(r.symbol)}</span>${_keyBadgeHtml(info)}</td>
      <td class="earn-name">${stockNameCell({ ticker: r.symbol, name: r.name, name_ko: ko })}</td>
      <td><span class="earn-time-badge ${timeClass}">${koEarnTime(r.time)}</span></td>
      <td class="num">${r.eps_forecast}</td>
      <td class="num">${r.eps_actual || '—'}</td>
      <td class="num">${r.surprise == null ? '—' : `<span class="${r.surprise > 0 ? 'up' : r.surprise < 0 ? 'down' : ''}">${r.surprise > 0 ? '+' : ''}${(+r.surprise).toFixed(1)}%</span>`}</td>
      <td class="num">${r.r1 == null ? '—' : `<b class="${r.r1 > 0 ? 'up' : r.r1 < 0 ? 'down' : ''}">${r.r1 > 0 ? '+' : ''}${r.r1.toFixed(1)}%</b>`}</td>
      <td class="num">${r.last_year_eps}</td>
      <td class="num">${cap}</td>
      <td class="earn-quarter">${_koQuarter(r.fiscal_quarter)}</td>
    </tr>`;
}

function _formatDate(dateStr) {
  const d = new Date(dateStr + 'T00:00:00');
  return `${d.getMonth() + 1}월 ${d.getDate()}일 (${'일월화수목금토'[d.getDay()]})`;
}

// 회계 분기 "Sep/2026" → "2026년 9월" (분기가 끝나는 달)
function _koQuarter(q) {
  const m = /^([A-Za-z]{3})\/(\d{4})$/.exec(q || '');
  const i = m ? ['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'].indexOf(m[1]) : -1;
  return i < 0 ? (q || '—') : `${m[2]}년 ${i + 1}월`;
}
