// ── 🌅 데일리 리포트 (뉴스 탭 칸, 12-06) ──────────────────────────────────────────
// 개발 서버가 만든 리포트(Gemini 작성·Claude 검수)를 /api/daily-report 에서 읽어 그린다.
// 휴대폰에서 읽히게: 문장 속 근거 번호는 지우고 칸마다 「📰 기사 N」 버튼 하나 → 아래에서 올라오는 기사 창.
// 주소 #dr 또는 #dr-2026-12-07-morning 으로 바로 열린다(텔레그램 링크).
let _drList = [], _drCur = null, _drLoaded = false;

const _drE = s => _escHtml(s == null ? '' : s);
// 문장 속 근거 표시 (N54)·(I1, S2)·(해석) 지우기 — 근거는 버튼으로 따로 보여 준다
const _DR_ID = '(?:[NISMRD]\\d{1,3}|(?:K[FSPNM]|U[SPE]|BT|CR|FL)\\d{1,3}|fear_greed|econ_calendar|breadth|kr_report_digest|kr_disclosures)';
const _drRe = new RegExp(`\\s*\\((?:${_DR_ID})(?:\\s*[,·/]\\s*${_DR_ID})*(?:\\s*등)?\\)`, 'g');
function _drClean(t) {
  return String(t == null ? '' : t).replace(_drRe, '').replace(/\s*\(해석\)/g, '').replace(new RegExp(`\\b${_DR_ID}\\s*(?:등에서|등)?\\s*`, 'g'), '').replace(/\s{2,}/g, ' ').trim();
}
function _drPct(v) {
  const x = Number(v);
  if (!isFinite(x)) return _drE(v);
  return `<span class="${x > 0 ? 'up' : x < 0 ? 'down' : ''}">${x > 0 ? '▲' : x < 0 ? '▼' : ''}${Math.abs(x).toFixed(2)}%</span>`;
}
// 읽기 쉽게(12-07): 문장마다 줄 나눔 + 첫 문장(무슨 일) 굵게 + 등락 숫자 색
const _drNum = h => h.replace(/([+−\-]\d[\d,]*(?:\.\d+)?%)/g, m => `<b class="${m[0] === '+' ? 'up' : 'down'}">${m}</b>`)
  .replace(/(\d[\d,]*(?:\.\d+)?%)\s*(급등|상승|올라|올랐|뛰었|강세|반등)/g, '<b class="up">$1</b> $2')
  .replace(/(\d[\d,]*(?:\.\d+)?%)\s*(급락|하락|내려|내렸|밀려|밀렸|약세|떨어)/g, '<b class="down">$1</b> $2');
const _drKr = x => x && x.kr ? `<p class="dr-kr">🇰🇷 ${_drNum(_drE(_drClean(x.kr).replace(/^🇰🇷\s*/, '')))}</p>` : '';
function _drBody(t) {
  const ss = _drClean(t || '').split(/(?<=[다요음함됨임])\.\s+/).map(x => x.trim()).filter(Boolean).map((x, i, a) => x + (i < a.length - 1 || /[.!?]$/.test(x) ? (/[.!?]$/.test(x) ? '' : '.') : ''));
  const p = (x, i) => `<p class="${i === 0 ? 'dr-lead' : ''}">${_drNum(_drE(x))}</p>`;
  return `<div class="dr-body">${ss.slice(0, 2).map(p).join('')}${ss.length > 2 ? `<details class="dr-more"><summary>더 보기</summary>${ss.slice(2).map((x, i) => p(x, i + 2)).join('')}</details>` : ''}</div>`;
}
// 근거 버튼: 기사 수만 세고, 숫자 근거만 있으면 「📊 자료」
function _drSrcBtn(src) {
  const ids = (Array.isArray(src) ? src : src ? [src] : []).filter(Boolean);
  if (!ids.length) return '';
  const n = ids.filter(x => String(x).startsWith('N')).length;
  return `<button type="button" class="dr-src" data-src="${_drE(ids.join(','))}">${n ? `📰 기사 ${n}` : '📊 자료'}</button>`;
}
const _drKind = o => o && o.kind === '해석' ? '<span class="dr-kd" title="자료에서 바로 나온 사실이 아니라 해석">해석</span>' : '';

async function loadDailyReport(rid) {
  const box = document.getElementById('dr-panel');
  if (!box) return;
  if (!_drLoaded) {
    box.innerHTML = '<div class="dr-empty">불러오는 중…</div>';
    try { _drList = await api('/api/daily-report'); } catch (e) { _drList = []; }
    _drLoaded = true;
  }
  if (!_drList.length) { box.innerHTML = '<div class="dr-empty">아직 올라온 리포트가 없습니다. 아침 07:30·저녁 21:00에 올라옵니다.</div>'; return; }
  rid = rid && _drList.some(x => x.id === rid) ? rid : _drList[0].id;
  box.innerHTML = '<div class="dr-empty">불러오는 중…</div>';
  try { _drCur = await api('/api/daily-report/' + encodeURIComponent(rid)); }
  catch (e) { box.innerHTML = '<div class="dr-empty">리포트를 못 불러왔습니다.</div>'; return; }
  _drRender();
  if (location.hash !== '#dr-' + rid) history.replaceState(null, '', '#dr-' + rid);
}

function _drRender() {
  const d = _drCur, R = d.report || {}, T = d.trust || {}, M = d.market || {};
  const I = {}; (M.indices || []).forEach(x => { I[x.name] = x; });
  const idx = (n, l) => I[n] ? `<div class="dr-num"><span>${_drE(l)}</span><b>${Number(I[n].value).toLocaleString('en-US')}</b>${_drPct(I[n].change_pct)}</div>` : '';
  // 저녁판(12-07): 외국인 순매수 카드 — 오늘 잠정(없으면 오늘 확정)
  const flow = mk => { const f = (M.kr_flow || []).filter(x => x.market === mk && x.date === d.date).sort((a, b) => (a.kind === '확정') - (b.kind === '확정'))[0];
    return f ? `<div class="dr-num"><span>${mk === 'KOSPI' ? '코스피' : '코스닥'} 외국인</span><b class="${f.foreign >= 0 ? 'up' : 'down'}">${f.foreign > 0 ? '+' : ''}${Number(f.foreign).toLocaleString('en-US')}억</b><small>기관 ${f.institution > 0 ? '+' : ''}${Number(f.institution).toLocaleString('en-US')}억</small></div>` : ''; };
  const kj = R.kr_judgment || {}, ind = kj.indicators || [];
  const cnt = v => ind.filter(x => x.verdict === v).length;
  const vc = { '우호': 'up', '부담': 'down', '중립': 'nu', '자료 없음': 'nu' };
  const H = [];
  const V2 = Array.isArray(R.stories) && R.stories.length > 0;   // 12-06 v2 = 사건 중심 틀(결정 013)
  // 고르기 + 제목
  H.push(`<div class="dr-top"><select id="dr-pick" aria-label="리포트 고르기">${_drList.map(x => `<option value="${_drE(x.id)}"${x.id === d.id ? ' selected' : ''}>${_drE(x.title)}</option>`).join('')}</select>
    <span class="dr-meta">${_drE(d.basis || '')} · 작성 ${_drE(d.writer)} · 검수 ${_drE(d.checker)}</span></div>`);
  // 섹션 바로가기
  H.push(`<nav class="dr-nav" aria-label="리포트 칸">${(V2 ? [['dr-s-judge', '국내 판단'], ['dr-s-story', '오늘의 이야기'], ...(R.us_board ? [['dr-s-usboard', d.kind === 'evening' ? '미장 전 체크' : '미국 한눈에']] : []), ...(R.us_sectors && (M.us_sectors || []).length ? [['dr-s-ussec', '미국 업종']] : []), ...(R.bigtech ? [['dr-s-bigtech', '빅테크']] : []), ...(R.crypto ? [['dr-s-crypto', '크립토']] : []), ...((R.kr_issues || []).length ? [['dr-s-kriss', '국내 종목']] : []), ...((M.flow || R.flow) ? [['dr-s-flow', '수급']] : []), ['dr-s-watch', '볼 것'], ['dr-s-chg', '달라진 것'], ['dr-s-sec', '섹터'], ['dr-s-cal', '일정'], ['dr-s-trust', '성적표']]
    : [['dr-s-judge', '국내 판단'], ['dr-s-why', '원인'], ['dr-s-link', '국내 연결'], ['dr-s-chg', '달라진 것'], ['dr-s-sec', '섹터'], ['dr-s-mov', '종목'], ['dr-s-cal', '일정'], ['dr-s-art', '기사']]).map(([i, l]) => `<a href="#${i}" data-go="${i}">${l}</a>`).join('')}</nav>`);
  // 결론
  const sm = R.summary || {};
  H.push(`<section class="dr-hero"><h2>${_drE(_drClean(R.headline))}</h2>
    <p>${_drE(_drClean(sm.text || sm))} ${_drSrcBtn(sm.src)}</p>
    <div class="dr-nums">${d.kind === 'evening'
      ? `${idx('KOSPI', '코스피')}${idx('KOSDAQ', '코스닥')}${flow('KOSPI')}${flow('KOSDAQ')}${idx('USD/KRW', '원/달러')}${idx('US Tech 100', '나스닥100 선물')}${idx('US500', 'S&P500 선물')}${idx('VIX', 'VIX')}`
      : `${idx('S&P 500', 'S&P500')}${idx('NASDAQ', '나스닥')}${idx('PHLX Semi', '필라 반도체')}${idx('VIX', 'VIX')}${idx('10Y Yield', '미 10년 금리')}${idx('USD/KRW', '원/달러')}${idx('KOSPI', '코스피')}${idx('KOSDAQ', '코스닥')}`}</div>
    <button type="button" class="dr-trust" id="dr-trust-btn">${(T.card || []).length ? `📋 성적표 ${T.card.filter(x => x[3] === true).length}/${T.card.filter(x => x[3] !== null).length} 합격 · ` : ''}🔎 근거 ${T.claims ?? '-'}칸 · 지어낸 출처 <b class="${T.bad_src ? 'down' : 'ok'}">${T.bad_src ?? '-'}</b> · 안 맞는 숫자 <b class="${T.nums_bad ? 'down' : 'ok'}">${T.nums_bad ?? '-'}</b> · 해석 ${(T.kinds || {})['해석'] || 0}칸 ›</button></section>`);
  // ② 국내 판단
  H.push(`<section class="dr-sec dr-judge" id="dr-s-judge"><h3>🇰🇷 그래서 국내 장은</h3>
    <p class="dr-line">${_drE(_drClean(kj.line))} ${_drKind(kj)}</p>
    <div class="dr-meter" aria-hidden="true"><i class="up" style="flex:${cnt('우호') || .01}"></i><i class="nu" style="flex:${cnt('중립') || .01}"></i><i class="down" style="flex:${cnt('부담') || .01}"></i></div>
    <p class="dr-sub">우호 <b class="up">${cnt('우호')}</b> · 중립 ${cnt('중립')} · 부담 <b class="down">${cnt('부담')}</b>${cnt('자료 없음') ? ` · 자료 없음 ${cnt('자료 없음')}` : ''} — 판단 근거 정리일 뿐, 매매 권유 아님</p>
    <ul class="dr-ind">${ind.map(x => `<li><span class="dr-pill ${vc[x.verdict] || 'nu'}">${_drE(x.verdict)}</span><div><b>${_drE(x.name)}</b> <span class="dr-v">${_drE(x.value)}</span><small>${_drE(_drClean(x.meaning))}</small></div></li>`).join('')}</ul></section>`);
  if (V2) {
    const tko = R.titles_ko || {};
    H.push(`<section class="dr-sec" id="dr-s-story"><h3>오늘의 이야기</h3>${R.stories.map((x, i) => {
      const news = (x.src || []).filter(id => String(id).startsWith('N') && (d.sources || {})[id]);
      const nums = (x.src || []).filter(id => !String(id).startsWith('N'));
      return `<article class="dr-story"><h4><span class="dr-no">${i + 1}</span>${_drE(_drClean(x.title))} ${_drKind(x)}</h4>${x.move ? `<div class="dr-move">${_drE(x.move)}</div>` : ''}
        ${_drBody(x.body)}<p class="dr-kr">🇰🇷 ${_drNum(_drE(_drClean(x.kr).replace(/^🇰🇷\s*/, '')))}</p>
        <div class="dr-story-f">${nums.length ? _drSrcBtn(nums) : ''}${news.length ? `<details class="dr-srcs"><summary>📰 출처 기사 ${news.length}건</summary><ul>${news.map(id => { const s2 = d.sources[id]; return `<li><a href="${_drE(s2.url)}" target="_blank" rel="noopener">${_drE(tko[id] || s2.title_ko || s2.title)}</a><small>${_drE(s2.source)} · ${_drE(s2.kst)}</small></li>`; }).join('')}</ul></details>` : ''}</div></article>`; }).join('')}</section>`);
    // 미국 한눈에 / 오늘 밤 미국 장 전 체크 (12-07)
    const newsA = (id) => {
      const s2 = (d.sources || {})[id];
      if (!s2) return '';
      if (s2.t === 'doc') {
        const parts = String(s2.label || '').split(' — ');
        const src = parts.length > 1 ? parts[0] : '';
        const ttl = parts.length > 1 ? parts.slice(1).join(' — ') : parts[0];
        return `<div class="dr-usec-a">📄 ${s2.url ? `<a href="${_drE(s2.url)}" target="_blank" rel="noopener">${_drE(_drClean(ttl))}</a>` : _drE(_drClean(ttl))}${src ? ` <small>${_drE(src)}</small>` : ''}</div>`;
      }
      return `<div class="dr-usec-a">📰 <a href="${_drE(s2.url)}" target="_blank" rel="noopener">${_drE(_drClean(tko[id] || s2.title_ko || s2.title))}</a> <small>${_drE(s2.source)}</small></div>`;
    };
    const sgn = v => v == null ? '' : `<span class="${v > 0 ? 'up' : v < 0 ? 'down' : 'flat'}">${v > 0 ? '+' : ''}${Number(v).toFixed(2)}%</span>`;
    const ub = R.us_board;
    if (ub) {
      const UPX = {}; (M.us_premarket || []).forEach(x => { UPX[x.id] = x; });
      H.push(`<section class="dr-sec" id="dr-s-usboard"><h3>${d.kind === 'evening' ? '오늘 밤 미국 장 전 체크' : '간밤 미국 시장 한눈에'}</h3>
        ${ub.line ? `<p class="dr-lead1">${_drE(_drClean(ub.line))} ${_drKind(ub)}</p>` : ''}
        <table class="dr-tbl">${(ub.items || []).map(x => `<tr><th>${_drE(x.name)}</th><td class="v">${_drNum(_drE(x.value))}</td><td><div class="dr-tbl-stat"><span class="dr-pill ${vc[x.verdict] || 'nu'}">${_drE(x.verdict || '')}</span><small>${_drE(_drClean(x.note || ''))}</small></div></td></tr>`).join('')}</table>` /* 12-08 Gemini: 표 판정 배지·설명 겹침 방지 래퍼 */ + `
        ${(ub.movers || []).length ? `<details class="dr-fold"><summary>프리마켓 크게 움직인 종목 ${ub.movers.length}</summary><ul class="dr-mvl">${ub.movers.map(x => { const u = UPX[x.id] || {}; return `<li><b>${_drE(u.name || x.id)}</b> ${sgn(u.change_pct)}${x.reason ? `<small>${_drE(_drClean(x.reason))}</small>` : ''}${(x.picks || []).map(newsA).join('')}</li>`; }).join('')}</ul></details>` : ''}
        ${(ub.tonight || []).length ? `<details class="dr-fold"><summary>오늘 밤 발표 ${ub.tonight.length}</summary><ul class="dr-cal">${ub.tonight.map(x => `<li><b>${_drE(x.time)}</b><span>${_drE(_drClean(x.what))}</span></li>`).join('')}</ul></details>` : ''}</section>`);
    }
    // 미국 업종별 흐름 (12-07, S&P500·나스닥100 히트맵 업종 · 업종마다 이유 한 줄 + 대표 기사)
    const US = {}; (M.us_sectors || []).forEach(x => { US[x.id] = x; });
    const usr = (R.us_sectors || []).filter(x => US[x.id]);
    if (usr.length) {
      const SK = { Technology: '기술', Industrial: '산업재', Healthcare: '헬스케어', Finance: '금융', 'Consumer Disc.': '경기소비재', 'Consumer Staples': '필수소비재', Energy: '에너지', Utilities: '유틸리티', 'Real Estate': '부동산', Telecommunications: '통신', 'Basic Materials': '소재', Other: '기타' };
      const pc = v => `<b class="${v > 0 ? 'up' : v < 0 ? 'down' : ''}">${v > 0 ? '▲' : v < 0 ? '▼' : ''}${Math.abs(v).toFixed(2)}%</b>`;
      const quiet = usr.filter(x => !(x.picks || []).length && !x.reason);
      const loud = usr.filter(x => !quiet.includes(x));
      const pre = (M.us_sectors || []).some(x => (x.movers || []).some(m => m.session === 'pre'));
      H.push(`<section class="dr-sec" id="dr-s-ussec"><h3>미국 업종별 흐름 <small>S&P500·나스닥100 · 히트맵 업종${pre ? ' · 프리마켓 기준' : ''}</small></h3>${loud.map((x, li) => { const u = US[x.id];
        return `${li === 3 ? `<details class="dr-fold"><summary>업종 ${loud.length - 3}개 더 보기</summary>` : ''}<article class="dr-usec"><div class="dr-usec-h"><span>${_drE(SK[u.sector] || u.sector)}</span>${pc(u.pct)}${u.news_count ? `<small>기사 ${u.news_count}</small>` : ''}</div>
        <div class="dr-usec-m">${(u.movers || []).map(m => `${_drE(m.name)} <span class="${m.change_pct >= 0 ? 'up' : 'down'}">${m.change_pct > 0 ? '+' : ''}${m.change_pct.toFixed(1)}%</span>`).join(' · ')}</div>
        ${x.reason ? `<p>${_drE(_drClean(x.reason))} ${_drKind(x)}</p>` : ''}${_drKr(x)}
        ${(x.picks || []).filter(id => (d.sources || {})[id]).map(id => { const s2 = d.sources[id]; return `<div class="dr-usec-a">📰 <a href="${_drE(s2.url)}" target="_blank" rel="noopener">${_drE(_drClean(tko[id] || s2.title_ko || s2.title))}</a> <small>${_drE(s2.source)}</small></div>`; }).join('')}</article>`; }).join('')}
        ${loud.length > 3 ? '</details>' : ''}
        ${quiet.length ? `<p class="dr-usec-q"><b>조용한 업종</b> ${quiet.map(x => { const u = US[x.id]; return `${_drE(SK[u.sector] || u.sector)} ${pc(u.pct)}`; }).join(' · ')}</p>` : ''}</section>`);
    }
    // 빅테크 7 (12-07)
    const BT = {}; (M.bigtech || []).forEach(x => { BT[x.id] = x; });
    const btr = (R.bigtech || []).filter(x => BT[x.id]);
    if (btr.length) {
      H.push(`<section class="dr-sec" id="dr-s-bigtech"><h3>빅테크 7 <small>${(M.bigtech || []).some(x => x.session === 'pre') ? '프리마켓 기준' : ''}</small></h3><ul class="dr-btk">${btr.filter(x => x.reason || x.kr || (x.picks || []).length).map(x => { const b = BT[x.id];
        return `<li><div class="dr-bt-h"><b>${_drE(b.name)}</b>${sgn(b.change_pct)}${b.price != null ? `<small>$${Number(b.price).toLocaleString('en-US')}</small>` : ''}</div>${x.reason ? `<p>${_drE(_drClean(x.reason))} ${_drKind(x)}</p>` : ''}${_drKr(x)}${(x.picks || []).map(newsA).join('')}</li>`; }).join('')}</ul>${btr.filter(x => !(x.reason || x.kr || (x.picks || []).length)).length ? `<p class="dr-usec-q"><b>그 밖</b> ${btr.filter(x => !(x.reason || x.kr || (x.picks || []).length)).map(x => `${_drE(BT[x.id].name)} ${sgn(BT[x.id].change_pct)}`).join(' · ')}</p>` : ''}</section>`);
    }
    // 크립토 (12-07, 매일 한 칸)
    const cr = R.crypto;
    if (cr) {
      const btc = I['Bitcoin'];
      const crs = (M.crypto || []).slice().sort((a, b) => Math.abs(b.change_pct || 0) - Math.abs(a.change_pct || 0)).slice(0, 4);
      H.push(`<section class="dr-sec" id="dr-s-crypto"><h3>크립토</h3>
        ${btc ? `<div class="dr-bt-h dr-btc"><b>비트코인</b><span class="dr-v">$${Number(btc.value).toLocaleString('en-US')}</span>${sgn(btc.change_pct)}</div>` : ''}
        ${cr.line ? `<p>${_drNum(_drE(_drClean(cr.line)))} ${_drKind(cr)}</p>` : ''}
        ${crs.length && !cr.stocks ? `<div class="dr-usec-m">관련주 · ${crs.map(x => `${_drE(x.name)} ${sgn(x.change_pct)}`).join(' · ')}</div>` : ''}
        ${cr.stocks ? `<p class="dr-sub">${_drE(_drClean(cr.stocks))}</p>` : ''}${_drKr(cr)}
        ${(cr.picks || []).map(newsA).join('')}</section>`);
    }
    // 🇰🇷 국내 종목 이슈 (12-08) — 중요한 순, 처음 8종목 펼침(아침판은 30개까지), 나머지 접기
    const KN = {}; (M.kr_news || []).forEach(x => { KN[x.id] = x; });
    const kis = (R.kr_issues || []).filter(x => KN[x.id]);
    if (kis.length) {
      const row = x => { const k = KN[x.id]; return `<li><div class="dr-bt-h"><b>${_drE(k.name)}</b>${sgn(Number(k.change_pct))}${x.tag ? `<span class="dr-tag">${_drE(x.tag)}</span>` : ''}</div>${x.line ? `<p>${_drNum(_drE(_drClean(x.line)))} ${_drKind(x)}</p>` : ''}${(x.picks || []).map(newsA).join('')}</li>`; };
      H.push(`<section class="dr-sec" id="dr-s-kriss"><h3>국내 종목 이슈 <small class="dr-h-sub">${d.kind === 'evening' ? '오늘 국내 마감 기준' : '전날 국내 마감 기준'}</small></h3><ul class="dr-btk">${kis.slice(0, 8).map(row).join('')}</ul>${kis.length > 8 ? `<details class="dr-fold"><summary>종목 ${kis.length - 8}개 더 보기</summary><ul class="dr-btk">${kis.slice(8).map(row).join('')}</ul></details>` : ''}</section>`);
    }
    // 👥 수급 (12-08 Gemini: 국내 KRX+NXT 통합 수급·프로그램·신용잔고 + 미국 수급 대용)
    const fl = M.flow || {}, flR = R.flow || {};
    if (fl.kr || fl.us) {
      const fmtEok = v => v == null ? '—' : `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(Math.round(Number(v))).toLocaleString('en-US')}억`;
      const fmtM = v => v == null ? '—' : `${v > 0 ? '+' : v < 0 ? '−' : ''}$${Math.abs(Number(v)).toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 })}M`;
      const clsV = v => v > 0 ? 'up' : v < 0 ? 'down' : 'flat';
      const fmtYmd = s => s && String(s).length === 8 ? `${Number(String(s).slice(4, 6))}/${Number(String(s).slice(6, 8))}` : (s || '');
      const krF = fl.kr || {}, usF = fl.us || {};
      const renderInv = (title, invObj) => {
        if (!invObj) return '';
        const buy = invObj.buy || [], sell = invObj.sell || [], cmp = invObj.krx_compare || {};
        const maxA = Math.max(1, ...buy.map(x => Math.abs(x.sum_eok || 0)), ...sell.map(x => Math.abs(x.sum_eok || 0)));
        const mkRow = (x, isBuy) => {
          const w = Math.max(4, Math.round(Math.abs(x.sum_eok || 0) / maxA * 100));
          const kTxt = x.krx_eok != null ? `KRX ${fmtEok(x.krx_eok)}` : 'KRX 목록 밖';
          const nTxt = x.nxt_eok != null ? `NXT ${fmtEok(x.nxt_eok)}` : 'NXT 목록 밖';
          return `<div class="dr-fl-row"><div class="dr-fl-nm"><b>${_drE(x.name)}</b><small>${_drE(kTxt)} · ${_drE(nTxt)}</small></div><div class="dr-fl-bar-w"><i class="dr-fl-bar ${isBuy ? 'up' : 'down'}" style="width:${w}%"></i></div><div class="dr-fl-amt ${clsV(x.sum_eok)}">${_drE(fmtEok(x.sum_eok))}</div></div>`;
        };
        const diffBox = cmp.diff_top3 && cmp.krx_buy1 && cmp.krx_sell1
          ? `<div class="dr-fl-diff"><b>⚠ KRX 단독 순위와 1~3위가 다름</b><small>KRX 단독 1위: ${_drE(cmp.krx_buy1.name)} ${_drE(fmtEok(cmp.krx_buy1.eok))} / 최하위: ${_drE(cmp.krx_sell1.name)} ${_drE(fmtEok(cmp.krx_sell1.eok))}</small></div>` : '';
        return `<div class="dr-fl-col"><h4 class="dr-fl-ch">${_drE(title)}</h4><div class="dr-fl-side">순매수</div>${buy.map(x => mkRow(x, true)).join('')}<div class="dr-fl-side">순매도</div>${sell.map(x => mkRow(x, false)).join('')}${diffBox}</div>`;
      };
      const indO = krF.individual || {}, indKp = indO.kospi, indKd = indO.kosdaq;
      const crO = krF.credit || null;
      const progL = krF.program || [];
      const slb = krF.lending || null;
      const slbChg = (slb && slb.chg_top5) || [], slbBal = (slb && slb.bal_top5) || [];
      const fmtBal = v => v == null ? '—' : `${Math.round(Number(v)).toLocaleString('en-US')}억`;
      const fmtPct1 = v => v == null ? '—' : `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(Number(v)).toFixed(1)}%`;
      const slbCard = (slb && (slbChg.length || slbBal.length)) ? `
        <div class="dr-fl-card" style="margin-top:12px">
          <h4 class="dr-fl-ch" style="flex-wrap:wrap">대차잔고(공매도 대기 물량) <small>${_drE(fmtYmd(slb.date))} · T+1</small></h4>
          <p class="dr-fl-note" style="margin:0 0 8px">대차 = 빌려 간 주식. 잔고가 늘면 공매도가 늘 수 있으나 헤지·차익거래 목적도 있어 주가 하락으로 단정할 수 없음.</p>
          ${flR.kr && flR.kr.lending_note ? `<p class="dr-fl-note" style="margin:0 0 8px;color:var(--text)">${_drNum(_drE(_drClean(flR.kr.lending_note)))}</p>` : ''}
          <div class="dr-fl-sub-grid" style="margin-top:6px">
            ${slbChg.length ? `<div class="dr-fl-col"><div class="dr-fl-side" style="margin-top:0">전일비 주수 증가율 상위 5 (${_drE(fmtYmd(slb.prev_date))}→${_drE(fmtYmd(slb.date))})</div><table class="dr-fl-prog"><thead><tr><th style="width:38%">종목</th><th style="width:20%">증가율</th><th style="width:22%">잔고</th><th style="width:20%">증감</th></tr></thead><tbody>${slbChg.map(x => `<tr><th title="${_drE(x.name)} (${_drE(x.code)})">${_drE(x.name)}</th><td class="${clsV(x.chg_pct)} tot">+${Number(x.chg_pct).toFixed(2)}%</td><td>${_drE(fmtBal(x.bal_eok))}</td><td class="${clsV(x.diff_bal_eok)}">${_drE(fmtEok(x.diff_bal_eok))}</td></tr>`).join('')}</tbody></table></div>` : ''}
            ${slbBal.length ? `<div class="dr-fl-col"><div class="dr-fl-side" style="margin-top:0">대차잔고 금액 상위 5 (${_drE(fmtYmd(slb.date))})</div><table class="dr-fl-prog"><thead><tr><th style="width:36%">종목</th><th style="width:26%">잔고</th><th style="width:17%">주수비</th><th style="width:21%">증감</th></tr></thead><tbody>${slbBal.map(x => `<tr><th title="${_drE(x.name)} (${_drE(x.code)})">${_drE(x.name)}</th><td class="tot">${_drE(fmtBal(x.bal_eok))}</td><td class="${clsV(x.chg_pct)}">${_drE(fmtPct1(x.chg_pct))}</td><td class="${clsV(x.diff_bal_eok)}">${_drE(fmtEok(x.diff_bal_eok))}</td></tr>`).join('')}</tbody></table></div>` : ''}
          </div>
          <p class="dr-fl-note">기준: ${_drE(slb.chg_filter || '시총 1조 원 이상 보통주')} · 출처: 금융위 주식대차정보(T+1)</p>
        </div>` : '';
      const fCmp = (krF.foreign || {}).krx_compare || {}, iCmp = (krF.institution || {}).krx_compare || {};
      const bothOk = fCmp.all_in_both && iCmp.all_in_both;
      const etfs = usF.etf_flows || [];
      const spyE = etfs.find(x => x.is_benchmark);
      const secEtfs = etfs.filter(x => !x.is_benchmark);
      const inTop = secEtfs.filter(x => x.flow_m > 0).sort((a, b) => b.flow_m - a.flow_m).slice(0, 3);
      const outTop = secEtfs.filter(x => x.flow_m < 0).sort((a, b) => a.flow_m - b.flow_m).slice(0, 3);
      const usDtc = usF.short_dtc_top3 || [], usChg = usF.short_chg_top3 || [], usShorts = usF.short_top3 || [], usIns = usF.insider_top3 || [];
      const fmtMd = s => s && String(s).length >= 10 ? `${Number(String(s).slice(5, 7))}/${Number(String(s).slice(8, 10))}` : (s || '');
      const fmtSh = v => v == null ? '—' : (Math.abs(v) >= 1e6 ? `${(v / 1e6).toFixed(1)}M주` : `${Math.round(v / 1e3).toLocaleString('en-US')}K주`);
      const shortCard = (usDtc.length || usChg.length) ? `
            <div class="dr-fl-card">
              <div class="dr-fl-ct">공식 2주 공매도 잔고 <small>FINRA</small></div>
              <div class="dr-fl-subv">결제 ${_drE(fmtMd(usF.short_settlement_date))} · 발표 ${_drE(fmtMd(usF.short_publish_date))}${usF.short_publish_estimated ? '(추정)' : ''} (2주 단위 · 며칠 지연)</div>
              ${usDtc.length ? `<div class="dr-fl-side">상환 소요일(DTC) 상위 3</div>${usDtc.map(s => `<div class="dr-fl-kv"><div class="dr-fl-tk"><b>${_drE(s.ticker)}</b><small>${_drE(s.name)}</small></div><b class="down">${Number(s.days_to_cover).toFixed(2)}일</b></div><div class="dr-fl-subv">잔고 ${_drE(fmtSh(s.short_qty))}${s.change_pct != null ? ` · 직전비 ${s.change_pct > 0 ? '+' : ''}${Number(s.change_pct).toFixed(1)}%` : ''}</div>`).join('')}` : ''}
              ${usChg.length ? `<div class="dr-fl-side">직전 대비 잔고 증가율 상위 3</div>${usChg.map(s => `<div class="dr-fl-kv"><div class="dr-fl-tk"><b>${_drE(s.ticker)}</b><small>${_drE(s.name)}</small></div><b class="down">+${Number(s.change_pct).toFixed(1)}%</b></div><div class="dr-fl-subv">${_drE(fmtSh(s.prev_short_qty))}→${_drE(fmtSh(s.short_qty))} · DTC ${Number(s.days_to_cover).toFixed(1)}일</div>`).join('')}` : ''}
              <p class="dr-fl-note">기준: 시총 $50억·일평균 거래대금 $1억 이상 보통주(증가율은 분할·10만주 미만 제외)</p>
            </div>` : `
            <div class="dr-fl-card">
              <div class="dr-fl-ct">공매도 비율 상위 3 <small>FINRA</small></div>
              ${usShorts.map(s => `<div class="dr-fl-kv"><div class="dr-fl-tk"><b>${_drE(s.ticker)}</b><small>${_drE(s.name)}</small></div><b class="down">${Number(s.short_ratio_pct).toFixed(2)}%</b></div><div class="dr-fl-subv">거래대금 $${Number(s.amount_m).toLocaleString('en-US')}M</div>`).join('')}
              <p class="dr-fl-note">기준: 정규장 거래대금 $1억 이상</p>
            </div>`;
      H.push(`<section class="dr-sec" id="dr-s-flow"><h3>수급 <small class="dr-h-sub">${_drE(fmtYmd(krF.date))} 국내 마감 · KRX+NXT 통합</small></h3>
        <p class="dr-sub">네이버 투자자별 순위(KRX·NXT 각 상위 50) 합산 · 보통주만(ETF·ETN 제외) · 막대 = 통합 금액, 회색 글씨 = 거래소별 내역</p>
        ${flR.kr && flR.kr.line ? `<p class="dr-lead1">${_drNum(_drE(_drClean(flR.kr.line)))}</p>` : ''}
        <div class="dr-fl-inv-grid">${renderInv('외국인', krF.foreign)}${renderInv('기관', krF.institution)}</div>
        <div class="dr-fl-sub-grid">
          <div class="dr-fl-card">
            <h4 class="dr-fl-ch">개인 · 신용잔고</h4>
            <div class="dr-fl-kv"><span>코스피 개인(확정)</span><b class="${indKp ? clsV(indKp.individual_eok) : ''}">${indKp ? _drE(fmtEok(indKp.individual_eok)) : '—'}</b></div>
            <div class="dr-fl-kv"><span>코스닥 개인(확정)</span><b class="${indKd ? clsV(indKd.individual_eok) : ''}">${indKd ? _drE(fmtEok(indKd.individual_eok)) : '—'}</b></div>
            <p class="dr-fl-note">종목별 개인 순위는 무료 출처 없음 → 시장 전체 합계만 표시</p>
            ${crO ? `<div class="dr-fl-sep"></div><div class="dr-fl-kv"><span>신용잔고 (${_drE(fmtYmd(crO.date))}, T-2)</span><b>${Number(crO.credit_loan_eok).toLocaleString('en-US')}억 <small class="${clsV(crO.credit_loan_diff_eok)}">(${_drE(fmtEok(crO.credit_loan_diff_eok))})</small></b></div><div class="dr-fl-kv"><span>고객예탁금 (${_drE(fmtYmd(crO.date))})</span><b>${Number(crO.customer_deposit_eok).toLocaleString('en-US')}억 <small class="${clsV(crO.customer_deposit_diff_eok)}">(${_drE(fmtEok(crO.customer_deposit_diff_eok))})</small></b></div>` : ''}
          </div>
          ${progL.length ? `<div class="dr-fl-card"><h4 class="dr-fl-ch">프로그램 매매 <small>확정 · 억 원</small></h4><table class="dr-fl-prog"><thead><tr><th>구분</th><th>차익</th><th>비차익</th><th>전체</th></tr></thead><tbody>${progL.map(p => `<tr><th>${_drE(p.exchange)} ${p.market === 'KOSPI' ? '코스피' : '코스닥'}</th><td class="${clsV(p.arb_eok)}">${_drE(fmtEok(p.arb_eok))}</td><td class="${clsV(p.non_arb_eok)}">${_drE(fmtEok(p.non_arb_eok))}</td><td class="tot ${clsV(p.total_eok)}">${_drE(fmtEok(p.total_eok))}</td></tr>`).join('')}</tbody></table></div>` : ''}
        </div>
        ${slbCard}
        ${(fCmp.krx_max_edge != null && iCmp.krx_max_edge != null) ? `<p class="dr-fl-foot">목록에 없는 쪽 값의 최대 오차: 외국인 NXT ±${fCmp.nxt_max_edge}억·KRX ±${fCmp.krx_max_edge}억, 기관 NXT ±${iCmp.nxt_max_edge}억·KRX ±${iCmp.krx_max_edge}억 (각 목록 50위 금액)${bothOk ? ' — 위 12종목은 모두 두 거래소 목록 안에 있어 오차 0' : ''}</p>` : ''}
        ${fl.us ? `<div class="dr-fl-us">
          <h4 class="dr-fl-ush">🇺🇸 미국 수급 대용 <small class="dr-h-sub">직전 미국장(${_drE(usF.basis_day || '')}) · 공매도 잔고는 2주 단위</small></h4>
          ${flR.us && flR.us.line ? `<p class="dr-fl-usl">${_drNum(_drE(_drClean(flR.us.line)))}</p>` : ''}
          <div class="dr-fl-us-grid">
            ${shortCard}
            <div class="dr-fl-card">
              <div class="dr-fl-ct">섹터 ETF 자금 흐름 <small>SPDR</small></div>
              ${spyE ? `<div class="dr-fl-kv"><div class="dr-fl-tk"><b>SPY</b><small>S&P 500</small></div><b class="${clsV(spyE.flow_m)}">${_drE(fmtM(spyE.flow_m))}</b></div>` : ''}
              <div class="dr-fl-side">유입 상위</div>
              ${inTop.map(e => `<div class="dr-fl-kv"><div class="dr-fl-tk"><b>${_drE(e.ticker)}</b><small>${_drE(e.name)}</small></div><b class="up">${_drE(fmtM(e.flow_m))}</b></div>`).join('')}
              <div class="dr-fl-side">유출 상위</div>
              ${outTop.map(e => `<div class="dr-fl-kv"><div class="dr-fl-tk"><b>${_drE(e.ticker)}</b><small>${_drE(e.name)}</small></div><b class="down">${_drE(fmtM(e.flow_m))}</b></div>`).join('')}
              ${secEtfs.length > 6 ? `<details class="dr-fold dr-fl-fold"><summary>11개 섹터 전체 보기</summary>${secEtfs.slice().sort((a, b) => b.flow_m - a.flow_m).map(e => `<div class="dr-fl-kv"><div class="dr-fl-tk"><b>${_drE(e.ticker)}</b><small>${_drE(e.name)}</small></div><b class="${clsV(e.flow_m)}">${_drE(fmtM(e.flow_m))}</b></div>`).join('')}</details>` : ''}
            </div>
            <div class="dr-fl-card">
              <div class="dr-fl-ct">내부자 매수 상위 3 <small>OpenInsider</small></div>
              ${usIns.map(i => `<div class="dr-fl-kv"><div class="dr-fl-tk"><b>${_drE(i.ticker)}</b><small>${_drE(i.company)}</small></div><b class="up">+$${Number(i.value_m).toFixed(2)}M</b></div><div class="dr-fl-subv">${_drE(i.title)} · 거래 ${_drE(i.trade_date)}</div>`).join('')}
              <p class="dr-fl-note">최근 3일 공시 장내 매수(종목 중복 제거)</p>
            </div>
          </div>
        </div>` : ''}
      </section>`);
    }
    H.push(`<section class="dr-sec" id="dr-s-watch"><h3>오늘 볼 것 <small>내일 보고서가 채점</small></h3>${(R.watch || []).length ? `<ul class="dr-cal">${R.watch.map(w => `<li><b>${_drE(w.time)}</b><span>${_drE(_drClean(w.what))}<small class="dr-crit">✔ ${_drE(_drClean(w.criterion))}</small></span></li>`).join('')}</ul>` : '<p class="dr-sub">없음</p>'}</section>`);
  }
  if (!V2) {
  // ① 원인
  H.push(`<section class="dr-sec" id="dr-s-why"><h3>미국을 움직인 것</h3>${(R.drivers || []).map((x, i) => `<article class="dr-card"><h4><span class="dr-no">${i + 1}</span>${_drE(_drClean(x.title))} ${_drKind(x)}</h4>
    <dl>${[['원인', x.cause], ['섹터', x.sector], ['종목', x.stocks], ['🇰🇷 국내', x.kr_link]].filter(r => r[1]).map(([l, v]) => `<dt>${l}</dt><dd>${_drE(_drClean(v))}</dd>`).join('')}</dl>${_drSrcBtn(x.src)}</article>`).join('')}</section>`);
  // ③ 연결
  H.push(`<section class="dr-sec" id="dr-s-link"><h3>미국 → 국내 연결</h3>${(R.link_table || []).map(x => `<div class="dr-row"><div class="dr-row-h"><b>${_drE(_drClean(x.us))}</b><span>${_drE(x.move)}</span></div>
    <div>→ ${_drE(_drClean(x.kr))}</div><small>${_drE(_drClean(x.watch))} ${_drKind(x)}</small> ${_drSrcBtn(x.src)}</div>`).join('')}</section>`);
  }
  // ④ 채점
  H.push(`<section class="dr-sec" id="dr-s-scored"><h3>지난번 볼 것, 맞았나? <small class="dr-h-sub">${d.kind === 'evening' ? '오늘 아침판 기준' : '어제 저녁판 기준'}</small></h3>${(R.scored || []).length ? R.scored.map(x => `<div class="dr-row"><b>${_drE(x.item)}</b> → ${_drE(_drClean(x.result))} <span class="dr-pill nu">${_drE(x.verdict || '')}</span></div>`).join('') : '<p class="dr-sub">채점할 지난 판이 없습니다.</p>'}</section>`);
  // ⑤ 달라진 것
  const c = R.changed || {};
  H.push(`<section class="dr-sec" id="dr-s-chg"><h3>달라진 것</h3><div class="dr-chg">${[['new', '🆕 새로 나온 이야기'], ['bigger', '📈 커진 이야기'], ['ended', '✔️ 끝난 이야기']].map(([k, l]) => `<div><h4>${l}</h4>${(c[k] || []).length ? `<ul>${c[k].map(x => `<li>${_drE(_drClean(x.text))} ${_drSrcBtn(x.src)}</li>`).join('')}</ul>` : '<p class="dr-sub">없음</p>'}</div>`).join('')}</div></section>`);
  // ⑥⑦ 체력·섹터
  const b = (M.breadth || {}).us || {}, fg = M.fear_greed || {};
  const SR = {}; (R.sector_reasons || []).forEach(x => { SR[x.id] = x; });
  const secs = (M.sectors || []).slice().sort((a, b2) => (b2.pct || 0) - (a.pct || 0));
  const mx = Math.max(1, ...secs.map(x => Math.abs(x.pct || 0)));
  H.push(`<section class="dr-sec" id="dr-s-sec"><h3>미국 시장 체력 · 섹터</h3>
    ${b.up != null ? `<p class="dr-sub">오른 종목 <b class="up">${b.up}</b> · 내린 종목 <b class="down">${b.down}</b> · 공포·탐욕 <b>${Math.round(fg.score || 0)}</b> (${_drE(fg.rating || '')})</p>` : ''}
    ${(M.us_sectors || []).length ? '<details class="dr-fold"><summary>섹터 ETF 막대 보기</summary>' : ''}<ul class="dr-bars">${secs.map(x => { const r = SR[x.id]; return `<li><span class="dr-bn">${_drE(x.name)}</span><span class="dr-bt"><i class="${x.pct >= 0 ? 'up' : 'down'}" style="width:${(Math.abs(x.pct || 0) / mx * 50).toFixed(1)}%;${x.pct >= 0 ? 'left:50%' : 'right:50%'}"></i></span>${_drPct(x.pct)}${r ? `<small>${_drE(_drClean(r.reason))}</small>` : ''}</li>`; }).join('')}</ul>${(M.us_sectors || []).length ? '</details>' : ''}</section>`);
  if (!V2) {
  // ⑧ 특징주 · ⑨ 리포트
  H.push(`<section class="dr-sec" id="dr-s-mov"><h3>특징주</h3>${(R.movers || []).map(x => `<div class="dr-row"><div class="dr-row-h"><b>${_drE(x.name)}</b><span>${_drE(x.chg)}</span></div><small>${_drE(_drClean(x.reason))}</small> ${_drSrcBtn(x.src)}</div>`).join('')}
    ${(R.reports || []).length ? `<h3 style="margin-top:18px">리포트</h3>${R.reports.map(x => `<div class="dr-row"><b>${_drE(x.stock)}</b><small>${_drE(_drClean(x.content))}</small> ${_drSrcBtn(x.src)}</div>`).join('')}` : ''}</section>`);
  }
  // ⑩ 일정
  const sc = R.schedule || {};
  H.push(`<section class="dr-sec" id="dr-s-cal"><h3>일정 <small>한국 시간</small></h3><div class="dr-chg">${[['kr', '🇰🇷 국내'], ['us', '🇺🇸 미국']].map(([k, l]) => `<div><h4>${l}</h4>${(sc[k] || []).length ? `<ul class="dr-cal">${sc[k].map(x => `<li><b>${_drE(x.time).replace(/~/g, '~<wbr>')}</b><span>${_drE(_drClean(x.text))}</span></li>`).join('')}</ul>` : '<p class="dr-sub">자료 없음</p>'}</div>`).join('')}</div></section>`);
  if (!V2) {
  // 📚 기사
  H.push(`<section class="dr-sec" id="dr-s-art"><h3>📚 오늘의 기사 <small>종목·주제별 · 누르면 펼침</small></h3>${(R.articles || []).map((g, gi) => `<details class="dr-grp"${gi < 2 ? ' open' : ''}><summary><b>${_drE(g.group)}</b>${g.chg ? `<span class="dr-gchg">${_drE(g.chg)}</span>` : ''}<small>${_drE(_drClean(g.one))} · ${(g.items || []).length}건</small></summary>
    ${(g.items || []).map(it => _drArt(it.src, it)).join('')}</details>`).join('')}</section>`);
  }
  // 신뢰성 자세히
  H.push(`<section class="dr-sec" id="dr-s-trust"><details id="dr-trust" class="dr-trust-box"><summary><h3>📋 성적표 · 🔎 신뢰성 점검</h3></summary>` /* 12-08 Gemini: inline h3 제거로 제목-설명 겹침 해결 */ + `
    <p class="dr-sub">Claude가 Gemini 보고서를 서버 자료와 기계적으로 대조한 결과입니다. 근거를 단 칸 ${T.claims}, 근거 없는 칸 ${T.no_src}, 자료에 없는 근거 번호 ${T.bad_src}, 자료와 안 맞는 숫자 ${T.nums_bad}. 쓴 뉴스 ${T.used_news}건 / 받은 뉴스 ${T.news_total}건.</p>
    ${(T.nums_checked || []).length ? `<ul>${T.nums_checked.map(x => `<li><code>${_drE(x.num)}</code> ${_drE(x.text)} — <span class="${x.note ? 'ok' : 'down'}">${_drE(x.note || '확인 안 됨')}</span></li>`).join('')}</ul>` : ''}
    ${(T.card || []).length ? `<table class="dr-card-t"><tbody>${T.card.map(([g, n, v, ok]) => `<tr><td>${ok === true ? '✅' : ok === false ? '❌' : '➖'}</td><td>${_drE(g)}</td><td>${_drE(n)}</td><td class="num">${_drE(v)}</td></tr>`).join('')}</tbody></table>
      <p class="dr-sub">기준: 결정 013 (사실성·선별·중복·가독성·쓸모). ➖ = 해당 없음·사람 확인</p>` : ''}
    ${d.report_md ? `<details><summary>원고(마크다운) 보기</summary><pre class="dr-wl">${_drE(d.report_md)}</pre></details>` : ''}
    <details><summary>Gemini 작성 보고서 원문</summary><pre class="dr-wl">${_drE(d.worklog || '')}</pre></details></details></section>`);
  const box = document.getElementById('dr-panel');
  box.innerHTML = `<div class="dr-wrap">${H.join('')}</div><div class="dr-sheet" id="dr-sheet" hidden><div class="dr-sheet-in" role="dialog" aria-label="근거"><div class="dr-sheet-h"><b>근거</b><button type="button" id="dr-sheet-x" aria-label="닫기">✕</button></div><div id="dr-sheet-b"></div></div></div>`;
  // PC(넓은 화면): 왼쪽 = 이야기·달라진 것·섹터, 오른쪽 = 국내 판단·볼 것·일정·성적표 (12-06)
  // 휴대폰은 CSS에서 두 칸 상자를 풀고(display:contents) order로 원래 순서 그대로
  if (V2) {
    const w = box.querySelector('.dr-wrap');
    const cols = document.createElement('div'); cols.className = 'dr-cols';
    const main = document.createElement('div'); main.className = 'dr-main';
    const side = document.createElement('aside'); side.className = 'dr-side';
    ['dr-s-story', 'dr-s-kriss', 'dr-s-flow', 'dr-s-usboard', 'dr-s-ussec', 'dr-s-bigtech', 'dr-s-crypto', 'dr-s-scored', 'dr-s-chg', 'dr-s-sec'].forEach(id => { const e = document.getElementById(id); if (e) main.appendChild(e); });
    ['dr-s-judge', 'dr-s-watch', 'dr-s-cal', 'dr-s-trust'].forEach(id => { const e = document.getElementById(id); if (e) side.appendChild(e); });
    cols.append(main, side); w.appendChild(cols); w.classList.add('dr-v2');
  }
  document.getElementById('dr-pick').onchange = e => loadDailyReport(e.target.value);
  document.getElementById('dr-trust-btn').onclick = () => { const t = document.getElementById('dr-trust'); t.open = true; t.scrollIntoView({ block: 'start' }); };
}

// 기사 한 건 (한글 제목이 있으면 크게, 원래 제목은 작게)
function _drArt(id, it) {
  const s = (_drCur.sources || {})[id];
  if (!s) return '';
  if (s.t !== 'news') return `<div class="dr-art"><div class="dr-art-m">${_drE(id)}</div><div>${_drE(s.label)}</div>${s.url ? `<a href="${_drE(s.url)}" target="_blank" rel="noopener">원문 ↗</a>` : ''}</div>`;
  const ko = it && it.title_ko, tone = it ? (it.tone || 0) : 0;
  const pts = it && it.points && it.points.length ? it.points : (s.summary ? [s.summary] : []);
  return `<article class="dr-art ${tone > 0 ? 'good' : tone < 0 ? 'bad' : ''}"><h5>${_drE(_drClean(ko || s.title))}</h5>${ko ? `<div class="dr-art-o">${_drE(s.title)}</div>` : ''}
    ${pts.length ? `<ul>${pts.slice(0, 3).map(p => `<li>${_drE(_drClean(p))}</li>`).join('')}</ul>` : ''}
    <div class="dr-art-m">${_drE(s.source)} · ${_drE(s.kst)} ${tone > 0 ? '· 🔴 좋은 소식' : tone < 0 ? '· 🔵 나쁜 소식' : ''} <a href="${_drE(s.url)}" target="_blank" rel="noopener">원문 ↗</a></div></article>`;
}

function _drOpenSheet(ids) {
  const items = {}; (_drCur.report.articles || []).forEach(g => (g.items || []).forEach(it => { items[it.src] = it; }));
  const news = ids.filter(x => x.startsWith('N')), nums = ids.filter(x => !x.startsWith('N'));
  document.getElementById('dr-sheet-b').innerHTML = news.map(x => _drArt(x, items[x])).join('') +
    (nums.length ? `<div class="dr-sheet-nums"><b>숫자·자료</b><ul>${nums.map(x => { const s = (_drCur.sources || {})[x]; return `<li>${_drE(s ? s.label : x)}${s && s.url ? ` <a href="${_drE(s.url)}" target="_blank" rel="noopener">↗</a>` : ''}</li>`; }).join('')}</ul></div>` : '');
  const sh = document.getElementById('dr-sheet');
  sh.hidden = false; document.body.classList.add('dr-lock');
  document.getElementById('dr-sheet-x').focus();
}
function _drCloseSheet() {
  const sh = document.getElementById('dr-sheet');
  if (sh) sh.hidden = true;
  document.body.classList.remove('dr-lock');
}

document.addEventListener('click', e => {
  const b = e.target.closest('.dr-src');
  if (b) { e.preventDefault(); _drOpenSheet(b.dataset.src.split(',')); return; }
  if (e.target.id === 'dr-sheet' || e.target.id === 'dr-sheet-x') { _drCloseSheet(); return; }
  const a = e.target.closest('.dr-nav a');
  if (a) { e.preventDefault(); const t = document.getElementById(a.dataset.go); if (t) t.scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'start' }); }
});
document.addEventListener('keydown', e => { if (e.key === 'Escape') _drCloseSheet(); });

// 뉴스 탭의 「🌅 데일리 리포트」 칸 열기 (main.js 서브탭 전환·주소 #dr 에서 부름)
function openDailyReport(rid) {
  if (typeof switchView === 'function' && _currentView !== 'news') switchView('news');
  const btn = document.querySelector('.news-subtab[data-subtab="dr"]');
  window._drOpening = true;
  if (btn && !btn.classList.contains('active')) btn.click();
  window._drOpening = false;
  loadDailyReport(rid);
}
