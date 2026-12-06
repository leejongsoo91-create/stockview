// ── 🌅 데일리 리포트 (뉴스 탭 칸, 12-06) ──────────────────────────────────────────
// 개발 서버가 만든 리포트(Gemini 작성·Claude 검수)를 /api/daily-report 에서 읽어 그린다.
// 휴대폰에서 읽히게: 문장 속 근거 번호는 지우고 칸마다 「📰 기사 N」 버튼 하나 → 아래에서 올라오는 기사 창.
// 주소 #dr 또는 #dr-2026-12-07-morning 으로 바로 열린다(텔레그램 링크).
let _drList = [], _drCur = null, _drLoaded = false;

const _drE = s => _escHtml(s == null ? '' : s);
// 문장 속 근거 표시 (N54)·(I1, S2)·(해석) 지우기 — 근거는 버튼으로 따로 보여 준다
const _DR_ID = '(?:[NISMRD]\\d{1,3}|fear_greed|econ_calendar|breadth|kr_report_digest|kr_disclosures)';
const _drRe = new RegExp(`\\s*\\((?:${_DR_ID})(?:\\s*[,·/]\\s*${_DR_ID})*(?:\\s*등)?\\)`, 'g');
function _drClean(t) {
  return String(t == null ? '' : t).replace(_drRe, '').replace(/\s*\(해석\)/g, '').replace(new RegExp(`\\b${_DR_ID}\\s*(?:등에서|등)?\\s*`, 'g'), '').replace(/\s{2,}/g, ' ').trim();
}
function _drPct(v) {
  const x = Number(v);
  if (!isFinite(x)) return _drE(v);
  return `<span class="${x > 0 ? 'up' : x < 0 ? 'down' : ''}">${x > 0 ? '▲' : x < 0 ? '▼' : ''}${Math.abs(x).toFixed(2)}%</span>`;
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
  const kj = R.kr_judgment || {}, ind = kj.indicators || [];
  const cnt = v => ind.filter(x => x.verdict === v).length;
  const vc = { '우호': 'up', '부담': 'down', '중립': 'nu', '자료 없음': 'nu' };
  const H = [];
  const V2 = Array.isArray(R.stories) && R.stories.length > 0;   // 12-06 v2 = 사건 중심 틀(결정 013)
  // 고르기 + 제목
  H.push(`<div class="dr-top"><select id="dr-pick" aria-label="리포트 고르기">${_drList.map(x => `<option value="${_drE(x.id)}"${x.id === d.id ? ' selected' : ''}>${_drE(x.title)}</option>`).join('')}</select>
    <span class="dr-meta">${_drE(d.basis || '')} · 작성 ${_drE(d.writer)} · 검수 ${_drE(d.checker)}</span></div>`);
  // 섹션 바로가기
  H.push(`<nav class="dr-nav" aria-label="리포트 칸">${(V2 ? [['dr-s-judge', '국내 판단'], ['dr-s-story', '오늘의 이야기'], ['dr-s-watch', '볼 것'], ['dr-s-chg', '달라진 것'], ['dr-s-sec', '섹터'], ['dr-s-cal', '일정'], ['dr-s-trust', '성적표']]
    : [['dr-s-judge', '국내 판단'], ['dr-s-why', '원인'], ['dr-s-link', '국내 연결'], ['dr-s-chg', '달라진 것'], ['dr-s-sec', '섹터'], ['dr-s-mov', '종목'], ['dr-s-cal', '일정'], ['dr-s-art', '기사']]).map(([i, l]) => `<a href="#${i}" data-go="${i}">${l}</a>`).join('')}</nav>`);
  // 결론
  const sm = R.summary || {};
  H.push(`<section class="dr-hero"><h2>${_drE(_drClean(R.headline))}</h2>
    <p>${_drE(_drClean(sm.text || sm))} ${_drSrcBtn(sm.src)}</p>
    <div class="dr-nums">${idx('S&P 500', 'S&P500')}${idx('NASDAQ', '나스닥')}${idx('PHLX Semi', '필라 반도체')}${idx('VIX', 'VIX')}${idx('10Y Yield', '미 10년 금리')}${idx('USD/KRW', '원/달러')}${idx('KOSPI', '코스피')}${idx('KOSDAQ', '코스닥')}</div>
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
        <p>${_drE(_drClean(x.body))}</p><p class="dr-kr">🇰🇷 ${_drE(_drClean(x.kr).replace(/^🇰🇷\s*/, ''))}</p>
        <div class="dr-story-f">${nums.length ? _drSrcBtn(nums) : ''}${news.length ? `<details class="dr-srcs"><summary>📰 출처 기사 ${news.length}건</summary><ul>${news.map(id => { const s2 = d.sources[id]; return `<li><a href="${_drE(s2.url)}" target="_blank" rel="noopener">${_drE(tko[id] || s2.title_ko || s2.title)}</a><small>${_drE(s2.source)} · ${_drE(s2.kst)}</small></li>`; }).join('')}</ul></details>` : ''}</div></article>`; }).join('')}</section>`);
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
  H.push(`<section class="dr-sec" id="dr-s-scored"><h3>어젯밤 걸어 둔 것 — 결과</h3>${(R.scored || []).length ? R.scored.map(x => `<div class="dr-row"><b>${_drE(x.item)}</b> → ${_drE(_drClean(x.result))} <span class="dr-pill nu">${_drE(x.verdict || '')}</span></div>`).join('') : '<p class="dr-sub">첫 편이라 없음 — 다음부터 21:00 보고서에서 걸어 둔 것을 채점합니다.</p>'}</section>`);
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
    <ul class="dr-bars">${secs.map(x => { const r = SR[x.id]; return `<li><span class="dr-bn">${_drE(x.name)}</span><span class="dr-bt"><i class="${x.pct >= 0 ? 'up' : 'down'}" style="width:${(Math.abs(x.pct || 0) / mx * 50).toFixed(1)}%;${x.pct >= 0 ? 'left:50%' : 'right:50%'}"></i></span>${_drPct(x.pct)}${r ? `<small>${_drE(_drClean(r.reason))}</small>` : ''}</li>`; }).join('')}</ul></section>`);
  if (!V2) {
  // ⑧ 특징주 · ⑨ 리포트
  H.push(`<section class="dr-sec" id="dr-s-mov"><h3>특징주</h3>${(R.movers || []).map(x => `<div class="dr-row"><div class="dr-row-h"><b>${_drE(x.name)}</b><span>${_drE(x.chg)}</span></div><small>${_drE(_drClean(x.reason))}</small> ${_drSrcBtn(x.src)}</div>`).join('')}
    ${(R.reports || []).length ? `<h3 style="margin-top:18px">리포트</h3>${R.reports.map(x => `<div class="dr-row"><b>${_drE(x.stock)}</b><small>${_drE(_drClean(x.content))}</small> ${_drSrcBtn(x.src)}</div>`).join('')}` : ''}</section>`);
  }
  // ⑩ 일정
  const sc = R.schedule || {};
  H.push(`<section class="dr-sec" id="dr-s-cal"><h3>일정 <small>한국 시간</small></h3><div class="dr-chg">${[['kr', '🇰🇷 국내'], ['us', '🇺🇸 미국']].map(([k, l]) => `<div><h4>${l}</h4>${(sc[k] || []).length ? `<ul class="dr-cal">${sc[k].map(x => `<li><b>${_drE(x.time)}</b><span>${_drE(_drClean(x.text))}</span></li>`).join('')}</ul>` : '<p class="dr-sub">자료 없음</p>'}</div>`).join('')}</div></section>`);
  if (!V2) {
  // 📚 기사
  H.push(`<section class="dr-sec" id="dr-s-art"><h3>📚 오늘의 기사 <small>종목·주제별 · 누르면 펼침</small></h3>${(R.articles || []).map((g, gi) => `<details class="dr-grp"${gi < 2 ? ' open' : ''}><summary><b>${_drE(g.group)}</b>${g.chg ? `<span class="dr-gchg">${_drE(g.chg)}</span>` : ''}<small>${_drE(_drClean(g.one))} · ${(g.items || []).length}건</small></summary>
    ${(g.items || []).map(it => _drArt(it.src, it)).join('')}</details>`).join('')}</section>`);
  }
  // 신뢰성 자세히
  H.push(`<section class="dr-sec" id="dr-s-trust"><details id="dr-trust"><summary><h3 style="display:inline">📋 성적표 · 🔎 신뢰성 점검</h3></summary>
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
    ['dr-s-story', 'dr-s-scored', 'dr-s-chg', 'dr-s-sec'].forEach(id => { const e = document.getElementById(id); if (e) main.appendChild(e); });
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
