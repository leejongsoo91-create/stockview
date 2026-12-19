/* ═══════════════════════════════════════════════════════════════
   main.js — 뷰 전환, 홈 페이지, 티커 테이프, 공통 헬퍼
   ═══════════════════════════════════════════════════════════════ */

// ── 공통 헬퍼 ───────────────────────────────────────────────────────────────
function fmt$(n)  { return '$' + Number(n).toLocaleString('en-US', {minimumFractionDigits:2, maximumFractionDigits:2}); }
function fmtPct(n){ const s = n >= 0 ? '+' : ''; return s + n.toFixed(2) + '%'; }
function fmtVol(n){ if(n >= 1e9) return (n/1e9).toFixed(2)+'B'; if(n >= 1e6) return (n/1e6).toFixed(1)+'M'; return n.toLocaleString(); }
// 시가총액(단위: 10억 달러). 12-06: 1B 아래가 전부 「$0B」로 나와 → $380M · $4.2B · $85B · $3.12T
function fmtCap(n){
  if (n >= 1000) return '$' + (n / 1000).toFixed(2) + 'T';
  if (n >= 10) return '$' + n.toFixed(0) + 'B';
  if (n >= 1) return '$' + n.toFixed(1) + 'B';
  const m = n * 1000; return '$' + (m >= 10 ? m.toFixed(0) : m.toFixed(1)) + 'M';
}
function colorCls(n){ return n >= 0 ? 'up' : 'down'; }
// 상승·하락 색 = 국내 증권사식 (11-26) — 차트 캔버스(항상 어두움)·SVG용. CSS는 var(--up)/var(--down)
const C_UP = '#f04452', C_DN = '#3182f6';
function cUp(a) { return `rgba(240,68,82,${a})`; }
function cDn(a) { return `rgba(49,130,246,${a})`; }

// 국내 종목(005930.KS 등)은 가격이 원, 시가총액이 원 단위 — 달러 함수(fmt$/fmtCap)를 쓰면
// "$201,500.00", "$1838654600000.00T"처럼 나온다. 관심종목처럼 미국·국내가 섞이는 표에서 사용.
function isKrTicker(t) { return /\.(KS|KQ)$/.test(t || ''); }
// ── 종목 표시 이름 (11-24) ── 미국: 한글이름(티커) — 한글 이름이 없으면 짧은 영어 이름. 국내: 이름(코드)
function shortEnName(n) {
  let x = String(n || '').trim();
  for (let i = 0; i < 3; i++)
    x = x.replace(/,?\s+(Class [A-Z]|Common Stock|Ordinary Shares|American Depositary Shares|Inc\.?|Incorporated|Corporation|Corp\.?|Ltd\.?|Limited|plc|N\.V\.|S\.A\.|L\.P\.|LP)$/i, '').trim();
  return x || String(n || '');
}
// ── 실적 임박 배지 (11-25) — 이번 주·다음 주 미국 실적 캘린더에서 7일 안이면 'D-3 실적' ──
window._earnSoon = {};
async function loadEarnSoon() { try { window._earnSoon = await api('/api/earnings-soon') || {}; } catch {} }
function earnBadgeHtml(ticker) {
  const e = (window._earnSoon || {})[ticker];
  if (!e || e.days > 7) return '';
  const when = e.days === 0 ? '오늘' : `D-${e.days}`;
  const t = e.time === 'Before Open' ? '장 전' : e.time === 'After Close' ? '장 후' : '';
  return `<span class="earn-dn${e.days <= 2 ? ' hot' : ''}" title="실적 발표 ${e.date}${t ? ' ' + t : ''} — 발표 전후 주가가 크게 움직일 수 있어요">${when} 실적</span>`;
}
function usKoName(s) { return (s && (s.name_ko || shortEnName(s.name) || s.ticker)) || ''; }
function stockLabel(s) {
  if (!s) return '';
  if (s.code || isKrTicker(s.ticker)) return `${s.name || ''}(${s.code || (s.ticker || '').split('.')[0]})`;
  return `${usKoName(s)}(${s.ticker})`;
}
// 표의 이름 칸: 미국은 한글 이름 + 작은 영어 이름 둘째 줄, 국내는 이름 그대로. extra = 이름 뒤 배지
function stockNameCell(s, extra = '') {
  if (!s) return '';
  if (s.code || isKrTicker(s.ticker)) return `${_escHtml(s.name || '')}${extra}`;
  return `<span class="sn-main">${_escHtml(usKoName(s))}</span>${extra}` +
    (s.name_ko && s.name ? `<span class="sn-sub">${_escHtml(s.name)}</span>` : '');
}
function fmtKrw(v)     { return '₩' + Math.round(v).toLocaleString('ko-KR'); }
function fmtKrCap(v)   { return v >= 1e12 ? (v / 1e12).toFixed(1) + '조' : v >= 1e8 ? Math.round(v / 1e8) + '억' : '—'; }
// 종류: 국내는 서버 kind(네이버 주식·ETF·ETN 구분), 미국 섹터 ETF는 sector 'ETF'. 서버 시작 직후 kind가
// 아직 없으면 국내 업종 '기타'(ETF·ETN이 모여 있음)를 ETF로 추정
function stockKind(s) {
  if (!s) return 'stock';
  if (s.kind) return s.kind;
  if (s.sector === 'ETF') return 'etf';
  // 네이버 목록에 없는 국내 98개 중 업종 '기타' 65개는 만기·상장폐지 추정 ETF·ETN (11-06 확인)
  if (isKrTicker(s.ticker) && s.sector === '기타') return /ETN/.test(s.name || '') ? 'etn' : 'etf';
  return 'stock';
}
function kindBadgeHtml(s) {
  const k = stockKind(s);
  return k === 'stock' ? '' : `<span class="kind-badge kind-${k}">${k.toUpperCase()}</span>`;
}

// 시간외 현재가 표시 (11-20) — 서버가 정규장 밖 가격(국내 넥스트레이드·미국 프리/애프터)을 현재가로 쓴 종목에
// session('pre'|'after')·session_open(진행 중)·session_at(체결 시각, 그 시장 현지 시각)을 단다. 등락은 전일 정규장 종가 대비.
function sessTagHtml(s) {
  if (!s || !s.session) return '';
  const pre  = s.session === 'pre';
  const at   = String(s.session_at || '').slice(11, 16);
  const zone = isKrTicker(s.ticker || '') ? '' : '뉴욕 ';
  const tip  = `${pre ? '프리마켓' : '애프터마켓'} ${s.session_open ? '거래 중' : '마감'}${at ? ` · ${zone}${at} 체결` : ''}`
             + ' — 정규장 밖 가격, 등락은 전일 정규장 종가 대비';
  return `<span class="sess-tag sess-${pre ? 'pre' : 'after'}${s.session_open ? ' sess-live' : ''}" title="${tip}">${pre ? '프리' : '애프터'}</span>`;
}

function fmtPrice(v, ticker) { return isKrTicker(ticker) ? fmtKrw(v) : fmt$(v); }
// 변동액: 부호를 통화 기호 앞에 (+$1.20 / -₩18,000) — 기존 fmt$는 "$-6.56"으로 나왔음
function fmtChange(v, ticker) { return (v >= 0 ? '+' : '-') + fmtPrice(Math.abs(v), ticker); }

// ── 달러/원 환율 (포트폴리오 원화 환산용) ─────────────────────────────────────
// 홈 화면 "달러/원"과 같은 값(/api/indices의 USD/KRW, 서버가 30초마다 갱신)을 재사용한다.
// 받아오지 못하면 마지막으로 받은 값(localStorage)을 쓰고, 그것도 없으면 임시값 + 경고 표시.
const FX_KEY = 'stockview_fx_usdkrw';   // { rate, ts } — 새 키(기존 저장 데이터와 무관)
const FX_FALLBACK = 1350;
let _fx = null;   // { rate, ts, source: 'live' | 'saved' | 'fallback' }

function _setUsdKrwFromIndices(indices) {
  const r = (indices || []).find(x => x.name === 'USD/KRW');
  if (!r || !(r.value > 0)) return;
  _fx = { rate: r.value, ts: Date.now(), source: 'live' };
  try { localStorage.setItem(FX_KEY, JSON.stringify({ rate: r.value, ts: _fx.ts })); } catch {}
}

// 동기 조회 (이미 받아둔 값 → 저장된 값 → 임시값)
function usdKrw() {
  if (_fx) return _fx;
  try {
    const saved = JSON.parse(localStorage.getItem(FX_KEY));
    if (saved && saved.rate > 0) return (_fx = { ...saved, source: 'saved' });
  } catch {}
  return { rate: FX_FALLBACK, ts: 0, source: 'fallback' };
}

// 1분 이내 값이면 그대로, 아니면 서버에서 새로 받는다
async function fetchUsdKrw() {
  if (!_fx || _fx.source !== 'live' || Date.now() - _fx.ts > 60 * 1000) {
    try { _setUsdKrwFromIndices(await api('/api/indices')); } catch {}
  }
  return usdKrw();
}

// 원화 금액 표시 (부호 옵션: 손익처럼 +/-를 붙일 때)
function fmtKrwSigned(v, signed) { return (signed ? (v >= 0 ? '+' : '-') : (v < 0 ? '-' : '')) + fmtKrw(Math.abs(v)); }

// ── 한글 표시 변환표 ─────────────────────────────────────────────────────────
// 데이터 값(필터·정렬·localStorage 기준)은 영어 그대로 두고, 화면에 그릴 때만 한글로 바꾼다.
// 표에 없는 값은 원래 값을 그대로 보여준다. (KR 종목은 섹터가 이미 한글)
const SECTOR_KO = {
  'Basic Materials': '소재', 'Materials': '소재', 'Consumer Disc.': '경기소비재', 'Consumer Staples': '필수소비재',
  'Energy': '에너지', 'Finance': '금융', 'Healthcare': '헬스케어', 'Industrial': '산업재',
  'Real Estate': '부동산', 'Technology': '기술', 'Telecommunications': '통신', 'Communication': '통신',
  'Utilities': '유틸리티', 'Other': '기타', 'Index': '지수',
};
const INDUSTRY_KO = {
  'Accident &Health Insurance': '상해·건강보험', 'Advertising': '광고', 'Aerospace': '항공우주',
  'Agricultural Chemicals': '농업화학', 'Air Freight': '항공화물', 'Aluminum': '알루미늄', 'Apparel': '의류',
  'Apparel Retail': '의류 소매', 'Asset Mgmt': '자산운용', 'Auto & Home Supply Stores': '자동차·생활용품 소매',
  'Auto Dealers': '자동차 딜러', 'Auto Manufacturing': '자동차 제조', 'Auto Parts': '자동차 부품',
  'Automotive Aftermarket': '자동차 애프터마켓', 'Banks': '은행', 'Beverages': '음료', 'Biotech': '바이오',
  'Biotech/Pharma': '바이오·제약', 'Biotechnology: Commercial Physical & Biological Resarch': '바이오 연구서비스',
  'Biotechnology: In Vitro & In Vivo Diagnostic Substances': '진단 시약', 'Blank Checks': '스팩(SPAC)',
  'Books': '도서', 'Broadcasting': '방송', 'Building Materials': '건축자재', 'Building Products': '건축제품',
  'Building operators': '건물 운영', 'Business Services': '비즈니스 서비스', 'Cable/Media': '케이블·미디어',
  'Chemicals': '화학', 'Coal': '석탄', 'Comm Equipment': '통신장비', 'Comm. Services': '커뮤니케이션 서비스',
  'Commercial Banks': '상업은행', 'Computer peripheral equipment': '컴퓨터 주변기기',
  'Consumer Electronics/Appliances': '가전', 'Consumer Electronics/Video Chains': '가전·영상 유통',
  'Consumer Finance': '소비자 금융', 'Consumer Specialties': '소비자 전문용품', 'Consumer Svcs': '소비자 서비스',
  'Cosmetics': '화장품', 'Cybersecurity': '사이버보안', 'Defense Tech': '방산 기술',
  'Diversified Financial Services': '종합 금융서비스', 'Durable Goods': '내구재', 'E-Commerce': '전자상거래',
  'Electric Util.': '전력', 'Electrical': '전기장비', 'Electro Medical': '전자의료기기', 'Electronics': '전자',
  'Electronics Distribution': '전자부품 유통', 'Engineering': '엔지니어링', 'Entertainment': '엔터테인먼트',
  'Environmental Services': '환경 서비스', 'Finance': '금융', 'Finance Services': '금융 서비스',
  'Fluid Controls': '유체 제어', 'Food Distributors': '식품 유통', 'Food/Farming': '식품·농업',
  'Forest Products': '임산물', 'Garments and Clothing': '의류 제조', 'Gas Pipeline': '가스 파이프라인',
  'General Bldg Contractors - Nonresidential Bldgs': '비주거 건설', 'Grocery': '식료품 소매', 'Hardware': '하드웨어',
  'Health Services': '헬스 서비스', 'Heavy Equipment': '중장비', 'Home Furnishings': '가구·인테리어',
  'Home Improvement': '주택 개보수', 'Homebuilding': '주택건설', 'Hospitals': '병원', 'Hotels': '호텔',
  'IT Services': 'IT 서비스', 'Industrial Mach.': '산업기계', 'Integrated Freight & Logistics': '종합 물류',
  'Integrated Oil': '종합 석유', 'Investment Banking': '투자은행', 'Lab Instruments': '실험장비',
  'Life Insurance': '생명보험', 'Managed Health Care': '관리형 의료보험', 'Marine': '해운', 'Meat/Poultry/Fish': '육류·수산',
  'Med Devices': '의료기기', 'Medical Electronics': '의료전자', 'Medical Spec.': '전문 의료',
  'Medicinal Chemicals and Botanical Products': '의약 화학·생약', 'Metal Fab.': '금속가공', 'Mining': '광업',
  'Misc Corporate Leasing Services': '기업 리스', 'Misc Health and Biotechnology Services': '기타 헬스·바이오 서비스',
  'Miscellaneous manufacturing industries': '기타 제조', 'Motor Vehicles': '자동차', 'Movies/Entertainment': '영화·엔터',
  'Multi-Sector Companies': '복합기업', 'Natural Gas': '천연가스', 'Newspapers/Magazines': '신문·잡지',
  'Office Equipment/Supplies/Services': '사무용품·서비스', 'Oil & Gas': '석유·가스', 'Oil Machinery': '석유 장비',
  'Oil Refining/Marketing': '정유·판매', 'Oil Services': '석유 서비스', 'Ophthalmic Goods': '안과용품',
  'Ordnance And Accessories': '무기·탄약', 'Other': '기타', 'Other Metals and Minerals': '기타 금속·광물',
  'Other Pharmaceuticals': '기타 제약', 'P&C Insurance': '손해보험', 'Packaged Foods': '가공식품', 'Packaging': '포장재',
  'Paints/Coatings': '도료', 'Paper': '제지', 'Plastic Products': '플라스틱 제품', 'Pollution Control Equipment': '오염방지 장비',
  'Power Gen.': '발전', 'Precious Metals': '귀금속', 'Precision Instruments': '정밀기기', 'Prof. Services': '전문 서비스',
  'Professional and commerical equipment': '전문·상업용 장비', 'Publishing': '출판', 'REITs': '리츠', 'Railroads': '철도',
  'Real Estate': '부동산', 'Recreational Games/Products/Toys': '레저·게임·완구', 'Rental/Leasing Companies': '렌탈·리스',
  'Restaurants': '외식', 'Retail': '소매', 'Retail-Drug Stores and Proprietary Stores': '약국 소매',
  'Retail: Computer Software & Peripheral Equipment': '컴퓨터·SW 소매', 'Savings Banks': '저축은행',
  'Semiconductors': '반도체', 'Shoe Manufacturing': '신발 제조', 'Software': '소프트웨어', 'Spec. Industrial': '특수 산업재',
  'Specialty Chemicals': '특수화학', 'Specialty Foods': '특수식품', 'Specialty Insurance': '특수보험',
  'Specialty Retail': '전문 소매', 'Steel': '철강', 'Telecom Equip.': '통신장비', 'Textiles': '섬유', 'Tobacco': '담배',
  'Tools/Hardware': '공구', 'Transportation': '운송', 'Trucking': '트럭운송', 'Trusts': '신탁', 'Water': '수도',
  'Water Sewer Pipeline Comm & Power Line Construction': '인프라 건설', 'Wholesale Distributors': '도매',
};
const COUNTRY_KO = { 'USA': '미국', 'Korea': '한국', 'KR': '한국', 'US': '미국' };
const MOOD_KO    = { 'Bullish': '강세', 'Bearish': '약세', 'Neutral': '중립', 'Mixed': '혼조' };
function koSector(v)   { return SECTOR_KO[v]   || v; }
function koIndustry(v) { return INDUSTRY_KO[v] || v; }
function koCountry(v)  { return COUNTRY_KO[v]  || v; }
function koMood(v)     { return MOOD_KO[v]     || v; }

// 공포·탐욕 등급 (CSS 클래스는 영어 등급으로 만들고, 글자만 한글로)
const FG_KO = { 'Extreme Fear': '극단적 공포', 'Fear': '공포', 'Neutral': '중립', 'Greed': '탐욕', 'Extreme Greed': '극단적 탐욕' };
// 리포트 종류·실적 발표 시점·캔들 패턴 (데이터 값·CSS 클래스는 영어 그대로, 글자만 한글로)
const REPORT_TYPE_KO = { 'Earnings': '실적', 'Press Release': '보도자료', 'Fed': '연준' };
const EARN_TIME_KO   = { 'Before Open': '장 시작 전', 'After Close': '장 마감 후' };
const PATTERN_KO     = { 'Hammer': '망치형', 'Bullish Engulfing': '상승 장악형',
                         'Shooting Star': '유성형', 'Bearish Engulfing': '하락 장악형' };
function koReportType(v) { return REPORT_TYPE_KO[v] || v; }
function koEarnTime(v)   { return EARN_TIME_KO[v]   || v; }
function koPattern(v)    { return PATTERN_KO[v]     || v; }
function koFg(v) { if (!v) return v; const k = Object.keys(FG_KO).find(x => x.toLowerCase() === String(v).toLowerCase()); return k ? FG_KO[k] : v; }

// 지수·선물·환율 표시 이름 (데이터 키·차트 심볼은 영어 이름 그대로)
const INDEX_KO = {
  'NASDAQ': '나스닥', 'Dow Jones': '다우존스', 'Russell 2000': '러셀 2000', 'PHLX Semi': '필라델피아 반도체',
  'VIX': 'VIX(변동성)', 'WTI Crude': 'WTI 원유', 'Gold': '금', 'Bitcoin': '비트코인', '10Y Yield': '미 10년물 금리',
  'DXY': '달러인덱스', 'EUR/USD': '유로/달러', 'USD/JPY': '달러/엔', 'USD/KRW': '달러/원', 'KOSPI': '코스피', 'KOSDAQ': '코스닥',
  'US500': 'S&P 500 선물', 'US30': '다우 선물', 'US Tech 100': '나스닥100 선물',
};
function koIndex(v) { return INDEX_KO[v] || v; }

// 경제 일정 (서버 _ECO_EVENTS 이름: "CPI (Nov 2026)", "GDP Q3 2026 (Advance)" 형식)
const ECO_CAT_KO = { 'Fed Policy': '통화정책', 'Inflation': '물가', 'Employment': '고용', 'GDP': 'GDP', 'Consumer': '소비', 'Manufacturing': '제조업' };
const _ECO_EVENT_KO = {
  'CPI': '소비자물가지수(CPI)', 'PPI': '생산자물가지수(PPI)', 'PCE Price Index': 'PCE 물가지수',
  'Non-Farm Payrolls': '비농업 고용', 'Retail Sales': '소매판매', 'Consumer Confidence': '소비자신뢰지수',
  'ISM Manufacturing PMI': 'ISM 제조업 PMI', 'FOMC Rate Decision': 'FOMC 금리 결정',
};
const _MON_NUM = { Jan:1, Feb:2, Mar:3, Apr:4, May:5, Jun:6, Jul:7, Aug:8, Sep:9, Oct:10, Nov:11, Dec:12 };
function koEcoEvent(name) {
  const m = String(name || '').match(/^(.*?)(?:\s*\(([^)]*)\))?$/);
  let base = m[1], tail = m[2] || '';
  const gdp = base.match(/^GDP Q([1-4]) (\d{4})$/);
  base = gdp ? `GDP ${gdp[2]}년 ${gdp[1]}분기` : (_ECO_EVENT_KO[base] || base);
  const mt = tail.match(/^([A-Z][a-z]{2})(?: (\d{4}))?$/);
  if (mt && _MON_NUM[mt[1]]) tail = (mt[2] ? mt[2] + '년 ' : '') + _MON_NUM[mt[1]] + '월';
  else if (tail === 'Advance') tail = '속보치';
  return tail ? `${base} (${tail})` : base;
}

// api fetch 래퍼
// API 경로용 티커 인코딩 — Flask 경로에 '/'가 들어가면 404라 BRK/B → BRK-B로 보냄(서버가 되돌림)
function encTk(t) {
  return encodeURIComponent(String(t || '').replace(/\//g, '-'));
}

async function api(path) {
  const r = await fetch(path);
  if (!r.ok) throw new Error(r.status);
  return r.json();
}

// ── 내 데이터 서버 저장 (11-29) ───────────────────────────────────────────────────
// 화면 코드는 지금처럼 localStorage를 읽고 쓴다. 여기서 아래 키만 집 서버(/api/user-data)와 맞춘다 — 키·형식 그대로.
//  · 열 때: 서버 값을 받아 이 기기 값과 비교 → 서버가 새로우면 받고, 이 기기에서 바꾼 게 아직 안 올라갔으면 올림.
//    이 기기에서 처음 맞출 때(예전 브라우저 값이 있을 때)는 둘을 합쳐 올린다(지우지 않음).
//  · 바꿀 때: setItem을 가로채 0.6초 뒤 올림. 다른 기기가 먼저 바꿨으면(409) 합쳐서 다시 올림.
//  · 다시 볼 때(탭 전환·화면 켜기): 서버가 새로우면 받아 화면을 다시 그림.
//  서버에 못 닿으면 이 기기에만 저장하고(바뀐 표시 SVUD.dirty) 다음에 연결되면 올린다.
// 기기별 기록 SVUD = {ts: {키: 마지막으로 맞춘 서버 시각}, dirty: {키: 1}}, 기기 이름 SVDEV (기록용).
const _UD_KEYS = ['stockview_watchlist', 'stockview_watchlist_groups', 'stockview_watchlist_group_names', 'stockview_watchlist_notes',
  'stockview_portfolio', 'stockview_portfolio_groups', 'stockview_portfolio_group_names', 'stockview_portfolio_notes',
  'pt_history', 'stockview_news_bookmarks', 'stockview_price_alerts', 'stockview_chart_drawings', 'sc_presets'];
const _ud = { ready: false, off: false, applying: false, pending: new Set(), timer: null, busy: false };
const _lsSetRaw = Storage.prototype.setItem;
function _udMeta() {
  try { const m = JSON.parse(localStorage.getItem('SVUD') || '{}'); return { ts: m.ts || {}, dirty: m.dirty || {} }; }
  catch { return { ts: {}, dirty: {} }; }
}
function _udMetaSave(m) { try { _lsSetRaw.call(localStorage, 'SVUD', JSON.stringify(m)); } catch {} }
function _udDev() {
  let d = null;
  try { d = localStorage.getItem('SVDEV'); } catch {}
  if (!d) {
    d = (/Mobi|Android|iPhone/.test(navigator.userAgent) ? 'm-' : 'pc-') + Math.random().toString(36).slice(2, 8);
    try { _lsSetRaw.call(localStorage, 'SVDEV', d); } catch {}
  }
  return d;
}
Storage.prototype.setItem = function (k, v) {
  _lsSetRaw.call(this, k, v);
  if (this === window.localStorage && !_ud.applying && _UD_KEYS.includes(k)) {
    const m = _udMeta(); m.dirty[k] = 1; _udMetaSave(m);
    _ud.pending.add(k);
    clearTimeout(_ud.timer);
    _ud.timer = setTimeout(_udFlush, 600);
  }
};
// 두 값 합치기 — 목록은 겹치는 것 빼고 더함, 객체는 키별로 (win 쪽이 이김). 손익 기록(pt_history)은 시각 순 200개.
function _udMerge(key, winRaw, loseRaw) {
  let w, l;
  try { w = JSON.parse(winRaw); l = JSON.parse(loseRaw); } catch { return winRaw; }
  if (Array.isArray(w) && Array.isArray(l)) {
    const id = x => (x && typeof x === 'object') ? String(x.id ?? x.name ?? x.ts ?? JSON.stringify(x)) : JSON.stringify(x);
    const seen = new Set(w.map(id));
    let out = w.concat(l.filter(x => !seen.has(id(x))));
    if (key === 'pt_history') out = out.sort((a, b) => (a.ts || 0) - (b.ts || 0)).slice(-200);
    return JSON.stringify(out);
  }
  if (w && l && typeof w === 'object' && typeof l === 'object') return JSON.stringify({ ...l, ...w });
  return winRaw;
}
function _udApply(key, raw) {
  _ud.applying = true;
  try { localStorage.setItem(key, raw); } finally { _ud.applying = false; }
}
async function _udPut(key, value, base) {
  const r = await fetch('/api/user-data/' + encodeURIComponent(key), {
    method: 'PUT', headers: { 'Content-Type': 'application/json', 'X-SV-Device': _udDev() },
    body: JSON.stringify({ value, base }),
  });
  return { status: r.status, d: await r.json().catch(() => ({})) };
}
async function _udFlush() {
  if (!_ud.ready || _ud.busy || !_ud.pending.size) return;
  _ud.busy = true;
  let changed = false;
  try {
    for (const key of [..._ud.pending]) {
      _ud.pending.delete(key);
      const m = _udMeta();
      let value = localStorage.getItem(key);
      if (value == null) continue;
      let res = null;
      try {
        res = await _udPut(key, value, m.ts[key] || 0);
        if (res.status === 200 && res.d.conflict) {        // 다른 기기가 먼저 바꿈 → 이 기기 것이 이기게 합쳐 다시
          value = _udMerge(key, value, res.d.value);
          if (value !== localStorage.getItem(key)) { _udApply(key, value); changed = true; }
          res = await _udPut(key, value, res.d.ts);
        }
      } catch { res = null; }
      if (res && res.status === 200 && res.d.ts && !res.d.conflict) {
        const m2 = _udMeta(); m2.ts[key] = res.d.ts; delete m2.dirty[key]; _udMetaSave(m2);
        _ud.off = false;
      } else {
        _ud.pending.add(key); _ud.off = true;              // 바뀜 표시(dirty)는 남김 → 다음 기회(다시 볼 때)에
        break;
      }
    }
  } finally { _ud.busy = false; }
  if (changed) _udRefreshViews();
}
// 이 브라우저의 내 데이터 주인(SVUID)이 바뀌었으면(같은 PC를 다른 사람이 씀) 이 기기 값을 버리고 서버 것만 — 다른 사람 목록과 섞이지 않게 (11-29).
// 처음(SVUID 없음)엔 관리자만 예전 브라우저 값을 합치고, 손님은 서버 것만 받는다(관리자가 쓰던 PC의 값이 손님 칸으로 가지 않게).
function _udClearLocal() {
  _ud.applying = true;
  try { for (const k of _UD_KEYS) localStorage.removeItem(k); localStorage.removeItem('SVUD'); } catch {}
  finally { _ud.applying = false; }
  _ud.pending.clear();
}
function _udOwnerSwitch(uid) {
  if (!uid) return;
  let prev = null;
  try { prev = localStorage.getItem('SVUID'); } catch {}
  if ((prev && prev !== uid) || (!prev && uid !== 'owner')) _udClearLocal();
  try { _lsSetRaw.call(localStorage, 'SVUID', uid); } catch {}
}
// 저장소들이 들고 있던 값을 버리고 지금 탭을 다시 그림
function _udRefreshViews() {
  try { WL._tickers = null; } catch {}
  try { PT._data = null; } catch {}
  try { NB._map = null; } catch {}
  for (const f of [() => WLN, () => PTN, () => WLG, () => PTG]) {
    try { const o = f(); o._map = null; if ('_names' in o) o._names = null; } catch {}
  }
  // 내 데이터를 보여 주는 탭만 다시 그림 (차트 그리기·알림·프리셋은 다음에 열 때 새 값)
  try {
    if (_currentView === 'watchlist') initWatchlist();
    else if (_currentView === 'portfolio') initPortfolio();
    else if (_currentView === 'brief' && typeof refreshBriefNow === 'function') refreshBriefNow();
  } catch {}
}
async function _udSync(first) {
  let srv;
  try {
    const r = await fetch('/api/user-data', { cache: 'no-store' });
    if (!r.ok) throw new Error(r.status);
    const j = await r.json();
    srv = j.keys || {};
    _udOwnerSwitch(j.uid);
  } catch {
    _ud.off = true;
    if (first) { _ud.ready = true; }
    return;
  }
  _ud.off = false;
  const m = _udMeta();
  let changed = false;
  for (const key of _UD_KEYS) {
    const s = srv[key], local = localStorage.getItem(key), seen = m.ts[key], dirty = m.dirty[key];
    if (!s) { if (local != null) _ud.pending.add(key); continue; }
    if (local === s.value) { m.ts[key] = s.ts; delete m.dirty[key]; continue; }
    if (local == null) { _udApply(key, s.value); m.ts[key] = s.ts; changed = true; continue; }
    if (seen === undefined) {                                // 이 기기에서 처음 맞춤 → 서버 값에 이 기기 값을 더해 올림
      const merged = _udMerge(key, s.value, local);
      _udApply(key, merged); m.ts[key] = s.ts; changed = true;
      if (merged !== s.value) _ud.pending.add(key);
      continue;
    }
    if (s.ts > seen) {                                       // 다른 기기가 바꿈
      if (dirty) { _udApply(key, _udMerge(key, local, s.value)); _ud.pending.add(key); }
      else _udApply(key, s.value);
      m.ts[key] = s.ts; changed = true;
    } else if (dirty) _ud.pending.add(key);                  // 이 기기에서 바꾼 게 아직 안 올라감
  }
  _udMetaSave(m);
  _ud.ready = true;
  if (changed && !first) _udRefreshViews();
  if (changed && first) setTimeout(_udRefreshViews, 0);
  if (_ud.pending.size) _udFlush();
}
_udSync(true);
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible' && _ud.ready && !_ud.busy) { _udSync(false); }
});

// ── 로그아웃 버튼 (11-29) — 외부 주소(Cloudflare Access 로그인 뒤)로 열었을 때만 보임.
// 집 안 주소(127.0.0.1·localhost·Tailscale *.ts.net)는 로그인이 없으니 숨김. 도메인은 코드에 안 씀 — 지금 주소에서 계산.
// 지울 것 세 가지(결정 011): 로그인 페이지(Authelia) 기억 · 이 주소의 Cloudflare 로그인 · Cloudflare 팀 로그인.
// 팀 로그인이 남으면 비밀번호 없이 조용히 다시 들어와진다(11-29 실험). 그런데 Cloudflare 로그아웃은 끝 화면("로그아웃되었습니다")이
// 고정이라 같은 창에서 하면 거기서 멈춤 → 작은 창에서 Cloudflare 로그아웃 → 이 창은 Authelia 로그아웃 → 사이트 처음 → 아이디·비밀번호 화면.
// 안전장치: 다시 들어왔는데 로그인 증명 값(sess)이 로그아웃 전과 같으면(=조용히 재입장) 같은 창에서 원래 방식으로 한 번 더.
// 작은 창이 막히면 원래 방식(Authelia → Cloudflare 로그아웃 화면에서 버튼 한 번).
// 로그아웃 때 이 브라우저의 내 데이터 사본도 지움 — 남의 PC에 관심종목·포트폴리오가 남지 않게 (서버 것은 그대로).
// 손님(관리자 아닌 로그인)이면 모의투자 메뉴를 숨기고, 위쪽에 로그인한 이메일 표시 (11-29 가족·지인 함께 쓰기).
const _SVLO = 'svLogoutSess';
let _svSess = null;
const _svWait = ms => new Promise(r => setTimeout(r, ms));
// 로그인 상태: 객체(로그인됨) · null(로그아웃됨 — Cloudflare가 로그인으로 돌려보내거나 증명 거절) · undefined(모름 — 네트워크·520)
async function _svMe() {
  try {
    const r = await fetch('/api/me', { cache: 'no-store', redirect: 'manual' });
    if (r.type === 'opaqueredirect' || r.status === 401 || r.status === 403) return null;
    return r.ok ? await r.json() : undefined;
  } catch { return undefined; }
}
async function _svLogout(ev, b) {
  const w = window.open(`${location.origin}/cdn-cgi/access/logout`, 'svlogout', 'popup,width=480,height=560');
  if (!w) return;                                    // 창이 막힘 → 링크 그대로(원래 방식)
  ev.preventDefault();
  b.textContent = '⏳'; b.title = '로그아웃 중…'; document.body.style.cursor = 'progress';
  const t0 = Date.now();
  let gone = false;
  while (Date.now() - t0 < 25000) {                  // 이 주소의 Cloudflare 로그인이 지워질 때까지 (보통 1~3초)
    await _svWait(700);
    if (await _svMe() === null) { gone = true; break; }
  }
  if (!gone) { try { w.close(); } catch {} location.href = b.href; return; }
  await _svWait(2500);                               // 바로 다음 단계인 팀 로그인 지우기까지 여유
  try { w.close(); } catch {}
  try { sessionStorage.setItem(_SVLO, JSON.stringify({ sess: _svSess || '?', at: Date.now() })); } catch {}
  const base = location.hostname.replace(/^(dev|term)\./, '');
  location.href = `https://login.${base}/logout?rd=${encodeURIComponent(location.origin + '/')}`;
}
document.addEventListener('DOMContentLoaded', () => {
  const h = location.hostname;
  const local = h === '127.0.0.1' || h === 'localhost' || h.endsWith('.ts.net') || /^\d+\.\d+\.\d+\.\d+$/.test(h);
  const b = document.getElementById('logout-btn');
  if (b && !local) {
    b.hidden = false;
    const base = h.replace(/^(dev|term)\./, '');
    const cfLogout = `${location.origin}/cdn-cgi/access/logout`;
    b.href = `https://login.${base}/logout?rd=${encodeURIComponent(cfLogout)}`;
  }
  if (b) b.addEventListener('click', ev => {
    _udClearLocal(); try { localStorage.removeItem('SVUID'); } catch {}
    if (!local) _svLogout(ev, b);
  });
  let lo = null;
  try { lo = JSON.parse(sessionStorage.getItem(_SVLO) || 'null'); sessionStorage.removeItem(_SVLO); } catch {}
  fetch('/api/me', { cache: 'no-store' }).then(r => r.ok ? r.json() : null).then(me => {
    if (!me) return;
    _svSess = me.sess || null;
    // 방금 로그아웃했는데 같은 로그인으로 조용히 다시 들어와졌으면 → 원래 방식으로 끝까지 로그아웃
    if (b && !local && lo && Date.now() - lo.at < 120000 && me.email && (lo.sess === '?' || lo.sess === me.sess)) { location.replace(b.href); return; }
    if (me.email && b) b.title = `${me.email} — 로그아웃 (이 기기의 로그인을 끝냅니다)`;
    const who = document.getElementById('sv-who');
    if (who && me.email) { who.textContent = me.email.split('@')[0]; who.title = me.email + (me.owner ? ' (관리자)' : ''); who.hidden = false; }
    if (!me.owner) {
      document.body.classList.add('sv-guest');
      try { if (typeof _pp !== 'undefined' && _pp.on) _ppSetMode(false, true); } catch {}
      try { _lsSetRaw.call(localStorage, 'PPM', '0'); } catch {}
      try { if (_currentView === 'paper') switchView('home'); } catch {}
    }
  }).catch(() => {});
});

// ── localStorage 저장소 팩토리 (Watchlist / Portfolio 공용) ─────────────────────
// 메모/목표가 저장소: 티커 -> {memo, target}. WLN(watchlist.js) / PTN(portfolio.js)이 이걸로 생성됨.
function makeNotesStore(key) {
  return {
    _map: null,
    load() {
      if (this._map) return this._map;
      try { this._map = JSON.parse(localStorage.getItem(key) || '{}'); }
      catch { this._map = {}; }
      return this._map;
    },
    save() { localStorage.setItem(key, JSON.stringify(this._map)); },
    get(ticker) { return this.load()[ticker] || {}; },
    setMemo(ticker, memo) {
      const m = this.load();
      const cur = { ...(m[ticker] || {}) };
      if (memo) cur.memo = memo; else delete cur.memo;
      if (Object.keys(cur).length) m[ticker] = cur; else delete m[ticker];
      this.save();
    },
    setTarget(ticker, target) {
      const m = this.load();
      const cur = { ...(m[ticker] || {}) };
      const n = parseFloat(target);
      if (target !== '' && Number.isFinite(n)) cur.target = n; else delete cur.target;
      if (Object.keys(cur).length) m[ticker] = cur; else delete m[ticker];
      this.save();
    },
  };
}

// 그룹 저장소: 티커 -> 그룹명(없으면 미분류) + 종목 미배정 상태에서도 유지되는 그룹명 목록.
// WLG(watchlist.js) / PTG(portfolio.js)가 이걸로 생성됨.
function makeGroupStore(key, namesKey) {
  return {
    _map: null,
    _names: null,
    load() {
      if (this._map) return this._map;
      try { this._map = JSON.parse(localStorage.getItem(key) || '{}'); }
      catch { this._map = {}; }
      return this._map;
    },
    save() { localStorage.setItem(key, JSON.stringify(this._map)); },
    get(ticker) { return this.load()[ticker] || ''; },
    set(ticker, group) {
      const m = this.load();
      if (group) { m[ticker] = group; this.addGroupName(group); } else delete m[ticker];
      this.save();
    },
    remove(ticker) { this.set(ticker, ''); },
    loadNames() {
      if (this._names) return this._names;
      try { this._names = JSON.parse(localStorage.getItem(namesKey) || '[]'); }
      catch { this._names = []; }
      return this._names;
    },
    saveNames() { localStorage.setItem(namesKey, JSON.stringify(this._names)); },
    addGroupName(name) {
      const names = this.loadNames();
      if (!names.includes(name)) { names.push(name); this.saveNames(); }
    },
    // 저장된 그룹명 + 현재 종목에 실제 배정된 그룹명을 합쳐 정렬 반환
    allGroups(tickers) {
      const m = this.load();
      const set = new Set(this.loadNames());
      tickers.forEach(t => { if (m[t]) set.add(m[t]); });
      return [...set].sort();
    },
  };
}

// ── CSV 헬퍼 (Watchlist / Portfolio 내보내기·가져오기 공용) ─────────────────────
// 셀에 쉼표·따옴표·줄바꿈이 있으면 "..."로 감싸고 내부 "는 ""로 이스케이프
function _csvCell(v) {
  const s = String(v ?? '');
  return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}
// 따옴표로 감싼 필드(내부 쉼표 포함) 인식하는 한 줄 파서
// CSV 가져오기: 머리글 이름 후보(한글·영어) 중 처음 찾은 열 번호, 없으면 -1
// (예전에 내보낸 영어 머리글 파일도 계속 읽히게)
function _csvColIndex(header, names) {
  for (const n of names) { const i = header.indexOf(n.toLowerCase()); if (i !== -1) return i; }
  return -1;
}

// 파일 이름용 오늘 날짜 (toISOString은 UTC라 한국 오전 9시 전에는 어제 날짜가 됐음)
function _localDateStr() {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

function _csvSplitLine(line) {
  const out = [];
  let cur = '', inQ = false;
  for (let i = 0; i < line.length; i++) {
    const c = line[i];
    if (inQ) {
      if (c === '"') {
        if (line[i + 1] === '"') { cur += '"'; i++; }
        else inQ = false;
      } else cur += c;
    } else if (c === '"') {
      inQ = true;
    } else if (c === ',') {
      out.push(cur); cur = '';
    } else {
      cur += c;
    }
  }
  out.push(cur);
  return out;
}

// ── 다중종목 비교차트 (6번, Watchlist/Portfolio 공용) ───────────────────────────
const _cmpSel = { wl: new Set(), pt: new Set() };

function _cmpCheckboxHtml(scope, ticker) {
  const checked = _cmpSel[scope].has(ticker) ? ' checked' : '';
  return `<input type="checkbox" class="cmp-check" title="비교차트에 추가"${checked}
    onclick="event.stopPropagation(); _cmpToggle('${scope}','${ticker}',this)">`;
}

function _cmpToggle(scope, ticker, checkbox) {
  const set = _cmpSel[scope];
  if (checkbox.checked) {
    if (set.size >= 5) {
      alert('비교차트는 최대 5개 종목까지 선택할 수 있습니다.');
      checkbox.checked = false;
      return;
    }
    set.add(ticker);
  } else {
    set.delete(ticker);
  }
  _cmpUpdateBar(scope);
}

function _cmpUpdateBar(scope) {
  const bar = document.getElementById(`${scope}-cmp-bar`);
  if (!bar) return;
  const n = _cmpSel[scope].size;
  bar.style.display = n > 0 ? '' : 'none';
  const label = document.getElementById(`${scope}-cmp-count`);
  if (label) label.textContent = `${n}개 선택됨 (2~5개)`;
}

function _cmpClear(scope) {
  _cmpSel[scope].clear();
  const viewId = scope === 'wl' ? 'view-watchlist' : 'view-portfolio';
  document.querySelectorAll(`#${viewId} .cmp-check`).forEach(b => b.checked = false);
  _cmpUpdateBar(scope);
}

function _cmpOpenFromScope(scope) {
  const tickers = [..._cmpSel[scope]];
  if (tickers.length < 2) { alert('비교하려면 2개 이상 선택하세요.'); return; }
  openCompareChart(tickers);
}

const _CMP_COLORS = ['#58a6ff', '#3fb950', '#ff7b72', '#d2a522', '#bc8cff'];

async function openCompareChart(tickers) {
  const modal = document.getElementById('compare-modal');
  const area  = document.getElementById('cmp-chart-area');
  if (!modal || !area) return;
  modal.style.display = 'flex';
  area.innerHTML = '<div class="wl-loading">차트 불러오는 중...</div>';

  try {
    const seriesList = await Promise.all(tickers.map(t =>
      api(`/api/chart/${encTk(t)}?interval=1d&period=6mo`)
        .then(rows => ({ ticker: t, rows: Array.isArray(rows) ? rows : [] }))
        .catch(() => ({ ticker: t, rows: [] }))
    ));
    const valid = seriesList.filter(s => s.rows.length >= 2);
    if (valid.length < 2) {
      area.innerHTML = '<div class="wl-loading">비교할 데이터가 부족합니다.</div>';
      return;
    }
    // 종목마다 거래일(휴장일)이 달라 공통 날짜만 교집합으로 정렬 비교
    const dateSets = valid.map(s => new Set(s.rows.map(r => r.time)));
    const commonDates = valid[0].rows.map(r => r.time)
      .filter(d => dateSets.every(set => set.has(d)))
      .sort();
    if (commonDates.length < 2) {
      area.innerHTML = '<div class="wl-loading">겹치는 거래일이 부족합니다(US·KR 혼합 비교 시 발생 가능).</div>';
      return;
    }
    const norm = valid.map(s => {
      const closeMap = {};
      s.rows.forEach(r => { closeMap[r.time] = r.close; });
      const base = closeMap[commonDates[0]];
      return commonDates.map(d => (closeMap[d] / base - 1) * 100);
    });
    _renderCompareSvg(valid.map(s => s.ticker), commonDates, norm);
  } catch (e) {
    area.innerHTML = '<div class="wl-loading">데이터 로드 실패. 잠시 후 다시 시도하세요.</div>';
  }
}

function closeCompareChart() {
  const modal = document.getElementById('compare-modal');
  if (modal) modal.style.display = 'none';
}

function _renderCompareSvg(tickers, dates, norm) {
  const area = document.getElementById('cmp-chart-area');
  if (!area) return;
  const W = area.clientWidth || 640;
  const H = 320;
  const PAD = { t: 20, r: 90, b: 30, l: 46 };
  const iW = W - PAD.l - PAD.r;
  const iH = H - PAD.t - PAD.b;

  const allVals = norm.flat().concat([0]);
  const minV = Math.min(...allVals);
  const maxV = Math.max(...allVals);
  const vRange = (maxV - minV) || 1;

  const xScale = i => PAD.l + (dates.length > 1 ? (i / (dates.length - 1)) * iW : 0);
  const yScale = v => PAD.t + iH - ((v - minV) / vRange) * iH;
  const zeroY  = yScale(0);

  const lines = tickers.map((t, ti) => {
    const color  = _CMP_COLORS[ti % _CMP_COLORS.length];
    const series = norm[ti];
    const pts    = series.map((v, i) => `${xScale(i)},${yScale(v)}`).join(' ');
    const lastV  = series[series.length - 1];
    return `
      <polyline points="${pts}" fill="none" stroke="${color}" stroke-width="1.8"/>
      <text x="${xScale(dates.length - 1) + 4}" y="${yScale(lastV) + 4}" font-size="11" fill="${color}" font-weight="600">${t} ${lastV >= 0 ? '+' : ''}${lastV.toFixed(1)}%</text>`;
  }).join('');

  const fmtDate = d => new Date(d).toLocaleDateString('ko-KR', { month: 'numeric', day: 'numeric' });

  area.innerHTML = `<svg width="${W}" height="${H}" style="overflow:visible">
    <line x1="${PAD.l}" y1="${zeroY}" x2="${PAD.l + iW}" y2="${zeroY}" stroke="var(--border)" stroke-width="1" stroke-dasharray="3,3"/>
    <text x="${PAD.l - 4}" y="${zeroY + 4}" text-anchor="end" font-size="10" fill="var(--muted)">0%</text>
    ${lines}
    <text x="${PAD.l}" y="${H - 6}" text-anchor="start" font-size="10" fill="var(--muted)">${fmtDate(dates[0])}</text>
    <text x="${PAD.l + iW}" y="${H - 6}" text-anchor="end" font-size="10" fill="var(--muted)">${fmtDate(dates[dates.length - 1])}</text>
    <line x1="${PAD.l}" y1="${PAD.t}" x2="${PAD.l}" y2="${PAD.t + iH}" stroke="var(--border)" stroke-width="1"/>
    <line x1="${PAD.l}" y1="${PAD.t + iH}" x2="${PAD.l + iW}" y2="${PAD.t + iH}" stroke="var(--border)" stroke-width="1"/>
  </svg>`;
}

// ── 오늘의 신호 맵 (Watchlist/Portfolio 공용) ──────────────────────────────────
// { ticker: {direction:'buy'|'sell', score, term} } — 하루에 1회, 날짜 바뀌면 재조회
let _dailySignalMap = null;
let _dailySignalMapDate = null;

async function loadDailySignalMap() {
  const today = new Date().toDateString();
  if (_dailySignalMap && _dailySignalMapDate === today) return _dailySignalMap;
  const map = {};
  try {
    const data = await api('/api/daily-signals');
    ['us', 'kr'].forEach(mkt => {
      const d = data[mkt] || {};
      (d.buy  || []).forEach(s => { map[s.ticker] = { ...s, direction: 'buy'  }; });
      (d.sell || []).forEach(s => { map[s.ticker] = { ...s, direction: 'sell' }; });
    });
  } catch {}
  _dailySignalMap = map;
  _dailySignalMapDate = today;
  return map;
}

// 신호 연속 유지일수 배지 — Brief/Watchlist/Portfolio 공용(main.js가 여러 탭 공유 유틸 위치)
function _heldBadgeHtml(s) {
  if (s.held_days == null) return '';
  if (s.is_new) return '<span class="brief-held-badge new">NEW</span>';
  return `<span class="brief-held-badge">${s.held_days}일째</span>`;
}

// 주봉 추세 배지 — 13주 이동평균 대비 상승/하락(신호가 있는 종목만 값 존재)
function _weeklyTrendBadgeHtml(s) {
  if (s.weekly_trend == null || s.weekly_trend === 0) return '';
  const up = s.weekly_trend > 0;
  return `<span class="wk-trend-badge ${up ? 'up' : 'down'}" title="주봉 13주 이동평균 대비 ${up ? '상승' : '하락'}">주봉${up ? '↑' : '↓'}</span>`;
}

function signalBadgeHtml(ticker, map) {
  const s = map[ticker];
  if (!s) return '<span class="sig-badge-none">—</span>';
  const cls   = s.direction === 'buy' ? 'buy' : 'sell';
  const label = s.direction === 'buy' ? '▲매수' : '▼매도';
  return `<span class="sig-badge ${cls}" title="${s.term} 신호 · 점수 ${s.score}">${label} <span class="sig-badge-term">${s.term}</span></span>${_heldBadgeHtml(s)}${_weeklyTrendBadgeHtml(s)}`;
}

// ── 뷰 전환 ─────────────────────────────────────────────────────────────────
let _heatmapInited   = false;
let _screenerInited  = false;
let _chartInited     = false;
let _newsInited      = false;
let _briefInited     = false;
let _watchlistInited = false;
let _portfolioInited = false;
let _earningsInited  = false;

function switchView(name) {
  if (name === 'paper' && document.body.classList.contains('sv-guest')) name = 'home';   // 손님은 모의투자 없음 (11-29)
  _currentView = name;
  document.querySelectorAll('.view').forEach(v => v.classList.remove('active'));
  document.querySelectorAll('.nav-btn').forEach(b => b.classList.remove('active'));
  document.getElementById('view-' + name).classList.add('active');
  document.querySelector(`.nav-btn[data-view="${name}"]`).classList.add('active');
  _navMoreSync(name);
  _pageHead(name);

  // 다른 탭으로 이동 시 각 탭 타이머 중지
  if (name !== 'screener' && typeof stopScreenerRefresh === 'function') {
    stopScreenerRefresh();
  }
  if (name !== 'chart'     && typeof stopChartTimers       === 'function') stopChartTimers();
  if (name !== 'portfolio' && typeof stopPortfolioRefresh  === 'function') stopPortfolioRefresh();
  if (name !== 'brief'     && typeof stopBriefTimers       === 'function') stopBriefTimers();
  if (name !== 'cond'      && typeof stopCondSearch        === 'function' && !document.body.classList.contains('cs-dock')) stopCondSearch();

  // 첫 진입 시 각 탭 초기화 (스크리너는 매번 재로드)
  if (name === 'screener')                        { initScreener();  _screenerInited  = true; }
  if (name === 'heatmap'  && !_heatmapInited)     { initHeatmap();   _heatmapInited   = true; }
  if (name === 'chart'    && !_chartInited)       { initChart();     _chartInited     = true; }
  if (name === 'news'     && !_newsInited)        { initNews();      _newsInited      = true; }
  if (name === 'brief') {
    if (!_briefInited) { initBrief(); _briefInited = true; }
    else if (typeof onBriefEnter === 'function') onBriefEnter();
  }
  if (name === 'earnings' && !_earningsInited)   { initEarnings();  _earningsInited  = true; }
  // 워치리스트는 진입할 때마다 최신 데이터로 갱신
  if (name === 'watchlist')  { initWatchlist();  _watchlistInited  = true; }
  if (name === 'portfolio')  { initPortfolio(); _portfolioInited  = true; }
  if (name === 'cond' && typeof initCondSearch === 'function') initCondSearch();   // 🎯 조건검색 (11-26)
  if (typeof paperOnView === 'function') paperOnView(name);   // 💹 모의투자: 차트를 옮겨 붙이고, 나가면 되돌림 (11-26)
  _rtSubscribe();   // 탭을 바꾸면 보는 종목도 바로 알려준다
}

// 차트 탭으로 이동 + 종목 로드 (다른 탭에서 호출)
function navigateToChart(ticker) {
  switchView('chart');
  if (!_chartInited) { initChart(); _chartInited = true; }
  loadChart(ticker);
}

// ── 시장 상태 배지 ───────────────────────────────────────────────────────────
function renderMarketStatus() {
  const etStr = new Date().toLocaleString('en-US', { timeZone: 'America/New_York' });
  const et    = new Date(etStr);
  const day   = et.getDay();
  const mins  = et.getHours() * 60 + et.getMinutes();
  const timeStr = '뉴욕 ' + et.toLocaleTimeString('ko-KR', { hour: '2-digit', minute: '2-digit', hour12: true });

  let statusKey, label;
  if (day === 0 || day === 6) {
    statusKey = 'closed'; label = '장 마감';
  } else if (mins >= 9 * 60 + 30 && mins < 16 * 60) {
    statusKey = 'open';   label = '정규장';
  } else if (mins >= 4 * 60 && mins < 9 * 60 + 30) {
    statusKey = 'pre';    label = '프리마켓';
  } else if (mins >= 16 * 60 && mins < 20 * 60) {
    statusKey = 'after';  label = '애프터마켓';
  } else {
    statusKey = 'closed'; label = '장 마감';
  }

  const el = document.getElementById('market-status');
  if (el) el.innerHTML = `<span class="market-status-badge mkt-${statusKey}"><span class="mkt-dot"></span>${label}</span>`;
  const timeEl = document.getElementById('home-et-time');
  if (timeEl) timeEl.textContent = timeStr;
}

// ── 섹터 퍼포먼스 가로 칩 스트립 ────────────────────────────────────────────
let _homeStocks   = [];
let _sectorPeriod = '1d';

// ── 서버 시작 직후 예시 데이터 걸러내기 (11-17, A안) ─────────────────────────
// 서버는 켜지자마자 app.py의 예시 종목 59개(가짜 가격)를 /api/stocks로 돌려주고, 실제 목록(5,000개,
// 실패 시 S&P 500 503개)은 수십 초 뒤 들어온다. 200개 미만이면 예시로 보고 홈에 "불러오는 중"을 띄운 뒤
// 5초마다 다시 요청한다(서버의 stocks_update 신호를 재연결 전에 놓쳐도 저절로 고쳐지도록). 최대 2분.
const _US_REAL_MIN = 200;
function _isPlaceholderUs(stocks) { return !Array.isArray(stocks) || stocks.length < _US_REAL_MIN; }
const _usWait = { timer: null, tries: 0, gaveUp: false };
function _waitRealUs() {
  if (_usWait.timer || _usWait.gaveUp) return;
  _usWait.tries = 0;
  _usWait.timer = setInterval(async () => {
    if (++_usWait.tries > 24) {   // 5초 × 24 = 2분
      clearInterval(_usWait.timer); _usWait.timer = null; _usWait.gaveUp = true;
      if (_currentView === 'home') { _renderTop(); renderMarketStatBar(_homeStocks); }
      return;
    }
    try {
      const s = await api('/api/stocks');
      if (_isPlaceholderUs(s)) return;
      clearInterval(_usWait.timer); _usWait.timer = null;
      _refreshCurrentView();
    } catch {}
  }, 5000);
}
function _usWaitMsg() {
  return _usWait.gaveUp ? '미국 종목을 아직 받지 못했습니다 — 잠시 뒤 새로고침해 보세요' : '실제 데이터 불러오는 중…';
}


// 11-06: S&P 500 섹터 ETF(SPDR 11개) 등락률로 변경 — /api/sector-etf. 예전 우리 종목 단순평균은
// 작은 종목이 왜곡했고(통신 +6.40% vs 실제 -0.85%) 1주·1개월은 75초 걸렸음. 칩을 누르면 해당 ETF 차트.
// 12-19: 홈 아래 섹터 카드 — ETF 등락률 + 등락 폭 막대(이번 11개 중 가장 크게 움직인 섹터 = 꽉 참)
//   + 같은 섹터 시총 큰 순 대표 종목 4개(등락률·등락 폭 $). 종목 섹터는 우리 목록(/api/stocks)의 sector.
const _SEC_ETF_MAP = { XLK: 'Technology', XLE: 'Energy', XLF: 'Finance', XLV: 'Healthcare', XLI: 'Industrial',
  XLY: 'Consumer Disc.', XLP: 'Consumer Staples', XLRE: 'Real Estate', XLU: 'Utilities', XLB: 'Materials', XLC: 'Communication' };
let _sectorItems = null;
function _sectorTkRoot(tk) {
  return String(tk || '').trim().toUpperCase().split(/[\/-]/)[0];
}
function _sectorSameTk(r1, r2) {
  return !!r1 && !!r2 && (r1.startsWith(r2) || r2.startsWith(r1));
}
function _sectorCoKey(s) {
  let k = String(s.name || '').toLowerCase()
    .replace(/\b(class|cl\.?|series|ser\.?)\s+[a-z0-9]+\b/g, ' ')
    .replace(/\b(non[-\s]?voting|voting|ord(?:inary)?|common|shs|shares?|stock|adr|ads)\b/g, ' ')
    .replace(/\./g, '')
    .replace(/[^a-z0-9]+/g, ' ')
    .trim()
    .replace(/^the\s+/, '');
  const suf = /\s+(inc|incorporated|corp|corporation|co|company|companies|ltd|limited|plc|nv|sa|se|ag|lp|llc)$/;
  for (let p; (p = k.replace(suf, '').trim()) !== k;) k = p;
  return k || _sectorTkRoot(s.ticker);
}
function _sectorLeaders(etf) {
  const sec = _SEC_ETF_MAP[etf];
  const src = _top.us || window._scStocks || _homeStocks || [];
  if (!sec || _isPlaceholderUs(src)) return [];
  const seen = new Map();
  return src.filter(s => s.sector === sec && !s.non_common && s.market_cap > 0)
    .sort((a, b) => b.market_cap - a.market_cap)
    .filter(s => {
      const k = _sectorCoKey(s), r = _sectorTkRoot(s.ticker), prev = seen.get(k);
      if (prev && prev.some(p => _sectorSameTk(p, r))) return false;
      if (prev) prev.push(r); else seen.set(k, [r]);
      return true;
    })   // 같은 회사 다른 주식 중복(이름 키 같고 티커 뿌리 이어짐: 구글 A·C주, 버크셔 A·B주, 폭스·뉴스코프 등)
    .slice(0, 4);
}
function renderSectorPerf(items) {
  const el = document.getElementById('sector-perf-grid');
  if (!el) return;
  if (!el._bound) {
    el._bound = true;
    el.addEventListener('click', e => {
      const t = e.target?.closest?.('[data-tk]');
      if (t && el.contains(t) && t.dataset.tk) navigateToChart(t.dataset.tk);
    });
    el.addEventListener('keydown', e => {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      const t = e.target?.closest?.('[data-tk]');
      if (!t || !el.contains(t) || !t.dataset.tk) return;
      e.preventDefault();
      navigateToChart(t.dataset.tk);
    });
  }
  if (items) _sectorItems = items;
  items = _sectorItems;
  if (!items || !items.length) {
    el.innerHTML = '<span class="sec-chip-empty">섹터 데이터를 불러오지 못했습니다</span>';
    return;
  }
  const maxAbs = Math.max(...items.map(i => Math.abs(i.pct)), 0.01);
  const sign = v => v > 0 ? '+' : '';
  el.innerHTML = items.map(({ etf, name, pct }) => {
    const cls = colorCls(pct);
    const lead = _sectorLeaders(etf).map(s => {
      const cp = s.change_pct || 0, ch = s.change || 0;
      const tk = _escHtml(s.ticker);
      return `<div class="hs-stock" role="button" tabindex="0" data-tk="${tk}" title="${_escHtml(s.name || '')} — 눌러서 차트">
        <span class="hs-tk">${tk}</span><span class="hs-nm">${_escHtml(usKoName(s) || '')}</span>
        <span class="hs-ch ${colorCls(ch)}">${sign(ch)}${ch.toFixed(2)}</span><span class="hs-pct ${colorCls(cp)}">${fmtPct(cp)}</span></div>`;
    }).join('') || '<div class="hs-stock hs-empty">종목 불러오는 중…</div>';
    const etfEsc = _escHtml(etf), nameEsc = _escHtml(name);
    return `<div class="hs-card ${cls}" role="button" tabindex="0" data-tk="${etfEsc}" title="${nameEsc} 섹터 ETF ${etfEsc} — 눌러서 차트 보기">
      <div class="hs-card-top"><span class="hs-name">${nameEsc}</span><span class="hs-etf">${etfEsc}</span>
        <span class="hs-etf-pct ${cls}">${sign(pct)}${pct.toFixed(2)}%</span></div>
      <div class="hs-bar"><i class="${cls}" style="width:${(Math.abs(pct) / maxAbs * 100).toFixed(1)}%"></i></div>
      <div class="hs-list">${lead}</div>
    </div>`;
  }).join('');
  const foot = document.getElementById('hs-foot');
  if (foot) foot.textContent = '막대 = 등락 폭 (11개 중 가장 크게 움직인 섹터 기준) · 종목 줄: 등락 폭($)·등락률'
    + (_sectorPeriod === '1d' ? '' : ' · ETF는 ' + (_sectorPeriod === '1w' ? '1주' : '1개월') + ', 대표 종목은 오늘 등락');
}

// silent: 자동 갱신용 — "Loading…" 표시·에러 문구 없이 기존 칩을 유지한 채 교체 (5분마다 깜빡임 방지)
async function loadSectorPerf(period, silent = false) {
  _sectorPeriod = period;
  document.querySelectorAll('.sp-period-btn').forEach(b => {
    b.classList.toggle('active', b.dataset.period === period);
  });
  const el = document.getElementById('sector-perf-grid');
  if (el && !silent && !el.children.length) el.innerHTML = '<span class="sec-chip-empty">불러오는 중…</span>';
  try {
    const items = await api(`/api/sector-etf?period=${period}`);
    if (_sectorPeriod !== period) return;   // 응답 대기 중 다른 기간 버튼을 눌렀으면 덮어쓰지 않음
    renderSectorPerf(items);
  } catch {
    if (el && !silent) el.innerHTML = '<span class="sec-chip-empty">데이터를 불러오지 못했습니다</span>';
  }
}

// ── 홈 상위 종목 Top 100 (거래량·거래대금·시총 / 미국·국내) ─────────────────────
// 기준·시장 버튼으로 바꾸고, 1분 갱신(stocks_update·kr_stocks_update) 때 다시 정렬한다.
// 같은 시장 안에서 순위가 바뀌면 줄이 새 자리로 스르륵 이동하고 ▲n·▼n·NEW를 3초간 표시(FLIP 애니메이션).
// 선택값은 localStorage HMV({market, by})에 저장. 거래대금 = 네이버 실제 체결 금액 누적(시간외 포함, 11-23).
const _TOP_N = 100;
const _top = { market: 'us', by: 'volume', us: null, rows: {}, rank: {}, shownMarket: null, fadeT: null, bound: false };
try {
  const v = JSON.parse(localStorage.getItem('HMV') || '{}');
  if (v.market === 'us' || v.market === 'kr') _top.market = v.market;
  if (['volume', 'amount', 'cap'].includes(v.by)) _top.by = v.by;
} catch {}

function _topVal(s, market, by) {
  if (by === 'volume') return s.volume || 0;
  if (by === 'amount') return s.value || 0;   // 네이버 실제 거래대금 누적 (11-23: 현재가×거래량 추정 대신)
  return market === 'us' ? (s.market_cap || 0) * 1e9 : (s.market_cap || 0);   // 미국 market_cap은 십억달러 단위
}
function _topFmtUsd(n) {
  if (n >= 1e12) return '$' + (n / 1e12).toFixed(2) + 'T';
  if (n >= 1e9)  return '$' + (n / 1e9).toFixed(2) + 'B';
  if (n >= 1e6)  return '$' + (n / 1e6).toFixed(1) + 'M';
  return '$' + Math.round(n).toLocaleString();
}
function _topFmtKrw(n) {
  if (n >= 1e14) return Math.round(n / 1e12).toLocaleString() + '조원';   // 100조 이상은 소수점 없이 (1,150조원)
  if (n >= 1e12) return (n / 1e12).toFixed(1) + '조원';
  if (n >= 1e8)  return Math.round(n / 1e8).toLocaleString() + '억원';
  return Math.round(n).toLocaleString() + '원';
}
function _topLabel(s, market, by) {
  const v = _topVal(s, market, by);
  if (by === 'volume') return '거래량 <b>' + (market === 'us' ? fmtVol(v) : (v >= 1e4 ? Math.round(v / 1e4).toLocaleString() + '만주' : v.toLocaleString() + '주')) + '</b>';
  return (by === 'amount' ? '거래대금 ' : '시총 ') + '<b>' + (market === 'us' ? _topFmtUsd(v) : _topFmtKrw(v)) + '</b>';
}

// 스크롤 위치에 따라 위·아래 흐림(더 있음 표시)을 켜고 끔 — 맨 위면 위쪽, 맨 아래면 아래쪽 흐림 없음
function _topScrollEdges() {
  const sc = document.getElementById('top-scroll');
  if (!sc) return;
  sc.classList.toggle('at-top', sc.scrollTop <= 2);
  sc.classList.toggle('at-bottom', sc.scrollTop + sc.clientHeight >= sc.scrollHeight - 2);
}

function _topBind() {
  if (_top.bound) return;
  const head = document.querySelector('.movers-panel .top-head');
  if (!head) return;
  _top.bound = true;
  const sc = document.getElementById('top-scroll');
  if (sc) sc.addEventListener('scroll', _topScrollEdges, { passive: true });
  head.addEventListener('click', e => {
    const b = e.target.closest('.top-seg button');
    if (!b) return;
    const key = b.parentNode.id === 'top-market' ? 'market' : 'by';
    if (_top[key] === b.dataset.v) return;
    _top[key] = b.dataset.v;
    try { localStorage.setItem('HMV', JSON.stringify({ market: _top.market, by: _top.by })); } catch {}
    _renderTop();
  });
}

// 기존 호출부(loadHome·_refreshCurrentView)는 미국 목록을 넘긴다
function renderVolumeLeaders(stocks) {
  if (stocks) _top.us = stocks;
  _renderTop();
  if (_sectorItems) renderSectorPerf();   // 12-19 섹터 카드 대표 종목 시세도 같이
}

function _renderTop() {
  _topBind();
  const el = document.getElementById('volume-body');
  if (!el) return;
  const { market, by } = _top;
  document.querySelectorAll('#top-market button').forEach(b => b.classList.toggle('active', b.dataset.v === market));
  document.querySelectorAll('#top-by button').forEach(b => b.classList.toggle('active', b.dataset.v === by));

  const src = market === 'us' ? (_top.us || window._scStocks || []) : (window._krStocks || []);
  if (market === 'us' && _isPlaceholderUs(src)) {   // 서버 시작 직후 예시 데이터 → 순위를 보여주지 않음
    el.innerHTML = `<tr><td style="color:var(--muted)">${_usWaitMsg()}</td></tr>`;
    _top.rows = {}; _top.shownMarket = null;
    _waitRealUs();
    return;
  }
  if (market === 'kr' && !src.length) {   // 국내 목록을 아직 안 받았으면 받아서 다시 그림
    el.innerHTML = '<tr><td style="color:var(--muted)">국내 종목 불러오는 중…</td></tr>';
    _top.rows = {}; _top.shownMarket = null;
    api('/api/kr-stocks').then(d => { window._krStocks = d; if (_top.market === 'kr') _renderTop(); }).catch(() => {});
    return;
  }
  const top = src
    .filter(s => market === 'us' ? !s.non_common : (s.kind || 'stock') === 'stock')
    .filter(s => _topVal(s, market, by) > 0)
    .sort((a, b) => _topVal(b, market, by) - _topVal(a, market, by))
    .slice(0, _TOP_N);

  const anim = _top.shownMarket === market;   // 시장을 바꾼 경우엔 종목이 전부 달라 애니메이션 없이 새로 그림
  if (!anim) { el.innerHTML = ''; _top.rows = {}; _top.rank = {}; }
  const oldTop = {};
  for (const k in _top.rows) oldTop[k] = _top.rows[k].getBoundingClientRect().top;

  const keep = new Set(), newRank = {};
  top.forEach((s, i) => {
    const t = s.ticker, rank = i + 1;
    newRank[t] = rank; keep.add(t);
    let tr = _top.rows[t];
    if (!tr) { tr = document.createElement('tr'); _top.rows[t] = tr; tr.onclick = () => navigateToChart(t); }
    const pr = _top.rank[t], d = pr ? pr - rank : null;
    const mv = !anim ? '' : pr == null ? '<span class="top-mv top-mv-new">NEW</span>'
      : d > 0 ? `<span class="top-mv up">▲${d}</span>` : d < 0 ? `<span class="top-mv down">▼${-d}</span>` : '';
    const code = market === 'kr' ? (s.code || t.split('.')[0]) : t;
    const name = market === 'kr' ? s.name : usKoName(s);   // 티커는 왼쪽 칸 (11-24: 한글 이름 먼저)
    const price = market === 'kr' ? fmtKrw(s.price || 0)
      : '$' + (s.price || 0).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    tr.innerHTML = `
      <td class="top-rank">${rank}${mv}</td>
      <td class="m-ticker">${code}</td>
      <td class="m-name"${market === 'us' && s.name_ko ? ` title="${_escHtml(s.name || '')}"` : ''}>${_escHtml(name || '')}<br><span class="top-sub">${_topLabel(s, market, by)}</span></td>
      <td class="top-price">${price}${sessTagHtml(s)}</td>
      <td class="m-pct ${colorCls(s.change_pct || 0)}"><span class="top-pill">${fmtPct(s.change_pct || 0)}</span></td>`;
    tr.classList.toggle('top-moved', anim && d !== 0);
    el.appendChild(tr);   // 이미 있는 줄은 새 순서 자리로 옮겨짐
  });
  for (const k in _top.rows) if (!keep.has(k)) { _top.rows[k].remove(); delete _top.rows[k]; }

  if (anim) {
    for (const k in _top.rows) {
      const tr = _top.rows[k];
      tr.style.transition = 'none';
      if (k in oldTop) {
        const dy = oldTop[k] - tr.getBoundingClientRect().top;
        tr.style.transform = dy ? `translateY(${dy}px)` : '';
      } else tr.style.opacity = '0';
    }
    el.offsetHeight;   // 시작 위치를 먼저 반영시킨 뒤 원래 자리로 이동
    for (const k in _top.rows) {
      const tr = _top.rows[k];
      tr.style.transition = 'transform .7s ease, opacity .7s ease, background .4s';
      tr.style.transform = ''; tr.style.opacity = '';
    }
    clearTimeout(_top.fadeT);
    _top.fadeT = setTimeout(() => {
      el.querySelectorAll('.top-mv').forEach(e => e.classList.add('top-mv-fade'));
      el.querySelectorAll('tr.top-moved').forEach(e => e.classList.remove('top-moved'));
    }, 3000);
  } else {
    const sc = document.getElementById('top-scroll');
    if (sc) sc.scrollTop = 0;
  }
  _top.rank = newRank; _top.shownMarket = market;
  _topScrollEdges();

  const cnt = document.getElementById('top-count');
  if (cnt) cnt.textContent = `· Top ${top.length}`;
  const foot = document.getElementById('top-foot');
  if (foot) foot.textContent = (market === 'us' ? '미국 보통주만 (워런트·우선주 제외)' : '국내 주식만 (ETF·ETN 제외)')
    + ' · 거래대금 = 실제 체결 금액(오늘 누적, 시간외 포함) · 장중 1분마다 갱신';
}

function renderMarketStatBar(stocks) {
  const el = document.getElementById('market-stat-bar');
  if (!el) return;
  if (_isPlaceholderUs(stocks)) {   // 서버 시작 직후 예시 데이터 → 종목 수·상승/하락을 세지 않음
    el.title = '';
    el.innerHTML = `<div class="hm-card mk-wide"><span class="msb-label">${_usWait.gaveUp ? '미국 종목 정보 없음' : '미국 종목 불러오는 중…'}</span></div>`;
    _waitRealUs();
    return;
  }
  _loadBreadth();
}

// 상승·하락·보합 배지 (11-23): 서버가 정규장 동안 1분마다 세고, 마감 뒤엔 정규장 종가 기준으로 고정한 값
//   (브라우저에서 세면 장 마감 뒤 시간외 가격이 섞였음). 새 값은 소켓 breadth_update로 바로 옴
let _breadthData = null, _breadthAt = 0;
async function _loadBreadth(force) {
  if (!force && _breadthData && Date.now() - _breadthAt < 50000) { _renderBreadth(); return; }
  try { _breadthData = await api('/api/market-breadth'); _breadthAt = Date.now(); } catch {}
  _renderBreadth();
}
// 12-19: 미국·국내 상자 둘 → 넓은 상자 하나. 지금 정규장인 시장(둘 다 아니면 가장 최근에 센 시장)을 보여 주고
//   「국내 | 미국」으로 바꿔 볼 수 있다(고른 것은 새로고침 전까지만). 국내는 코스피·코스닥 따로, 미국은 전체 한 줄.
let _homeIdx = null, _mktPick = null;
function _mktAuto() {
  const kr = _breadthData && _breadthData.kr, us = _breadthData && _breadthData.us;
  if (kr && kr.live) return 'kr';
  if (us && us.live) return 'us';
  if (!kr) return 'us';
  if (!us) return 'kr';
  return (us.at || 0) >= (kr.at || 0) ? 'us' : 'kr';   // 정규장에서만 세므로 at = 그 시장 마지막 정규장 시각
}
function _renderBreadth() {
  const el = document.getElementById('market-stat-bar');
  if (!el || !_breadthData) return;
  const md = ymd => { const p = (ymd || '').split('-'); return p.length === 3 ? `${+p[1]}/${+p[2]}` : ''; };
  const n = v => (v || 0).toLocaleString();
  const line = (name, c) => `${name} ${n(c.n)}종목: 상승 ${n(c.up)} · 하락 ${n(c.down)} · 보합 ${n(c.flat)}`;
  const mkt = _mktPick || _mktAuto();
  const d = _breadthData[mkt];
  if (!d) { el.innerHTML = '<div class="hm-card mk-wide"><span class="msb-label">상승·하락 정보 없음</span></div>'; return; }
  const time = new Date((d.at || 0) * 1000).toLocaleTimeString('ko-KR', { hour: '2-digit', minute: '2-digit' });
  const state = d.live ? `<span class="msb-state live"><span class="msb-live-dot"></span>장중 ${time}</span>`
    : `<span class="msb-state">${d.approx ? '시간외 포함' : `마감 ${md(d.date)}`}</span>`;
  const tip = (d.live ? `정규장 실시간 (1분마다, ${time} 기준)` : d.approx ? '정규장 기록 전이라 지금 시세(시간외 포함)로 셈'
    : `정규장 종가 기준 (${md(d.date)} ${time} 마지막 집계)`) + (mkt === 'kr' ? ' · ETF·ETN 제외' : ' · 미국 보통주 전체');
  const idx = {};
  for (const i of (_homeIdx || [])) idx[i.name] = i;
  const ixHtml = name => {
    const i = idx[name];
    if (!i || i.value == null) return '<span class="ix"></span>';
    const p = i.change_pct || 0, c = i.change || 0;
    const f2 = v => (+v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return `<span class="ix">${f2(i.value)}<small class="${colorCls(c)}">${c > 0 ? '+' : ''}${f2(c)}</small>`   // 12-19 등락폭(포인트)
      + `<small class="${colorCls(p)}">${fmtPct(p)}</small></span>`;
  };
  const bar = c => {
    const tot = (c.up || 0) + (c.down || 0) + (c.flat || 0) || 1, w = v => ((v || 0) / tot * 100).toFixed(1) + '%';
    return `<div class="hm-bar" aria-hidden="true"><i class="hm-bar-up" style="width:${w(c.up)}"></i><i class="hm-bar-flat" style="width:${w(c.flat)}"></i><i class="hm-bar-down" style="width:${w(c.down)}"></i></div>`;
  };
  const nums = c => `<div class="hm-card-nums"><span class="msb-up">상승 <b>${n(c.up)}</b></span><span class="msb-flat">보합 ${n(c.flat)}</span><span class="msb-down">하락 <b>${n(c.down)}</b></span></div>`;
  const row = (label, ixName, c, title) => `<div class="mk-row" title="${title}"><span class="nm">${label}</span>${ixHtml(ixName)}${c ? bar(c) + nums(c) : ''}</div>`;
  const rows = mkt === 'kr'
    ? (d.kospi ? row('코스피', 'KOSPI', d.kospi, line('코스피', d.kospi)) + row('코스닥', 'KOSDAQ', d.kosdaq, line('코스닥', d.kosdaq))
               : row('국내', 'KOSPI', d, line('국내', d)))
    // 12-19 사용자: 미국은 S&P 500·나스닥 지수(등락폭·등락률)를 위에, 상승·하락 막대는 아래로
    : row('S&amp;P 500', 'S&P 500', null, '') + row('나스닥', 'NASDAQ', null, '')
      + `<div class="mk-row mk-breadth" title="${line('미국', d)}"><span class="nm">상승·하락</span><span class="mk-note">보통주 ${n(d.n)}종목 (우선주·펀드 제외)</span>${bar(d)}${nums(d)}</div>`;
  const seg = ['kr', 'us'].map(m => `<button type="button" data-m="${m}" class="${m === mkt ? 'on' : ''}"${_breadthData[m] ? '' : ' disabled'}>${m === 'kr' ? '국내' : '미국'}</button>`).join('');
  el.innerHTML = `<div class="hm-card mk-wide" title="${tip}">`
    + `<div class="hm-card-top"><span class="msb-label">${mkt === 'kr' ? '🇰🇷 국내 시장' : '🇺🇸 미국 시장'}</span>${state}`
    + `<span class="mk-seg" role="group" aria-label="시장 고르기">${seg}</span></div>${rows}</div>`;
  if (!el._mkBound) {
    el._mkBound = true;
    el.addEventListener('click', e => {
      const b = e.target.closest('.mk-seg button');
      if (!b || b.disabled) return;
      _mktPick = b.dataset.m === _mktAuto() ? null : b.dataset.m;   // 자동과 같은 쪽을 고르면 다시 자동
      _renderBreadth();
    });
  }
}

// ── 홈 📊 시장 거래 창 (11-18) — 코스피·코스닥·미국 시장 전체 일별 거래량·거래대금 ──────────
// 국내는 다음 금융 과거치(11-21~, 약 2년)를 불러오고, 미국은 무료 과거치가 없어 서버가 매일 장 마감 뒤 저장
// (data/market_flow.json, 11-19부터). 모양은 차트 탭 📊 거래 추이 창(.vt-*)과 같게.
const _mf = { market: 'KOSPI', days: 20, by: 'amount', data: {}, at: {}, inv: {}, invAt: {}, instOpen: false, timer: null };
const _MF_MARKETS = { KOSPI: '코스피', KOSDAQ: '코스닥', US: '미국' };
function _openMarketFlow() {
  document.getElementById('mf-modal').hidden = false;
  _loadMarketFlow();
  // 투자자별 순매수 장중 잠정치는 1~2분마다 바뀜 → 창이 열려 있는 동안 1분마다 다시 받아 그 부분만 새로 그림
  clearInterval(_mf.timer);
  _mf.timer = setInterval(() => { if (_mf.market !== 'US') _loadMfInvestors(true); }, 60 * 1000);
}
function _closeMarketFlow() { document.getElementById('mf-modal').hidden = true; clearInterval(_mf.timer); _mf.timer = null; }
async function _loadMarketFlow() {
  const m = _mf.market, body = document.getElementById('mf-modal-body');
  if (!_mf.data[m] || Date.now() - (_mf.at[m] || 0) > 10 * 60 * 1000) {
    body.innerHTML = '<div class="vt-empty">불러오는 중…</div>';
    try {
      _mf.data[m] = await api(`/api/market-flow?market=${m}&days=260`);
      _mf.at[m] = Date.now();
    } catch {
      body.innerHTML = '<div class="vt-empty">일별 거래 데이터를 불러오지 못했습니다.</div>';
      return;
    }
  }
  if (_mf.market === m) _renderMarketFlow();
  if (m !== 'US') _loadMfInvestors(false);
}
async function _loadMfInvestors(force) {
  const m = _mf.market;
  if (force || !_mf.inv[m] || Date.now() - (_mf.invAt[m] || 0) > 60 * 1000) {
    try { _mf.inv[m] = await api(`/api/market-investors?market=${m}&days=300`); _mf.invAt[m] = Date.now(); }
    catch { if (!_mf.inv[m]) _mf.inv[m] = { error: true }; }
  }
  if (_mf.market !== m) return;
  if (!force && document.querySelector('#mf-modal-body .vt-table') && !document.querySelector('#mf-modal-body .vt-table th:nth-child(6)'))
    _renderMarketFlow();   // 처음 받았을 때만 일별 그래프·표에 투자자 칸을 넣어 다시 그림 (1분 갱신 땐 위 오늘 값만)
  else _renderMfInvestors();
}

// ── 투자자별 순매수 (11-20, 다음 금융) ──
const _INV_MAIN = [['individual', '개인'], ['foreign', '외국인'], ['institution', '기관'], ['etc_corp', '기타법인'], ['etc_foreign', '기타외국인']];
const _INV_INST = [['fin_invest', '금융투자', '증권사가 자기 돈으로 하는 매매(자기매매)'], ['insurance', '보험', '보험사'],
  ['trust', '투신', '자산운용사 펀드(공모펀드 등)'], ['private_eq', '사모', '사모펀드'], ['bank', '은행', '은행'],
  ['etc_fin', '기타금융', '저축은행·카드사 등'], ['pension', '연기금', '국민연금 같은 연금·공제회']];
function _fmtEok(v, sign = true) {   // 원 → "+4,526억" / "−1.42조"
  if (v == null) return '—';
  const a = Math.abs(v), sg = v > 0 ? (sign ? '+' : '') : v < 0 ? '−' : '';
  return a >= 1e12 ? `${sg}${(a / 1e12).toFixed(2)}조` : `${sg}${Math.round(a / 1e8).toLocaleString()}억`;
}
function _invBar(v, max) {
  const w = max ? Math.min(50, Math.abs(v) / max * 50) : 0;
  return `<span class="inv-track"><span class="inv-fill ${v >= 0 ? 'inv-pos' : 'inv-neg'}" style="${v >= 0 ? 'left:50%' : `left:${50 - w}%`};width:${w}%"></span></span>`;
}
function _renderMfInvestors() {
  const box = document.getElementById('mf-inv');
  if (!box) return;
  const d = _mf.inv[_mf.market];
  if (!d) { box.innerHTML = '<div class="vt-empty">투자자별 순매수 불러오는 중…</div>'; return; }
  if (d.error || !(d.rows || []).length) { box.innerHTML = '<div class="mf-notice">투자자별 순매수를 불러오지 못했습니다 (다음 금융).</div>'; return; }
  const now = d.now && d.now.date ? d.now : d.rows[d.rows.length - 1];
  const today = new Date().toLocaleDateString('sv-SE', { timeZone: 'Asia/Seoul' });
  const hm = new Date().toLocaleTimeString('en-GB', { timeZone: 'Asia/Seoul', hour: '2-digit', minute: '2-digit' });
  const live = now.date === today && hm >= '09:00' && hm <= '20:05' && new Date().getDay() % 6 !== 0;
  const max = Math.max(..._INV_MAIN.map(([k]) => Math.abs(now[k] || 0)), ..._INV_INST.map(([k]) => Math.abs(now[k] || 0)), 1);
  const line = (k, n, sub, tip) => now[k] == null ? '' : `
    <div class="inv-row${sub ? ' inv-sub' : ''}${k === 'institution' ? ' inv-inst' : ''}"${tip ? ` title="${tip}"` : ''}>
      <span class="inv-n">${k === 'institution' ? `<button type="button" class="inv-toggle" aria-expanded="${_mf.instOpen}">${_mf.instOpen ? '▾' : '▸'} 기관</button>` : n}</span>
      ${_invBar(now[k], max)}<span class="inv-v ${now[k] >= 0 ? 'vt-pos' : 'vt-neg'}">${_fmtEok(now[k])}</span></div>`;
  const inst = _mf.instOpen ? _INV_INST.map(([k, n, t]) => line(k, n, true, t)).join('') : '';
  const f = now.foreign || 0, i = now.individual || 0;
  box.innerHTML = `
    <div class="inv-head"><b>투자자별 순매수</b>
      <span class="inv-when">${now.date.slice(5).replace('-', '/')}${now.time ? ' ' + now.time : ''} 기준 · ${live ? '<span class="inv-live">장중 잠정치 · 1분마다 갱신</span>' : '마감 값'}</span></div>
    <div class="inv-list">${line('individual', '개인')}${line('foreign', '외국인')}${line('institution', '기관')}${inst}${line('etc_corp', '기타법인', false, '일반 회사(금융회사가 아닌 법인)')}${line('etc_foreign', '기타외국인', false, '외국인 등록 없이 거래하는 외국 투자자(소규모)')}</div>
    <details class="inv-help"><summary>순매수가 뭔가요? (예시)</summary>
      <p><b>순매수 = 산 금액 − 판 금액</b>입니다. +면 그 투자자가 판 것보다 더 샀고(사는 쪽), −면 더 팔았다(파는 쪽)는 뜻이에요.</p>
      <p><b>오늘 숫자로 보면:</b> 외국인은 <b>${_fmtEok(f)}</b>원이라 ${f >= 0 ? '판 것보다 산 게 많았어요' : '산 것보다 판 게 많았어요'}. 예를 들어 외국인이 ${f >= 0 ? '5조 원어치를 팔고 ' + _fmtEok(5e12 + f, false) + '원어치를 샀다면' : '5조 원어치를 사고 ' + _fmtEok(5e12 - f, false) + '원어치를 팔았다면'} 순매수가 ${_fmtEok(f)}이 됩니다.
        개인은 ${_fmtEok(i)}이라 ${i >= 0 ? '사는 쪽' : '파는 쪽'}이었고요.</p>
      <p>누군가 사면 누군가는 팔아야 하니, 개인·외국인·기관·기타법인·기타외국인을 모두 더하면 거의 0이 됩니다. 그래서 "외국인이 판 물량을 누가 받았나"를 보는 데 씁니다.</p>
      <p><b>기관 세부:</b> ${_INV_INST.map(([, n, t]) => `${n}(${t})`).join(' · ')}.</p>
      <p class="inv-src">출처: 다음 금융(KRX 투자자별 매매). 집계 시점·범위(잠정·확정, 넥스트레이드 포함 여부) 차이로 네이버 등 다른 사이트와 날에 따라 수십억~수백억 원 다를 수 있어요(11-18 코스피 외국인 다음 −2,644억 / 네이버 −3,405억).
        각자 산 금액·판 금액 따로, 주식 수(거래량)는 무료로 받을 수 있는 곳이 없어 순매수만 보여 줍니다.</p>
    </details>`;
  box.querySelector('.inv-toggle')?.addEventListener('click', () => { _mf.instOpen = !_mf.instOpen; _renderMfInvestors(); });
}
function _mfInvChart() {   // 일별 개인·외국인·기관 순매수 막대 (0 기준 위·아래) — 기간 버튼(20·60·250일)대로, 과거치가 있어 바로 채워짐
  const d = _mf.inv[_mf.market];
  if (!d || !d.rows) return '';
  const rows = d.rows.slice(-_mf.days), dates = rows.map(r => r.date);
  const by = Object.fromEntries(rows.map(r => [r.date, r]));
  if (rows.length < 2) return '';
  const sum = k => rows.reduce((t, r) => t + (r[k] || 0), 0);
  const keys = [['individual', 'inv-c-ind'], ['foreign', 'inv-c-for'], ['institution', 'inv-c-ins']];
  const W = 700, H = 150, n = dates.length, bw = W / n, mid = (H - 16) / 2;
  const max = Math.max(...rows.flatMap(r => keys.map(([k]) => Math.abs(r[k] || 0)))) * 1.05 || 1;
  let g = `<line x1="0" x2="${W}" y1="${mid}" y2="${mid}" class="inv-zero"/>`;
  dates.forEach((dt, k) => {
    const r = by[dt]; if (!r) return;
    keys.forEach(([key, cls], j) => {
      const v = r[key] || 0, h = Math.abs(v) / max * (mid - 4), w = bw * 0.8 / 3, x = k * bw + bw * 0.1 + j * w;
      g += `<rect x="${x.toFixed(1)}" y="${(v >= 0 ? mid - h : mid).toFixed(1)}" width="${Math.max(0.6, w - 0.4).toFixed(1)}" height="${Math.max(0.5, h).toFixed(1)}" class="${cls}"><title>${dt}  ${{ individual: '개인', foreign: '외국인', institution: '기관' }[key]} ${_fmtEok(v)}</title></rect>`;
    });
  });
  const step = Math.max(1, Math.ceil(n / 8));
  dates.forEach((dt, k) => { if (k % step === 0 || k === n - 1) g += `<text x="${(k * bw + bw / 2).toFixed(1)}" y="${H - 2}" text-anchor="${k === 0 ? 'start' : k === n - 1 ? 'end' : 'middle'}">${dt.slice(5).replace('-', '/')}</text>`; });
  return `<div class="inv-chart-head"><b>일별 순매수 · 최근 ${n}거래일</b><span class="vt-legend inv-legend"><span><i class="inv-c-ind"></i>개인</span><span><i class="inv-c-for"></i>외국인</span><span><i class="inv-c-ins"></i>기관</span><span>· 위 = 순매수, 아래 = 순매도</span></span></div>
    <svg class="vt-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="일별 투자자별 순매수 막대 그래프">${g}</svg>
    <div class="inv-sum">${n}거래일 합계 — 개인 <b class="${sum('individual') >= 0 ? 'vt-pos' : 'vt-neg'}">${_fmtEok(sum('individual'))}</b> ·
      외국인 <b class="${sum('foreign') >= 0 ? 'vt-pos' : 'vt-neg'}">${_fmtEok(sum('foreign'))}</b> ·
      기관 <b class="${sum('institution') >= 0 ? 'vt-pos' : 'vt-neg'}">${_fmtEok(sum('institution'))}</b></div>`;
}
function _renderMarketFlow() {
  const body = document.getElementById('mf-modal-body');
  const d = _mf.data[_mf.market] || {}, all = d.rows || [];
  const isKr = _mf.market !== 'US';
  const ctrls = `
    <div class="vt-ctrls">
      <span class="vt-seg" data-k="market">${Object.entries(_MF_MARKETS).map(([k, v]) => `<button data-v="${k}">${v}</button>`).join('')}</span>
      <span class="vt-seg" data-k="days"><button data-v="20">20일</button><button data-v="60">60일</button><button data-v="250">1년</button></span>
      <span class="vt-seg" data-k="by"><button data-v="amount">거래대금</button><button data-v="volume">거래량</button></span>
    </div>`;
  const amtDays = all.filter(r => r.amount).length;
  const since = d.amount_since ? d.amount_since.slice(5).replace('-', '/') : null;
  let notice = '';
  let by = _mf.by;
  if (by === 'amount' && amtDays < 2) {
    notice = isKr
      ? `<div class="mf-notice">거래대금 과거 기록(다음 금융)을 지금 불러오지 못해 아래는 거래량입니다. 잠시 뒤 다시 열어 보세요.</div>`
      : `<div class="mf-notice">미국 시장 전체 거래대금은 무료로 받을 수 있는 과거 기록이 없어 서버가 <b>매일 장 마감 뒤 하루씩 쌓고</b> 있어요` +
        (since ? ` (${since}부터 ${amtDays}일).` : '. 첫 기록은 뉴욕 장 마감 뒤(한국 시각 오전 6~7시)에 생겨요.') + `</div>`;
    by = isKr ? 'volume' : 'amount';
  }
  const val = r => r[by] || 0;
  const fmtV = v => by === 'amount' ? _fmtAmt(v, isKr) : _fmtVolN(v, isKr);
  const avgBefore = i => { let s = 0, n = 0; for (let k = i - 1; k >= 0 && n < 20; k--) { if (all[k][by]) { s += all[k][by]; n++; } } return n >= 5 ? s / n : null; };
  const idx = all.map((r, i) => i).filter(i => all[i][by]);
  const shown = idx.slice(-_mf.days);
  const invBox = isKr ? '<div id="mf-inv" class="inv-box"></div>'
    : '<div class="mf-notice">🇺🇸 미국은 개인·외국인·기관별 매매를 거래소가 공개하지 않아 투자자별 순매수가 없습니다.</div>';
  if (!shown.length) {
    body.innerHTML = ctrls + invBox + notice + (notice ? '' : '<div class="vt-empty">아직 쌓인 기록이 없어요.</div>');
    _bindMfCtrls(body);
    if (isKr) _renderMfInvestors();
    return;
  }
  const invBy = isKr && _mf.inv[_mf.market]?.rows ? Object.fromEntries(_mf.inv[_mf.market].rows.map(r => [r.date, r])) : null;
  const invTd = dt => { const r = invBy && invBy[dt]; return ['individual', 'foreign', 'institution'].map(k =>
    `<td class="${r ? (r[k] >= 0 ? 'vt-pos' : 'vt-neg') : ''}">${r ? _fmtEok(r[k]) : '—'}</td>`).join(''); };
  const rows = shown.map(i => ({ r: all[i], v: val(all[i]), avg: avgBefore(i),
    prev: (() => { for (let k = i - 1; k >= 0; k--) if (all[k][by]) return all[k][by]; return null; })() }));
  const last = rows[rows.length - 1];
  const last5 = rows.slice(-5), avg5 = last5.reduce((s, x) => s + x.v, 0) / last5.length;
  const base5 = rows.length >= 6 ? rows[rows.length - 5].avg : null;

  const W = 700, H = 150, padB = 18, n = rows.length, bw = W / n;
  // 미국: 정규장 막대 위에 애프터를 옅게 쌓는다 (11-21 — 평균·1.5배 강조는 정규장 기준). 프리마켓은 네이버 누적에 없어 표시 안 함(11-23)
  const ext = x => isKr ? [0, 0] : [0, x.r['after_' + by] || 0];
  const max = Math.max(...rows.map(x => x.v + ext(x)[0] + ext(x)[1]), ...rows.map(x => x.avg || 0)) * 1.08 || 1;
  const y = v => (H - padB) * (1 - v / max);
  const bars = rows.map((x, k) => {
    const [pre, aft] = ext(x), bx = (k * bw + bw * 0.15).toFixed(1), w = (bw * 0.7).toFixed(1);
    const seg = (from, v, cls, t) => v > 0 ? `<rect x="${bx}" y="${y(from + v).toFixed(1)}" width="${w}" height="${(y(from) - y(from + v)).toFixed(1)}" class="${cls}"><title>${x.r.date}  ${t} ${fmtV(v)}</title></rect>` : '';
    return seg(0, pre, 'mf-bar-pre', '프리') +
      `<rect x="${bx}" y="${y(pre + x.v).toFixed(1)}" width="${w}" height="${(y(pre) - y(pre + x.v)).toFixed(1)}" class="mf-bar${x.avg && x.v / x.avg >= 1.5 ? ' vt-hot' : ''}">` +
      `<title>${x.r.date}  ${isKr ? '' : '정규장 '}${fmtV(x.v)}${x.avg ? ` · 20일 평균의 ${(x.v / x.avg).toFixed(1)}배` : ''}</title></rect>` +
      seg(pre + x.v, aft, 'mf-bar-after', '애프터');
  }).join('');
  const avgPts = rows.map((x, k) => x.avg ? `${(k * bw + bw / 2).toFixed(1)},${y(x.avg).toFixed(1)}` : null).filter(Boolean).join(' ');
  const step = Math.max(1, Math.ceil(n / 8));
  const labels = rows.map((x, k) => (k % step === 0 || k === n - 1)
    ? `<text x="${(k * bw + bw / 2).toFixed(1)}" y="${H - 4}" text-anchor="${k === 0 ? 'start' : k === n - 1 ? 'end' : 'middle'}">${x.r.date.slice(5).replace('-', '/')}</text>` : '').join('');
  const pct = v => v == null ? '—' : `<span class="${v > 0 ? 'vt-pos' : v < 0 ? 'vt-neg' : ''}">${v > 0 ? '+' : ''}${v.toFixed(1)}%</span>`;
  const byName = by === 'amount' ? '거래대금' : '거래량';
  const trs = rows.slice().reverse().map(x => `
    <tr class="${x.avg && x.v / x.avg >= 1.5 ? 'vt-row-hot' : ''}">
      <td>${x.r.date.slice(2).replace(/-/g, '.')}${x.r.mixed ? '<sup title="정규장·시간외 구분 전 값">*</sup>' : ''}</td>
      <td>${x.r.volume ? _fmtVolN(x.r.volume, isKr) : '—'}</td>
      <td>${x.r.amount ? _fmtAmt(x.r.amount, isKr) : '—'}</td>
      <td>${pct(x.prev ? (x.v / x.prev - 1) * 100 : null)}</td>
      <td>${x.avg ? `<b>${(x.v / x.avg).toFixed(1)}배</b>` : '—'}</td>${invBy ? invTd(x.r.date) : ''}${isKr ? '' :
        `<td>${x.r['after_' + by] != null ? fmtV(x.r['after_' + by]) : '—'}</td>`}
    </tr>`).join('');
  const mixed = !isKr && rows.some(x => x.r.mixed);
  const wrapOld = body.querySelector('.vt-table-wrap'), keepY = wrapOld ? wrapOld.scrollTop : 0;
  body.innerHTML = ctrls + invBox + notice + `
    <div class="vt-summary">
      <div><small>최근 거래일 ${byName} (${last.r.date.slice(5).replace('-', '/')})</small><b>${fmtV(last.v)}</b>
        <small>${last.avg ? `20일 평균 ${fmtV(last.avg)}의 <b>${(last.v / last.avg).toFixed(1)}배</b>` : '20일 평균은 기록이 더 쌓이면 표시'}</small></div>
      <div><small>최근 5일 평균 ${byName}</small><b>${fmtV(avg5)}</b>
        <small>${base5 ? `그 전 20일보다 <b>${avg5 >= base5 ? '+' : ''}${((avg5 / base5 - 1) * 100).toFixed(0)}%</b>` : ''}</small></div>
    </div>
    <svg class="vt-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="${_MF_MARKETS[_mf.market]} 일별 ${byName} 막대 그래프">
      ${bars}${avgPts ? `<polyline points="${avgPts}" class="vt-avg"/>` : ''}${labels}
    </svg>
    <div class="vt-legend"><span><i class="vt-lg-avg"></i>20일 평균</span><span><i class="vt-lg-hot"></i>평소의 1.5배 이상</span>${isKr ? '' :
      '<span><i class="mf-lg-reg"></i>정규장</span><span><i class="mf-lg-after"></i>애프터</span>'}</div>
    ${isKr ? _mfInvChart() : ''}
    <div class="vt-table-wrap">
      <table class="vt-table">
        <thead><tr><th>날짜</th><th>${isKr ? '' : '정규장 '}거래량</th><th>${isKr ? '' : '정규장 '}거래대금</th><th>${byName}<br>전일 대비</th><th>${byName}<br>20일 평균 대비</th>${invBy ? '<th>개인<br>순매수</th><th>외국인<br>순매수</th><th>기관<br>순매수</th>' : ''}${isKr ? '' : `<th>애프터<br>${byName}</th>`}</tr></thead>
        <tbody>${trs}</tbody>
      </table>
    </div>
    <p class="vt-note">${isKr ? '코스피·코스닥 거래량·거래대금·투자자별 순매수는 다음 금융 값입니다(장 마감 뒤 확정값, 장중엔 전날까지).' : '미국은 보통주 약 4,000종목의 거래량·실제 체결 금액 합계입니다(ETF·우선주 제외). 뉴욕 16:01(정규장 끝)·20:05(애프터 끝)에 누적값을 기록해 정규장·애프터로 나누고, 거래량·거래대금·20일 평균은 정규장 기준입니다(네이버 누적값엔 프리마켓이 들어가지 않아 프리는 따로 없음).' + (mixed ? ' * 11-19·20은 정규장·시간외 구분 전(현재가×거래량 추정, 일부 시간외 포함) 값입니다.' : '')} "20일 평균 대비"는 그날 값 ÷ 그 전 20거래일 평균입니다.</p>`;
  _bindMfCtrls(body);
  if (isKr) _renderMfInvestors();
  const wrapNew = body.querySelector('.vt-table-wrap'); if (wrapNew && keepY) wrapNew.scrollTop = keepY;
}
function _bindMfCtrls(body) {
  body.querySelectorAll('.vt-seg').forEach(seg => {
    const k = seg.dataset.k;
    seg.querySelectorAll('button').forEach(b => {
      b.classList.toggle('active', String(_mf[k]) === b.dataset.v);
      b.onclick = () => {
        _mf[k] = k === 'days' ? +b.dataset.v : b.dataset.v;
        if (k === 'market') _loadMarketFlow(); else _renderMarketFlow();
      };
    });
  });
}
document.addEventListener('DOMContentLoaded', () => {
  document.getElementById('mf-btn')?.addEventListener('click', _openMarketFlow);
  document.getElementById('mf-modal-close')?.addEventListener('click', _closeMarketFlow);
  document.getElementById('mf-modal')?.addEventListener('click', e => { if (e.target.id === 'mf-modal') _closeMarketFlow(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !document.getElementById('mf-modal')?.hidden) _closeMarketFlow(); });
});

// ── 홈 Fear & Greed 배지·상세 창 ──────────────────────────────────────────────
// 홈 공포·탐욕: 상단 줄 작은 배지 + 누르면 상세 창(게이지·지난 값·1년 추이·구성 지표 7개) — 11-17
// 색은 CSS 변수 --fg-c1~c5(극단적 공포→극단적 탐욕). CNN 구간: 0–25·25–45·45–55·55–75·75–100
let _homeFg = null;
const _FG_COMP_INFO = {
  market_momentum_sp500: ['시장 모멘텀',  'S&P 500이 125일 평균보다 얼마나 위·아래에 있나'],
  stock_price_strength:  ['주가 강도',    '52주 신고가 종목 수 vs 신저가 종목 수 (뉴욕증권거래소)'],
  stock_price_breadth:   ['시장 폭',      '오르는 종목 거래량 vs 내리는 종목 거래량'],
  put_call_options:      ['풋/콜 옵션',   '하락에 거는 풋옵션이 많으면 공포 (5일 평균 비율)'],
  market_volatility_vix: ['변동성 (VIX)', 'VIX가 50일 평균보다 높으면 공포'],
  junk_bond_demand:      ['정크본드 수요', '고위험 채권과 안전 채권의 수익률 차이가 좁으면 탐욕'],
  safe_haven_demand:     ['안전자산 수요', '최근 20일 주식 vs 국채 수익률 — 채권이 이기면 공포'],
};
// 지표를 누르면 펼치는 원본 데이터 설명 (11-20). y = CNN이 점수를 매기는 원본 값, cmp = 비교선(있을 때만).
// up: 값이 클수록 'greed'(탐욕) 또는 'fear'(공포). ex(): 오늘 실제 숫자로 만든 예시 문장.
// CNN은 원본 값 → 0~100 점수 공식을 공개하지 않는다 — 1년 범위 중 위치를 참고로만 보여 준다.
const _fgN = (v, d = 2) => (+v).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
const _fgSign = (v, d = 2) => (v > 0 ? '+' : '') + _fgN(v, d);
const _FG_DETAIL = {
  market_momentum_sp500: {
    label: 'S&P 500 지수', cmpLabel: '125일 평균', up: 'greed', fmt: v => _fgN(v, 0),
    what: '미국 대표 500개 기업 주가를 묶은 <b>S&P 500 지수</b>가 최근 <b>125거래일(약 6개월) 평균</b>보다 얼마나 위에 있는지 봅니다. 평균보다 많이 위면 "요즘 주가가 잘 오른다"는 뜻이라 사람들이 들뜨고(탐욕), 평균 아래로 내려가면 "흐름이 꺾였다"고 느껴 불안해집니다(공포).',
    ex: (y, c) => { const g = (y / c - 1) * 100;
      return `오늘 S&P 500은 <b>${_fgN(y, 0)}</b>, 125일 평균은 <b>${_fgN(c, 0)}</b>입니다. 평균보다 <b>${_fgN(Math.abs(g), 1)}% ${g >= 0 ? '위' : '아래'}</b>에 있어요. `
        + (g >= 0 ? '평균 위라서 탐욕 쪽 신호입니다.' : '평균 아래로 내려와 있어서 공포 쪽 신호입니다.')
        + ` <span class="fg-x-mini">비유: 6개월 평균 몸무게가 ${_fgN(c / 100, 1)}kg인 사람이 오늘 ${_fgN(y / 100, 1)}kg이면 평소보다 ${_fgN(Math.abs(g), 1)}% ${g >= 0 ? '무거운' : '가벼운'} 셈입니다.</span>`; },
  },
  stock_price_strength: {
    label: '52주 신고가 − 신저가 (%)', up: 'greed', fmt: v => _fgSign(v, 2) + '%',
    what: '뉴욕증권거래소 종목 중 <b>1년(52주) 중 가장 높은 가격(신고가)</b>을 찍은 종목과 <b>가장 낮은 가격(신저가)</b>을 찍은 종목을 비교한 값입니다. +면 신고가 종목이 더 많아 시장이 힘차고(탐욕), −면 신저가 종목이 더 많아 약합니다(공포).',
    ex: y => `오늘 값은 <b>${_fgSign(y, 2)}%</b>입니다. ${y >= 0 ? '신고가 종목이 신저가 종목보다' : '신저가 종목이 신고가 종목보다'} 전체의 약 <b>${_fgN(Math.abs(y), 1)}%</b>만큼 더 많다는 뜻이에요. <span class="fg-x-mini">예: 종목이 1,000개라면 신고가 ${y >= 0 ? 30 + Math.round(y * 10) : 30}개 · 신저가 ${y >= 0 ? 30 : 30 + Math.round(-y * 10)}개쯤인 상황입니다.</span>`,
  },
  stock_price_breadth: {
    label: '맥클렐런 거래량 합산 지수', up: 'greed', fmt: v => _fgN(v, 0),
    what: '매일 <b>오른 종목에 몰린 거래량 − 내린 종목에 몰린 거래량</b>을 계속 더해 온 값(맥클렐런 거래량 합산 지수)입니다. 값이 클수록 몇몇 대형주가 아니라 <b>많은 종목이 함께</b> 오르는 "넓은 상승"이라 탐욕, 작거나 내려가면 공포로 봅니다.',
    ex: (y, c, s) => { const p = _fgPctRank(s, y);
      return `오늘 값은 <b>${_fgN(y, 0)}</b>입니다. 지난 1년 동안 가장 낮았던 값은 ${_fgN(Math.min(...s.map(q => q[1])), 0)}, 가장 높았던 값은 ${_fgN(Math.max(...s.map(q => q[1])), 0)}입니다. 오늘은 <b>${_fgRankTxt(p)}</b> 수준이에요. <span class="fg-x-mini">예: 지난 1년 거래일을 값이 낮은 순서로 100줄 세우면 오늘은 ${Math.max(1, p)}번째쯤 — ${p < 50 ? '평소보다 오르는 종목 쪽 거래가 적은 편(공포 쪽)' : '평소보다 오르는 종목 쪽 거래가 많은 편(탐욕 쪽)'}입니다.</span>`; },
  },
  put_call_options: {
    label: '풋/콜 비율 (5일 평균)', up: 'fear', fmt: v => _fgN(v, 3),
    what: '<b>풋옵션</b>은 "주가가 떨어지면 돈을 버는 보험", <b>콜옵션</b>은 "주가가 오르면 돈을 버는 베팅"입니다. 풋 거래량 ÷ 콜 거래량이 크면 하락에 대비하는 사람이 많다는 뜻이라 공포, 작으면 상승에 거는 사람이 많아 탐욕입니다.',
    ex: (y, c, s) => { const a = s.reduce((t, q) => t + q[1], 0) / s.length;
      return `오늘 비율은 <b>${_fgN(y, 3)}</b> — 콜옵션 100계약이 거래될 때 풋옵션은 <b>${Math.round(y * 100)}계약</b> 거래됐다는 뜻이에요. 1년 평균 ${_fgN(a, 3)}보다 ${y >= a ? '<b>높아서</b> 하락 대비가 평소보다 많습니다(공포 쪽).' : '<b>낮아서</b> 상승 베팅이 평소보다 많습니다(탐욕 쪽).'}`; },
  },
  market_volatility_vix: {
    label: 'VIX', cmpLabel: '50일 평균', up: 'fear', fmt: v => _fgN(v, 2),
    what: '<b>VIX(공포 지수)</b>는 S&P 500 옵션 가격으로 계산한 "앞으로 30일 동안 시장이 얼마나 출렁일 것 같은가"입니다. 사람들이 불안하면 보험(옵션) 값이 비싸져 VIX가 올라갑니다. CNN은 VIX가 <b>최근 50일 평균보다 높으면 공포</b>, 낮으면 탐욕으로 봅니다.',
    ex: (y, c) => { const g = (y / c - 1) * 100;
      return `오늘 VIX는 <b>${_fgN(y, 2)}</b>, 50일 평균은 <b>${_fgN(c, 2)}</b>입니다. 평균보다 <b>${_fgN(Math.abs(g), 0)}% ${g >= 0 ? '높아' : '낮아'}</b> ${g >= 0 ? '평소보다 불안한 상태(공포 쪽)' : '평소보다 차분한 상태(탐욕 쪽)'}예요. <span class="fg-x-mini">읽는 법: VIX ${_fgN(y, 0)}은 "1년 기준 ±${_fgN(y, 0)}%쯤 움직일 것"이라는 뜻이고, 한 달로 바꾸면 약 ±${_fgN(y / Math.sqrt(12), 1)}%입니다. 보통 20 아래는 평온, 30 위는 불안으로 봅니다.</span>`; },
  },
  junk_bond_demand: {
    label: '정크본드 − 우량채 금리 차이 (%p)', up: 'fear', fmt: v => _fgN(v, 2) + '%p',
    what: '<b>정크본드</b>는 신용이 낮은 회사가 높은 이자를 주고 빌리는 채권, <b>우량채(투자등급)</b>는 믿을 만한 회사 채권입니다. 사람들이 위험을 감수할 때는 정크본드도 잘 사 줘서 두 금리 차이가 좁아지고(탐욕), 겁이 나면 정크본드를 팔아 그 금리가 올라 차이가 벌어집니다(공포).',
    ex: (y, c, s) => { const p = _fgPctRank(s, y);
      return `오늘 금리 차이는 <b>${_fgN(y, 2)}%p</b>입니다. <span class="fg-x-mini">예: 우량 회사채 이자가 연 5%라면 정크본드는 연 ${_fgN(5 + y, 2)}% 정도라는 뜻이에요.</span> 지난 1년 중 <b>${_fgRankTxt(p)}</b> 수준으로, ${p < 50 ? '차이가 평소보다 좁은 편(위험을 꺼리지 않음)' : '차이가 평소보다 넓은 편(위험을 꺼림)'}입니다.`; },
  },
  safe_haven_demand: {
    label: '주식 − 국채 20일 수익률 차이 (%p)', up: 'greed', fmt: v => _fgSign(v, 2) + '%p',
    what: '최근 <b>20거래일(약 한 달)</b> 동안 주식(S&P 500)이 번 수익률에서 <b>국채</b>가 번 수익률을 뺀 값입니다. +면 주식이 더 벌어 사람들이 주식에 몰리고(탐욕), −면 안전한 국채가 더 벌어 사람들이 <b>안전자산으로 피신</b>하는 중입니다(공포).',
    ex: y => `오늘 값은 <b>${_fgSign(y, 2)}%p</b>입니다. 최근 20일 동안 ${y >= 0 ? '주식이 국채보다' : '국채가 주식보다'} <b>${_fgN(Math.abs(y), 2)}%p</b> 더 벌었어요. <span class="fg-x-mini">예: 같은 기간 국채가 +1%였다면 주식은 ${_fgSign(1 + y, 1)}%였던 셈입니다.</span>`,
  },
};
// 1년 값 중 오늘 값이 아래에서 몇 % 위치인지 (0~100)
function _fgRankTxt(p) { return p < 50 ? `하위 ${Math.max(1, p)}%` : `상위 ${Math.max(1, 100 - p)}%`; }   // 1년 중 낮은 쪽/높은 쪽
function _fgPctRank(s, y) { if (!s || !s.length) return 50; return Math.round(s.filter(q => q[1] < y).length / s.length * 100); }

function _fgLevel(v) { return v < 25 ? 1 : v < 45 ? 2 : v < 55 ? 3 : v < 75 ? 4 : 5; }
function _fgColor(v) { return `var(--fg-c${_fgLevel(v)})`; }
function _fgKo(v)    { return ['', '극단적 공포', '공포', '중립', '탐욕', '극단적 탐욕'][_fgLevel(v)]; }
function _fgEmoji(v) { return ['', '😱', '😨', '😐', '😊', '🤑'][_fgLevel(v)]; }

function renderHomeFearGreed(fg) {
  if (!fg || fg.score == null) return;
  _homeFg = fg;
  const b = document.getElementById('fg-badge');
  if (b) {
    const v = fg.score;
    // 12-18 카드: 제목 / 큰 숫자 + 단계 / 0~100 눈금 위 지금 자리
    b.innerHTML = `<span class="hm-card-top"><span class="msb-label">${_fgEmoji(v)} 공포·탐욕</span><span class="fg-badge-arrow">›</span></span>`
      + `<span class="hm-fg-row"><span class="fg-badge-score" style="color:${_fgColor(v)}">${Math.round(v)}</span>`
      + `<span class="fg-badge-rating" style="background:${_fgColor(v)}">${_fgKo(v)}</span></span>`
      + `<span class="hm-fg-scale" aria-hidden="true"><i style="left:${Math.max(0, Math.min(100, v))}%"></i></span>`;
    b.hidden = false;
    if (!b._bound) {
      b._bound = true;
      b.addEventListener('click', _openFgModal);
      const ov = document.getElementById('fg-modal');
      document.getElementById('fg-modal-close')?.addEventListener('click', _closeFgModal);
      ov?.addEventListener('click', e => { if (e.target === ov) _closeFgModal(); });
      document.addEventListener('keydown', e => { if (e.key === 'Escape' && ov && !ov.hidden) _closeFgModal(); });
    }
  }
  const ov = document.getElementById('fg-modal');
  if (ov && !ov.hidden) _renderFgModal();   // 열어 둔 채 갱신되면 내용도 새로
}

function _openFgModal()  { const ov = document.getElementById('fg-modal'); if (!ov || !_homeFg) return; _renderFgModal(); ov.hidden = false; }
function _closeFgModal() { const ov = document.getElementById('fg-modal'); if (ov) ov.hidden = true; }

function _fgGaugeSvg(score) {
  const cx = 90, cy = 95, R = 80, r = 58;
  const pt = (v, rad) => { const a = Math.PI * (1 - v / 100); return [cx + rad * Math.cos(a), cy - rad * Math.sin(a)]; };
  let p = '';
  [[0, 25], [25, 45], [45, 55], [55, 75], [75, 100]].forEach(([a, c]) => {
    const [x1, y1] = pt(a, R), [x2, y2] = pt(c, R), [x3, y3] = pt(c, r), [x4, y4] = pt(a, r);
    p += `<path d="M${x1},${y1} A${R},${R} 0 0 1 ${x2},${y2} L${x3},${y3} A${r},${r} 0 0 0 ${x4},${y4} Z" fill="${_fgColor(a + 1)}" stroke="var(--bg-card)" stroke-width="2"/>`;
  });
  const [nx, ny] = pt(score, R + 4);
  p += `<line x1="${cx}" y1="${cy}" x2="${nx}" y2="${ny}" stroke="var(--text)" stroke-width="3" stroke-linecap="round"/><circle cx="${cx}" cy="${cy}" r="5" fill="var(--text)"/>`;
  return `<svg class="fg-m-gauge" width="180" height="104" viewBox="0 0 180 104" aria-hidden="true">${p}</svg>`;
}

function _fgHistSvg(h) {
  const W = 720, H = 170, L = 26, T = 8, B = 20, x0 = h[0][0], x1 = h[h.length - 1][0] || x0 + 1;
  const X = t => L + (t - x0) / (x1 - x0) * (W - L - 6), Y = v => T + (1 - v / 100) * (H - T - B);
  let s = '';
  [[0, 25], [25, 45], [45, 55], [55, 75], [75, 100]].forEach(([a, c]) => {
    s += `<rect x="${L}" y="${Y(c)}" width="${W - L - 6}" height="${Y(a) - Y(c)}" fill="${_fgColor(a + 1)}" opacity=".09"/>`;
  });
  [0, 25, 50, 75, 100].forEach(v => {
    s += `<text x="${L - 6}" y="${Y(v) + 3}" text-anchor="end">${v}</text><line x1="${L}" x2="${W - 6}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--border)" stroke-dasharray="2 4"/>`;
  });
  s += `<path d="${h.map((p, i) => (i ? 'L' : 'M') + X(p[0]).toFixed(1) + ',' + Y(p[1]).toFixed(1)).join('')}" fill="none" stroke="var(--accent)" stroke-width="1.8"/>`;
  const last = h[h.length - 1];
  s += `<circle cx="${X(last[0])}" cy="${Y(last[1])}" r="4" fill="${_fgColor(last[1])}" stroke="var(--bg-card)" stroke-width="2"/>`;
  let mi = 0; const seen = new Set();
  h.forEach(p => {   // 매달 첫 주에 월 표시(두 달에 한 번)
    const d = new Date(p[0]), k = d.getFullYear() + '-' + d.getMonth();
    if (!seen.has(k) && d.getDate() <= 7) { seen.add(k); if (mi++ % 2 === 0) s += `<text x="${X(p[0])}" y="${H - 5}" text-anchor="middle">${d.getMonth() + 1}월</text>`; }
  });
  s += `<line class="fg-h-line" y1="${T}" y2="${H - B}" stroke="var(--muted)" visibility="hidden"/><text class="fg-h-tip" y="${T + 10}" visibility="hidden"></text>`;
  return { svg: `<svg class="fg-m-hist" viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="공포·탐욕 지수 1년 추이">${s}</svg>`, X, W };
}

function _renderFgModal() {
  const fg = _homeFg, body = document.getElementById('fg-modal-body');
  if (!fg || !body) return;
  Object.keys(_fgLineMeta).forEach(k => delete _fgLineMeta[k]);   // 다시 그릴 때 이전 그래프 정보 비움
  const v = fg.score;
  const prev = [['전일', fg.prev_close], ['1주 전', fg.prev_1w], ['1개월 전', fg.prev_1m], ['1년 전', fg.prev_1y]];
  const hist = (fg.history || []).filter(p => Array.isArray(p) && p.length === 2);
  const comps = fg.components || [];
  const hs = hist.length > 1 ? _fgHistSvg(hist) : null;
  body.innerHTML = `
    <div class="fg-m-top">
      ${_fgGaugeSvg(v)}
      <div><button type="button" class="fg-m-big" style="color:${_fgColor(v)}" title="누르면 계산 방법">${v.toFixed(1)}</button>
           <div class="fg-m-rating" style="color:${_fgColor(v)}">${_fgEmoji(v)} ${_fgKo(v)}</div></div>
      <div class="fg-m-prev">${prev.map(([k, x]) => x == null ? '' : `
        <div class="fg-m-pv"><div class="l">${k}</div><div class="v" style="color:${_fgColor(x)}">${(+x).toFixed(1)}</div><div class="r" style="color:${_fgColor(x)}">${_fgKo(x)}</div></div>`).join('')}</div>
    </div>
    <div class="fg-m-calc"${_fgCalcOpen ? '' : ' hidden'}>${_fgCalcHtml(fg)}</div>
    ${hs ? `<div><div class="fg-m-sec">1년 추이</div>${hs.svg}</div>` : ''}
    ${comps.length ? `<div><div class="fg-m-sec">구성 지표 ${comps.length}개 — 이 지표들을 평균해 지수가 나옵니다 <span class="fg-m-hint">· 지표를 누르면 원본 데이터</span></div>
      <div class="fg-m-comp">${comps.map((c, i) => {
        const [n, d] = _FG_COMP_INFO[c.key] || [c.key, ''];
        const open = _fgOpen.has(c.key);
        return `<div class="fg-c${open ? ' open' : ''}" data-key="${c.key}">
          <button type="button" class="fg-c-head" aria-expanded="${open}">
            <span class="n">${n}</span><span class="fg-m-track"><span class="fg-m-fill" style="width:${Math.max(2, c.score)}%;background:${_fgColor(c.score)}"></span></span>
            <span class="s">${Math.round(c.score)}</span><span class="r" style="color:${_fgColor(c.score)}">${_fgKo(c.score)}</span><span class="fg-c-chev">›</span>
            <span class="d">${d}</span></button>
          <div class="fg-c-body">${open ? _fgDetailHtml(c, i) : ''}</div></div>`;
      }).join('')}</div></div>` : ''}
    <div><div class="fg-m-sec">읽는 법</div>
      <div class="fg-m-guide"><div style="flex:25;background:var(--fg-c1)">0–25 극단적 공포</div><div style="flex:20;background:var(--fg-c2)">25–45 공포</div><div style="flex:10;background:var(--fg-c3)">45–55 중립</div><div style="flex:20;background:var(--fg-c4)">55–75 탐욕</div><div style="flex:25;background:var(--fg-c5)">75–100 극단적 탐욕</div></div>
      <p class="fg-m-note">사람들이 겁을 먹으면(공포) 주식을 팔아 가격이 싸지고, 욕심을 내면(탐욕) 비싸지는 경향을 숫자로 나타낸 지표입니다. "남들이 공포에 질렸을 때 사라"는 역발상 참고용이며, 매매 신호는 아닙니다.</p></div>`;
  if (hs) {   // 그래프에 마우스를 올리면 그날 점수
    const svg = body.querySelector('.fg-m-hist'), ln = svg.querySelector('.fg-h-line'), tip = svg.querySelector('.fg-h-tip');
    svg.addEventListener('mousemove', e => {
      const rc = svg.getBoundingClientRect(), mx = (e.clientX - rc.left) / rc.width * hs.W;
      let best = hist[0];
      for (const p of hist) if (Math.abs(hs.X(p[0]) - mx) < Math.abs(hs.X(best[0]) - mx)) best = p;
      const x = hs.X(best[0]), d = new Date(best[0]);
      ln.setAttribute('x1', x); ln.setAttribute('x2', x); ln.setAttribute('visibility', 'visible');
      tip.textContent = `${d.getMonth() + 1}/${d.getDate()} ${Math.round(best[1])} ${_fgKo(best[1])}`;
      tip.setAttribute('x', Math.min(x + 6, hs.W - 120)); tip.setAttribute('visibility', 'visible');
    });
    svg.addEventListener('mouseleave', () => { ln.setAttribute('visibility', 'hidden'); tip.setAttribute('visibility', 'hidden'); });
  }
  body.querySelector('.fg-m-big')?.addEventListener('click', () => {
    _fgCalcOpen = !_fgCalcOpen;
    const el = body.querySelector('.fg-m-calc'); if (el) el.hidden = !_fgCalcOpen;
  });
  body.querySelectorAll('.fg-c').forEach((el, i) => {
    el.querySelector('.fg-c-head').addEventListener('click', () => {
      const key = el.dataset.key, open = !_fgOpen.has(key);
      open ? _fgOpen.add(key) : _fgOpen.delete(key);
      el.classList.toggle('open', open);
      el.querySelector('.fg-c-head').setAttribute('aria-expanded', open);
      const b = el.querySelector('.fg-c-body');
      b.innerHTML = open ? _fgDetailHtml(comps[i], i) : '';
      if (open) _fgBindLine(b);
    });
    if (_fgOpen.has(el.dataset.key)) _fgBindLine(el.querySelector('.fg-c-body'));
  });
}

// ── 공포·탐욕 원본 데이터 펼침 (11-20) ──────────────────────────────────────
const _fgOpen = new Set();   // 펼쳐 둔 지표 (10분 갱신으로 다시 그려도 유지)
let _fgCalcOpen = false;

function _fgCalcHtml(fg) {
  const cs = (fg.components || []).filter(c => c.score != null);
  if (!cs.length) return '';
  const avg = cs.reduce((t, c) => t + c.score, 0) / cs.length;
  return `<div class="fg-m-sec">지수는 이렇게 나옵니다</div>
    <div class="fg-calc-eq">${cs.map(c => `<span style="color:${_fgColor(c.score)}" title="${(_FG_COMP_INFO[c.key] || [c.key])[0]}">${Math.round(c.score)}</span>`).join(' + ')}
      <span class="op">÷ ${cs.length} =</span> <b>${avg.toFixed(1)}</b> <span class="op">→ 발표값</span> <b style="color:${_fgColor(fg.score)}">${fg.score.toFixed(1)}</b></div>
    <p class="fg-m-note">아래 7개 지표가 각각 0~100점을 받고, 그 <b>평균</b>이 공포·탐욕 지수입니다. 소수점 차이는 CNN이 지표마다 갱신 시각이 달라서 생깁니다.
      예를 들어 7개 중 6개가 50점(중립)이어도 하나가 0점(극단적 공포)이면 지수는 약 43점(공포)이 됩니다.</p>`;
}

function _fgDetailHtml(c, i) {
  const D = _FG_DETAIL[c.key], s = (c.series || []).filter(p => Array.isArray(p) && p.length === 2);
  if (!D || s.length < 2) return '<p class="fg-m-note">원본 데이터를 받지 못했습니다.</p>';
  const cmp = (c.compare || []).filter(p => Array.isArray(p) && p.length === 2);
  const y = s[s.length - 1][1], cy = cmp.length ? cmp[cmp.length - 1][1] : null;
  const rank = _fgPctRank(s, y), towardGreed = D.up === 'greed' ? rank : 100 - rank;
  const cmpAt = t => { let best = null; for (const p of cmp) if (Math.abs(p[0] - t) < 2 * 86400000 && (!best || Math.abs(p[0] - t) < Math.abs(best[0] - t))) best = p; return best; };
  const recent = s.slice(-10).reverse();
  const g = _fgLineSvg(s, cmp, D.fmt);
  return `
    <div class="fg-x-now">
      <div><div class="l">${D.label}</div><div class="v">${D.fmt(y)}</div></div>
      ${cy != null ? `<div><div class="l">${D.cmpLabel}</div><div class="v">${D.fmt(cy)}</div></div>` : ''}
      <div><div class="l">1년 중 위치</div><div class="v">${_fgRankTxt(rank)}</div></div>
      <div><div class="l">이 지표 점수</div><div class="v" style="color:${_fgColor(c.score)}">${Math.round(c.score)} · ${_fgKo(c.score)}</div></div>
    </div>
    <div class="fg-x-sec">무엇을 재나요?</div><p class="fg-x-p">${D.what}</p>
    <div class="fg-x-sec">오늘 숫자로 보면</div><p class="fg-x-p">${D.ex(y, cy, s)}</p>
    <div class="fg-x-sec">점수는 어떻게?</div>
    <p class="fg-x-p">값이 클수록 <b>${D.up === 'greed' ? '탐욕' : '공포'}</b> 쪽입니다. CNN은 원본 값이 최근 흐름에서 어디쯤인지 보고 0~100점을 매기며, 정확한 계산식은 공개하지 않습니다.
      참고로 오늘 값은 지난 1년 범위에서 <b>탐욕 쪽으로 ${towardGreed}%</b> 위치이고, CNN 점수는 <b>${Math.round(c.score)}점</b>입니다.</p>
    <div class="fg-x-sec">1년 원본 값${cmp.length ? ` <span class="fg-x-leg"><i class="a"></i>${D.label} <i class="b"></i>${D.cmpLabel}</span>` : ''}</div>
    ${g.svg}
    <div class="fg-x-sec">최근 10일</div>
    <div class="fg-x-tbl-wrap"><table class="fg-x-tbl"><thead><tr><th>날짜</th><th>${D.label}</th>${cmp.length ? `<th>${D.cmpLabel}</th>` : ''}<th>전일 대비</th></tr></thead><tbody>
      ${recent.map((p, k) => { const prev = s[s.length - 2 - k], d = _fgUtcDay(p[0]), ch = prev ? p[1] - prev[1] : null, cp = cmp.length ? cmpAt(p[0]) : null;
        return `<tr><td>${d}${k === 0 && new Date(p[0]).getUTCHours() ? ' <span class="fg-x-live">장중</span>' : ''}</td><td>${D.fmt(p[1])}</td>${cmp.length ? `<td>${cp ? D.fmt(cp[1]) : '—'}</td>` : ''}<td class="${ch == null ? '' : colorCls(ch)}">${ch == null ? '—' : _fgSign(ch, Math.abs(ch) >= 100 ? 0 : 2)}</td></tr>`; }).join('')}
    </tbody></table></div>
    <p class="fg-x-src">출처: CNN Fear & Greed (하루 1개). 날짜는 미국 거래일 기준, "장중"은 아직 끝나지 않은 오늘 값입니다.</p>`;
}

function _fgLineSvg(s, cmp, fmt) {
  const W = 720, H = 160, L = 58, T = 8, B = 20, all = s.concat(cmp);
  const x0 = s[0][0], x1 = s[s.length - 1][0] || x0 + 1;
  let lo = Math.min(...all.map(p => p[1])), hi = Math.max(...all.map(p => p[1]));
  if (hi === lo) { hi += 1; lo -= 1; }
  const pad = (hi - lo) * 0.08; lo -= pad; hi += pad;
  const X = t => L + (t - x0) / (x1 - x0) * (W - L - 6), Y = v => T + (1 - (v - lo) / (hi - lo)) * (H - T - B);
  const path = arr => arr.filter(p => p[0] >= x0).map((p, i) => (i ? 'L' : 'M') + X(p[0]).toFixed(1) + ',' + Y(p[1]).toFixed(1)).join('');
  let g = '';
  for (let k = 0; k <= 3; k++) { const v = lo + (hi - lo) * k / 3;
    g += `<line x1="${L}" x2="${W - 6}" y1="${Y(v)}" y2="${Y(v)}" stroke="var(--border)" stroke-dasharray="2 4"/><text x="${L - 6}" y="${Y(v) + 3}" text-anchor="end">${fmt(v)}</text>`; }
  if (lo < 0 && hi > 0) g += `<line x1="${L}" x2="${W - 6}" y1="${Y(0)}" y2="${Y(0)}" stroke="var(--muted)" stroke-width="1"/>`;
  const seen = new Set(); let mi = 0;
  s.forEach(p => { const d = new Date(p[0]), k = d.getUTCFullYear() + '-' + d.getUTCMonth();
    if (!seen.has(k) && d.getUTCDate() <= 7) { seen.add(k); if (mi++ % 2 === 0) g += `<text x="${X(p[0])}" y="${H - 5}" text-anchor="middle">${d.getUTCMonth() + 1}월</text>`; } });
  if (cmp.length) g += `<path d="${path(cmp)}" fill="none" stroke="var(--muted)" stroke-width="1.4" stroke-dasharray="4 3"/>`;
  g += `<path d="${path(s)}" fill="none" stroke="var(--accent)" stroke-width="1.8"/>`;
  const last = s[s.length - 1];
  g += `<circle cx="${X(last[0])}" cy="${Y(last[1])}" r="3.5" fill="var(--accent)" stroke="var(--bg-card)" stroke-width="2"/>`;
  g += `<line class="fg-h-line" y1="${T}" y2="${H - B}" stroke="var(--muted)" visibility="hidden"/><text class="fg-h-tip" y="${T + 10}" visibility="hidden"></text>`;
  const id = 'fgx' + Math.random().toString(36).slice(2, 8);
  _fgLineMeta[id] = { s, cmp, fmt, X, W };
  return { svg: `<svg class="fg-m-hist fg-x-line" data-id="${id}" viewBox="0 0 ${W} ${H}" width="100%" role="img" aria-label="원본 값 1년 그래프">${g}</svg>` };
}
const _fgLineMeta = {};
const _fgUtcDay = t => { const d = new Date(t); return `${d.getUTCMonth() + 1}/${d.getUTCDate()}`; };   // CNN 날짜 점 = UTC 0시(미국 거래일)

function _fgBindLine(box) {
  const svg = box?.querySelector('.fg-x-line'); if (!svg) return;
  const m = _fgLineMeta[svg.dataset.id]; if (!m) return;
  const ln = svg.querySelector('.fg-h-line'), tip = svg.querySelector('.fg-h-tip');
  svg.addEventListener('mousemove', e => {
    const rc = svg.getBoundingClientRect(), mx = (e.clientX - rc.left) / rc.width * m.W;
    let best = m.s[0];
    for (const p of m.s) if (Math.abs(m.X(p[0]) - mx) < Math.abs(m.X(best[0]) - mx)) best = p;
    let c = null; for (const p of m.cmp) if (!c || Math.abs(p[0] - best[0]) < Math.abs(c[0] - best[0])) c = p;
    const x = m.X(best[0]);
    ln.setAttribute('x1', x); ln.setAttribute('x2', x); ln.setAttribute('visibility', 'visible');
    tip.textContent = `${_fgUtcDay(best[0])} ${m.fmt(best[1])}${c ? ' · 평균 ' + m.fmt(c[1]) : ''}`;
    tip.setAttribute('x', Math.min(x + 6, m.W - 190)); tip.setAttribute('visibility', 'visible');
  });
  svg.addEventListener('mouseleave', () => { ln.setAttribute('visibility', 'hidden'); tip.setAttribute('visibility', 'hidden'); });
}

// ── 경제 캘린더 ──────────────────────────────────────────────────────────────
const _CAT_ICON = {
  'Fed Policy':    '🏦',
  'Inflation':     '📊',
  'Employment':    '👷',
  'GDP':           '📈',
  'Consumer':      '🛒',
  'Manufacturing': '🏭',
};
const _IMP_DOT = {
  high:   '<span class="eco-dot eco-high"  title="중요도 높음"></span>',
  medium: '<span class="eco-dot eco-med"   title="중요도 보통"></span>',
  low:    '<span class="eco-dot eco-low"   title="중요도 낮음"></span>',
};

function renderEconomicCalendar(events, elId = 'eco-cal-body') {
  const el = document.getElementById(elId);
  if (!el) return;
  if (!events || !events.length) {
    el.innerHTML = '<span style="color:var(--muted);font-size:13px">향후 3주 안에 예정된 일정이 없습니다.</span>';
    return;
  }

  // 날짜별 그룹화
  const groups = {};
  events.forEach(ev => {
    if (!groups[ev.date]) groups[ev.date] = [];
    groups[ev.date].push(ev);
  });

  const fmtDate = d => {
    const dt = new Date(d + 'T00:00:00');
    return dt.toLocaleDateString('ko-KR', { month: 'long', day: 'numeric', weekday: 'short' });
  };

  el.innerHTML = Object.entries(groups).map(([date, evs]) => {
    const first = evs[0];
    const dayLabel = first.is_today ? '🔴 오늘' : first.is_tomorrow ? '🟡 내일' : fmtDate(date);
    const rowClass = first.is_today ? 'eco-today' : first.is_tomorrow ? 'eco-tomorrow' : '';
    const rows = evs.map(ev => {
      const icon = _CAT_ICON[ev.category] || '📌';
      const dot  = _IMP_DOT[ev.importance] || _IMP_DOT.low;
      return `<div class="eco-row ${rowClass}">
        <span class="eco-day">${dayLabel}</span>
        <span class="eco-dot-wrap">${dot}</span>
        <span class="eco-icon">${icon}</span>
        <span class="eco-event">${_escHtml(koEcoEvent(ev.event))}</span>
        <span class="eco-cat">${ECO_CAT_KO[ev.category] || ev.category}</span>
      </div>`;
    }).join('');
    return rows;
  }).join('');
}

// ── 홈 경제 일정 배지 + 창 (11-23: 홈 아래 칸 대신, 공포·탐욕 배지처럼) ──
let _homeEco = null;
async function loadHomeEcoBadge() {
  try { _homeEco = await api('/api/economic-calendar?days=21'); } catch { _homeEco = null; }
  const b = document.getElementById('eco-badge');
  if (!b) return;
  if (!_homeEco) { b.hidden = true; return; }
  // 가장 가까운 일정 (같은 날 여러 건이면 중요도 높은 것)
  const rank = { high: 0, medium: 1, low: 2 };
  const next = [..._homeEco].sort((a, c) => (a.days_until - c.days_until) || ((rank[a.importance] ?? 3) - (rank[c.importance] ?? 3)))[0];
  const dday = ev => ev.is_today ? '오늘' : ev.is_tomorrow ? '내일' : `D-${ev.days_until}`;
  const sameDay = next ? _homeEco.filter(e => e.date === next.date).length : 0;
  // 12-18 카드: 제목·D-day / 가장 가까운 일정 이름 / 날짜
  b.innerHTML = `<span class="hm-card-top"><span class="msb-label">📅 다음 경제 일정</span>` +
    (next ? `<span class="eco-badge-when${next.is_today ? ' today' : ''}">${dday(next)}</span>` : '') + `<span class="fg-badge-arrow">›</span></span>` +
    (next ? `<span class="eco-badge-ev">${_IMP_DOT[next.importance] || ''}${_escHtml(koEcoEvent(next.event))}</span>` +
            `<span class="hm-card-sub">${_escHtml(next.date || '')}${sameDay > 1 ? ` · 같은 날 ${sameDay - 1}건 더` : ''}</span>`
          : `<span class="eco-badge-ev">3주 안 일정 없음</span>`);
  b.hidden = false;
  if (!b._bound) {
    b._bound = true;
    const ov = document.getElementById('eco-modal');
    b.addEventListener('click', () => { renderEconomicCalendar(_homeEco || [], 'eco-modal-body'); ov.hidden = false; });
    const close = () => { ov.hidden = true; };
    document.getElementById('eco-modal-close')?.addEventListener('click', close);
    ov?.addEventListener('click', e => { if (e.target === ov) close(); });
    document.addEventListener('keydown', e => { if (e.key === 'Escape' && ov && !ov.hidden) close(); });
  }
}

async function loadEconomicCalendar(elId = 'eco-cal-body') {
  try {
    const events = await api('/api/economic-calendar?days=21');
    renderEconomicCalendar(events, elId);
  } catch {
    const el = document.getElementById(elId);
    if (el) el.innerHTML = '<span style="color:var(--muted);font-size:13px">경제 일정을 불러오지 못했습니다.</span>';
  }
}

// ── 홈 초기화 ────────────────────────────────────────────────────────────────
async function loadHome() {
  const [indices, stocks, news, fg] = await Promise.all([
    api('/api/indices'),
    api('/api/stocks'),
    api('/api/news'),
    api('/api/fear-greed').catch(() => ({})),
  ]);
  _homeStocks = stocks;
  renderMarketStatus();
  buildTickerTape(indices, stocks);
  renderIndices(indices);
  renderHomeFearGreed(fg);
  renderMovers(stocks);
  loadSectorPerf(_sectorPeriod, true);
  renderVolumeLeaders(stocks);
  renderHomeNews(news);
  renderMarketStatBar(stocks);
  loadHomeEcoBadge();
  renderHomeWatchlistSummary();
  renderHomePortfolioSummary();
  // 섹터 기간 버튼 이벤트 (최초 1회 바인딩)
  document.querySelectorAll('.sp-period-btn').forEach(b => {
    b.addEventListener('click', () => loadSectorPerf(b.dataset.period));
  });
  return true;
}

// ── 티커 테이프 ──────────────────────────────────────────────────────────────
function buildTickerTape(indices, stocks) {
  _setUsdKrwFromIndices(indices);   // 포트폴리오 원화 환산용 환율도 같이 갱신
  const tape = document.getElementById('ticker-inner');
  const items = [
    ...indices.map(i => ({ label: koIndex(i.name), value: i.value.toLocaleString('en-US', {minimumFractionDigits:2}), pct: i.change_pct,
                           sym: _INDEX_SYMBOL[i.name] })),
    ...(_isPlaceholderUs(stocks) ? [] : ['AAPL','MSFT','NVDA','TSLA','AMZN','META','GOOGL','JPM','LLY','NFLX']).map(t => {   // 예시 데이터면 종목 가격은 빼고 지수만
      const s = stocks.find(x => x.ticker === t);
      if (!s) return null;
      return { label: s.ticker, value: fmt$(s.price), pct: s.change_pct, sym: s.ticker };
    }).filter(Boolean),
  ];
  // 항목을 누르면 차트로 (마우스를 올리면 흐름이 멈춰서 누르기 쉬움)
  const html = items.map(i =>
    `<span class="tape-item${i.sym ? ' tape-link' : ''}"${i.sym ? ` onclick="navigateToChart('${i.sym}')" title="${i.label} 차트 보기"` : ''}>
       <span class="tape-name">${i.label}</span>
       <span class="tape-val">${i.value}</span>
       <span class="tape-pct ${i.pct >= 0 ? 'up' : 'down'}">${fmtPct(i.pct)}</span>
     </span>`
  ).join('');
  tape.innerHTML = html + html; // 끊김 없는 루프를 위해 복제
}

// 지수 이름 → Yahoo Finance 심볼 매핑
const _INDEX_SYMBOL = {
  'S&P 500':      '^GSPC',
  'NASDAQ':       '^IXIC',
  'Dow Jones':    '^DJI',
  'Russell 2000': '^RUT',
  'PHLX Semi':    '^SOX',
  'VIX':          '^VIX',
  'WTI Crude':    'CL=F',
  'Gold':         'GC=F',
  'Bitcoin':      'BTC-USD',
  '10Y Yield':    '^TNX',
  'DXY':          'DX-Y.NYB',
  'EUR/USD':      'EURUSD=X',
  'USD/JPY':      'JPY=X',
  'USD/KRW':      'KRW=X',
  'KOSPI':        '^KS11',
  'KOSDAQ':       '^KQ11',
  'US500':        'ES=F',
  'US30':         'YM=F',
  'US Tech 100':  'NQ=F',
};

// Overview 3그룹 정의
const _INDEX_GROUPS = [
  { label: '📈 주요 지수', names: ['S&P 500','NASDAQ','Dow Jones','Russell 2000','PHLX Semi','KOSPI','KOSDAQ'] },
  { label: '🛢️ 선물·원자재',  names: ['US500','US30','US Tech 100','WTI Crude','Gold','Bitcoin'] },
  { label: '🏦 금리·환율',    names: ['10Y Yield','DXY','EUR/USD','USD/JPY','USD/KRW','VIX'] },
];

// ── 지수 Overview 3그룹 렌더링 ────────────────────────────────────────────────
function renderIndices(indices) {
  _homeIdx = indices;   // 12-19 홈 시장 상자의 지수 값
  if (_breadthData) _renderBreadth();
  const el = document.getElementById('indices-overview');
  if (!el) return;

  const byName = {};
  for (const i of indices) byName[i.name] = i;

  el.innerHTML = _INDEX_GROUPS.map(group => {
    const rows = group.names.map(name => {
      const i = byName[name];
      if (!i) return '';
      const cls = colorCls(i.change_pct);
      const sym = _INDEX_SYMBOL[name];
      const click = sym ? `onclick="navigateToChart('${sym}')"` : '';

      // 값 포맷
      let valStr;
      if (name === 'Bitcoin')            valStr = '$' + Math.round(i.value).toLocaleString('en-US');
      else if (name === 'EUR/USD') valStr = i.value.toFixed(4);
      else if (name === 'USD/JPY' || name === 'USD/KRW') valStr = i.value.toFixed(2);
      else if (name === '10Y Yield' || name === 'VIX') valStr = i.value.toFixed(2);
      else if (name === 'DXY')           valStr = i.value.toFixed(2);
      else                               valStr = i.value.toLocaleString('en-US', {minimumFractionDigits:2, maximumFractionDigits:2});

      // 변화량 포맷
      const sign = i.change >= 0 ? '+' : '';
      let chgStr;
      if (name === 'Bitcoin') chgStr = sign + '$' + Math.abs(i.change).toLocaleString('en-US', {maximumFractionDigits:0});
      else if (name === 'EUR/USD') chgStr = sign + i.change.toFixed(4);
      else chgStr = sign + i.change.toFixed(2);

      return `<div class="ov-row" ${click}>
        <span class="ov-name">${koIndex(name)}</span>
        <span class="ov-value">${valStr}</span>
        <span class="ov-chg ${cls}">${chgStr} (${fmtPct(i.change_pct)})</span>
      </div>`;
    }).join('');

    return `<div class="ov-group">
      <div class="ov-group-title">${group.label}</div>
      ${rows}
    </div>`;
  }).join('');
}

// ── Top Gainers / Losers ──────────────────────────────────────────────────────
function renderMovers(stocks) {
  // 11-06 홈에서 상승·하락 상위 표를 뺐음 — 표가 없으면 아무것도 안 함 (다시 넣으면 그대로 동작)
  if (!document.getElementById('gainers-body')) return;
  const sorted = [...stocks].sort((a, b) => b.change_pct - a.change_pct);
  const gainers = sorted.slice(0, 10);
  const losers  = sorted.slice(-10).reverse();

  function rows(list) {
    return list.map(s => `
      <tr onclick="navigateToChart('${s.ticker}')">
        <td onclick="event.stopPropagation()" style="width:28px">${starBtn(s.ticker)}</td>
        <td class="m-ticker">${s.ticker}</td>
        <td class="m-name">${stockNameCell(s)}</td>
        <td class="m-price">$${s.price != null ? Number(s.price).toFixed(2) : '—'}</td>
        <td class="m-pct ${colorCls(s.change_pct)}">${fmtPct(s.change_pct)}</td>
      </tr>`).join('');
  }
  document.getElementById('gainers-body').innerHTML = rows(gainers);
  document.getElementById('losers-body').innerHTML  = rows(losers);
}

// ── 홈 뉴스 프리뷰 ───────────────────────────────────────────────────────────
function renderHomeNews(news) {
  const el = document.getElementById('home-news');
  const sentMap = { positive: { cls: 'np-pos', dot: '🟢' }, negative: { cls: 'np-neg', dot: '🔴' }, neutral: { cls: '', dot: '⚪' } };
  el.innerHTML = news.slice(0, 10).map(n => {
    const sm = sentMap[n.sentiment] || sentMap.neutral;
    const tickerBadge = n.ticker
      ? `<span class="news-ticker-badge" onclick="event.stopPropagation();navigateToChart('${n.ticker}')">${n.ticker}</span>`
      : '';
    return `
      <div class="news-preview-item" onclick="window.open('${n.url}','_blank')">
        <div class="np-title" title="${_escHtml(n.title)}">${_escHtml(_newsTitleKo(n))}</div>
        <div class="np-meta">
          <span class="np-sent-dot ${sm.cls}" title="${n.sentiment === 'positive' ? '호재' : n.sentiment === 'negative' ? '악재' : '중립'}"></span>
          <span class="news-source">${n.source}</span>
          <span>${n.time}</span>
          ${tickerBadge}
        </div>
      </div>`;
  }).join('');
}

// ── 홈 — 내 워치리스트 / 포트폴리오 요약 (WL/PT 재사용) ─────────────────────────
function renderHomeWatchlistSummary() {
  const el = document.getElementById('home-watchlist-summary');
  if (!el || typeof WL === 'undefined') return;
  const tickers = WL.load();
  if (!tickers.length) {
    el.innerHTML = `<div class="home-my-empty">관심종목이 없습니다. <a href="javascript:void(0)" onclick="switchView('screener')">종목검색</a>에서 ☆를 눌러 추가하세요.</div>`;
    return;
  }
  const us = window._scStocks || [];
  const kr = window._krStocks || [];
  const rows = tickers
    .map(t => us.find(s => s.ticker === t) || kr.find(s => s.ticker === t))
    .filter(Boolean);
  if (!rows.length) {
    el.innerHTML = `<div class="home-my-empty">데이터 불러오는 중…</div>`;
    return;
  }
  rows.sort((a, b) => Math.abs(b.change_pct || 0) - Math.abs(a.change_pct || 0));
  const top = rows.slice(0, 5);

  // 목표가 도달 종목 (상승 목표: 현재가 ≥ 목표가)
  const hit = typeof WLN === 'undefined' ? [] : rows.filter(s => {
    const tg = WLN.get(s.ticker).target;
    return tg && s.price != null && s.price >= tg;
  }).map(s => s.code || s.ticker);
  const hitHtml = hit.length
    ? `<div class="home-my-target">🎯 목표가 도달 ${hit.length}건 — ${hit.slice(0, 4).join(', ')}${hit.length > 4 ? ' 외' : ''}</div>`
    : '';

  el.innerHTML = `
    <div class="home-my-count">${tickers.length}개 종목 중 변동폭 상위 ${top.length}개</div>
    ${hitHtml}
    <table class="movers-table"><tbody>
      ${top.map(s => {
        const disp = s.code || s.ticker;
        const name = s.code ? (s.name || '') : usKoName(s);
        const pct  = s.change_pct || 0;
        const tg   = typeof WLN !== 'undefined' ? WLN.get(s.ticker).target : null;
        const mark = (tg && s.price != null && s.price >= tg) ? ' <span class="home-my-hit">✓</span>' : '';
        return `<tr onclick="navigateToChart('${s.ticker}')">
          <td class="m-ticker">${disp}${mark}</td>
          <td class="m-name">${name}</td>
          <td class="m-pct ${pct >= 0 ? 'up' : 'down'}">${fmtPct(pct)}</td>
        </tr>`;
      }).join('')}
    </tbody></table>`;
}

function renderHomePortfolioSummary() {
  const el = document.getElementById('home-portfolio-summary');
  if (!el || typeof PT === 'undefined') return;
  const data = PT.load();
  const tickers = Object.keys(data);
  if (!tickers.length) {
    el.innerHTML = `<div class="home-my-empty">포트폴리오가 없습니다. <a href="javascript:void(0)" onclick="switchView('portfolio')">포트폴리오</a> 탭에서 보유 종목을 추가하세요.</div>`;
    return;
  }
  const us = window._scStocks || [];
  const kr = window._krStocks || [];
  // 국내는 원화 그대로, 해외는 달러/원 환율로 원화 환산해 합산 (원·달러가 섞여 더해지던 문제)
  const rate = usdKrw().rate;
  let totalCost = 0, totalValue = 0, found = 0;
  tickers.forEach(t => {
    const h = data[t];
    const s = us.find(x => x.ticker === t) || kr.find(x => x.ticker === t);
    if (!s || s.price == null) return;
    found++;
    const fx = isKrTicker(t) ? 1 : rate;
    totalCost  += h.qty * h.avgPrice * (h.avgCur === 'KRW' ? 1 : fx);   // 원화로 입력한 미국 종목은 원화 그대로
    totalValue += h.qty * s.price * fx;
  });
  if (!found) {
    el.innerHTML = `<div class="home-my-empty">데이터 불러오는 중…</div>`;
    return;
  }
  const pnl    = totalValue - totalCost;
  const pnlPct = totalCost > 0 ? (pnl / totalCost) * 100 : 0;
  const cls    = pnl >= 0 ? 'up' : 'down';

  // 목표가 도달 종목
  const hit = typeof PTN === 'undefined' ? [] : tickers.filter(t => {
    const tg = PTN.get(t).target;
    const s  = us.find(x => x.ticker === t) || kr.find(x => x.ticker === t);
    return tg && s && s.price != null && s.price >= tg;
  });
  const hitHtml = hit.length
    ? `<div class="home-my-target">🎯 목표가 도달 ${hit.length}건 — ${hit.slice(0, 4).join(', ')}${hit.length > 4 ? ' 외' : ''}</div>`
    : '';

  el.innerHTML = `
    <div class="home-my-count">${tickers.length}개 보유 종목</div>
    <div class="home-pf-value">${fmtKrw(totalValue)}</div>
    <div class="home-pf-pnl ${cls}">${fmtKrwSigned(pnl, true)} (${fmtPct(pnlPct)})</div>
    ${hitHtml}`;
}

// ── 뉴스 북마크 저장소 (url -> 뉴스 아이템) ──────────────────────────────────
const NB_KEY = 'stockview_news_bookmarks';
const NB = {
  _map: null,
  load() {
    if (this._map) return this._map;
    try { this._map = JSON.parse(localStorage.getItem(NB_KEY) || '{}'); }
    catch { this._map = {}; }
    return this._map;
  },
  save() { localStorage.setItem(NB_KEY, JSON.stringify(this._map)); },
  has(url) { return !!this.load()[url]; },
  toggle(item) {
    const m = this.load();
    if (m[item.url]) delete m[item.url];
    else m[item.url] = item;
    this.save();
    return !!m[item.url];
  },
};

// ── 뉴스 탭 ──────────────────────────────────────────────────────────────────
let _allNews        = [];
let _allReports     = [];
let _activeSubtab   = 'news';
let _activeSentiment = 'all';
let _activeSource    = 'all';
let _activeMarket    = 'all';
let _activeKeyword   = '';
let _showBookmarkedOnly = false;

// 11-22 개편: 분야 탭·주요 뉴스·한 줄 목록·오른쪽 요약. 보기 설정(분야·오른쪽 칸·한글/원문)은 localStorage NXV
const NX_CATS = { all: '전체', econ: '📈 경제·증시', world: '🌍 세계·정치', tech: '💻 기술',
                  energy: '🛢 에너지', policy: '🏛 정책기관', sports: '⚽ 스포츠', general: '📰 종합' };
// 실시간 주요 뉴스 후보: 통신사·주요 언론 (출처 이름 앞부분). 스포츠·종합(연예·부고)은 넣지 않는다 (11-23)
const _NX_TOP = /^(Reuters|AP|Financial Times|NYT|BBC|연합뉴스|Finnhub\/(Reuters|Bloomberg))/;
let _nxView = (() => {
  const d = { cat: 'all', side: true, lang: 'ko' };
  try { return Object.assign(d, JSON.parse(localStorage.getItem('NXV') || '{}')); } catch { return d; }
})();
let _nxLimit = 150;
const _NX_HOT_SKIP = new Set(['sports', 'general']);
let _nxHot = [];                                   // 실시간 주요 뉴스 (오른쪽 칸 ④ · 한 줄 넘김 ②가 같이 씀)
let _nxRot = { i: 0, timer: null, hover: false };  // ② 한 줄 자동 넘김 상태
let _nxPending = null;                             // ⑤ 아직 화면에 안 넣은 새 뉴스 목록
let _nxArchive = null;                             // 지난 날짜 보기 'YYYY-MM-DD' (11-24 뉴스 쌓기), null = 오늘(실시간)
function _kstToday() { return new Date().toLocaleDateString('sv-SE', { timeZone: 'Asia/Seoul' }); }

// 📅 날짜 칸 꾸미기 (12-06): 기본 날짜 입력은 브라우저마다 「12/06/2026 📅」처럼 투박 → 「‹ 📅 12월 6일 (토) ›」 알약.
// 진짜 <input type=date>는 그대로 두고 투명하게 겹친다(누르면 달력). 화살표는 하루씩 옮기고 change 이벤트를 낸다.
const _SV_WD = '일월화수목금토';
function _svDateLabel(v) {
  if (!v) return '날짜';
  const [y, m, d] = v.split('-').map(Number), t = _kstToday();
  return (v === t ? '오늘 · ' : '') + (y !== +t.slice(0, 4) ? y + '년 ' : '') + `${m}월 ${d}일 (${_SV_WD[new Date(y, m - 1, d).getDay()]})`;
}
function _svDateSync(inp) {
  const w = inp && inp.closest('.sv-date'); if (!w) return;
  w.querySelector('.sv-date-l').textContent = _svDateLabel(inp.value);
  w.querySelector('.sv-date-p').disabled = !!(inp.min && inp.value <= inp.min);
  w.querySelector('.sv-date-n').disabled = !!(inp.max && inp.value >= inp.max);
}
function _svDate(inp) {
  if (!inp) return;
  if (inp.closest('.sv-date')) { _svDateSync(inp); return; }
  const w = document.createElement('span'); w.className = 'sv-date';
  inp.replaceWith(w);
  w.innerHTML = '<button type="button" class="sv-date-p" aria-label="하루 전">‹</button><label class="sv-date-b"><span aria-hidden="true">📅</span><span class="sv-date-l"></span></label><button type="button" class="sv-date-n" aria-label="하루 뒤">›</button>';
  w.querySelector('.sv-date-b').appendChild(inp);
  const step = n => {
    if (!inp.value) return;
    const d = new Date(inp.value + 'T12:00:00'); d.setDate(d.getDate() + n);
    const v = d.toLocaleDateString('sv-SE');
    if ((inp.min && v < inp.min) || (inp.max && v > inp.max)) return;
    inp.value = v; _svDateSync(inp); inp.dispatchEvent(new Event('change', { bubbles: true }));
  };
  w.querySelector('.sv-date-p').onclick = () => step(-1);
  w.querySelector('.sv-date-n').onclick = () => step(1);
  inp.addEventListener('change', () => _svDateSync(inp));
  inp.addEventListener('click', e => { try { inp.showPicker(); e.preventDefault(); } catch {} });   // 칸 어디를 눌러도 달력
  _svDateSync(inp);
}

// 📅 날짜 고르기: 쌓아 둔 그날 뉴스를 같은 화면(분야 탭·필터·검색)으로 본다. 빈 값·오늘 = 실시간으로 돌아감
async function _setNewsDate(day) {
  const inp = document.getElementById('nx-date'), todayBtn = document.getElementById('nx-date-today');
  if (!day || day >= _kstToday()) {
    _nxArchive = null;
    if (inp) inp.value = _kstToday();
    if (todayBtn) todayBtn.hidden = true;
    try { _allNews = await api('/api/news'); } catch {}
  } else {
    _nxArchive = day;
    if (inp) inp.value = day;
    if (todayBtn) todayBtn.hidden = false;
    document.getElementById('news-list').innerHTML = '<div style="color:var(--muted);padding:20px 0;text-align:center">불러오는 중…</div>';
    let rows = [];
    try { rows = await api(`/api/news-archive?date=${day}`); } catch {}
    if (_nxArchive !== day) return;
    _allNews = (rows || []).map(n => ({ ...n,
      time: new Date((n.timestamp || 0) * 1000).toLocaleTimeString('ko-KR', { hour: '2-digit', minute: '2-digit', timeZone: 'Asia/Seoul' }) }));
  }
  _svDateSync(inp);
  _nxPending = null; _nxLimit = 150;
  _populateSourceFilter(_allNews);
  renderNews();
}
async function _initNewsDate() {
  const inp = document.getElementById('nx-date');
  if (!inp || inp._bound) return;
  inp._bound = true;
  inp.value = inp.max = _kstToday();
  _svDate(inp);
  try { const days = await api('/api/news-archive/days'); if (days && days.length) inp.min = days[days.length - 1].day; } catch {}
  _svDateSync(inp);
  inp.addEventListener('change', () => _setNewsDate(inp.value));
  document.getElementById('nx-date-today')?.addEventListener('click', () => _setNewsDate(''));
}
function _nxSave() { try { localStorage.setItem('NXV', JSON.stringify(_nxView)); } catch {} }
function _nxTitle(n) { return (_nxView.lang === 'ko' && n.title_ko) ? n.title_ko : n.title; }
function _newsTitleKo(n) { return n.title_ko || n.title; }   // 홈용
function _toggleNewsLang() {   // 뉴스·리포트 같이 (11-28 QA: 리포트엔 전환이 없었음)
  _nxView.lang = _nxView.lang === 'ko' ? 'en' : 'ko'; _nxSave(); renderNews();
  if (_allReports.length) renderReports(_activeReportType);
}
function _toggleNewsSide() { _nxView.side = !_nxView.side; _nxSave(); renderNews(); }
function _setNewsCat(c) { _nxView.cat = c; _nxLimit = 150; _nxSave(); renderNews(); window.scrollTo({ top: 0 }); }

function _toggleBookmarkFilter() {
  _showBookmarkedOnly = !_showBookmarkedOnly;
  const btn = document.getElementById('news-bookmark-toggle');
  if (btn) btn.classList.toggle('on', _showBookmarkedOnly);
  renderNews();
}

function _toggleNewsBookmark(url) {
  const item = _allNews.find(n => n.url === url) || NB.load()[url];
  if (!item) return;
  NB.toggle(item);
  renderNews();
}

function _escHtml(s) {
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}
function _highlightKw(text, kw) {
  const esc = _escHtml(text);
  if (!kw) return esc;
  const kwEsc = _escHtml(kw).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return esc.replace(new RegExp('(' + kwEsc + ')', 'gi'), '<mark class="kw-hl">$1</mark>');
}

function _populateSourceFilter(news) {
  const sel = document.getElementById('news-src-filter');
  if (!sel) return;
  const sources = [...new Set(news.map(n => n.source).filter(Boolean))].sort();
  const cur = sel.value;
  sel.innerHTML = '<option value="all">전체 출처</option>' +
    sources.map(s => `<option value="${s}"${s === cur ? ' selected' : ''}>${s}</option>`).join('');
}

function initNews() {
  // 서브탭 전환
  document.querySelectorAll('.news-subtab').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.news-subtab').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      _activeSubtab = btn.dataset.subtab;
      document.getElementById('news-panel').style.display         = _activeSubtab === 'news'         ? '' : 'none';
      document.getElementById('reports-panel').style.display      = _activeSubtab === 'reports'      ? '' : 'none';
      document.getElementById('disclosures-panel').style.display  = _activeSubtab === 'disclosures'  ? '' : 'none';
      document.getElementById('broker-panel').style.display       = _activeSubtab === 'broker'       ? '' : 'none';
      document.getElementById('dr-panel').style.display           = _activeSubtab === 'dr'           ? '' : 'none';
      if (_activeSubtab === 'dr' && !window._drOpening && typeof loadDailyReport === 'function') loadDailyReport();
      if (_activeSubtab === 'broker') loadBrokerResearch();
      if (_activeSubtab === 'reports' && _allReports.length === 0) {
        loadReports();
      }
      if (_activeSubtab === 'disclosures') {
        loadDisclosures();
        loadDartFeed();
      }
    });
  });

  // News 필터 (감성 + 소스)
  _initNewsDate();
  api('/api/news').then(news => {
    _allNews = news;
    _populateSourceFilter(news);
    renderNews();
  });
  document.querySelectorAll('#nx-sent button').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('#nx-sent button').forEach(b => b.classList.remove('on'));
      btn.classList.add('on');
      _activeSentiment = btn.dataset.sentiment;
      renderNews();
    });
  });
  document.getElementById('news-src-filter')?.addEventListener('change', e => {
    _activeSource = e.target.value;
    renderNews();
  });
  document.querySelectorAll('#nx-market button').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('#nx-market button').forEach(b => b.classList.remove('on'));
      btn.classList.add('on');
      _activeMarket = btn.dataset.market;
      renderNews();
    });
  });

  // 키워드 검색 (debounce 300ms)
  let _kwTimer = null;
  document.getElementById('news-kw-search')?.addEventListener('input', e => {
    clearTimeout(_kwTimer);
    _kwTimer = setTimeout(() => {
      _activeKeyword = e.target.value.trim().toLowerCase();
      renderNews();
    }, 300);
  });

  // Reports 타입 필터
  document.querySelectorAll('.report-tag').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.report-tag').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      renderReports(btn.dataset.rtype);
    });
  });

  // 공시 새로고침 버튼
  document.getElementById('disclosures-refresh-btn')?.addEventListener('click', () => {
    loadDisclosures(true);
  });

  // 공시 카테고리 필터
  document.querySelectorAll('#disclosures-panel .report-tag').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('#disclosures-panel .report-tag').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      renderDisclosures(_allDisclosures, btn.dataset.dcat);
      _activeDcat = btn.dataset.dcat;
    });
  });
}

let _disclosuresLoaded = false;
let _allDisclosures = [];
let _activeDcat = 'all';
let _showDisclosuresBookmarkedOnly = false;

function _toggleDisclosuresBookmarkFilter() {
  _showDisclosuresBookmarkedOnly = !_showDisclosuresBookmarkedOnly;
  const btn = document.getElementById('disclosures-bookmark-toggle');
  if (btn) btn.classList.toggle('active', _showDisclosuresBookmarkedOnly);
  renderDisclosures(_allDisclosures, _activeDcat);
}

function _toggleDisclosureBookmark(link) {
  const item = _allDisclosures.find(d => d.link === link) || NB.load()[link];
  if (!item) return;
  NB.toggle({ ...item, url: link, is_disclosure: true });
  renderDisclosures(_allDisclosures, _activeDcat);
}

function loadDisclosures(force = false) {
  if (_disclosuresLoaded && !force) return;
  const el = document.getElementById('disclosures-list');
  el.innerHTML = '<div style="color:var(--muted);padding:20px 0">불러오는 중…</div>';
  api('/api/kr-disclosures').then(data => {
    _disclosuresLoaded = true;
    _allDisclosures = data;
    const active = document.querySelector('#disclosures-panel .report-tag.active');
    renderDisclosures(data, active ? active.dataset.dcat : 'all');
  }).catch(() => {
    el.innerHTML = '<div style="color:var(--muted);padding:20px 0">데이터를 불러올 수 없습니다.</div>';
  });
}

// 공시 회사명 → 종목 매칭 (5번: 정확히 일치하는 이름만 링크, 동명이인 오매칭 방지)
function _matchDisclosureStock(company) {
  const krStocks = window._krStocks || [];
  return krStocks.find(s => s.name === company) || null;
}

function renderDisclosures(items, dcat = 'all') {
  const el = document.getElementById('disclosures-list');
  // 북마크는 News·Reports와 NB 저장소를 공유 — is_disclosure 필드로 다른 항목과 구분
  let list = _showDisclosuresBookmarkedOnly
    ? Object.values(NB.load()).filter(item => item.is_disclosure)
    : (dcat === 'all' ? items : (items || []).filter(d => d.category === dcat));
  if (!list || !list.length) {
    const emptyMsg = _showDisclosuresBookmarkedOnly ? '북마크한 공시가 없습니다.' : '해당하는 공시가 없습니다.';
    el.innerHTML = `<div style="color:var(--muted);padding:20px 0">${emptyMsg}</div>`;
    return;
  }
  el.innerHTML = list.map(d => {
    const matched = _matchDisclosureStock(d.company);
    const companyHtml = matched
      ? `<span class="disclosure-company disclosure-company-link" title="차트에서 ${d.company} 보기"
          onclick="event.stopPropagation(); navigateToChart('${matched.ticker}')">${d.company}</span>`
      : `<span class="disclosure-company">${d.company}</span>`;
    const bookmarked = NB.has(d.link);
    return `
    <div class="disclosure-card" onclick="window.open('${d.link}','_blank')">
      <span class="disclosure-time">${d.time}</span>
      ${companyHtml}
      <span class="disclosure-title">${d.title}</span>
      <span class="disclosure-type">${d.type}</span>
      <button class="news-bookmark-btn${bookmarked ? ' active' : ''}"
              onclick="event.stopPropagation(); _toggleDisclosureBookmark('${d.link}')"
              title="${bookmarked ? '북마크 해제' : '북마크'}">${bookmarked ? '★' : '☆'}</button>
    </div>`;
  }).join('');
}

function loadReports() {
  document.getElementById('reports-list').innerHTML = '<div style="color:var(--muted);padding:20px 0">불러오는 중…</div>';
  api('/api/reports').then(data => {
    _allReports = data;
    renderReports('all');
  });
}

let _showReportsBookmarkedOnly = false;
let _activeReportType = 'all';

function _toggleReportsBookmarkFilter() {
  _showReportsBookmarkedOnly = !_showReportsBookmarkedOnly;
  const btn = document.getElementById('reports-bookmark-toggle');
  if (btn) btn.classList.toggle('active', _showReportsBookmarkedOnly);
  renderReports(_activeReportType);
}

function _toggleReportBookmark(url) {
  const item = _allReports.find(r => r.url === url) || NB.load()[url];
  if (!item) return;
  NB.toggle(item);
  renderReports(_activeReportType);
}

function renderReports(rtype) {
  _activeReportType = rtype;
  // 북마크는 News와 같은 NB 저장소를 공유 — report_type 필드로 뉴스 항목과 구분
  const list = _showReportsBookmarkedOnly
    ? Object.values(NB.load()).filter(item => item.report_type != null)
    : (rtype === 'all' ? _allReports : _allReports.filter(r => r.report_type === rtype));
  const el = document.getElementById('reports-list');
  const rpLang = document.getElementById('rp-lang-toggle');
  if (rpLang) { rpLang.textContent = _nxView.lang === 'ko' ? '가 한글' : 'A 원문'; rpLang.classList.toggle('active', _nxView.lang === 'ko'); }
  if (!list.length) {
    const emptyMsg = _showReportsBookmarkedOnly ? '북마크한 리포트가 없습니다.' : '리포트가 없습니다.';
    el.innerHTML = `<div style="color:var(--muted);padding:20px 0">${emptyMsg}</div>`;
    return;
  }
  const badgeClass = t => 'badge-' + t.replace(/\s+/g, '-');
  el.innerHTML = list.map(r => {
    const tickerBadge = r.ticker
      ? `<span class="news-ticker-badge" onclick="event.stopPropagation();navigateToChart('${r.ticker}')">${r.ticker}</span>`
      : '';
    const bookmarked = NB.has(r.url);
    return `
      <div class="report-card" onclick="window.open('${r.url}','_blank')">
        <span class="report-type-badge ${badgeClass(r.report_type)}">${koReportType(r.report_type)}</span>
        <div class="news-body">
          <div class="news-title"${_nxView.lang === 'ko' && r.title_ko ? ` title="${_escHtml(r.title)}"` : ''}>${_escHtml(_nxTitle(r))}${_nxView.lang === 'ko' && r.title_ko ? '<span class="nx-tr" title="영어 제목을 자동 번역했어요">번역</span>' : ''}</div>
          <div class="news-meta">
            <span class="news-source">${r.source}</span>
            <span>${r.time}</span>
            ${tickerBadge}
          </div>
        </div>
        <button class="news-bookmark-btn${bookmarked ? ' active' : ''}"
                onclick="event.stopPropagation(); _toggleReportBookmark('${r.url}')"
                title="${bookmarked ? '북마크 해제' : '북마크'}">${bookmarked ? '★' : '☆'}</button>
      </div>`;
  }).join('');
}
function renderNews() {
  // 북마크는 Reports·Disclosures와 NB 저장소를 공유 — report_type/is_disclosure 필드로 두 항목 모두 제외
  let base = _showBookmarkedOnly ? Object.values(NB.load()).filter(item => item.report_type == null && !item.is_disclosure)
    : _allNews;
  if (_activeSentiment !== 'all') base = base.filter(n => n.sentiment === _activeSentiment);
  if (_activeSource !== 'all') base = base.filter(n => n.source === _activeSource);
  if (_activeMarket !== 'all') base = base.filter(n => n.market === _activeMarket);
  const kw = _activeKeyword;
  if (kw) base = base.filter(n =>
    (n.title || '').toLowerCase().includes(kw) || (n.title_ko || '').toLowerCase().includes(kw) ||
    (n.source || '').toLowerCase().includes(kw));

  // 분야 탭 (숫자 = 다른 필터를 적용한 뒤 분야별 기사 수)
  const catOf = n => n.category || 'econ';
  const cnt = {};
  base.forEach(n => { cnt[catOf(n)] = (cnt[catOf(n)] || 0) + 1; });
  if (_nxView.cat !== 'all' && !NX_CATS[_nxView.cat]) _nxView.cat = 'all';
  const tabs = document.getElementById('nx-cats');
  if (tabs) tabs.innerHTML = Object.entries(NX_CATS)
    .filter(([k]) => k === 'all' || cnt[k] || k === _nxView.cat)
    .map(([k, v]) => `<button class="nx-cat${k === _nxView.cat ? ' on' : ''}" onclick="_setNewsCat('${k}')">${v}<b>${k === 'all' ? base.length : (cnt[k] || 0)}</b></button>`)
    .join('');
  const list = _nxView.cat === 'all' ? base : base.filter(n => catOf(n) === _nxView.cat);

  const langBtn = document.getElementById('nx-lang-toggle');
  if (langBtn) { langBtn.textContent = _nxView.lang === 'ko' ? '한글 제목' : '원문 제목'; /* 12-06 「가 한글」이 뭔지 몰라서 */ langBtn.classList.toggle('on', _nxView.lang === 'ko'); }
  document.getElementById('nx-side-toggle')?.classList.toggle('on', _nxView.side);
  document.getElementById('nx-grid')?.classList.toggle('no-side', !_nxView.side);

  const countEl = document.getElementById('news-kw-count');
  if (countEl) { countEl.textContent = kw ? `${list.length}건` : ''; countEl.style.display = kw ? 'inline' : 'none'; }

  const el = document.getElementById('news-list');
  const heroEl = document.getElementById('nx-hero-wrap');
  _renderNewsSide(list, base);
  if (!list.length) {
    const emptyMsg = _showBookmarkedOnly ? '북마크한 뉴스가 없습니다.'
      : kw ? `"<b>${_escHtml(kw)}</b>"에 해당하는 뉴스가 없습니다.` : '뉴스가 없습니다.';
    if (heroEl) heroEl.innerHTML = '';
    el.innerHTML = `<div style="color:var(--muted);padding:20px 0;text-align:center">${emptyMsg}</div>`;
    return;
  }

  const meta = n => {
    const tk = n.ticker ? `<span class="news-ticker-badge" title="${_escHtml(usNameKo(n.ticker, ''))}" onclick="event.stopPropagation();navigateToChart('${_escHtml(n.ticker)}')">${_escHtml(n.ticker)}</span>` : '';
    const tr = (_nxView.lang === 'ko' && n.title_ko) ? '<span class="nx-tr" title="영어 제목을 자동 번역했어요">번역</span>' : '';
    return `<div class="nx-meta"><span class="nx-chip ${catOf(n)}">${NX_CATS[catOf(n)] || ''}</span>` +
      `<span class="news-market-flag">${n.market === 'KR' ? '🇰🇷' : '🌐'}</span>` +
      `<span class="nx-src">${_escHtml(n.source || '')}</span><span>${_escHtml(n.time || '')}</span>${tr}${tk}</div>`;
  };
  const open = n => `onclick="window.open('${_escHtml(n.url)}','_blank')"`;

  // 실시간 주요 뉴스: 통신사·주요 언론의 12시간 이내 최신 15건 (지금 분야 탭을 따름, 스포츠·종합 제외, 북마크·검색 중엔 숨김)
  //   데스크톱은 오른쪽 칸 맨 위(④), 오른쪽 칸을 접었거나 휴대폰이면 목록 위 한 줄 넘김(②) — 11-23
  const now = Date.now() / 1000;
  _nxHot = (_showBookmarkedOnly || kw || _nxArchive) ? [] :
    (() => {   // 같은 제목이 두 출처에서 오면 하나만
      const seen = new Set(), out = [];
      for (const n of list) {
        if (out.length >= 15) break;
        if (!_NX_TOP.test(n.source || '') || _NX_HOT_SKIP.has(catOf(n)) || now - (n.timestamp || 0) >= 12 * 3600) continue;
        if (seen.has(n.title)) continue;
        seen.add(n.title); out.push(n);
      }
      return out;
    })();
  if (heroEl) {
    _nxNewBarRender();
    heroEl.innerHTML = (_nxArchive ? `<div class="nx-archive-bar">📅 <b>${_nxArchive.slice(5).replace('-', '/')}</b> 뉴스 보는 중 · ${_allNews.length.toLocaleString()}건 <button type="button" onclick="_setNewsDate('')">오늘 뉴스로</button></div>` : '') +
      (_nxHot.length ? `<div class="nx-rot" id="nx-rot" onmouseenter="_nxRot.hover=true" onmouseleave="_nxRot.hover=false"></div>` : '');
    if (_nxRot.i >= _nxHot.length) _nxRot.i = 0;
    _nxRotShow();
    _nxRotStart();
  }
  _renderNewsHot();

  // 시간대별 묶음 한 줄 목록
  const rest = list;
  const shown = rest.slice(0, _nxLimit);
  const grp = n => {
    if (_nxArchive) return new Date((n.timestamp || 0) * 1000).toLocaleTimeString('ko-KR', { hour: 'numeric', timeZone: 'Asia/Seoul' }) + '대';   // 지난 날짜는 시간대별
    const h = (now - (n.timestamp || 0)) / 3600; return h < 1 ? '최근 1시간' : h < 6 ? '6시간 이내' : h < 24 ? '오늘' : '그 이전';
  };
  let html = '', g = null;
  shown.forEach(n => {
    const k = _showBookmarkedOnly ? '북마크' : grp(n);
    if (k !== g) { if (g !== null) html += '</div>'; html += `<div class="nx-group">${k}</div><div class="nx-list">`; g = k; }
    const bm = NB.has(n.url);
    const translated = _nxView.lang === 'ko' && n.title_ko;
    html += `<div class="nx-row" ${open(n)}><div class="nx-bar ${n.sentiment || ''}"></div><div class="nx-body">` +
      `<div class="t">${_highlightKw(_nxTitle(n), kw)}</div>` +
      (translated ? `<div class="nx-orig" title="${_escHtml(n.title)}">${_escHtml(n.title)}</div>` : '') +
      (n.summary ? `<div class="s">${_escHtml(n.summary)}</div>` : '') + meta(n) + `</div>` +
      `<button class="news-bookmark-btn${bm ? ' active' : ''}" onclick="event.stopPropagation(); _toggleNewsBookmark('${_escHtml(n.url)}')" title="${bm ? '북마크 해제' : '북마크'}">${bm ? '★' : '☆'}</button></div>`;
  });
  if (g !== null) html += '</div>';
  if (rest.length > shown.length)
    html += `<button class="nx-more" onclick="_nxLimit += 150; renderNews()">더 보기 (${rest.length - shown.length}건 남음)</button>`;
  el.innerHTML = html;
}

function _nxAgo(ts) {
  const m = Math.max(0, Math.round((Date.now() / 1000 - (ts || 0)) / 60));
  return m < 1 ? '방금' : m < 60 ? `${m}분 전` : m < 1440 ? `${Math.floor(m / 60)}시간 전` : `${Math.floor(m / 1440)}일 전`;
}
function _nxIsNew(n) { return Date.now() / 1000 - (n.timestamp || 0) < 30 * 60; }   // 30분 이내 = NEW
function _nxSrc(n) { return _escHtml((n.source || '').replace(/^Finnhub\//, '')); }

// ④ 오른쪽 칸 맨 위: 실시간 주요 뉴스 8건 (스크롤해도 따라옴)
function _renderNewsHot() {
  const side = document.getElementById('nx-side');
  if (!side || !_nxView.side) return;
  side.querySelector('.nx-hot')?.remove();
  if (!_nxHot.length) return;
  side.insertAdjacentHTML('afterbegin',
    `<div class="nx-box nx-hot"><div class="nx-hot-hd"><span class="nx-dot"></span>실시간 주요 뉴스<span>통신사·주요 언론</span></div>` +
    _nxHot.slice(0, 8).map(n => `<div class="nx-hot-row${_nxIsNew(n) ? ' new' : ''}" onclick="window.open('${_escHtml(n.url)}','_blank')" title="${_escHtml(n.title)}">` +
      `<div class="t">${_nxIsNew(n) ? '<span class="nx-new">NEW</span>' : ''}${_escHtml(_nxTitle(n))}</div>` +
      `<div class="m">${_nxSrc(n)} · ${_nxAgo(n.timestamp)}</div></div>`).join('') + `</div>`);
}

// ② 한 줄 자동 넘김: 6초마다 다음 기사 (마우스를 올리면 멈춤, ◀ ▶, 휴대폰은 옆으로 밀기, '동작 줄이기' 설정이면 자동 넘김 안 함)
function _nxRotShow() {
  const el = document.getElementById('nx-rot');
  if (!el || !_nxHot.length) return;
  const n = _nxHot[_nxRot.i % _nxHot.length];
  el.innerHTML = `<span class="lb"><span class="nx-dot"></span>실시간</span>` +
    `<span class="t" onclick="window.open('${_escHtml(n.url)}','_blank')" title="${_escHtml(n.title)}">${_nxIsNew(n) ? '<span class="nx-new">NEW</span>' : ''}${_escHtml(_nxTitle(n))}</span>` +
    `<span class="m">${_nxSrc(n)} · ${_nxAgo(n.timestamp)}</span>` +
    `<span class="ctl"><button onclick="_nxRotStep(-1)" title="이전">◀</button><span class="pg">${_nxRot.i % _nxHot.length + 1}/${_nxHot.length}</span><button onclick="_nxRotStep(1)" title="다음">▶</button></span>`;
  if (!el._swipe) {   // 휴대폰: 옆으로 밀어 넘기기
    el._swipe = true;
    let x0 = null;
    el.addEventListener('touchstart', e => { x0 = e.touches[0].clientX; }, { passive: true });
    el.addEventListener('touchend', e => {
      if (x0 === null) return;
      const dx = e.changedTouches[0].clientX - x0; x0 = null;
      if (Math.abs(dx) > 40) _nxRotStep(dx < 0 ? 1 : -1);
    });
  }
}
function _nxRotStep(d) {
  if (!_nxHot.length) return;
  _nxRot.i = (_nxRot.i + d + _nxHot.length) % _nxHot.length;
  _nxRotShow();
  _nxRotStart();   // 손으로 넘기면 6초를 다시 센다
}
function _nxRotStart() {
  clearInterval(_nxRot.timer);
  if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
  _nxRot.timer = setInterval(() => {
    const el = document.getElementById('nx-rot');
    if (!el || _currentView !== 'news' || document.hidden || _nxRot.hover || !el.offsetParent) return;   // 숨겨져 있으면(데스크톱 오른쪽 칸 보일 때) 쉼
    _nxRot.i = (_nxRot.i + 1) % Math.max(1, _nxHot.length);
    _nxRotShow();
  }, 6000);
}

// ⑤ 새 기사 알림: 뉴스 탭을 보는 중 새 기사가 오면 목록을 바로 바꾸지 않고 "새 기사 N건"을 띄운다 (읽던 위치 유지)
function _nxNewBarHtml() {
  const have = new Set(_allNews.map(n => n.url));
  const k = (_nxPending || []).filter(n => !have.has(n.url)).length;
  return k ? `<button class="nx-newbar" onclick="_nxApplyPending()">↑ 새 기사 ${k}건 — 눌러서 보기</button>` : '';
}
function _nxOnNewsUpdate(news) {
  if (_nxArchive) return;   // 지난 날짜를 보는 중엔 새 기사로 바꾸지 않음
  const have = new Set(_allNews.map(n => n.url));
  const fresh = news.filter(n => !have.has(n.url)).length;
  if (!fresh || !_allNews.length) {   // 새 기사 없음(번역만 바뀜) → 바로 반영
    _allNews = news; _populateSourceFilter(news); renderNews();
    return;
  }
  _nxPending = news;
  _nxNewBarRender();
}
// 알림은 목록 전체를 감싸는 .nx-main 맨 위에 둬야 스크롤해도 화면 위에 붙어 있다(sticky)
function _nxNewBarRender() {
  const main = document.querySelector('#nx-grid .nx-main');
  if (!main) return;
  main.querySelector('.nx-newbar')?.remove();
  const h = _nxPending ? _nxNewBarHtml() : '';
  if (h) main.insertAdjacentHTML('afterbegin', h);
}
function _nxApplyPending() {
  if (!_nxPending) return;
  _allNews = _nxPending; _nxPending = null;
  _populateSourceFilter(_allNews); renderNews();
  document.getElementById('news-panel')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

// 매크로 지표 자세한 설명 (11-25) — what: 무엇인지 · read: 읽는 법(기준 값) · stock: 주식에 미치는 영향
const MACRO_GUIDE = {
  DGS10: { what: '미국 정부가 10년 동안 돈을 빌릴 때 내는 이자율. 전 세계 장기 금리·주택담보대출 금리의 기준입니다.',
    read: '4% 안팎이 최근 몇 년의 보통 수준, 5% 가까이 오르면 부담이 커집니다. 빠르게 오를수록(한 달 +0.3%p 이상) 시장이 흔들리기 쉽습니다.',
    stock: '금리가 오르면 미래 이익의 현재 가치가 줄어 기술·성장주가 특히 약해지고, 은행주는 상대적으로 유리합니다.' },
  DGS2: { what: '미국 2년 만기 국채 금리. 앞으로 1~2년 동안 연준이 금리를 어떻게 할지에 대한 시장의 예상이 담깁니다.',
    read: '기준금리보다 낮으면 시장이 금리 인하를, 높으면 인상을 예상한다는 뜻입니다.',
    stock: '2년물이 내려가면(인하 기대) 보통 주식에 우호적입니다. 다만 경기 악화 때문에 내려가는 경우는 예외입니다.' },
  T10Y2Y: { what: '10년물 금리에서 2년물 금리를 뺀 값. 보통은 오래 빌릴수록 이자가 높아 플러스입니다.',
    read: '0 아래(역전)는 과거 대부분의 미국 경기 침체 6~24개월 전에 나타났습니다. 역전이 풀리며 다시 플러스로 오를 때 실제 침체가 오는 경우가 많았습니다.',
    stock: '역전 자체로 바로 주가가 빠지진 않지만, 역전 해소 직후 구간은 조심하는 신호로 봅니다. 그래프의 빨간 점선이 0입니다.' },
  DFF: { what: '연준(미국 중앙은행)이 정하는 정책 금리를 실제 거래로 잰 값.',
    read: '계단처럼 움직입니다. 내려가는 계단이 시작되면 금리 인하기, 올라가면 인상기입니다.',
    stock: '인하기는 보통 주식에 우호적이지만, 경기가 급히 나빠져서 내리는 경우에는 주가가 먼저 빠지기도 합니다.' },
  VIXCLS: { what: 'S&P500 옵션 가격으로 계산한 앞으로 30일의 예상 변동성. "공포 지수"라고 부릅니다.',
    read: '15 아래 = 안심, 20 위 = 불안, 30 위 = 공포, 40 위 = 극단적 공포(급락장).',
    stock: '높을 때는 손절폭을 넓히거나 비중을 줄이는 게 일반적입니다. 극단적으로 높았다가 꺾일 때가 역사적으로 저점 근처였던 경우가 많습니다.' },
  BAMLH0A0HYM2: { what: '신용이 낮은 회사(하이일드) 채권이 국채보다 얼마나 더 높은 이자를 줘야 하는지.',
    read: '3~4%p = 평온, 5%p 위 = 신용 불안, 7%p 위 = 위기 수준(2008·2020년). 짧은 기간에 크게 벌어지는 게 위험 신호입니다.',
    stock: '스프레드가 벌어지면 돈 빌리기 어려운 회사(소형·적자 기업)부터 약해집니다. 주식보다 먼저 움직이는 경우가 많아 선행 지표로 봅니다.' },
  DTWEXBGS: { what: '여러 나라 통화 대비 달러 가치(무역 비중으로 가중). 차트 탭은 비슷한 지표인 달러 인덱스(DXY)로 보여줍니다.',
    read: '오르면 달러 강세. 몇 달 동안 계속 오르면 전 세계 돈이 미국으로 몰린다는 뜻입니다.',
    stock: '달러 강세는 신흥국·한국 증시(외국인 매도)와 원자재, 해외 매출이 큰 미국 기업 이익에 부담입니다.' },
  DCOILWTICO: { what: '미국 서부텍사스산 원유 가격(배럴당 달러). FRED 값은 며칠 늦게 올라오고, 차트 탭은 실시간 선물(CL=F)입니다.',
    read: '짧은 기간 급등(한 달 +20% 이상)은 물가 걱정을, 급락은 경기 둔화 걱정을 키웁니다.',
    stock: '유가가 오르면 정유·에너지주에 유리하고 항공·화학·운송주에는 비용 부담입니다.' },
  CPIAUCSL: { what: '미국 소비자 물가가 1년 전보다 몇 % 올랐는지. 매달 중순에 지난달 값이 나옵니다.',
    read: '연준의 목표는 2%입니다. 3% 위에서 머물면 금리 인하가 어렵고, 다시 오르기 시작하면 인상 걱정이 생깁니다.',
    stock: '예상보다 높게 나온 날은 금리가 오르며 주가가 약해지는 경우가 많습니다(특히 성장주).' },
  UNRATE: { what: '일자리를 찾는 사람 중 구하지 못한 사람의 비율. 매달 첫 금요일 고용보고서로 나옵니다.',
    read: '낮은 수준 자체보다 방향이 중요합니다. 최근 저점보다 0.5%p 이상 오르면 과거엔 경기 침체가 시작된 경우가 많았습니다(삼 법칙).',
    stock: '빠르게 오르면 소비 둔화 → 기업 이익 감소 걱정. 금리 인하 기대는 커집니다.' },
  '722Y001': { what: '한국은행이 정하는 정책 금리.',
    read: '미국 기준금리와의 차이도 중요합니다. 미국보다 많이 낮으면 원화 약세·외국인 자금 이탈 압력이 생깁니다.',
    stock: '인하는 국내 증시·부동산에 우호적이지만, 환율이 오르는(원화 약세) 부작용을 같이 봐야 합니다.' },
  '817Y002': { what: '한국 정부가 3년 동안 빌리는 이자율. 시장이 예상하는 한국 금리 방향이 담깁니다.',
    read: '기준금리보다 낮으면 시장이 금리 인하를 예상한다는 뜻입니다.',
    stock: '내려가면 국내 성장주·배당주에 우호적이고, 오르면 부담입니다.' },
  '731Y001': { what: '1달러를 사는 데 드는 원화. 오르면 원화 가치가 떨어진 것(원화 약세)입니다.',
    read: '1,300원 위면 원화 약세 구간, 1,400원 위면 과거 위기 때 수준입니다. 빠르게 오를수록 위험합니다.',
    stock: '오르면 외국인이 한국 주식을 파는 경향이 있습니다. 수출 기업(반도체·자동차)은 원화 이익이 늘어 일부 상쇄됩니다.' },
};

// ── 🌐 매크로 지표 창 (11-25) — FRED·ECOS, 시장 전체 위험도 ──────────
async function openMacroModal() {
  const ov = document.getElementById('macro-modal'), body = document.getElementById('macro-modal-body');
  if (!ov) return;
  ov.hidden = false;
  body.innerHTML = '<div class="br-empty">불러오는 중…</div>';
  let d = null;
  try { d = await api('/api/macro'); } catch {}
  if (!d || !(d.items || []).length) { body.innerHTML = '<div class="br-empty">매크로 지표를 불러오지 못했어요</div>'; return; }
  const fmt = (v, u) => v == null ? '—' : (u === '$' ? '$' : '') + (Math.abs(v) >= 100 ? v.toLocaleString(undefined, { maximumFractionDigits: 1 }) : (+v).toFixed(2)) + (u && u !== '$' ? u : '');
  const chg = (v, it) => {
    if (v == null) return '—';
    const bad = it.risk === 'up' ? v > 0 : it.risk === 'down' ? v < 0 : null;
    return `<span class="${bad == null ? '' : bad ? 'down' : 'up'}">${v > 0 ? '+' : ''}${Math.abs(v) >= 100 ? v.toFixed(1) : (+v).toFixed(2)}</span>`;
  };
  const spark = it => {
    const v = it.spark || []; if (v.length < 2) return '';
    const lo = Math.min(...v), hi = Math.max(...v), W = 120, H = 28;
    const pts = v.map((x, i) => `${(i / (v.length - 1) * W).toFixed(1)},${(H - 2 - (hi > lo ? (x - lo) / (hi - lo) : .5) * (H - 4)).toFixed(1)}`).join(' ');
    return `<svg viewBox="0 0 ${W} ${H}" class="mc-spark"><polyline points="${pts}"/></svg>`;
  };
  const pos = it => it.hi > it.lo ? Math.round((it.last - it.lo) / (it.hi - it.lo) * 100) : 50;
  const rows = g => d.items.filter(x => x.group === g).map(it => `<tr class="mc-row" data-id="${_escHtml(it.id)}" data-chart="${_escHtml(it.chart || '')}" data-unit="${_escHtml(it.unit || '')}" title="눌러서 자세한 설명과 3년 그래프 펼치기">
      <td><b>${_escHtml(it.name)}</b> <i class="mc-go" aria-hidden="true"></i>${it.chart ? ` <button type="button" class="mc-chart-btn" data-chart="${_escHtml(it.chart)}" title="차트 탭에서 시세 차트 보기 (${_escHtml(it.chart)})">📈 차트</button>` : ''}<div class="mc-desc">${_escHtml(it.desc)}</div></td>
      <td class="num"><b>${fmt(it.last, it.unit)}</b><div class="mc-desc">${_escHtml(String(it.date).slice(2))}${it.stale ? ' · 새로 못 받음' : ''}</div>${it.live ? `<div class="mc-live" title="홈 지수 실시간 시세 (장이 끝났으면 마지막 값)">지금 ${fmt(it.live.value, it.unit)}</div>` : ''}</td>
      <td class="num">${chg(it.w1, it)}</td><td class="num">${chg(it.m1, it)}</td>
      <td>${spark(it)}<div class="mc-range"><i style="left:${pos(it)}%"></i></div><div class="mc-desc">1년 ${fmt(it.lo, it.unit)} ~ ${fmt(it.hi, it.unit)}</div></td></tr>`).join('');
  const head = '<thead><tr><th>지표</th><th class="num">최근</th><th class="num">1주 변화</th><th class="num">1개월 변화</th><th>1년 흐름·범위</th></tr></thead>';
  body.innerHTML = `${(d.flags || []).length ? `<div class="mc-flags">⚠️ 위험 신호: ${d.flags.map(_escHtml).join(' · ')}</div>` : '<div class="mc-flags ok">눈에 띄는 위험 신호 없음 (금리 역전·VIX 25↑·하이일드 5%p↑ 기준)</div>'}
    <div class="mc-h">🇺🇸 미국</div><table class="mc-tbl">${head}<tbody>${rows('미국')}</tbody></table>
    <div class="mc-h">🇰🇷 한국</div><table class="mc-tbl">${head}<tbody>${rows('한국')}</tbody></table>
    <p class="vt-note">지표 줄을 누르면 자세한 설명과 3년 그래프가 펼쳐져요 · 📈 차트 = 이 창 위에 시세 차트(닫으면 다시 여기로)(10년물 ^TNX·VIX·달러 지수 DXY·WTI 선물·원/달러). 변화 색: 위험이 커지는 방향 = 빨강, 줄어드는 방향 = 초록 (방향이 정해지지 않은 지표는 무색). 물가는 전년 같은 달 대비 %. 「최근」은 발표 기준일 값(FRED·ECOS는 하루~일주일 늦게 나옴), 「지금」은 실시간 시세. 서버가 1시간마다 새로 받아 둠.</p>`;
  body.querySelectorAll('.mc-row').forEach(tr => tr.addEventListener('click', () => _macroRowClick(tr)));
  body.querySelectorAll('.mc-chart-btn').forEach(btn => btn.addEventListener('click', e => {
    e.stopPropagation();
    openMacroChart(btn.dataset.chart, btn.closest('.mc-row')?.querySelector('b')?.textContent);
  }));
}

// 📈 매크로 시세 차트 창 (11-25) — 차트 탭으로 넘어가지 않고 매크로 창 위에 캔들 차트를 띄운다. 닫으면 매크로 창 그대로
let _mchart = null, _mchartBars = [];
async function openMacroChart(tk, name) {
  const mc = document.getElementById('mchart-modal');
  if (!mc || !tk) return;
  mc.dataset.tk = tk;
  mc.hidden = false;
  document.getElementById('mchart-title').textContent = `📈 ${name || tk} · ${tk}`;
  document.getElementById('mchart-chg').textContent = '';
  document.querySelectorAll('#mchart-periods button').forEach(x => x.classList.toggle('active', x.dataset.n === '0'));
  const box = document.getElementById('mchart-box');
  _mchart?.remove(); _mchart = null;
  box.innerHTML = '<div class="br-empty">불러오는 중…</div>';
  let bars = [];
  try { bars = await api(`/api/chart/${encodeURIComponent(tk)}`); } catch {}
  if (mc.hidden || mc.dataset.tk !== tk) return;
  _mchartBars = (bars || []).filter(b => !b._dummy && b.close != null);
  if (!_mchartBars.length) { box.innerHTML = '<div class="br-empty">시세를 불러오지 못했어요</div>'; return; }
  box.innerHTML = '';
  const css = getComputedStyle(document.documentElement);
  const up = css.getPropertyValue('--up').trim() || C_UP, dn = css.getPropertyValue('--down').trim() || C_DN;
  _mchart = LightweightCharts.createChart(box, {
    autoSize: true,
    layout: { background: { color: 'transparent' }, textColor: css.getPropertyValue('--muted').trim() || '#888' },
    grid: { vertLines: { visible: false }, horzLines: { color: css.getPropertyValue('--border').trim() || '#333' } },
    rightPriceScale: { borderVisible: false }, timeScale: { borderVisible: false },
    crosshair: { mode: 0 },
  });
  const s = _mchart.addCandlestickSeries({ upColor: up, downColor: dn, borderUpColor: up, borderDownColor: dn, wickUpColor: up, wickDownColor: dn });
  s.setData(_mchartBars.map(b => ({ time: String(b.time).slice(0, 10), open: b.open, high: b.high, low: b.low, close: b.close })));
  _mchartRange(0);
}
function _mchartRange(n) {
  if (!_mchart || !_mchartBars.length) return;
  const len = _mchartBars.length, from = n && n < len ? len - n : 0;
  const ts = _mchart.timeScale();
  if (from) ts.setVisibleLogicalRange({ from, to: len - 1 }); else ts.fitContent();
  const a = _mchartBars[from].close, z = _mchartBars[len - 1].close, pct = (z / a - 1) * 100;
  const el = document.getElementById('mchart-chg');
  el.className = `mchart-chg ${pct > 0 ? 'up' : pct < 0 ? 'down' : ''}`;
  el.textContent = `${String(_mchartBars[from].time).slice(0, 10)} 이후 ${pct > 0 ? '+' : ''}${pct.toFixed(1)}% · 마지막 ${z.toLocaleString(undefined, { maximumFractionDigits: 2 })}`;
}
function closeMacroChart() {
  const mc = document.getElementById('mchart-modal');
  if (mc) mc.hidden = true;
  _mchart?.remove(); _mchart = null;
}

// 지표 행 클릭 (11-25): 바로 아래에 자세한 설명 + 3년 선 그래프를 펼친다(다시 누르면 접힘). 차트 탭 이동은 📈 차트 버튼
async function _macroRowClick(tr) {
  const next = tr.nextElementSibling;
  if (next && next.classList.contains('mc-detail')) { next._chart?.remove(); next.remove(); tr.classList.remove('open'); return; }
  tr.classList.add('open');
  const row = document.createElement('tr');
  row.className = 'mc-detail';
  const g = MACRO_GUIDE[tr.dataset.id] || {};
  row.innerHTML = `<td colspan="5">${g.what ? `<div class="mc-guide">
      <div><b>무엇인가요</b>${_escHtml(g.what)}</div><div><b>읽는 법</b>${_escHtml(g.read)}</div><div><b>주식에는</b>${_escHtml(g.stock)}</div></div>` : ''}
    <div class="mc-chart"><div class="br-empty">불러오는 중…</div></div>
    ${tr.dataset.chart ? `<button type="button" class="mc-chart-btn mc-chart-btn-lg" data-chart="${_escHtml(tr.dataset.chart)}">📈 시세 차트 보기 (${_escHtml(tr.dataset.chart)})</button>` : ''}</td>`;
  row.querySelector('.mc-chart-btn')?.addEventListener('click', e => { e.stopPropagation(); openMacroChart(e.currentTarget.dataset.chart, tr.querySelector('b')?.textContent); });
  tr.after(row);
  let h = [];
  try { h = await api(`/api/macro-series/${encodeURIComponent(tr.dataset.id)}`); } catch {}
  const box = row.querySelector('.mc-chart');
  if (!h.length || !row.isConnected) { if (box) box.innerHTML = '<div class="br-empty">그래프 자료가 없어요</div>'; return; }
  box.innerHTML = '';
  const css = getComputedStyle(document.documentElement);
  const c = LightweightCharts.createChart(box, {
    height: 220, autoSize: true,
    layout: { background: { color: 'transparent' }, textColor: css.getPropertyValue('--muted').trim() || '#888' },
    grid: { vertLines: { visible: false }, horzLines: { color: css.getPropertyValue('--border').trim() || '#333' } },
    rightPriceScale: { borderVisible: false }, timeScale: { borderVisible: false },
    handleScroll: false, handleScale: false,
  });
  const s = c.addLineSeries({ color: css.getPropertyValue('--accent').trim() || '#3b82f6', lineWidth: 2, priceLineVisible: false });
  s.setData(h.map(([t, v]) => ({ time: t.length === 7 ? t + '-01' : t, value: v })));
  if (['T10Y2Y'].includes(tr.dataset.id)) s.createPriceLine({ price: 0, color: '#ef4444', lineStyle: 2, lineWidth: 1, axisLabelVisible: false, title: '역전 기준 0' });
  c.timeScale().fitContent();
  row._chart = c;
}
document.addEventListener('DOMContentLoaded', () => {
  document.getElementById('macro-btn')?.addEventListener('click', openMacroModal);
  const ov = document.getElementById('macro-modal');
  document.getElementById('macro-modal-close')?.addEventListener('click', () => { ov.hidden = true; });
  ov?.addEventListener('click', e => { if (e.target === ov) ov.hidden = true; });
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    const mc = document.getElementById('mchart-modal');
    if (mc && !mc.hidden) { closeMacroChart(); return; }   // 시세 차트 창이 위에 있으면 그것만 닫는다
    if (ov && !ov.hidden) ov.hidden = true;
  });
  const mc = document.getElementById('mchart-modal');
  ['mchart-close', 'mchart-back'].forEach(id => document.getElementById(id)?.addEventListener('click', closeMacroChart));
  mc?.addEventListener('click', e => { if (e.target === mc) closeMacroChart(); });
  document.getElementById('mchart-full')?.addEventListener('click', () => {
    const tk = mc.dataset.tk; closeMacroChart(); ov.hidden = true; navigateToChart(tk);
  });
  document.querySelectorAll('#mchart-periods button').forEach(b => b.addEventListener('click', () => {
    document.querySelectorAll('#mchart-periods button').forEach(x => x.classList.toggle('active', x === b));
    _mchartRange(+b.dataset.n);
  }));
});

// ── 📑 DART 국내 공시 (11-25) — 호재·악재·실적 분류 (일반적 경향, 실제 반응은 events 기록으로 검증) ──────────
const _DART_TONE = { pos: ['호재', 'up'], neg: ['악재', 'down'], neu: ['중립', ''], earn: ['실적', 'new'] };
function krAmt(v) {
  if (v == null) return '—';
  const a = Math.abs(v), s = v < 0 ? '-' : '';
  return a >= 1e12 ? `${s}${(a / 1e12).toFixed(2)}조` : a >= 1e8 ? `${s}${Math.round(a / 1e8).toLocaleString()}억` : `${s}${Math.round(a / 1e4).toLocaleString()}만`;
}
function krYoy(x) {
  if (!x) return '';
  if (x.turn && /전환/.test(x.turn)) return `<span class="${/흑자/.test(x.turn) ? 'up' : 'down'}">${_escHtml(x.turn)}</span>`;
  return x.yoy == null ? '' : `<span class="${x.yoy > 0 ? 'up' : x.yoy < 0 ? 'down' : ''}">${x.yoy > 0 ? '+' : ''}${x.yoy}%</span>`;
}
function krHasNum(d) { return !!d && ['sales', 'op', 'net'].some(k => d[k] && d[k].cur != null); }
// 잠정실적 한 줄 요약: 매출 1,345억(+8%) · 영업이익 195억(+19.5%)
function krPrelimText(d) {
  if (!d) return '';
  const part = (lbl, x) => x && x.cur != null ? `${lbl} ${krAmt(x.cur)}${krYoy(x) ? `(${krYoy(x)})` : ''}` : '';
  return [part('매출', d.sales), part('영업이익', d.op), part('순이익', d.net)].filter(Boolean).join(' · ');
}
function dartRowHtml(r, withName) {
  const t = _DART_TONE[r.tone] || ['', ''];
  const body = r.kind === 'prelim' && krHasNum(r.data) ? `<div class="dart-num">${r.data.period ? _escHtml(r.data.period) + ' · ' : ''}${krPrelimText(r.data)}</div>` : '';
  return `<div class="dart-row" onclick="window.open('${_escHtml(r.url)}','_blank')" title="DART 원문 보기">
    <span class="br-op ${t[1]}">${t[0]}</span>
    ${withName ? `<span class="br-stock" onclick="event.stopPropagation();navigateToChart('${_escHtml(r.tk)}')">${_escHtml(r.name || r.corp)}</span>` : ''}
    <span class="dart-title">${_escHtml(r.title)}</span><span class="dart-day">${r.day.slice(5).replace('-', '/')}</span>${body}</div>`;
}
const _dart = { tone: '', days: 7, bound: false };
async function loadDartFeed() {
  const box = document.getElementById('dart-box');
  if (!box) return;
  if (!_dart.bound) {
    _dart.bound = true;
    box.innerHTML = `<div class="dart-head"><b>📑 DART 주요 공시</b>
        <div class="nx-seg" id="dart-tone"><button class="on" data-t="">전체</button><button data-t="earn">실적</button><button data-t="pos">호재</button><button data-t="neg">악재</button><button data-t="neu">중립</button></div>
        <div class="nx-seg" id="dart-days"><button data-d="1">오늘</button><button class="on" data-d="7">7일</button><button data-d="30">30일</button></div>
        <small>호재·악재는 일반적 경향이에요 (자사주·수주 = 호재, 유상증자·CB = 악재 등)</small></div><div id="dart-list"></div>`;
    box.querySelectorAll('#dart-tone button').forEach(b => b.onclick = () => { box.querySelectorAll('#dart-tone button').forEach(x => x.classList.toggle('on', x === b)); _dart.tone = b.dataset.t; loadDartFeed(); });
    box.querySelectorAll('#dart-days button').forEach(b => b.onclick = () => { box.querySelectorAll('#dart-days button').forEach(x => x.classList.toggle('on', x === b)); _dart.days = +b.dataset.d; loadDartFeed(); });
  }
  const el = document.getElementById('dart-list');
  el.innerHTML = '<div class="br-empty">불러오는 중…</div>';
  let rows = [];
  try { rows = await api(`/api/dart-feed?days=${_dart.days}&tone=${_dart.tone}`); } catch {}
  el.innerHTML = rows.length ? rows.slice(0, 200).map(r => dartRowHtml(r, true)).join('')
    : '<div class="br-empty">이 기간에 분류된 공시가 없어요 (11/25부터 수집, 처음엔 최근 7일)</div>';
}

// ── 🏦 증권사 리포트 (11-24) — 텔레그램 9곳 + 네이버 리서치(종목·산업·시황·경제) + 한경 컨센서스를 서버가 쌓은 것 ──────────
const _br = { days: 7, src: '', cat: '', q: '', bound: false, timer: null, date: null };
const _BR_OP = { buy: ['매수', 'up'], hold: ['중립', ''], sell: ['매도', 'down'] };
const _BR_SRC = { tg: '텔레그램', naver: '네이버', hk: '한경' };
const _BR_CHG = { up: ['▲ 상향', 'up'], down: ['▼ 하향', 'down'], new: ['신규', 'new'], keep: ['유지', ''] };
function brTargetText(p) {
  if (!p.target) return '';
  return p.cur === 'USD' ? `$${p.target.toLocaleString('en-US')}` : `${Math.round(p.target).toLocaleString()}원`;
}
// 글 한 줄 (뉴스 탭·차트 오른쪽 칸 공용). compact = 오른쪽 칸(본문 미리보기 없음)
function brItemHtml(p, compact) {
  const when = new Date(p.timestamp * 1000).toLocaleString('ko-KR', { month: 'numeric', day: 'numeric', ...(p.src === 'tg' ? { hour: '2-digit', minute: '2-digit' } : {}) });
  const op = p.single && p.opinion ? `<span class="br-op ${_BR_OP[p.opinion][1]}">${_BR_OP[p.opinion][0]}</span>` : '';
  const chg = p.chg && _BR_CHG[p.chg] && p.chg !== 'keep' ? `<span class="br-chg ${_BR_CHG[p.chg][1]}">${_BR_CHG[p.chg][0]}</span>` : '';
  const tg = p.single && p.target ? `<span class="br-tg">목표 ${brTargetText(p)}</span>` : '';
  const stocks = compact ? '' : (p.stocks || []).slice(0, 6).map(s =>
    `<span class="br-stock" onclick="event.stopPropagation();navigateToChart('${_escHtml(s.ticker)}')">${_escHtml(s.name)}</span>`).join('');
  const body = compact || !p.text ? '' : `<div class="br-body">${_escHtml((p.text || '').replace(/^\s*\[[^\]]*\]\s*/, '').slice(0, 220))}</div>`;
  const pdf = p.pdf && /\.pdf|downpdf/i.test(p.pdf) ? ` · <a href="${_escHtml(p.pdf)}" target="_blank" onclick="event.stopPropagation()">PDF</a>` : '';
  return `<div class="br-item" onclick="window.open('${_escHtml(p.url || p.pdf)}','_blank')" title="원문 보기">
    <div class="br-head">${chg}${op}${tg}<span class="br-title">${_escHtml(p.title || '')}</span></div>
    ${body}
    <div class="br-meta"><span class="br-src">${_BR_SRC[p.src] || ''}</span><b>${_escHtml(p.broker)}</b>${p.analyst ? ` · ${_escHtml(p.analyst.slice(0, 30))}` : ''} · ${when}${pdf}${stocks ? ' ' + stocks : ''}</div>
  </div>`;
}
// 📋 오늘의 리포트 정리 (규칙 기반) — 날짜를 바꾸면 그날 정리
async function loadReportDigest(day) {
  const el = document.getElementById('rd-card');
  if (!el) return;
  day = day || _br.date || _kstToday();
  _br.date = day;
  el.innerHTML = '<div class="br-empty">정리 중…</div>';
  let d = null;
  try { d = await api(`/api/report-digest?date=${day}`); } catch {}
  if (!d) { el.innerHTML = ''; return; }
  const name = r => `<span class="br-stock" onclick="navigateToChart('${_escHtml(r.ticker)}')">${_escHtml(r.name || r.ticker)}</span>`;
  const tgt = r => r.target ? (r.cur === 'USD' ? `$${r.target}` : `${Math.round(r.target).toLocaleString()}원`) : '—';
  const prevT = r => r.prev_target ? `<small>${r.cur === 'USD' ? '$' + r.prev_target : Math.round(r.prev_target).toLocaleString()} →</small> ` : '';
  const up = r => r.upside == null ? '' : `<b class="${r.upside > 0 ? 'up' : 'down'}">${r.upside > 0 ? '+' : ''}${r.upside}%</b>`;
  const table = (list, label, cls) => list.length ? `<div class="rd-sec"><div class="rd-h ${cls}">${label} <small>${list.length}</small></div>
      <table class="rd-tbl"><tbody>${list.slice(0, 12).map(r => `<tr onclick="window.open('${_escHtml(r.url)}','_blank')">
        <td>${name(r)}</td><td>${_escHtml(r.broker)}</td><td>${r.opinion ? _BR_OP[r.opinion][0] : ''}</td><td class="num">${prevT(r)}${tgt(r)}</td><td class="num">${up(r)}</td></tr>`).join('')}</tbody></table></div>` : '';
  const opch = d.opinion_changes.length ? `<div class="rd-sec"><div class="rd-h">의견 변경 <small>${d.opinion_changes.length}</small></div>${d.opinion_changes.map(r => `<div class="rd-line">${name(r)} ${_escHtml(r.broker)}: ${_BR_OP[r.prev_opinion]?.[0] || r.prev_opinion} → <b>${_BR_OP[r.opinion]?.[0] || r.opinion}</b></div>`).join('')}</div>` : '';
  const ind = d.industry.length ? `<div class="rd-sec"><div class="rd-h">업종 의견·산업 리포트 <small>${d.industry.length}</small></div>${d.industry.slice(0, 8).map(i => `<div class="rd-line" onclick="window.open('${_escHtml(i.url)}','_blank')">${i.view ? `<span class="br-op ${/over|확대|posit/i.test(i.view) ? 'up' : /under|축소|negat/i.test(i.view) ? 'down' : ''}">${_escHtml(i.view)}</span> ` : ''}${_escHtml(i.title.slice(0, 60))} <small>${_escHtml(i.broker)}</small></div>`).join('')}</div>` : '';
  const top = d.top.length ? `<div class="rd-sec"><div class="rd-h">많이 다뤄진 종목</div><div class="rd-chips">${d.top.map(t => `<span class="br-stock" onclick="navigateToChart('${_escHtml(t.ticker)}')">${_escHtml(t.name)} <small>${t.brokers}곳</small></span>`).join('')}</div></div>` : '';
  el.innerHTML = `<div class="rd-head"><b>📋 리포트 정리</b>
      <input type="date" id="rd-date" value="${day}" max="${_kstToday()}">
      <span>리포트 ${d.total}건 · 종목 리포트 ${d.stock_reports}건 · 상향 ${d.up.length} · 하향 ${d.down.length} · 신규 ${d.new.length}</span></div>
    <div class="rd-grid">${table(d.up, '▲ 목표가 상향', 'up')}${table(d.down, '▼ 목표가 하향', 'down')}${table(d.new, '신규 커버리지', 'new')}${opch}${top}${ind}</div>
    ${!d.up.length && !d.down.length && !d.new.length ? '<div class="br-empty" style="padding:8px">이날 목표가 변화로 잡힌 리포트가 없어요 (기록이 쌓일수록 이전 목표가와 비교가 정확해져요)</div>' : ''}
    <div class="rd-note">규칙으로 뽑은 정리입니다 — 목표가 변화는 리포트 문구(상향·하향·신규)와 같은 증권사의 이전 목표가 비교. "현재가 대비"는 목표가 ÷ 지금 가격.</div>`;
  document.getElementById('rd-date').onchange = e => loadReportDigest(e.target.value);
  _svDate(document.getElementById('rd-date'));
}
async function loadBrokerResearch() {
  const el = document.getElementById('br-list');
  if (!el) return;
  if (!_br.bound) {
    _br.bound = true;
    document.querySelectorAll('#br-days button').forEach(b => b.onclick = () => {
      document.querySelectorAll('#br-days button').forEach(x => x.classList.toggle('on', x === b));
      _br.days = +b.dataset.days; loadBrokerResearch();
    });
    document.querySelectorAll('#br-cat button').forEach(b => b.onclick = () => {
      document.querySelectorAll('#br-cat button').forEach(x => x.classList.toggle('on', x === b));
      _br.cat = b.dataset.cat; loadBrokerResearch();
    });
    document.getElementById('br-ch').onchange = e => { _br.src = e.target.value; loadBrokerResearch(); };
    document.getElementById('br-q').oninput = e => { clearTimeout(_br.timer); _br.timer = setTimeout(() => { _br.q = e.target.value.trim(); loadBrokerResearch(); }, 300); };
    loadReportDigest();
  }
  el.innerHTML = '<div class="br-empty">불러오는 중…</div>';
  let list = [];
  try { list = await api(`/api/reports-feed?days=${_br.days}&src=${_br.src}&cat=${_br.cat}&q=${encodeURIComponent(_br.q)}`); } catch {}
  el.innerHTML = list.length
    ? `<div class="br-count">${list.length.toLocaleString()}건 · 텔레그램 9곳 + 네이버 리서치 + 한경 컨센서스 (개인 참고용, 원문은 각 사이트)</div>` + list.slice(0, 400).map(p => brItemHtml(p)).join('')
    : '<div class="br-empty">이 조건에 맞는 리포트가 없어요 (11/24부터 수집)</div>';
}

// 오른쪽 칸: 오늘 뉴스 분위기(해외 기사 — 국내는 긍정·부정 분석 없음) · 분야별 기사 · 많이 보도한 출처
function _renderNewsSide(list, base) {
  const side = document.getElementById('nx-side');
  if (!side || !_nxView.side) return;
  const us = list.filter(n => n.market !== 'KR');
  const c = s => us.filter(n => n.sentiment === s).length, tot = us.length || 1;
  const cnt = {};
  base.forEach(n => { const k = n.category || 'econ'; cnt[k] = (cnt[k] || 0) + 1; });
  const cats = Object.keys(NX_CATS).filter(k => k !== 'all' && cnt[k]);
  const mc = Math.max(1, ...cats.map(k => cnt[k]));
  const bySrc = {};
  list.forEach(n => { bySrc[n.source] = (bySrc[n.source] || 0) + 1; });
  const top = Object.entries(bySrc).sort((a, b) => b[1] - a[1]).slice(0, 8), mx = top[0]?.[1] || 1;
  const kv = (label, v, m, click) => `<div class="nx-kv${click ? ' click' : ''}"${click ? ` onclick="${click}"` : ''}><span>${label}</span><span class="bar"><i style="width:${v / m * 100}%"></i></span><span>${v}</span></div>`;
  side.innerHTML =
    `<div class="nx-box"><div class="nx-h">뉴스 분위기</div>` +
    (us.length ? `<div class="nx-mood"><i style="width:${c('positive') / tot * 100}%;background:var(--up)"></i><i style="width:${c('neutral') / tot * 100}%;background:var(--muted)"></i><i style="width:${c('negative') / tot * 100}%;background:var(--down)"></i></div>` +
      `<div class="nx-kv"><span style="color:var(--up)">긍정 ${c('positive')}</span><span>중립 ${c('neutral')}</span><span style="color:var(--down)">부정 ${c('negative')}</span></div>` +
      `<div class="nx-note">해외 기사 ${us.length}건의 영어 제목 기준 (국내 기사는 분석 안 함)</div>`
      : `<div class="nx-note">해외 기사가 없어 분위기를 계산하지 않았어요</div>`) + `</div>` +
    `<div class="nx-box"><div class="nx-h">분야별 기사</div>${cats.map(k => kv(NX_CATS[k], cnt[k], mc, `_setNewsCat('${k}')`)).join('')}</div>` +
    `<div class="nx-box"><div class="nx-h">많이 보도한 출처</div>${top.map(([k, v]) => kv(_escHtml(k), v, mx)).join('')}</div>`;
}

let _currentView = 'home';

// ── 페이지 머리 (12-08 시안 D) — 묶음 › 이름, 제목, 그 화면의 작은 탭 줄을 머리 안으로 옮김(떠날 때 제자리로) ──
const _PH = {
  home: ['시장 보기', '🏠', '홈'], heatmap: ['시장 보기', '🗺', '히트맵'], chart: ['시장 보기', '📈', '차트'],
  screener: ['종목 찾기', '🔎', '종목검색'], cond: ['종목 찾기', '🎯', '조건검색'],
  news: ['정보', '📰', '뉴스'], brief: ['정보', '📊', '브리핑'], earnings: ['정보', '🗓', '실적발표'],
  watchlist: ['내 투자', '⭐', '관심종목'], portfolio: ['내 투자', '💼', '포트폴리오'], paper: ['내 투자', '🧪', '모의투자'],
};
let _phMoved = null;   // [작은 탭 줄, 원래 자리 표시]
function _pageHead(name) {
  const h = document.getElementById('page-head');
  if (!h) return;
  const [g, ico, t] = _PH[name] || ['', '', name];
  h.querySelector('.ph-crumb').textContent = g ? `${g} › ${t}` : '';
  h.querySelector('.ph-title').textContent = `${ico} ${t}`;
  if (_phMoved) { const [bar, mark] = _phMoved; mark.replaceWith(bar); _phMoved = null; }
  const bar = document.querySelector(`#view-${name} .news-subtab-bar`);
  if (bar) {
    const mark = document.createComment('ph-tabs');
    bar.replaceWith(mark);
    h.querySelector('.ph-tabs').appendChild(bar);
    _phMoved = [bar, mark];
  }
  h.classList.toggle('has-tabs', !!bar);
}

// ── 탭 메뉴 '더보기' (휴대폰 아래 탭 막대 — 히트맵·브리핑·실적발표·포트폴리오, 11-23) ──
function _navMoreSync(name) {
  const isMore = !!document.querySelector(`.nav-btn.nav-more[data-view="${name}"]`);
  document.getElementById('nav-more-btn')?.classList.toggle('active', isMore);
  document.querySelectorAll('#nav-more-sheet button').forEach(b => b.classList.toggle('active', b.dataset.view === name));
  _toggleNavMore(false);
}
function _toggleNavMore(open) {
  const sheet = document.getElementById('nav-more-sheet'), btn = document.getElementById('nav-more-btn');
  if (!sheet || !btn) return;
  if (!sheet.childElementCount) {   // 처음 열 때 원래 탭 버튼(아이콘·이름·배지)을 본떠 만든다 — 누르면 원래 버튼을 누른 것과 같음
    document.querySelectorAll('.nav-btn.nav-more:not([hidden])').forEach(o => {   // 숨긴 탭(포트폴리오, 12-08) 빼고
      const b = document.createElement('button');
      b.dataset.view = o.dataset.view;
      b.className = o.classList.contains('active') ? 'active' : '';
      b.innerHTML = o.querySelector('.nav-ico').outerHTML + `<span>${o.querySelector('.nav-label').textContent}</span>`;
      b.addEventListener('click', () => o.click());
      sheet.appendChild(b);
    });
  }
  const show = open === undefined ? sheet.hidden : open;
  sheet.hidden = !show;
  btn.setAttribute('aria-expanded', String(show));
}
document.addEventListener('click', e => {   // 바깥을 누르면 닫기
  const sheet = document.getElementById('nav-more-sheet');
  if (sheet && !sheet.hidden && !e.target.closest('#nav-more-sheet, #nav-more-btn')) _toggleNavMore(false);
});
document.addEventListener('keydown', e => { if (e.key === 'Escape') _toggleNavMore(false); });

// ── 화면 종목 실시간 시세 (10초, 서버 rt_quotes) ─────────────────────────────
function _rtTickers() {
  const set = new Set();
  if (typeof WL !== 'undefined') WL.load().forEach(t => set.add(t));
  if (typeof PT !== 'undefined') PT.tickers().forEach(t => set.add(t));
  if (_currentView === 'brief' && typeof briefRtTickers === 'function') briefRtTickers().forEach(t => set.add(t));
  if (typeof _currentTicker !== 'undefined' && _currentTicker && !/^\^|=/.test(_currentTicker)) set.add(_currentTicker);
  return [...set].slice(0, 300);
}

function _rtSubscribe(socket) {
  try { (socket || window._rtSocket)?.emit('rt_subscribe', { tickers: _rtTickers() }); } catch {}
}

// 메모·목표가 입력 중이거나 드롭다운을 열어둔 상태 — 이때 표를 다시 그리면 입력이 날아간다
function _isTypingInTable() {
  const ae = document.activeElement;
  return !!(ae && /^(INPUT|SELECT|TEXTAREA)$/.test(ae.tagName) && ae.id !== 'global-search');
}

async function _rtApply(quotes) {
  if (!quotes || !Object.keys(quotes).length) return;
  const patch = s => { const q = s && quotes[s.ticker]; if (q) Object.assign(s, q); };
  (window._scStocks || []).forEach(patch);
  (window._krStocks || []).forEach(patch);
  if (typeof _wlCache !== 'undefined' && _wlCache) _wlCache.stocks.forEach(patch);
  if (typeof _ptCache !== 'undefined' && _ptCache) Object.values(_ptCache.priceMap).forEach(patch);

  if (_isTypingInTable()) return;   // 입력 중엔 값만 바꿔두고 다음 갱신 때 그린다

  // 표 가로 스크롤 위치 유지
  const keep = async (sel, fn) => {
    const wrap = document.querySelector(sel);
    const x = wrap ? wrap.scrollLeft : 0;
    await fn();
    const w2 = document.querySelector(sel);
    if (w2) w2.scrollLeft = x;
  };
  if (_currentView === 'watchlist' && typeof renderWatchlist === 'function')
    await keep('#wl-content .table-wrap', () => renderWatchlist({ cached: true }));
  if (_currentView === 'portfolio' && typeof renderPortfolio === 'function')
    await keep('#pt-content .table-wrap', () => renderPortfolio({ cached: true }));
  if (_currentView === 'home') { renderHomeWatchlistSummary(); renderHomePortfolioSummary(); }
  if (_currentView === 'brief' && typeof briefOnRealtimeQuotes === 'function') briefOnRealtimeQuotes(quotes);
}

// ── 타임스탬프 ────────────────────────────────────────────────────────────────
function updateTimestamp() {
  const el = document.getElementById('last-updated');
  if (el) el.textContent = '실시간 · ' + new Date().toLocaleTimeString('ko-KR');
}

// ── WebSocket 연결 + 이벤트 핸들러 ──────────────────────────────────────────
// 10번: 연결 끊김 시 Home/Screener(US)/Portfolio/Watchlist 갱신이 멈추지 않도록 폴백 폴링
let _fallbackPollTimer = null;

async function _refreshCurrentView() {
  try {
    const stocks = await api('/api/stocks');
    if (_currentView === 'home') {
      const indices = await api('/api/indices');
      _homeStocks = stocks;   // 기간 버튼 클릭 시에도 최신 시세 기준으로 계산되도록
      buildTickerTape(indices, stocks);
      renderMovers(stocks);
      loadSectorPerf(_sectorPeriod, true);   // 선택 중인 기간(1D/1W/1M) 유지
      renderVolumeLeaders(stocks);
      renderMarketStatBar(stocks);
    }
    // 스크리너가 US 시장으로 열려있으면 데이터 갱신 (KR 보는 중이면 건드리지 않음)
    if (_currentView === 'screener' && typeof _scMarket !== 'undefined' && _scMarket !== 'kr'
        && typeof loadScreenerData === 'function') {
      loadScreenerData(false);
    }
    // 포트폴리오가 열려있으면 갱신
    if (_currentView === 'portfolio' && typeof renderPortfolio === 'function' && !_isTypingInTable()) {
      renderPortfolio();
    }
    // 워치리스트가 열려있으면 갱신
    if (_currentView === 'watchlist' && typeof renderWatchlist === 'function' && !_isTypingInTable()) {
      renderWatchlist();
    }
    // 브리핑이 열려있으면 실시간 숫자 갱신
    if (_currentView === 'brief' && typeof briefRefreshLive === 'function') {
      briefRefreshLive(stocks);
    }
    // 가격 알림 확인 — 차트 탭을 안 보고 있어도(다른 탭이거나 다른 티커여도) 동작
    if (typeof _checkAllAlerts === 'function') _checkAllAlerts(stocks);
    updateTimestamp();
  } catch {}
}

function initSocketIO() {
  const socket = io({ transports: ['websocket', 'polling'] });

  socket.on('connect', () => {
    const el = document.getElementById('last-updated');
    if (el) el.classList.remove('disconnected');
    updateTimestamp();
    if (_fallbackPollTimer) { clearInterval(_fallbackPollTimer); _fallbackPollTimer = null; }
    if (typeof briefOnSocketStatus === 'function') briefOnSocketStatus(true);
  });

  socket.on('disconnect', () => {
    const el = document.getElementById('last-updated');
    if (el) { el.textContent = '⚠ 연결 끊김'; el.classList.add('disconnected'); }
    if (!_fallbackPollTimer) _fallbackPollTimer = setInterval(_refreshCurrentView, 30000);
    if (typeof briefOnSocketStatus === 'function') briefOnSocketStatus(false);
  });

  // 종목 가격 갱신 Push
  socket.on('stocks_update', _refreshCurrentView);

  // 화면 종목 실시간 시세 (10초) — 지금 보는 종목을 서버에 알려주고, 받은 값만 바꿔 다시 그린다
  socket.on('connect', () => _rtSubscribe(socket));
  setInterval(() => _rtSubscribe(socket), 30000);   // 관심종목·포트폴리오·차트 종목 변경 반영
  window._rtSocket = socket;
  socket.on('rt_quotes', msg => _rtApply((msg || {}).quotes || {}));
  socket.on('rt_indices', msg => {
    const indices = (msg || {}).indices;
    if (indices && indices.length) {
      _setUsdKrwFromIndices(indices); renderIndices(indices);
      if (_currentView === 'brief' && typeof briefOnIndices === 'function') briefOnIndices(indices);
    }
  });

  // 국내주식 가격 갱신 Push
  socket.on('kr_stocks_update', async () => {
    try {
      const krStocks = await api('/api/kr-stocks');
      if (_currentView === 'screener' && typeof _scMarket !== 'undefined' && _scMarket === 'kr'
          && typeof loadKrScreener === 'function') {
        loadKrScreener(false);
      }
      if (_currentView === 'watchlist' && typeof renderWatchlist === 'function' && !_isTypingInTable()) {
        renderWatchlist();
      }
      if (Array.isArray(krStocks) && krStocks.length) window._krStocks = krStocks;   // 글로벌 검색·홈 상위 종목 공용
      if (_currentView === 'brief' && typeof briefRefreshLive === 'function') briefRefreshLive(null, krStocks);
      if (_currentView === 'home' && _top.market === 'kr') _renderTop();
      if (typeof _checkAllAlerts === 'function') _checkAllAlerts(krStocks);
      updateTimestamp();
    } catch {}
  });

  // 지수 갱신 Push
  socket.on('indices_update', async () => {
    try {
      const [indices, stocks] = await Promise.all([api('/api/indices'), api('/api/stocks')]);
      renderIndices(indices);
      if (_currentView === 'home') {
        buildTickerTape(indices, stocks);
      }
      if (_currentView === 'brief' && typeof briefOnIndices === 'function') briefOnIndices(indices);
      updateTimestamp();
    } catch {}
  });

  // 상승·하락 수 (정규장 1분마다, 11-23)
  socket.on('breadth_update', d => { if (d) { _breadthData = d; _breadthAt = Date.now(); _renderBreadth(); } });

  // 뉴스 갱신 Push
  socket.on('news_update', async () => {
    try {
      const news = await api('/api/news');
      if (_currentView === 'home')  renderHomeNews(news);
      if (_currentView === 'news') _nxOnNewsUpdate(news);
      updateTimestamp();
    } catch {}
  });

  // DART 공시 갱신 Push (내 종목 5분 간격, 12-10)
  socket.on('dart_update', () => {
    if (_currentView === 'brief' && typeof briefOnDartUpdate === 'function') briefOnDartUpdate();
  });

  return socket;
}

// ── 진입점 ───────────────────────────────────────────────────────────────────
document.addEventListener('DOMContentLoaded', () => {
  _pageHead(_currentView);   // 처음 화면의 페이지 머리 (12-08)
  // 탭 클릭
  document.querySelectorAll('.nav-btn').forEach(btn => {
    btn.addEventListener('click', e => {
      // 🎯 조건검색은 데스크톱에서 옆 패널로 (보던 화면 유지, 11-27)
      if (btn.dataset.view === 'cond' && typeof toggleCondDock === 'function' && window.innerWidth > 760) {
        toggleCondDock();
        if (e.detail > 0) btn.blur();
        return;
      }
      _currentView = btn.dataset.view;
      switchView(btn.dataset.view);
      if (e.detail > 0) btn.blur();   // 마우스·손가락으로 누른 뒤엔 이름 말풍선이 남지 않게 (키보드 Enter는 초점 유지)
    });
  });

  // 홈 초기 로드
  loadHome().then(updateTimestamp);
  loadEarnSoon(); setInterval(loadEarnSoon, 60 * 60 * 1000);   // 실적 임박 배지 (11-25)

  // 시장 상태 배지 — 1분마다 갱신 (ET 시간 변동 반영)
  setInterval(renderMarketStatus, 60 * 1000);

  // WebSocket 연결 (Socket.IO CDN 로드된 후)
  if (typeof io !== 'undefined') {
    initSocketIO();
  } else {
    console.warn('[WS] Socket.IO 미로드 — polling 모드로 동작');
  }

  // 배지 초기화
  updateWLCount();
  if (typeof _updatePtCount === 'function') _updatePtCount();

  // URL hash로 탭 직접 진입 (예: #screener, #heatmap)
  const _hash = window.location.hash.slice(1);
  const _views = ['home','screener','heatmap','chart','news','brief','earnings','watchlist','portfolio','cond'];
  if (_hash && _views.includes(_hash)) switchView(_hash);
  else if (/^dr(-|$)/.test(_hash) && typeof openDailyReport === 'function') openDailyReport(_hash.slice(3) || null);   // 🌅 데일리 리포트 (텔레그램 링크)
  else if (new URLSearchParams(location.search).has('dr') && typeof openDailyReport === 'function') {
    // on-stock.com/?dr=<id> — 로그인 화면을 거치면 #는 사라질 수 있어 텔레그램 링크는 ?dr= 로 보낸다 (12-06)
    openDailyReport(new URLSearchParams(location.search).get('dr') || null);
  }

  // 글로벌 검색 초기화
  initGlobalSearch();
  _preloadGlobalSearchData().then(() => {
    // 홈 위젯이 먼저 렌더된 경우(전역검색 데이터 로딩 전) 로딩 완료 후 다시 채움
    if (_currentView === 'home') {
      renderHomeWatchlistSummary();
      renderHomePortfolioSummary();
    }
  });

  // 테마 초기화
  initTheme();

  // 전역 키보드 단축키
  initGlobalKeyboardShortcuts();
});

// ── 전역 키보드 단축키 ────────────────────────────────────────────────────────
const _SHORTCUT_TABS = { '1':'home','2':'screener','3':'heatmap','4':'chart','5':'news','6':'brief','7':'earnings','8':'watchlist','9':'portfolio' };

function initGlobalKeyboardShortcuts() {
  document.addEventListener('keydown', e => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;

    const tag = (e.target.tagName || '').toLowerCase();
    const typing = tag === 'input' || tag === 'textarea' || tag === 'select' || e.target.isContentEditable;

    if (e.key === '/' && !typing) {
      e.preventDefault();
      const gs = document.getElementById('global-search');
      if (gs) gs.focus();
      return;
    }
    if (e.key === 'Escape' && typing) {
      e.target.blur();
      return;
    }
    if (typing) return;

    if (_SHORTCUT_TABS[e.key]) {
      _currentView = _SHORTCUT_TABS[e.key];
      switchView(_SHORTCUT_TABS[e.key]);
    }
  });
}

// ── 라이트/다크 테마 ────────────────────────────────────────────────────────
function initTheme() {
  // 12-06 흰 화면이 기본: 다크는 🌙로 직접 고른 사람만(저장 값 'dark')
  _applyTheme(localStorage.getItem('theme') === 'dark' ? 'dark' : 'light');
}

function toggleTheme() {
  const isLight = document.body.classList.contains('light-theme');
  _applyTheme(isLight ? 'dark' : 'light');
}

function _applyTheme(mode) {
  const isLight = mode === 'light';
  document.body.classList.toggle('light-theme', isLight);
  const btn = document.getElementById('theme-btn');
  if (btn) btn.textContent = isLight ? '🌕' : '🌙';
  localStorage.setItem('theme', mode);
}

// ── 글로벌 검색 ──────────────────────────────────────────────────────────────
function initGlobalSearch() {
  const input = document.getElementById('global-search');
  const drop  = document.getElementById('global-search-dropdown');
  if (!input || !drop) return;

  let _gsTimer = null;

  input.addEventListener('input', () => {
    clearTimeout(_gsTimer);
    const q = input.value.trim().toLowerCase();
    if (!q) { drop.innerHTML = ''; drop.style.display = 'none'; return; }
    _gsTimer = setTimeout(() => _gsSearch(q), 200);
  });

  input.addEventListener('keydown', e => {
    if (e.key === 'Escape') { input.value = ''; drop.style.display = 'none'; }
    if (e.key === 'Enter') {
      const first = drop.querySelector('.gs-item');
      if (first) first.click();
    }
  });

  document.addEventListener('click', e => {
    if (!document.getElementById('global-search-wrap').contains(e.target))
      drop.style.display = 'none';
  });
}

// 스크리너 탭을 열지 않은 상태에서도 검색이 되도록 US/KR 종목 목록을 백그라운드로 미리 로드
async function _preloadGlobalSearchData() {
  try {
    if (!window._scStocks || window._scStocks.length === 0) {
      window._scStocks = await api('/api/stocks');
    }
  } catch (e) { console.warn('global search US preload failed', e); }
  try {
    if (!window._krStocks || window._krStocks.length === 0) {
      window._krStocks = await api('/api/kr-stocks');
    }
  } catch (e) { console.warn('global search KR preload failed', e); }
}

// ── 종목 검색 공용 (11-24) ── 모든 검색창(전체 검색·종목검색·차트·비교·포트폴리오)이 같은 규칙을 쓴다.
// 티커·코드, 영어 이름, 한글 이름(미국 name_ko · 국내 name)으로 찾고 띄어쓰기·기호는 무시("로켓랩" → 로켓 랩),
// 초성("ㅇㅍ" → 애플), 흔한 별칭("구글" → GOOGL). 점수: 티커 일치 > 이름 일치 > 앞부분 > 포함 > 초성, 같으면 시가총액 큰 순.
const _CHO = 'ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ';
// 한글 이름(네이버)과 다르게 부르는 이름만 — 코카콜라·나이키·버크셔 등은 한글 이름으로 이미 찾아짐 (TSM·BABA는 목록 밖)
const _US_ALIAS = { '구글': ['GOOGL', 'GOOG'], '페이스북': ['META'], '인스타그램': ['META'], '마소': ['MSFT'] };
function _srchNorm(t) { return String(t || '').toLowerCase().replace(/[\s.,&'’"()\-·/:+]+/g, ''); }
function _choseong(t) {
  let o = '';
  for (const ch of t) { const c = ch.charCodeAt(0) - 0xAC00; o += c >= 0 && c < 11172 ? _CHO[Math.floor(c / 588)] : ch; }
  return o;
}
function stockMatchScore(s, q) {
  const qn = _srchNorm(q);
  if (!qn) return 0;
  const code = _srchNorm(s.code || s.ticker || '');
  if (code === qn) return 100;
  let best = code.startsWith(qn) ? 80 : code.includes(qn) && qn.length >= 2 ? 40 : 0;
  const isCho = /^[ㄱ-ㅎ]+$/.test(qn);
  const names = [s.name_ko, s.name].filter(Boolean);
  for (const nm of names.slice()) if (nm.includes('&')) names.push(nm.replace(/&/g, '앤'), nm.replace(/&/g, 'and'));   // 힘스 & 허즈 ← "힘스앤허즈"
  for (const name of names) {
    const n = _srchNorm(name);
    if (n === qn) best = Math.max(best, 90);
    else if (n.startsWith(qn)) best = Math.max(best, 70);
    else if (n.includes(qn)) best = Math.max(best, 50);
    if (isCho && /[가-힣]/.test(n)) {
      const c = _choseong(n);
      if (c.startsWith(qn)) best = Math.max(best, 60);
      else if (qn.length >= 2 && c.includes(qn)) best = Math.max(best, 35);
    }
  }
  for (const k in _US_ALIAS) {
    if (_srchNorm(k).startsWith(qn) && qn.length >= 2 && _US_ALIAS[k].includes((s.ticker || '').toUpperCase())) best = Math.max(best, 85);
  }
  return best;
}
// 목록에서 q와 맞는 종목을 점수·시가총액 순으로 limit개
function searchStocks(list, q, limit = 8) {
  const out = [];
  for (const s of list || []) { const sc = stockMatchScore(s, q); if (sc) out.push([sc, s]); }
  out.sort((a, b) => (b[0] - a[0]) || ((b[1].market_cap || 0) - (a[1].market_cap || 0)));
  return out.slice(0, limit).map(x => x[1]);
}
// 입력값(티커·한글 이름 등) → 티커. market: 'us' | 'kr' | 없으면 둘 다(미국 먼저 정확 일치 확인)
function resolveTickerInput(raw, market) {
  const q = (raw || '').trim();
  if (!q) return null;
  const us = window._scStocks || [], kr = window._krStocks || [];
  const exact = l => l.find(s => _srchNorm(s.ticker) === _srchNorm(q) || (s.code && s.code === q.toUpperCase()));
  const lists = market === 'us' ? [us] : market === 'kr' ? [kr] : [us, kr];
  for (const l of lists) { const e = exact(l); if (e) return e.ticker; }
  const cands = lists.flatMap(l => searchStocks(l, q, 1).map(s => [stockMatchScore(s, q), s]));
  cands.sort((a, b) => b[0] - a[0]);
  return cands.length ? cands[0][1].ticker : null;
}
// 미국 티커 → 한글 이름 (없으면 fallback) — 브리핑 등 서버가 영어 이름만 주는 곳에서
let _koNameMap = null, _koNameSrc = null;
function usNameKo(ticker, fallback = '') {
  const src = window._scStocks || [];
  if (_koNameSrc !== src) { _koNameMap = new Map(src.map(s => [s.ticker, s.name_ko])); _koNameSrc = src; }
  return _koNameMap.get(ticker) || fallback;
}

// 검색 결과 정렬: 정확 일치 > 시작 일치 > 부분 일치(이름 등) 순 — 짧은 티커가
// 다른 회사명에 우연히 포함돼(예: "BE" ⊂ "Alphabet") 시총 정렬에 밀려 안 보이는 문제 방지
function _gsRankOf(q, code) {
  const c = (code || '').toLowerCase();
  return c === q ? 0 : c.startsWith(q) ? 1 : 2;
}
function _gsTickerRank(q, getCode) {
  return (a, b) => _gsRankOf(q, getCode(a)) - _gsRankOf(q, getCode(b));
}

function _gsSearch(q) {
  const drop    = document.getElementById('global-search-dropdown');
  const usStocks = window._scStocks || [];
  const krStocks = window._krStocks || [];

  const matchUs = searchStocks(usStocks, q, 4).map(s => ({ ...s, _isKr: false }));
  const matchKr = searchStocks(krStocks, q, 3).map(s => ({ ...s, _isKr: true }));

  const results = [...matchUs, ...matchKr].slice(0, 6);

  if (!results.length) {
    drop.innerHTML = `<div class="gs-empty">결과 없음</div>`;
    drop.style.display = 'block';
    return;
  }

  drop.innerHTML = results.map(s => {
    const pct    = s.change_pct ?? 0;
    const cls    = pct >= 0 ? 'up' : 'down';
    const badge  = s._isKr ? '<span class="gs-kr-badge">🇰🇷</span>' : '';
    const disp   = s._isKr ? s.code : s.ticker;
    const price  = s._isKr
      ? `₩${Math.round(s.price||0).toLocaleString('ko-KR')}`
      : '';
    return `<div class="gs-item" onclick="_gsSelect('${s.ticker}')">
      ${badge}<span class="gs-ticker">${disp}</span>
      <span class="gs-name">${(s._isKr ? s.name : usKoName(s)) || ''}${kindBadgeHtml(s)}</span>
      <span class="gs-pct ${cls}">${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%</span>
    </div>`;
  }).join('');
  drop.style.display = 'block';
}

function _gsSelect(ticker) {
  const input = document.getElementById('global-search');
  const drop  = document.getElementById('global-search-dropdown');
  if (input) input.value = '';
  if (drop)  drop.style.display = 'none';

  // KR 종목(.KS/.KQ)은 항상 차트로 이동
  const isKr = ticker.endsWith('.KS') || ticker.endsWith('.KQ');
  if (!isKr && typeof openStockModal === 'function' && window._scStocks && window._scStocks.length) {
    openStockModal(ticker);
  } else {
    navigateToChart(ticker);
  }
}
