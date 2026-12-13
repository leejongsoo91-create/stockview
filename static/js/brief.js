/* ═══════════════════════════════════════════════════════════════
   brief.js — 지금 나한테 중요한 것 중심 실시간 브리핑 탭 (12-09 개편)
   - 첫 화면: 0.경보 1.지금 2.한 줄로 3.TOP3 4.내 종목 5.오늘·내일 6.신호 7.시황 한 줄 + 오늘 기록(BRL)
   - 작은 탭 [신호·스캐너]: 기존 스캐너 표 11개·신호·경제일정·시장분위기·공포탐욕 보존
   ═══════════════════════════════════════════════════════════════ */

let _briefPeriod = 'daily';
let _lastDailySignals = { us: null, kr: null };
const _hideWeakSell = { us: false, kr: false };

// 미국 종목은 한글 이름 우선 (11-24 — 서버 신호 목록엔 영어 이름만 있음)
function _briefName(s) {
  return (typeof _isKrStock === 'function' ? _isKrStock(s.ticker || '') : /\.(KS|KQ)$/i.test(s.ticker || ''))
    ? (s.name || '')
    : (typeof usNameKo === 'function' ? usNameKo(s.ticker, shortEnName(s.name || '')) : (s.name || s.ticker || ''));
}

function _brEsc(s) {
  if (typeof _escHtml === 'function') return _escHtml(String(s ?? ''));
  return String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

// ── 초보자 금융 용어집 54개 (glossary_draft.md 기반, 5번 순서 수정 반영) ─────────
const _BR_GLOSSARY = [
  ['KRX', '한국거래소가 운영하는 우리나라 기본 주식 시장입니다.', '평일 오전 9시~오후 3시 30분까지 열리는 정규 주식 장을 말합니다.'],
  ['NXT', 'KRX 말고 국내에 새로 생긴 대체거래소(넥스트레이드)로 출근 전·퇴근 후에도 거래됩니다.', '정규장이 끝난 뒤 저녁 8시까지 사고팔 수 있고, 수급 집계에 합산됩니다.'],
  ['정규장', '하루 중 주식이 공식적으로 가장 활발하게 거래되는 본 거래 시간입니다.', '국내는 09:00~15:30, 미국은 한국 시각 밤 23:30~06:00(서머타임 22:30~05:00)입니다.'],
  ['프리마켓', '정규장 시작 전에 미리 열리는 시간외 거래입니다.', '미국장 열리기 전 프리마켓 가격은 본장 시작 분위기를 미리 보여줍니다.'],
  ['애프터마켓', '정규장이 끝난 뒤에 이어지는 시간외 거래입니다.', '실적 발표가 장 마감 후 나올 때 애프터마켓에서 먼저 주가가 움직입니다.'],
  ['갭 상승', '어제 마감 가격보다 오늘 시작 가격이 껑충 뛰어 오르며 시작하는 현상입니다.', '어제 10,000원에 끝났는데 간밤 호재로 오늘 10,800원(+8%)에 시작하면 갭 상승입니다.'],
  ['갭 하락', '어제 마감 가격보다 오늘 시작 가격이 뚝 떨어져 시작하는 현상입니다.', '어제 10,000원에 끝났는데 악재로 오늘 9,200원(-8%)에 시작하면 갭 하락입니다.'],
  ['상한가', '국내 주식이 하루에 오를 수 있는 최대 한도(+30%)입니다.', '어제 10,000원짜리 주식이 하루에 13,000원이 되면 상한가입니다(미국은 제한 없음).'],
  ['하한가', '국내 주식이 하루에 내릴 수 있는 최대 한도(-30%)입니다.', '어제 10,000원짜리 주식이 하루에 7,000원이 되면 하한가입니다.'],
  ['시가', '그날 시장에서 처음 거래된 가격입니다.', '아침 9시 첫 체결 가격이 그날의 시가입니다.'],
  ['종가', '그날 시장이 마감될 때 마지막으로 결정된 가격입니다.', '오후 3시 30분 마감 가격을 종가라고 부릅니다.'],
  ['서킷브레이커', '시장 전체가 너무 크게 폭락할 때 패닉을 막으려고 20분간 거래를 멈추는 안전장치입니다.', '코스피·코스닥이 전날보다 8% 이상 급락한 상태가 1분 이어지면 1단계가 발동됩니다.'],
  ['사이드카', '선물 가격이 급변할 때 현물 주식 시장의 프로그램 매매를 5분간 잠시 멈추는 장치입니다.', '코스피200 선물이 ±5% 이상 급등락하면 5분 동안 자동 매매 주문을 멈춥니다.'],
  ['거래정지', '중대한 사건·심사 때문에 거래소가 그 종목의 매매를 아예 막아둔 상태입니다.', '상장적격성 실질심사 사유 등이 생기면 풀릴 때까지 살 수도 팔 수도 없습니다.'],
  ['관리종목', '매출 부족·적자 누적·시총 미달 등으로 상장폐지 위험이 있어 거래소가 경고를 붙인 종목입니다.', '문제가 해결되지 않으면 상장폐지로 이어질 수 있어 주의가 필요합니다.'],
  ['단기과열종목', '며칠 사이 주가가 지나치게 급등해 투기 과열을 식히려고 지정하는 제도입니다.', '지정되면 3거래일간 실시간 거래 대신 30분마다 한 번씩만 체결됩니다.'],
  ['수급', '주식을 사려는 힘(수요)과 팔려는 힘(공급), 즉 누가 돈을 넣고 빼는지 뜻합니다.', '외국인이나 기관 같은 큰손이 꾸준히 사들이면 수급이 좋다고 합니다.'],
  ['순매수', '산 금액에서 판 금액을 뺀 결과가 플러스(+)인 상태입니다.', '외국인이 1,500억 사고 500억 팔았다면 +1,000억 순매수입니다.'],
  ['순매도', '산 금액에서 판 금액을 뺀 결과가 마이너스(-)인 상태입니다.', '외국인이 500억 사고 1,500억 팔았다면 -1,000억 순매도입니다.'],
  ['외국인', '해외 자금으로 국내 주식에 투자하는 큰손 투자자 그룹입니다.', '대형주와 환율에 민감해 코스피 방향에 큰 영향을 줍니다.'],
  ['기관', '국내 증권사·자산운용사·보험·연기금 등 전문 금융기관 투자자입니다.', '단기 차익 매매부터 장기 투자까지 자금 규모가 큽니다.'],
  ['연기금', '국민연금·사학연금처럼 연금 자금을 굴리는 초장기 국내 기관 투자자입니다.', '장이 흔들릴 때 연기금 매수는 든든한 하방 지지 신호로 봅니다.'],
  ['자사주 매입', '회사가 자기 회사 주식을 시장에서 직접 사들이는 것입니다.', '시장에 풀린 주식이 줄어 주가를 떠받치는 효과가 납니다.'],
  ['자사주 소각', '회사가 사들인 자기 주식을 아예 없애 전체 주식 수를 줄이는 것입니다.', '남은 1주의 가치가 커져 대표적인 주주환원 호재로 꼽힙니다.'],
  ['프로그램 매매', '기관·외국인이 컴퓨터 규칙에 따라 수십~수백 종목을 한꺼번에 자동으로 사고파는 매매입니다.', '종목을 하나씩 고르지 않고 바구니째 자동 주문을 내는 방식입니다.'],
  ['차익거래', '현물 주식과 선물 사이의 가격 차이를 이용해 수익을 노리는 프로그램 매매입니다.', '선물이 주식보다 비싸면 선물을 팔고 주식을 사는 식으로 작동합니다.'],
  ['비차익거래', '선물과 상관없이 지수 전체 묶음(바스켓)을 방향성을 보고 한꺼번에 사고파는 매매입니다.', '외국인 자금이 한국 시장 전체로 들어오거나 빠질 때 크게 찍힙니다.'],
  ['순환매', '이미 많이 오른 업종에서 돈이 빠져 덜 오른 다른 업종으로 옮겨 다니며 오르는 흐름입니다.', '반도체가 쉬는 날 철강·2차전지·금융으로 매수세가 번지는 현상입니다.'],
  ['차익실현', '주가가 올라 이익이 났을 때 수익을 확정하려고 주식을 파는 것입니다.', '호재가 나와도 이미 많이 올랐다면 차익 매물로 주가가 잠깐 눌릴 수 있습니다.'],
  ['신용잔고', '개인 투자자들이 증권사에서 돈을 빌려 주식을 사 둔 총액(빚투 규모)입니다.', '신용잔고가 너무 빨리 늘면 하락 시 급매물 위험이 커집니다.'],
  ['반대매매', '빚내서 산 주식이 담보 기준 아래로 떨어질 때 증권사가 강제로 팔아 버리는 것입니다.', '아침 9시 개장 직후 이유 없이 주가가 밀리면 반대매매 물량일 때가 많습니다.'],
  ['대차잔고', '기관·외국인이 주식을 빌려 가서 아직 갚지 않고 들고 있는 수량입니다.', '공매도를 하려면 먼저 주식을 빌려야 해서 대차잔고 급증을 주시합니다.'],
  ['공매도', '주식을 빌려서 먼저 팔고, 나중에 싸게 사서 갚아 차익을 내는 하락 베팅 투자입니다.', '10,000원에 빌려 팔고 8,000원에 사서 갚으면 2,000원 이익이 납니다.'],
  ['공매도 잔고', '공매도로 팔아 놓고 아직 되사서 갚지 않은 누적 주식 수량 또는 비율입니다.', '비율이 높을수록 하락을 예상하는 세력이 많다는 뜻입니다.'],
  ['상환 소요일', '쌓인 공매도 잔고를 평소 하루 거래량으로 모두 갚는 데 걸리는 일수입니다.', '높을수록 주가 급반등 시 숏커버링 압력이 커집니다.'],
  ['공매도 과열종목', '하루 사이 공매도가 비정상적으로 몰리고 급락해 다음 날 공매도가 금지된 종목입니다.', '지정되면 하루 동안 해당 종목의 공매도 거래가 막힙니다.'],
  ['숏커버링', '공매도했던 투자자들이 주가가 오르자 손실을 막으려 급히 주식을 되사는 현상입니다.', '빌린 주식을 갚으려고 너도나도 사들이면 주가가 더 세게 치솟기도 합니다.'],
  ['코스피', '대기업 중심의 우리나라 대표 주식 시장 지수입니다.', '삼성전자·SK하이닉스·현대차 등이 코스피에 속합니다.'],
  ['코스닥', 'IT·바이오·2차전지 등 중소·성장주 중심의 국내 주식 시장 지수입니다.', '변동성이 코스피보다 크고 개인 비중이 높은 편입니다.'],
  ['시장 폭', '전체 종목 중 오른 종목과 내린 종목이 몇 개인지 세어 본 등락 종목수 지표입니다.', '상승 종목이 압도적으로 많으면 대형주 몇 개만 오른 게 아니라 시장 전체가 강하다는 뜻입니다.'],
  ['선물', '미래의 정해진 날짜에 주가지수를 사고팔기로 미리 약속한 상품으로 24시간 가까이 움직입니다.', '미국 정규장이 닫힌 낮에도 나스닥100 선물로 밤 미장 분위기를 미리 봅니다.'],
  ['VIX', '미국 S&P500 시장이 앞으로 30일간 얼마나 출렁일지 예상하는 공포지수입니다.', '15 아래면 평온, 20을 넘으면 경계, 30 이상이면 크게 떨고 있다는 신호입니다.'],
  ['공포·탐욕 지수', '투자자 심리를 0(극단적 공포)~100(극단적 탐욕) 점수로 나타낸 온도계입니다.', '30 이하는 불안 구간, 75 이상은 과열 구간으로 봅니다.'],
  ['FOMC', '미국 중앙은행(연준)이 1년에 8번 모여 기준금리를 결정하는 회의입니다.', '금리 결정과 의장 발언에 따라 전 세계 주식 시장이 출렁입니다.'],
  ['긴축', '금리를 올리거나 돈을 조여 물가를 잡는 통화 정책입니다.', '금리 인하가 늦어지거나 오르면 주식 시장엔 보통 부담 요인입니다.'],
  ['CPI', '일반 소비자가 사는 장바구니·집세·서비스 물가(소비자물가지수)입니다.', '예상보다 높게 나오면 금리 인하 기대가 줄어 주가가 흔들리기 쉽습니다.'],
  ['PPI', '기업이 공장·도매 단계에서 물건을 만들 때 드는 원가 물가(생산자물가지수)입니다.', '생산자 물가가 오르면 몇 달 뒤 소비자 물가(CPI)로 이어질 수 있습니다.'],
  ['국고채', '정부가 돈을 빌릴 때 발행하는 채권으로 시장 금리의 기준표가 됩니다.', '미국 10년물 국채 금리가 급등하면 기술주 주가에 부담을 줍니다.'],
  ['원/달러', '미국 1달러를 사기 위해 필요한 한국 원화 가격(환율)입니다.', '환율이 크게 오르면(원화 약세) 외국인 국내 주식 수급에 부담이 됩니다.'],
  ['DART 공시', '상장 기업이 계약·실적·유상증자 같은 중요 사실을 금융감독원에 공식 발표하는 시스템입니다.', '루머가 아니라 회사가 법적 책임을 지고 올리는 1차 공식 발표입니다.'],
  ['잠정실적', '분기 종료 후 회계 감사 전 회사가 먼저 공개하는 매출·영업이익 요약 수치입니다.', '정식 보고서보다 몇 주 빨리 나와 주가가 가장 크게 반응합니다.'],
  ['컨센서스', '증권사 애널리스트들의 평균 실적 예상치입니다.', '실제 실적이 컨센서스를 크게 웃돌면 어닝 서프라이즈라고 합니다.'],
  ['목표주가', '증권사 애널리스트가 제시하는 향후 6~12개월 적정 주가입니다.', '절대 가격보다 기존 대비 상향·하향 변화가 주가에 더 중요합니다.'],
  ['전환사채', '평소엔 채권(빚)이지만 나중에 주식으로 바꿀 수 있는 권리가 붙은 채권(CB)입니다.', '주식으로 바뀌어 풀리면 기존 주주 지분이 묽어져(희석) 부담이 될 수 있습니다.'],
  ['유상증자', '회사가 새 주식을 발행해 투자자에게 돈을 받고 파는 자금 조달 방법입니다.', '주식 수가 늘어나 기존 주가가 희석되므로 단기 악재로 반응하는 경우가 많습니다.'],
  ['불성실공시법인', '중요한 사실을 늦게 알리거나 번복해 거래소로부터 벌점·경고를 받은 회사입니다.', '신뢰도 하락과 거래정지 위험이 동반될 수 있습니다.'],
  ['ATR', '최근 14일간 그 종목이 하루 평균 몇 %씩 출렁였는지 재는 평소 움직임 폭 지표입니다.', '평소 ±1.5% 움직이던 종목이 5% 오르면 ATR의 3배 이상으로 큰 움직임입니다.'],
  ['RSI', '주가가 최근 과열(70 이상)인지 침체(30 이하)인지 재는 지표입니다.', '주가와 RSI 방향이 엇갈리는 다이버전스는 추세 전환 신호로 참고합니다.'],
  ['다이버전스', '주가 방향과 보조지표(RSI 등) 방향이 서로 엇갈리는 전환 신호입니다.', '주가는 저점을 낮추는데 RSI는 올라가면 하락 힘이 약해졌다는 신호로 봅니다.'],
  ['52주 신고가', '최근 1년(52주) 동안 가장 높았던 가격입니다.', '위에 물린 매물이 적어 추세가 이어질 수 있지만 단기 과열도 함께 살핍니다.'],
  ['상승장악형', '어제 하락 봉을 오늘 큰 상승 봉이 통째로 감싸는 반등 캔들 패턴입니다.', '하락 추세 끝자락에서 거래량이 동반되면 반등 신호로 봅니다.'],
];
const _BR_GLOSS_MAP = new Map(_BR_GLOSSARY.map(([k, d, e]) => [k, { k, d, e }]));
const _BR_GLOSS_KEYS = [..._BR_GLOSS_MAP.keys()].sort((a, b) => b.length - a.length);
const _BR_GLOSS_RE = new RegExp('(' + _BR_GLOSS_KEYS.map(k => k.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|') + ')', 'g');

// HTML 태그 밖의 텍스트에서만 용어 첫 등장 1회씩 점선 밑줄 감싸기
function _brApplyGloss(html) {
  const seen = new Set();
  return String(html || '').replace(/(<[^>]+>)|([^<]+)/g, (m, tag, txt) => {
    if (tag) return tag;
    return txt.replace(_BR_GLOSS_RE, (w) => {
      if (seen.has(w)) return w;
      seen.add(w);
      return `<span class="br-gloss" tabindex="0" data-gk="${_brEsc(w)}">${w}</span>`;
    });
  });
}

// ── localStorage 새 키: BRL (오늘 기록, 7일 보관), BRG (용어 밑줄 ON/OFF), BRA (당일 ATR14 캐시) ──
const _BRL_KEY = 'BRL';
const _BRG_KEY = 'BRG';
const _BRA_KEY = 'BRA';
const _BR_ATR_CONC = 3;        // /api/chart 동시 요청 최대 3개
const _BR_ATR_MAX_STOCKS = 40; // 내 종목 최대 40개까지만 일봉 조회
const _BR_ATR_MIN = 0.8;       // ATR% 하한 (초저변동 종목 과민 경보 방지)
const _BR_ATR_MAX = 10.0;      // ATR% 상한 (초고변동 종목 급락 경보 놓침 방지)
const _BR_EST_MIN = 1.2;       // 52주 고저 어림 하한 (폴백용)
const _BR_EST_MAX = 6.0;       // 52주 고저 어림 상한 (폴백용)

function _brTodayKey() {
  const d = new Date(new Date().toLocaleString('en-US', { timeZone: 'Asia/Seoul' }));
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}
function _brNowHm() {
  const d = new Date(new Date().toLocaleString('en-US', { timeZone: 'Asia/Seoul' }));
  return `${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}
function _brLoadLogs() {
  try {
    const raw = JSON.parse(localStorage.getItem(_BRL_KEY) || '{}');
    return (raw && typeof raw === 'object' && !Array.isArray(raw)) ? raw : {};
  } catch { return {}; }
}
function _brSaveLogs(obj) {
  // 7일 지난 날짜 정리
  const keys = Object.keys(obj).sort();
  const cut = new Date(); cut.setDate(cut.getDate() - 7);
  const cutStr = `${cut.getFullYear()}-${String(cut.getMonth() + 1).padStart(2, '0')}-${String(cut.getDate()).padStart(2, '0')}`;
  keys.forEach(k => { if (k < cutStr) delete obj[k]; });
  try { localStorage.setItem(_BRL_KEY, JSON.stringify(obj)); } catch {}
}
function _brAppendLog(type, ticker, name, text) {
  const day = _brTodayKey();
  const all = _brLoadLogs();
  const list = Array.isArray(all[day]) ? all[day] : [];
  const sig = `${type}|${ticker || ''}|${text}`;
  if (list.some(x => `${x.type}|${x.ticker || ''}|${x.text}` === sig)) return false;
  list.unshift({ ts: Date.now(), hm: _brNowHm(), type, ticker: ticker || '', name: name || '', text });
  all[day] = list.slice(0, 100);
  _brSaveLogs(all);
  return true;
}
function _brTodayLogs() {
  const all = _brLoadLogs();
  const list = all[_brTodayKey()];
  return Array.isArray(list) ? list : [];
}
function _brClearTodayLogs() {
  const all = _brLoadLogs();
  delete all[_brTodayKey()];
  _brSaveLogs(all);
  _brRenderLog();
}

// ── 브리핑 상태 ────────────────────────────────────────────────────────────────
const _bf = {
  subtab: 'overview',
  scannerLoaded: false,
  slowTimer: null,
  liveMode: 'ws', // 'ws' | 'poll'
  lastUpdateAt: 0,
  showAllMy: false,
  showAllAlerts: false,
  dismissedAlerts: new Set(),
  indices: [],
  usStocks: [],
  krStocks: [],
  nasdaq100: [],
  semiCollapsed: false,
  semiNewsCache: new Map(),    // key ('us:MU' | 'kr:000660') -> { ts, items, failed }
  semiNewsInflight: new Set(),
  semiNewsTargets: { us: [], kr: [] },
  semiNewsActive: 0,
  semiNewsQueue: [],
  atrDay: '',
  atrCache: new Map(),         // ticker -> { ok, rawAtr, lastDate, close, reason }
  atrInflight: new Set(),
  atrQueue: [],
  atrActive: 0,
  atrRerenderTimer: null,
  paper: null,
  dart: [],
  krDisc: [],
  digest: null,
  cond: null,
  dailySig: null,
  earnSoon: {},
  eco: [],
  reports: [],
  prevPrice: {},   // ticker -> { price, pct }
  prevIdx: {},     // name -> { value, pct }
  flashTickers: {}, // ticker -> 'up' | 'down' | 'neu'
  flashIdx: {},     // name -> 'up' | 'down' | 'neu'
  glossOn: true,
};

const _BR_FALLBACK_KR = ['005930.KS', '000660.KS', '373220.KS', '005380.KS'];
const _BR_FALLBACK_US = ['NVDA', 'AAPL', 'TSLA', 'MSFT'];
const _BR_SOX_TICKERS = ['NVDA', 'AVGO', 'AMD', 'TSM', 'MU', 'ASML', 'QCOM', 'INTC', 'AMAT', 'LRCX', 'KLAC', 'MRVL', 'ARM', 'TXN', 'ADI'];
const _BR_KR_SEMI_TICKERS = ['000660.KS', '005930.KS', '042700.KS', '058470.KQ'];
const _BR_NEG_KW = /(거래정지|관리종목|상장폐지|불성실공시|횡령|배임|유상증자|전환사채|단기과열|투자경고|투자위험|감사의견거절|회생절차|파산)/;
const _BR_SUB_KW = /(종속회사|자회사)/;
const _BR_RELEASE_KW = /(거래정지해제|지정해제|거래정지및정지해제|매매거래정지해제)/;
const _BR_MKT_KW = /(사이드카|서킷브레이커|매매거래정지.*코스피|매매거래정지.*코스닥)/;

function _brIsNegDisc(d, isDart) {
  const ttl = String((d && d.title) || '');
  if (!ttl) return false;
  // 종속회사·자회사 공시는 모회사 악재·경보에서 제외
  if (_BR_SUB_KW.test(ttl)) return false;
  // 거래정지 해제 등 해제성 공시는 악재에서 제외
  if (_BR_RELEASE_KW.test(ttl.replace(/\s+/g, ''))) return false;
  if (isDart && d.tone === 'neg') return true;
  return _BR_NEG_KW.test(ttl);
}

// 미국 시총 상위 대표 종목 (Class 중복 방지)
function _brTopUsTickers(limit = 6) {
  const list = (_bf.usStocks || [])
    .filter(s => s && s.ticker && !s.non_common && Number(s.market_cap) > 0)
    .sort((a, b) => Number(b.market_cap || 0) - Number(a.market_cap || 0));
  if (!list.length) return [..._BR_FALLBACK_US];
  const out = [];
  const seen = new Set();
  for (const s of list) {
    if (s.ticker === 'GOOG' && seen.has('GOOGL')) continue;
    if (s.ticker === 'GOOGL' && seen.has('GOOG')) continue;
    if (s.ticker === 'BRK/A' && seen.has('BRK/B')) continue;
    if (s.ticker === 'BRK/B' && seen.has('BRK/A')) continue;
    seen.add(s.ticker);
    out.push(s.ticker);
    if (out.length >= limit) break;
  }
  return out.length ? out : [..._BR_FALLBACK_US];
}

// 데일리 시황 리포트 최신 판 선택 (날짜 내림차순 → 저녁 > 아침 → 생성시각 내림차순)
function _brPickLatestReport(reports) {
  if (!Array.isArray(reports) || !reports.length) return null;
  const kindRank = (r) => {
    const k = String((r && r.kind) || '').toLowerCase();
    if (k === 'evening') return 2;
    if (k === 'morning') return 1;
    const id = String((r && r.id) || '');
    if (id.endsWith('-evening')) return 2;
    if (id.endsWith('-morning')) return 1;
    return 0;
  };
  const dateOf = (r) => String((r && r.date) || String((r && r.id) || '').slice(0, 10));
  const tsOf = (r) => {
    const t = Date.parse((r && r.made_at) || '');
    return isFinite(t) ? t : 0;
  };
  return [...reports].sort((a, b) => {
    const da = dateOf(a), db = dateOf(b);
    if (da !== db) return db.localeCompare(da);
    const ka = kindRank(a), kb = kindRank(b);
    if (ka !== kb) return kb - ka;
    return tsOf(b) - tsOf(a);
  })[0];
}

function _brReportBadgeLabel(rep) {
  if (!rep) return '📰 최신 시황';
  const k = String(rep.kind || (String(rep.id || '').endsWith('-evening') ? 'evening' : 'morning')).toLowerCase();
  const isEve = k === 'evening';
  const rawTitle = String(rep.title || '').trim();
  if (rawTitle) {
    if (/^[🌅🌙]/.test(rawTitle)) return rawTitle;
    return `${isEve ? '🌙' : '🌅'} ${rawTitle}`;
  }
  const dt = String(rep.date || String(rep.id || '').slice(0, 10));
  const md = dt.length >= 10 ? `${Number(dt.slice(5, 7))}/${Number(dt.slice(8, 10))}` : '';
  return isEve ? `🌙 저녁 시황${md ? ' ' + md : ''}` : `🌅 아침 시황${md ? ' ' + md : ''}`;
}

// ── 초기화 & DOM 재배치 (index.html 무수정) ────────────────────────────────────
function initBrief() {
  _brEnsureAtrDay();
  _brSetupDom();
  _brInitGloss();
  _brBindLegacyControls();
  _brLoadAll(true);
  _brStartSlowTimer();
  _briefInited = true;
}

function onBriefEnter() {
  _brStartSlowTimer();
  _brLoadAll(false);
}

function stopBriefTimers() {
  if (_bf.slowTimer) { clearInterval(_bf.slowTimer); _bf.slowTimer = null; }
}

function _brStartSlowTimer() {
  stopBriefTimers();
  // 공시·신호·수급·일정·시황 헤드라인: 3분 간격 갱신 (서버 캐시 사용)
  _bf.slowTimer = setInterval(() => {
    if (typeof _currentView !== 'undefined' && _currentView !== 'brief') return;
    _brLoadSlow();
  }, 180 * 1000);
}

function _brSetupDom() {
  const view = document.getElementById('view-brief');
  if (!view || document.getElementById('br-now-panel')) return;

  // 1) 상단 작은 탭 글자 정리 (main.js _pageHead가 이미 #page-head 안으로 옮겼을 수 있으므로 전역 조회)
  const tabOver = document.querySelector('[data-brief-subtab="overview"]');
  const tabSig  = document.querySelector('[data-brief-subtab="signals"]');
  if (tabOver) tabOver.textContent = '⚡ 지금 브리핑';
  if (tabSig)  tabSig.textContent  = '🎯 신호·스캐너';

  // 2) 새 브리핑 컨테이너 생성
  const nowPanel = document.createElement('div');
  nowPanel.id = 'br-now-panel';
  nowPanel.className = 'br-wrap';
  nowPanel.innerHTML = '<div class="br-card"><div class="br-empty">브리핑을 불러오는 중…</div></div>';

  // 3) 기존 신호·스캐너 래퍼 생성 (기존 11개 스캐너 + 신호 패널 지우지 않고 이 안으로 이동)
  const scanPanel = document.createElement('div');
  scanPanel.id = 'br-scanner-panel';
  scanPanel.style.display = 'none';

  const oldHeader = view.querySelector('.brief-header');
  const oldVbCard = document.getElementById('voice-briefing-card');
  const oldVbEmpty = document.getElementById('voice-briefing-empty');
  const oldOver = document.getElementById('brief-overview-panel');
  const oldSig  = document.getElementById('brief-signal-panel');

  // 꺼진 음성 브리핑 안내 숨김
  if (oldVbEmpty) oldVbEmpty.classList.add('br-hidden');
  if (oldVbCard)  oldVbCard.classList.add('br-hidden');

  // 일간/주간/월간 기간 선택은 스캐너 탭 안 상단으로 이동 (중복 '시장 브리핑' 제목은 CSS로 숨김)
  if (oldHeader) {
    const sh = document.createElement('div');
    sh.className = 'br-scanner-head';
    sh.appendChild(oldHeader);
    scanPanel.appendChild(sh);
  }
  if (oldSig) {
    oldSig.style.display = '';
    scanPanel.appendChild(oldSig);
  }
  if (oldOver) {
    oldOver.style.display = '';
    oldOver.style.marginTop = '16px';
    scanPanel.appendChild(oldOver);
  }

  view.prepend(scanPanel);
  view.prepend(nowPanel);
  _brTidyScanner(scanPanel);

  // 4) 작은 탭 전환 이벤트 바인딩
  document.querySelectorAll('[data-brief-subtab]').forEach(btn => {
    btn.addEventListener('click', () => _brSwitchSubtab(btn.dataset.briefSubtab));
  });
}

// ── 12-13 신호·스캐너 정리 (사용자 「너무 정신없다」) ────────────────────────────
// 칸을 지우지 않고 배치만 바꾼다: 🎯 오늘 신호 → 🌡 시장 분위기 → 🔎 스캐너(하나씩 골라 보기, 5줄 + 더 보기).
// 중복(미국·국내 추천 종목 = 미국·국내 신호, 경제 일정 = 지금 브리핑)과 뉴스·리포트(뉴스 탭)는 숨긴다.
const _BR_SCAN = [
  { k: '52w',   l: '📈 52주 신고·신저', us: 'brief-52w-us-high',       kr: 'brief-52w-kr-high' },
  { k: 'vol',   l: '🔥 거래량 급증',     one: 'brief-volume-us' },
  { k: 'inv',   l: '💰 외국인 수급',     one: 'brief-investor-buy', krOnly: true },
  { k: 'candle',l: '🕯️ 캔들 패턴',       us: 'brief-pattern-us-bullish', kr: 'brief-pattern-kr-bullish' },
  { k: 'rsi',   l: '📉 RSI 다이버전스',  us: 'brief-rsidiv-us-bullish',  kr: 'brief-rsidiv-kr-bullish' },
  { k: 'earn',  l: '📅 실적 임박',       one: 'brief-earnings-signals', usOnly: true },
];
function _brCardOf(id) { const e = document.getElementById(id); return e ? e.closest('.brief-card') : null; }
function _brTidyScanner(panel) {
  const sig = document.getElementById('brief-signal-panel');
  if (!panel || !sig || panel.querySelector('.br-scan-chips')) return;
  ['brief-signals-us-buy', 'brief-signals-kr-buy', 'brief-stories', 'brief-reports', 'brief-eco-cal-body']
    .forEach(id => { const c = _brCardOf(id); if (c) c.style.display = 'none'; });
  const head = (t, sub) => { const h = document.createElement('div'); h.className = 'br-scan-h'; h.innerHTML = `<b>${t}</b>${sub ? `<span>${sub}</span>` : ''}`; return h; };
  sig.before(head('🎯 오늘 신호', '자동 신호 · 참고용, 투자 조언 아님'));
  const mood = document.createElement('div'); mood.className = 'br-scan-mood';
  [document.querySelector('#br-scanner-panel .brief-mood-card'), document.querySelector('#br-scanner-panel .brief-fg-card'), _brCardOf('brief-tickers')]
    .forEach(c => c && mood.appendChild(c));
  const mh = head('🌡 시장 분위기');
  sig.after(mh); mh.after(mood);
  const sh = head('🔎 스캐너', '하나씩 골라 보기 · 5줄 + 더 보기');
  const chips = document.createElement('div'); chips.className = 'br-scan-chips';
  chips.innerHTML = _BR_SCAN.map(g => `<button type="button" data-k="${g.k}">${g.l}</button>`).join('')
    + '<span class="br-scan-mk"><button type="button" data-m="kr">🇰🇷 국내</button><button type="button" data-m="us">🇺🇸 미국</button></span>';
  const box = document.createElement('div'); box.className = 'br-scan-box';
  mood.after(sh); sh.after(chips); chips.after(box);
  _BR_SCAN.forEach(g => ['us', 'kr', 'one'].forEach(m => { const c = g[m] && _brCardOf(g[m]); if (c) { c.dataset.scan = g.k + ':' + m; box.appendChild(c); } }));
  box.querySelectorAll('.brief-signals-list').forEach(l => {
    const b = document.createElement('button'); b.type = 'button'; b.className = 'br-more'; b.textContent = '더 보기 ▾';
    b.onclick = () => { const o = l.classList.toggle('br-open'); b.textContent = o ? '접기 ▴' : '더 보기 ▾'; };
    l.after(b);
  });
  let st = {}; try { st = JSON.parse(localStorage.getItem('brScan') || '{}'); } catch (e) {}
  const show = () => {
    const g = _BR_SCAN.find(x => x.k === st.k) || _BR_SCAN[0];
    let m = st.m === 'us' ? 'us' : 'kr';
    if (g.krOnly) m = 'kr'; if (g.usOnly) m = 'us';
    chips.querySelectorAll('[data-k]').forEach(b => b.classList.toggle('on', b.dataset.k === g.k));
    chips.querySelectorAll('[data-m]').forEach(b => { b.classList.toggle('on', b.dataset.m === m); b.disabled = !!(g.one); });
    box.querySelectorAll('[data-scan]').forEach(c => { c.hidden = c.dataset.scan !== (g.one ? g.k + ':one' : g.k + ':' + m); });
  };
  chips.addEventListener('click', e => {
    const b = e.target.closest('button'); if (!b || b.disabled) return;
    if (b.dataset.k) st.k = b.dataset.k; if (b.dataset.m) st.m = b.dataset.m;
    try { localStorage.setItem('brScan', JSON.stringify(st)); } catch (er) {}
    show();
  });
  show();
}

function _brSwitchSubtab(sub) {
  _bf.subtab = sub;
  document.querySelectorAll('[data-brief-subtab]').forEach(b => {
    b.classList.toggle('active', b.dataset.briefSubtab === sub);
  });
  const nowP = document.getElementById('br-now-panel');
  const scnP = document.getElementById('br-scanner-panel');
  if (nowP) nowP.style.display = sub === 'overview' ? '' : 'none';
  if (scnP) scnP.style.display = sub === 'signals' ? '' : 'none';
  if (sub === 'overview') {
    if (_bf.semiNewsTargets) _brScheduleSemiNews(_bf.semiNewsTargets);
    _brPumpAtrQueue();
  }
  if (sub === 'signals' && !_bf.scannerLoaded) {
    _bf.scannerLoaded = true;
    _brLoadScannerTab();
  }
}

function _brBindLegacyControls() {
  document.querySelectorAll('.brief-period-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.brief-period-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      _briefPeriod = btn.dataset.period;
      loadBrief();
    });
  });
  ['us', 'kr'].forEach(market => {
    const cb = document.getElementById(`brief-hide-weak-sell-${market}`);
    if (cb) cb.addEventListener('change', () => {
      _hideWeakSell[market] = cb.checked;
      renderDailySignals(market, _lastDailySignals[market]);
    });
  });
}

function _brLoadScannerTab() {
  loadBrief();
  loadBriefFearGreed();
  loadEconomicCalendar('brief-eco-cal-body');
  if (_bf.dailySig) {
    _lastDailySignals.us = _bf.dailySig.us;
    _lastDailySignals.kr = _bf.dailySig.kr;
    renderDailySignals('us', _bf.dailySig.us);
    renderDailySignals('kr', _bf.dailySig.kr);
    _renderHeldTop();
    const inv = _bf.dailySig.kr_investor_leaders || {};
    _renderInvestorList('brief-investor-buy',  inv.buy,  15);
    _renderInvestorList('brief-investor-sell', inv.sell, 15);
  } else {
    loadDailySignals();
  }
  load52wMovers();
  loadEarningsSignals();
  loadVolumeSurges();
  loadCandlePatterns();
  loadRsiDivergence();
  loadVoiceBriefing();
}

// ── 데이터 로드 (빠른 시세 + 느린 공시/신호/일정) ──────────────────────────────
async function _brLoadAll(first) {
  await Promise.all([_brLoadFast(), _brLoadSlow()]);
  if (first && typeof _rtSubscribe === 'function') _rtSubscribe();
}

async function _brLoadFast() {
  const [indices, us, kr, members] = await Promise.all([
    api('/api/indices').catch(() => _bf.indices),
    (window._scStocks && window._scStocks.length >= 200 ? Promise.resolve(window._scStocks) : api('/api/stocks').catch(() => _bf.usStocks)),
    (window._krStocks && window._krStocks.length ? Promise.resolve(window._krStocks) : api('/api/kr-stocks').catch(() => _bf.krStocks)),
    (_bf.nasdaq100 && _bf.nasdaq100.length ? Promise.resolve(null) : api('/api/index-members').catch(() => null)),
  ]);
  if (Array.isArray(indices) && indices.length) _brUpdateIndices(indices);
  if (Array.isArray(us) && us.length) { _bf.usStocks = us; if (!window._scStocks || !window._scStocks.length) window._scStocks = us; }
  if (Array.isArray(kr) && kr.length) { _bf.krStocks = kr; if (!window._krStocks || !window._krStocks.length) window._krStocks = kr; }
  if (members && Array.isArray(members.nasdaq100) && members.nasdaq100.length) _bf.nasdaq100 = members.nasdaq100;
  _bf.lastUpdateAt = Date.now();
  _brRenderNow();
}

async function _brLoadSlow() {
  const [dart, krDisc, digest, cond, sig, earnSoon, eco, reports, paper] = await Promise.all([
    api('/api/dart-feed?days=2').catch(() => _bf.dart),
    api('/api/kr-disclosures').catch(() => _bf.krDisc),
    api('/api/report-digest').catch(() => _bf.digest),
    api('/api/cond-search').catch(() => _bf.cond),
    api('/api/daily-signals').catch(() => _bf.dailySig),
    (window._earnSoon && Object.keys(window._earnSoon).length ? Promise.resolve(window._earnSoon) : api('/api/earnings-soon').catch(() => _bf.earnSoon)),
    api('/api/economic-calendar?days=10').catch(() => _bf.eco),
    api('/api/daily-report').catch(() => _bf.reports),
    (document.body.classList.contains('sv-guest') ? Promise.resolve(null) : api('/api/paper/state').catch(() => _bf.paper)),
  ]);
  if (Array.isArray(dart)) _bf.dart = dart;
  if (Array.isArray(krDisc)) _bf.krDisc = krDisc;
  if (digest && typeof digest === 'object') _bf.digest = digest;
  if (cond && typeof cond === 'object') _bf.cond = cond;
  if (sig && typeof sig === 'object') _bf.dailySig = sig;
  if (earnSoon && typeof earnSoon === 'object') _bf.earnSoon = earnSoon;
  if (Array.isArray(eco)) _bf.eco = eco;
  if (Array.isArray(reports)) _bf.reports = reports;
  if (paper && typeof paper === 'object') _bf.paper = paper;
  _bf.lastUpdateAt = Date.now();
  _brRenderNow();
}

// ── 실시간 훅 (main.js에서 호출) ──────────────────────────────────────────────
function _brUpdateIndices(indices) {
  const flashes = {};
  (indices || []).forEach(x => {
    const prev = _bf.prevIdx[x.name];
    if (prev && (prev.value !== x.value || prev.pct !== x.change_pct)) {
      flashes[x.name] = (x.value > prev.value) ? 'up' : (x.value < prev.value) ? 'down' : 'neu';
    }
    _bf.prevIdx[x.name] = { value: x.value, pct: x.change_pct };
  });
  _bf.indices = indices;
  _bf.flashIdx = flashes;
}

function briefOnIndices(indices) {
  if (!Array.isArray(indices) || !indices.length) return;
  _brUpdateIndices(indices);
  _bf.lastUpdateAt = Date.now();
  if (_briefInited && _bf.subtab === 'overview') _brRenderNow();
}

function briefOnRealtimeQuotes(quotes) {
  if (!quotes || !Object.keys(quotes).length) return;
  const flashes = {};
  const applyList = (list) => {
    (list || []).forEach(s => {
      const q = quotes[s.ticker];
      if (!q) return;
      const oldP = s.price;
      Object.assign(s, q);
      if (oldP != null && s.price != null && oldP !== s.price) {
        flashes[s.ticker] = s.price > oldP ? 'up' : 'down';
      }
    });
  };
  applyList(_bf.usStocks);
  applyList(_bf.krStocks);
  _bf.flashTickers = flashes;
  _bf.lastUpdateAt = Date.now();
  if (_briefInited && _bf.subtab === 'overview') _brRenderNow();
}

async function briefRefreshLive(usStocks, krStocks) {
  // stocks_update, kr_stocks_update, 또는 소켓 끊김 30초 폴링에서 호출
  const flashes = {};
  const diffTrack = (arr) => {
    (arr || []).forEach(s => {
      const prev = _bf.prevPrice[s.ticker];
      if (prev && prev.price != null && s.price != null && prev.price !== s.price) {
        flashes[s.ticker] = s.price > prev.price ? 'up' : 'down';
      }
      _bf.prevPrice[s.ticker] = { price: s.price, pct: s.change_pct };
    });
  };
  if (Array.isArray(usStocks) && usStocks.length) {
    diffTrack(usStocks);
    _bf.usStocks = usStocks;
  }
  if (Array.isArray(krStocks) && krStocks.length) {
    diffTrack(krStocks);
    _bf.krStocks = krStocks;
  } else if (!krStocks && _bf.liveMode === 'poll') {
    // 폴링 모드에서는 국내 시세·지수도 함께 갱신
    const [kr, idx] = await Promise.all([
      api('/api/kr-stocks').catch(() => null),
      api('/api/indices').catch(() => null),
    ]);
    if (Array.isArray(kr) && kr.length) { diffTrack(kr); _bf.krStocks = kr; window._krStocks = kr; }
    if (Array.isArray(idx) && idx.length) _brUpdateIndices(idx);
  }
  _bf.flashTickers = flashes;
  _bf.lastUpdateAt = Date.now();
  if (_briefInited && _bf.subtab === 'overview') _brRenderNow();
}

function briefOnSocketStatus(connected) {
  const next = connected ? 'ws' : 'poll';
  if (_bf.liveMode !== next) {
    _bf.liveMode = next;
    console.info(`[Brief] 실시간 상태 전환: ${connected ? 'WebSocket 실시간' : '연결 끊김 → 30초 폴링'}`);
  }
  const pill = document.getElementById('br-live-pill');
  if (pill) {
    pill.className = 'br-live-pill ' + (connected ? '' : 'poll');
    pill.innerHTML = `<span class="br-live-dot"></span>${connected ? '실시간 연결' : '30초 폴링'}`;
  }
}

function refreshBriefNow() {
  if (!_briefInited) return;
  _brRenderNow();
  if (typeof _rtSubscribe === 'function') _rtSubscribe();
}

async function briefOnDartUpdate() {
  if (!_briefInited) return;
  try {
    const dart = await api('/api/dart-feed?days=2');
    if (Array.isArray(dart)) { _bf.dart = dart; _bf.lastUpdateAt = Date.now(); _brRenderNow(); }
  } catch {}
}

function briefRtTickers() {
  const out = [];
  const pos = (_bf.paper && _bf.paper.positions) || [];
  pos.forEach(p => {
    const s = _bf.krStocks.find(x => x.code === p.code);
    if (s && s.ticker) out.push(s.ticker);
  });
  const hasMy = (typeof WL !== 'undefined' && WL.load().length > 0) || (typeof PT !== 'undefined' && PT.tickers().length > 0) || out.length > 0;
  if (!hasMy) {
    return _brMarketPhase().key === 'us_open'
      ? _brTopUsTickers(6)
      : [..._BR_FALLBACK_KR, ..._BR_FALLBACK_US];
  }
  return out;
}

// ── 시간대 판단 (장 전 / 국내 장중 / 장 마감 / 미국 장중) ──────────────────────
function _brMarketPhase() {
  const now = new Date();
  const kst = new Date(now.toLocaleString('en-US', { timeZone: 'Asia/Seoul' }));
  const et  = new Date(now.toLocaleString('en-US', { timeZone: 'America/New_York' }));
  const kDay = kst.getDay(), kMin = kst.getHours() * 60 + kst.getMinutes();
  const eDay = et.getDay(),  eMin = et.getHours() * 60 + et.getMinutes();

  const usOpen = (eDay >= 1 && eDay <= 5) && (eMin >= 9 * 60 + 30 && eMin < 16 * 60);
  if (usOpen) {
    return {
      key: 'us_open', label: '🌙 미국 장중',
      hint: '지금 열리는 미국 종목 중심 · 국내는 오늘 결과',
      idxKeys: ['S&P 500', 'NASDAQ', 'USD/KRW', 'KOSPI'],
      preferMarket: 'us',
      activeMarket: 'us',
      primaryMarket: 'us',
      closedMarket: 'kr',
      closedLabel: '오늘 국내 결과',
    };
  }
  if (kDay === 0 || kDay === 6) {
    return {
      key: 'weekend', label: '📅 휴장 (주말)',
      hint: '최근 마감 기준 내 종목 정리 · 다음 일정',
      idxKeys: ['KOSPI', 'KOSDAQ', 'S&P 500', 'USD/KRW'],
      preferMarket: 'all',
      activeMarket: null,
      primaryMarket: 'all',
      closedMarket: null,
      closedLabel: '',
    };
  }
  if (kMin >= 7 * 60 && kMin < 9 * 60) {
    return {
      key: 'pre_kr', label: '🌅 국내 장 전',
      hint: '간밤 미국장 → 내 종목 영향 · 오늘 일정 체크',
      idxKeys: ['S&P 500', 'NASDAQ', 'PHLX Semi', 'USD/KRW'],
      preferMarket: 'us',
      activeMarket: null,
      primaryMarket: 'us',
      closedMarket: 'kr',
      closedLabel: '전일 국내 결과',
    };
  }
  if (kMin >= 9 * 60 && kMin < 15 * 60 + 30) {
    return {
      key: 'kr_open', label: '🔴 국내 장중',
      hint: '실시간 국내 내 종목 시세 + 조건검색 신호',
      idxKeys: ['KOSPI', 'KOSDAQ', 'USD/KRW', 'US Tech 100'],
      preferMarket: 'kr',
      activeMarket: 'kr',
      primaryMarket: 'kr',
      closedMarket: 'us',
      closedLabel: '간밤 미국 결과',
    };
  }
  return {
    key: 'kr_after', label: '🏁 장 마감',
    hint: '오늘 국내 마감 결과 · 시간외·미국 선물 체크',
    idxKeys: ['KOSPI', 'KOSDAQ', 'USD/KRW', 'US Tech 100'],
    preferMarket: 'kr',
    activeMarket: null,
    primaryMarket: 'kr',
    closedMarket: 'us',
    closedLabel: '간밤 미국 결과',
  };
}

// ── 내 종목 + 데이터 결합 및 점수 엔진 ─────────────────────────────────────────
function _brStockLookup() {
  const byTicker = new Map();
  const byCode = new Map();
  const byName = new Map();
  (_bf.krStocks || []).forEach(s => {
    byTicker.set(s.ticker, { ...s, _isKr: true });
    if (s.code) byCode.set(s.code, s.ticker);
    if (s.name) byName.set(s.name, s.ticker);
  });
  (_bf.usStocks || []).forEach(s => {
    byTicker.set(s.ticker, { ...s, _isKr: false });
  });
  return { byTicker, byCode, byName };
}

function _brCollectStocks(lk, phase) {
  const map = new Map(); // ticker -> { ticker, roles: Set, mainRole }
  const add = (tk, role) => {
    if (!tk) return;
    if (!map.has(tk)) map.set(tk, { ticker: tk, roles: new Set() });
    map.get(tk).roles.add(role);
  };
  if (typeof PT !== 'undefined') PT.tickers().forEach(t => add(t, '보유'));
  const pos = (_bf.paper && _bf.paper.positions) || [];
  pos.forEach(p => {
    const tk = lk.byCode.get(p.code) || (p.code ? p.code + '.KS' : '');
    if (tk) add(tk, '모의');
  });
  if (typeof WL !== 'undefined') WL.load().forEach(t => add(t, '관심'));

  let isDemo = false;
  if (map.size === 0) {
    isDemo = true;
    if (phase && phase.key === 'us_open') {
      // 미국 장중 빈 상태: 미국 시총 상위 대표 종목
      const usTop = _brTopUsTickers(6).filter(t => lk.byTicker.has(t));
      if (usTop.length) usTop.forEach(t => add(t, '대표'));
      else (_bf.usStocks || []).slice(0, 6).forEach(s => add(s.ticker, '대표'));
    } else {
      const fb = [..._BR_FALLBACK_KR, ..._BR_FALLBACK_US].filter(t => lk.byTicker.has(t));
      if (fb.length) fb.forEach(t => add(t, '대표'));
      else {
        (_bf.krStocks || []).slice(0, 4).forEach(s => add(s.ticker, '대표'));
        (_bf.usStocks || []).slice(0, 4).forEach(s => add(s.ticker, '대표'));
      }
    }
  }

  const items = [];
  for (const [tk, info] of map.entries()) {
    const s = lk.byTicker.get(tk);
    if (!s) continue;
    const mainRole = info.roles.has('보유') ? '보유' : info.roles.has('모의') ? '모의' : info.roles.has('관심') ? '관심' : '대표';
    items.push({ ...s, _roles: [...info.roles], _role: mainRole });
  }
  return { items, isDemo };
}

function _brBuildEventMaps(lk) {
  const dartByTk = new Map();
  (_bf.dart || []).forEach(d => {
    if (!d.tk) return;
    if (!dartByTk.has(d.tk)) dartByTk.set(d.tk, []);
    dartByTk.get(d.tk).push(d);
  });

  const krDiscByTk = new Map();
  (_bf.krDisc || []).forEach(d => {
    const tk = lk.byName.get(d.company || d.type || '');
    if (!tk) return;
    if (!krDiscByTk.has(tk)) krDiscByTk.set(tk, []);
    krDiscByTk.get(tk).push(d);
  });

  const digestByTk = new Map();
  ((_bf.digest && _bf.digest.rows) || []).forEach(r => {
    if (!r.ticker) return;
    if (!digestByTk.has(r.ticker)) digestByTk.set(r.ticker, []);
    digestByTk.get(r.ticker).push(r);
  });

  // 수급 (외국인 순매수/순매도 상위)
  const flowByTk = new Map();
  const inv = (_bf.dailySig && _bf.dailySig.kr_investor_leaders) || {};
  (inv.buy || []).forEach((s, i) => flowByTk.set(s.ticker, { side: 'buy', rank: i + 1, net: s.foreign_net }));
  (inv.sell || []).forEach((s, i) => flowByTk.set(s.ticker, { side: 'sell', rank: i + 1, net: s.foreign_net }));

  // 조건검색 신호
  const condByTk = new Map();
  const allCondHits = [];
  if (_bf.cond && Array.isArray(_bf.cond.presets)) {
    const resMap = _bf.cond.results || {};
    const lastMap = _bf.cond.last_day || {};
    _bf.cond.presets.forEach(p => {
      const r = resMap[p.id];
      const hits = (r && r.hits && r.hits.length) ? r.hits : (lastMap[p.id] && lastMap[p.id].hits) || [];
      const isLive = !!(r && r.hits && r.hits.length);
      hits.forEach(h => {
        const tk = h.ticker || lk.byCode.get(h.code) || (h.code ? h.code + '.KS' : '');
        const entry = { presetId: p.id, preset: p.alias || p.title, kind: p.kind, ticker: tk, name: h.name, chg: h.chg, hm: h.first_hm, isLive };
        allCondHits.push(entry);
        if (tk) {
          if (!condByTk.has(tk)) condByTk.set(tk, []);
          condByTk.get(tk).push(entry);
        }
      });
    });
  }

  // 일봉 기술적 신호 (매수/매도, 거래량, 캔들, RSI)
  const techByTk = new Map();
  const addTech = (tk, tag, dir) => {
    if (!tk) return;
    if (!techByTk.has(tk)) techByTk.set(tk, []);
    techByTk.get(tk).push({ tag, dir });
  };
  const ds = _bf.dailySig || {};
  ['us', 'kr'].forEach(mk => {
    ((ds[mk] && ds[mk].buy) || []).forEach(s => addTech(s.ticker, `${s.term || ''} 매수신호`.trim(), 'up'));
    ((ds[mk] && ds[mk].sell) || []).forEach(s => addTech(s.ticker, `${s.term || ''} 매도신호`.trim(), 'down'));
    ((ds.volume_surges && ds.volume_surges[mk]) || []).forEach(s => addTech(s.ticker, `거래량 ×${s.volume_ratio}`, 'up'));
    ((ds.candle_patterns && ds.candle_patterns[mk] && ds.candle_patterns[mk].bullish) || []).forEach(s => addTech(s.ticker, koPattern(s.pattern), 'up'));
    ((ds.candle_patterns && ds.candle_patterns[mk] && ds.candle_patterns[mk].bearish) || []).forEach(s => addTech(s.ticker, koPattern(s.pattern), 'down'));
    ((ds.rsi_divergences && ds.rsi_divergences[mk] && ds.rsi_divergences[mk].bullish) || []).forEach(s => addTech(s.ticker, 'RSI 상승 다이버전스', 'up'));
    ((ds.rsi_divergences && ds.rsi_divergences[mk] && ds.rsi_divergences[mk].bearish) || []).forEach(s => addTech(s.ticker, 'RSI 하락 다이버전스', 'down'));
  });

  return { dartByTk, krDiscByTk, digestByTk, flowByTk, condByTk, techByTk, allCondHits };
}

// ── 최근 14일 실제 ATR(%) 계산·당일 캐시(BRA)·비동기 조회 (동시 3개 이하, 최대 40종목) ──
function _brReadAtrStorageRaw() {
  for (const st of [() => localStorage.getItem(_BRA_KEY), () => sessionStorage.getItem(_BRA_KEY)]) {
    try {
      const s = st();
      if (s) {
        const parsed = JSON.parse(s);
        if (parsed && typeof parsed === 'object') return parsed;
      }
    } catch {}
  }
  return null;
}

function _brWriteAtrStorage(day, mapObj) {
  const payload = JSON.stringify({ day, map: mapObj });
  try { localStorage.setItem(_BRA_KEY, payload); } catch {}
  try { sessionStorage.setItem(_BRA_KEY, payload); } catch {}
}

function _brEnsureAtrDay() {
  const today = _brTodayKey();
  if (_bf.atrDay === today) return today;
  _bf.atrDay = today;
  _bf.atrCache.clear();
  _bf.atrQueue = [];
  const stored = _brReadAtrStorageRaw();
  if (stored && stored.day === today && stored.map && typeof stored.map === 'object') {
    Object.entries(stored.map).forEach(([tk, v]) => {
      if (v && isFinite(Number(v.atr)) && Number(v.atr) > 0) {
        _bf.atrCache.set(tk, {
          ok: true,
          rawAtr: Number(v.atr),
          lastDate: String(v.last || ''),
          close: Number(v.close || 0),
        });
      }
    });
  } else if (stored && stored.day && stored.day !== today) {
    // 날짜가 바뀌면 이전 날 캐시 비우기
    _brWriteAtrStorage(today, {});
  }
  return today;
}

function _brPersistAtrOk(ticker, entry) {
  const today = _brEnsureAtrDay();
  const mapObj = {};
  _bf.atrCache.forEach((v, k) => {
    if (v && v.ok && isFinite(v.rawAtr) && v.rawAtr > 0) {
      mapObj[k] = {
        atr: Number(v.rawAtr.toFixed(4)),
        last: v.lastDate || '',
        close: v.close || 0,
      };
    }
  });
  if (entry && entry.ok) {
    mapObj[ticker] = {
      atr: Number(entry.rawAtr.toFixed(4)),
      last: entry.lastDate || '',
      close: entry.close || 0,
    };
  }
  _brWriteAtrStorage(today, mapObj);
}

function _brComputeAtr14Pct(bars) {
  if (!Array.isArray(bars) || bars.length < 15) return null;
  if (bars.some(b => b && b._dummy)) return null;
  const byTime = new Map();
  for (const b of bars) {
    if (!b || b._dummy) continue;
    const t = String(b.time || '');
    const hi = Number(b.high);
    const lo = Number(b.low);
    const cl = Number(b.close);
    if (!t || !isFinite(hi) || !isFinite(lo) || !isFinite(cl) || cl <= 0 || hi <= 0 || lo <= 0 || hi < lo) continue;
    byTime.set(t, { time: t, high: hi, low: lo, close: cl });
  }
  const sorted = [...byTime.values()].sort((a, b) => a.time.localeCompare(b.time));
  if (sorted.length < 15) return null;
  const rec = sorted.slice(-15);
  let trSum = 0;
  for (let i = 1; i < 15; i++) {
    const cur = rec[i];
    const prevClose = rec[i - 1].close;
    const tr = Math.max(
      cur.high - cur.low,
      Math.abs(cur.high - prevClose),
      Math.abs(cur.low - prevClose)
    );
    if (!isFinite(tr) || tr < 0) return null;
    trSum += tr;
  }
  const atr = trSum / 14;
  const lastClose = rec[14].close;
  const atrPct = (atr / lastClose) * 100;
  if (!isFinite(atrPct) || atrPct <= 0) return null;
  return { atrPct, atr, lastClose, lastDate: rec[14].time };
}

function _brCanFetchAtr() {
  if (typeof _currentView !== 'undefined' && _currentView !== 'brief') return false;
  if (_bf.subtab !== 'overview') return false;
  if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return false;
  const view = document.getElementById('view-brief');
  if (!view || view.offsetParent === null) return false;
  return true;
}

function _brRequestAtrRerender(immediate) {
  if (_bf.atrRerenderTimer) {
    clearTimeout(_bf.atrRerenderTimer);
    _bf.atrRerenderTimer = null;
  }
  const run = () => {
    if (_briefInited && _bf.subtab === 'overview') _brRenderNow();
  };
  if (immediate) run();
  else _bf.atrRerenderTimer = setTimeout(run, 160);
}

function _brScheduleAtr(items) {
  _brEnsureAtrDay();
  if (!Array.isArray(items) || !items.length) return;
  if (!_brCanFetchAtr()) return;
  const targets = items.slice(0, _BR_ATR_MAX_STOCKS);
  for (const s of targets) {
    const tk = s && s.ticker;
    if (!tk) continue;
    if (_bf.atrCache.has(tk) || _bf.atrInflight.has(tk)) continue;
    if (_bf.atrQueue.includes(tk)) continue;
    _bf.atrQueue.push(tk);
  }
  _brPumpAtrQueue();
}

function _brPumpAtrQueue() {
  if (!_brCanFetchAtr()) return;
  while (_bf.atrActive < _BR_ATR_CONC && _bf.atrQueue.length) {
    const tk = _bf.atrQueue.shift();
    if (!tk || _bf.atrCache.has(tk) || _bf.atrInflight.has(tk)) continue;
    _bf.atrActive++;
    _bf.atrInflight.add(tk);
    _brFetchAtrTask(tk).finally(() => {
      _bf.atrActive = Math.max(0, _bf.atrActive - 1);
      _bf.atrInflight.delete(tk);
      const drained = (_bf.atrActive === 0 && _bf.atrQueue.length === 0);
      _brRequestAtrRerender(drained);
      _brPumpAtrQueue();
    });
  }
}

async function _brFetchAtrTask(ticker) {
  try {
    const enc = typeof encTk === 'function' ? encTk(ticker) : encodeURIComponent(String(ticker).replace(/\//g, '-'));
    const bars = await api(`/api/chart/${enc}?interval=1d&period=1y`);
    const res = _brComputeAtr14Pct(bars);
    if (res) {
      const ent = { ok: true, rawAtr: res.atrPct, lastDate: res.lastDate, close: res.lastClose };
      _bf.atrCache.set(ticker, ent);
      _brPersistAtrOk(ticker, ent);
    } else {
      _bf.atrCache.set(ticker, { ok: false, reason: 'insufficient_bars' });
    }
  } catch {
    _bf.atrCache.set(ticker, { ok: false, reason: 'fetch_error' });
  }
}

// 52주 고저 기반 어림 변동폭(%) — 일봉 부족·실패 시 폴백
function _brCalc52wEstVol(s) {
  const rangePct = (s && s.week52_high && s.week52_low && s.price > 0)
    ? ((s.week52_high - s.week52_low) / s.price) * 100 : 35;
  return Math.max(_BR_EST_MIN, Math.min(_BR_EST_MAX, rangePct / 14));
}

// 종목 평소 일평균 변동폭(%) — 최근 14일 실제 ATR(%) 우선, 실패·부족 시 52주 어림으로 대체
function _brCalcEstVolInfo(s) {
  _brEnsureAtrDay();
  const tk = s && s.ticker;
  const ent = tk ? _bf.atrCache.get(tk) : null;
  if (ent && ent.ok && isFinite(ent.rawAtr) && ent.rawAtr > 0) {
    const rawVol = ent.rawAtr;
    const estVol = Math.max(_BR_ATR_MIN, Math.min(_BR_ATR_MAX, rawVol));
    const clamped = Math.abs(estVol - rawVol) > 0.005;
    return { estVol, rawVol, isAtr: true, isEst: false, clamped, lastDate: ent.lastDate || '' };
  }
  const estVol = _brCalc52wEstVol(s);
  const loading = !!(tk && (_bf.atrInflight.has(tk) || _bf.atrQueue.includes(tk)));
  return { estVol, rawVol: estVol, isAtr: false, isEst: true, clamped: false, loading, lastDate: '' };
}

function _brCalcEstVol(s) {
  return _brCalcEstVolInfo(s).estVol;
}

function _brCalcRelMove(s) {
  const absPct = Math.abs(Number((s && s.change_pct) || 0));
  const info = _brCalcEstVolInfo(s);
  return { ...info, relMove: info.estVol > 0 ? absPct / info.estVol : 0 };
}

function _brVolTooltip(volInfo, relMove, dayWord = '오늘') {
  if (!volInfo) return '';
  if (volInfo.isAtr) {
    const clampNote = volInfo.clamped ? ` (배수·경보 판정 기준 ${volInfo.estVol.toFixed(1)}% 적용)` : '';
    return `평소 하루 ±${volInfo.rawVol.toFixed(1)}% (최근 14일 ATR ${volInfo.rawVol.toFixed(2)}%) · ${dayWord} ${relMove.toFixed(1)}배${clampNote}`;
  }
  const why = volInfo.loading
    ? '최근 14일 일봉을 불러오는 중이라 잠시 52주 고저 어림값을 표시해요 (어림)'
    : '일봉 부족 또는 조회 실패로 52주 고저 기준 어림값을 쓰고 있어요 (어림)';
  return `평소 하루 약 ±${volInfo.estVol.toFixed(1)}% (어림) · ${dayWord} ${relMove.toFixed(1)}배 — ${why}`;
}

function _brAnalyzeStocks(items, ev, phase) {
  const alerts = [];
  const analyzed = items.map(s => {
    const pct = Number(s.change_pct || 0);
    const absPct = Math.abs(pct);
    const market = s._isKr ? 'kr' : 'us';
    // 지금 열린 시장 여부 (장중 시간대엔 열린 시장 종목만 「지금 움직임」 점수 반영)
    const isLiveMarket = phase.activeMarket ? (phase.activeMarket === market) : true;
    const isPrimaryMarket = phase.primaryMarket === 'all' || phase.primaryMarket === market;

    // 평소 일평균 변동폭 (최근 14일 실제 ATR% 우선, 부족·실패 시 52주 어림)
    const volInfo = _brCalcRelMove(s);
    const { estVol, relMove } = volInfo;
    const volTip = _brVolTooltip(volInfo, relMove, isLiveMarket ? '오늘' : '최근');

    let score = 0;
    const reasons = [];   // { label, cls, plain, tip?, isFlow? }
    const icons = [];     // { ico, tip }
    let hasAlert = false;
    const addIco = (ico, tip) => {
      const ex = icons.find(x => x.ico === ico);
      if (ex) ex.tip += ' / ' + tip;
      else icons.push({ ico, tip });
    };

    // 1) 지금 움직임 (열린 시장 종목만 점수·급락 경보 반영, 닫힌 시장은 0점)
    if (isLiveMarket) {
      const moveRatioLbl = `평소 ${estVol.toFixed(1)}% → 오늘 ${relMove.toFixed(1)}배`;
      if (relMove >= 2.0 || absPct >= 5.0) {
        score += Math.min(35, 18 + Math.round(relMove * 5));
        const lbl = pct >= 0 ? `큰 상승 · ${moveRatioLbl}` : `큰 하락 · ${moveRatioLbl}`;
        reasons.push({
          label: lbl,
          cls: pct >= 0 ? 'br-b-up' : 'br-b-down',
          plain: pct >= 0 ? '평소보다 크게 올랐어요' : '평소보다 크게 떨어졌어요',
          tip: volTip,
        });
        if (pct <= -5.0 || (pct <= -4.0 && relMove >= 2.4)) {
          hasAlert = true;
          alerts.push({
            id: `drop:${s.ticker}`,
            kind: '급락',
            ticker: s.ticker,
            name: _brDispName(s),
            role: s._role,
            text: `${_brDispName(s)}(${s._role}) ${pct.toFixed(2)}% 급락 · 평소 ${estVol.toFixed(1)}% → 오늘 ${relMove.toFixed(1)}배${volInfo.isEst ? ' (어림)' : ''}`,
          });
        }
      } else if (absPct >= 2.5 || relMove >= 1.3) {
        score += Math.min(18, Math.round(Math.max(absPct * 3.5, relMove * 9)));
        reasons.push({
          label: `${pct >= 0 ? '강세' : '약세'} · ${moveRatioLbl}`,
          cls: pct >= 0 ? 'br-b-up' : 'br-b-down',
          plain: pct >= 0 ? '오름세가 두드러졌어요' : '내림세가 두드러졌어요',
          tip: volTip,
          isFlow: true,
        });
      } else {
        score += absPct * 1.8;
      }
    }

    // 2) 오늘 공시 · 증권사 목표가 변경 (종속회사·자회사 공시는 악재·경보 제외)
    const darts = ev.dartByTk.get(s.ticker) || [];
    const kdiscs = ev.krDiscByTk.get(s.ticker) || [];
    const digs = ev.digestByTk.get(s.ticker) || [];
    const negDart = darts.find(d => _brIsNegDisc(d, true));
    const negKrx  = kdiscs.find(d => _brIsNegDisc(d, false));
    if (negDart || negKrx) {
      score += 30;
      hasAlert = true;
      const ttl = (negDart || negKrx).title;
      reasons.push({ label: '악재 DART 공시', cls: 'br-b-red', plain: '주의해야 할 회사 발표가 올라왔어요' });
      addIco('🔔', `악재 공시: ${ttl}`);
      alerts.push({
        id: `disc:${s.ticker}:${ttl.slice(0, 20)}`,
        kind: '악재 공시',
        ticker: s.ticker,
        name: _brDispName(s),
        role: s._role,
        text: `${_brDispName(s)}(${s._role}) 공시 — ${ttl.slice(0, 48)}`,
      });
    } else if (darts.length || kdiscs.length) {
      const directD = darts.find(d => !_BR_SUB_KW.test(d.title || '')) || kdiscs.find(d => !_BR_SUB_KW.test(d.title || ''));
      const topD = directD || darts[0] || kdiscs[0];
      const ttl = String(topD.title || '');
      const isSub = _BR_SUB_KW.test(ttl);
      const isPos = !isSub && topD.tone === 'pos';
      score += isSub ? 8 : 18;
      const easyDisc = isSub ? '종속·자회사 관련 공시가 올라왔어요'
        : isPos ? '좋은 회사 소식이 발표됐어요'
        : /(임원|주요주주|최대주주|주식등의대량보유)/.test(ttl) ? '주요 주주 지분 변동 소식이 올라왔어요'
        : '새 회사 공식 발표가 올라왔어요';
      reasons.push({ label: isPos ? '호재 공시' : '최근 공시', cls: isPos ? 'br-b-ok' : 'br-b-pv', plain: easyDisc });
      addIco('🔔', `${isSub ? '자회사 공시' : '공시'}: ${ttl}`);
    }

    const tgtChg = digs.find(r => r.chg === 'up' || r.chg === 'down' || (r.opinion && r.prev_opinion && r.opinion !== r.prev_opinion));
    if (tgtChg) {
      score += 22;
      const up = tgtChg.chg === 'up';
      const lbl = tgtChg.chg === 'up' ? '목표주가 상향' : tgtChg.chg === 'down' ? '목표주가 하향' : '증권사 의견변경';
      reasons.push({ label: lbl, cls: up ? 'br-b-up' : 'br-b-down', plain: `증권사가 목표 가격을 ${up ? '올렸어요' : '낮췄어요'}` });
      addIco('🔔', `${tgtChg.broker}: ${lbl}`);
    } else if (digs.length) {
      score += 10;
      addIco('🔔', `오늘 증권사 리포트 ${digs.length}건`);
    }

    // 3) 수급 (외국인·기관 순위 진입)
    const fl = ev.flowByTk.get(s.ticker);
    if (fl) {
      score += 20;
      const lbl = fl.side === 'buy' ? `외국인 순매수 ${fl.rank}위` : `외국인 순매도 ${fl.rank}위`;
      reasons.push({ label: lbl, cls: fl.side === 'buy' ? 'br-b-up' : 'br-b-down', plain: fl.side === 'buy' ? '외국인 큰손이 많이 샀어요' : '외국인 큰손이 많이 팔았어요' });
      addIco('💰', lbl);
    }

    // 4) 2일 안 일정 (실적 발표)
    const earn = (_bf.earnSoon || {})[s.ticker];
    if (earn && earn.days <= 2) {
      score += 20;
      const dLbl = earn.days === 0 ? '오늘 실적 발표' : `D-${earn.days} 실적`;
      reasons.push({ label: dLbl, cls: 'br-b-warn', plain: earn.days === 0 ? '오늘 실적 발표가 예정돼 있어요' : `${earn.days}일 뒤 실적 발표가 있어요` });
      addIco('📅', `${earn.date} 실적 발표`);
    } else if (earn && earn.days <= 7) {
      addIco('📅', `D-${earn.days} (${earn.date}) 실적`);
    }

    // 5) 조건검색 신호 & 기술적 신호
    const conds = ev.condByTk.get(s.ticker) || [];
    const techs = ev.techByTk.get(s.ticker) || [];
    if (conds.length) {
      score += 20;
      reasons.push({ label: `조건검색: ${conds[0].preset}`, cls: 'br-b-ok', plain: `조건검색(${conds[0].preset})에 잡혔어요` });
      addIco('🎯', `조건검색: ${conds.map(c => c.preset).join(', ')}`);
    }
    if (techs.length) {
      score += 14;
      const t0 = techs[0];
      reasons.push({ label: t0.tag, cls: t0.dir === 'up' ? 'br-b-ok' : 'br-b-down', plain: t0.dir === 'up' ? '차트에서 오름 신호가 떴어요' : '차트에서 주의 신호가 떴어요' });
      addIco('🎯', techs.map(t => t.tag).join(', '));
    }

    if (hasAlert) icons.unshift({ ico: '⚠', tip: '급락 또는 악재 공시 경보' });

    // 보유/모의 가산 + 현재 장 시간대 시장 가산 (열린 시장 우선)
    if (s._role === '보유' || s._role === '모의') score += 5;
    if (phase.activeMarket) {
      if (isLiveMarket) score += 16;
    } else if (isPrimaryMarket && phase.primaryMarket !== 'all') {
      score += 6;
    }

    // 이유 한 줄 요약
    const whyParts = reasons.slice(0, 2).map(r => r.plain);
    const closedTag = !isLiveMarket && phase.closedLabel ? phase.closedLabel : '';
    const whyText = whyParts.length
      ? (closedTag ? `${closedTag} · ${whyParts.join(' · ')}` : whyParts.join(' · '))
      : closedTag
        ? `${closedTag} (${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%)`
        : `${s._role} 종목 중 변동폭(${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%)이 눈에 띄어 올라왔어요`;

    return {
      ...s, _pct: pct, _estVol: estVol, _relMove: relMove, _volInfo: volInfo, _volTip: volTip, _score: score,
      _reasons: reasons, _icons: icons, _why: whyText, _hasAlert: hasAlert,
      _isLiveMarket: isLiveMarket, _isPrimaryMarket: isPrimaryMarket,
    };
  });

  // 시장 경보 (사이드카/서킷브레이커/지수 급락)
  const mktDisc = (_bf.krDisc || []).find(d => _BR_MKT_KW.test(d.title || ''));
  if (mktDisc) {
    alerts.unshift({
      id: `mkt:${mktDisc.title.slice(0, 24)}`,
      kind: '시장 경보',
      ticker: '',
      name: '시장 전체',
      role: '시장',
      text: `시장 경보: ${mktDisc.title}`,
    });
  }
  ['KOSPI', 'KOSDAQ'].forEach(nm => {
    const idx = (_bf.indices || []).find(x => x.name === nm);
    if (idx && idx.change_pct <= -4.5) {
      alerts.unshift({
        id: `mkt_idx:${nm}`,
        kind: '시장 급락',
        ticker: '',
        name: nm,
        role: '시장',
        text: `${koIndex(nm)} ${idx.change_pct.toFixed(2)}% 급락 — 사이드카·변동성 주의`,
      });
    }
  });

  // 오늘 기록(BRL) 자동 축적
  let logged = false;
  alerts.forEach(a => {
    if (_brAppendLog('alert', a.ticker, a.name, a.text)) logged = true;
  });
  analyzed.forEach(s => {
    const nm = _brDispName(s);
    if (s._reasons.some(r => r.label.startsWith('조건검색'))) {
      const r = s._reasons.find(x => x.label.startsWith('조건검색'));
      if (_brAppendLog('signal', s.ticker, nm, `${nm} ${r.label} (${s._pct >= 0 ? '+' : ''}${s._pct.toFixed(2)}%)`)) logged = true;
    }
    if (s._isLiveMarket && Math.abs(s._pct) >= 5.0) {
      if (_brAppendLog('move', s.ticker, nm, `${nm} ${s._pct >= 0 ? '+' : ''}${s._pct.toFixed(2)}% 큰 움직임`)) logged = true;
    }
  });

  analyzed.sort((a, b) => {
    if (phase.activeMarket) {
      // 닫힌 시장 종목은 경보가 없는 한 열린 시장 종목보다 뒤로
      const pa = (a._isLiveMarket || a._hasAlert) ? 1 : 0;
      const pb = (b._isLiveMarket || b._hasAlert) ? 1 : 0;
      if (pa !== pb) return pb - pa;
    }
    return (b._score - a._score) || (Math.abs(b._pct) - Math.abs(a._pct));
  });
  return { analyzed, alerts, logged };
}

function _brDispName(s) {
  if (!s) return '';
  if (s._isKr || isKrTicker(s.ticker)) return s.name || s.code || s.ticker;
  return (s.name_ko || shortEnName(s.name) || s.ticker);
}

function _brFmtPrice(s) {
  if (s.price == null) return '—';
  return s._isKr ? fmtKrw(s.price) : fmt$(s.price);
}

function _brRoleBadge(role) {
  if (role === '보유') return '<span class="br-badge br-b-own">보유</span>';
  if (role === '모의') return '<span class="br-badge br-b-ok">모의</span>';
  if (role === '관심') return '<span class="br-badge br-b-pv">관심</span>';
  return '<span class="br-badge br-b-muted">대표</span>';
}

// ── 시간대별 대상 시장 분리 헬퍼 ──────────────────────────────────────────────
function _brSplitByPhase(analyzed, phase) {
  const kr = analyzed.filter(s => s._isKr);
  const us = analyzed.filter(s => !s._isKr);
  if (phase.primaryMarket === 'us') {
    return { main: us, sub: kr, mainMarket: 'us', subLabel: phase.closedLabel || '오늘 국내 결과' };
  }
  if (phase.primaryMarket === 'kr') {
    return { main: kr, sub: us, mainMarket: 'kr', subLabel: phase.closedLabel || '간밤 미국 결과' };
  }
  return { main: analyzed, sub: [], mainMarket: 'all', subLabel: '' };
}

// ── 규칙 기반 쉬운 말 1~2문장 생성 (전문 용어 0개, 시간대별 시장 분리) ─────────
function _brBuildPlainSentence(analyzed, isDemo, phase, alerts) {
  if (!analyzed.length) {
    return '시세 데이터를 불러오고 있어요. 관심종목을 등록하면 내 종목 기준으로 바로 요약해 드립니다.';
  }
  const { main, sub, mainMarket, subLabel } = _brSplitByPhase(analyzed, phase);

  const whoMap = {
    us: isDemo ? '미국 대표 종목' : '내 미국 종목',
    kr: isDemo ? '국내 대표 종목' : '내 국내 종목',
    all: isDemo ? '주요 대표 종목' : '내 종목',
  };
  const who = whoMap[mainMarket] || (isDemo ? '주요 대표 종목' : '내 종목');
  const timeLead = phase.key === 'us_open' ? '지금 미국장에서 '
    : phase.key === 'kr_open' ? '지금 국내장에서 '
    : phase.key === 'pre_kr' ? '간밤 미국장에서 '
    : phase.key === 'kr_after' ? '오늘 국내장에서 '
    : '최근 마감 기준 ';
  const liveTense = (phase.key === 'us_open' || phase.key === 'kr_open');

  let mainHtml = '';
  if (main.length) {
    const n = main.length;
    const up = main.filter(s => s._pct > 0).length;
    const dn = main.filter(s => s._pct < 0).length;
    const avg = main.reduce((acc, s) => acc + s._pct, 0) / n;
    let s1;
    if (up === n) {
      s1 = `${timeLead}${who} ${n}개가 모두 ${liveTense ? '오르고 있어요' : '올랐어요'}(평균 <b class="up">+${avg.toFixed(2)}%</b>).`;
    } else if (dn === n) {
      s1 = `${timeLead}${who} ${n}개가 모두 ${liveTense ? '내리고 있어요' : '내렸어요'}(평균 <b class="down">${avg.toFixed(2)}%</b>).`;
    } else {
      const cls = avg > 0 ? 'up' : avg < 0 ? 'down' : '';
      const avgTxt = `${avg >= 0 ? '+' : ''}${avg.toFixed(2)}%`;
      s1 = `${timeLead}${who} ${n}개 중 <b class="up">${up}개 오르고</b> <b class="down">${dn}개 내렸어요</b>(평균 <b class="${cls}">${avgTxt}</b>).`;
    }

    const byMove = [...main].sort((a, b) => Math.abs(b._pct) - Math.abs(a._pct));
    const top = byMove[0];
    let s2 = '';
    if (top) {
      const nm = _brEsc(_brDispName(top));
      const cls = top._pct >= 0 ? 'up' : 'down';
      const pctStr = `${top._pct >= 0 ? '+' : ''}${top._pct.toFixed(2)}%`;
      const dirWord = top._pct >= 0 ? '가장 크게 오른' : '가장 크게 내린';
      const easyReason = (top._reasons.find(r => !r.isFlow && !r.label.includes('흐름')) || top._reasons[0])?.plain;
      if (easyReason) {
        s2 = ` ${dirWord} 종목은 <b>${nm}</b>(<b class="${cls}">${pctStr}</b>)이고, ${_brEsc(easyReason)}.`;
      } else {
        s2 = ` ${dirWord} 종목은 <b>${nm}</b>(<b class="${cls}">${pctStr}</b>)입니다.`;
      }
    }
    mainHtml = s1 + s2;
  } else {
    mainHtml = phase.key === 'us_open'
      ? '지금 미국장이 열려 있어요. 등록된 미국 종목이 없어 아래에 오늘 국내 마감 결과를 보여 드려요.'
      : phase.key === 'kr_open'
        ? '지금 국내장이 열려 있어요. 등록된 국내 종목이 없어 아래에 간밤 미국 결과를 보여 드려요.'
        : phase.key === 'pre_kr'
          ? '국내 장 시작 전이에요. 등록된 미국 종목이 없어 아래에 전일 국내 마감 결과를 보여 드려요.'
          : '오늘 국내장은 마감했어요. 등록된 국내 종목이 없어 아래에 간밤 미국 결과를 보여 드려요.';
  }

  // 닫힌 시장 종목은 「오늘 결과」로 따로 짧게
  let subHtml = '';
  if (sub.length && subLabel) {
    const sn = sub.length;
    const sup = sub.filter(s => s._pct > 0).length;
    const sdn = sub.filter(s => s._pct < 0).length;
    const savg = sub.reduce((a, b) => a + b._pct, 0) / sn;
    const scls = savg > 0 ? 'up' : savg < 0 ? 'down' : '';
    const savgTxt = `${savg >= 0 ? '+' : ''}${savg.toFixed(2)}%`;
    const sTop = [...sub].sort((a, b) => Math.abs(b._pct) - Math.abs(a._pct))[0];
    const sTopTxt = sTop
      ? ` · 최대 변동 <b>${_brEsc(_brDispName(sTop))}</b>(<b class="${sTop._pct >= 0 ? 'up' : 'down'}">${sTop._pct >= 0 ? '+' : ''}${sTop._pct.toFixed(2)}%</b>)`
      : '';
    subHtml = `<div class="br-plain-sub"><span class="br-plain-sub-tag">${_brEsc(subLabel)}</span> ${sn}개 중 <b class="up">${sup}상승</b> · <b class="down">${sdn}하락</b>(평균 <b class="${scls}">${savgTxt}</b>)${sTopTxt}</div>`;
  }

  return mainHtml + subHtml;
}

// ── 🇺🇸 반도체·나스닥100 고정 칸 & 등락 원인 기사 헬퍼 (12-10) ────────────────
const _BR_SEMI_NEWS_TTL = 15 * 60 * 1000;      // 종목별 15분 메모리 캐시
const _BR_SEMI_NEWS_FAIL_TTL = 2 * 60 * 1000;  // 실패 시 2분간 조용히 재시도 보류
const _BR_SEMI_NEWS_CONC = 3;                  // 동시 요청 최대 3개

const _BR_KR_SEMI_ALIASES = {
  '000660': ['SK하이닉스', '하이닉스', '하닉', '삼전닉스'],
  '005930': ['삼성전자', '삼전', '삼전닉스', '삼성'],
  '042700': ['한미반도체'],
  '058470': ['리노공업'],
};
const _BR_US_EXTRA_ALIASES = {
  MSTR: ['Strategy', 'MicroStrategy'],
  GOOG: ['Alphabet', 'Google'],
  GOOGL: ['Alphabet', 'Google'],
  META: ['Meta'],
  NVDA: ['Nvidia'],
  AMD: ['AMD', 'Advanced Micro Devices'],
  AVGO: ['Broadcom'],
  MU: ['Micron'],
  SNPS: ['Synopsys'],
  TSM: ['TSMC', 'Taiwan Semiconductor'],
  TMUS: ['T-Mobile'],
  MSFT: ['Microsoft'],
  ADBE: ['Adobe'],
  QCOM: ['Qualcomm'],
  INTC: ['Intel'],
  AMAT: ['Applied Materials'],
  LRCX: ['Lam Research'],
  KLAC: ['KLA'],
  MRVL: ['Marvell'],
  TXN: ['Texas Instruments'],
  ADI: ['Analog Devices'],
};

// 개인 재테크·세금·시장조사 스팸·비관련 기사 제외 규칙
const _BR_NEWS_EXCLUDE_RE = new RegExp([
  // 영문 개인 재테크·은퇴·세금·클릭베이트
  '\\b(?:retired\\s+couple|retirees?|retirement|social\\s+security|401\\(?k\\)?|roth\\s+ira|medicare|estate\\s+plan|tax\\s+bracket|federal\\s+tax|capital\\s+gains\\s+tax|owe\\s+\\$0|zero\\s+tax|\\$0\\s+(?:in\\s+)?(?:federal\\s+)?tax|personal\\s+finance|mortgage\\s+rate|credit\\s+card|credit\\s+score|student\\s+loan|budgeting|passive\\s+income|millionaire\\s+by|how\\s+to\\s+retire|if\\s+you\\s+invested\\s+\\$|turned\\s+\\$[\\d,]+\\s+into\\s+\\$|your\\s+\\$[\\d,]+\\s+in\\s+[A-Z]{2,5}\\s+holds)\\b',
  // 영문 시장조사 보도자료 스팸
  '\\b(?:market\\s+forecast\\s+to\\s+grow|market\\s+report\\s+20\\d\\d|global\\s+strategic\\s+business\\s+report|profiling\\s+.{2,90}other\\s+key\\s+players|researchandmarkets|cagr\\s+of\\s+\\d)\\b',
  // 영문 전직 임원 영입 홍보
  '\\b(?:names|appoints|hires)\\s+former\\b',
  // 한글 개인 재테크·세금·무관 종합 기사
  '(?:은퇴\\s*부부|연금\\s*저축|노후\\s*자금|세금\\s*0원|절세\\s*전략|양도세\\s*절세|재테크\\s*꿀팁|대출\\s*금리\\s*비교|신용카드\\s*추천|부자\\s*되는\\s*법|로또|청약|부동산\\s*분양|오늘뉴스\\s*종합|\\[포토\\]|\\[부고\\]|\\[인사\\]|\\[취재수첩\\]|\\[창간기획\\])',
].join('|'), 'i');

// 등락 원인 단어 (우선 순위 가점)
const _BR_NEWS_CAUSE_RE = /(?:왜|이유|배경|급등|급락|폭등|폭락|강세|약세|반등|하락|상승|출렁|실적|어닝|가이던스|전망|목표가|목표주가|투자의견|상향|하향|컨센서스|자사주|수주|인수|빅딜|계약|투자|우려|악재|호재|규제|관세|\b(?:why|soar(?:s|ed|ing)?|jump(?:s|ed|ing)?|pop(?:s|ped|ping)?|surge(?:s|d|ing)?|rall(?:y|ies|ied|ying)|climb(?:s|ed|ing)?|rise(?:s|n)?|rising|fall(?:s|ing)?|fell|plunge(?:s|d|ing)?|tumble(?:s|d|ing)?|drop(?:s|ped|ping)?|slide(?:s|d|ing)?|slump(?:s|ed|ing)?|sink(?:s|ing)?|sank|crash(?:es|ed|ing)?|selloff|sell-off|upgrade(?:s|d)?|downgrade(?:s|d)?|price\s+target|raises?\s+[\w\s]{0,24}target|cuts?\s+[\w\s]{0,24}target|earnings|guidance|outlook|backlog|buyback|beat(?:s|ing)?|miss(?:es|ed)?|revenue|profit|forecast|warn(?:s|ed|ing)?|probe|lawsuit|tariff|deal|acquir(?:e|es|ed|ing)|acquisition)\b)/ig;
const _BR_NEWS_STRONG_CAUSE_RE = /(?:왜|급등|급락|폭등|폭락|목표가|목표주가|실적|가이던스|상향|하향|자사주|빅딜|인수|\b(?:why|soar(?:s|ed|ing)?|jump(?:s|ed|ing)?|pop(?:s|ped|ping)?|surge(?:s|d|ing)?|plunge(?:s|d|ing)?|tumble(?:s|d|ing)?|upgrade(?:s|d)?|downgrade(?:s|d)?|price\s+target|raises?\s+[\w\s]{0,24}target|cuts?\s+[\w\s]{0,24}target|earnings|guidance|backlog|buyback)\b)/i;
const _BR_SAMSUNG_OTHER_RE = /삼성(?:바이오|물산|생명|화재|증권|카드|SDI|전기|중공업|엔지니어링|E&A|자산운용|SDS|에스디에스)/;

function _brIsBriefVisible() {
  if (typeof _currentView !== 'undefined' && _currentView !== 'brief') return false;
  if (_bf.subtab !== 'overview') return false;
  if (_bf.semiCollapsed) return false;
  if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return false;
  const view = document.getElementById('view-brief');
  if (!view || view.offsetParent === null) return false;
  return true;
}

function _brEscapeRe(s) {
  return String(s || '').replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function _brNewsAgeHours(n) {
  if (!n) return null;
  if (n.timestamp != null && isFinite(Number(n.timestamp))) {
    let tsSec = Number(n.timestamp);
    if (tsSec > 1e12) tsSec = tsSec / 1000;
    return (Date.now() / 1000 - tsSec) / 3600;
  }
  const t = String(n.time || '').trim();
  if (!t) return null;
  if (/방금|지금/.test(t)) return 0;
  let m = t.match(/(\d+)\s*초\s*전/);
  if (m) return Number(m[1]) / 3600;
  m = t.match(/(\d+)\s*분\s*전/);
  if (m) return Number(m[1]) / 60;
  m = t.match(/(\d+)\s*시간\s*전/);
  if (m) return Number(m[1]);
  m = t.match(/(\d+)\s*일\s*전/);
  if (m) return Number(m[1]) * 24 + 1; // '1일 전'은 24시간 초과로 취급
  m = t.match(/(\d+)\s*주\s*전/);
  if (m) return Number(m[1]) * 168;
  m = t.match(/(\d+)\s*(?:개월|달)\s*전/);
  if (m) return Number(m[1]) * 720;
  return null;
}

function _brNewsTimeLabel(n) {
  const t = String((n && n.time) || '').trim();
  if (t) return t;
  const h = _brNewsAgeHours(n);
  if (h == null || !isFinite(h)) return '';
  if (h < 1 / 60) return '방금 전';
  if (h < 1) return `${Math.max(1, Math.round(h * 60))}분 전`;
  if (h < 24) return `${Math.max(1, Math.round(h))}시간 전`;
  return `${Math.round(h / 24)}일 전`;
}

function _brStockNewsAliases(stock) {
  const aliases = [];
  const add = (val, caseSensitive = false) => {
    const v = String(val || '').trim();
    if (!v || v.length < 2) return;
    if (!aliases.some(x => x.v.toLowerCase() === v.toLowerCase() && x.cs === caseSensitive)) {
      aliases.push({ v, cs: caseSensitive });
    }
  };
  if (stock._isKr || isKrTicker(stock.ticker)) {
    const code = stock.code || String(stock.ticker || '').replace(/\.(KS|KQ)$/i, '');
    (_BR_KR_SEMI_ALIASES[code] || []).forEach(a => add(a, false));
    add(stock.name, false);
    if (code) add(code, false);
    return aliases;
  }
  const tk = String(stock.ticker || '').toUpperCase();
  if (tk) add(tk, tk.length <= 2); // 2글자 티커(MU 등)는 대문자 정확 매칭
  (_BR_US_EXTRA_ALIASES[tk] || []).forEach(a => add(a, false));

  // 영문 회사명 핵심어 추출 (Inc./Corp./Technologies 등 제거)
  const rawEn = String(stock.name || '').replace(/[,.'’]/g, ' ').replace(/\b(?:Inc|Corp|Corporation|Ltd|Limited|PLC|NV|Holdings?|Group|Technolog(?:y|ies)|Semiconductors?|Systems?|Devices?|Instruments?|Communications?|Company|Co|US|Class\s+[A-Z])\b/gi, ' ').replace(/\s+/g, ' ').trim();
  if (rawEn.length >= 3) {
    add(rawEn, false);
    const firstWord = rawEn.split(' ')[0];
    if (firstWord && firstWord.length >= 4 && !/^(The|New|First|Global|United|American|National|General)$/i.test(firstWord)) {
      add(firstWord, false);
    }
  }
  // 한글 표시명
  const disp = String(_brDispName(stock) || '').replace(/\([^)]*\)/g, '').trim();
  if (disp.length >= 2) {
    add(disp, false);
    const koFirst = disp.split(/\s+/)[0];
    if (koFirst && koFirst.length >= 2 && koFirst !== 'T-모바일') add(koFirst, false);
  }
  return aliases;
}

function _brMatchAliasInTitle(text, alias) {
  if (!text || !alias || !alias.v) return -1;
  const isAscii = /^[A-Za-z0-9.\-& ]+$/.test(alias.v);
  if (isAscii) {
    const re = new RegExp(`(?:^|[^A-Za-z0-9])(${_brEscapeRe(alias.v)})(?:$|[^A-Za-z0-9])`, alias.cs ? '' : 'i');
    const m = re.exec(text);
    return m ? m.index : -1;
  }
  // 한글 '삼성' 단독 매칭 시 타 계열사(삼성바이오 등) 오탐 방지
  if (alias.v === '삼성') {
    const cleaned = text.replace(_BR_SAMSUNG_OTHER_RE, '    ');
    return cleaned.indexOf('삼성');
  }
  return text.indexOf(alias.v);
}

function _brMatchesStockTitle(rawTitle, koTitle, stock) {
  const aliases = _brStockNewsAliases(stock);
  let bestPos = -1;
  for (const al of aliases) {
    const p1 = _brMatchAliasInTitle(rawTitle, al);
    const p2 = koTitle ? _brMatchAliasInTitle(koTitle, al) : -1;
    const p = (p1 >= 0 && p2 >= 0) ? Math.min(p1, p2) : Math.max(p1, p2);
    if (p >= 0 && (bestPos < 0 || p < bestPos)) bestPos = p;
  }
  return { matched: bestPos >= 0, early: bestPos >= 0 && bestPos <= 14 };
}

function _brSelectMoverNews(rawItems, stock, maxItems = 2) {
  if (!Array.isArray(rawItems) || !rawItems.length) return [];
  const seenUrl = new Set();
  const seenTitle = new Set();
  const scored = [];

  for (const n of rawItems) {
    if (!n || typeof n !== 'object') continue;
    if (n.rel === 0) continue;
    const rawTitle = String(n.title || '').trim();
    const koTitle = String(n.title_ko || '').trim();
    const displayTitle = koTitle || rawTitle;
    const url = String(n.url || '').trim();
    if (!displayTitle || !/^https?:\/\//i.test(url)) continue;

    // 1) 개인 재테크·세금·스팸 제외
    const combined = koTitle ? `${rawTitle} ${koTitle}` : rawTitle;
    if (_BR_NEWS_EXCLUDE_RE.test(combined)) continue;

    // 2) 최근 24시간 안
    const ageHours = _brNewsAgeHours(n);
    if (ageHours == null || ageHours < -1 || ageHours > 24) continue;

    // 3) 제목에 종목명/티커 포함
    const mInfo = _brMatchesStockTitle(rawTitle, koTitle, stock);
    if (!mInfo.matched) continue;

    // 중복 제거
    const normTitle = displayTitle.toLowerCase().replace(/[^a-z0-9가-힣]/g, '');
    if (seenUrl.has(url) || (normTitle && seenTitle.has(normTitle))) continue;
    seenUrl.add(url);
    if (normTitle) seenTitle.add(normTitle);

    // 4) 원인 단어 우선 점수
    let score = 40 + (mInfo.early ? 8 : 0);
    const matches = combined.match(_BR_NEWS_CAUSE_RE) || [];
    const uniqCauses = new Set(matches.map(w => w.toLowerCase()));
    if (uniqCauses.size > 0) {
      score += 30 + Math.min(12, (uniqCauses.size - 1) * 6);
    }
    if (_BR_NEWS_STRONG_CAUSE_RE.test(combined)) score += 12;
    if (/\btranscript\b/i.test(rawTitle)) score -= 25;
    score += Math.max(0, 12 - Math.max(0, ageHours) * 0.5);

    scored.push({
      title: rawTitle,
      title_ko: koTitle,
      displayTitle,
      source: String(n.source || '').trim(),
      time: _brNewsTimeLabel(n),
      url,
      score,
      ageHours,
      causeMatched: uniqCauses.size > 0,
    });
  }

  scored.sort((a, b) => (b.score - a.score) || (a.ageHours - b.ageHours));
  return scored.slice(0, maxItems);
}

function _brPickSemiNewsTargets(soxItems, ndxPool, ndxTopUp, ndxTopDn, krSemi) {
  // 미국: 평소의 2배 이상 또는 등락 상위 3·하위 3 (중복 제거, 최대 6종목)
  const usMap = new Map();
  const addUs = (s) => {
    if (!s || !s.ticker || usMap.size >= 6) return;
    if (Math.abs(Number(s._pct || 0)) < 0.1) return;
    if (!usMap.has(s.ticker)) usMap.set(s.ticker, s);
  };
  const allUsMap = new Map();
  [...soxItems, ...ndxPool].forEach(s => { if (s && s.ticker && !allUsMap.has(s.ticker)) allUsMap.set(s.ticker, s); });
  const twoX = [...allUsMap.values()]
    .filter(s => s._relMove >= 2.0)
    .sort((a, b) => Math.abs(b._pct) - Math.abs(a._pct));
  twoX.forEach(addUs);

  // 상승 3 · 하락 3 번갈아 채워 최대 6종목
  const maxLen = Math.max(ndxTopUp.length, ndxTopDn.length);
  for (let i = 0; i < maxLen && usMap.size < 6; i++) {
    if (ndxTopUp[i]) addUs(ndxTopUp[i]);
    if (ndxTopDn[i]) addUs(ndxTopDn[i]);
  }
  const us = [...usMap.values()].sort((a, b) => Math.abs(b._pct) - Math.abs(a._pct));

  // 국내 반도체: ±2.0% 이상 또는 평소 2배 이상 크게 움직인 종목 (큰 순 최대 3후보 → 첫 적중 1개만 표시)
  const kr = (krSemi || [])
    .map(s => {
      const pct = Number(s.change_pct || 0);
      const { estVol, relMove } = _brCalcRelMove(s);
      return { ...s, _isKr: true, _pct: pct, _estVol: estVol, _relMove: relMove };
    })
    .filter(s => s._relMove >= 2.0 || Math.abs(s._pct) >= 2.0)
    .sort((a, b) => Math.abs(b._pct) - Math.abs(a._pct))
    .slice(0, 3);

  return { us, kr };
}

function _brGetCachedSemiNews(key) {
  const ent = _bf.semiNewsCache.get(key);
  if (!ent) return null;
  const ttl = ent.failed ? _BR_SEMI_NEWS_FAIL_TTL : _BR_SEMI_NEWS_TTL;
  if (Date.now() - ent.ts > ttl) return null;
  return ent;
}

function _brEnqueueSemiNews(task) {
  if (_bf.semiNewsInflight.has(task.key)) return;
  if (_bf.semiNewsQueue.some(x => x.key === task.key)) return;
  _bf.semiNewsQueue.push(task);
  _brPumpSemiNewsQueue();
}

function _brPumpSemiNewsQueue() {
  if (!_brIsBriefVisible()) return;
  while (_bf.semiNewsActive < _BR_SEMI_NEWS_CONC && _bf.semiNewsQueue.length) {
    const task = _bf.semiNewsQueue.shift();
    if (!task || _brGetCachedSemiNews(task.key) || _bf.semiNewsInflight.has(task.key)) continue;
    _bf.semiNewsActive++;
    _bf.semiNewsInflight.add(task.key);
    _brFetchSemiNewsTask(task).finally(() => {
      _bf.semiNewsActive = Math.max(0, _bf.semiNewsActive - 1);
      _bf.semiNewsInflight.delete(task.key);
      _brPatchSemiNewsDom();
      _brPumpSemiNewsQueue();
    });
  }
}

async function _brFetchSemiNewsTask(task) {
  try {
    let url = '';
    if (task.kind === 'us') {
      const enc = typeof encTk === 'function' ? encTk(task.stock.ticker) : encodeURIComponent(task.stock.ticker);
      url = `/api/stock-news/${enc}`;
    } else {
      const code = task.stock.code || String(task.stock.ticker || '').replace(/\.(KS|KQ)$/i, '');
      url = `/api/kr-news/${encodeURIComponent(code)}`;
    }
    const raw = await api(url);
    const items = _brSelectMoverNews(Array.isArray(raw) ? raw : [], task.stock, task.kind === 'us' ? 2 : 1);
    _bf.semiNewsCache.set(task.key, { ts: Date.now(), items, failed: false });
    // 국내 후보 중 첫 종목에 관련 기사가 없으면 다음 큰 변동 국내 종목 1건 이어서 조회
    if (task.kind === 'kr' && items.length === 0 && _brIsBriefVisible()) {
      const krList = (_bf.semiNewsTargets && _bf.semiNewsTargets.kr) || [];
      const next = krList[task.krIdx + 1];
      if (next) {
        const nextCode = next.code || String(next.ticker || '').replace(/\.(KS|KQ)$/i, '');
        const nextKey = `kr:${nextCode}`;
        if (!_brGetCachedSemiNews(nextKey)) {
          _brEnqueueSemiNews({ kind: 'kr', key: nextKey, stock: next, krIdx: task.krIdx + 1 });
        }
      }
    }
  } catch {
    _bf.semiNewsCache.set(task.key, { ts: Date.now(), items: [], failed: true });
  }
}

function _brScheduleSemiNews(targets) {
  _bf.semiNewsTargets = targets || { us: [], kr: [] };
  if (!_brIsBriefVisible()) return;

  // 미국 최대 6종목 (15분 캐시 미스분만 요청)
  (_bf.semiNewsTargets.us || []).forEach(s => {
    const key = `us:${s.ticker}`;
    if (!_brGetCachedSemiNews(key)) {
      _brEnqueueSemiNews({ kind: 'us', key, stock: s });
    }
  });

  // 국내 반도체: 캐시된 것 중 기사가 있는 후보가 이미 있으면 추가 요청 안 함
  const krList = _bf.semiNewsTargets.kr || [];
  let krResolved = false;
  for (let i = 0; i < krList.length; i++) {
    const s = krList[i];
    const code = s.code || String(s.ticker || '').replace(/\.(KS|KQ)$/i, '');
    const key = `kr:${code}`;
    const cached = _brGetCachedSemiNews(key);
    if (cached) {
      if (cached.items && cached.items.length) { krResolved = true; break; }
      continue; // 캐시상 기사 0건이면 다음 후보 확인
    }
    _brEnqueueSemiNews({ kind: 'kr', key, stock: s, krIdx: i });
    krResolved = true;
    break;
  }
  if (!krResolved && krList.length) { /* all cached empty */ }
}

function _brRenderNewsTitleInner(n) {
  const txt = _brEsc(n.displayTitle || n.title_ko || n.title || '');
  const tr = n.title_ko ? '<span class="nx-tr">번역</span>' : '';
  return `${txt}${tr}`;
}

function _brBuildSemiHeadlinesHtml(usTargets) {
  const rows = [];
  for (const s of (usTargets || [])) {
    const ent = _brGetCachedSemiNews(`us:${s.ticker}`);
    if (!ent || !ent.items || !ent.items.length) continue;
    rows.push({ stock: s, news: ent.items[0] });
    if (rows.length >= 3) break;
  }
  if (!rows.length) return '';
  return `
    <div class="br-semi-hl-hd">
      <span>📰 주요 원인 기사</span>
      <span class="br-sec-sub">가장 크게 움직인 종목 순 · 기사 제목 그대로</span>
    </div>
    <div class="br-semi-hl-list">
      ${rows.map(({ stock: s, news: n }) => {
        const cls = s._pct > 0 ? 'up' : s._pct < 0 ? 'down' : 'flat';
        const pctStr = `${s._pct >= 0 ? '+' : ''}${s._pct.toFixed(2)}%`;
        const origAttr = n.title_ko && n.title ? ` title="${_brEsc(n.title)}"` : '';
        const meta = [n.source, n.time].filter(Boolean).join(' · ');
        return `
          <a class="br-semi-hl-row" href="${_brEsc(n.url)}" target="_blank" rel="noopener noreferrer"${origAttr}>
            <span class="br-semi-hl-tk ${cls}">${_brEsc(s.ticker)} ${pctStr}</span>
            <span class="br-semi-hl-t">${_brRenderNewsTitleInner(n)}</span>
            ${meta ? `<span class="br-semi-hl-meta">${_brEsc(meta)}</span>` : ''}
          </a>`;
      }).join('')}
    </div>`;
}

function _brBuildMoverNewsHtml(ticker) {
  const ent = _brGetCachedSemiNews(`us:${ticker}`);
  if (!ent || !ent.items || !ent.items.length) return '';
  return ent.items.slice(0, 2).map(n => {
    const origAttr = n.title_ko && n.title ? ` title="${_brEsc(n.title)}"` : '';
    const meta = [n.source, n.time].filter(Boolean).join(' · ');
    return `
      <a class="br-semi-news-link" href="${_brEsc(n.url)}" target="_blank" rel="noopener noreferrer"${origAttr}>
        <span class="br-semi-news-t">${_brRenderNewsTitleInner(n)}</span>
        ${meta ? `<span class="br-semi-news-m">${_brEsc(meta)}</span>` : ''}
      </a>`;
  }).join('');
}

function _brBuildExtraSoxNewsHtml(usTargets, ndxShownSet) {
  const extra = (usTargets || []).filter(s => !ndxShownSet.has(s.ticker));
  const blocks = [];
  for (const s of extra) {
    const ent = _brGetCachedSemiNews(`us:${s.ticker}`);
    if (!ent || !ent.items || !ent.items.length) continue;
    const cls = s._pct > 0 ? 'up' : s._pct < 0 ? 'down' : 'flat';
    const pctStr = `${s._pct >= 0 ? '+' : ''}${s._pct.toFixed(2)}%`;
    blocks.push(`
      <div class="br-semi-extra-item">
        <div class="br-semi-extra-hd">
          <span class="br-semi-hl-tk ${cls}">${_brEsc(_brDispName(s))} (${_brEsc(s.ticker)}) ${pctStr}</span>
          <span class="br-semi-vol hot">×${s._relMove.toFixed(1)}배</span>
        </div>
        <div class="br-semi-mv-news">${_brBuildMoverNewsHtml(s.ticker)}</div>
      </div>`);
  }
  return blocks.join('');
}

function _brBuildKrSemiNewsHtml(krCandidates) {
  for (const s of (krCandidates || [])) {
    const code = s.code || String(s.ticker || '').replace(/\.(KS|KQ)$/i, '');
    const ent = _brGetCachedSemiNews(`kr:${code}`);
    if (!ent || !ent.items || !ent.items.length) continue;
    const n = ent.items[0];
    const cls = s._pct > 0 ? 'up' : s._pct < 0 ? 'down' : 'flat';
    const pctStr = `${s._pct >= 0 ? '+' : ''}${s._pct.toFixed(2)}%`;
    const meta = [n.source, n.time].filter(Boolean).join(' · ');
    return `
      <a class="br-semi-hl-row br-semi-kr-news-row" href="${_brEsc(n.url)}" target="_blank" rel="noopener noreferrer">
        <span class="br-semi-hl-tk ${cls}">${_brEsc(_brDispName(s))} ${pctStr}</span>
        <span class="br-semi-hl-t">${_brRenderNewsTitleInner(n)}</span>
        ${meta ? `<span class="br-semi-hl-meta">${_brEsc(meta)}</span>` : ''}
      </a>`;
  }
  return '';
}

function _brPatchSemiNewsDom() {
  const sec = document.getElementById('br-sec-semi');
  if (!sec) return;
  const targets = _bf.semiNewsTargets || { us: [], kr: [] };
  const hlEl = document.getElementById('br-semi-headlines');
  if (hlEl) hlEl.innerHTML = _brBuildSemiHeadlinesHtml(targets.us);

  const ndxShown = new Set();
  sec.querySelectorAll('.br-semi-mv-news[data-news-tk]').forEach(el => {
    const tk = el.dataset.newsTk;
    if (!tk) return;
    ndxShown.add(tk);
    el.innerHTML = _brBuildMoverNewsHtml(tk);
  });

  const extraEl = document.getElementById('br-semi-extra-news');
  if (extraEl) extraEl.innerHTML = _brBuildExtraSoxNewsHtml(targets.us, ndxShown);

  const krEl = document.getElementById('br-semi-kr-news');
  if (krEl) krEl.innerHTML = _brBuildKrSemiNewsHtml(targets.kr);
}

function _brUsMarketState() {
  const now = new Date();
  const et = new Date(now.toLocaleString('en-US', { timeZone: 'America/New_York' }));
  const eDay = et.getDay();
  const eMin = et.getHours() * 60 + et.getMinutes();
  if (eDay >= 1 && eDay <= 5) {
    if (eMin >= 9 * 60 + 30 && eMin < 16 * 60) {
      return { key: 'open', label: '미국 장중', badgeCls: 'br-b-up', isLive: true };
    }
    if (eMin >= 4 * 60 && eMin < 9 * 60 + 30) {
      return { key: 'pre', label: '미국 장 전', badgeCls: 'br-b-warn', isLive: false };
    }
  }
  return { key: 'closed', label: '지난밤 마감', badgeCls: 'br-b-muted', isLive: false };
}

function _brBuildSemiPlain(sox, ndx, usState, phase) {
  if (!sox || !ndx) {
    return '필라델피아 반도체·나스닥100 지수 시세를 불러오고 있어요.';
  }
  const soxPct = Number(sox.change_pct || 0);
  const ndxPct = Number(ndx.change_pct || 0);
  const diff = soxPct - ndxPct;
  const absDiff = Math.abs(diff).toFixed(1);
  const krTarget = phase.key === 'kr_open'
    ? '국내 반도체(삼성전자·SK하이닉스) 장중 흐름에'
    : usState.isLive
      ? '국내 반도체(삼성전자·SK하이닉스) 다음 장 출발에'
      : '국내 반도체(삼성전자·SK하이닉스) 아침 출발에';

  // 반도체 - 나스닥 차이 ±0.5%p 기준 3종
  if (diff >= 0.5) {
    if (soxPct < 0) {
      return `반도체가 나스닥보다 <b class="up">${absDiff}%p</b> 덜 ${usState.isLive ? '빠지고 있어요' : '빠졌어요'} — ${krTarget} 하방 방어 기대`;
    }
    return `반도체가 나스닥보다 <b class="up">${absDiff}%p</b> 더 ${usState.isLive ? '오르고 있어요' : '올랐어요'} — ${krTarget} 우호적`;
  }
  if (diff <= -0.5) {
    if (soxPct > 0) {
      return `반도체가 나스닥보다 <b class="down">${absDiff}%p</b> 덜 ${usState.isLive ? '오르고 있어요' : '올랐어요'} — ${krTarget} 상대적 탄력 둔화 주의`;
    }
    return `반도체가 나스닥보다 <b class="down">${absDiff}%p</b> 더 ${usState.isLive ? '빠지고 있어요' : '빠졌어요'} — ${krTarget} 부담`;
  }
  const diffSign = diff > 0 ? `+${diff.toFixed(1)}` : diff.toFixed(1);
  return `반도체와 나스닥이 비슷한 흐름이에요(차이 <b>${diffSign}%p</b>) — 개별 실적·종목 움직임 중심`;
}

function _brRenderSemiSection(lk, idxMap, phase) {
  const usState = _brUsMarketState();
  const sox = idxMap.get('PHLX Semi') || null;
  const ndxKey = idxMap.has('US Tech 100') ? 'US Tech 100' : 'NASDAQ';
  const ndx = idxMap.get(ndxKey) || null;

  const renderIdxPill = (key, title, obj) => {
    const sym = (typeof _INDEX_SYMBOL !== 'undefined' && _INDEX_SYMBOL[key]) || '';
    const fl = _bf.flashIdx[key] ? ` br-flash-${_bf.flashIdx[key]}` : '';
    const click = sym ? ` onclick="navigateToChart('${_brEsc(sym)}')"` : '';
    if (!obj) {
      return `<div class="br-semi-idx${fl}"${click}><span class="br-semi-idx-nm">${_brEsc(title)}</span><span class="br-semi-idx-v">—</span><span class="br-semi-idx-p flat">—</span></div>`;
    }
    const pct = Number(obj.change_pct || 0);
    const cls = pct > 0 ? 'up' : pct < 0 ? 'down' : 'flat';
    const valStr = Number(obj.value).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return `
      <div class="br-semi-idx${fl}"${click} title="${_brEsc(title)} 차트 보기">
        <span class="br-semi-idx-nm">${_brEsc(title)}</span>
        <span class="br-semi-idx-v">${valStr}</span>
        <span class="br-semi-idx-p ${cls}">${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%</span>
      </div>`;
  };

  const soxTitle = '필라델피아 반도체';
  const ndxTitle = ndxKey === 'US Tech 100' ? '나스닥100 선물' : '나스닥';
  const plainSentence = _brBuildSemiPlain(sox, ndx, usState, phase);

  // 3. 반도체 주요 종목 (고정 목록 중 화면 자료에 있는 것만)
  const soxItems = _BR_SOX_TICKERS
    .map(tk => lk.byTicker.get(tk))
    .filter(Boolean)
    .slice(0, 12)
    .map(s => {
      const pct = Number(s.change_pct || 0);
      const vi = _brCalcRelMove(s);
      return { ...s, _pct: pct, _estVol: vi.estVol, _relMove: vi.relMove, _volInfo: vi };
    });

  const soxChipsHtml = soxItems.length ? soxItems.map(s => {
    const cls = s._pct > 0 ? 'up' : s._pct < 0 ? 'down' : 'flat';
    const fl = _bf.flashTickers[s.ticker] ? ` br-flash-${_bf.flashTickers[s.ticker]}` : '';
    const hot = s._relMove >= 2.0 ? ' hot' : '';
    const volLbl = s._volInfo && s._volInfo.isAtr
      ? `평소 하루 ±${s._volInfo.rawVol.toFixed(1)}% (최근 14일)`
      : `평소 하루 약 ±${s._estVol.toFixed(1)}% (어림)`;
    const tip = `${_brDispName(s)} (${s.ticker}) · ${volLbl} 대비 ${s._relMove.toFixed(1)}배`;
    return `
      <div class="br-semi-chip${fl}${hot}" onclick="_brOpenStock('${_brEsc(s.ticker)}')" title="${_brEsc(tip)}">
        <div class="br-semi-chip-top">
          <span class="br-semi-chip-nm">${_brEsc(_brDispName(s))}</span>
          <span class="br-semi-chip-tk">${_brEsc(s.ticker)}</span>
        </div>
        <div class="br-semi-chip-bot">
          <span class="br-semi-chip-pct ${cls}">${s._pct >= 0 ? '+' : ''}${s._pct.toFixed(2)}%</span>
          <span class="br-semi-vol${hot}">×${s._relMove.toFixed(1)}배</span>
        </div>
      </div>`;
  }).join('') : '<div class="br-empty">미국 반도체 종목 시세를 불러오고 있어요.</div>';

  // 4. 나스닥100 크게 움직인 종목 (상승 3 · 하락 3 + 평소 2배 이상 N개)
  const ndxPoolRaw = (_bf.nasdaq100 || [])
    .map(tk => lk.byTicker.get(tk))
    .filter(s => s && s.change_pct != null && isFinite(Number(s.change_pct)))
    .map(s => {
      const pct = Number(s.change_pct || 0);
      const vi = _brCalcRelMove(s);
      return { ...s, _pct: pct, _estVol: vi.estVol, _relMove: vi.relMove, _volInfo: vi };
    });

  // 같은 회사 복수 클래스(GOOG/GOOGL) 중복 제거: 변동폭이 더 큰 1개 유지
  const googPair = ndxPoolRaw.filter(s => s.ticker === 'GOOG' || s.ticker === 'GOOGL');
  let dropGoog = '';
  if (googPair.length === 2) {
    dropGoog = Math.abs(googPair[0]._pct) >= Math.abs(googPair[1]._pct) ? googPair[1].ticker : googPair[0].ticker;
  }
  const ndxPool = dropGoog ? ndxPoolRaw.filter(s => s.ticker !== dropGoog) : ndxPoolRaw;

  const ndxBigCount = ndxPool.filter(s => s._relMove >= 2.0).length;
  const ndxTopUp = [...ndxPool].filter(s => s._pct > 0).sort((a, b) => b._pct - a._pct).slice(0, 3);
  const ndxTopDn = [...ndxPool].filter(s => s._pct < 0).sort((a, b) => a._pct - b._pct).slice(0, 3);

  // 5. 국내 연결 한 줄 (SK하이닉스·삼성전자·한미반도체 등)
  const krSemi = _BR_KR_SEMI_TICKERS.map(tk => lk.byTicker.get(tk)).filter(Boolean);

  // 6. 크게 움직인 종목 기사 대상 선별 (미국 최대 6 + 국내 반도체 큰 변동 후보)
  const newsTargets = _brPickSemiNewsTargets(soxItems, ndxPool, ndxTopUp, ndxTopDn, krSemi);
  const newsTargetSet = new Set(newsTargets.us.map(s => s.ticker));
  const ndxShownSet = new Set([...ndxTopUp, ...ndxTopDn].map(s => s.ticker));
  const headlinesHtml = _brBuildSemiHeadlinesHtml(newsTargets.us);
  const extraSoxNewsHtml = _brBuildExtraSoxNewsHtml(newsTargets.us, ndxShownSet);
  const krNewsHtml = _brBuildKrSemiNewsHtml(newsTargets.kr);

  const renderMoverRow = (s) => {
    const cls = s._pct > 0 ? 'up' : s._pct < 0 ? 'down' : 'flat';
    const fl = _bf.flashTickers[s.ticker] ? ` br-flash-${_bf.flashTickers[s.ticker]}` : '';
    const hot = s._relMove >= 2.0 ? ' hot' : '';
    const tip = (s._volInfo && s._volInfo.isAtr
      ? `평소 하루 ±${s._volInfo.rawVol.toFixed(1)}% (최근 14일)`
      : `평소 하루 약 ±${s._estVol.toFixed(1)}% (어림)`) + ` 대비 ${s._relMove.toFixed(1)}배`;
    const mvNewsHtml = newsTargetSet.has(s.ticker) ? _brBuildMoverNewsHtml(s.ticker) : '';
    return `
      <div class="br-semi-mv-item">
        <div class="br-semi-mv-row${fl}" onclick="_brOpenStock('${_brEsc(s.ticker)}')" title="${_brEsc(tip)}">
          <div class="br-semi-mv-l">
            <span class="br-semi-mv-nm">${_brEsc(_brDispName(s))}</span>
            <span class="br-semi-mv-tk">${_brEsc(s.ticker)}</span>
          </div>
          <div class="br-semi-mv-r">
            <span class="br-semi-vol${hot}">×${s._relMove.toFixed(1)}배</span>
            <span class="br-semi-mv-pct ${cls}">${s._pct >= 0 ? '+' : ''}${s._pct.toFixed(2)}%</span>
          </div>
        </div>
        ${newsTargetSet.has(s.ticker) ? `<div class="br-semi-mv-news" data-news-tk="${_brEsc(s.ticker)}">${mvNewsHtml}</div>` : ''}
      </div>`;
  };

  const ndxHtml = ndxPool.length ? `
    <div class="br-semi-ndx-grid">
      <div class="br-semi-ndx-col">
        <div class="br-semi-col-hd up">▲ 크게 오른 3</div>
        ${ndxTopUp.length ? ndxTopUp.map(renderMoverRow).join('') : '<div class="br-empty">오른 종목이 없어요.</div>'}
      </div>
      <div class="br-semi-ndx-col">
        <div class="br-semi-col-hd down">▼ 크게 내린 3</div>
        ${ndxTopDn.length ? ndxTopDn.map(renderMoverRow).join('') : '<div class="br-empty">내린 종목이 없어요.</div>'}
      </div>
    </div>` : '<div class="br-empty">나스닥100 구성 종목을 불러오고 있어요.</div>';

  const krSemiLabel = phase.key === 'kr_open' ? '🇰🇷 국내 반도체 지금' : '🇰🇷 국내 반도체 최근';
  const krBarHtml = krSemi.length ? `
    <div class="br-semi-kr-bar">
      <div class="br-semi-kr-top">
        <span class="br-semi-kr-lbl">${krSemiLabel}</span>
        <div class="br-semi-kr-list">
          ${krSemi.map(s => {
            const pct = Number(s.change_pct || 0);
            const cls = pct > 0 ? 'up' : pct < 0 ? 'down' : 'flat';
            const fl = _bf.flashTickers[s.ticker] ? ` br-flash-${_bf.flashTickers[s.ticker]}` : '';
            return `<button type="button" class="br-semi-kr-chip${fl}" onclick="_brOpenStock('${_brEsc(s.ticker)}')"><span>${_brEsc(_brDispName(s))}</span><b class="${cls}">${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%</b></button>`;
          }).join('')}
        </div>
      </div>
      <div class="br-semi-kr-news" id="br-semi-kr-news">${krNewsHtml}</div>
    </div>` : '';

  const collapsed = !!_bf.semiCollapsed;
  return {
    newsTargets,
    html: `
    <section class="br-card br-semi-card${collapsed ? ' collapsed' : ''}" id="br-sec-semi">
      <div class="br-semi-hd">
        <div class="br-semi-hd-top">
          <div class="br-sec-t">
            🇺🇸 반도체·나스닥100
            <span class="br-badge ${usState.badgeCls}" id="br-semi-state">${_brEsc(usState.label)}</span>
          </div>
          <button type="button" class="br-semi-fold-btn" id="br-semi-fold-btn" aria-expanded="${collapsed ? 'false' : 'true'}" onclick="_brToggleSemiFold()">
            ${collapsed ? '펼치기 ▾' : '접기 ▴'}
          </button>
        </div>
        <div class="br-semi-idx-row">
          ${renderIdxPill('PHLX Semi', soxTitle, sox)}
          ${renderIdxPill(ndxKey, ndxTitle, ndx)}
        </div>
      </div>
      <div class="br-semi-body" id="br-semi-body">
        <div class="br-semi-plain" id="br-semi-plain">${plainSentence}</div>
        <div class="br-semi-headlines" id="br-semi-headlines">${headlinesHtml}</div>
        <div class="br-semi-sub-hd">
          <span>반도체 주요 종목</span>
          <span class="br-sec-sub">등락% · 평소 변동폭 대비 배수 · 누르면 상세 팝업</span>
        </div>
        <div class="br-semi-chips" id="br-semi-sox-chips">${soxChipsHtml}</div>
        <div class="br-semi-extra-news" id="br-semi-extra-news">${extraSoxNewsHtml}</div>
        <div class="br-semi-sub-hd">
          <span>나스닥100 크게 움직인 종목</span>
          <span class="br-badge ${ndxBigCount > 0 ? 'br-b-warn' : 'br-b-muted'}" id="br-semi-big-cnt" title="평소 변동폭의 2배 이상 움직인 나스닥100 종목 수">평소보다 크게 움직인 종목 ${ndxBigCount}개</span>
        </div>
        ${ndxHtml}
        ${krBarHtml}
      </div>
    </section>`,
  };
}

// ── 전체 새 브리핑 렌더 ────────────────────────────────────────────────────────
function _brRenderNow() {
  const root = document.getElementById('br-now-panel');
  if (!root) return;

  const lk = _brStockLookup();
  const phase = _brMarketPhase();
  const { items, isDemo } = _brCollectStocks(lk, phase);
  const ev = _brBuildEventMaps(lk);
  const { analyzed, alerts } = _brAnalyzeStocks(items, ev, phase);
  const split = _brSplitByPhase(analyzed, phase);

  const visibleAlerts = alerts.filter(a => !_bf.dismissedAlerts.has(a.id));
  const tsStr = _bf.lastUpdateAt
    ? new Date(_bf.lastUpdateAt).toLocaleTimeString('ko-KR', { hour: '2-digit', minute: '2-digit', second: '2-digit' })
    : '—';

  // 상단 얇은 컨트롤 바
  const barHtml = `
    <div class="br-bar">
      <div class="br-bar-l">
        <span id="br-live-pill" class="br-live-pill ${_bf.liveMode === 'poll' ? 'poll' : ''}">
          <span class="br-live-dot"></span>${_bf.liveMode === 'poll' ? '30초 폴링' : '실시간 연결'}
        </span>
        <span class="br-ts" title="시세 실시간 · 공시·수급 3분 갱신 (내 종목 DART 공시 평일 08~18시 5분 간격 확인)">갱신 ${tsStr} · 공시: 내 종목 5분</span>
      </div>
      <div class="br-bar-r">
        <button type="button" class="br-btn ${_bf.glossOn ? 'on' : ''}" id="br-gloss-toggle" onclick="_brToggleGloss()">📖 용어 밑줄 ${_bf.glossOn ? 'ON' : 'OFF'}</button>
        <button type="button" class="br-btn" onclick="_brOpenGlossModal()">용어집 ${_BR_GLOSSARY.length}</button>
      </div>
    </div>`;

  // 0. 경보 한 줄 (있을 때만, 없으면 아예 렌더 안 함 = 0px)
  let alertHtml = '';
  if (visibleAlerts.length) {
    const a0 = visibleAlerts[0];
    const rest = visibleAlerts.slice(1);
    const clickTk = a0.ticker ? ` onclick="_brOpenStock('${_brEsc(a0.ticker)}')"` : '';
    alertHtml = `
      <div class="br-alert" id="br-sec-alert">
        <div class="br-alert-main">
          <span class="br-alert-pill">⚠ ${_brEsc(a0.kind)}</span>
          <span class="br-alert-txt"><b${clickTk}>${_brEsc(a0.name)}</b> ${_brEsc(a0.text.replace(a0.name, '').trim())}</span>
        </div>
        <div class="br-alert-act">
          ${rest.length ? `<button type="button" class="br-alert-more" onclick="_brToggleMoreAlerts()">+${rest.length}건</button>` : ''}
          <button type="button" class="br-alert-x" title="경보 닫기" aria-label="경보 닫기" onclick="_brDismissAlerts()">×</button>
        </div>
        ${rest.length && _bf.showAllAlerts ? `<div class="br-alert-list">${rest.map(a => `
          <div>• <b${a.ticker ? ` onclick="_brOpenStock('${_brEsc(a.ticker)}')" style="cursor:pointer;text-decoration:underline"` : ''}>${_brEsc(a.name)}</b> ${_brEsc(a.text.replace(a.name, '').trim())}</div>`).join('')}</div>` : ''}
      </div>`;
  }

  // 1. ⏱ 지금 (시간대별 강조 + 핵심 지수 4개 + 내 종목 요약)
  const idxMap = new Map((_bf.indices || []).map(x => [x.name, x]));
  const idxCards = phase.idxKeys.map(k => {
    const x = idxMap.get(k);
    const label = typeof koIndex === 'function' ? koIndex(k) : k;
    const sym = (typeof _INDEX_SYMBOL !== 'undefined' && _INDEX_SYMBOL[k]) || '';
    const fl = _bf.flashIdx[k] ? ` br-flash-${_bf.flashIdx[k]}` : '';
    if (!x) return `<div class="br-idx-box"><div class="br-idx-nm">${_brEsc(label)}</div><div class="br-idx-val">—</div><div class="br-idx-pct flat">—</div></div>`;
    const pct = Number(x.change_pct || 0);
    const cls = pct > 0 ? 'up' : pct < 0 ? 'down' : 'flat';
    const valStr = Number(x.value).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return `
      <div class="br-idx-box${fl}"${sym ? ` onclick="navigateToChart('${sym}')"` : ''}>
        <div class="br-idx-nm">${_brEsc(label)}</div>
        <div class="br-idx-val">${valStr}</div>
        <div class="br-idx-pct ${cls}">${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%</div>
      </div>`;
  }).join('');

  const stripPool = split.main.length ? split.main : analyzed;
  const upCnt = stripPool.filter(s => s._pct > 0).length;
  const dnCnt = stripPool.filter(s => s._pct < 0).length;
  const avgPct = stripPool.length ? stripPool.reduce((a, b) => a + b._pct, 0) / stripPool.length : 0;
  const avgCls = avgPct > 0 ? 'up' : avgPct < 0 ? 'down' : 'flat';
  const stripLabel = isDemo
    ? (phase.key === 'us_open' ? '미국 대표 종목' : (split.main.length && split.mainMarket === 'kr' ? '국내 대표 종목' : split.main.length && split.mainMarket === 'us' ? '미국 대표 종목' : '대표 종목'))
    : (split.main.length && split.mainMarket === 'us' ? '내 미국 종목' : split.main.length && split.mainMarket === 'kr' ? '내 국내 종목' : '내 종목');
  const subStripNote = (split.main.length && split.sub.length && split.subLabel)
    ? (() => {
      const sa = split.sub.reduce((a, b) => a + b._pct, 0) / split.sub.length;
      const sc = sa > 0 ? 'up' : sa < 0 ? 'down' : 'flat';
      return ` · <span style="color:var(--muted)">${_brEsc(split.subLabel)} ${split.sub.length}개 <b class="${sc}">${sa >= 0 ? '+' : ''}${sa.toFixed(2)}%</b></span>`;
    })()
    : '';
  const myStripHtml = isDemo
    ? `<div class="br-my-strip">
         <span>${stripLabel} <b>${stripPool.length}개</b> 중 <b class="up">${upCnt}개 상승</b> · 평균 <b class="${avgCls}">${avgPct >= 0 ? '+' : ''}${avgPct.toFixed(2)}%</b>${subStripNote}</span>
         <span class="br-empty-guide">관심종목이 비어 있어요 <a class="br-link" onclick="switchView('screener')">종목 추가 →</a></span>
       </div>`
    : `<div class="br-my-strip">
         <span>${stripLabel} <b>${stripPool.length}개</b> 중 <b class="up">${upCnt}개 상승</b>${dnCnt ? ` · <b class="down">${dnCnt}개 하락</b>` : ''} · 평균 <b class="${avgCls}">${avgPct >= 0 ? '+' : ''}${avgPct.toFixed(2)}%</b>${subStripNote}</span>
         <a class="br-link" onclick="switchView('watchlist')">관심종목 관리 →</a>
       </div>`;

  const sec1Html = `
    <section class="br-card br-now-card" id="br-sec-now">
      <div class="br-phase-row">
        <span class="br-phase-badge">⏱ 지금 · ${phase.label}</span>
        <span class="br-phase-hint">${phase.hint}</span>
      </div>
      <div class="br-idx-grid">${idxCards}</div>
      ${myStripHtml}
    </section>`;

  // 2. 🗣 한 줄로 (쉬운 말 1~2문장, 용어 없이)
  const plainTxt = _brBuildPlainSentence(analyzed, isDemo, phase, visibleAlerts);
  const plainBadge = isDemo
    ? (phase.key === 'us_open' ? '미국 대표 종목 기준' : '대표 종목 기준')
    : '내 종목 기준';
  const sec2Html = `
    <section class="br-plain" id="br-sec-plain">
      <div class="br-plain-hd">🗣 한 줄로 <span class="br-badge br-b-pv">${plainBadge} · 쉬운 말</span></div>
      <div class="br-plain-txt">${plainTxt}</div>
    </section>`;

  // 3. ⭐ 나에게 중요한 것 3
  const top3 = analyzed.slice(0, 3);
  const top3Html = top3.length ? top3.map((s, i) => {
    const cls = s._pct > 0 ? 'up' : s._pct < 0 ? 'down' : 'flat';
    const fl = _bf.flashTickers[s.ticker] ? ` br-flash-${_bf.flashTickers[s.ticker]}` : '';
    const closedBadge = (!s._isLiveMarket && phase.closedLabel)
      ? `<span class="br-badge br-b-muted">${_brEsc(phase.closedLabel)}</span>` : '';
    const badges = s._reasons.length
      ? closedBadge + s._reasons.slice(0, 3).map(r => `<span class="br-badge ${r.cls}"${r.tip ? ` title="${_brEsc(r.tip)}"` : ''}>${_brApplyGloss(_brEsc(r.label))}</span>`).join('')
      : closedBadge || `<span class="br-badge br-b-muted">${s._role} 주요 변동</span>`;
    const vi = s._volInfo || { isAtr: false, isEst: true, rawVol: s._estVol, estVol: s._estVol };
    const dayWord = s._isLiveMarket ? '오늘' : '최근';
    const atrLineTxt = vi.isAtr
      ? `평소 하루 ±${vi.rawVol.toFixed(1)}% (최근 14일) · ${dayWord} ${s._relMove.toFixed(1)}배`
      : `평소 하루 약 ±${vi.estVol.toFixed(1)}% (어림) · ${dayWord} ${s._relMove.toFixed(1)}배`;
    const atrTip = s._volTip || _brVolTooltip(vi, s._relMove, dayWord);
    return `
      <div class="br-top-item${fl}" onclick="_brOpenStock('${_brEsc(s.ticker)}')">
        <div class="br-top-hd">
          <div class="br-top-l">
            <span class="br-rank">${i + 1}</span>
            <span class="br-nm">${_brEsc(_brDispName(s))}</span>
            ${_brRoleBadge(s._role)}
          </div>
          <div class="br-px">
            ${_brFmtPrice(s)}${typeof sessTagHtml === 'function' ? sessTagHtml(s) : ''}
            <small class="${cls}">${s._pct >= 0 ? '+' : ''}${s._pct.toFixed(2)}%</small>
          </div>
        </div>
        <div class="br-reasons">${badges}</div>
        <div class="br-why">${_brApplyGloss(_brEsc(s._why))}</div>
        <div class="br-atr-line${vi.isEst ? ' is-est' : ''}" data-atr-tk="${_brEsc(s.ticker)}" data-atr-src="${vi.isAtr ? 'atr' : 'est'}" data-atr-val="${(vi.isAtr ? vi.rawVol : vi.estVol).toFixed(2)}" title="${_brEsc(atrTip)}">${_brEsc(atrLineTxt)}</div>
      </div>`;
  }).join('') : '<div class="br-empty">표시할 종목이 없습니다.</div>';

  const top3Sub = isDemo
    ? (phase.key === 'us_open' ? '미국 시총 상위 대표 종목' : '대표 종목 기준')
    : (phase.key === 'us_open' ? '지금 열린 미국 종목 우선'
      : phase.key === 'kr_open' ? '지금 열린 국내 종목 우선'
      : '보유·모의·관심 자동 선별');
  const sec3Html = `
    <section class="br-card" id="br-sec-top3">
      <div class="br-sec-hd">
        <div class="br-sec-t">⭐ 나에게 중요한 것 3 <span class="br-sec-sub">${top3Sub}</span></div>
      </div>
      <div class="br-top-list">${top3Html}</div>
    </section>`;

  // 4. 📋 내 종목 한눈에 (장중엔 열린 시장 종목 우선)
  const mySorted = [...analyzed].sort((a, b) => {
    if (phase.activeMarket && a._isLiveMarket !== b._isLiveMarket) {
      return a._isLiveMarket ? -1 : 1;
    }
    return Math.abs(b._pct) - Math.abs(a._pct);
  });
  const limit = _bf.showAllMy ? mySorted.length : 6;
  const shownMy = mySorted.slice(0, limit);
  const myRowsHtml = shownMy.length ? shownMy.map(s => {
    const cls = s._pct > 0 ? 'up' : s._pct < 0 ? 'down' : 'flat';
    const fl = _bf.flashTickers[s.ticker] ? ` br-flash-${_bf.flashTickers[s.ticker]}` : '';
    const icos = s._icons.slice(0, 4).map(x => `<span class="br-ico-tag" title="${_brEsc(x.tip)}">${x.ico}</span>`).join('');
    const roleCls = s._role === '보유' ? 'br-b-own' : s._role === '모의' ? 'br-b-ok' : s._role === '관심' ? 'br-b-pv' : 'br-b-muted';
    const vi = s._volInfo || { isAtr: false, isEst: true, rawVol: s._estVol, estVol: s._estVol };
    const rowTip = s._volTip || _brVolTooltip(vi, s._relMove, s._isLiveMarket ? '오늘' : '최근');
    return `
      <div class="br-my-row${fl}" onclick="_brOpenStock('${_brEsc(s.ticker)}')" title="${_brEsc(rowTip)}" data-atr-tk="${_brEsc(s.ticker)}" data-atr-src="${vi.isAtr ? 'atr' : 'est'}" data-atr-val="${(vi.isAtr ? vi.rawVol : vi.estVol).toFixed(2)}">
        <div class="br-my-nm-w">
          <span class="br-my-src ${roleCls}">${s._role}</span>
          <span class="br-my-nm">${_brEsc(_brDispName(s))}</span>
        </div>
        <div class="br-my-icos">${icos}</div>
        <div class="br-my-px">
          <span class="br-my-p">${_brFmtPrice(s)}</span>
          <span class="br-my-c ${cls}">${s._pct >= 0 ? '+' : ''}${s._pct.toFixed(2)}%</span>
        </div>
      </div>`;
  }).join('') : '<div class="br-empty">표시할 종목이 없습니다.</div>';

  const moreBtn = mySorted.length > 6
    ? `<button type="button" class="br-more-btn" onclick="_brToggleShowAllMy()">${_bf.showAllMy ? '접기 ▴' : `나머지 ${mySorted.length - 6}개 더 보기 ▾`}</button>`
    : '';

  const sec4Title = isDemo
    ? (phase.key === 'us_open' ? '미국 대표 종목 한눈에' : '대표 종목 한눈에')
    : '내 종목 한눈에';
  const sec4Html = `
    <section class="br-card" id="br-sec-mystocks">
      <div class="br-sec-hd">
        <div class="br-sec-t">📋 ${sec4Title} <span class="br-sec-sub">${mySorted.length}종목 · 누르면 상세 팝업</span></div>
        <a class="br-link" onclick="switchView('${isDemo ? 'screener' : 'watchlist'}')">${isDemo ? '관심 추가 →' : '전체 보기 →'}</a>
      </div>
      <div class="br-my-list">${myRowsHtml}</div>
      ${moreBtn}
    </section>`;

  // 5. 📅 오늘·내일 (내 종목 실적 + 중요 경제지표만)
  const myTkSet = new Set(analyzed.map(s => s.ticker));
  const schRows = [];
  // 내 종목 실적 (0~2일)
  Object.entries(_bf.earnSoon || {}).forEach(([tk, e]) => {
    if (!e || e.days > 2) return;
    if (myTkSet.has(tk)) {
      const st = lk.byTicker.get(tk);
      const nm = st ? _brDispName(st) : tk;
      const when = e.days === 0 ? '오늘' : e.days === 1 ? '내일' : '모레';
      const tm = typeof koEarnTime === 'function' ? koEarnTime(e.time) : (e.time || '');
      schRows.push({
        sort: e.days * 10,
        cls: 'mine',
        dt: `${e.date.slice(5)} (${when})`,
        txt: `${nm}(${tk}) 실적 발표${tm ? ' · ' + tm : ''}`,
        badge: '<span class="br-badge br-b-pv">내 종목 실적</span>',
        ticker: tk,
      });
    }
  });
  // 중요 경제지표만 (오늘·내일 우선, 또는 high 중요도 최대 4건)
  (_bf.eco || [])
    .filter(e => e.is_today || e.is_tomorrow || e.days_until <= 2 || e.importance === 'high')
    .slice(0, 5)
    .forEach(e => {
      const when = e.is_today ? '오늘' : e.is_tomorrow ? '내일' : `D-${e.days_until}`;
      const nm = typeof koEcoEvent === 'function' ? koEcoEvent(e.event) : e.event;
      schRows.push({
        sort: (e.days_until ?? 9) * 10 + 1,
        cls: e.importance === 'high' ? 'hi' : '',
        dt: `${String(e.date || '').slice(5)} (${when})`,
        txt: `🇺🇸 ${nm}`,
        badge: e.importance === 'high' ? '<span class="br-badge br-b-red">중요</span>' : '<span class="br-badge br-b-muted">경제지표</span>',
        ticker: '',
      });
    });
  schRows.sort((a, b) => a.sort - b.sort);

  const sec5Html = `
    <section class="br-card" id="br-sec-schedule">
      <div class="br-sec-hd">
        <div class="br-sec-t">📅 오늘·내일 <span class="br-sec-sub">내 종목 실적 + 중요 경제지표</span></div>
        <a class="br-link" onclick="switchView('earnings')">실적발표 탭 →</a>
      </div>
      <div class="br-sch-list">
        ${schRows.length ? schRows.slice(0, 6).map(r => `
          <div class="br-sch-row ${r.cls}"${r.ticker ? ` onclick="_brOpenStock('${_brEsc(r.ticker)}')" style="cursor:pointer"` : ''}>
            <div class="br-sch-l">
              <span class="br-sch-dt">${_brEsc(r.dt)}</span>
              <span class="br-sch-txt">${_brApplyGloss(_brEsc(r.txt))}</span>
            </div>
            ${r.badge}
          </div>`).join('') : '<div class="br-empty">오늘·내일 예정된 내 종목 실적이나 중요 경제지표가 없어요.</div>'}
      </div>
    </section>`;

  // 6. 🎯 오늘 잡힌 신호 (내 종목 먼저 + 그 외 개수 + 조건검색 탭 링크)
  const mySigItems = [];
  analyzed.forEach(s => {
    const cs = ev.condByTk.get(s.ticker) || [];
    const ts = ev.techByTk.get(s.ticker) || [];
    cs.forEach(c => mySigItems.push({ ticker: s.ticker, name: _brDispName(s), tag: `조건: ${c.preset}`, cls: 'br-b-ok', pct: s._pct, mine: true }));
    ts.slice(0, 1).forEach(t => mySigItems.push({ ticker: s.ticker, name: _brDispName(s), tag: t.tag, cls: t.dir === 'up' ? 'br-b-up' : 'br-b-down', pct: s._pct, mine: true }));
  });
  // 내 종목 신호가 적으면 조건검색 상위 2건 보충 표시
  const otherCondCount = ev.allCondHits.filter(h => !myTkSet.has(h.ticker)).length;
  const ds = _bf.dailySig || {};
  const buyCnt = ((ds.us && ds.us.buy) || []).length + ((ds.kr && ds.kr.buy) || []).length;
  const sellCnt = ((ds.us && ds.us.sell) || []).length + ((ds.kr && ds.kr.sell) || []).length;
  const displaySigs = mySigItems.slice(0, 5);
  if (!displaySigs.length && ev.allCondHits.length) {
    ev.allCondHits.slice(0, 3).forEach(h => {
      displaySigs.push({ ticker: h.ticker, name: h.name, tag: h.preset, cls: 'br-b-muted', pct: h.chg ?? 0, mine: false });
    });
  }

  const sec6Html = `
    <section class="br-card" id="br-sec-signals">
      <div class="br-sec-hd">
        <div class="br-sec-t">🎯 오늘 잡힌 신호 <span class="br-sec-sub">내 종목 우선</span></div>
        <a class="br-link" onclick="_brOpenCond()">조건검색 탭 →</a>
      </div>
      <div class="br-sig-list">
        ${displaySigs.length ? displaySigs.map(x => {
          const c = x.pct > 0 ? 'up' : x.pct < 0 ? 'down' : 'flat';
          return `
            <div class="br-sig-row ${x.mine ? 'mine' : ''}" onclick="_brOpenStock('${_brEsc(x.ticker)}')">
              <div class="br-sig-l">
                ${x.mine ? `<span class="br-badge ${isDemo ? 'br-b-muted' : 'br-b-pv'}">${isDemo ? '대표' : '내 종목'}</span>` : ''}
                <span class="br-sig-nm">${_brEsc(x.name)}</span>
                <span class="br-badge ${x.cls}">${_brApplyGloss(_brEsc(x.tag))}</span>
              </div>
              <span class="br-my-c ${c}">${x.pct >= 0 ? '+' : ''}${Number(x.pct || 0).toFixed(2)}%</span>
            </div>`;
        }).join('') : '<div class="br-empty">오늘 내 종목에서 잡힌 조건검색·차트 신호가 아직 없어요.</div>'}
      </div>
      <div class="br-sig-sum">
        <span>그 외 시장: 조건검색 <b>${otherCondCount}건</b> · 일봉 매수 <b class="up">${buyCnt}</b> / 매도 <b class="down">${sellCnt}</b></span>
        <a class="br-link" onclick="_brSwitchSubtab('signals')">신호·스캐너 보기 →</a>
      </div>
    </section>`;

  // 7. 📰 시황 한 줄 (최신 일일 시황 판 선택: 날짜 → 저녁 > 아침 → 생성시각)
  const latestRep = _brPickLatestReport(_bf.reports);
  const latestRepBadge = _brReportBadgeLabel(latestRep);
  const sec7Html = latestRep ? `
    <section class="br-rep-bar" id="br-sec-report">
      <div class="br-rep-main">
        <span class="br-badge br-b-pv">${_brEsc(latestRepBadge)}</span>
        <span class="br-rep-h">${_brApplyGloss(_brEsc(latestRep.headline || '최신 시황 리포트를 확인해 보세요.'))}</span>
      </div>
      <a class="br-link" onclick="openDailyReport('${_brEsc(latestRep.id)}')">전문 보기 →</a>
    </section>` : `
    <section class="br-rep-bar" id="br-sec-report">
      <div class="br-rep-main">
        <span class="br-badge br-b-muted">📰 시황 한 줄</span>
        <span class="br-rep-h" style="color:var(--muted)">최신 일일 시황 리포트가 아직 없습니다.</span>
      </div>
      <a class="br-link" onclick="openDailyReport()">시황 탭 →</a>
    </section>`;

  // 고정 칸: 🇺🇸 반도체·나스닥100 (「⭐ 나에게 중요한 것」 아래 항상 노출)
  const semiRes = _brRenderSemiSection(lk, idxMap, phase);
  const secSemiHtml = semiRes.html;

  // 맨 아래 접힌 칸: 오늘 기록 N건 (BRL, 7일 보관)
  const logs = _brTodayLogs();
  const prevLogOpen = !!document.getElementById('br-log-details')?.open;
  const logHtml = `
    <details class="br-log-box" id="br-log-details"${prevLogOpen ? ' open' : ''}>
      <summary><span>📜 오늘 기록 <b id="br-log-cnt">${logs.length}건</b> <span class="br-sec-sub">(경보·신호·공시·큰 움직임 · 7일 보관)</span></span></summary>
      <div class="br-log-body" id="br-log-body">${_brRenderLogBody(logs)}</div>
    </details>`;

  root.innerHTML = `
    ${barHtml}
    ${alertHtml}
    ${sec1Html}
    ${sec2Html}
    <div class="br-grid-2">
      ${sec3Html}
      ${sec4Html}
    </div>
    ${secSemiHtml}
    <div class="br-grid-2">
      ${sec5Html}
      ${sec6Html}
    </div>
    ${sec7Html}
    ${logHtml}
  `;

  // 깜빡임 플래그는 1회 렌더 뒤 초기화
  _bf.flashTickers = {};
  _bf.flashIdx = {};

  // 내 종목(최대 40) 최근 14일 실제 ATR(%) 당일 1회 비동기 조회 (동시 3개 이하, BRA 캐시)
  _brScheduleAtr(items);

  // 반도체·나스닥100 큰 변동 종목 원인 기사 비동기 로드 (브리핑 탭 표시 중일 때만, 15분 캐시, 동시 3개 이하)
  _brScheduleSemiNews(semiRes.newsTargets);
}

function _brRenderLogBody(logs) {
  if (!logs.length) {
    return '<div class="br-empty">오늘 아직 쌓인 내 종목 기록이 없어요. 경보·신호·큰 움직임이 생기면 자동으로 쌓입니다.</div>';
  }
  const typeBadge = t => t === 'alert' ? '<span class="br-badge br-b-red">경보</span>'
    : t === 'signal' ? '<span class="br-badge br-b-ok">신호</span>'
    : t === 'disc' ? '<span class="br-badge br-b-pv">공시</span>'
    : '<span class="br-badge br-b-warn">변동</span>';
  return `
    <div class="br-log-list">
      ${logs.map(x => `
        <div class="br-log-item">
          <span class="br-log-tm">${_brEsc(x.hm)}</span>
          ${typeBadge(x.type)}
          <span class="br-log-txt">${_brEsc(x.text)}</span>
        </div>`).join('')}
    </div>
    <div class="br-log-foot">
      <span>이 기기 브라우저(BRL)에 최근 7일간 자동 저장</span>
      <button type="button" class="br-btn" onclick="_brClearTodayLogs()">오늘 기록 비우기</button>
    </div>`;
}

function _brRenderLog() {
  const logs = _brTodayLogs();
  const cnt = document.getElementById('br-log-cnt');
  const body = document.getElementById('br-log-body');
  if (cnt) cnt.textContent = `${logs.length}건`;
  if (body) body.innerHTML = _brRenderLogBody(logs);
}

// ── UI 인터랙션 헬퍼 ───────────────────────────────────────────────────────────
function _brToggleSemiFold() {
  _bf.semiCollapsed = !_bf.semiCollapsed;
  _brRenderNow();
}
function _brToggleShowAllMy() {
  _bf.showAllMy = !_bf.showAllMy;
  _brRenderNow();
}
function _brToggleMoreAlerts() {
  _bf.showAllAlerts = !_bf.showAllAlerts;
  _brRenderNow();
}
function _brDismissAlerts() {
  const lk = _brStockLookup();
  const phase = _brMarketPhase();
  const { items } = _brCollectStocks(lk, phase);
  const { alerts } = _brAnalyzeStocks(items, _brBuildEventMaps(lk), phase);
  alerts.forEach(a => _bf.dismissedAlerts.add(a.id));
  _brRenderNow();
}

async function _brOpenStock(ticker) {
  if (!ticker) return;
  const isKr = isKrTicker(ticker);
  if (isKr) {
    if ((!window._krStocks || !window._krStocks.length) && _bf.krStocks.length) window._krStocks = _bf.krStocks;
    if (typeof openKrStockModal === 'function' && window._krStocks && window._krStocks.some(x => x.ticker === ticker)) {
      openKrStockModal(ticker);
      return;
    }
  } else {
    if ((!window._scStocks || !window._scStocks.length) && _bf.usStocks.length) window._scStocks = _bf.usStocks;
    if (typeof openStockModal === 'function' && window._scStocks && window._scStocks.some(x => x.ticker === ticker)) {
      openStockModal(ticker);
      return;
    }
  }
  if (typeof navigateToChart === 'function') navigateToChart(ticker);
}

function _brOpenCond() {
  if (typeof toggleCondDock === 'function' && window.innerWidth > 760) {
    toggleCondDock(true);
  } else if (typeof switchView === 'function') {
    switchView('cond');
  }
}

// ── 초보자 용어 점선 밑줄 팝오버 & 용어집 모달 ────────────────────────────────
let _brGlossInited = false;
function _brInitGloss() {
  if (_brGlossInited) return;
  _brGlossInited = true;
  try { _bf.glossOn = localStorage.getItem(_BRG_KEY) !== '0'; } catch { _bf.glossOn = true; }
  document.body.classList.toggle('br-no-gloss', !_bf.glossOn);

  // 팝오버 요소 1회 생성
  let pop = document.getElementById('br-gloss-pop');
  if (!pop) {
    pop = document.createElement('div');
    pop.id = 'br-gloss-pop';
    pop.setAttribute('role', 'tooltip');
    document.body.appendChild(pop);
  }

  const showPop = (el) => {
    if (!_bf.glossOn || !el) return;
    const item = _BR_GLOSS_MAP.get(el.dataset.gk);
    if (!item) return;
    pop.innerHTML = `<b>${_brEsc(item.k)}</b>${_brEsc(item.d)}<div class="gp-ex">💡 ${_brEsc(item.e)}</div>`;
    pop.style.display = 'block';
    const r = el.getBoundingClientRect();
    const pw = pop.offsetWidth || 270, ph = pop.offsetHeight || 110;
    const left = Math.max(12, Math.min(window.innerWidth - pw - 12, r.left));
    const top = (r.bottom + 8 + ph > window.innerHeight - 12) ? Math.max(12, r.top - ph - 8) : (r.bottom + 8);
    pop.style.left = left + 'px';
    pop.style.top = top + 'px';
  };
  const hidePop = () => { pop.style.display = 'none'; };

  document.addEventListener('mouseover', e => {
    const g = e.target.closest?.('.br-gloss');
    if (g) showPop(g);
  });
  document.addEventListener('mouseout', e => {
    if (e.target.closest?.('.br-gloss')) hidePop();
  });
  document.addEventListener('click', e => {
    const g = e.target.closest?.('.br-gloss');
    if (g && _bf.glossOn) {
      e.stopPropagation();
      showPop(g);
      return;
    }
    if (!e.target.closest?.('#br-gloss-pop')) hidePop();
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') { hidePop(); _brCloseGlossModal(); }
  });
}

function _brToggleGloss() {
  _bf.glossOn = !_bf.glossOn;
  try { localStorage.setItem(_BRG_KEY, _bf.glossOn ? '1' : '0'); } catch {}
  document.body.classList.toggle('br-no-gloss', !_bf.glossOn);
  const btn = document.getElementById('br-gloss-toggle');
  if (btn) {
    btn.classList.toggle('on', _bf.glossOn);
    btn.textContent = `📖 용어 밑줄 ${_bf.glossOn ? 'ON' : 'OFF'}`;
  }
}

function _brOpenGlossModal() {
  let m = document.getElementById('br-gloss-modal');
  if (!m) {
    m = document.createElement('div');
    m.id = 'br-gloss-modal';
    m.innerHTML = `
      <div class="br-gm-card">
        <div class="br-gm-hd">
          <b>📖 초보자 금융 용어집 (${_BR_GLOSSARY.length}개)</b>
          <button type="button" class="br-btn" onclick="_brCloseGlossModal()">닫기 ✕</button>
        </div>
        <input type="search" id="br-gm-q" class="br-gm-search" placeholder="용어 검색 (예: 수급, 공매도, FOMC, 갭 상승…)" oninput="_brFilterGloss(this.value)">
        <div class="br-gm-list" id="br-gm-list"></div>
      </div>`;
    m.addEventListener('click', e => { if (e.target === m) _brCloseGlossModal(); });
    document.body.appendChild(m);
  }
  const inp = document.getElementById('br-gm-q');
  if (inp) inp.value = '';
  _brFilterGloss('');
  m.classList.add('open');
}

function _brCloseGlossModal() {
  const m = document.getElementById('br-gloss-modal');
  if (m) m.classList.remove('open');
}

function _brFilterGloss(q) {
  const list = document.getElementById('br-gm-list');
  if (!list) return;
  const kw = String(q || '').trim().toLowerCase();
  const rows = kw
    ? _BR_GLOSSARY.filter(([k, d, e]) => (k + ' ' + d + ' ' + e).toLowerCase().includes(kw))
    : _BR_GLOSSARY;
  list.innerHTML = rows.length ? rows.map(([k, d, e]) => `
    <div class="br-gm-item">
      <div class="br-gm-k">${_brEsc(k)}</div>
      <div class="br-gm-d">${_brEsc(d)}</div>
      <div class="br-gm-e">💡 ${_brEsc(e)}</div>
    </div>`).join('') : '<div class="br-empty">검색 결과가 없습니다.</div>';
}

/* ═══════════════════════════════════════════════════════════════
   기존 [🎯 신호·스캐너] 탭 기능 보존 (지우지 않고 유지)
   ═══════════════════════════════════════════════════════════════ */

let _vbTurns = [];
let _vbIndex = 0;
let _vbAudio = null;
let _vbPlaying = false;
let _vbSpeed = 1;
let _vbDurations = [];
let _vbAvgDuration = 6;

async function loadVoiceBriefing() {
  try {
    const data = await api('/api/voice-briefing');
    const card  = document.getElementById('voice-briefing-card');
    const empty = document.getElementById('voice-briefing-empty');
    if (!card || !empty) return;
    // 꺼져 있거나 대본이 없으면 첫 화면·스캐너 탭 모두 숨김 유지
    if (!data.turns || !data.turns.length) {
      card.classList.add('br-hidden');
      empty.classList.add('br-hidden');
      return;
    }
    _vbTurns = data.turns;
    _vbDurations = new Array(_vbTurns.length).fill(null);
    card.classList.remove('br-hidden');
    card.style.display = '';
    empty.classList.add('br-hidden');
    _renderVbScript();
    _initVbControls();
    _vbPreloadDurations();
  } catch {}
}

function _vbPreloadDurations() {
  _vbTurns.forEach((t, i) => {
    const probe = new Audio();
    probe.preload = 'metadata';
    probe.src = `/api/voice-briefing/audio/${t.audio_file}`;
    probe.addEventListener('loadedmetadata', () => {
      _vbDurations[i] = probe.duration;
      const known = _vbDurations.filter(d => d != null);
      if (known.length) _vbAvgDuration = known.reduce((a, b) => a + b, 0) / known.length;
    });
  });
}

function _vbElapsedBefore(idx) {
  let sec = 0;
  for (let i = 0; i < idx; i++) sec += _vbDurations[i] != null ? _vbDurations[i] : _vbAvgDuration;
  return sec;
}

function _vbTotalDuration() {
  return _vbDurations.reduce((sum, d) => sum + (d != null ? d : _vbAvgDuration), 0);
}

let _vbControlsInited = false;
function _initVbControls() {
  if (_vbControlsInited) return;
  _vbControlsInited = true;

  document.getElementById('vb-play-btn')?.addEventListener('click', _toggleVbPlay);

  document.querySelectorAll('.vb-speed-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.vb-speed-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      _vbSpeed = parseFloat(btn.dataset.speed);
      if (_vbAudio) _vbAudio.playbackRate = _vbSpeed;
    });
  });

  document.getElementById('vb-script-toggle')?.addEventListener('click', () => {
    const panel = document.getElementById('vb-script-panel');
    if (!panel) return;
    const open = panel.style.display === 'none';
    panel.style.display = open ? '' : 'none';
    const tg = document.getElementById('vb-script-toggle');
    if (tg) tg.textContent = open ? '대본 숨기기 ▴' : '대본 보기 ▾';
  });
}

function _renderVbScript() {
  const panel = document.getElementById('vb-script-panel');
  if (!panel) return;
  panel.innerHTML = _vbTurns.map((t, i) => `
    <div class="vb-turn ${t.speaker}" data-idx="${i}">
      <span class="vb-turn-speaker">${t.speaker === 'host' ? '수아' : '재윤'}</span>
      <span class="vb-turn-text">${_brEsc(t.text)}</span>
    </div>`).join('');
}

function _toggleVbPlay() {
  if (_vbPlaying) {
    _vbAudio?.pause();
    _vbSetPlaying(false);
  } else {
    _vbPlayFrom(_vbIndex);
  }
}

function _vbPlayFrom(idx) {
  if (idx >= _vbTurns.length) {
    _vbSetPlaying(false);
    _vbIndex = 0;
    const pf = document.getElementById('vb-progress-fill');
    if (pf) pf.style.width = '0%';
    return;
  }
  _vbIndex = idx;
  const turn = _vbTurns[idx];
  _vbAudio = new Audio(`/api/voice-briefing/audio/${turn.audio_file}`);
  _vbAudio.playbackRate = _vbSpeed;
  _vbAudio.addEventListener('timeupdate', _vbUpdateProgress);
  _vbAudio.addEventListener('ended', () => _vbPlayFrom(_vbIndex + 1));
  _vbAudio.play();
  _vbSetPlaying(true);
  _vbHighlightTurn(idx);
}

function _vbSetPlaying(playing) {
  _vbPlaying = playing;
  const b = document.getElementById('vb-play-btn');
  if (b) b.textContent = playing ? '⏸' : '▶';
}

function _vbUpdateProgress() {
  if (!_vbAudio) return;
  const elapsed = _vbElapsedBefore(_vbIndex) + _vbAudio.currentTime;
  const total = _vbTotalDuration() || 1;
  const pf = document.getElementById('vb-progress-fill');
  if (pf) pf.style.width = `${Math.min(100, elapsed / total * 100)}%`;
  const totalSec = Math.round(elapsed);
  const m = Math.floor(totalSec / 60), s = totalSec % 60;
  const tm = document.getElementById('vb-time');
  if (tm) tm.textContent = `${m}:${String(s).padStart(2, '0')}`;
}

function _vbHighlightTurn(idx) {
  document.querySelectorAll('.vb-turn').forEach(el => el.classList.remove('active'));
  const el = document.querySelector(`.vb-turn[data-idx="${idx}"]`);
  if (el) el.classList.add('active');
}

// 12-13 국내 종목은 이름을 크게·코드(6자리)를 작게 — 「380540.KQ 옵티코어」가 겹치고 숫자가 앞에 서던 것
function _brTkNm(s) {
  const t = String(s.ticker || '');
  const m = t.match(/^(\d{6})\.K[SQ]$/);
  if (m) return `<span class="brief-signal-ticker br-kr-nm">${_briefName(s) || m[1]}</span><span class="brief-signal-name br-kr-code">${m[1]}</span>`;
  return `<span class="brief-signal-ticker">${t}</span><span class="brief-signal-name">${_briefName(s)}</span>`;
}

async function loadCandlePatterns() {
  try {
    const data = await api('/api/candle-patterns');
    _renderPatternList('brief-pattern-us-bullish', data.us?.bullish);
    _renderPatternList('brief-pattern-us-bearish', data.us?.bearish);
    _renderPatternList('brief-pattern-kr-bullish', data.kr?.bullish);
    _renderPatternList('brief-pattern-kr-bearish', data.kr?.bearish);
  } catch {}
}

function _renderPatternList(elId, items, label) {
  const el = document.getElementById(elId);
  if (!el) return;
  if (!items || !items.length) {
    el.innerHTML = '<div class="brief-empty">해당 항목이 없습니다.</div>';
    return;
  }
  el.innerHTML = items.map(s => `
    <div class="brief-signal-item" onclick="navigateToChart('${s.ticker}')">
      <span class="brief-signal-term term-pattern">${label || koPattern(s.pattern)}</span>
      ${_brTkNm(s)}
      ${_fmtSignalPct(s.change_pct)}
    </div>`).join('');
}

async function loadRsiDivergence() {
  try {
    const data = await api('/api/rsi-divergence');
    _renderPatternList('brief-rsidiv-us-bullish', data.us?.bullish, '상승형');
    _renderPatternList('brief-rsidiv-us-bearish', data.us?.bearish, '하락형');
    _renderPatternList('brief-rsidiv-kr-bullish', data.kr?.bullish, '상승형');
    _renderPatternList('brief-rsidiv-kr-bearish', data.kr?.bearish, '하락형');
  } catch {}
}

async function loadVolumeSurges() {
  try {
    const data = await api('/api/volume-surges');
    _renderVolumeList('brief-volume-us', data.us);
    _renderVolumeList('brief-volume-kr', data.kr);
  } catch {}
}

function _renderVolumeList(elId, items) {
  const el = document.getElementById(elId);
  if (!el) return;
  if (!items || !items.length) {
    el.innerHTML = '<div class="brief-empty">해당 종목이 없습니다.</div>';
    return;
  }
  el.innerHTML = items.map(s => `
    <div class="brief-signal-item" onclick="navigateToChart('${s.ticker}')">
      <span class="brief-signal-term term-vol">×${s.volume_ratio}</span>
      ${_brTkNm(s)}
      ${_fmtSignalPct(s.change_pct)}
    </div>`).join('');
}

async function loadEarningsSignals() {
  try {
    const data = await api('/api/earnings-signals');
    renderEarningsSignals(data);
  } catch {}
}

function renderEarningsSignals(items) {
  const el = document.getElementById('brief-earnings-signals');
  if (!el) return;
  if (!items || !items.length) {
    el.innerHTML = '<div class="brief-empty">해당하는 종목이 없습니다.</div>';
    return;
  }
  el.innerHTML = items.map(s => {
    const dirCls   = s.direction === 'buy' ? 'buy' : 'sell';
    const dirLabel = s.direction === 'buy' ? '▲매수' : '▼매도';
    return `
    <div class="brief-signal-item" onclick="navigateToChart('${s.ticker}')">
      <span class="brief-signal-date">${s.date} ${koEarnTime(s.time)}</span>
      <span class="brief-signal-term term-${s.term}">${s.term}</span>
      ${_brTkNm(s)}
      <span class="brief-signal-dir ${dirCls}">${dirLabel}</span>
      ${_fmtSignalPct(s.change_pct)}
    </div>`;
  }).join('');
}

async function load52wMovers() {
  try {
    const data = await api('/api/52w-movers');
    render52wMovers('us', data.us);
    render52wMovers('kr', data.kr);
  } catch {}
}

function _render52wList(elId, items) {
  const el = document.getElementById(elId);
  if (!el) return;
  if (!items || !items.length) {
    el.innerHTML = '<div class="brief-empty">해당 종목이 없습니다.</div>';
    return;
  }
  el.innerHTML = items.map(s => `
    <div class="brief-signal-item" onclick="navigateToChart('${s.ticker}')">
      <span class="brief-signal-term term-52w">${s.pos}%</span>
      ${_brTkNm(s)}
      ${_fmtSignalPct(s.change_pct)}
    </div>`).join('');
}

function render52wMovers(market, data) {
  data = data || { near_high: [], near_low: [] };
  _render52wList(`brief-52w-${market}-high`, data.near_high);
  _render52wList(`brief-52w-${market}-low`,  data.near_low);
}

async function loadDailySignals() {
  try {
    const data = await api('/api/daily-signals');
    _bf.dailySig = data;
    _lastDailySignals.us = data.us;
    _lastDailySignals.kr = data.kr;
    renderDailySignals('us', data.us);
    renderDailySignals('kr', data.kr);
    _renderHeldTop();
    const inv = data.kr_investor_leaders || {};
    _renderInvestorList('brief-investor-buy',  inv.buy,  15);
    _renderInvestorList('brief-investor-sell', inv.sell, 15);
  } catch {}
}

function _fmtForeignNet(n) {
  const v = n || 0;
  const abs = Math.abs(v);
  const label = abs >= 1e6 ? (abs / 1e6).toFixed(1) + 'M주' : abs >= 1e3 ? (abs / 1e3).toFixed(0) + 'K주' : abs + '주';
  return (v >= 0 ? '+' : '-') + label;
}

function _renderInvestorList(elId, items, limit = 15) {
  const el = document.getElementById(elId);
  if (!el) return;
  if (!items || !items.length) {
    el.innerHTML = '<div class="brief-empty">데이터가 없습니다.</div>';
    return;
  }
  el.innerHTML = items.slice(0, limit).map(s => `
    <div class="brief-signal-item" onclick="navigateToChart('${s.ticker}')">
      ${_brTkNm(s)}
      <span class="brief-signal-pct ${s.foreign_net >= 0 ? 'up' : 'down'}">${_fmtForeignNet(s.foreign_net)}</span>
      ${_fmtSignalPct(s.change_pct)}
    </div>`).join('');
}

function _renderHeldTop() {
  const el = document.getElementById('brief-held-top');
  if (!el) return;
  const tag = (arr, flag, dir) => (arr || []).map(s => ({ ...s, _flag: flag, _dir: dir }));
  const all = [
    ...tag((_lastDailySignals.us || {}).buy,  '🇺🇸', 'buy'),
    ...tag((_lastDailySignals.us || {}).sell, '🇺🇸', 'sell'),
    ...tag((_lastDailySignals.kr || {}).buy,  '🇰🇷', 'buy'),
    ...tag((_lastDailySignals.kr || {}).sell, '🇰🇷', 'sell'),
  ].filter(s => s.held_days != null && !s.is_new);
  all.sort((a, b) => b.held_days - a.held_days);
  const top = all.slice(0, 10);
  if (!top.length) {
    el.innerHTML = '<div class="brief-empty">연속 유지 중인 신호가 없습니다.</div>';
    return;
  }
  el.innerHTML = top.map(s => `
    <div class="brief-signal-item" onclick="navigateToChart('${s.ticker}')">
      <span class="brief-signal-term term-${s.term}">${s.term}</span>
      <span class="brief-signal-ticker">${s._flag} ${s.ticker}</span>
      <span class="brief-signal-name">${_briefName(s)}</span>
      <span class="brief-signal-dir ${s._dir}">${s._dir === 'buy' ? '▲매수' : '▼매도'}</span>
      <span class="brief-held-badge">${s.held_days}일째</span>
    </div>`).join('');
}

function _fmtSignalPct(pct) {
  const v = pct || 0;
  const cls = v >= 0 ? 'up' : 'down';
  return `<span class="brief-signal-pct ${cls}">${v >= 0 ? '+' : ''}${v.toFixed(2)}%</span>`;
}

function _renderSignalList(elId, items, limit = 10) {
  const el = document.getElementById(elId);
  if (!el) return;
  if (!items || !items.length) {
    el.innerHTML = '<div class="brief-empty">오늘은 신호가 없습니다.</div>';
    return;
  }
  el.innerHTML = items.slice(0, limit).map(s => `
    <div class="brief-signal-item" onclick="navigateToChart('${s.ticker}')">
      <span class="brief-signal-term term-${s.term}">${s.term}</span>
      ${_brTkNm(s)}
      ${_heldBadgeHtml(s)}
      ${_fmtSignalPct(s.change_pct)}
    </div>`).join('');
}

function renderDailySignals(market, data) {
  data = data || { buy: [], sell: [] };
  const sell = _hideWeakSell[market] ? (data.sell || []).filter(s => Math.abs(s.score) !== 2) : data.sell;
  _renderSignalList(`brief-signals-${market}-buy`,  data.buy, 10);
  _renderSignalList(`brief-signals-${market}-sell`, sell,     10);
  _renderSignalList(`brief-fullsignal-${market}-buy`,  data.buy,  20);
  _renderSignalList(`brief-fullsignal-${market}-sell`, data.sell, 20);
}

async function loadBriefFearGreed() {
  try {
    const data = await api('/api/fear-greed');
    renderBriefFearGreed(data);
  } catch {}
}

function _fgScoreToRating(score) {
  if (score <= 25) return 'Extreme Fear';
  if (score <= 44) return 'Fear';
  if (score <= 55) return 'Neutral';
  if (score <= 75) return 'Greed';
  return 'Extreme Greed';
}

function _fgCls(rating) {
  return 'fg-' + (rating || '').toLowerCase().replace(/\s+/g, '-');
}

function renderBriefFearGreed(data) {
  if (!data || data.score == null) return;
  // 12-13 홈 공포·탐욕 상세 창과 같은 모양(5색 게이지·점수·전일/1주/1개월/1년) — 누르면 홈과 같은 상세 창
  const card = document.querySelector('#br-scanner-panel .brief-fg-card') || document.querySelector('.brief-fg-card');
  if (!card || typeof _fgGaugeSvg !== 'function') return;
  const v = +data.score;
  const prev = [['전일', data.prev_close], ['1주 전', data.prev_1w], ['1개월 전', data.prev_1m], ['1년 전', data.prev_1y]];
  card.classList.add('br-fg-home');
  card.innerHTML = `<div class="brief-card-title">${_fgEmoji(v)} 공포·탐욕 지수 <button type="button" class="br-fg-more">자세히 ›</button></div>
    <div class="fg-m-top">${_fgGaugeSvg(v)}
      <div><div class="fg-m-big" style="color:${_fgColor(v)}">${v.toFixed(1)}</div><div class="fg-m-rating" style="color:${_fgColor(v)}">${_fgEmoji(v)} ${_fgKo(v)}</div></div>
      <div class="fg-m-prev">${prev.map(([k, x]) => x == null ? '' : `<div class="fg-m-pv"><div class="l">${k}</div><div class="v" style="color:${_fgColor(x)}">${(+x).toFixed(1)}</div><div class="r" style="color:${_fgColor(x)}">${_fgKo(x)}</div></div>`).join('')}</div>
    </div>`;
  card.onclick = () => {
    if (typeof _homeFg !== 'undefined' && !_homeFg) _homeFg = data;
    const ov = document.getElementById('fg-modal');
    if (ov && ov.parentElement !== document.body) document.body.appendChild(ov);   // 홈 화면 안에 있으면 숨은 채라 밖으로
    if (ov && !ov._brBound) {   // 홈 배지를 아직 안 그렸으면 닫기도 여기서 연결
      ov._brBound = true;
      document.getElementById('fg-modal-close')?.addEventListener('click', () => { ov.hidden = true; });
      ov.addEventListener('click', e => { if (e.target === ov) ov.hidden = true; });
      document.addEventListener('keydown', e => { if (e.key === 'Escape' && !ov.hidden) ov.hidden = true; });
    }
    if (typeof _openFgModal === 'function') _openFgModal();
  };
}

async function loadBrief() {
  const el = document.getElementById('brief-stories');
  if (el) el.innerHTML = '<div class="brief-loading">불러오는 중…</div>';
  try {
    const data = await api('/api/brief?period=' + _briefPeriod);
    renderBrief(data);
  } catch {
    if (el) el.innerHTML = '<div class="brief-loading">불러오지 못했습니다.</div>';
  }
}

function renderBrief(data) {
  const m = data.mood || {};
  const setTxt = (id, v) => { const e = document.getElementById(id); if (e) e.textContent = v; };
  const setW   = (id, v) => { const e = document.getElementById(id); if (e) e.style.width = v; };
  setTxt('brief-mood-label', m.label ? koMood(m.label) : '—');
  setW('brief-bar-pos',  (m.positive || 0) + '%');
  setW('brief-bar-neut', (m.neutral  || 0) + '%');
  setW('brief-bar-neg',  (m.negative || 0) + '%');
  setTxt('brief-pct-pos',  (m.positive || 0) + '% 강세');
  setTxt('brief-pct-neut', (m.neutral  || 0) + '% 중립');
  setTxt('brief-pct-neg',  (m.negative || 0) + '% 약세');
  setTxt('brief-item-count', `${data.total_items}건 (뉴스 ${data.news_count} · 리포트 ${data.report_count})`);
  setTxt('brief-updated', new Date().toLocaleTimeString('ko-KR'));

  const tickerWrap = document.getElementById('brief-tickers');
  if (tickerWrap) {
    if (!data.top_tickers || !data.top_tickers.length) {
      tickerWrap.innerHTML = '<span class="brief-empty">데이터가 없습니다.</span>';
    } else {
      tickerWrap.innerHTML = data.top_tickers.map(t =>
        `<span class="brief-ticker-tag" onclick="navigateToChart('${t.ticker}')">
           ${t.ticker} <span class="brief-ticker-count">${t.count}</span>
         </span>`
      ).join('');
    }
  }
  renderBriefStories('brief-stories', data.top_stories);
  renderBriefStories('brief-reports', data.report_highlights);
}

function renderBriefStories(elId, items) {
  const el = document.getElementById(elId);
  if (!el) return;
  if (!items || !items.length) {
    el.innerHTML = '<div class="brief-empty">이 기간에 해당하는 항목이 없습니다.</div>';
    return;
  }
  const sentColor = s => s === 'positive' ? 'var(--up)' : s === 'negative' ? 'var(--down)' : 'var(--muted)';
  el.innerHTML = items.map(item => {
    const badge = item.report_type
      ? `<span class="brief-rtype-badge">${koReportType(item.report_type)}</span>` : '';
    const tickerBadge = item.ticker
      ? `<span class="brief-ticker-inline" onclick="event.stopPropagation();navigateToChart('${item.ticker}')">${item.ticker}</span>`
      : '';
    return `
      <div class="brief-story-item" onclick="window.open('${item.url}','_blank')">
        <span class="brief-sentiment-dot" style="background:${sentColor(item.sentiment)}"></span>
        <div class="brief-story-body">
          <div class="brief-story-title">${item.title}</div>
          <div class="brief-story-meta">
            ${badge}
            <span class="news-source">${item.source}</span>
            <span>${item.time}</span>
            ${tickerBadge}
          </div>
        </div>
      </div>`;
  }).join('');
}
