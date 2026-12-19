/* ═══════════════════════════════════════════════════════════════
   chart.js — Lightweight Charts 캔들스틱 차트 (실시간 갱신)
   ═══════════════════════════════════════════════════════════════ */

let _lwChart        = null;
// 차트 색 (12-10 밝은 회색 — 사용자 확정). 차트 탭 안 모든 차트가 여기서 색을 가져간다
const _CH = { bg: '#eceef1', fg: '#333a44', grid: '#d9dce1', border: '#c5cad1', cross: '#8a929c',
  up: '#e8202f', dn: '#1d62d8', band: 'rgba(120,80,200,0.08)', volUp: 'rgba(232,32,47,0.30)', volDn: 'rgba(29,98,216,0.30)' };
let _candleSeries   = null;
let _volSeries      = null;
let _currentTicker  = null;
let _currentPeriod  = '1y';
let _currentCustomYears = null; // 기간 직접 입력(연수) — period 버튼과 상호 배타
let _currentInterval = '1d';
let _chartType      = 'candle';  // 차트 종류: candle | line | bar
let _scaleMode      = 'auto';    // 세로 범위: auto(캔들 기준) | all(지표 포함) | log | pct
let _volBarMode     = 'vol';     // 아래 막대: vol(거래량) | amt(거래대금 추정) — 11-17
const _RIGHT_PAD_BARS = 10;      // 처음 화면에서 마지막 봉 오른쪽에 둘 빈 칸 수(파란점선 미래 일부가 보이는 정도)

// 차트 보기 설정 저장 — localStorage 'CHV' = { iv, period, years, type, scale, vb }
const _CHV_KEY = 'CHV';
const _CHV_INTERVALS = ['1m', '5m', '15m', '30m', '60m', '1d', 'mo', 'yr'];
(function _loadChartView() {
  try {
    const v = JSON.parse(localStorage.getItem(_CHV_KEY) || 'null');
    if (!v || typeof v !== 'object') return;
    if (_CHV_INTERVALS.includes(v.iv)) _currentInterval = v.iv;
    if (['1mo', '3mo', '6mo', '1y', '2y'].includes(v.period)) _currentPeriod = v.period;
    if (Number.isInteger(v.years) && v.years >= 1 && v.years <= 30) _currentCustomYears = v.years;
    if (['candle', 'line', 'bar'].includes(v.type)) _chartType = v.type;
    if (['auto', 'all', 'log', 'pct'].includes(v.scale)) _scaleMode = v.scale;
    if (['vol', 'amt'].includes(v.vb)) _volBarMode = v.vb;
  } catch {}
})();
function _saveChartView() {
  try {
    localStorage.setItem(_CHV_KEY, JSON.stringify({
      iv: _currentInterval, period: _currentPeriod, years: _currentCustomYears, type: _chartType, scale: _scaleMode,
      vb: _volBarMode,
    }));
  } catch {}
}

// ── 거래량·거래대금 (11-17) ─────────────────────────────────────────────────
// 거래대금은 서버에 따로 없어 봉마다 대표가((고+저+종)÷3) × 거래량으로 추정한다(거래소 공식 값과 몇 % 차이 가능).
function _barAmt(d) { return ((d.high + d.low + d.close) / 3) * (d.volume || 0); }
function _volBarVal(d) { return _volBarMode === 'amt' ? _barAmt(d) : (d.volume || 0); }
function _volPoint(d) {
  return { time: d.time, value: _volBarVal(d), color: d.close >= d.open ? _CH.volUp : _CH.volDn };
}
function _fmtAmt(v, isKr) {
  if (!v) return '—';
  if (isKr) {
    if (v >= 1e12) return (v / 1e12).toFixed(2) + '조원';
    if (v >= 1e8)  return Math.round(v / 1e8).toLocaleString() + '억원';
    if (v >= 1e4)  return Math.round(v / 1e4).toLocaleString() + '만원';
    return Math.round(v).toLocaleString() + '원';
  }
  if (v >= 1e12) return '$' + (v / 1e12).toFixed(2) + 'T';
  if (v >= 1e9)  return '$' + (v / 1e9).toFixed(2) + 'B';
  if (v >= 1e6)  return '$' + (v / 1e6).toFixed(1) + 'M';
  if (v >= 1e3)  return '$' + (v / 1e3).toFixed(1) + 'K';
  return '$' + Math.round(v).toLocaleString();
}
function _fmtVolN(v, isKr) {
  if (!v) return '—';
  if (!isKr) return fmtVol(v);
  if (v >= 1e8) return (v / 1e8).toFixed(2) + '억주';
  if (v >= 1e4) return Math.round(v / 1e4).toLocaleString() + '만주';
  return v.toLocaleString() + '주';
}
// 봉 i의 앞 n개(자기 제외) 평균 — 오늘 거래가 평소의 몇 배인지 볼 때 쓴다
function _avgBefore(arr, i, n, f) {
  if (i < n) return null;
  let sum = 0;
  for (let k = i - n; k < i; k++) sum += f(arr[k]);
  return sum / n;
}
function _barTimeLabel(t) {
  if (typeof t === 'string') return t.slice(2).replace(/-/g, '.');          // 26.11.16
  const d = new Date(t * 1000);
  return `${d.getMonth() + 1}/${d.getDate()} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`;
}

// 라이브러리 시간 값(문자열·{year,month,day}·초)을 _barTimeLabel 형식으로
function _lwTimeFmt(t) {
  if (t && typeof t === 'object') return `${String(t.year).slice(2)}.${String(t.month).padStart(2, '0')}.${String(t.day).padStart(2, '0')}`;
  return _barTimeLabel(t);
}

// 시간 눈금도 같은 기준(이 기기 시각, 한국이면 KST) — QA65 T1: 라이브러리 기본 눈금은 UTC라 분봉에서 십자선과 9시간 달랐음.
// 일봉(문자열·{year,month,day})은 null → 라이브러리 기본(10월·2027년) 그대로.
function _lwTickFmt(t, type) {
  if (typeof t !== 'number') return null;
  const d = new Date(t * 1000), p2 = n => String(n).padStart(2, '0');
  if (type === 0) return String(d.getFullYear());
  if (type === 1) return `${d.getMonth() + 1}월`;
  if (type === 2) return `${d.getDate()}일`;
  return `${p2(d.getHours())}:${p2(d.getMinutes())}${type === 4 ? ':' + p2(d.getSeconds()) : ''}`;
}
const _LW_LOC = { localization: { timeFormatter: _lwTimeFmt } };

// 차트 왼쪽 위 작은 글자: 마우스가 가리킨 봉(없으면 마지막 봉)의 거래량·거래대금·평소 대비 배수
let _volLegendEl = null;
// 12-19 사용자 「선을 갖다 대면 등락 퍼센트가 보이면」: 가리킨 봉의 가격·전 봉 대비 등락
let _pxLegendEl = null;
let _pinnedBar  = null;
let _pinnedTime = null;
let _xhPctEl    = null;
function _updateXhPct(y) {
  const el = _xhPctEl;
  if (!el) return;
  if (y == null && _pinnedTime != null) {   // 톡 고정 중이면 그 봉 종가 높이
    const d = _lastOhlcv.find(b => b.time === _pinnedTime);
    const vr = d && _lwChart.timeScale().getVisibleLogicalRange(), k = d ? _lastOhlcv.indexOf(d) : -1;
    if (d && vr && k >= vr.from && k <= vr.to) y = _candleSeries.priceToCoordinate(d.close);   // 고정 봉이 옆으로 밀려 안 보이면 숨김
  }
  if (y == null || _compareMode || !_candleSeries) { el.hidden = true; return; }
  const price = _candleSeries.coordinateToPrice(y), c = _vsNow(price);
  if (price == null || c == null) { el.hidden = true; return; }
  const H = el.parentElement ? el.parentElement.clientHeight : 0;
  if (y < 0 || (H && y > H)) { el.hidden = true; return; }   // QA68 X1: 고정 봉이 밀리거나 확대돼 화면 밖이면 숨김
  let psW = 56; try { psW = _lwChart.priceScale('right').width() || psW; } catch {}
  el.hidden = false;
  el.className = 'chart-xh-pct ' + (Math.abs(c) < 0.005 ? 'flat' : c > 0 ? 'up' : 'down');
  // X4: % 눈금(첫 봉 대비)과 헷갈리지 않게 그때는 「현재가」를 붙임
  el.textContent = `${_scaleMode === 'pct' ? '현재가 ' : ''}${c > 0 ? '+' : ''}${c.toFixed(2)}%`;
  el.style.right = (psW + 36) + 'px';   // X3: 줄 끝 이평선 숫자 칩(20·60, 약 30px)을 덮지 않게 그 왼쪽
  el.style.top = Math.max(0, Math.min(y - 10, (H || 9999) - 20)) + 'px';   // X2: 위·아래 끝에서 잘리지 않게
}   // QA67 P2: 봉 번호 대신 시간으로 기억(앞 봉이 빠진 자료로 갱신돼도 같은 봉)   // 12-19 사용자 「차트 찍을 때 바로 보이게」: 휴대폰에서 톡 친 봉(십자선 고정) — 같은 봉 다시 톡·두 번 톡톡·새 자료면 풀림   // 휴대폰 전용 — 차트 왼쪽 위 한 줄(정보 줄은 휴대폰에서 차트 아래 카드로 옮겨져 있어서)
function _barChg(i) {
  const d = _lastOhlcv[i], p = i > 0 ? _lastOhlcv[i - 1] : null;
  if (!d || !p || !p.close) return null;
  return (d.close - p.close) / p.close * 100;
}
// 12-19 사용자 「봉을 터치하면 현재가 대비 퍼센트」: 그 봉 값이 현재가(마지막 봉 종가)보다 몇 % 위(+)·아래(−)인지
function _vsNow(v) {
  const cur = _lastOhlcv.length ? _lastOhlcv[_lastOhlcv.length - 1].close : null;
  return cur && v != null ? (v - cur) / cur * 100 : null;
}
// 마지막 봉 = 「전일 대비」, 그 밖의 봉 = 「현재가 대비」
function _cmpHtml(i) {
  const last = i === _lastOhlcv.length - 1;
  const c = last ? _barChg(i) : _vsNow(_lastOhlcv[i]?.close);
  return c == null ? '' : `<small class="cpl-lab">${last ? (_currentInterval === '1d' ? '전일' : '전 봉') : '현재가 대비'}</small>${_pxChgHtml(c)}`;   // QA66 H2: 분봉·월봉은 「전 봉」
}
function _pxFmt(v) { return v == null ? '-' : fmtPrice(v, _currentTicker || ''); }
function _pxChgHtml(c) { return c == null ? '' : `<b class="${Math.abs(c) < 0.005 ? 'flat' : colorCls(c)}">${c > 0 ? '+' : ''}${c.toFixed(2)}%</b>`; }
function _updatePxLegend(i) {
  const el = _pxLegendEl;
  if (!el) return;
  const n = _lastOhlcv.length;
  if (i == null || i < 0 || i >= n) i = n - 1;
  const d = _lastOhlcv[i];
  if (_compareMode || !d || !_isPhone()) { el.hidden = true; return; }
  el.hidden = false;
  el.innerHTML = `<span class="cpl-date">${_barTimeLabel(d.time)}</span><b>${_pxFmt(d.close)}</b>${_cmpHtml(i)}`;
}
function _updateVolLegend(i) {
  if (i == null && _pinnedTime != null) {
    const k = _lastOhlcv.findIndex(b => b.time === _pinnedTime);
    if (k >= 0) { _pinnedBar = k; i = k; } else { _pinnedBar = null; _pinnedTime = null; }
  }
  _updatePxLegend(i);
  const el = _volLegendEl;
  if (!el) return;
  const n = _lastOhlcv.length;
  if (i == null || i < 0 || i >= n) i = n - 1;
  const d = _lastOhlcv[i];
  if (_compareMode || !d || !d.volume) { el.hidden = true; return; }
  const isKr = _isKrStock(_currentTicker || '');
  const avg = _avgBefore(_lastOhlcv, i, 20, b => b.volume || 0);
  const ratio = avg ? d.volume / avg : null;
  const unit = _currentInterval === '1d' ? '20일' : '20봉';
  el.hidden = false;
  el.innerHTML =
    `<span class="cvl-date">${_barTimeLabel(d.time)}</span>` +
    `<span class="cvl-px">시 ${_pxFmt(d.open)} 고 ${_pxFmt(d.high)} 저 ${_pxFmt(d.low)} 종 <b>${_pxFmt(d.close)}</b> ${_cmpHtml(i)}</span>` +
    `<span>거래량 <b>${_fmtVolN(d.volume, isKr)}</b></span>` +
    `<span>거래대금 <b>${_fmtAmt(_barAmt(d), isKr)}</b><small>추정</small></span>` +
    (ratio != null ? `<span class="${ratio >= 2 ? 'cvl-hot' : ''}">${unit} 평균의 <b>${ratio.toFixed(1)}배</b></span>` : '');
}
let _priceTimer     = null;
let _candleTimer    = null;
let _lastOhlcv      = [];
let _chartIsDummy   = false;  // 현재 표시 중인 OHLCV가 서버 폴백 더미(_dummy 태그)인지

// ── 기술 지표 정의 (지표 버튼 줄 · ⚙ 설정 창 · ? 가이드가 모두 이 표 하나를 쓴다) ──────────
// tab: 가이드 탭 / period: 이동평균 기간 / color(2): 차트에 실제로 그리는 색과 같게 유지
const _IND_TABS = [
  { id: 'ma',   name: '이평선' },
  { id: 'band', name: '밴드' },
  { id: 'sub',  name: '보조지표' },
  { id: 'vol',  name: '거래량' },
  { id: 'pro',  name: '전문가' },
];
const _IND_DEFS = [
  { id: 'ma5',   tab: 'ma', name: '5일',   title: '5일 이동평균선',   period: 5,   color: '#f59e0b',
    calc: '최근 5일 종가 평균', what: '최근 5일 종가 평균. 단기 흐름을 보여주는 선.',
    how: '가장 빠르게 움직이는 선이에요. 주가가 이 선 위에 붙어 가면 요 며칠 힘이 좋은 거예요.' },
  { id: 'ma20',  tab: 'ma', name: '20일',  title: '20일 이동평균선',  period: 20,  color: '#22c55e',
    calc: '최근 20일(약 1개월) 종가 평균', what: '약 1개월 종가 평균. 단기 추세의 중심선.',
    how: '주가가 이 선 위에 있으면 최근 한 달 평균보다 비싸게 거래되는 중이에요. 선이 위로 휘면 오르는 흐름이에요.' },
  { id: 'ma60',  tab: 'ma', name: '60일',  title: '60일 이동평균선',  period: 60,  color: '#6b7280',
    calc: '최근 60일(약 3개월) 종가 평균', what: '약 3개월 종가 평균. 중기 추세·수급선으로 봐요.',
    how: '큰 흐름의 바닥이나 천장 역할을 자주 해요. 주가가 이 선 위에서 버티면 중기 흐름이 살아 있는 거예요.' },
  { id: 'ma112', tab: 'ma', name: '112일', title: '112일 이동평균선', period: 112, color: '#ec4899',
    calc: '최근 112일(약 6개월) 종가 평균', what: '약 6개월 평균. 중기 추세의 방향을 보여주는 선.',
    how: '반년 평균이라 천천히 움직여요. 주가가 이 선을 아래에서 위로 넘으면 반년 흐름이 좋아진 것으로 봐요.' },
  { id: 'ma224', tab: 'ma', name: '224일', title: '224일 이동평균선', period: 224, color: '#a855f7',
    calc: '최근 224일(약 1년) 종가 평균', what: '약 1년 평균. 이 선 위면 1년 평균보다 비싼 것, 아래면 싼 것.',
    how: '이 선을 아래에서 위로 넘으면 1년 흐름이 바뀌는 신호로 많이 봐요.' },
  { id: 'ma448', tab: 'ma', name: '448일', title: '448일 이동평균선', period: 448, color: '#06b6d4',
    calc: '최근 448일(약 2년) 종가 평균', what: '약 2년 평균. 장기 대세 추세를 판단하는 선.',
    how: '아주 천천히 움직여요. 주가가 이 선 아래에 오래 있으면 긴 하락 흐름 속에 있는 거예요.' },
  { id: 'bb',    tab: 'band', name: '볼린저', title: '볼린저밴드', color: 'rgba(130,80,210,0.85)',
    calc: '20일 평균 ± 표준편차×2', what: '주가의 통계적 범위. 위·아래 밴드를 벗어나면 과열 또는 과매도 신호.',
    how: '가격은 대부분 두 밴드 사이에서 움직여요. 위 밴드에 닿으면 많이 오른 것, 아래 밴드에 닿으면 많이 빠진 것으로 읽어요.' },
  { id: 'blue',  tab: 'band', name: '파란점선', title: '파란점선', color: '#2f81f7', dash: true,
    calc: 'EMA26 + 대표가(고+저+종)/3의 26일 표준편차×2.5, 25봉 앞으로',
    what: '26일 지수평균에 변동폭을 더해 25봉 앞으로 옮긴 위쪽 선. 그래서 오늘 이후 25봉까지 그려져요.',
    how: '주가 위에 걸린 "넘어야 할 벽"이에요. 주가가 이 점선을 넘어서면 벽을 깬 거예요.' },
  { id: 'ichi',  tab: 'band', name: '일목', title: '일목균형표', color: '#ef4444', color2: '#3b82f6', defaultOn: false,
    calc: '전환선 9일 · 기준선 26일 · 선행스팬 26봉 앞(2는 52일) · 후행스팬 26봉 뒤',
    what: '5개 선과 구름으로 추세·힘·지지저항을 한 번에 보는 일본식 지표. 빨강=전환선, 파랑=기준선, 칠해진 띠=구름.',
    how: '주가가 구름 위에 있으면 힘이 센 쪽, 구름 아래면 약한 쪽이에요. 구름이 두꺼울수록 뚫고 지나가기 어려워요.' },
  { id: 'rsi',   tab: 'sub', name: 'RSI', title: 'RSI (상대강도지수)', color: '#e3b341',
    calc: '14일 기준, 0~100', what: '0~100. 70 이상이면 과매수(너무 올라 조정 가능), 30 이하면 과매도(너무 빠져 반등 가능).',
    how: '선이 위쪽 띠(70)를 넘으면 너무 달아오른 것, 아래쪽 띠(30) 밑이면 너무 식은 거예요. 띠 안으로 돌아올 때를 눈여겨봐요.' },
  { id: 'macd',  tab: 'sub', name: 'MACD', title: 'MACD', color: '#58a6ff', color2: '#ffa64d',
    calc: 'EMA12 − EMA26, 신호선 EMA9', what: '추세의 방향과 강도를 보는 지표. 0선 위로 올라가면 상승 힘.',
    how: '파란 MACD선이 주황 신호선을 위로 넘으면 오르는 힘이 붙는 중이에요. 막대가 0선 위에서 커지면 그 힘이 세지는 거예요.' },
  { id: 'sto',   tab: 'sub', name: '스토캐스틱', title: '스토캐스틱', color: '#4b5563', color2: '#ffa64d',
    calc: '%K 14일, %D 3일', what: '오늘 종가가 최근 14일 범위에서 어디쯤인지(0~100). 80 이상 과매수, 20 이하 과매도.',
    how: '선이 위쪽(80)에 붙으면 요즘 움직인 범위의 꼭대기, 아래쪽(20)에 붙으면 바닥 근처예요. 두 선이 엇갈릴 때를 눈여겨봐요.' },
  { id: 'volma', tab: 'vol', name: '거래량 MA', title: '거래량 이동평균', color: 'rgba(255,166,77,0.95)',
    calc: '최근 20일 거래량 평균', what: '최근 거래량의 평균 수준을 보여주는 선.',
    how: '오늘 거래량 막대가 이 선보다 훨씬 길면 평소보다 관심이 몰린 날이에요. 가격이 크게 움직일 때 거래량이 같이 늘면 믿을 만한 움직임이에요.' },
  { id: 'vprof', tab: 'vol', name: '매물대', title: '매물대', color: '#8b949e', defaultOn: false,
    calc: '화면에 보이는 기간의 가격 범위를 24칸으로 나눠 칸마다 거래량 합 (확대·이동하면 다시 계산)',
    what: '가격대별로 쌓인 거래량 분포. 거래가 많이 몰린 가격대는 강한 지지·저항으로 작용해요.',
    how: '옆으로 긴 막대가 있는 가격대에서 많은 사람이 사고팔았어요. 그 가격 근처에 오면 멈추거나 튕기기 쉬워요. 가장 긴 막대는 파란색이에요.' },
  { id: 'vwap',  tab: 'vol', name: 'VWAP', title: 'VWAP (거래량 가중 평균가)', color: '#0ea5e9', defaultOn: false,
    calc: '차트 첫 봉부터 누적: Σ(대표가(고+저+종)/3 × 거래량) ÷ Σ거래량',
    what: '보이는 기간 동안 거래된 모든 주식의 평균 매입 단가.',
    how: '주가가 이 선 위면 이 기간에 산 사람들이 평균적으로 벌고 있는 거예요. 아래로 내려가면 평균적으로 손해인 자리예요.' },
  { id: 'obv',   tab: 'vol', name: 'OBV', title: 'OBV (거래량 누적)', color: '#0891b2', defaultOn: false,
    calc: '오른 날은 거래량을 더하고 내린 날은 뺀 누적값 (차트 아래 거래량 영역에 표시)',
    what: '주가가 오르면 거래량을 더하고, 내리면 빼서 돈의 흐름을 추적.',
    how: '선이 올라가면 오르는 날 거래가 더 많았다는 뜻이에요. 주가는 그대로인데 이 선이 먼저 오르면 돈이 몰리는 중일 수 있어요.' },
  { id: 'ymgp',  tab: 'pro', name: '역매공파', title: '역매공파', color: '#eab308', color2: '#22c55e', defaultOn: false, whatLabel: '언제 켜지나',
    calc: '112<224<448일선(장기 역배열) · 최근 20일 안에 거래량 2배↑ 양봉 · 종가가 파란점선/112·224일선 ±3% · 몸통 2% 이하 양봉',
    what: '"역배열 매집 공략" 표시. 오래 내려온(장기 역배열) 종목에서 매집 흔적이 있고, 주가가 파란점선·장기 이평 근처에서 작은 양봉을 만들면 캔들 아래 네모를 찍어요. 매집 거래량이 평균 3배 이상이면 초록, 아니면 노랑.',
    how: '오래 내려간 뒤 바닥에서 조용히 모으는 흔적이 보일 때 찍혀요. 네모가 여러 번 나오면 바닥을 다지는 중일 수 있어요. 화면 표시 전용 — 매수·매도 신호 계산에는 들어가지 않아요.' },
  { id: 'ggr',   tab: 'pro', name: '공구리', title: '공구리 (단테공구리)', color: '#c99700', defaultOn: false,
    calc: '키움 수식 기준(P2=5): 5일 신고가가 나온 뒤 3봉 동안 그 고가를 못 넘으면 그 고가를 TOP으로 확정, 다음 확정까지 계단선으로 유지',
    what: '직전 반등 고점을 다시 돌파하며 만든 새 지지대. 바닥이 단단해졌다는 신호.',
    how: '한번 넘은 옛 고점이 이제 바닥이 돼요. 주가가 이 선 위에서 버티면 바닥이 단단한 거예요.' },
];
const _IND_MA = _IND_DEFS.filter(d => d.period);

// 켜진 지표 저장 — localStorage 'CHI' = { on: [켜진 id], known: [저장 당시 있던 id] }
// known에 없는 지표(나중에 새로 생긴 것)는 그 지표의 기본값(defaultOn, 생략 시 켜짐)을 따른다.
// 일목·매물대·역매공파는 defaultOn:false — 사용자가 ⚙에서 직접 켠다.
const _CHI_KEY = 'CHI';
function _loadActiveInds() {
  try {
    const saved = JSON.parse(localStorage.getItem(_CHI_KEY) || 'null');
    if (saved && Array.isArray(saved.on) && Array.isArray(saved.known)) {
      // 저장 당시 없던 지표(새로 생긴 것)는 그 지표의 기본값을 따른다
      return new Set(_IND_DEFS.filter(d => saved.on.includes(d.id) || (!saved.known.includes(d.id) && d.defaultOn !== false)).map(d => d.id));
    }
  } catch {}
  return new Set(_IND_DEFS.filter(d => d.defaultOn !== false).map(d => d.id));   // 처음: 기본 켜짐 지표만
}
function _saveActiveInds() {
  if (_simpleView) return;   // 간단 보기 중엔 저장하지 않음(전체 설정 보존)
  try {
    localStorage.setItem(_CHI_KEY, JSON.stringify({ on: [..._activeInds], known: _IND_DEFS.map(d => d.id) }));
  } catch {}
}

// 12-19 휴대폰 간단 보기(보고서6): 폭 600 이하에서 캔들 + 20·60일선 + 거래량 평균 + 신호만.
// localStorage 'CHM' = { simple: true|false } (이 기기 전용, 처음엔 켜짐). 간단 보기 중엔 CHI를 저장하지 않아
// 「전체」로 돌아가면 원래 켜 둔 지표가 그대로 돌아온다. ⚙에서 지표를 직접 바꾸면 전체 설정으로 돌아간 뒤 그것만 바뀐다.
const _CHM_KEY = 'CHM';
const _SIMPLE_INDS = ['ma20', 'ma60', 'volma'];
// 12-19 사용자 「차트는 그대로 두고 퍼센트만」: 간단 보기·정수 눈금·휴대폰 60봉은 끔(코드는 남김 — _SIMPLE_ON으로 다시 켤 수 있음)
const _SIMPLE_ON = false;
let _simpleView = (() => {
  if (!_SIMPLE_ON || window.innerWidth > 600) return false;
  try { const v = JSON.parse(localStorage.getItem(_CHM_KEY) || 'null'); return v ? !!v.simple : true; } catch { return true; }
})();
function _saveSimpleView() { try { localStorage.setItem(_CHM_KEY, JSON.stringify({ simple: _simpleView })); } catch {} }

// ── 기술 지표 상태 ────────────────────────────────────────────────────────────
const _activeInds = _simpleView ? new Set(_SIMPLE_INDS) : _loadActiveInds();
const _indSeries  = { bbFill: null, bbMask: null, bbU: null, bbM: null, bbL: null, volma: null, blue: null,
                      ichiT: null, ichiK: null, ichiA: null, ichiB: null, ichiC: null, ggr: null, vwap: null, obv: null };
_IND_MA.forEach(d => { _indSeries[d.id] = null; });
// 일봉 화면 기간 앞쪽 봉(/api/chart-warmup) — 긴 이평선·파란점선을 화면 첫 봉부터 그리기 위한 계산 전용
let   _warmOhlcv  = [];
let   _warmKey    = '';
let   _rsiChart   = null;
let   _rsiSeries  = null;
let   _rsiOb      = null;   // 과매수 기준선
let   _rsiOs      = null;   // 과매도 기준선
let   _macdChart  = null;
let   _macdLine   = null;
let   _macdSignal = null;
let   _macdHist   = null;
let   _stoChart   = null;
let   _stoK       = null;   // %K 빠른선
let   _stoD       = null;   // %D 시그널선
let   _stoOb      = null;   // 과매수 80
let   _stoOs      = null;   // 과매도 20

// ── 가격 알림 상태 ────────────────────────────────────────────────────────────
const _ALERT_KEY = 'stockview_price_alerts';
let   _alertFired = new Set();  // 이번 세션에서 이미 발화된 알림 ID

// ── 비교 모드 상태 ────────────────────────────────────────────────────────────
let _compareMode   = false;
let _compareTicker = null;
let _cmpMainSeries = null;   // 메인 종목 정규화 라인
let _cmpSeries     = null;   // 비교 종목 정규화 라인

const _CANDLE_REFRESH = {
  '1m': 30_000, '5m': 60_000, '15m': 120_000,
  '30m': 300_000, '60m': 600_000, '1d': 60_000,
  'mo': 1_800_000, 'yr': 1_800_000, // 월봉·연봉은 자주 안 변해서 30분 주기면 충분
};

// 지수 심볼 → 표시 이름 매핑
const _INDEX_NAMES = {
  '^GSPC': 'S&P 500 지수',
  '^IXIC': '나스닥 종합지수',
  '^DJI':  '다우존스 산업평균지수',
  '^RUT':  '러셀 2000 지수',
  '^SOX':  '필라델피아 반도체 지수',
  '^VIX':  'CBOE 변동성 지수(VIX)',
  'CL=F':  'WTI 원유 선물',
  'GC=F':  '금 선물',
};

// 차트 제목 옆 표시용 기호 — 야후 내부 심볼(^GSPC·KRW=X) 대신 흔히 쓰는 표기.
// 표시 전용: 데이터 요청·그리기·알림 저장 키는 계속 야후 심볼을 쓴다.
const _INDEX_DISPLAY_SYMBOL = {
  '^GSPC': 'SPX', '^IXIC': 'COMP', '^DJI': 'DJI', '^RUT': 'RUT', '^SOX': 'SOX', '^VIX': 'VIX',
  '^TNX': 'US10Y', '^KS11': 'KOSPI', '^KQ11': 'KOSDAQ',
  'CL=F': 'CL', 'GC=F': 'GC', 'ES=F': 'ES', 'YM=F': 'YM', 'NQ=F': 'NQ',
  'KRW=X': 'USD/KRW', 'JPY=X': 'USD/JPY', 'EURUSD=X': 'EUR/USD', 'DX-Y.NYB': 'DXY', 'BTC-USD': 'BTC/USD',
};

// 지수·선물 → 관련(추종) ETF 버튼 (최대 2개). ^SOX(지수)와 SOXX(ETF)는 다른 상품이라 함께 보여 줌
const _INDEX_RELATED_ETF = {
  '^GSPC': ['SPY', 'VOO'], 'ES=F': ['SPY', 'VOO'],
  '^IXIC': ['QQQ'], 'NQ=F': ['QQQ'],
  '^DJI': ['DIA'], 'YM=F': ['DIA'],
  '^RUT': ['IWM'],
  '^SOX': ['SOXX', 'SMH'],
  'GC=F': ['GLD'], 'CL=F': ['USO'],
  'BTC-USD': ['IBIT'], '^TNX': ['IEF'], 'DX-Y.NYB': ['UUP'],
  '^KS11': [['069500.KS', 'KODEX 200']], '^KQ11': [['229200.KS', 'KODEX 코스닥150']],
};

function _relatedEtfHtml(ticker) {
  const list = _INDEX_RELATED_ETF[ticker];
  if (!list) return '';
  const btns = list.map(e => {
    const [t, label] = Array.isArray(e) ? e : [e, e];
    return `<button class="quick-btn related-etf-btn" data-ticker="${t}" title="${t} 차트 열기">${label}</button>`;
  }).join('');
  return `<span class="related-etf"><span class="related-etf-label">관련 ETF</span>${btns}</span>`;
}

function _isIndex(ticker) {
  return ticker.startsWith('^') || ticker.endsWith('=F') || ticker.endsWith('=X')
    || (typeof _INDEX_SYMBOL !== 'undefined' && Object.values(_INDEX_SYMBOL).includes(ticker));
}

// 차트 심볼 → /api/indices 이름 (main.js _INDEX_SYMBOL의 반대 방향 — 19개 전부. 예전엔 8개만 있어
// 나머지 지수는 현재가·등락률을 못 찾고 0%로 표시됐음)
function _indexNameOf(ticker) {
  if (typeof _INDEX_SYMBOL === 'undefined') return null;
  return Object.keys(_INDEX_SYMBOL).find(n => _INDEX_SYMBOL[n] === ticker) || null;
}

function _isKrStock(ticker) {
  return ticker.endsWith('.KS') || ticker.endsWith('.KQ');
}

// 차트 화면 금액 표시: 지수·환율·금리·비트코인은 통화 기호 없이 숫자(코스피 "$5,383.80"·달러/원 "$1,355.80"으로
// 나오던 문제), 국내 ₩, 미국 $. 변동액 부호는 기호 앞(-₩16,500 — 국내 하락 금액에 - 가 빠지던 문제)
function _fmtQuote(v, ticker) {
  if (v == null) return '—';
  if (_isIndex(ticker || '')) return Number(v).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return fmtPrice(v, ticker || '');
}
function _fmtQuoteChange(v, ticker) {
  if (v == null) return '—';
  return (v >= 0 ? '+' : '-') + _fmtQuote(Math.abs(v), ticker);
}

function _fmtKrPrice(v) {
  if (!v) return '—';
  return '₩' + Math.round(v).toLocaleString('ko-KR');
}

function initChart() {
  _createLWChart();
  _bindSearchEvents();
  _bindPeriodEvents();
  _bindIndicatorEvents();
  _bindCompareEvents();
  _bindPhoneChartLayout();
  _bindAlertEvents();
  _bindResizeObserver();
  _bindChartZoomEvents();
  _bindDrawToolEvents();
  _bindDrawColorEvent();
  _bindSidebarTabs();
  _mcInit();
}

// 차트 탭 이탈 시 타이머 정지 (main.js에서 호출)
function stopChartTimers() {
  if (_priceTimer)  { clearInterval(_priceTimer);  _priceTimer  = null; }
  if (_candleTimer) { clearInterval(_candleTimer); _candleTimer = null; }
  const badge = document.getElementById('chart-live-badge');
  if (badge) badge.style.display = 'none';
}

// ── LW 차트 생성 ─────────────────────────────────────────────────────────────
// ── 차트 종류(캔들·라인·바) · 세로 범위 · 화면 맞춤 ──────────────────────────────
// 메인 시리즈는 항상 _candleSeries 변수 하나 — 신호 화살표·수평선·좌표 변환이 모두 이걸 쓰므로
// 종류를 바꿀 땐 시리즈를 새로 만들고 데이터·화살표·수평선을 다시 붙인다.
// 12-19: 가격 1,000 이상(국내·고가주)이면 가격 축·가격표 정수 — 작은 칸(_mcDraw)과 같은 규칙. 휴대폰에서 「35000.00」이 복잡했음
function _applyMainPriceFormat(o) {
  if (!_SIMPLE_ON || !_candleSeries || !o.length) return;
  const big = /\.(KS|KQ)$/.test(_currentTicker || '') || o[o.length - 1].close >= 1000;   // 국내는 동전주도 정수(QA64 R2)
  _candleSeries.applyOptions({ priceFormat: big ? { type: 'price', precision: 0, minMove: 1 } : { type: 'price', precision: 2, minMove: 0.01 } });
}
function _createMainSeries() {
  if (_chartType === 'line') {
    return _lwChart.addLineSeries({ color: '#58a6ff', lineWidth: 2, crosshairMarkerVisible: true });
  }
  if (_chartType === 'bar') {
    return _lwChart.addBarSeries({ upColor: _CH.up, downColor: _CH.dn, thinBars: false });
  }
  return _lwChart.addCandlestickSeries({
    upColor:         _CH.up,
    downColor:       _CH.dn,
    borderUpColor:   _CH.up,
    borderDownColor: _CH.dn,
    wickUpColor:     _CH.up,
    wickDownColor:   _CH.dn,
  });
}

function _mainPoint(d) {
  return _chartType === 'line'
    ? { time: d.time, value: d.close }
    : { time: d.time, open: d.open, high: d.high, low: d.low, close: d.close };
}

function _hlineOpts(d) {
  return { price: d.points[0].price, color: d.color || '#58a6ff', lineWidth: 1,
           lineStyle: LightweightCharts.LineStyle.Solid, axisLabelVisible: true, title: '' };
}

function _setChartType(type) {
  if (type === _chartType || !_lwChart) { _chartType = type; return; }
  _chartType = type;
  _drawings.forEach(d => {   // 수평선은 메인 시리즈에 붙어 있어 옮겨 단다
    if (d._priceLineRef) { try { _candleSeries.removePriceLine(d._priceLineRef); } catch {} d._priceLineRef = null; }
  });
  const range = _lwChart.timeScale().getVisibleLogicalRange();
  _sigLineRefs = []; _sigLineSeries = null;   // 신호 가격선은 옛 시리즈와 같이 사라짐 → _applyIndicators가 새로 붙임
  _lwChart.removeSeries(_candleSeries);
  _candleSeries = _createMainSeries();
  if (_lastOhlcv.length) { _applyMainPriceFormat(_lastOhlcv); _candleSeries.setData(_lastOhlcv.map(_mainPoint)); }
  _drawings.forEach(d => { if (d.type === 'hline') d._priceLineRef = _candleSeries.createPriceLine(_hlineOpts(d)); });
  if (_compareMode) _candleSeries.applyOptions({ visible: false });
  else _applyIndicators();   // 신호 화살표 다시 붙임
  if (range) _lwChart.timeScale().setVisibleLogicalRange(range);
  _redrawDrawings();
  if (typeof _ppLines === 'function') _ppLines();   // 💹 평균 단가·대기 주문 선도 새 시리즈로
}

// 세로 범위: auto/log/pct는 캔들(메인 시리즈)만으로 눈금을 잡아 캔들이 화면을 채운다 — 멀리 있는
// 긴 이평선은 화면 밖으로 나갈 수 있음. all(지표 포함)은 예전처럼 모든 선이 보이게 넓힌다.
function _overlayScaleOpts() {
  return { autoscaleInfoProvider: _scaleMode === 'all' ? (orig => orig()) : () => null };
}
function _applyScaleMode() {
  if (!_lwChart) return;
  const mode = _scaleMode === 'log' ? LightweightCharts.PriceScaleMode.Logarithmic
             : _scaleMode === 'pct' ? LightweightCharts.PriceScaleMode.Percentage
             : LightweightCharts.PriceScaleMode.Normal;
  _lwChart.priceScale('right').applyOptions({ mode });
  Object.entries(_indSeries).forEach(([k, ser]) => { if (ser && k !== 'volma' && k !== 'obv') ser.applyOptions(_overlayScaleOpts()); });
  _scheduleIndOverlay();
}

// 처음 화면·전체보기: 첫 봉 ~ 마지막 봉 + 10칸 (fitContent는 파란점선 미래 25칸까지 넣어 빈 곳이 커짐)
const _FIT_BARS = 120;
function _fitChart(all) {
  const n = _lastOhlcv.length;
  if (!n) { _lwChart.timeScale().fitContent(); return; }
  // 12-10: 처음엔 최근 120봉만 — 1년 치를 다 넣으면 캔들이 2~3px로 작아짐(사용자 「캔들 잘 보이게」)
  const fit = _SIMPLE_ON && _isPhone() ? 60 : _FIT_BARS;   // 12-19 휴대폰은 60봉(캔들이 굵게 보이게)
  _lwChart.timeScale().setVisibleLogicalRange({ from: all ? 0 : Math.max(0, n - fit), to: n - 1 + _RIGHT_PAD_BARS });
}

function _createLWChart() {
  const container = document.getElementById('lw-chart');
  const W = container.clientWidth || 900;
  const H = Math.min(Math.max(window.innerHeight - _pageTop(container) - 24, 300), Math.round(window.innerHeight * 0.92));

  _lwChart = LightweightCharts.createChart(container, {
    width:  W,
    height: H,
    ..._LW_LOC,   // 12-19 십자선 아래 날짜: 「02 12월 '26 00:00:00」 → 「26.12.02」·「12/2 14:30」
    layout: {
      background: { type: 'solid', color: _CH.bg },
      textColor:  _CH.fg,
      fontSize:   12,
    },
    grid: {
      vertLines: { color: _CH.grid },
      horzLines: { color: _CH.grid },
    },
    crosshair: {
      mode: LightweightCharts.CrosshairMode.Normal,
      vertLine: { color: _CH.cross, width: 1, style: 0 },
      horzLine: { color: _CH.cross, width: 1, style: 0 },
    },
    rightPriceScale: {
      borderColor: _CH.border,
      scaleMargins: { top: 0.08, bottom: 0.22 },
    },
    timeScale: {
      tickMarkFormatter: _lwTickFmt,
      borderColor: _CH.border,
      timeVisible: true,
      fixLeftEdge: true,
      rightOffset: _RIGHT_PAD_BARS, // 마지막 봉 오른쪽 여백(HTS처럼) — 11-16 40→10칸(빈 공간이 너무 많았음). fixRightEdge와 같이 쓰면 여백이 무시되므로 fixRightEdge는 뺌
    },
    // 좌클릭 드래그는 국내 HTS 방식 구간 확대/축소 제스처로 대체 (_bindChartZoomEvents 참고) — 기본 패닝은 끔
    // 터치(12-05): 증권 앱처럼 옆으로 밀면 이동·두 손가락 확대, 위아래 밀기는 화면 스크롤로 넘긴다(vertTouchDrag 끔)
    handleScroll: { pressedMouseMove: false, horzTouchDrag: true, vertTouchDrag: false },
    // 마우스 휠 줌은 그대로 끔(PC는 HTS 드래그 확대 하나로) — 터치만 두 손가락 확대
    handleScale: { mouseWheel: false, pinch: true, axisPressedMouseMove: false, axisDoubleClickReset: false },
  });
  // 터치는 꾹 누르면 십자선이 손가락을 따라오고, 손을 떼면 사라짐(그냥 닿기만 해선 안 남게 _finishTouch에서 지움)
  _lwChart.applyOptions({ trackingMode: { exitMode: LightweightCharts.TrackingModeExitMode.OnTouchEnd } });

  // 추세 배경(⚙ 지표 → 신호) — 캔들보다 먼저 만들어야 캔들 뒤에 깔린다. 별도 축을 꽉 채우는 막대
  _sigBgSeries = _lwChart.addHistogramSeries({ priceScaleId: 'sigbg', priceLineVisible: false, lastValueVisible: false,
    base: 0, autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 1 } }) });
  _lwChart.priceScale('sigbg').applyOptions({ scaleMargins: { top: 0, bottom: 0 }, visible: false });

  _candleSeries = _createMainSeries();   // 캔들·라인·바 중 저장된 차트 종류

  // 슈퍼트렌드 선 — 세로 범위는 캔들 기준으로만 (선 때문에 눈금이 넓어지지 않게)
  _stSeries = _lwChart.addLineSeries({ lineWidth: 2, lineType: 1, priceLineVisible: false, lastValueVisible: false,
    crosshairMarkerVisible: false, autoscaleInfoProvider: () => null });

  // BB 밴드 fill/mask — volSeries 보다 먼저 생성해야 볼륨 바가 마스크 위에 렌더됨
  _indSeries.bbFill = _lwChart.addAreaSeries({
    topColor: _CH.band, bottomColor: _CH.band,
    lineColor: 'rgba(0,0,0,0)', lineWidth: 0,
    priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
  });
  _indSeries.bbMask = _lwChart.addAreaSeries({
    topColor: _CH.bg, bottomColor: _CH.bg,
    lineColor: 'rgba(0,0,0,0)', lineWidth: 0,
    priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
  });

  _volSeries = _lwChart.addHistogramSeries({
    priceFormat:  { type: 'volume' },
    priceScaleId: 'vol',
  });
  _lwChart.priceScale('vol').applyOptions({
    scaleMargins: { top: 0.78, bottom: 0 },
    borderVisible: false,
  });

  _applyScaleMode();

  // 서브 패널(RSI·MACD) 시간축 동기화 + 그리기 도구 재렌더
  _lwChart.timeScale().subscribeVisibleLogicalRangeChange(range => {
    if (!range) return;
    if (_rsiChart)  _rsiChart.timeScale().setVisibleLogicalRange(range);
    if (_macdChart) _macdChart.timeScale().setVisibleLogicalRange(range);
    _redrawDrawings();
    _scheduleIndOverlay();
  });

  // 서브 패널 크로스헤어 동기화
  _lwChart.subscribeCrosshairMove(param => {
    if (!param.point) {
      if (_rsiChart)  _rsiChart.clearCrosshairPosition();
      if (_macdChart) _macdChart.clearCrosshairPosition();
      _updateVolLegend(null);
      return;
    }
    _updateVolLegend(param.logical != null ? Math.round(param.logical) : null);
    const x = param.point.x;
    if (_rsiChart  && _rsiSeries)  _rsiChart.setCrosshairPosition(x, 50, _rsiSeries);
    if (_macdChart && _macdLine)   _macdChart.setCrosshairPosition(x, 0,  _macdLine);
  });

  // 구간 확대 드래그 시 표시할 선택 박스 (컨테이너 안에 절대 위치로 삽입)
  _zoomBoxEl = document.createElement('div');
  _zoomBoxEl.className = 'chart-zoom-box';
  container.appendChild(_zoomBoxEl);

  // 지표 레이어 캔버스(일목 구름·매물대) — 그리기 캔버스 아래, 마우스 이벤트 통과
  _indCanvas = document.createElement('canvas');
  _indCanvas.id = 'chart-ind-canvas';
  container.appendChild(_indCanvas);
  _indCtx = _indCanvas.getContext('2d');

  // 그리기 도구용 캔버스 오버레이
  _drawCanvas = document.createElement('canvas');
  _drawCanvas.id = 'chart-draw-canvas';
  container.appendChild(_drawCanvas);
  _drawCtx = _drawCanvas.getContext('2d');
  _resizeDrawCanvas();

  // 거래량·거래대금 표시 (마우스 따라 갱신)
  _volLegendEl = document.createElement('div');
  _volLegendEl.className = 'chart-vol-legend';
  _volLegendEl.hidden = true;
  container.appendChild(_volLegendEl);
  // 12-19 사용자 「차트를 댔을 때 퍼센트」: 십자선 가로줄 높이의 가격이 현재가 대비 몇 %인지, 그 줄 바로 옆(가격 눈금 왼쪽)에
  _xhPctEl = document.createElement('div');
  _xhPctEl.className = 'chart-xh-pct';
  _xhPctEl.hidden = true;
  container.appendChild(_xhPctEl);
  _lwChart.subscribeCrosshairMove(param => _updateXhPct(param.point ? param.point.y : null));
  _pxLegendEl = document.createElement('div');
  _pxLegendEl.className = 'chart-px-legend';
  _pxLegendEl.hidden = true;
  container.appendChild(_pxLegendEl);

  // 신호 배지(왼쪽 위) + 화살표 이유 풍선 (11-28)
  const badge = document.createElement('div');
  badge.id = 'chart-sig-badge';
  badge.className = 'sigb';
  badge.hidden = true;
  container.appendChild(badge);
  const tip = document.createElement('div');
  tip.className = 'sigtip';
  tip.hidden = true;
  container.appendChild(tip);
  _lwChart.subscribeCrosshairMove(param => _sigTipMove(tip, container, _sigEvents, _lastOhlcv, _isKrStock(_currentTicker), param));
}

// ── 국내 HTS 방식 구간 확대/축소 (왼쪽 드래그 방향 감지) ────────────────────────
let _zoomBoxEl        = null;
let _zoomDragStartX   = null;
let _prevVisibleRange = null;   // 더블클릭으로 되돌아갈 직전 화면 범위 (1단계)
const _ZOOM_DRAG_MIN_PX = 5;    // 이보다 작은 드래그는 클릭으로 간주해 무시

// ⌖ 포커싱 — 확대 상태는 _prevVisibleRange(되돌아갈 범위)가 있느냐로 판단(드래그 확대와 공용)
let _lastHoverLogical = null;
const _FOCUS_MIN_BARS = 20;     // 포커싱 화면 최소 봉 수
function _toggleFocus(centerLogical) {
  if (!_lwChart || _compareMode) return;
  const ts = _lwChart.timeScale();
  if (_prevVisibleRange) {
    ts.setVisibleLogicalRange(_prevVisibleRange);
    _prevVisibleRange = null;
  } else {
    const cur = ts.getVisibleLogicalRange();
    if (!cur) return;
    const width = Math.max(_FOCUS_MIN_BARS, (cur.to - cur.from) * 0.3);
    const c = centerLogical != null && isFinite(centerLogical) ? centerLogical : (cur.from + cur.to) / 2;
    _prevVisibleRange = cur;
    ts.setVisibleLogicalRange({ from: c - width / 2, to: c + width / 2 });
  }
  _syncFocusBtn();
}
function _syncFocusBtn() {
  const fb = document.getElementById('chart-focus-btn');
  if (!fb) return;
  const on = !!_prevVisibleRange;
  fb.classList.toggle('active', on);
  fb.setAttribute('aria-pressed', on);
  if (fb.dataset.baseTitle) fb.title = fb.dataset.baseTitle + (on ? '\n(지금 확대 중 — 누르면 원래대로)' : '\n(지금 원래 구간)');
}

function _bindChartZoomEvents() {
  const container = document.getElementById('lw-chart');
  // 터치 더블탭 감지용 (마우스의 dblclick에 해당 — 전체보기 복귀)
  let _lastTapTime = 0, _lastTapX = null, _lastTapY = null;
  // 휴대폰(터치, 12-05): HTS 드래그 확대는 마우스·펜만. 터치는 이동·확대를 차트 기본 기능에 맡기고
  // 여기서는 짧은 탭(그림 선택·두 번 톡톡 = 전체보기)과 꾹 누름(손 뗀 자리 가격 = 모의투자 주문 가격)만 가린다
  const _touchIds = new Set();
  let _touch = null;                       // {x, y, t, moved, multi}
  const _LONG_MS = 450, _TAP_MOVE = 10;
  const _finishTouch = e => {
    const t = _touch;
    if (_touchIds.size) return;            // 아직 다른 손가락이 닿아 있음(두 손가락 확대 중)
    _touch = null;
    if (!t || e.type !== 'pointerup' || t.multi || t.moved) return;   // 화면 스크롤(취소)·이동·확대
    const rect = container.getBoundingClientRect();
    const endX = e.clientX - rect.left, endY = e.clientY - rect.top;
    const held = Date.now() - t.t;
    if (held >= _LONG_MS) {                // 꾹 누름 → 십자선을 놓은 자리
      if (typeof window._ppChartClick === 'function') window._ppChartClick(_yToPrice(endY));
      return;
    }
    if (Math.hypot(endX - t.x, endY - t.y) > _TAP_MOVE) return;
    const hit = _hitTestDrawings(endX, endY);
    _selectedDrawId = hit ? hit.id : null;
    _redrawDrawings();
    // 12-19: 짧은 탭 = 그 봉에 십자선 고정 + 가격·현재가 대비 % 표시(예전엔 지움). 그림을 눌렀거나 같은 봉을 다시 누르면 풀림
    const idx = Math.round(_lwChart.timeScale().coordinateToLogical(endX) ?? -1);
    if (!hit && !_compareMode && idx >= 0 && idx < _lastOhlcv.length && idx !== _pinnedBar) {   // P3: 비교 중엔 고정 안 함
      _pinnedBar = idx;
      const d = _lastOhlcv[idx];
      _pinnedTime = d.time;
      // 손을 뗄 때 라이브러리가 십자선을 지우므로(trackingMode OnTouchEnd) 한 박자 뒤에 놓는다
      setTimeout(() => { if (_pinnedTime === d.time) { try { _lwChart.setCrosshairPosition(d.close, d.time, _candleSeries); } catch {} _updateVolLegend(idx); _updateXhPct(null); } }, 60);
    } else {
      _pinnedBar = null; _pinnedTime = null;
      _lwChart.clearCrosshairPosition();
    }
    _updateVolLegend(_pinnedBar);
    const now = Date.now();
    const near = _lastTapX != null && Math.hypot(endX - _lastTapX, endY - _lastTapY) < 25;
    if (near && (now - _lastTapTime) < 350) {   // 두 번 톡톡 = 전체보기
      _pinnedBar = null; _pinnedTime = null; _lwChart.clearCrosshairPosition(); _updateVolLegend(null);
      _fitChart(true);
      _prevVisibleRange = null;
      _syncFocusBtn();
      _lastTapTime = 0; _lastTapX = null; _lastTapY = null;
    } else {
      _lastTapTime = now; _lastTapX = endX; _lastTapY = endY;
    }
  };

  // pointerdown/move/up: 마우스·터치·펜을 하나의 이벤트로 통합 처리(로직 중복 없이 터치 지원)
  container.addEventListener('pointerdown', e => {
    if (e.pointerType === 'mouse' && e.button !== 0) return; // 마우스는 왼쪽 버튼만, 터치/펜은 통과
    const rect = container.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;

    // 1) 그리기 도구가 켜져 있으면 줌 대신 그리기 클릭 처리
    if (_drawTool) {
      _handleDrawClick(x, y);
      return;
    }

    // 2) 선택된 그림의 손잡이를 잡으면 끝점 드래그 시작
    if (_selectedDrawId) {
      const hp = _hitTestHandle(_selectedDrawId, x, y);
      if (hp != null) {
        _dragHandleInfo = { id: _selectedDrawId, pointIndex: hp };
        if (e.pointerType === 'touch') {    // 손잡이를 끄는 동안엔 차트가 같이 밀리지 않게
          _touchIds.add(e.pointerId);
          _lwChart.applyOptions({ handleScroll: { horzTouchDrag: false } });
        }
        return;
      }
    }

    // 터치: 줌 상자 없이 탭·꾹 누름만 기록 (이동·확대는 차트가 처리)
    if (e.pointerType === 'touch') {
      _touchIds.add(e.pointerId);
      if (_touchIds.size > 1) { if (_touch) _touch.multi = true; return; }
      _touch = { x, y, t: Date.now(), moved: false, multi: false };
      return;
    }

    // 3) 평소: 기존 HTS 줌 드래그 시작
    _selectedDrawId = null;
    _redrawDrawings();
    _zoomDragStartX = x;
    _zoomBoxEl.style.left  = `${_zoomDragStartX}px`;
    _zoomBoxEl.style.width = '0px';
    _zoomBoxEl.style.display = 'block';
  });

  container.addEventListener('pointermove', e => {
    const rect = container.getBoundingClientRect();
    const x = e.clientX - rect.left;
    const y = e.clientY - rect.top;
    // 꾹 누르기 전에 손가락이 움직였으면 탭·꾹 누름이 아니라 이동
    if (e.pointerType === 'touch' && _touch && !_touch.moved && Date.now() - _touch.t < _LONG_MS
        && Math.hypot(x - _touch.x, y - _touch.y) > _TAP_MOVE) _touch.moved = true;

    // 손잡이 드래그 중: 끝점 위치 실시간 갱신
    if (_dragHandleInfo) {
      _updateDragHandle(x, y);
      return;
    }

    // 2클릭 도구(추세선/피보나치)의 첫 점을 찍은 후 마우스를 따라다니는 미리보기
    if (_drawTool && _drawPending) {
      const time = _xToTime(x), price = _yToPrice(y);
      if (time != null && price != null) {
        _drawPreview = { type: _drawTool, points: [_drawPending, { time, price }] };
        _redrawDrawings();
      }
      return;
    }

    if (_zoomDragStartX == null) return;
    const left  = Math.min(_zoomDragStartX, x);
    const width = Math.abs(x - _zoomDragStartX);
    _zoomBoxEl.style.left  = `${left}px`;
    _zoomBoxEl.style.width = `${width}px`;
  });

  const finishDrag = e => {
    if (e.pointerType === 'touch') {
      const had = _touchIds.delete(e.pointerId);
      if (!_dragHandleInfo) { if (had) _finishTouch(e); return; }
      _lwChart.applyOptions({ handleScroll: { horzTouchDrag: true } });
    }
    if (_dragHandleInfo) {
      _dragHandleInfo = null;
      _persistCurrentDrawings();
      return;
    }
    if (_zoomDragStartX == null) return;
    const container = document.getElementById('lw-chart');
    const rect = container.getBoundingClientRect();
    const endX = e.clientX - rect.left;
    const endY = e.clientY - rect.top;
    const startX = _zoomDragStartX;
    _zoomDragStartX = null;
    _zoomBoxEl.style.display = 'none';

    const deltaPx = endX - startX;
    if (Math.abs(deltaPx) < _ZOOM_DRAG_MIN_PX) {
      // 클릭(탭)으로 간주 — 기존 그림 선택 시도
      const hit = _hitTestDrawings(endX, endY);
      _selectedDrawId = hit ? hit.id : null;
      _redrawDrawings();
      // 💹 모의투자 모드: 그림이 아닌 곳을 누르면 그 가격이 주문 가격으로 (11-26)
      if (!hit && typeof window._ppChartClick === 'function') window._ppChartClick(_yToPrice(endY));
      return;
    }

    const timeScale = _lwChart.timeScale();
    if (deltaPx > 0) {
      // 왼쪽 → 오른쪽: 드래그한 구간만 확대
      const t1 = timeScale.coordinateToTime(startX);
      const t2 = timeScale.coordinateToTime(endX);
      if (t1 == null || t2 == null) return;
      if (!_prevVisibleRange) _prevVisibleRange = timeScale.getVisibleLogicalRange();
      timeScale.setVisibleRange({
        from: t1 < t2 ? t1 : t2,
        to:   t1 < t2 ? t2 : t1,
      });
      _syncFocusBtn();
    } else {
      // 오른쪽 → 왼쪽: 전체보기로 복귀
      _fitChart(true);
      _prevVisibleRange = null;
      _syncFocusBtn();
    }
  };
  container.addEventListener('pointerup', finishDrag);
  container.addEventListener('pointerleave', finishDrag);
  container.addEventListener('pointercancel', finishDrag);

  // 더블클릭 = ⌖ 포커싱 버튼과 같음: 확대돼 있으면 원래대로, 아니면 그 자리를 가운데로 확대
  container.addEventListener('dblclick', e => {
    if (_drawTool) return;
    const rect = container.getBoundingClientRect();
    _toggleFocus(_lwChart.timeScale().coordinateToLogical(e.clientX - rect.left));
  });

  // ⌖ 버튼: 마지막으로 마우스가 있던 차트 위치를 가운데로 (차트 위를 지나간 적 없으면 화면 가운데)
  _lwChart.subscribeCrosshairMove(param => {
    if (param.point) _lastHoverLogical = _lwChart.timeScale().coordinateToLogical(param.point.x);
  });
  const fb = document.getElementById('chart-focus-btn');
  if (fb) {
    fb.dataset.baseTitle = fb.title;
    fb.addEventListener('click', () => _toggleFocus(_lastHoverLogical));
    _syncFocusBtn();
  }

  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && _drawTool) _exitDrawMode();
  });
}

// ── 차트 그리기 도구 (추세선/수평선/수직선/피보나치 되돌림) ───────────────────
// 좌클릭 드래그를 HTS 줌 제스처와 나눠 쓰므로, 도구가 켜진 동안엔 줌이 잠깐 꺼짐(_bindChartZoomEvents 참고)
const DRAW_KEY = 'stockview_chart_drawings';
let _drawCanvas      = null;
let _drawCtx         = null;
let _drawings        = [];     // 현재 종목의 그림들: {id, type, points:[{time,price}], color, _priceLineRef?}
let _drawTool        = null;   // 'trend'|'hline'|'vline'|'fib'|null
let _drawPending     = null;   // 2클릭 도구(trend/fib)의 첫 번째 점
let _drawPreview     = null;   // 두 번째 점 확정 전 마우스 추적 미리보기
let _selectedDrawId  = null;   // 손잡이가 표시 중인 그림 id
let _dragHandleInfo  = null;   // 손잡이 드래그 중: {id, pointIndex}
let _drawIdSeq       = 1;
let _currentDrawColor = '#58a6ff'; // 색상 선택기로 바꾸면 이후 새 그림 + 선택된 그림에 적용
const _DRAW_TYPE_LABEL = { trend: '📈 추세선', hline: '➖ 수평선', vline: '┃ 수직선', fib: '🌀 피보나치' };

function _xToTime(x) { return _lwChart.timeScale().coordinateToTime(x); }
function _yToPrice(y) { return _candleSeries.coordinateToPrice(y); }
function _timeToX(time) { return _lwChart.timeScale().timeToCoordinate(time); }
function _priceToY(price) { return _candleSeries.priceToCoordinate(price); }

// ── 지표 레이어 캔버스: 일목 구름 · 매물대 ─────────────────────────────────────
let _indCanvas = null, _indCtx = null, _indOverlayRaf = 0;
let _ichiCloud   = null;   // { a: 선행스팬1 데이터, b: 선행스팬2 데이터 } — _applyIndicators가 채움
let _ymgpMarkers = [];     // 역매공파 표시 — _applyIndicators가 채움
const _VPROF_BINS = 24;

// 가격 눈금이 자동으로 다시 잡힌 뒤 좌표를 읽도록 다음 프레임에 그린다
function _scheduleIndOverlay() {
  if (_indOverlayRaf) return;
  _indOverlayRaf = requestAnimationFrame(() => { _indOverlayRaf = 0; _redrawIndOverlay(); });
}

// 선 끝 이름표 (12-05 사용자 요청): 이동평균선 끝에 같은 색 숫자(5·20·60…), VWAP을 켜면 'VWAP'.
// 마지막 봉 오른쪽 여백에 그리고, 가까운 선끼리는 위아래로 밀어 겹치지 않게. 끝이 화면 밖이면 그리지 않음
function _drawLineEndLabels(ts, y) {
  const items = _IND_MA.map(d => [d.id, d.period + '', d.color]);
  items.push(['vwap', 'VWAP', '#0ea5e9']);
  const paneW = ts.width(), labels = [];
  for (const [id, text, color] of items) {
    const sr = _indSeries[id];
    if (!sr || !_activeInds.has(id)) continue;
    const last = sr.dataByIndex(1e9, LightweightCharts.MismatchDirection.NearestLeft);
    if (!last || last.value == null) continue;
    const x = ts.timeToCoordinate(last.time), yy = y(last.value);
    if (x == null || yy == null || x < 0 || x > paneW) continue;
    labels.push({ text, color, x, y: yy });
  }
  if (!labels.length) return;
  const ctx = _indCtx;
  ctx.save();
  ctx.font = 'bold 10px sans-serif';
  ctx.textBaseline = 'middle';
  ctx.lineJoin = 'round';
  labels.sort((a, b) => a.y - b.y);
  const GAP = 11;
  for (let i = 1; i < labels.length; i++) {       // 위에서부터 겹치면 아래로 밀기
    if (labels[i].y - labels[i - 1].y < GAP) labels[i].y = labels[i - 1].y + GAP;
  }
  for (const l of labels) {
    const w = ctx.measureText(l.text).width;
    const lx = Math.min(l.x + 4, paneW - w - 2);   // 여백이 좁으면(휴대폰 긴 기간) 가격 눈금 앞에서 멈춤
    ctx.lineWidth = 3;
    ctx.strokeStyle = 'rgba(22,27,34,0.9)';        // 캔들 위에서도 읽히게 배경색 테두리
    ctx.strokeText(l.text, lx, l.y);
    ctx.fillStyle = l.color;
    ctx.fillText(l.text, lx, l.y);
  }
  ctx.restore();
}

// 12-19 사용자 「차트를 크게 봤을 때 기준가 대비 최고가·최저가 퍼센트」: 화면에 보이는 봉 중 최고가·최저가에
// 「최고 44,000 (+37.3%)」·「최저 15,810 (−50.7%)」 — % = 현재가(마지막 봉 종가) 대비. 봉 위·아래에 짧은 선과 함께
function _drawHiLoLabels(ts, y) {
  const n = _lastOhlcv.length, r = ts.getVisibleLogicalRange();
  if (!r || n < 2) return;
  const a = Math.max(0, Math.ceil(r.from)), b = Math.min(n - 1, Math.floor(r.to));
  if (b - a < 2) return;
  let hi = a, lo = a;
  for (let i = a; i <= b; i++) {
    if (_lastOhlcv[i].high > _lastOhlcv[hi].high) hi = i;
    if (_lastOhlcv[i].low < _lastOhlcv[lo].low) lo = i;
  }
  const W = _indCanvas.width / (window.devicePixelRatio || 1);
  const ctx = _indCtx;
  // QA66 H1: 차트 위에 떠 있는 줄(신호 상자·정보 줄·휴대폰 한 줄)의 실제 아래끝 밑으로 — PC는 약 80px, 휴대폰은 약 28px
  const host = document.getElementById('lw-chart'), hostTop = host.getBoundingClientRect().top;
  let topY = 30;
  for (const el of [document.getElementById('chart-sig-badge'), _volLegendEl, _pxLegendEl]) {
    if (!el || el.hidden || el.parentElement !== host) continue;
    const rr = el.getBoundingClientRect();
    if (rr.height) topY = Math.max(topY, rr.bottom - hostTop + 16);
  }
  if (!_isPhone() && _volLegendEl && _volLegendEl.offsetHeight < 34) topY += 22;   // QA68 참고: PC 정보 줄은 가리키면 「현재가 대비」만큼 길어져 두 줄이 될 수 있음 — 한 줄 몫 더 비움
  ctx.save();
  ctx.font = `600 ${_isPhone() ? 11 : 12}px -apple-system, "Segoe UI", "Noto Sans KR", sans-serif`;
  const one = (i, isHi) => {
    const v = isHi ? _lastOhlcv[i].high : _lastOhlcv[i].low;
    const x = ts.logicalToCoordinate(i), py = y(v);
    if (x == null || py == null) return;
    const c = _vsNow(v);
    const txt = `${isHi ? '최고' : '최저'} ${_pxFmt(v)}${c == null ? '' : ` (${c > 0 ? '+' : ''}${c.toFixed(1)}%)`}`;
    const tw = ctx.measureText(txt).width;
    let ty = isHi ? py - 10 : py + 18;
    let tx = x - tw / 2;
    if (isHi && ty < topY) {   // 맨 위에 붙은 최고가: 왼쪽 위 정보 줄에 가리지 않게 봉 옆(오른쪽, 자리 없으면 왼쪽)으로
      ty = Math.max(py + 4, topY);
      tx = x + 8 + tw > W - 70 ? x - 8 - tw : x + 8;
    }
    tx = Math.max(4, Math.min(tx, W - 70 - tw));   // 오른쪽 가격 눈금(약 60px)과 겹치지 않게
    ctx.strokeStyle = _CH.fg; ctx.globalAlpha = 0.55; ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(x, py + (isHi ? -2 : 2)); ctx.lineTo(x, isHi ? py - 7 : py + 7); ctx.stroke();
    ctx.globalAlpha = 1;
    ctx.fillStyle = _CH.bg; ctx.globalAlpha = 0.8; ctx.fillRect(tx - 3, ty - 11, tw + 6, 14); ctx.globalAlpha = 1;
    ctx.fillStyle = isHi ? C_UP : C_DN;
    ctx.fillText(txt, tx, ty);
  };
  one(hi, true); one(lo, false);
  ctx.restore();
}

function _redrawIndOverlay() {
  if (_pinnedTime != null) _updateXhPct(null);   // QA68 X1: 고정 중 밀기·확대로 세로 범위가 바뀌면 꼬리표 높이 다시
  if (!_indCtx || !_indCanvas) return;
  const dpr = window.devicePixelRatio || 1;
  _indCtx.clearRect(0, 0, _indCanvas.width / dpr, _indCanvas.height / dpr);
  if (_compareMode || !_lastOhlcv.length || !_candleSeries) return;
  const ts = _lwChart.timeScale();
  const y = p => _candleSeries.priceToCoordinate(p);

  // 일목 구름: 선행스팬1 ≥ 2 구간은 초록, 반대는 빨강
  if (_ichiCloud && _activeInds.has('ichi')) {
    const bMap = new Map(_ichiCloud.b.map(d => [d.time, d.value]));
    const pts = _ichiCloud.a.filter(d => bMap.has(d.time)).map(d => ({
      x: ts.timeToCoordinate(d.time), ya: y(d.value), yb: y(bMap.get(d.time)), up: d.value >= bMap.get(d.time),
    })).filter(p => p.x != null && p.ya != null && p.yb != null);
    for (let i = 1; i < pts.length; i++) {
      const p0 = pts[i - 1], p1 = pts[i];
      _indCtx.fillStyle = p1.up ? 'rgba(34,197,94,0.13)' : 'rgba(239,68,68,0.13)';
      _indCtx.beginPath();
      _indCtx.moveTo(p0.x, p0.ya); _indCtx.lineTo(p1.x, p1.ya);
      _indCtx.lineTo(p1.x, p1.yb); _indCtx.lineTo(p0.x, p0.yb);
      _indCtx.closePath(); _indCtx.fill();
    }
  }

  _drawLineEndLabels(ts, y);
  _drawHiLoLabels(ts, y);

  // 매물대: 화면에 보이는 봉의 가격 범위를 24칸으로 나눠 거래량 합 → 오른쪽에서 왼쪽으로 가로 막대
  if (_activeInds.has('vprof')) {
    const lr = ts.getVisibleLogicalRange();
    if (!lr) return;
    const i0 = Math.max(0, Math.ceil(lr.from)), i1 = Math.min(_lastOhlcv.length - 1, Math.floor(lr.to));
    if (i1 - i0 < 2) return;
    const bars = _lastOhlcv.slice(i0, i1 + 1);
    const lo = Math.min(...bars.map(b => b.low)), hi = Math.max(...bars.map(b => b.high));
    if (!(hi > lo)) return;
    const step = (hi - lo) / _VPROF_BINS, bins = new Array(_VPROF_BINS).fill(0);
    bars.forEach(b => {   // 봉의 저가~고가에 걸친 칸에 거래량을 나눠 담음
      const a = Math.max(0, Math.floor((b.low - lo) / step)), z = Math.min(_VPROF_BINS - 1, Math.floor((b.high - lo) / step));
      const share = (b.volume || 0) / (z - a + 1);
      for (let k = a; k <= z; k++) bins[k] += share;
    });
    const max = Math.max(...bins);
    if (!(max > 0)) return;
    const paneW = ts.width(), maxLen = paneW * 0.22, poc = bins.indexOf(max);
    bins.forEach((v, k) => {
      const yTop = y(lo + step * (k + 1)), yBot = y(lo + step * k);
      if (yTop == null || yBot == null) return;
      const len = v / max * maxLen, top = Math.min(yTop, yBot) + 1, h = Math.max(1, Math.abs(yBot - yTop) - 2);
      _indCtx.fillStyle = k === poc ? 'rgba(88,166,255,0.38)' : 'rgba(139,148,158,0.26)';
      _indCtx.fillRect(paneW - len, top, len, h);
    });
  }
}

function _resizeDrawCanvas() {
  if (!_drawCanvas) return;
  const container = document.getElementById('lw-chart');
  const w = container.clientWidth;
  const h = container.clientHeight;
  const dpr = window.devicePixelRatio || 1;
  if (_indCanvas) {
    _indCanvas.width = w * dpr; _indCanvas.height = h * dpr;
    _indCanvas.style.width = w + 'px'; _indCanvas.style.height = h + 'px';
    _indCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
    _scheduleIndOverlay();
  }
  _drawCanvas.width  = w * dpr;
  _drawCanvas.height = h * dpr;
  _drawCanvas.style.width  = w + 'px';
  _drawCanvas.style.height = h + 'px';
  _drawCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
  _redrawDrawings();
}

// ── 저장/불러오기 (티커별 localStorage) ───────────────────────────────────────
function _loadAllDrawings() {
  try { return JSON.parse(localStorage.getItem(DRAW_KEY) || '{}'); }
  catch { return {}; }
}
function _saveAllDrawings(all) { localStorage.setItem(DRAW_KEY, JSON.stringify(all)); }

function _persistCurrentDrawings() {
  if (!_currentTicker) return;
  const all = _loadAllDrawings();
  const serializable = _drawings.map(({ _priceLineRef, ...rest }) => rest);
  if (serializable.length) all[_currentTicker] = serializable; else delete all[_currentTicker];
  _saveAllDrawings(all);
}

function _clearDrawingsRuntime() {
  _drawings.forEach(d => {
    if (d.type === 'hline' && d._priceLineRef) {
      try { _candleSeries.removePriceLine(d._priceLineRef); } catch {}
    }
  });
  _drawings = [];
  _selectedDrawId = null;
  _drawPending = null;
  _drawPreview = null;
}

function _loadDrawingsForCurrentTicker() {
  _clearDrawingsRuntime();
  const saved = (_loadAllDrawings()[_currentTicker] || []).map(d => ({ ...d }));
  saved.forEach(d => {
    if (d.type === 'hline') {
      d._priceLineRef = _candleSeries.createPriceLine({
        price: d.points[0].price,
        color: d.color || '#58a6ff',
        lineWidth: 1,
        lineStyle: LightweightCharts.LineStyle.Solid,
        axisLabelVisible: true,
        title: '',
      });
    }
  });
  _drawings = saved;
  _renderDrawList();
  _redrawDrawings();
}

// ── 도구 모드 전환 ────────────────────────────────────────────────────────────
function _bindDrawToolEvents() {
  document.querySelectorAll('.draw-tool-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      const tool = btn.dataset.tool;
      if (_drawTool === tool) { _exitDrawMode(); return; }
      _drawTool = tool;
      _drawPending = null;
      _drawPreview = null;
      _selectedDrawId = null;
      document.querySelectorAll('.draw-tool-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      const lw = document.getElementById('lw-chart');
      if (lw) lw.classList.add('draw-active');
      const hint = document.getElementById('draw-mode-hint');
      if (hint) hint.style.display = 'inline';
      _redrawDrawings();
    });
  });
}

function _bindDrawColorEvent() {
  const picker = document.getElementById('draw-color-picker');
  if (!picker) return;
  picker.addEventListener('input', () => {
    _currentDrawColor = picker.value;
    // 선택된 그림이 있으면 그 자리에서 색상도 즉시 반영
    if (_selectedDrawId) {
      const d = _drawings.find(x => x.id === _selectedDrawId);
      if (d) {
        d.color = _currentDrawColor;
        if (d.type === 'hline' && d._priceLineRef) {
          d._priceLineRef.applyOptions({ color: _currentDrawColor });
        }
        _redrawDrawings();
        _persistCurrentDrawings();
      }
    }
  });
}

function _exitDrawMode() {
  _drawTool = null;
  _drawPending = null;
  _drawPreview = null;
  document.querySelectorAll('.draw-tool-btn').forEach(b => b.classList.remove('active'));
  const lw = document.getElementById('lw-chart');
  if (lw) lw.classList.remove('draw-active');
  const hint = document.getElementById('draw-mode-hint');
  if (hint) hint.style.display = 'none';
  _redrawDrawings();
}

// ── 그리기 생성 ───────────────────────────────────────────────────────────────
function _handleDrawClick(x, y) {
  const time = _xToTime(x), price = _yToPrice(y);
  if (time == null || price == null) return; // 유효한 캔들 영역 밖 클릭은 무시

  if (_drawTool === 'hline') {
    _addDrawing({ type: 'hline', points: [{ time: null, price }] });
    _exitDrawMode();
    return;
  }
  if (_drawTool === 'vline') {
    _addDrawing({ type: 'vline', points: [{ time, price: null }] });
    _exitDrawMode();
    return;
  }
  // trend / fib: 두 번 클릭
  if (!_drawPending) {
    _drawPending = { time, price };
    return;
  }
  _addDrawing({ type: _drawTool, points: [_drawPending, { time, price }] });
  _exitDrawMode();
}

function _addDrawing(partial) {
  const d = { id: 'd' + (_drawIdSeq++), color: _currentDrawColor, ...partial };
  if (d.type === 'hline') {
    d._priceLineRef = _candleSeries.createPriceLine({
      price: d.points[0].price,
      color: d.color,
      lineWidth: 1,
      lineStyle: LightweightCharts.LineStyle.Solid,
      axisLabelVisible: true,
      title: '',
    });
  }
  _drawings.push(d);
  _persistCurrentDrawings();
  _renderDrawList();
  _redrawDrawings();
}

function _deleteDrawing(id) {
  const idx = _drawings.findIndex(d => d.id === id);
  if (idx === -1) return;
  const d = _drawings[idx];
  if (d.type === 'hline' && d._priceLineRef) {
    try { _candleSeries.removePriceLine(d._priceLineRef); } catch {}
  }
  _drawings.splice(idx, 1);
  if (_selectedDrawId === id) _selectedDrawId = null;
  _persistCurrentDrawings();
  _renderDrawList();
  _redrawDrawings();
}

function clearAllDrawings() {
  if (!_drawings.length) return;
  if (!confirm(`${_currentTicker}의 그린 선 ${_drawings.length}개를 모두 삭제하시겠습니까?`)) return;
  _clearDrawingsRuntime();
  _persistCurrentDrawings();
  _renderDrawList();
  _redrawDrawings();
}

function _selectDrawing(id) {
  _selectedDrawId = id;
  _redrawDrawings();
}

// ── 히트테스팅 (클릭 선택 / 손잡이 드래그) ─────────────────────────────────────
function _distToSegment(px, py, x1, y1, x2, y2) {
  const dx = x2 - x1, dy = y2 - y1;
  const lenSq = dx * dx + dy * dy;
  let t = lenSq ? ((px - x1) * dx + (py - y1) * dy) / lenSq : 0;
  t = Math.max(0, Math.min(1, t));
  const ex = x1 + t * dx, ey = y1 + t * dy;
  return Math.hypot(px - ex, py - ey);
}

function _pointToScreen(p) {
  const x = _timeToX(p.time), y = _priceToY(p.price);
  if (x == null || y == null) return null;
  return { x, y };
}

function _hitTestDrawings(x, y, threshold = 6) {
  for (let i = _drawings.length - 1; i >= 0; i--) {
    const d = _drawings[i];
    if (d.type === 'hline') {
      const py = _priceToY(d.points[0].price);
      if (py != null && Math.abs(y - py) <= threshold) return d;
    } else if (d.type === 'vline') {
      const px = _timeToX(d.points[0].time);
      if (px != null && Math.abs(x - px) <= threshold) return d;
    } else if (d.type === 'trend') {
      const p1 = _pointToScreen(d.points[0]), p2 = _pointToScreen(d.points[1]);
      if (p1 && p2 && _distToSegment(x, y, p1.x, p1.y, p2.x, p2.y) <= threshold) return d;
    } else if (d.type === 'fib') {
      const p1 = _pointToScreen(d.points[0]), p2 = _pointToScreen(d.points[1]);
      if (p1 && p2) {
        const xMin = Math.min(p1.x, p2.x) - threshold, xMax = Math.max(p1.x, p2.x) + threshold;
        const yMin = Math.min(p1.y, p2.y) - threshold, yMax = Math.max(p1.y, p2.y) + threshold;
        if (x >= xMin && x <= xMax && y >= yMin && y <= yMax) return d;
      }
    }
  }
  return null;
}

// hline/vline은 선 전체 어디를 잡아도 드래그 가능(끝점이 하나뿐이라 실질적으로 하나의 손잡이)
function _hitTestHandle(drawId, x, y, threshold = 8) {
  const d = _drawings.find(dr => dr.id === drawId);
  if (!d) return null;
  if (d.type === 'hline') {
    const py = _priceToY(d.points[0].price);
    return (py != null && Math.abs(y - py) <= threshold) ? 0 : null;
  }
  if (d.type === 'vline') {
    const px = _timeToX(d.points[0].time);
    return (px != null && Math.abs(x - px) <= threshold) ? 0 : null;
  }
  for (let i = 0; i < d.points.length; i++) {
    const p = _pointToScreen(d.points[i]);
    if (p && Math.hypot(x - p.x, y - p.y) <= threshold) return i;
  }
  return null;
}

function _updateDragHandle(x, y) {
  const d = _drawings.find(dr => dr.id === _dragHandleInfo.id);
  if (!d) return;
  if (d.type === 'hline') {
    const price = _yToPrice(y);
    if (price == null) return;
    d.points[0] = { time: null, price };
    if (d._priceLineRef) d._priceLineRef.applyOptions({ price });
    _renderDrawList();
    return;
  }
  if (d.type === 'vline') {
    const time = _xToTime(x);
    if (time == null) return;
    d.points[0] = { time, price: null };
  } else {
    const time = _xToTime(x), price = _yToPrice(y);
    if (time == null || price == null) return;
    d.points[_dragHandleInfo.pointIndex] = { time, price };
  }
  _renderDrawList();
  _redrawDrawings();
}

// ── 렌더링 ────────────────────────────────────────────────────────────────────
function _redrawDrawings() {
  if (!_drawCtx || !_drawCanvas) return;
  const dpr = window.devicePixelRatio || 1;
  const w = _drawCanvas.width / dpr, h = _drawCanvas.height / dpr;
  _drawCtx.clearRect(0, 0, w, h);

  _drawings.forEach(d => _drawOne(d, d.id === _selectedDrawId, false));
  if (_drawPreview) _drawOne(_drawPreview, false, true);
}

function _drawOne(d, selected, isPreview) {
  const ctx = _drawCtx;
  if (!ctx) return;

  if (d.type === 'hline') {
    // 라인 자체는 라이브러리(createPriceLine)가 그려줌 — 손잡이만 캔버스에 표시
    if (selected) _drawHandle(d);
    return;
  }

  ctx.save();
  ctx.lineWidth = selected ? 2 : 1.5;
  ctx.strokeStyle = isPreview ? 'rgba(255,255,255,.5)' : (d.color || '#58a6ff');
  ctx.setLineDash(isPreview ? [4, 4] : []);

  if (d.type === 'vline') {
    const x = _timeToX(d.points[0].time);
    if (x != null) {
      const h = _drawCanvas.height / (window.devicePixelRatio || 1);
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x, h);
      ctx.stroke();
    }
  } else if (d.type === 'trend') {
    const p1 = _pointToScreen(d.points[0]), p2 = _pointToScreen(d.points[1]);
    if (p1 && p2) {
      ctx.beginPath();
      ctx.moveTo(p1.x, p1.y);
      ctx.lineTo(p2.x, p2.y);
      ctx.stroke();
    }
  } else if (d.type === 'fib') {
    const p1 = d.points[0], p2 = d.points[1];
    const x1 = _timeToX(p1.time), x2 = _timeToX(p2.time);
    if (x1 != null && x2 != null) {
      const xMin = Math.min(x1, x2), xMax = Math.max(x1, x2);
      [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1].forEach(lv => {
        const price = p1.price + (p2.price - p1.price) * lv;
        const y = _priceToY(price);
        if (y == null) return;
        ctx.beginPath();
        ctx.moveTo(xMin, y);
        ctx.lineTo(xMax, y);
        ctx.stroke();
        if (!isPreview) {
          ctx.fillStyle = ctx.strokeStyle;
          ctx.font = '10px sans-serif';
          ctx.fillText(`${(lv * 100).toFixed(1)}%`, xMax + 4, y + 3);
        }
      });
    }
  }
  ctx.restore();

  if (selected) _drawHandle(d);
}

function _drawHandle(d) {
  const ctx = _drawCtx;
  ctx.save();
  ctx.fillStyle = '#fff';
  ctx.strokeStyle = '#e3b341';
  ctx.lineWidth = 2;
  const dot = (x, y) => { if (x == null || y == null) return; ctx.beginPath(); ctx.arc(x, y, 5, 0, Math.PI * 2); ctx.fill(); ctx.stroke(); };

  if (d.type === 'hline') {
    const w = _drawCanvas.width / (window.devicePixelRatio || 1);
    dot(w - 40, _priceToY(d.points[0].price));
  } else if (d.type === 'vline') {
    const h = _drawCanvas.height / (window.devicePixelRatio || 1);
    dot(_timeToX(d.points[0].time), h - 30);
  } else {
    d.points.forEach(p => { const s = _pointToScreen(p); if (s) dot(s.x, s.y); });
  }
  ctx.restore();
}

function _fmtDrawTime(t) {
  if (t == null) return '';
  return typeof t === 'string' ? t : new Date(t * 1000).toLocaleDateString('ko-KR');
}

function _renderDrawList() {
  const card = document.getElementById('chart-draw-list-card');
  const list = document.getElementById('chart-draw-list');
  if (!card || !list) return;
  if (!_drawings.length) { card.style.display = 'none'; return; }
  card.style.display = '';
  list.innerHTML = _drawings.map(d => {
    let detail;
    if (d.type === 'hline') detail = (d.points[0].price ?? 0).toFixed(2);
    else if (d.type === 'vline') detail = _fmtDrawTime(d.points[0].time);
    else detail = `${_fmtDrawTime(d.points[0].time)} → ${_fmtDrawTime(d.points[1].time)}`;
    return `<div class="draw-item">
      <span class="draw-item-icon">${_DRAW_TYPE_LABEL[d.type]}</span>
      <span class="draw-item-label" onclick="_selectDrawing('${d.id}')">${detail}</span>
      <button class="draw-item-del" onclick="_deleteDrawing('${d.id}')" title="삭제">✕</button>
    </div>`;
  }).join('');
}

// 티커/코드 직접 일치가 없으면 한글·영문 종목명으로 검색해 티커를 찾는다
// (헤더의 전역 검색과 동일한 window._scStocks/_krStocks 데이터를 재사용)
// market: 'us' | 'kr' — 선택된 시장 안에서만 검색 (교차 매칭 안 함)
let _chartSearchMarket = 'us';

function _resolveChartTicker(raw, market = _chartSearchMarket) {
  const q = (raw || '').trim();
  if (!q) return null;
  const qUpper = q.toUpperCase();
  const qLower = q.toLowerCase();

  // 티커·코드 정확 일치 → 이름(한글·영어·띄어쓰기 무시·초성·별칭) 최고 점수 (11-24 main.js resolveTickerInput)
  const hit = resolveTickerInput(q, market === 'kr' ? 'kr' : 'us');
  if (hit) return hit;
  // 매칭 실패 시 입력값 그대로 (국내 6자리 코드, 추적 목록 밖 미국 티커)
  return market === 'kr' ? q : qUpper;
}

// ── 이벤트 바인딩 ─────────────────────────────────────────────────────────────
function _bindSearchEvents() {
  const input    = document.getElementById('chart-input');
  const dropdown = document.getElementById('chart-search-dropdown');
  const go = () => {
    const t = _resolveChartTicker(input.value);
    if (t) loadChart(t);
    if (dropdown) dropdown.style.display = 'none';
  };
  document.getElementById('chart-go-btn').addEventListener('click', go);

  let _csTimer = null;
  input.addEventListener('input', () => {
    clearTimeout(_csTimer);
    const q = input.value.trim();
    if (!q || !dropdown) { if (dropdown) { dropdown.innerHTML = ''; dropdown.style.display = 'none'; } return; }
    _csTimer = setTimeout(() => _chartSearchPreview(q), 200);
  });
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter') go();
    if (e.key === 'Escape' && dropdown) dropdown.style.display = 'none';
  });
  document.addEventListener('click', e => {
    const wrap = document.getElementById('chart-search-wrap');
    if (dropdown && wrap && !wrap.contains(e.target)) dropdown.style.display = 'none';
  });

  // US/KR 검색 시장 토글
  document.querySelectorAll('.chart-mkt-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll('.chart-mkt-btn').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      _chartSearchMarket = btn.dataset.mkt;
      input.placeholder = _chartSearchMarket === 'kr'
        ? '티커 또는 종목명 (e.g. 005930, 삼성전자)'
        : '티커 또는 종목명 (e.g. AAPL)';
      input.focus();
      if (dropdown) { dropdown.innerHTML = ''; dropdown.style.display = 'none'; }
    });
  });
}

// 입력 중 종목 미리보기 드롭다운 (헤더 전역검색과 동일한 window._scStocks/_krStocks 재사용,
// _chartSearchMarket으로 선택된 시장 안에서만 검색)
function _chartSearchPreview(q) {
  const dropdown = document.getElementById('chart-search-dropdown');
  if (!dropdown) return;
  const qLower = q.toLowerCase();

  const isKr = _chartSearchMarket === 'kr';
  const results = searchStocks(isKr ? (window._krStocks || []) : (window._scStocks || []), q, 8)
    .map(s => ({ ...s, _isKr: isKr }));   // 한글 이름·띄어쓰기 무시·초성·별칭 (11-24)

  if (!results.length) {
    dropdown.innerHTML = `<div class="gs-empty">결과 없음</div>`;
    dropdown.style.display = 'block';
    return;
  }

  dropdown.innerHTML = results.map(s => {
    const pct  = s.change_pct ?? 0;
    const cls  = pct >= 0 ? 'up' : 'down';
    const disp = s._isKr ? s.code : s.ticker;
    const name = s._isKr ? s.name : usKoName(s);
    return `<div class="gs-item" onclick="_chartSearchSelect('${s.ticker}')">
      <span class="gs-ticker">${disp}</span>
      <span class="gs-name">${name}</span>
      <span class="gs-pct ${cls}">${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%</span>
    </div>`;
  }).join('');
  dropdown.style.display = 'block';
}

function _chartSearchSelect(ticker) {
  const input    = document.getElementById('chart-input');
  const dropdown = document.getElementById('chart-search-dropdown');
  if (input) input.value = '';
  if (dropdown) dropdown.style.display = 'none';
  loadChart(ticker);
}

const _CUSTOM_YEARS_MIN = 1;
const _CUSTOM_YEARS_MAX = 30;

// ── 차트 보기 드롭다운 (봉 · 차트 종류 · 기간 · 세로 범위) ─────────────────────────
// 기간 값: '1mo'~'2y' = 기간 프리셋, 'yN' = N년(직접 연수 조회), '' = 월봉·연봉 기본(10년), 'custom' = 직접 입력
function _periodOptions() {
  if (_currentInterval === '1d') {
    return [['1mo', '1개월'], ['3mo', '3개월'], ['6mo', '6개월'], ['1y', '1년'], ['2y', '2년'],
            ['y5', '5년'], ['y10', '10년'], ['custom', '직접 입력…']];
  }
  if (_currentInterval === 'mo' || _currentInterval === 'yr') {
    return [['', '기본(10년)'], ['y5', '5년'], ['y20', '20년'], ['y30', '30년'], ['custom', '직접 입력…']];
  }
  return [];   // 분봉·시봉은 기간 없음
}

function _renderPeriodSelect() {
  const sel = document.getElementById('chart-period-sel');
  const yg  = document.getElementById('chart-years-group');
  if (!sel) return;
  const opts = _periodOptions();
  sel.hidden = !opts.length;
  sel.innerHTML = opts.map(([v, t]) => `<option value="${v}">${t}</option>`).join('');
  let val;
  if (_currentCustomYears) val = opts.some(([v]) => v === 'y' + _currentCustomYears) ? 'y' + _currentCustomYears : 'custom';
  else val = _currentInterval === '1d' ? _currentPeriod : '';
  sel.value = val;
  const showYears = !!opts.length && val === 'custom';
  yg.hidden = !showYears;
  if (showYears && _currentCustomYears) document.getElementById('chart-years-input').value = _currentCustomYears;
}

function _bindPeriodEvents() {
  const ivSel    = document.getElementById('chart-interval-sel');
  const typeSel  = document.getElementById('chart-type-sel');
  const perSel   = document.getElementById('chart-period-sel');
  const scaleSel = document.getElementById('chart-scale-sel');
  const yg       = document.getElementById('chart-years-group');
  const yearsInput = document.getElementById('chart-years-input');
  ivSel.value = _currentInterval;
  typeSel.value = _chartType;
  scaleSel.value = _scaleMode;
  const volbarSel = document.getElementById('chart-volbar-sel');
  volbarSel.value = _volBarMode;
  _renderPeriodSelect();

  const reload = () => { _saveChartView(); if (_currentTicker) loadChart(_currentTicker); };

  ivSel.addEventListener('change', () => {
    if (ivSel.value === _currentInterval) return;
    _currentInterval = ivSel.value;
    _renderPeriodSelect();
    reload();
  });

  perSel.addEventListener('change', () => {
    const v = perSel.value;
    if (v === 'custom') {          // 연수 입력칸을 열고 [조회]를 기다림
      yg.hidden = false;
      yearsInput.focus();
      return;
    }
    yg.hidden = true;
    if (v.startsWith('y')) _currentCustomYears = parseInt(v.slice(1), 10);
    else { _currentCustomYears = null; if (v) _currentPeriod = v; }
    reload();
  });

  // 기간 직접 입력(연수) — 1~30년
  const applyCustomYears = () => {
    const n = parseInt(yearsInput.value, 10);
    if (!Number.isFinite(n) || n < _CUSTOM_YEARS_MIN || n > _CUSTOM_YEARS_MAX) return;
    _currentCustomYears = n;
    _renderPeriodSelect();
    reload();
  };
  document.getElementById('chart-years-go-btn').addEventListener('click', applyCustomYears);
  yearsInput.addEventListener('keydown', e => { if (e.key === 'Enter') applyCustomYears(); });

  typeSel.addEventListener('change', () => {
    _setChartType(typeSel.value);
    _saveChartView();
  });

  scaleSel.addEventListener('change', () => {
    _scaleMode = scaleSel.value;
    _applyScaleMode();
    _saveChartView();
  });

  volbarSel.addEventListener('change', () => {
    _volBarMode = volbarSel.value;
    _saveChartView();
    if (_volSeries && _lastOhlcv.length) { _volSeries.setData(_lastOhlcv.map(_volPoint)); _applyIndicators(); }
  });

  document.getElementById('vol-trend-btn').addEventListener('click', _openVolTrend);
  document.getElementById('vt-modal-close').addEventListener('click', _closeVolTrend);
  document.getElementById('vt-modal').addEventListener('click', e => { if (e.target.id === 'vt-modal') _closeVolTrend(); });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && !document.getElementById('vt-modal').hidden) _closeVolTrend();
  });
}

// ── 📋 일별 시세 창 (11-23) — 11-17 거래 추이 창 + 주요 지표 + 일별 시세를 합침 ──────────
// 위: 주요 지표 6칸 / 가운데: 거래량·거래대금 막대(오른 날·내린 날, 20일 평균, 평소 2배) / 아래: 일별 표.
// 거래대금은 실제 값만 — 국내 = 다음 금융 종목 일별(KRX), 미국 = 11-23부터 쌓은 네이버 실제 체결 금액(정규장).
// 추정치(대표가×거래량)는 쓰지 않는다 → 미국은 쌓이기 전 날짜가 비어 있고, 쌓인 날이 5일 미만이면 거래량 그래프가 기본.
const _vt = { days: 20, by: null, ticker: null, rows: null, amtDays: 0, at: 0 };
let _dqInfo = null;   // renderStockInfo가 채움 (현재 종목의 시세·시총·PER 등)
// 일별 시세 미리 받기 (보고서6) — 차트에서 종목을 열면 뒤에서 받아 둬 📋 버튼을 누르면 바로 뜬다
const _vtFresh = t => _vt.ticker === t && _vt.rows && Date.now() - _vt.at <= 5 * 60 * 1000;
let _vtPending = null;   // {t, p} 받는 중인 요청 (같은 종목 두 번 안 받게)
function _vtLoad(t) {
  if (_vtFresh(t)) return Promise.resolve();
  if (_vtPending && _vtPending.t === t) return _vtPending.p;
  const p = api(`/api/stock-daily/${encTk(t)}`).then(d => {
    if (_currentTicker !== t) return;
    _vt.ticker = t; _vt.at = Date.now();
    _vt.rows = (d.rows || []).filter(r => r.close).map(r => ({ ...r, time: r.date }));
    _vt.amtDays = _vt.rows.filter(r => r.amount).length;
    _vt.by = _vt.amtDays >= 5 ? 'amt' : 'vol';
  }).finally(() => { if (_vtPending && _vtPending.p === p) _vtPending = null; });
  _vtPending = { t, p };
  return p;
}
async function _openVolTrend() {
  const t = _currentTicker;
  if (!t) return;
  const ov = document.getElementById('vt-modal'), body = document.getElementById('vt-modal-body');
  const name = document.getElementById('chart-company-label')?.textContent || '';
  const isKr = _isKrStock(t);
  document.getElementById('vt-modal-sub').textContent = `${t}${name && name !== '…' ? ' · ' + name : ''} · ${isKr ? 'KRX' : '미국'} 정규장 기준`;
  ov.hidden = false;
  if (!_vtFresh(t)) {
    body.innerHTML = '<div class="vt-empty">불러오는 중…</div>';
    try {
      await _vtLoad(t);
      if (_currentTicker !== t) return;
    } catch {
      body.innerHTML = '<div class="vt-empty">일별 시세를 불러오지 못했습니다.</div>';
      return;
    }
  }
  _renderVolTrend();
}
function _closeVolTrend() { document.getElementById('vt-modal').hidden = true; }

// n일 평균 (값이 없는 날은 빼고, 3일 미만이면 null)
function _dqAvg(arr, i, n, f) {
  const xs = arr.slice(Math.max(0, i - n), i).map(f).filter(v => v);
  return xs.length >= Math.min(n, 3) ? xs.reduce((a, b) => a + b, 0) / xs.length : null;
}

function _dqStatsHtml(all, isKr) {
  const I = _dqInfo && _dqInfo.s && (_dqInfo.s.ticker || '').toUpperCase() === (_vt.ticker || '').toUpperCase() ? _dqInfo : null;
  if (!I) return '';
  const s = I.s, last = all[all.length - 1];
  const avgV = _dqAvg(all, all.length - 1, 20, x => x.volume);
  const vol = s.volume || last?.volume, ratio = avgV && vol ? vol / avgV : null;
  const hi = s.week52_high, lo = s.week52_low, pos = hi && lo && hi > lo && s.price ? Math.min(100, Math.max(0, (s.price - lo) / (hi - lo) * 100)) : null;
  const hiPct = hi && s.price ? (s.price / hi - 1) * 100 : null;
  const cell = (k, v, sub, cls = '') => `<div class="dq-st"><div class="k">${k}</div><div class="v ${cls}">${v}</div><div class="s">${sub || ''}</div></div>`;
  return `<div class="dq-stats">
    ${cell('현재가', s.price ? _fmtQuote(s.price, s.ticker) : '—', `<span class="${I.cls}">${_fmtQuoteChange(s.change, s.ticker)} (${s.change_pct != null ? fmtPct(s.change_pct) : '—'})</span>`, I.cls)}
    ${cell('오늘 거래량', vol ? _fmtVolN(vol, isKr) : '—', ratio ? `20일 평균의 <b>${ratio.toFixed(1)}배</b>` : '')}
    ${cell('오늘 거래대금 <span class="dq-tag">실제</span>', s.value ? _fmtAmt(s.value, isKr) : '—', s.value ? '오늘 누적 · 시간외 포함' : '장 시작 전이거나 정보 없음')}
    ${cell('시가총액', I.capStr, `PER ${I.peStr} · EPS ${I.epsStr}`)}
    <div class="dq-st"><div class="k">52주 범위</div><div class="v dq-v-sm">${lo ? I.fmtP(lo) : '—'} ~ ${hi ? I.fmtP(hi) : '—'}</div>${pos != null ? `<div class="dq-pos" title="52주 범위 안 위치 ${pos.toFixed(0)}%"><i style="left:${pos}%"></i></div>` : ''}</div>
    ${cell('52주 최고 대비', hiPct != null ? `${hiPct > 0 ? '+' : ''}${hiPct.toFixed(1)}%` : '—', I.sector ? `${isKr ? '업종' : '섹터'} · ${I.sector}` : '', hiPct != null ? colorCls(hiPct) : '')}
  </div>`;
}

function _renderVolTrend() {
  const body = document.getElementById('vt-modal-body');
  const all = _vt.rows || [];
  const isKr = _isKrStock(_vt.ticker || '');
  if (!all.length) { body.innerHTML = '<div class="vt-empty">이 종목은 일별 시세 정보가 없습니다.</div>'; return; }
  const valOf = b => _vt.by === 'amt' ? (b.amount || 0) : (b.volume || 0);
  const fmtV  = v => _vt.by === 'amt' ? _fmtAmt(v, isKr) : _fmtVolN(v, isKr);
  const start = Math.max(0, all.length - _vt.days);
  const rows = [];
  for (let i = start; i < all.length; i++) {
    const b = all[i], p = all[i - 1];
    const avgV = _dqAvg(all, i, 20, x => x.volume);
    rows.push({ b, i, chg: p && p.close ? (b.close / p.close - 1) * 100 : null, ratio: avgV && b.volume ? b.volume / avgV : null });
  }

  // 막대 그래프 (SVG) — 오른 날 초록·내린 날 빨강, 20일 평균 점선, 평소의 2배 이상 주황 테두리
  const W = 700, H = 150, padB = 18, n = rows.length;
  const vals = rows.map(r => valOf(r.b));
  const avgs = rows.map(r => _dqAvg(all, r.i, 20, valOf));
  const max = Math.max(...vals, ...avgs.filter(Boolean)) * 1.08 || 1;
  const bw = W / n, y = v => (H - padB) * (1 - v / max);
  const bars = rows.map((r, k) => {
    const v = vals[k];
    if (!v) return '';
    const up = !r.chg || r.chg >= 0, rr = avgs[k] ? v / avgs[k] : null;
    return `<rect x="${(k * bw + bw * 0.15).toFixed(1)}" y="${y(v).toFixed(1)}" width="${(bw * 0.7).toFixed(1)}" ` +
      `height="${(H - padB - y(v)).toFixed(1)}" class="${up ? 'vt-up' : 'vt-down'}${rr >= 2 ? ' vt-hot' : ''}">` +
      `<title>${r.b.time}  ${fmtV(v)}${rr ? ` · 20일 평균의 ${rr.toFixed(1)}배` : ''}</title></rect>`;
  }).join('');
  const avgPts = avgs.map((a, k) => a ? `${(k * bw + bw / 2).toFixed(1)},${y(a).toFixed(1)}` : null).filter(Boolean).join(' ');
  const step = Math.max(1, Math.ceil(n / 8));
  const labels = rows.map((r, k) => (k % step === 0 || k === n - 1)
    ? `<text x="${(k * bw + bw / 2).toFixed(1)}" y="${H - 4}" text-anchor="middle">${r.b.time.slice(5).replace('-', '/')}</text>` : '').join('');
  const emptyAmt = _vt.by === 'amt' && !vals.some(Boolean);

  const pct = v => v == null ? '—' : `<span class="${v > 0 ? 'vt-pos' : v < 0 ? 'vt-neg' : ''}">${v > 0 ? '+' : ''}${v.toFixed(2)}%</span>`;
  const price = v => v == null ? '—' : isKr ? Math.round(v).toLocaleString() : v.toFixed(2);
  const amtCell = b => {
    if (!b.amount) return '<span class="dq-na">—</span>';
    const ext = b.after_amount ? `애프터 ${_fmtAmt(b.after_amount, false)}` : '';
    return `<span${ext ? ` title="정규장 기준 · ${ext}"` : ''}>${_fmtAmt(b.amount, isKr)}</span>`;
  };
  const trs = rows.slice().reverse().map(r => {
    const c = r.chg > 0 ? 'vt-pos' : r.chg < 0 ? 'vt-neg' : '';
    return `<tr class="${r.ratio >= 2 ? 'vt-row-hot' : ''}">
      <td>${r.b.time.slice(2).replace(/-/g, '.')}</td>
      <td class="${c}"><b>${price(r.b.close)}</b></td><td>${pct(r.chg)}</td>
      <td class="dq-m-hide">${price(r.b.open)}</td><td class="dq-m-hide vt-pos">${price(r.b.high)}</td><td class="dq-m-hide vt-neg">${price(r.b.low)}</td>
      <td>${_fmtVolN(r.b.volume, isKr)}</td>
      <td class="dq-m-hide">${r.ratio == null ? '—' : `<b>${r.ratio.toFixed(1)}배</b>`}</td>
      <td>${amtCell(r.b)}</td>
    </tr>`;
  }).join('');

  const byName = _vt.by === 'amt' ? '거래대금' : '거래량';
  const since = all.find(r => r.amount)?.time;
  const note = isKr
    ? '시가·고가·저가·종가·거래량·거래대금은 다음 금융 일별 시세(KRX 정규장, 실제 값)입니다.'
    : `거래량·시가·고가·저가·종가는 정규장 일봉입니다. 거래대금은 네이버 실제 체결 금액을 <b>11/23부터 날마다 쌓아</b> 보여 줍니다(추정치 없음` +
      `${since ? `, ${since.slice(5).replace('-', '/')}부터 ${_vt.amtDays}일` : ''}) — 쌓이기 전 날짜는 "—", 마우스를 올리면 애프터.`;
  body.innerHTML = `
    ${_dqStatsHtml(all, isKr)}
    <div class="vt-ctrls">
      <span class="vt-seg" data-k="days"><button data-v="20">20일</button><button data-v="60">60일</button><button data-v="260">1년</button></span>
      <span class="vt-seg" data-k="by"><button data-v="vol">거래량</button><button data-v="amt">거래대금</button></span>
    </div>
    ${emptyAmt ? `<div class="vt-empty dq-chart-empty">이 기간에는 아직 쌓인 거래대금이 없어요${isKr ? '' : ' (미국은 11/23부터 쌓임)'}. 거래량으로 보세요.</div>` :
    `<svg class="vt-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="일별 ${byName} 막대 그래프">
      ${bars}
      ${avgPts ? `<polyline points="${avgPts}" class="vt-avg"/>` : ''}
      ${labels}
    </svg>
    <div class="vt-legend"><span><i class="vt-lg-up"></i>오른 날</span><span><i class="vt-lg-down"></i>내린 날</span><span><i class="vt-lg-avg"></i>20일 평균</span><span><i class="vt-lg-hot"></i>평소의 2배 이상</span></div>`}
    <div class="vt-table-wrap">
      <table class="vt-table dq-table">
        <thead><tr><th>날짜</th><th>종가</th><th>등락률</th><th class="dq-m-hide">시가</th><th class="dq-m-hide">고가</th><th class="dq-m-hide">저가</th><th>거래량</th><th class="dq-m-hide">거래량<br>20일 평균 대비</th><th>거래대금${isKr ? '' : '<small>정규장</small>'}</th></tr></thead>
        <tbody>${trs}</tbody>
      </table>
    </div>
    <p class="vt-note">${note} "20일 평균 대비"는 그날 거래량 ÷ 그 전 20거래일 평균입니다.</p>`;
  body.querySelectorAll('.vt-seg').forEach(seg => {
    const k = seg.dataset.k;
    seg.querySelectorAll('button').forEach(b => {
      b.classList.toggle('active', String(_vt[k]) === b.dataset.v);
      b.onclick = () => { _vt[k] = k === 'days' ? +b.dataset.v : b.dataset.v; _renderVolTrend(); };
    });
  });
}

function _bindResizeObserver() {
  const resizeObs = new ResizeObserver(entries => {
    for (const entry of entries) {
      const w = entry.contentRect.width;
      if (_rsiChart)  _rsiChart.resize(w, _panelH());
      if (_macdChart) _macdChart.resize(w, _panelH());
      if (_stoChart)  _stoChart.resize(w, _panelH());
      // 메인 차트 높이는 _resizeChartPanels()가 관리
      _resizeChartPanels();
      _resizeDrawCanvas();
    }
  });
  resizeObs.observe(document.getElementById('lw-chart'));
}

// interval/기간(버튼 또는 직접입력 연수) 상태에 맞는 /api/chart URL 조립 (loadChart·자동갱신 공용)
// 1d/mo(월봉)/yr(연봉)는 기간버튼·직접입력(연수)을 함께 씀, 나머지(분/시)는 인터벌만 지정
const _DAILY_FAMILY_INTERVALS = new Set(['1d', 'mo', 'yr']);

function _buildChartUrl(ticker) {
  const enc = encTk(ticker);
  if (!_DAILY_FAMILY_INTERVALS.has(_currentInterval)) return `/api/chart/${enc}?interval=${_currentInterval}`;
  if (_currentCustomYears) return `/api/chart/${enc}?interval=${_currentInterval}&years=${_currentCustomYears}`;
  return `/api/chart/${enc}?interval=${_currentInterval}&period=${_currentPeriod}`;
}

// ── 차트 데이터 로드 ─────────────────────────────────────────────────────────
// 차트를 빠르게 바꾸면(시세 띠 연속 클릭 등) 늦게 도착한 이전 종목 응답이 새 종목 화면을 덮어쓰고,
// 끝난 이전 요청이 자동 갱신 타이머까지 다시 켰음 — 요청 번호로 마지막 요청만 반영한다.
let _chartReqSeq = 0;

async function loadChart(ticker) {
  const reqId = ++_chartReqSeq;
  const stale = () => reqId !== _chartReqSeq;
  ticker = ticker.toUpperCase();
  if (_compareMode) _exitCompare();   // 새 종목 로드 시 비교 모드 종료
  if (_currentTicker !== ticker) _sigbOpen = false;   // 종목이 바뀌면 신호 배지 '자세히' 접기
  _currentTicker = ticker;
  document.getElementById('chart-input').value = ticker;
  if (typeof paperOnChart === 'function') paperOnChart(ticker);   // 💹 모의투자 모드: 차트 옆 주문창 종목 바꾸기 (11-26)
  flowOnChart(ticker);   // 📊 국내 종목이면 차트 아래 실시간 수급 (11-28)
  if (!_isIndex(ticker)) setTimeout(() => { if (_currentTicker === ticker) _vtLoad(ticker).catch(() => {}); }, 1500);   // 📋 일별 시세 미리 받기 (보고서6) — 차트 요청 먼저

  // 헤더 초기화
  const _idxNm = _isIndex(ticker) ? _indexNameOf(ticker) : null;
  document.getElementById('chart-ticker-label').textContent  = _INDEX_NAMES[ticker] || (_idxNm ? koIndex(_idxNm) : ticker);
  document.getElementById('chart-company-label').textContent = '…';
  document.getElementById('chart-price-badge').innerHTML     = '';
  document.getElementById('stock-info-panel').innerHTML      = '<div class="info-placeholder">불러오는 중…</div>';
  _setUpdatedAt('');
  _setNotFound(null);

  // 기존 타이머 정지
  stopChartTimers();

  try {
    const encodedTicker = encTk(ticker);
    const chartUrl = _buildChartUrl(ticker);

    let ohlcv, stockData;

    if (_isIndex(ticker)) {
      // 지수: OHLCV만 가져오고, 현재가는 /api/indices에서 추출
      ohlcv = await api(chartUrl);
      const indices = await api('/api/indices');
      if (stale()) return;
      const idxName = _indexNameOf(ticker);
      const idx = indices.find(i => i.name === idxName);
      const dispName = _INDEX_NAMES[ticker] || (idxName ? koIndex(idxName) : ticker);
      stockData = idx
        ? { ticker, name: dispName, name_ko: '',
            sector: 'Index', price: idx.value, change: idx.change,
            change_pct: idx.change_pct, volume: null,
            market_cap: null, pe: null, eps: null,
            week52_high: null, week52_low: null }
        : { ticker, name: dispName, name_ko: '',
            sector: 'Index', price: ohlcv.length ? ohlcv[ohlcv.length-1].close : null,
            change: 0, change_pct: 0, volume: null,
            market_cap: null, pe: null, eps: null,
            week52_high: null, week52_low: null };
    } else {
      [ohlcv, stockData] = await Promise.all([
        api(chartUrl),
        api(`/api/stock/${encodedTicker}`),
      ]);
    }
    if (stale()) return;

    if (!ohlcv.length) throw new Error('No data');

    _chartIsDummy = _isDummyOhlcv(ohlcv);
    _setDummyBanner(_chartIsDummy, ticker);
    const warmKey = _warmKeyFor(ticker);
    if (warmKey !== _warmKey) { _warmOhlcv = []; _warmKey = ''; }   // 다른 종목·기간의 앞쪽 봉이 섞이지 않게
    _pinnedBar = null; _pinnedTime = null;   // 종목·봉 단위를 새로 불러오면 톡 고정 풀기(자동 갱신은 유지)
    _lastOhlcv = ohlcv;
    _renderCandles(ohlcv);
    try { _lwChart.clearCrosshairPosition(); } catch {}   // QA67 P1: 지난 터치 자리 십자선·범례가 새 차트에 남지 않게
    _updateVolLegend(null);
    _loadWarmup(ticker, warmKey, stale);   // 긴 이평선용 앞쪽 봉 — 받으면 지표만 다시 그림(기다리지 않음)
    _loadDrawingsForCurrentTicker();
    _renderHeader(stockData);
    renderStockInfo(stockData);
    _setUpdatedAt(new Date().toLocaleTimeString('ko-KR'));
    _updateAlertBadge();
    document.getElementById('chart-alert-panel').style.display = 'none';

    if (!_isIndex(ticker)) { _loadStockNews(ticker); _loadBrokerResearch(ticker); _loadEarningsStock(ticker); _loadFlowStock(ticker); }
    else { ['stock-news-section', 'broker-research-section', 'earnings-section', 'flow-section'].forEach(id => { const ns = document.getElementById(id); if (ns) ns.innerHTML = ''; }); }
    if (!_isIndex(ticker) && stockKind(stockData) === 'stock') {
      renderStockAnalysis(ticker);
      renderFinancials(ticker);
    } else {
      // 지수·ETF(홈 섹터 칩 등)는 종합 진단·재무제표가 없음 — 요청하면 404
      document.getElementById('stock-analysis-card').style.display = 'none';
      document.getElementById('financials-card').style.display = 'none';
    }

    _startAutoRefresh();
    _mcOnMainLoad(ticker);

  } catch {
    if (stale()) return;
    // 11-12: 예전엔 제목만 바뀌고 이전 종목의 차트·신호·진단·재무가 그대로 남아 착각할 수 있었음
    stopChartTimers();
    _setDummyBanner(false);
    const sb = document.getElementById('chart-sig-badge'); if (sb) sb.hidden = true;
    ['stock-analysis-card', 'financials-card'].forEach(id => {
      const el = document.getElementById(id); if (el) el.style.display = 'none';
    });
    document.getElementById('chart-price-badge').innerHTML = '';
    const starWrap = document.getElementById('chart-star-wrap');
    if (starWrap) starWrap.innerHTML = '';
    document.getElementById('stock-info-panel').innerHTML =
      `<div class="info-placeholder" style="color:var(--red)">"${_escHtml(ticker)}" 종목을 찾을 수 없습니다</div>`;
    document.getElementById('chart-ticker-label').textContent  = ticker;
    document.getElementById('chart-company-label').textContent = '';
    _setNotFound(ticker);
  }
}

// ── 긴 이동평균선용 앞쪽 봉 (/api/chart-warmup, 일봉만) ─────────────────────────
function _warmKeyFor(ticker) {
  if (_currentInterval !== '1d') return '';
  return `${ticker}|${_currentCustomYears ? _currentCustomYears + 'y' : _currentPeriod}`;
}

async function _loadWarmup(ticker, key, stale) {
  if (!key || key === _warmKey || _chartIsDummy) return;
  const q = _currentCustomYears ? `years=${_currentCustomYears}` : `period=${_currentPeriod}`;
  try {
    const warm = await api(`/api/chart-warmup/${encTk(ticker)}?${q}`);
    if (stale() || _warmKeyFor(_currentTicker) !== key) return;
    const first = _lastOhlcv.length ? _lastOhlcv[0].time : null;
    // 서버가 화면 첫 봉보다 앞선 봉만 준다 — 혹시 겹치면 쓰지 않음(선이 어긋나는 것 방지)
    if (!Array.isArray(warm) || !warm.length || !first || warm[warm.length - 1].time >= first) return;
    _warmOhlcv = warm;
    _warmKey   = key;
    if (!_compareMode) _applyIndicators();
  } catch {}
}

// 없는 종목 안내 — 차트 영역 전체를 덮어 이전 종목 차트가 보이지 않게 함. null이면 숨김
function _setNotFound(ticker) {
  const main = document.getElementById('chart-slot-main') || document.querySelector('.chart-main');
  if (!main) return;
  let el = document.getElementById('chart-notfound');
  if (!ticker) { if (el) el.hidden = true; return; }
  if (!el) {
    el = document.createElement('div');
    el.id = 'chart-notfound';
    el.className = 'chart-notfound';
    main.appendChild(el);
  }
  const header = main.querySelector('.chart-header');
  el.style.top = (header ? header.offsetHeight : 64) + 'px';
  el.innerHTML = `<div class="chart-notfound-box">
    <div class="chart-notfound-title">"${_escHtml(ticker)}" 종목을 찾을 수 없습니다</div>
    <div class="chart-notfound-sub">티커를 다시 확인해 주세요. 예: AAPL, BRK/B, 005930.KS</div>
  </div>`;
  el.hidden = false;
}

// ── 예시(더미) 데이터 경고 배너 ──────────────────────────────────────────────
function _isDummyOhlcv(ohlcv) {
  return Array.isArray(ohlcv) && ohlcv.length > 0 && ohlcv[0]._dummy === true;
}

function _setDummyBanner(show, ticker) {
  let el = document.getElementById('chart-dummy-banner');
  if (!el) {
    const anchor = document.getElementById('lw-chart');
    if (!anchor) return;
    el = document.createElement('div');
    el.id = 'chart-dummy-banner';
    el.className = 'chart-dummy-banner';
    el.hidden = true;
    anchor.parentNode.insertBefore(el, anchor);
  }
  if (show) {
    el.textContent = `⚠️ 예시 데이터입니다 — ${ticker || ''} 실시간 시세를 불러오지 못했습니다. 잠시 후 자동 재시도합니다.`;
    el.hidden = false;
  } else {
    el.hidden = true;
  }
}

function _renderCandles(ohlcv, { fit = true } = {}) {
  _applyMainPriceFormat(ohlcv);
  _candleSeries.setData(ohlcv.map(_mainPoint));
  _volSeries.setData(ohlcv.map(_volPoint));   // 거래량 또는 거래대금(보기 설정 '아래 막대')
  // 지표(파란점선의 미래 25칸 포함)를 먼저 붙인 뒤 화면을 맞춰야 맞춘 범위가 밀리지 않는다
  _applyIndicators();
  if (fit) { _fitChart(); _prevVisibleRange = null; _syncFocusBtn(); }
  _updateVolLegend(null);
}

// ── 기술 지표 계산 ────────────────────────────────────────────────────────────
// data_fetcher.py의 _sig_ema/_sig_rsi/_sig_macd/_sig_sto/_sig_bb/_sig_rsi_divergence/
// _sig_weekly_trend/_sig_candle_patterns(1797줄~)가 이 계산들을 서버 배치용으로
// 동일 로직으로 복제해둔 상태 — 여기(MA/BB/RSI다이버전스/주봉리샘플/캔들패턴/MACD/
// STO/RSI) 중 하나를 고치면 반대쪽도 같이 확인할 것.
function _calcMA(closes, period) {
  return closes.map((_, i) => {
    if (i < period - 1) return null;
    return closes.slice(i - period + 1, i + 1).reduce((a, b) => a + b, 0) / period;
  });
}

// 파란점선: EMA26(종가) + 대표가(고+저+종)/3의 26일 표준편차 × 2.5 를 25봉 앞(미래 쪽)으로 옮긴 선.
// bars = 앞쪽 warmup + 화면 봉, warmLen = 앞쪽 봉 수, times = 화면 봉 시각.
// 반환: Lightweight Charts 선 데이터 — 화면 기간 + 마지막 봉 이후 25개 미래 시각까지.
// 화면 표시 전용(신호 계산에는 쓰지 않음 → data_fetcher.py 이중 구현 대상 아님)
const _BLUE_SHIFT = 25;
function _calcBlueDotted(bars, warmLen, times) {
  const n = 26, k = 2.5;
  const closes = bars.map(b => b.close);
  const tp     = bars.map(b => (b.high + b.low + b.close) / 3);
  const ema    = _calcEMA(closes, n);
  const out = [];
  const future = _futureTimes(times, _BLUE_SHIFT);
  for (let i = n - 1; i < bars.length; i++) {
    if (ema[i] == null) continue;
    const s = tp.slice(i - n + 1, i + 1);
    const m = s.reduce((a, b) => a + b, 0) / n;
    const sd = Math.sqrt(s.reduce((a, b) => a + (b - m) ** 2, 0) / n);
    const j = i + _BLUE_SHIFT - warmLen;          // 화면 봉 기준 위치
    if (j < 0) continue;
    const t = j < times.length ? times[j] : future[j - times.length];
    if (t == null) continue;
    out.push({ time: t, value: +(ema[i] + k * sd).toFixed(4) });
  }
  return out;
}

// 계산 배열(앞쪽 warmup 포함)을 shift봉 옮겨 화면 시각에 맞춘 선 데이터로. shift>0이면 미래 쪽으로 이어진다.
function _shiftedData(vals, shift, warmLen, times) {
  const future = shift > 0 ? _futureTimes(times, shift) : [];
  const out = [];
  for (let i = 0; i < vals.length; i++) {
    const v = vals[i];
    if (v == null || !isFinite(v)) continue;
    const j = i + shift - warmLen;
    if (j < 0) continue;
    const t = j < times.length ? times[j] : future[j - times.length];
    if (t == null) continue;
    out.push({ time: t, value: +v.toFixed(4) });
  }
  return out;
}

// 일목균형표 (표준 9·26·52): 전환선·기준선은 그 자리, 선행스팬1·2는 26봉 앞, 후행스팬은 종가를 26봉 뒤에 그린다
const _ICHI_SHIFT = 26;
function _calcIchimoku(bars) {
  const mid = (i, n) => {
    if (i < n - 1) return null;
    let h = -Infinity, l = Infinity;
    for (let k = i - n + 1; k <= i; k++) { if (bars[k].high > h) h = bars[k].high; if (bars[k].low < l) l = bars[k].low; }
    return (h + l) / 2;
  };
  const tenkan = bars.map((_, i) => mid(i, 9));
  const kijun  = bars.map((_, i) => mid(i, 26));
  const spanA  = tenkan.map((t, i) => t == null || kijun[i] == null ? null : (t + kijun[i]) / 2);
  const spanB  = bars.map((_, i) => mid(i, 52));
  return { tenkan, kijun, spanA, spanB, chikou: bars.map(b => b.close) };
}

// OBV: 첫날 0, 종가가 오르면 +거래량, 내리면 −거래량, 같으면 그대로
function _calcOBV(bars) {
  let obv = 0;
  return bars.map((b, i) => {
    if (i > 0) { const c = b.close, p = bars[i - 1].close; if (c > p) obv += b.volume || 0; else if (c < p) obv -= b.volume || 0; }
    return obv;
  });
}

// 공구리(단테공구리) — 키움증권 수식 그대로 (P2=5). 화면 표시 전용.
//   HT = HIGHEST(H,P2), NewH = VALUEWHEN(1, H>HT(1), H)            ← 5일 신고가가 나온 봉의 고가
//   BOX1 = HIGHEST(H,P2-2) < HIGHEST(H,P2-1)                        ← 3봉 전 고가가 그 뒤 3봉보다 높음
//   TOP = VALUEWHEN(1, BarsSince(H>HT(1))==P2-2 AND BOX1, NewH)     ← 신고가 뒤 3봉 동안 안 깨지면 확정
// (원본 수식 첫 줄 shift((고9+저9+고26+저26)/4, 25)는 출력에 쓰이지 않아 제외 — 일목 선행스팬1과 같은 값)
const _GGR_P2 = 5;
function _calcGongguri(bars, p2 = _GGR_P2) {
  const n = bars.length, H = bars.map(b => b.high);
  const hiN = (i, len) => { let m = -Infinity; for (let k = Math.max(0, i - len + 1); k <= i; k++) if (H[k] > m) m = H[k]; return m; };
  const newHigh = H.map((h, i) => i >= p2 && h > hiN(i - 1, p2));      // H > HT(1)
  const top = new Array(n).fill(null);
  let lastNew = -1, cur = null;
  for (let i = 0; i < n; i++) {
    if (newHigh[i]) lastNew = i;
    const barsSince = lastNew < 0 ? -1 : i - lastNew;
    const box1 = i >= p2 - 1 && hiN(i, p2 - 2) < hiN(i, p2 - 1);
    if (barsSince === p2 - 2 && box1) cur = H[lastNew];               // NewH = 그 신고가 봉의 고가
    top[i] = cur;
  }
  return top;
}

// 역매공파(역배열 매집 공략) — 화면 표시 전용, 매수·매도 신호 계산과 무관(data_fetcher.py 이중 구현 대상 아님).
// 조건: ① 112<224<448일선 ② 최근 20일 안에 거래량이 직전 20일 평균의 2배 이상인 양봉
//       ③ 종가가 파란점선 또는 112·224일선의 ±3% 안 ④ 몸통 2% 이하 양봉. 매집 거래량 3배↑면 초록, 아니면 노랑.
const _YMGP = { near: 0.03, body: 0.02, volX: 2, strongX: 3, look: 20, labelGap: 5 };
function _calcYmgpMarkers(bars, warmLen, times) {
  const closes = bars.map(b => b.close), vols = bars.map(b => b.volume || 0);
  const ma112 = _calcMA(closes, 112), ma224 = _calcMA(closes, 224), ma448 = _calcMA(closes, 448);
  // 파란점선이 k번째 봉에 찍히는 값 = k-25번째 봉에서 계산한 값
  const tp = bars.map(b => (b.high + b.low + b.close) / 3), ema = _calcEMA(closes, 26);
  const blueAt = k => {
    const i = k - _BLUE_SHIFT;
    if (i < 25 || ema[i] == null) return null;
    const s = tp.slice(i - 25, i + 1), m = s.reduce((a, b) => a + b, 0) / 26;
    return ema[i] + 2.5 * Math.sqrt(s.reduce((a, b) => a + (b - m) ** 2, 0) / 26);
  };
  // 매집 거래량 배수: 그날 거래량 ÷ 직전 20일 평균 (양봉만)
  const accRatio = vols.map((v, i) => {
    if (i < 20 || bars[i].close <= bars[i].open) return 0;
    let sum = 0; for (let k = i - 20; k < i; k++) sum += vols[k];
    return sum > 0 ? v / (sum / 20) : 0;
  });
  const out = [];
  let lastMark = -Infinity;
  for (let k = Math.max(warmLen, 0); k < bars.length; k++) {
    const b = bars[k];
    if (ma448[k] == null || !(ma112[k] < ma224[k] && ma224[k] < ma448[k])) continue;           // ①
    if (!(b.close > b.open) || (b.close - b.open) / b.open > _YMGP.body) continue;              // ④
    const refs = [blueAt(k), ma112[k], ma224[k]].filter(v => v != null && v > 0);
    if (!refs.some(r => Math.abs(b.close - r) / r <= _YMGP.near)) continue;                     // ③
    let best = 0;
    for (let i = Math.max(0, k - _YMGP.look + 1); i <= k; i++) best = Math.max(best, accRatio[i]);
    if (best < _YMGP.volX) continue;                                                            // ②
    const j = k - warmLen;
    out.push({
      time: times[j], position: 'belowBar', shape: 'square', size: 1,
      color: best >= _YMGP.strongX ? '#22c55e' : '#eab308',
      text: j - lastMark > _YMGP.labelGap ? '바닥 매집' : '',
    });
    lastMark = j;
  }
  return out;
}

// 마지막 봉 다음부터 count개의 미래 시각. 일봉은 주말 건너뜀(공휴일은 모름), 월봉·연봉은 달·해 단위,
// 분봉·시봉(숫자 시각)은 마지막 간격만큼.
function _futureTimes(times, count) {
  if (!times.length) return [];
  const last = times[times.length - 1];
  const res = [];
  if (typeof last === 'number') {
    const step = times.length > 1 ? last - times[times.length - 2] : 60;
    for (let i = 1; i <= count; i++) res.push(last + step * i);
    return res;
  }
  const d = new Date(last + 'T00:00:00Z');
  const fmt = x => x.toISOString().slice(0, 10);
  while (res.length < count) {
    if (_currentInterval === 'mo')      d.setUTCMonth(d.getUTCMonth() + 1);
    else if (_currentInterval === 'yr') d.setUTCFullYear(d.getUTCFullYear() + 1);
    else {
      d.setUTCDate(d.getUTCDate() + 1);
      if (d.getUTCDay() === 0 || d.getUTCDay() === 6) continue;
    }
    res.push(fmt(d));
  }
  return res;
}

function _calcBB(closes, period = 20, mult = 2) {
  const upper = [], mid = [], lower = [];
  closes.forEach((_, i) => {
    if (i < period - 1) { upper.push(null); mid.push(null); lower.push(null); return; }
    const slice = closes.slice(i - period + 1, i + 1);
    const mean  = slice.reduce((a, b) => a + b, 0) / period;
    const std   = Math.sqrt(slice.reduce((a, b) => a + (b - mean) ** 2, 0) / period);
    mid.push(mean);
    upper.push(mean + mult * std);
    lower.push(mean - mult * std);
  });
  return { upper, mid, lower };
}

// ── RSI 다이버전스 탐지 ────────────────────────────────────────────────────────
// 강세 다이버전스: 가격 저점↓ + RSI 저점↑ → 하락 모멘텀 약화 → +1
// 약세 다이버전스: 가격 고점↑ + RSI 고점↓ → 상승 모멘텀 약화 → -1
function _calcRSIDivergence(closes, order = 5) {
  const rsi    = _calcRSI(closes);
  const n      = closes.length;
  const divSig = new Array(n).fill(0);
  const pivotLows = [], pivotHighs = [];

  for (let i = order; i < n - order; i++) {
    if (rsi[i] == null) continue;
    let isLow = true, isHigh = true;
    for (let j = i - order; j <= i + order; j++) {
      if (j === i) continue;
      if (closes[j] <= closes[i]) isLow  = false;
      if (closes[j] >= closes[i]) isHigh = false;
    }
    if (isLow)  pivotLows.push(i);
    if (isHigh) pivotHighs.push(i);
  }

  for (let k = 1; k < pivotLows.length; k++) {
    const [i1, i2] = [pivotLows[k-1], pivotLows[k]];
    const gap = i2 - i1;
    if (gap < 5 || gap > 60) continue;
    if (closes[i2] < closes[i1] && rsi[i2] > rsi[i1]) divSig[i2] = 1;
  }

  for (let k = 1; k < pivotHighs.length; k++) {
    const [i1, i2] = [pivotHighs[k-1], pivotHighs[k]];
    const gap = i2 - i1;
    if (gap < 5 || gap > 60) continue;
    if (closes[i2] > closes[i1] && rsi[i2] < rsi[i1]) divSig[i2] = -1;
  }

  return divSig;
}

// ── 멀티 타임프레임: 일봉 → 주봉 집계 ────────────────────────────────────────
// bar.time은 인터벌에 따라 형식이 다름: 분봉~시봉은 UTC 초단위 숫자, 일봉 이상은 "YYYY-MM-DD" 문자열
function _parseBarTime(t) {
  if (typeof t === 'number') return new Date(t * 1000);
  return new Date(t + 'T00:00:00Z');
}
function _resampleWeekly(ohlcv) {
  const byWeek = new Map();
  for (const bar of ohlcv) {
    const d   = _parseBarTime(bar.time);
    const dow = d.getUTCDay();                            // 0=일, 1=월...
    const mon = new Date(d);
    mon.setUTCDate(d.getUTCDate() - (dow === 0 ? 6 : dow - 1));
    mon.setUTCHours(0, 0, 0, 0);
    const key = mon.getTime();
    if (!byWeek.has(key)) {
      byWeek.set(key, { time: Math.floor(mon.getTime() / 1000),
                        open: bar.open, high: bar.high, low: bar.low, close: bar.close });
    } else {
      const w = byWeek.get(key);
      w.high  = Math.max(w.high, bar.high);
      w.low   = Math.min(w.low,  bar.low);
      w.close = bar.close;
    }
  }
  return [...byWeek.entries()].sort((a, b) => a[0] - b[0]).map(([, v]) => v);
}

// 주봉 MA13(3개월) 기반 추세를 일봉 배열로 반환 (1=상승, -1=하락, 0=중립)
function _getWeeklyTrendArray(ohlcv, maPeriod = 13) {
  const weekly = _resampleWeekly(ohlcv);
  const wc     = weekly.map(w => w.close);
  const wma    = _calcMA(wc, maPeriod);
  const wtList = weekly.map((w, i) => ({
    time:  w.time,
    trend: wma[i] == null ? 0 : wc[i] > wma[i] ? 1 : -1,
  }));
  const n      = ohlcv.length;
  const result = new Array(n).fill(0);
  let j = 0;
  for (let i = 0; i < n; i++) {
    // 11-28 고침: 일봉 time은 'YYYY-MM-DD' 글자라 주봉(초 숫자)과 비교가 늘 거짓 → 일봉에서 주봉 필터가 안 걸리고 있었음
    const t = typeof ohlcv[i].time === 'number' ? ohlcv[i].time : Math.floor(_parseBarTime(ohlcv[i].time).getTime() / 1000);
    while (j < wtList.length - 1 && wtList[j + 1].time <= t) j++;
    if (j < wtList.length && wtList[j].time <= t) result[i] = wtList[j].trend;
  }
  return result;
}

// ── 캔들 패턴 탐지 ────────────────────────────────────────────────────────────
// Hammer(+1), Shooting Star(-1), Bullish/Bearish Engulfing(±1)
function _calcCandlePatterns(ohlcv) {
  const n   = ohlcv.length;
  const pat = new Array(n).fill(0);

  for (let i = 1; i < n; i++) {
    const { open: o, high: h, low: l, close: c } = ohlcv[i];
    const { open: po, close: pc } = ohlcv[i - 1];
    const body  = Math.abs(c - o);
    const range = h - l;
    if (range === 0 || body === 0) continue;
    const upper = h - Math.max(o, c);  // 위 꼬리
    const lower = Math.min(o, c) - l;  // 아래 꼬리

    if      (lower >= 2 * body && upper <= body * 0.3)               pat[i] =  1; // Hammer
    else if (upper >= 2 * body && lower <= body * 0.3)               pat[i] = -1; // Shooting Star
    else if (pc < po && c > o && o <= pc && c >= po)                 pat[i] =  1; // Bullish Engulfing
    else if (pc > po && c < o && o >= pc && c <= po)                 pat[i] = -1; // Bearish Engulfing
  }

  return pat;
}

function _calcEMA(closes, period) {
  const k = 2 / (period + 1);
  const ema = [];
  let prev = null;
  for (let i = 0; i < closes.length; i++) {
    if (i < period - 1) { ema.push(null); continue; }
    if (i === period - 1) {
      prev = closes.slice(0, period).reduce((a, b) => a + b, 0) / period;
      ema.push(prev);
    } else {
      prev = closes[i] * k + prev * (1 - k);
      ema.push(prev);
    }
  }
  return ema;
}

function _calcMACD(closes, fast = 12, slow = 26, signal = 9) {
  const ema12 = _calcEMA(closes, fast);
  const ema26 = _calcEMA(closes, slow);
  const macdVals = ema12.map((v, i) => v != null && ema26[i] != null ? v - ema26[i] : null);

  // Signal = EMA(signal) of MACD line
  const firstIdx = macdVals.findIndex(v => v != null);
  const signalVals = new Array(macdVals.length).fill(null);
  if (firstIdx === -1 || firstIdx + signal - 1 >= macdVals.length) {
    return { macd: macdVals, signal: signalVals, hist: signalVals };
  }
  const sigK = 2 / (signal + 1);
  let prevSig = macdVals.slice(firstIdx, firstIdx + signal).reduce((a, b) => a + b, 0) / signal;
  signalVals[firstIdx + signal - 1] = prevSig;
  for (let i = firstIdx + signal; i < macdVals.length; i++) {
    if (macdVals[i] == null) { signalVals[i] = null; continue; }
    prevSig = macdVals[i] * sigK + prevSig * (1 - sigK);
    signalVals[i] = prevSig;
  }

  const hist = macdVals.map((v, i) =>
    v != null && signalVals[i] != null ? v - signalVals[i] : null
  );
  return { macd: macdVals, signal: signalVals, hist };
}

function _calcStochastic(ohlcv, period = 14, smoothD = 3) {
  const len = ohlcv.length;
  const rawK = new Array(len).fill(null);
  for (let i = period - 1; i < len; i++) {
    const slice  = ohlcv.slice(i - period + 1, i + 1);
    const highest = Math.max(...slice.map(d => d.high));
    const lowest  = Math.min(...slice.map(d => d.low));
    rawK[i] = highest === lowest ? 50 : ((ohlcv[i].close - lowest) / (highest - lowest)) * 100;
  }
  const dVals = _calcMA(rawK, smoothD);   // %D = SMA(%K, 3)
  return { k: rawK, d: dVals };
}

// line1이 line2를 돌파하는 시점 감지 → LW markers 배열 반환
function _findCrossovers(line1, line2, times) {
  const markers = [];
  for (let i = 1; i < line1.length; i++) {
    if (line1[i] == null || line2[i] == null || line1[i-1] == null || line2[i-1] == null) continue;
    const crossUp   = line1[i-1] <= line2[i-1] && line1[i] > line2[i];
    const crossDown = line1[i-1] >= line2[i-1] && line1[i] < line2[i];
    if (crossUp)   markers.push({ time: times[i], position: 'belowBar', color: C_UP, shape: 'arrowUp',   size: 1 });
    if (crossDown) markers.push({ time: times[i], position: 'aboveBar', color: C_DN, shape: 'arrowDown', size: 1 });
  }
  return markers;
}

function _calcRSI(closes, period = 14) {
  if (closes.length < period + 1) return [];
  const rsi = new Array(period).fill(null);
  let avgGain = 0, avgLoss = 0;
  for (let i = 1; i <= period; i++) {
    const d = closes[i] - closes[i - 1];
    if (d > 0) avgGain += d; else avgLoss += Math.abs(d);
  }
  avgGain /= period; avgLoss /= period;
  rsi.push(avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss));
  for (let i = period + 1; i < closes.length; i++) {
    const d    = closes[i] - closes[i - 1];
    const gain = d > 0 ? d : 0;
    const loss = d < 0 ? Math.abs(d) : 0;
    avgGain = (avgGain * (period - 1) + gain) / period;
    avgLoss = (avgLoss * (period - 1) + loss) / period;
    rsi.push(avgLoss === 0 ? 100 : 100 - 100 / (1 + avgGain / avgLoss));
  }
  return rsi;
}

// ── 지표 적용 ─────────────────────────────────────────────────────────────────
function _applyIndicators() {
  if (!_lastOhlcv.length) return;
  const times  = _lastOhlcv.map(d => d.time);
  const closes = _lastOhlcv.map(d => d.close);

  const _setLine = (key, color, width = 1.5) => {
    if (!_indSeries[key]) {
      _indSeries[key] = _lwChart.addLineSeries({
        color, lineWidth: width,
        priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
        ..._overlayScaleOpts(),
      });
    }
  };
  const _rmLine = key => {
    if (_indSeries[key]) { _lwChart.removeSeries(_indSeries[key]); _indSeries[key] = null; }
  };
  const _toData = (vals) => vals.map((v, i) => v != null ? { time: times[i], value: +v.toFixed(4) } : null).filter(Boolean);

  // 이동평균선 6개 (5·20·60·112·224·448) — 일봉이면 화면 앞쪽 봉(warmup)까지 이어 붙여 계산하고
  // 화면 기간 부분만 그린다. 그래서 1년 화면에서도 448일선이 첫 봉부터 나온다.
  const warm     = _currentInterval === '1d' ? _warmOhlcv : [];
  const fullBars = warm.length ? warm.concat(_lastOhlcv) : _lastOhlcv;
  const fullC    = fullBars.map(d => d.close);
  const visible  = vals => vals.slice(warm.length);   // 계산 결과에서 화면 기간만
  for (const d of _IND_MA) {
    if (_activeInds.has(d.id) && fullC.length >= d.period) {
      _setLine(d.id, d.color, d.period >= 112 ? 1.6 : 1.5);
      _indSeries[d.id].setData(_toData(visible(_calcMA(fullC, d.period))));
    } else { _rmLine(d.id); }
  }

  // 파란점선 — EMA26(종가) + 대표가 26일 표준편차×2.5, 25봉 앞으로 옮김(오늘 이후 25봉까지 그려짐)
  if (_activeInds.has('blue') && fullBars.length >= 27) {
    if (!_indSeries.blue) {
      _indSeries.blue = _lwChart.addLineSeries({
        color: '#2f81f7', lineWidth: 2, lineStyle: LightweightCharts.LineStyle.Dashed,
        priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
        ..._overlayScaleOpts(),
      });
    }
    _indSeries.blue.setData(_calcBlueDotted(fullBars, warm.length, times));
  } else { _rmLine('blue'); }

  // 일목균형표 — 선 5개는 시리즈로, 구름(선행스팬1·2 사이 칠하기)은 지표 레이어 캔버스에 그린다
  const ICHI_KEYS = ['ichiT', 'ichiK', 'ichiA', 'ichiB', 'ichiC'];
  if (_activeInds.has('ichi') && fullBars.length >= 52) {
    const ich = _calcIchimoku(fullBars);
    const style = { ichiT: ['#ef4444', 1.5], ichiK: ['#3b82f6', 1.5], ichiA: ['rgba(34,197,94,0.6)', 1],
                    ichiB: ['rgba(239,68,68,0.6)', 1], ichiC: ['rgba(163,163,163,0.65)', 1] };
    ICHI_KEYS.forEach(k => _setLine(k, style[k][0], style[k][1]));
    _indSeries.ichiT.setData(_shiftedData(ich.tenkan, 0, warm.length, times));
    _indSeries.ichiK.setData(_shiftedData(ich.kijun,  0, warm.length, times));
    const a = _shiftedData(ich.spanA, _ICHI_SHIFT, warm.length, times);
    const b = _shiftedData(ich.spanB, _ICHI_SHIFT, warm.length, times);
    _indSeries.ichiA.setData(a);
    _indSeries.ichiB.setData(b);
    _indSeries.ichiC.setData(_shiftedData(ich.chikou, -_ICHI_SHIFT, warm.length, times));
    _ichiCloud = { a, b };
  } else {
    ICHI_KEYS.forEach(_rmLine);
    _ichiCloud = null;
  }

  // VWAP — 화면 기간 첫 봉부터 누적한 거래량 가중 평균가
  if (_activeInds.has('vwap')) {
    _setLine('vwap', '#0ea5e9', 2);
    let pv = 0, vv = 0;
    _indSeries.vwap.setData(_lastOhlcv.map((d, i) => {
      const v = d.volume || 0; pv += (d.high + d.low + d.close) / 3 * v; vv += v;
      return vv > 0 ? { time: times[i], value: +(pv / vv).toFixed(4) } : null;
    }).filter(Boolean));
  } else { _rmLine('vwap'); }

  // OBV — 거래량 영역(아래쪽)에 별도 눈금으로 겹쳐 그림
  if (_activeInds.has('obv')) {
    if (!_indSeries.obv) {
      _indSeries.obv = _lwChart.addLineSeries({
        color: '#0891b2', lineWidth: 2, priceScaleId: 'obv',
        priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
      });
      _lwChart.priceScale('obv').applyOptions({ scaleMargins: { top: 0.8, bottom: 0.02 }, visible: false });
    }
    _indSeries.obv.setData(_calcOBV(_lastOhlcv).map((v, i) => ({ time: times[i], value: v })));
  } else { _rmLine('obv'); }

  // 공구리 — 노란 계단선
  if (_activeInds.has('ggr') && fullBars.length > _GGR_P2 + 3) {
    if (!_indSeries.ggr) {
      _setLine('ggr', '#f5c518', 2);
      _indSeries.ggr.applyOptions({ lineType: LightweightCharts.LineType.WithSteps });
    }
    _indSeries.ggr.setData(_shiftedData(_calcGongguri(fullBars), 0, warm.length, times));
  } else { _rmLine('ggr'); }

  // 역매공파 표시(네모) — 신호 화살표와 함께 _setMainMarkers()에서 붙인다
  _ymgpMarkers = _activeInds.has('ymgp') && !_chartIsDummy ? _calcYmgpMarkers(fullBars, warm.length, times) : [];

  // Bollinger Bands
  if (_activeInds.has('bb')) {
    const bb = _calcBB(closes);
    // fill·mask는 _createLWChart()에서 이미 생성됨 — 데이터만 세팅
    _indSeries.bbFill.setData(_toData(bb.upper));
    _indSeries.bbMask.setData(_toData(bb.lower));
    _setLine('bbU', 'rgba(188,140,255,0.85)', 1);
    _setLine('bbM', 'rgba(188,140,255,0.45)', 1);
    _setLine('bbL', 'rgba(188,140,255,0.85)', 1);
    _indSeries.bbU.setData(_toData(bb.upper));
    _indSeries.bbM.setData(_toData(bb.mid));
    _indSeries.bbL.setData(_toData(bb.lower));
  } else {
    _indSeries.bbFill.setData([]);
    _indSeries.bbMask.setData([]);
    _rmLine('bbU'); _rmLine('bbM'); _rmLine('bbL');
  }

  // Volume MA (20일, vol 스케일에 오버레이)
  if (_activeInds.has('volma')) {
    const volumes = _lastOhlcv.map(_volBarVal);   // 아래 막대가 거래대금이면 거래대금 20일 평균
    const volMaVals = _calcMA(volumes, 20);
    if (!_indSeries.volma) {
      _indSeries.volma = _lwChart.addLineSeries({
        color: 'rgba(255,166,77,0.85)', lineWidth: 1.5,
        priceScaleId: 'vol',
        priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false,
      });
    }
    _indSeries.volma.setData(_toData(volMaVals));
  } else { _rmLine('volma'); }

  // RSI
  const rsiPanel = document.getElementById('rsi-panel');
  if (_activeInds.has('rsi')) {
    rsiPanel.style.display = '';
    if (!_rsiChart) _createRSIChart();
    const rsiVals = _calcRSI(closes);
    const rsiData = rsiVals.map((v, i) => v != null ? { time: times[i], value: +v.toFixed(2) } : null).filter(Boolean);
    _rsiSeries.setData(rsiData);
    const t0 = times[0], t1 = times[times.length - 1];
    _rsiOb.setData([{ time: t0, value: 70 }, { time: t1, value: 70 }]);
    _rsiOs.setData([{ time: t0, value: 30 }, { time: t1, value: 30 }]);
  } else {
    rsiPanel.style.display = 'none';
  }

  // MACD
  const macdPanel = document.getElementById('macd-panel');
  if (_activeInds.has('macd')) {
    macdPanel.style.display = '';
    if (!_macdChart) _createMACDChart();
    const { macd, signal: sig, hist } = _calcMACD(closes);
    const toD = (vals) => vals.map((v, i) => v != null ? { time: times[i], value: +v.toFixed(4) } : null).filter(Boolean);
    _macdLine.setData(toD(macd));
    _macdSignal.setData(toD(sig));
    _macdHist.setData(hist.map((v, i) => v != null ? {
      time: times[i], value: +v.toFixed(4),
      color: v >= 0 ? cUp(0.7) : cDn(0.7),
    } : null).filter(Boolean));
    // MACD × Signal 크로스오버 마커
    _macdLine.setMarkers(_findCrossovers(macd, sig, times));
  } else {
    macdPanel.style.display = 'none';
  }

  // Stochastic
  const stoPanel = document.getElementById('sto-panel');
  if (_activeInds.has('sto')) {
    stoPanel.style.display = '';
    if (!_stoChart) _createSTOChart();
    const { k, d } = _calcStochastic(_lastOhlcv);
    const fixedScale = () => ({ priceRange: { minValue: 0, maxValue: 100 } });
    const toS = (vals) => vals.map((v, i) => v != null ? { time: times[i], value: +v.toFixed(2) } : null).filter(Boolean);
    _stoK.setData(toS(k));
    _stoD.setData(toS(d));
    const t0 = times[0], t1 = times[times.length - 1];
    _stoOb.setData([{ time: t0, value: 80 }, { time: t1, value: 80 }]);
    _stoOs.setData([{ time: t0, value: 20 }, { time: t1, value: 20 }]);
    // %K × %D 크로스오버 마커
    _stoK.setMarkers(_findCrossovers(k, d, times));
  } else {
    stoPanel.style.display = 'none';
  }

  if (_chartIsDummy) {
    // 예시 데이터 위에 가짜 매수/매도 신호를 띄우지 않는다
    _candleSeries.setMarkers([]);
    _sigEvents = []; _sigLevels = null; _clearSignalExtras();
    _renderSignalCard();   // 더미면 배지 숨김
  } else {
    _applySignalMarkers();
    _renderSignalCard();
  }
  _resizeChartPanels();
  _scheduleIndOverlay();
}

// ── 복합 매수/매도 시그널 ────────────────────────────────────────────────────
// data_fetcher.py compute_today_signal()과 같은 로직 — 한쪽을 고치면 다른 쪽도 같이 고친다.
// 11-28: MA50 추세 필터 뺌 — 5년 백테스트에서 넣으면 매수 10일 적중률이 60~65% → 50%로 떨어짐
//        (decisions/003 검증 로직엔 원래 없었음, scripts/backtest_trend_signals.py)
// ohlcv·ticker를 받아 여러 칸(작은 차트)에서도 같은 계산을 쓴다. lab = 그 봉의 지표별 상태 설명(이유 풍선용)
function _calcSignals(ohlcv = _lastOhlcv, ticker = _currentTicker) {
  if (!ohlcv || !ohlcv.length) return null;
  const closes = ohlcv.map(d => d.close);
  const times  = ohlcv.map(d => d.time);
  const n      = closes.length;
  const sig    = new Array(n).fill(0);  // 각 시점 합산 점수
  const st     = { macd: new Array(n).fill(0), rsi: new Array(n).fill(0), sto: new Array(n).fill(0), div: new Array(n).fill(0) };
  const lab    = { macd: new Array(n).fill(''), rsi: new Array(n).fill(''), sto: new Array(n).fill('') };
  const isKr   = _isKrStock(ticker);

  // MACD: 골든크로스→+1, 데드크로스는 MACD값이 음수일 때만 -1 (제로라인 필터)
  if (_activeInds.has('macd')) {
    const { macd, signal: msig } = _calcMACD(closes);
    let state = 0, why = '';
    for (let i = 1; i < n; i++) {
      if (macd[i] != null && msig[i] != null && macd[i-1] != null && msig[i-1] != null) {
        if (macd[i-1] <= msig[i-1] && macd[i] > msig[i]) { state = 1; why = 'MACD 골든크로스'; }
        else if (macd[i-1] >= msig[i-1] && macd[i] < msig[i]) {
          state = macd[i] < 0 ? -1 : 0;  // 데드크로스 + MACD 음수만 매도
          why = state ? 'MACD 데드크로스 (0선 아래)' : '';
        }
      }
      if (macd[i] == null || msig[i] == null) continue;
      sig[i] += state; st.macd[i] = state; lab.macd[i] = why;
    }
  }

  // RSI: 과매도 탈출(30 상향) → +1 매수, 과매수 탈출(70 하향) → -1 매도
  if (_activeInds.has('rsi')) {
    const rsi = _calcRSI(closes);
    let state = 0, why = '';
    for (let i = 1; i < rsi.length; i++) {
      if (rsi[i] == null || rsi[i-1] == null) continue;
      if (rsi[i-1] < 30 && rsi[i] >= 30)       { state = 1;  why = 'RSI 과매도 탈출 (30 위로)'; }
      else if (rsi[i-1] >= 30 && rsi[i] < 30)  { state = -1; why = 'RSI 과매도 진입 (30 아래로)'; }
      else if (rsi[i-1] > 70 && rsi[i] <= 70)  { state = -1; why = 'RSI 과매수 이탈 (70 아래로)'; }
      else if (rsi[i-1] <= 70 && rsi[i] > 70)  { state = 1;  why = 'RSI 과매수 진입 (강한 상승)'; }
      sig[i] += state; st.rsi[i] = state; lab.rsi[i] = why;
    }
  }

  // STO: 과매도 존(이전봉 ≤30)에서 골든크로스 → +1, 과매수 존(이전봉 ≥70)에서 데드크로스 → -1
  if (_activeInds.has('sto')) {
    const { k, d } = _calcStochastic(ohlcv);
    let state = 0, why = '';
    for (let i = 1; i < n; i++) {
      if (k[i] == null || d[i] == null || k[i-1] == null || d[i-1] == null) continue;
      const crossUp   = k[i-1] <= d[i-1] && k[i] > d[i];
      const crossDown = k[i-1] >= d[i-1] && k[i] < d[i];
      if (crossUp   && k[i-1] <= 30) { state = 1;  why = 'STO 과매도권 골든크로스'; }
      if (crossDown && k[i-1] >= 70) { state = -1; why = 'STO 과매수권 데드크로스'; }
      sig[i] += state; st.sto[i] = state; lab.sto[i] = why;
    }
  }

  // RSI 다이버전스 보너스 (RSI 활성 시 각 다이버전스 포인트에 ±1 추가)
  if (_activeInds.has('rsi')) {
    const divSig = _calcRSIDivergence(closes);
    for (let i = 0; i < n; i++) { sig[i] += divSig[i]; st.div[i] = divSig[i]; }
  }

  // 캔들 패턴: 백테스트에서 정확도 저하 확인 → 스코어 미반영, UI 표시만

  // ── 주봉 추세 필터 ──────────────────────────────────────────────────────────
  // 주봉 MA13(3개월): 주봉 상승 시 매도 억제, 주봉 하락 시 매수 억제
  const wTrend = _getWeeklyTrendArray(ohlcv, 13);
  for (let i = 0; i < n; i++) {
    if (wTrend[i] ===  1 && sig[i] < 0) sig[i] = 0;
    if (wTrend[i] === -1 && sig[i] > 0) sig[i] = 0;
  }

  // ── BB %B 필터 ──────────────────────────────────────────────────────────────
  // 매수(sig≥2): 가격이 BB 하단 35% 이하일 때만 유효 (과매도 구간 확인)
  // 매도(sig≤-2): 가격이 BB 상단 65% 이상일 때만 유효 (과매수 구간 확인)
  const { upper: _bbU, lower: _bbL } = _calcBB(closes, 20, 2);
  const pbArr = new Array(n).fill(null);
  const sellPbThr = isKr ? 0.85 : 0.65;  // KR: 0.85 (백테스트 매도 +4%p), US: 0.65
  for (let i = 0; i < n; i++) {
    const bw = _bbU[i] != null ? _bbU[i] - _bbL[i] : null;
    if (bw == null || bw === 0) continue;
    const pb = (closes[i] - _bbL[i]) / bw;
    pbArr[i] = pb;
    if (sig[i] >= 2  && pb >= 0.35)        sig[i] = 0;  // 매수인데 하단 근처 아님 → 차단
    if (sig[i] <= -2 && pb <= sellPbThr)   sig[i] = 0;  // 매도인데 상단 근처 아님 → 차단
  }

  // ── [전략B] KR 전용: 매도 신호 약세 캔들 확인 ────────────────────────────────
  // 백테스트 KR 매도 60.6% → 68.0% (+7.4%p) — 슈팅스타/베어리시 인걸핑 없으면 차단
  if (isKr) {
    const krPat = _calcCandlePatterns(ohlcv);
    for (let i = 0; i < n; i++) {
      if (sig[i] <= -2) {
        const hasBearish = krPat[i] < 0
          || (i >= 1 && krPat[i-1] < 0)
          || (i >= 2 && krPat[i-2] < 0);
        if (!hasBearish) sig[i] = 0;
      }
    }
  }

  const activeCount = (_activeInds.has('macd') ? 1 : 0) +
                      (_activeInds.has('rsi')  ? 1 : 0) +
                      (_activeInds.has('sto')  ? 1 : 0);
  return { sig, times, activeCount, st, lab, pb: pbArr, isKr };
}

// 신호 한 개의 이유 (풍선) — 그 봉에서 같은 방향으로 점수를 준 지표들 + 통과한 필터
function _signalReasons(r, i, buy) {
  const s = buy ? 1 : -1, out = [];
  ['macd', 'rsi', 'sto'].forEach(k => { if (r.st[k][i] === s && r.lab[k][i]) out.push(r.lab[k][i]); });
  if (r.st.div[i] === s) out.push(buy ? 'RSI 강세 다이버전스' : 'RSI 약세 다이버전스');
  if (r.pb[i] != null) out.push(`BB %B ${Math.round(r.pb[i] * 100)}% (${buy ? '하단 근처 ✓' : '상단 근처 ✓'})`);
  if (!buy && r.isKr) out.push('약세 캔들 확인 ✓');
  return out;
}

// 매수·매도 화살표 + 신호 목록 (큰 차트·작은 차트 공용). short = 4칸일 때 글자 없이
function _buildSignalMarkers(ohlcv, ticker, short = false) {
  const r = _calcSignals(ohlcv, ticker);
  if (!r || r.activeCount === 0) return { markers: [], events: [] };
  // score>=2 + BB%B 통과 시 마커 표시 (score=3 시도 후 되돌림: 매도 신호 소멸 문제)
  const threshold = r.activeCount >= 3 ? 2 : 1;
  const markers = [], events = [];
  let prevScore = 0;
  for (let i = 1; i < r.sig.length; i++) {
    const s = r.sig[i];
    if (s === prevScore) continue;
    prevScore = s;
    if (s < threshold && s > -threshold) continue;
    const buy = s > 0, strong = Math.abs(s) >= 3;
    markers.push({
      time: r.times[i], position: buy ? 'belowBar' : 'aboveBar',
      color: buy ? (strong ? C_UP : '#ffa64d') : (strong ? C_DN : '#58a6ff'),
      shape: buy ? 'arrowUp' : 'arrowDown', size: strong ? 3 : 1.5,
      text: short ? '' : (strong ? '강력' : '') + (buy ? '매수' : '매도'),
    });
    events.push({ i, time: r.times[i], score: s, buy, reasons: _signalReasons(r, i, buy) });
  }
  return { markers, events };
}

// ATR (와일더 평균, 트레이딩뷰와 같음)
function _calcATR(ohlcv, p = 14) {
  const n = ohlcv.length, out = new Array(n).fill(null);
  if (n <= p) return out;
  const tr = ohlcv.map((b, i) => i ? Math.max(b.high - b.low, Math.abs(b.high - ohlcv[i-1].close), Math.abs(b.low - ohlcv[i-1].close)) : b.high - b.low);
  out[p - 1] = tr.slice(0, p).reduce((a, x) => a + x, 0) / p;
  for (let i = p; i < n; i++) out[i] = (out[i-1] * (p - 1) + tr[i]) / p;
  return out;
}

// 슈퍼트렌드 (ATR 10 × 3) — scripts/backtest_trend_signals.py와 같은 계산. 선 아래 빨강 = 상승 추세
function _calcSupertrend(ohlcv, p = 10, mult = 3) {
  const atr = _calcATR(ohlcv, p), out = [];
  let fu = null, fl = null, dir = 0;
  for (let i = 0; i < ohlcv.length; i++) {
    if (atr[i] == null) continue;
    const b = ohlcv[i], hl2 = (b.high + b.low) / 2, bu = hl2 + mult * atr[i], bl = hl2 - mult * atr[i];
    const pc = i ? ohlcv[i-1].close : b.close;
    fu = (fu == null || bu < fu || pc > fu) ? bu : fu;
    fl = (fl == null || bl > fl || pc < fl) ? bl : fl;
    dir = dir === 0 ? (b.close > hl2 ? 1 : -1) : dir === -1 ? (b.close > fu ? 1 : -1) : (b.close < fl ? -1 : 1);
    out.push({ time: b.time, value: dir === 1 ? fl : fu, color: dir === 1 ? C_UP : C_DN });
  }
  return out;
}

// 가격선: 최근 20봉 안의 마지막 신호 — 진입 = 그 봉 종가, 손절 = 진입 ∓ ATR(14)×2, 목표 = 손익비 2:1
const _SIG_LINE_BARS = 20;
function _signalLevels(ohlcv, events) {
  const ev = events[events.length - 1];
  if (!ev || ohlcv.length - 1 - ev.i > _SIG_LINE_BARS) return null;
  const atr = _calcATR(ohlcv, 14)[ev.i];
  if (!atr) return null;
  const entry = ohlcv[ev.i].close, risk = atr * 2;
  const rd = v => entry >= 1000 ? Math.round(v) : Math.round(v * 100) / 100;   // 국내·고가주는 원 단위
  return { buy: ev.buy, entry, stop: rd(ev.buy ? entry - risk : entry + risk),
           target: rd(ev.buy ? entry + risk * 2 : entry - risk * 2), ago: ohlcv.length - 1 - ev.i };
}

function _signalLineDefs(lv, short) {
  const pct = v => { const x = (v / lv.entry - 1) * 100; return `${x > 0 ? '+' : ''}${x.toFixed(1)}%`; };
  return [
    { price: lv.entry,  color: '#ffa64d', lineWidth: 1, lineStyle: 0, axisLabelVisible: true,
      title: short ? '신호' : (lv.buy ? '매수 신호가' : '매도 신호가') },
    { price: lv.stop,   color: lv.buy ? C_DN : C_UP, lineWidth: 1, lineStyle: 2, axisLabelVisible: true,
      title: short ? '손절' : `손절 ${pct(lv.stop)} (ATR×2)` },
    { price: lv.target, color: lv.buy ? C_UP : C_DN, lineWidth: 1, lineStyle: 2, axisLabelVisible: true,
      title: short ? '목표' : `목표 ${pct(lv.target)} (2:1)` },
  ];
}

// 추세 배경: 60일선 위 = 옅은 빨강, 아래 = 옅은 파랑 (정보 표시용 — 신호 계산엔 안 씀)
function _trendBgData(ohlcv) {
  const ma = _calcMA(ohlcv.map(d => d.close), 60);
  return ohlcv.map((d, i) => ({ time: d.time, value: 1,
    color: ma[i] == null ? 'rgba(0,0,0,0)' : d.close > ma[i] ? 'rgba(240,68,82,0.07)' : 'rgba(49,130,246,0.08)' }));
}

// ── 신호 표시 설정 (⚙ 지표 → 신호, 모든 칸 공통) — localStorage CHS ─────────────
const _CHS_KEY = 'CHS';
const _SIG_OPT_DEFS = [
  { k: 'mark',  name: '매수·매도 화살표', sub: '종합 점수 ±2 이상 · 올리면 이유',  color: C_UP },
  { k: 'badge', name: '신호 배지',        sub: '차트 왼쪽 위 한 줄 요약',          color: '#58a6ff' },
  { k: 'line',  name: '가격선',           sub: `최근 ${_SIG_LINE_BARS}봉 신호 · 손절 ATR×2 · 목표 2:1`, color: '#ffa64d' },
  { k: 'bg',    name: '추세 배경',        sub: '60일선 위 빨강 · 아래 파랑',        color: 'rgba(240,68,82,0.5)' },
  { k: 'st',    name: '슈퍼트렌드 선',    sub: 'ATR(10)×3 추세선 · 넘으면 추세 전환', color: C_UP, color2: C_DN },
];
const _sigOpts = (() => {
  const def = { mark: true, badge: true, line: true, bg: false, st: false };
  try { return { ...def, ...(JSON.parse(localStorage.getItem(_CHS_KEY)) || {}) }; } catch { return def; }
})();
function _setSigOpt(k, on) {
  _sigOpts[k] = on;
  try { localStorage.setItem(_CHS_KEY, JSON.stringify(_sigOpts)); } catch { /* 저장 못 해도 동작 */ }
  _syncIndicatorUI();
  if (!_compareMode) { _applySignalMarkers(); _renderSignalCard(); }
  _mcApplyAll();
}

let _sigEvents = [], _sigLevels = null, _sigLineRefs = [], _sigLineSeries = null;
let _sigBgSeries = null, _stSeries = null;

function _clearSignalExtras() {
  if (_sigLineSeries) _sigLineRefs.forEach(l => { try { _sigLineSeries.removePriceLine(l); } catch { /* 시리즈 바뀜 */ } });
  _sigLineRefs = []; _sigLineSeries = null;
  if (_sigBgSeries) _sigBgSeries.setData([]);
  if (_stSeries) _stSeries.setData([]);
}

function _applySignalMarkers() {
  if (!_candleSeries || !_lastOhlcv.length) return;
  const { markers, events } = _buildSignalMarkers(_lastOhlcv, _currentTicker, _chartGridN === 4);
  _sigEvents = events;
  _setMainMarkers(_sigOpts.mark ? markers : []);
  // 가격선·추세 배경·슈퍼트렌드
  _clearSignalExtras();
  if (_compareMode) return;
  _sigLevels = _signalLevels(_lastOhlcv, events);
  if (_sigOpts.line && _sigLevels) {
    _sigLineSeries = _candleSeries;
    _sigLineRefs = _signalLineDefs(_sigLevels, _chartGridN === 4).map(d => _candleSeries.createPriceLine(d));
  }
  if (_sigOpts.bg && _sigBgSeries) _sigBgSeries.setData(_trendBgData(_lastOhlcv));
  if (_sigOpts.st && _stSeries) _stSeries.setData(_calcSupertrend(_lastOhlcv));
}

// 메인 시리즈 표시 = 매수·매도 화살표 + (켜져 있으면) 역매공파 네모. Lightweight Charts는 시간순 정렬 필요
function _setMainMarkers(signalMarkers) {
  const all = signalMarkers.concat(_activeInds.has('ymgp') ? _ymgpMarkers : []);
  all.sort((a, b) => (a.time < b.time ? -1 : a.time > b.time ? 1 : 0));
  _candleSeries.setMarkers(all);
}

// 화살표에 마우스를 올리면 신호 이유 풍선 (큰 차트·작은 차트 공용)
function _sigTipMove(tipEl, hostEl, events, ohlcv, isKr, param) {
  const ev = _sigOpts.mark && param.time != null && param.point ? events.find(e => e.time === param.time) : null;
  if (!ev) { tipEl.hidden = true; return; }
  const fmtP = v => isKr ? _fmtKrPrice(v) : fmt$(v);
  const strong = Math.abs(ev.score) >= 3;
  tipEl.innerHTML = `<div class="sigtip-t ${ev.buy ? 'up' : 'down'}">${strong ? '강력 ' : ''}${ev.buy ? '매수' : '매도'} 신호 · 점수 ${ev.score > 0 ? '+' : '−'}${Math.abs(ev.score)}</div>
    <div class="sigtip-d">${_barTimeLabel(ev.time)} · 종가 ${fmtP(ohlcv[ev.i].close)}</div>
    ${ev.reasons.map(r => `<div>· ${_escHtml(r)}</div>`).join('')}`;
  tipEl.hidden = false;
  const w = hostEl.clientWidth, tw = tipEl.offsetWidth || 200;
  tipEl.style.left = Math.max(4, Math.min(param.point.x + 14, w - tw - 70)) + 'px';
  tipEl.style.top  = Math.max(param.point.y - 24, 40) + 'px';
}

// ── 신호 배지 (차트 왼쪽 위, 11-28 — 예전 오른쪽 '종합 신호' 카드) ─────────────────
// 계산은 예전 카드와 같다: 지표별 '지금 상태' 합 → 주봉 MA13 · BB %B · (KR) 약세 캔들 필터. MA50 필터는 뺌(위 _calcSignals 참고)
let _sigbOpen = false;
function _renderSignalCard() {
  const card = document.getElementById('chart-sig-badge');
  if (!card) return;
  const host = document.getElementById('lw-chart');

  const activeCount = (_activeInds.has('macd') ? 1 : 0) +
                      (_activeInds.has('rsi')  ? 1 : 0) +
                      (_activeInds.has('sto')  ? 1 : 0);
  if (!_sigOpts.badge || activeCount === 0 || !_lastOhlcv.length || _chartIsDummy || _compareMode) {
    card.hidden = true; host.classList.remove('has-sigb');
    return;
  }

  const closes = _lastOhlcv.map(d => d.close);
  const n      = closes.length;
  const rows   = [];
  let   total  = 0;

  // MACD 최신 상태 (제로라인 필터)
  if (_activeInds.has('macd')) {
    const { macd, signal: msig } = _calcMACD(closes);
    let s = 0;
    for (let i = 1; i < n; i++) {
      if (macd[i] == null || msig[i] == null || macd[i-1] == null || msig[i-1] == null) continue;
      if (macd[i-1] <= msig[i-1] && macd[i] > msig[i]) s = 1;
      else if (macd[i-1] >= msig[i-1] && macd[i] < msig[i])
        s = macd[i] < 0 ? -1 : 0;
    }
    total += s;
    rows.push({ label: 'MACD', score: s, detail: macd[n-1] != null ? macd[n-1].toFixed(macd[n-1] > 100 || macd[n-1] < -100 ? 0 : 2) : '—' });
  }

  // RSI 최신 상태
  if (_activeInds.has('rsi')) {
    const rsi = _calcRSI(closes);
    let s = 0;
    for (let i = 1; i < rsi.length; i++) {
      if (rsi[i] == null || rsi[i-1] == null) continue;
      if (rsi[i-1] < 30 && rsi[i] >= 30) s = 1;
      else if (rsi[i-1] >= 30 && rsi[i] < 30) s = -1;
      else if (rsi[i-1] > 70 && rsi[i] <= 70) s = -1;
      else if (rsi[i-1] <= 70 && rsi[i] > 70) s = 1;
    }
    total += s;
    const last = rsi[rsi.length - 1];
    rows.push({ label: 'RSI', score: s, detail: last != null ? last.toFixed(1) : '—', show: true });
  }

  // STO 최신 상태
  if (_activeInds.has('sto')) {
    const { k, d } = _calcStochastic(_lastOhlcv);
    let s = 0;
    for (let i = 1; i < n; i++) {
      if (k[i] == null || d[i] == null || k[i-1] == null || d[i-1] == null) continue;
      if (k[i-1] <= d[i-1] && k[i] > d[i] && k[i-1] <= 30) s = 1;
      if (k[i-1] >= d[i-1] && k[i] < d[i] && k[i-1] >= 70) s = -1;
    }
    total += s;
    const last = k[k.length - 1];
    rows.push({ label: 'STO', score: s, detail: last != null ? last.toFixed(1) : '—', show: true });
  }

  // RSI 다이버전스 최신 상태 (RSI 활성 시, 최근 20봉 내 마지막 감지값)
  if (_activeInds.has('rsi')) {
    const divArr = _calcRSIDivergence(closes);
    let divScore = 0;
    for (let i = n - 1; i >= Math.max(0, n - 20); i--) {
      if (divArr[i] !== 0) { divScore = divArr[i]; break; }
    }
    total += divScore;
    rows.push({ label: 'DIV', score: divScore, detail: divScore > 0 ? '강세' : divScore < 0 ? '약세' : '—' });
  }

  // 캔들 패턴 (정보 표시용, 스코어 미반영)
  const patArr   = _calcCandlePatterns(_lastOhlcv);
  const patScore = patArr[n - 1] !== 0 ? patArr[n - 1]
                 : patArr[n - 2] !== 0 ? patArr[n - 2]
                 : patArr[n - 3] !== 0 ? patArr[n - 3] : 0;
  const patName  = patScore > 0
    ? (patArr[n-1] !== 0 ? '망치형' : '상승 장악형')
    : patScore < 0
    ? (patArr[n-1] !== 0 ? '유성형' : '하락 장악형')
    : '—';

  // 주봉 MA13 필터: 주봉 추세 반대 신호 무효화
  const wTrendNow = _getWeeklyTrendArray(_lastOhlcv, 13)[n - 1];
  const afterWeekly = (wTrendNow === 1 && total < 0) || (wTrendNow === -1 && total > 0) ? 0 : total;

  // BB %B 필터
  const { upper: _bbU2, lower: _bbL2 } = _calcBB(closes, 20, 2);
  const lastClose = closes[n - 1];
  const lastBw  = (_bbU2[n - 1] != null) ? _bbU2[n - 1] - _bbL2[n - 1] : null;
  const lastPb  = (lastBw != null && lastBw > 0) ? (lastClose - _bbL2[n - 1]) / lastBw : null;
  const isKrMode = _isKrStock(_currentTicker);
  const _sellThr = isKrMode ? 0.85 : 0.65;
  const bbBlocked = lastPb != null && ((afterWeekly >= 2 && lastPb >= 0.35) || (afterWeekly <= -2 && lastPb <= _sellThr));
  const filteredTotal = bbBlocked ? 0 : afterWeekly;

  // [전략B] KR 전용: 매도 신호 약세 캔들 확인 (슈팅스타/베어리시 인걸핑 없으면 차단)
  let candleBlocked = false;
  if (isKrMode && filteredTotal <= -2) {
    const hasBearish = patArr[n-1] < 0 || (n >= 2 && patArr[n-2] < 0) || (n >= 3 && patArr[n-3] < 0);
    if (!hasBearish) candleBlocked = true;
  }
  const finalTotal = candleBlocked ? 0 : filteredTotal;

  const cls = finalTotal > 0 ? 'up' : finalTotal < 0 ? 'down' : 'flat';
  const scoreLabel = finalTotal >= 3 ? '강력 매수'  : finalTotal === 2  ? '매수 신호'
                   : finalTotal <= -3 ? '강력 매도' : finalTotal === -2 ? '매도 신호'
                   : finalTotal === 1 ? '약한 매수'  : finalTotal === -1 ? '약한 매도' : '중립';
  const totalSlots = activeCount + (_activeInds.has('rsi') ? 1 : 0); // DIV는 RSI 활성 시 포함

  // 60일선 위·아래 (정보 표시 — 신호 계산엔 안 씀)
  const ma60 = _calcMA(closes, 60)[n - 1];
  const maTxt = ma60 == null ? '' : lastClose > ma60 ? '<b class="up">위</b>' : '<b class="down">아래</b>';
  const sym = r => r.score > 0 ? '<b class="up">▲</b>' : r.score < 0 ? '<b class="down">▼</b>' : '<b>—</b>';
  const dots = rows.map(r => `<span>${r.label} ${r.show ? `<b class="${r.score > 0 ? 'up' : r.score < 0 ? 'down' : ''}">${r.detail}${r.score > 0 ? '↗' : r.score < 0 ? '↘' : ''}</b>` : sym(r)}</span>`).join('');

  const wLabel = wTrendNow === 1 ? '<b class="up">상승</b> (매도 신호 억제)' : wTrendNow === -1 ? '<b class="down">하락</b> (매수 신호 억제)' : '중립';
  const pbLabel = lastPb == null ? '—' : `${Math.round(lastPb * 100)}%` + (bbBlocked ? ' <b class="warn">⚡ 신호 차단</b>'
    : lastPb < 0.35 ? ' (하단 근처)' : lastPb > 0.65 ? ' (상단 근처)' : ' (중간)');
  const fmtP = v => isKrMode ? _fmtKrPrice(v) : fmt$(v);
  const lv = _sigLevels;
  const lineTxt = lv
    ? `${lv.ago ? `${lv.ago}봉 전` : '오늘'} ${lv.buy ? '매수' : '매도'} 신호 · 진입 ${fmtP(lv.entry)} · 손절 ${fmtP(lv.stop)} (ATR×2) · 목표 ${fmtP(lv.target)} (2:1)`
    : `최근 ${_SIG_LINE_BARS}봉 안에 신호가 없어 가격선 없음`;
  const multi = _chartGridN > 1;

  card.innerHTML = `<div class="sigb-top">
      <span class="sigb-verdict ${cls}">${scoreLabel}</span>
      <span class="sigb-score">점수 ${finalTotal > 0 ? '+' : ''}${finalTotal} / ${totalSlots}</span>
      ${multi ? '' : `<span class="sigb-dots">${dots}${maTxt ? `<span>60일선 ${maTxt}</span>` : ''}</span>`}
      <button type="button" class="sigb-more" aria-expanded="${_sigbOpen}">${_sigbOpen ? '접기 ▴' : '자세히 ▾'}</button>
    </div>
    <div class="sigb-detail" ${_sigbOpen ? '' : 'hidden'}>
      ${multi ? `<div class="sigb-dots">${dots}</div>` : ''}
      ${rows.map(r => `<div><b>${r.label}</b> ${r.detail} · ${r.score > 0 ? '<span class="up">매수 쪽</span>' : r.score < 0 ? '<span class="down">매도 쪽</span>' : '중립'}</div>`).join('')}
      <div><b>캔들</b> ${candleBlocked ? '<b class="warn">⚡ 약세 캔들 없어 매도 차단</b>' : patName} <small>(참고)</small></div>
      ${maTxt ? `<div class="sigb-ma-m"><b>60일선</b> ${maTxt}</div>` : ''}
      <div><b>주봉 MA13</b> ${wLabel}</div>
      <div><b>BB %B</b> ${pbLabel}</div>
      <div><b>가격선</b> ${lineTxt}</div>
    </div>`;
  card.hidden = false;
  host.classList.toggle('has-sigb', card.parentElement === host);   // 휴대폰에선 카드로 옮겨져 차트 위 자리 계산 불필요
  host.style.setProperty('--sigb-h', card.offsetHeight + 'px');
  card.querySelector('.sigb-more').onclick = e => {
    e.stopPropagation();
    _sigbOpen = !_sigbOpen;
    _renderSignalCard();
  };
}

// ── 🪟 차트 1·2·4칸 (11-28) ──────────────────────────────────────────────────
// 큰 차트(#chart-slot-main — 지표·보조창·그리기·옆칸·수급)는 '누른 칸' 자리에 들어가고 나머지 칸은 작은 차트.
// 작은 칸을 누르면 큰 차트가 그 자리로 옮겨 가서 그 종목을 연다. 봉 단위·기간·지표·신호 설정은 모든 칸 공통.
// 배치·칸별 종목은 localStorage CHL = { n, active, codes }
const _CHL_KEY = 'CHL';
let _chartGridN = 1, _chartGridActive = 0, _chartGridCodes = [];
const _mcPanes = {};   // 칸 번호 → { el, hd, box, tip, chart, candle, mas, bg, st, lineRefs, ticker, url, ohlcv, events, stock, seq }
let _mcTimer = null;

function _mcSave() {
  try { localStorage.setItem(_CHL_KEY, JSON.stringify({ n: _chartGridN, active: _chartGridActive, codes: _chartGridCodes })); } catch { /* 저장 못 해도 동작 */ }
}

function _mcFillCodes() {
  const main = _currentTicker || _chartGridCodes[_chartGridActive] || '';
  const pool = _isKrStock(main) ? ['005930.KS', '000660.KS', '035420.KS', '005380.KS', '373220.KS']
                                : ['AAPL', 'MSFT', 'NVDA', 'AMZN', 'GOOGL'];
  for (let i = 0; i < 4; i++) {
    if (_chartGridCodes[i]) continue;
    _chartGridCodes[i] = pool.find(t => !_chartGridCodes.includes(t) && t !== main) || pool[i];
  }
}

function _mcSetN(n) {
  if (![1, 2, 4].includes(n)) return;
  if (_chartGridActive >= n) {   // 큰 차트가 사라질 칸에 있으면 1번 칸으로
    _chartGridCodes[0] = _currentTicker || _chartGridCodes[_chartGridActive];
    _chartGridActive = 0;
  }
  _chartGridN = n;
  _mcFillCodes();
  _mcLayout();
  _mcSave();
}

function _mcLayout() {
  const grid = document.getElementById('chart-grid'), main = document.getElementById('chart-slot-main');
  if (!grid || !main) return;
  const multi = _chartGridN > 1;
  grid.className = `chart-grid n${_chartGridN}${multi ? ' multi' : ''}`;
  document.querySelectorAll('#chart-split [data-n]').forEach(b => {
    const on = +b.dataset.n === _chartGridN;
    b.classList.toggle('on', on); b.setAttribute('aria-pressed', String(on));
  });
  Object.keys(_mcPanes).forEach(k => { if (+k >= _chartGridN || +k === _chartGridActive) _mcDestroy(+k); });
  for (let i = 0; i < _chartGridN; i++) {
    const el = i === _chartGridActive ? main : (_mcPanes[i] ? _mcPanes[i].el : _mcCreate(i));
    grid.appendChild(el);   // 이미 있는 요소는 순서대로 옮겨짐
  }
  main.classList.toggle('mc-active', multi);
  _sigbOpen = false;   // 칸 수가 바뀌면 배지 '자세히' 접기 (작은 칸에서 차트를 덮지 않게)
  if (_lastOhlcv.length && !_compareMode) { _applySignalMarkers(); _renderSignalCard(); }
  clearInterval(_mcTimer); _mcTimer = null;
  if (multi) _mcTimer = setInterval(() => {   // 작은 칸은 1분마다 새로 (차트 탭이 보일 때만)
    if (document.hidden || !grid.offsetParent) return;
    Object.keys(_mcPanes).forEach(k => _mcLoad(+k, true));
  }, 60000);
  requestAnimationFrame(() => {
    _resizeChartPanels();
    // 폭이 바뀌면 봉 간격은 그대로라 최근 구간이 오른쪽 밖으로 밀림 → 다시 전체 맞춤 (11-28)
    if (_lwChart && _lastOhlcv.length && !_compareMode) _fitChart();
  });
}

function _mcDestroy(i) {
  const p = _mcPanes[i];
  if (!p) return;
  try { p.chart.remove(); } catch { /* 이미 지움 */ }
  p.el.remove();
  delete _mcPanes[i];
}

function _mcCreate(i) {
  const el = document.createElement('div');
  el.className = 'chart-slot mc-slot';
  el.dataset.slot = i;
  el.title = '누르면 이 종목을 큰 차트로 (지표·그리기·옆칸·수급)';
  el.innerHTML = `<div class="mc-hd">
      <div class="mc-search"><input class="mc-input" type="text" autocomplete="off" placeholder="종목 검색 (이름·티커)" aria-label="${i + 1}번 칸 종목">
        <div class="global-search-dropdown mc-dd"></div></div>
      <span class="mc-chip" hidden></span>
      <span class="mc-px"></span>
    </div>
    <div class="mc-box"></div>`;
  const box = el.querySelector('.mc-box');
  const chart = LightweightCharts.createChart(box, {
    ..._LW_LOC,
    width: box.clientWidth || 400, height: 240,
    layout: { background: { type: 'solid', color: _CH.bg }, textColor: _CH.fg, fontSize: 11 },
    grid: { vertLines: { color: _CH.grid }, horzLines: { color: _CH.grid } },
    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
    rightPriceScale: { borderColor: _CH.border, scaleMargins: { top: 0.08, bottom: 0.06 } },
    timeScale: { borderColor: _CH.border, timeVisible: true, rightOffset: 5, tickMarkFormatter: _lwTickFmt },
    handleScale: { axisPressedMouseMove: false },
  });
  const bg = chart.addHistogramSeries({ priceScaleId: 'sigbg', priceLineVisible: false, lastValueVisible: false,
    autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 1 } }) });
  chart.priceScale('sigbg').applyOptions({ scaleMargins: { top: 0, bottom: 0 }, visible: false });
  const candle = chart.addCandlestickSeries({ upColor: _CH.up, downColor: _CH.dn, borderUpColor: _CH.up, borderDownColor: _CH.dn, wickUpColor: _CH.up, wickDownColor: _CH.dn });
  const st = chart.addLineSeries({ lineWidth: 2, lineType: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, autoscaleInfoProvider: () => null });
  const tip = document.createElement('div');
  tip.className = 'sigtip'; tip.hidden = true;
  box.appendChild(tip);
  const p = _mcPanes[i] = { el, hd: el.querySelector('.mc-hd'), box, tip, chart, candle, bg, st, mas: [], lineRefs: [],
                            ticker: null, url: '', ohlcv: [], events: [], stock: null, seq: 0 };
  chart.subscribeCrosshairMove(param => _sigTipMove(tip, box, p.events, p.ohlcv, _isKrStock(p.ticker || ''), param));

  // 칸 누르기 → 큰 차트로 (검색칸 누를 땐 제외)
  el.addEventListener('click', e => { if (!e.target.closest('.mc-search')) _mcActivate(i); });
  _mcBindSearch(i);
  _mcLoad(i);
  return el;
}

function _mcBindSearch(i) {
  const p = _mcPanes[i], input = p.el.querySelector('.mc-input'), dd = p.el.querySelector('.mc-dd');
  const pick = t => { if (!t) return; dd.style.display = 'none'; input.blur(); _chartGridCodes[i] = t; _mcSave(); _mcLoad(i); };
  let timer = null;
  input.addEventListener('focus', () => input.select());
  input.addEventListener('input', () => {
    clearTimeout(timer);
    const q = input.value.trim();
    if (!q) { dd.style.display = 'none'; return; }
    timer = setTimeout(() => {
      const res = [...searchStocks(window._krStocks || [], q, 5).map(s => ({ ...s, _kr: true })),
                   ...searchStocks(window._scStocks || [], q, 5)].slice(0, 8);
      dd.innerHTML = res.length ? res.map(s => `<div class="gs-item" data-t="${_escHtml(s.ticker)}">
          <span class="gs-ticker">${_escHtml(s._kr ? s.code : s.ticker)}</span><span class="gs-name">${_escHtml(s._kr ? s.name : usKoName(s))}</span></div>`).join('')
        : '<div class="gs-empty">결과 없음</div>';
      dd.style.display = 'block';
    }, 150);
  });
  dd.addEventListener('mousedown', e => { const it = e.target.closest('[data-t]'); if (it) { e.preventDefault(); pick(it.dataset.t); } });
  input.addEventListener('keydown', e => {
    if (e.key === 'Enter') pick(resolveTickerInput(input.value) || input.value.trim().toUpperCase());
    if (e.key === 'Escape') { dd.style.display = 'none'; input.blur(); }
  });
  input.addEventListener('blur', () => setTimeout(() => { dd.style.display = 'none'; _mcHeader(i); }, 150));
}

function _mcActivate(i) {
  if (i === _chartGridActive || !_mcPanes[i]) return;
  const t = _chartGridCodes[i];
  _chartGridCodes[_chartGridActive] = _currentTicker || _chartGridCodes[_chartGridActive];
  _chartGridActive = i;
  _mcLayout();
  _mcSave();
  if (t && t !== _currentTicker) loadChart(t);
}

// loadChart에서 부름: 큰 차트 칸의 종목 기억 + 봉 단위·기간이 바뀌었으면 작은 칸도 다시
function _mcOnMainLoad(ticker) {
  _chartGridCodes[_chartGridActive] = ticker;
  _mcSave();
  Object.keys(_mcPanes).forEach(k => { const p = _mcPanes[k]; if (p.ticker && p.url !== _buildChartUrl(p.ticker)) _mcLoad(+k); });
}

async function _mcLoad(i, quiet = false) {
  const p = _mcPanes[i];
  if (!p) return;
  const t = _chartGridCodes[i];
  const seq = ++p.seq, url = _buildChartUrl(t);
  if (p.ticker !== t) { p.ohlcv = []; p.events = []; p.stock = null; }
  p.ticker = t; p.url = url;
  if (!quiet) _mcHeader(i, '불러오는 중…');
  try {
    const [ohlcv, stock] = await Promise.all([
      api(url),
      _isIndex(t) ? Promise.resolve(null) : api(`/api/stock/${encTk(t)}`).catch(() => null),
    ]);
    if (seq !== p.seq || !_mcPanes[i]) return;
    if (!ohlcv || !ohlcv.length) throw new Error('no data');
    p.ohlcv = ohlcv; p.stock = stock;
    _mcDraw(i, !quiet);
  } catch {
    if (seq !== p.seq || !_mcPanes[i]) return;
    p.candle.setData([]); p.ohlcv = []; p.events = [];
    _mcHeader(i, `"${t}" 시세를 못 불러왔어요`);
  }
}

function _mcHeader(i, msg) {
  const p = _mcPanes[i];
  if (!p) return;
  const t = p.ticker || _chartGridCodes[i] || '', s = p.stock, input = p.el.querySelector('.mc-input');
  const kr = _isKrStock(t);
  if (document.activeElement !== input)
    input.value = s ? (kr ? `${t.replace(/\.(KS|KQ)$/, '')} ${s.name || ''}` : `${t} ${s.name_ko || ''}`).trim()
                    : (_isIndex(t) ? (_INDEX_NAMES[t] || t) : t);
  const px = p.el.querySelector('.mc-px');
  if (msg) { px.innerHTML = `<span class="mc-msg">${_escHtml(msg)}</span>`; return; }
  const last = p.ohlcv[p.ohlcv.length - 1], prev = p.ohlcv[p.ohlcv.length - 2];
  const price = s && s.price != null ? s.price : last && last.close;
  const pct = s && s.change_pct != null ? s.change_pct : (last && prev ? (last.close / prev.close - 1) * 100 : null);
  const cls = pct > 0 ? 'up' : pct < 0 ? 'down' : '';
  px.innerHTML = price == null ? '' : `<b class="${cls}">${_fmtQuote(price, t)}</b>${pct == null ? '' : ` <span class="${cls}">${pct > 0 ? '+' : ''}${pct.toFixed(2)}%</span>`}`;
}

// 작은 칸 그리기: 캔들 + 켜 둔 이평선 + 신호(화살표·가격선·추세 배경·슈퍼트렌드) — 큰 차트와 같은 계산
function _mcDraw(i, fit = true) {
  const p = _mcPanes[i];
  if (!p || !p.ohlcv.length) return;
  const o = p.ohlcv, closes = o.map(d => d.close), short = _chartGridN === 4;
  const big = closes[closes.length - 1] >= 1000;   // 국내·고가주는 가격 축 정수
  p.candle.applyOptions({ priceFormat: big ? { type: 'price', precision: 0, minMove: 1 } : { type: 'price', precision: 2, minMove: 0.01 } });
  p.candle.setData(o.map(d => ({ time: d.time, open: d.open, high: d.high, low: d.low, close: d.close })));
  p.mas.forEach(s => p.chart.removeSeries(s));
  p.mas = _IND_MA.filter(d => _activeInds.has(d.id)).map(d => {
    const s = p.chart.addLineSeries({ color: d.color, lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, autoscaleInfoProvider: () => null });
    const ma = _calcMA(closes, d.period);
    s.setData(o.map((b, k) => ma[k] == null ? null : { time: b.time, value: ma[k] }).filter(Boolean));
    return s;
  });
  const { markers, events } = _buildSignalMarkers(o, p.ticker, short);
  p.events = events;
  p.candle.setMarkers(_sigOpts.mark ? markers : []);
  p.lineRefs.forEach(l => { try { p.candle.removePriceLine(l); } catch { /* 없음 */ } });
  const lv = _signalLevels(o, events);
  p.lineRefs = _sigOpts.line && lv ? _signalLineDefs(lv, short).map(d => p.candle.createPriceLine(d)) : [];
  p.bg.setData(_sigOpts.bg ? _trendBgData(o) : []);
  p.st.setData(_sigOpts.st ? _calcSupertrend(o) : []);
  // 칸 제목 옆 신호 칩: 가격선과 같은 기준(최근 20봉 안 마지막 신호)
  const chip = p.el.querySelector('.mc-chip');
  const ev = lv ? events[events.length - 1] : null;
  chip.hidden = !_sigOpts.badge || !ev;
  if (ev) {
    chip.className = `mc-chip ${ev.buy ? 'up' : 'down'}`;
    chip.textContent = `${Math.abs(ev.score) >= 3 ? '강력 ' : ''}${ev.buy ? '매수' : '매도'} ${ev.score > 0 ? '+' : '−'}${Math.abs(ev.score)}${lv.ago ? ` · ${lv.ago}봉 전` : ' · 오늘'}`;
  }
  _mcHeader(i);
  if (fit) p.chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, o.length - 130), to: o.length - 1 + 5 });
}

// 신호·이평선 설정이 바뀌면 작은 칸도 다시 그림
function _mcApplyAll() { Object.keys(_mcPanes).forEach(k => _mcDraw(+k, false)); }

function _mcInit() {
  try {
    const v = JSON.parse(localStorage.getItem(_CHL_KEY));
    if (v && [1, 2, 4].includes(v.n)) {
      _chartGridN = v.n;
      _chartGridCodes = Array.isArray(v.codes) ? v.codes.slice(0, 4) : [];
      _chartGridActive = Number.isInteger(v.active) && v.active < v.n ? v.active : 0;
    }
  } catch { /* 처음 */ }
  document.querySelectorAll('#chart-split [data-n]').forEach(b => b.addEventListener('click', () => _mcSetN(+b.dataset.n)));
  if (_chartGridN > 1) {
    _mcFillCodes(); _mcLayout();
    // 여러 칸 배치를 기억해 다시 열면 큰 칸도 그 종목으로 (다른 탭에서 종목을 눌러 들어온 경우엔 그 종목이 먼저)
    const t = _chartGridCodes[_chartGridActive];
    setTimeout(() => { if (!_currentTicker && t) loadChart(t); }, 0);
  }
}

// ── 오른쪽 칸 탭: 요약 · 뉴스 · 리포트 · 재무 (11-28) — 마지막 탭은 localStorage CSB ─────────
const _CSB_KEY = 'CSB';
function _csbShow(k) {
  document.querySelectorAll('.csb-tabs [data-csb]').forEach(b => b.setAttribute('aria-selected', String(b.dataset.csb === k)));
  document.querySelectorAll('.csb-pane').forEach(p => { p.hidden = p.dataset.csb !== k; });
  try { localStorage.setItem(_CSB_KEY, k); } catch { /* 저장 못 해도 동작 */ }
}

function _bindSidebarTabs() {
  const tabs = document.querySelectorAll('.csb-tabs [data-csb]');
  if (!tabs.length) return;
  tabs.forEach(b => b.addEventListener('click', () => _csbShow(b.dataset.csb)));
  let k = 'sum';
  try { k = localStorage.getItem(_CSB_KEY) || 'sum'; } catch { /* 처음 */ }
  if (![...tabs].some(b => b.dataset.csb === k)) k = 'sum';
  _csbShow(k);

  // 뉴스: 탭 숫자 + 요약 탭 '최신 뉴스 2건'
  const news = document.getElementById('stock-news-section'), mini = document.getElementById('csb-news-mini');
  const cntNews = document.getElementById('csb-cnt-news'), cntRep = document.getElementById('csb-cnt-rep');
  new MutationObserver(() => {
    const items = news.querySelectorAll('.stock-news-item');
    cntNews.textContent = items.length ? items.length : '';
    mini.innerHTML = items.length
      ? `<div class="info-section-title" style="margin-top:10px">최신 뉴스 <button type="button" class="csb-more" data-go="news">전체 보기 →</button></div>${[...items].slice(0, 2).map(x => x.outerHTML).join('')}`
      : '';
  }).observe(news, { childList: true });
  mini.addEventListener('click', e => { if (e.target.closest('[data-go="news"]')) _csbShow('news'); });
  // 리포트: 제목의 'N건'
  const rep = document.getElementById('broker-research-section');
  new MutationObserver(() => {
    const m = /(\d+)건/.exec((rep.querySelector('.stock-news-cnt') || {}).textContent || '');
    cntRep.textContent = m && +m[1] ? m[1] : '';
  }).observe(rep, { childList: true });

  // 넓은 화면: 옆칸 높이 = 차트 칸 높이 (안에서 스크롤). 모의투자 주문창이 열리면 원래대로
  const main = document.querySelector('.chart-main'), side = document.querySelector('.chart-sidebar'), layout = document.querySelector('.chart-layout');
  const sync = () => {
    const two = getComputedStyle(layout).gridTemplateColumns.split(' ').length > 1;
    side.style.height = two && !layout.classList.contains('pp-on') && main.offsetHeight > 200 ? main.offsetHeight + 'px' : '';
  };
  new ResizeObserver(sync).observe(main);
  window.addEventListener('resize', sync);
}

// 휴대폰(폭 600 이하): 보조 창을 낮추고 가격 차트는 화면 높이의 45% 이상 (12-03 — 점수 상자·버튼에 가려 캔들이 안 보였음)
function _isPhone() { return window.innerWidth <= 600; }

function _setSimpleView(on, save = true) {
  _simpleView = on;
  if (save) _saveSimpleView();
  const next = on ? new Set(_SIMPLE_INDS) : _loadActiveInds();
  _activeInds.clear(); next.forEach(id => _activeInds.add(id));
  _syncSimpleBtn();
  _syncIndicatorUI(); if (!_compareMode) _applyIndicators(); _mcApplyAll();
}
function _syncSimpleBtn() {
  const b = document.getElementById('chart-simple-btn');
  if (!b) return;
  b.textContent = _simpleView ? '간단' : '전체';
  b.setAttribute('aria-pressed', _simpleView);
  b.title = _simpleView ? '지금: 간단 보기(캔들·20·60일선·신호) — 누르면 전체 지표' : '지금: 전체 지표 — 누르면 간단 보기';
}
function _initSimpleBtn() {
  if (!_SIMPLE_ON) return;
  const after = document.getElementById('chart-tools-toggle');   // 늘 보이는 윗줄(⚙ 설정 펴기 버튼 앞) — 설정 줄은 휴대폰에서 접혀 있음
  if (!after || document.getElementById('chart-simple-btn')) return;
  const b = document.createElement('button');
  b.type = 'button'; b.id = 'chart-simple-btn'; b.className = 'chart-simple-btn';
  b.addEventListener('click', () => _setSimpleView(!_simpleView));
  after.insertAdjacentElement('beforebegin', b);
  _syncSimpleBtn();
}
// QA64 R1: 간단 보기 중 가로로 돌려 폭이 600을 넘으면 버튼이 숨으므로 전체 지표로 보여 주고(기억한 CHM은 그대로),
// 다시 세로(600 이하)가 되면 기억한 대로 간단 보기로 돌아간다.
let _simpleWide = window.innerWidth > 600;
window.addEventListener('resize', () => {
  if (!_SIMPLE_ON) return;
  const wide = window.innerWidth > 600;
  if (wide === _simpleWide) return;
  _simpleWide = wide;
  let want = false;
  if (!wide) { try { const v = JSON.parse(localStorage.getItem(_CHM_KEY) || 'null'); want = v ? !!v.simple : true; } catch { want = true; } }
  if (want !== _simpleView) _setSimpleView(want, false);
});
document.addEventListener('DOMContentLoaded', _initSimpleBtn);
if (document.readyState !== 'loading') setTimeout(_initSimpleBtn, 0);
function _panelH() { return _isPhone() ? 80 : 95; }
// 화면 아래를 덮는 막대(휴대폰 탭 막대·모의투자 매수/매도 막대) 높이
function _bottomCover() {
  let top = window.innerHeight;
  for (const id of ['main-nav', 'pp-mbar']) {
    const el = document.getElementById(id);
    if (!el || el.hidden || !el.offsetParent && getComputedStyle(el).position !== 'fixed') continue;
    const r = el.getBoundingClientRect();
    if (r.height && r.top > window.innerHeight / 2) top = Math.min(top, r.top);
  }
  return window.innerHeight - top;
}

// 📱 휴대폰 차트 (12-03): 아래 버튼 줄을 '⚙ 설정'으로 접고, 점수 상자·거래량 글자는 수급 아래 '📈 신호 · 거래량' 카드로.
// PC(601px~)에서는 원래대로 차트 위에 둔다. 화면 폭이 바뀌면 다시 맞춘다.
function _placeSigCard() {
  const host = document.getElementById('lw-chart');
  const card = document.getElementById('chart-sig-card');
  const body = document.getElementById('chart-sig-card-body');
  const badge = document.getElementById('chart-sig-badge');
  if (!host || !card || !body || !badge || !_volLegendEl) return;
  const dest = _isPhone() ? body : host;
  if (badge.parentElement !== dest) { dest.appendChild(badge); dest.appendChild(_volLegendEl); }
  host.classList.toggle('has-sigb', dest === host && !badge.hidden);
  card.hidden = dest === host || (badge.hidden && _volLegendEl.hidden);
}
function _bindPhoneChartLayout() {
  const bar = document.querySelector('.chart-toolbar');
  const btn = document.getElementById('chart-tools-toggle');
  btn?.addEventListener('click', () => {
    const open = bar.classList.toggle('tools-open');
    btn.setAttribute('aria-expanded', String(open));
    btn.textContent = open ? '⚙ 설정 ▴' : '⚙ 설정 ▾';
    _resizeChartPanels();
  });
  // 점수 상자·거래량 글자가 보이거나 숨을 때 카드도 같이
  const mo = new MutationObserver(() => _placeSigCard());
  [document.getElementById('chart-sig-badge'), _volLegendEl].forEach(el => el && mo.observe(el, { attributes: true, attributeFilter: ['hidden'] }));
  let lastPhone = _isPhone();
  window.addEventListener('resize', () => { if (_isPhone() !== lastPhone) { lastPhone = _isPhone(); _placeSigCard(); } });
  _placeSigCard();
}

// 서브 패널 수에 따라 메인 차트 높이 동적 조절 (뷰포트 기반)
// 12-19: 요소의 「페이지 기준」 위쪽 위치. getBoundingClientRect().top(화면 기준)은 스크롤하면 줄거나 음수가 돼서,
// 스크롤한 채로 다시 계산하면 차트 높이가 스크롤한 만큼 커졌다(휴대폰 8,336px → 16,664px, 사용자 「한눈에 안 들어와」).
function _pageTop(el) {
  const r = el.getBoundingClientRect();
  return (r.top || r.height) ? r.top + window.scrollY : 280;
}
function _resizeChartPanels() {
  const PANEL_H   = _panelH();
  const PANEL_GAP = 2;
  const el      = document.getElementById('lw-chart');
  if (_chartGridN > 1) { _resizeChartGrid(); return; }
  const count   = (_activeInds.has('rsi') ? 1 : 0) + (_activeInds.has('macd') ? 1 : 0) + (_activeInds.has('sto') ? 1 : 0);
  const topY    = _pageTop(el);
  const TOTAL_H = Math.max(window.innerHeight - topY - 24 - _bottomCover(), 300);
  const kf      = document.getElementById('kr-flow');                     // 📊 수급 창이 보이면 그만큼 메인 차트를 줄여 한 화면에 (11-28)
  const kfH     = kf && !kf.hidden ? kf.offsetHeight + PANEL_GAP : 0;
  const mainH   = Math.max(TOTAL_H - count * (PANEL_H + PANEL_GAP) - kfH, _isPhone() ? Math.round(window.innerHeight * 0.45) : Math.max(340, Math.round(window.innerHeight * 0.42)));   // 12-10 PC 최소 200→340(캔들 잘 보이게)
  const w       = el.clientWidth || 900;
  const capH    = Math.round(window.innerHeight * (_isPhone() ? 0.7 : 0.92));   // 어떤 경우에도 화면보다 크지 않게
  if (_lwChart) _lwChart.resize(w, Math.min(mainH, capH));
}

// 2·4칸: 화면 높이를 줄 수로 나눠 칸마다 같은 높이 (RSI·MACD·STO 보조 창은 1칸일 때만 — CSS로 숨김)
function _resizeChartGrid() {
  const grid = document.getElementById('chart-grid');
  const rows = _chartGridN === 4 ? 2 : 1;
  const topY = _pageTop(grid);
  const kf   = document.getElementById('kr-flow');
  const kfH  = kf && !kf.hidden ? kf.offsetHeight + 2 : 0;
  const total = Math.max(window.innerHeight - topY - 24 - kfH, rows * 260);
  const slotH = Math.floor((total - (rows - 1)) / rows);
  const main = document.getElementById('chart-slot-main'), el = document.getElementById('lw-chart');
  const fixed = [...main.children].filter(c => c !== el && c.offsetParent).reduce((a, c) => a + c.offsetHeight, 0);
  if (_lwChart) _lwChart.resize(el.clientWidth || 400, Math.max(slotH - fixed, 150));
  Object.values(_mcPanes).forEach(p => p.chart.resize(p.box.clientWidth || 400, Math.max(slotH - p.hd.offsetHeight, 150)));
}

function _createRSIChart() {
  const container = document.getElementById('rsi-chart');
  _rsiChart = LightweightCharts.createChart(container, {
    ..._LW_LOC,
    width:  container.clientWidth || 900,
    height: _panelH(),
    layout: { background: { type: 'solid', color: _CH.bg }, textColor: _CH.fg, fontSize: 11 },
    grid:   { vertLines: { color: _CH.grid }, horzLines: { color: _CH.grid } },
    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
    rightPriceScale: { borderColor: _CH.border, scaleMargins: { top: 0.05, bottom: 0.05 } },
    timeScale: { borderColor: _CH.border, timeVisible: false, fixLeftEdge: true, tickMarkFormatter: _lwTickFmt }, // fixRightEdge 빼서 메인차트 rightOffset 여백과 정렬 맞춤
    handleScroll: false,
    handleScale: false,
  });
  // y축 0~100 고정을 위해 모든 RSI 시리즈에 autoscaleInfoProvider 적용
  const _fixedRsiScale = () => ({ priceRange: { minValue: 0, maxValue: 100 } });
  _rsiSeries = _rsiChart.addLineSeries({ color: '#e3b341', lineWidth: 1.5, priceLineVisible: false, lastValueVisible: true, autoscaleInfoProvider: _fixedRsiScale });
  _rsiOb     = _rsiChart.addLineSeries({ color: cDn(0.5),  lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, autoscaleInfoProvider: _fixedRsiScale });
  _rsiOs     = _rsiChart.addLineSeries({ color: cUp(0.5),  lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, autoscaleInfoProvider: _fixedRsiScale });
}

function _createMACDChart() {
  const container = document.getElementById('macd-chart');
  _macdChart = LightweightCharts.createChart(container, {
    ..._LW_LOC,
    width:  container.clientWidth || 900,
    height: _panelH(),
    layout: { background: { type: 'solid', color: _CH.bg }, textColor: _CH.fg, fontSize: 11 },
    grid:   { vertLines: { color: _CH.grid }, horzLines: { color: _CH.grid } },
    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
    rightPriceScale: { borderColor: _CH.border, scaleMargins: { top: 0.15, bottom: 0.15 } },
    timeScale: { borderColor: _CH.border, timeVisible: false, fixLeftEdge: true, tickMarkFormatter: _lwTickFmt }, // fixRightEdge 빼서 메인차트 rightOffset 여백과 정렬 맞춤
    handleScroll: false,
    handleScale: false,
  });
  _macdHist   = _macdChart.addHistogramSeries({
    color: cUp(0.7), priceLineVisible: false, lastValueVisible: false,
  });
  _macdLine   = _macdChart.addLineSeries({
    color: '#58a6ff', lineWidth: 1.5, priceLineVisible: false, lastValueVisible: true,
    crosshairMarkerVisible: false,
  });
  _macdSignal = _macdChart.addLineSeries({
    color: '#ffa64d', lineWidth: 1.5, priceLineVisible: false, lastValueVisible: true,
    crosshairMarkerVisible: false,
  });
}

function _createSTOChart() {
  const container = document.getElementById('sto-chart');
  _stoChart = LightweightCharts.createChart(container, {
    ..._LW_LOC,
    width:  container.clientWidth || 900,
    height: _panelH(),
    layout: { background: { type: 'solid', color: _CH.bg }, textColor: _CH.fg, fontSize: 11 },
    grid:   { vertLines: { color: _CH.grid }, horzLines: { color: _CH.grid } },
    crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
    rightPriceScale: { borderColor: _CH.border, scaleMargins: { top: 0.05, bottom: 0.05 } },
    timeScale: { borderColor: _CH.border, timeVisible: false, fixLeftEdge: true, tickMarkFormatter: _lwTickFmt }, // fixRightEdge 빼서 메인차트 rightOffset 여백과 정렬 맞춤
    handleScroll: false,
    handleScale: false,
  });
  const fixedScale = () => ({ priceRange: { minValue: 0, maxValue: 100 } });
  _stoK  = _stoChart.addLineSeries({ color: '#4b5563', lineWidth: 1.5, priceLineVisible: false, lastValueVisible: true,  autoscaleInfoProvider: fixedScale });
  _stoD  = _stoChart.addLineSeries({ color: '#ffa64d', lineWidth: 1.5, priceLineVisible: false, lastValueVisible: true,  autoscaleInfoProvider: fixedScale });
  _stoOb = _stoChart.addLineSeries({ color: cDn(0.5),  lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, autoscaleInfoProvider: fixedScale });
  _stoOs = _stoChart.addLineSeries({ color: cUp(0.5),  lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false, autoscaleInfoProvider: fixedScale });
  // 메인 차트와 시간축·크로스헤어 동기화
  _lwChart.timeScale().subscribeVisibleLogicalRangeChange(range => {
    if (range && _stoChart) _stoChart.timeScale().setVisibleLogicalRange(range);
  });
  _lwChart.subscribeCrosshairMove(param => {
    if (!param.point) { if (_stoChart) _stoChart.clearCrosshairPosition(); return; }
    if (_stoChart && _stoK) _stoChart.setCrosshairPosition(param.point.x, 50, _stoK);
  });
}

// ── ⚙ 설정 창 · ? 가이드 ────────────────────────────────────────────────────
// 둘 다 _IND_DEFS 하나로 만들고, 켜기/끄기는 _setIndicator() 한 곳에서 처리해 서로 연동된다.
const _indDot = d => {
  if (d.dash)   return `<span class="ind-dot ind-dot-dash" style="border-color:${d.color}"></span>`;
  if (d.color2) return `<span class="ind-dot" style="background:linear-gradient(90deg,${d.color} 50%,${d.color2} 50%)"></span>`;
  return `<span class="ind-dot" style="background:${d.color}"></span>`;
};

function _setIndicator(id, on) {
  if (_simpleView) _setSimpleView(false);   // 전체 설정을 먼저 되살리고 그 위에 바꾼 것만 적용(저장된 설정 보존)
  if (on) _activeInds.add(id); else _activeInds.delete(id);
  _saveActiveInds();
  _syncIndicatorUI();
  if (!_compareMode) _applyIndicators();
  _mcApplyAll();
}

function _syncIndicatorUI() {
  document.querySelectorAll('.ind-switch[data-ind]').forEach(s => {
    const on = _activeInds.has(s.dataset.ind);
    s.classList.toggle('on', on);
    s.setAttribute('aria-checked', on);
  });
  document.querySelectorAll('.ind-switch[data-sig]').forEach(s => {
    const on = !!_sigOpts[s.dataset.sig];
    s.classList.toggle('on', on);
    s.setAttribute('aria-checked', on);
  });
  const gs = document.getElementById('ind-guide-switch');
  if (gs && _guideCur) {
    const on = _activeInds.has(_guideCur);
    gs.classList.toggle('on', on);
    gs.setAttribute('aria-checked', on);
  }
}

function _bindIndicatorEvents() {
  // 지표 켜기/끄기는 ⚙ 설정 창에서만 (11-17 지표 버튼 줄 삭제)
  _bindIndicatorSettings();
  _bindIndicatorGuide();
  _syncIndicatorUI();
}

// ⚙ 지표 설정 창 — 탭별 묶음 + 켜기/끄기 스위치, ⓘ는 가이드의 해당 지표로 이동
function _bindIndicatorSettings() {
  const btn = document.getElementById('ind-settings-btn');
  const box = document.getElementById('ind-settings');
  if (!btn || !box) return;
  box.innerHTML = `
    <div class="ind-set-head">
      <span class="ind-set-title">지표 설정</span>
      <button class="ind-set-close" data-act="close" aria-label="닫기">✕</button>
    </div>
    <div class="ind-set-group ind-set-sig">
      <div class="ind-set-group-name">신호 <small>모든 칸에 같이 적용</small></div>
      ${_SIG_OPT_DEFS.map(d => `
        <div class="ind-set-row">
          ${_indDot(d)}<span class="ind-set-name">${d.name}</span>
          <span class="ind-set-sub">${_escHtml(d.sub)}</span>
          <button class="ind-switch" data-sig="${d.k}" role="switch" aria-checked="false" aria-label="${_escHtml(d.name)}"></button>
        </div>`).join('')}
    </div>
    ${_IND_TABS.map(t => `
      <div class="ind-set-group">
        <div class="ind-set-group-name">${t.name}</div>
        ${_IND_DEFS.filter(d => d.tab === t.id).map(d => `
          <div class="ind-set-row">
            ${_indDot(d)}<span class="ind-set-name">${d.name}</span>
            <span class="ind-set-sub">${_escHtml(d.calc)}</span>
            <button class="ind-set-info" data-info="${d.id}" title="${_escHtml(d.title)} 뜻 보기" aria-label="${_escHtml(d.title)} 뜻 보기">ⓘ</button>
            <button class="ind-switch" data-ind="${d.id}" role="switch" aria-checked="false" aria-label="${_escHtml(d.title)}"></button>
          </div>`).join('')}
      </div>`).join('')}
    <div class="ind-set-foot">
      <button class="ind-set-btn" data-act="all-on">전체 켜기</button>
      <button class="ind-set-btn" data-act="all-off">전체 끄기</button>
    </div>`;

  const close = () => { box.hidden = true; btn.classList.remove('active'); };
  btn.addEventListener('click', e => {
    e.stopPropagation();
    box.hidden = !box.hidden;
    btn.classList.toggle('active', !box.hidden);
  });
  box.addEventListener('click', e => {
    e.stopPropagation();
    const sw = e.target.closest('.ind-switch');
    if (sw && sw.dataset.sig) { _setSigOpt(sw.dataset.sig, !_sigOpts[sw.dataset.sig]); return; }
    if (sw) { if (!_compareMode) _setIndicator(sw.dataset.ind, !_activeInds.has(sw.dataset.ind)); return; }
    const info = e.target.closest('.ind-set-info');
    if (info) { close(); _openIndicatorGuide(info.dataset.info); return; }
    const act = e.target.closest('[data-act]')?.dataset.act;
    if (act === 'close') close();
    if (act === 'all-on' || act === 'all-off') {
      if (_compareMode) return;
      if (_simpleView) _setSimpleView(false);   // 전체 설정을 먼저 되살리고 그 위에 바꾼 것만 적용(저장된 설정 보존)
      _IND_DEFS.forEach(d => act === 'all-on' ? _activeInds.add(d.id) : _activeInds.delete(d.id));
      _saveActiveInds(); _syncIndicatorUI(); _applyIndicators(); _mcApplyAll();
    }
  });
  document.addEventListener('click', () => { if (!box.hidden) close(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !box.hidden) close(); });
}

// ? 지표 가이드 — 탭(이평선·밴드·보조지표·거래량) → 지표 칩 → 예시 그림 + 무엇인가/어떻게 읽나
let _guideTab = 'ma';
let _guideCur = null;

function _openIndicatorGuide(id) {
  const d = _IND_DEFS.find(x => x.id === id) || _IND_DEFS[0];
  _guideTab = d.tab; _guideCur = d.id;
  document.getElementById('ind-guide').hidden = false;
  _renderIndicatorGuide();
  document.getElementById('ind-guide-close').focus();
}

function _bindIndicatorGuide() {
  const bd = document.getElementById('ind-guide');
  if (!bd) return;
  const close = () => { bd.hidden = true; };
  document.getElementById('ind-help-btn')?.addEventListener('click', () => _openIndicatorGuide(_guideCur || 'ma5'));
  document.getElementById('ind-guide-close').addEventListener('click', close);
  bd.addEventListener('click', e => { if (e.target === bd) close(); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !bd.hidden) close(); });
  document.getElementById('ind-guide-tabs').addEventListener('click', e => {
    const t = e.target.closest('[data-tab]'); if (!t) return;
    _guideTab = t.dataset.tab;
    _guideCur = _IND_DEFS.find(d => d.tab === _guideTab).id;
    _renderIndicatorGuide();
  });
  document.getElementById('ind-guide-chips').addEventListener('click', e => {
    const c = e.target.closest('[data-ind]'); if (!c) return;
    _guideCur = c.dataset.ind; _renderIndicatorGuide();
  });
  document.getElementById('ind-guide-switch').addEventListener('click', () => {
    if (_guideCur && !_compareMode) _setIndicator(_guideCur, !_activeInds.has(_guideCur));
  });
}

function _renderIndicatorGuide() {
  const d = _IND_DEFS.find(x => x.id === _guideCur);
  if (!d) return;
  document.getElementById('ind-guide-tabs').innerHTML = _IND_TABS.map(t =>
    `<button class="ind-guide-tab${t.id === _guideTab ? ' active' : ''}" data-tab="${t.id}">${t.name}</button>`).join('');
  document.getElementById('ind-guide-chips').innerHTML = _IND_DEFS.filter(x => x.tab === _guideTab).map(x =>
    `<button class="ind-guide-chip${x.id === d.id ? ' active' : ''}" data-ind="${x.id}">${_indDot(x)}${x.name}</button>`).join('');
  document.getElementById('ind-guide-dot').innerHTML   = _indDot(d);
  document.getElementById('ind-guide-title').textContent = d.title;
  document.getElementById('ind-guide-cat').textContent   = _IND_TABS.find(t => t.id === d.tab).name;
  const whatDt = document.querySelector('.ind-guide-desc dt');
  if (whatDt) whatDt.textContent = d.whatLabel || '무엇인가';
  document.getElementById('ind-guide-what').textContent  = d.what;
  document.getElementById('ind-guide-how').textContent   = d.how;
  document.getElementById('ind-guide-calc').textContent  = '계산: ' + d.calc;
  _syncIndicatorUI();
  document.getElementById('ind-guide-svg').innerHTML = _guideSvg(d);
}

// 가이드 예시 그림 — 고정된 가상 시세(하락 → 횡보 → 상승)로 그린 설명용 SVG.
// 긴 이평선은 짧은 예시 데이터 안에 들어가도록 기간을 줄여 그린다(모양 설명용).
let _guideBars = null;
function _guideData() {
  if (_guideBars) return _guideBars;
  const bars = []; let p = 100, s = 7;
  const rnd = () => (s = (s * 9301 + 49297) % 233280) / 233280;
  for (let i = 0; i < 140; i++) {
    const drift = i < 60 ? -0.25 : i < 95 ? 0.02 : 0.45;
    const o = p, c = p + drift + (rnd() - .5) * 2.2;
    bars.push({ open: o, close: c, high: Math.max(o, c) + rnd() * 1.2, low: Math.min(o, c) - rnd() * 1.2,
                volume: 50 + rnd() * 60 + (i > 95 ? 40 : 0) });
    p = c;
  }
  return (_guideBars = bars);
}

function _guideSvg(ind) {
  const bars = _guideData(), N = bars.length, closes = bars.map(b => b.close);
  const W = 700, isBlue = ind.id === 'blue', isIchi = ind.id === 'ichi', sub = ind.tab === 'sub' || ind.id === 'volma' || ind.id === 'obv';
  const priceH = sub ? 180 : 280, subTop = 195, subH = 95;
  const span = N - 1 + (isBlue ? _BLUE_SHIFT : isIchi ? _ICHI_SHIFT : 0);
  const x = i => 10 + (i / span) * (W - 20);
  const std = (a, n) => a.map((_, i) => { if (i < n - 1) return null; const s = a.slice(i - n + 1, i + 1), m = s.reduce((p, q) => p + q, 0) / n; return Math.sqrt(s.reduce((p, q) => p + (q - m) ** 2, 0) / n); });
  const SHOW = { ma5: 5, ma20: 20, ma60: 40, ma112: 60, ma224: 80, ma448: 100 };
  const over = [];
  if (ind.tab === 'ma') _IND_MA.forEach(m => over.push({ vals: _calcMA(closes, SHOW[m.id]), color: m.color, bold: m.id === ind.id, name: m.name + '선' }));
  if (ind.id === 'bb') { const b = _calcBB(closes);
    over.push({ vals: b.upper, color: ind.color, bold: true, label: '위 밴드' }, { vals: b.mid, color: ind.color, thin: true }, { vals: b.lower, color: ind.color, bold: true, label: '아래 밴드' }); }
  if (isBlue) { const tp = bars.map(b => (b.high + b.low + b.close) / 3), e = _calcEMA(closes, 26), s = std(tp, 26);
    over.push({ vals: [...Array(_BLUE_SHIFT).fill(null), ...e.map((v, i) => v == null ? null : v + 2.5 * s[i])], color: ind.color, bold: true, dash: true, label: '넘어야 할 벽' }); }
  let cloud = null;
  if (isIchi) { const ich = _calcIchimoku(bars), pad = Array(_ICHI_SHIFT).fill(null);
    cloud = { a: [...pad, ...ich.spanA], b: [...pad, ...ich.spanB] };
    over.push({ vals: ich.tenkan, color: ind.color, bold: true }, { vals: ich.kijun, color: ind.color2, bold: true },
              { vals: cloud.a, color: '#22c55e', thin: true }, { vals: cloud.b, color: '#ef4444', thin: true }); }
  let lo = Math.min(...bars.map(b => b.low)), hi = Math.max(...bars.map(b => b.high));
  over.forEach(o => o.vals.forEach(v => { if (v != null) { lo = Math.min(lo, v); hi = Math.max(hi, v); } }));
  const y = v => 10 + (1 - (v - lo) / (hi - lo)) * (priceH - 20);
  const out = [];
  for (let g = 0; g < 4; g++) { const gy = 10 + g * (priceH - 20) / 3; out.push(`<line x1="0" x2="${W}" y1="${gy}" y2="${gy}" stroke="#21262d"/>`); }
  const bw = Math.max(1.5, (W - 20) / span * 0.6), fade = ind.tab === 'ma' || ind.tab === 'band' ? .5 : .8;
  if (ind.id === 'bb') { const [u, , l] = over, pts = [];
    u.vals.forEach((v, i) => v != null && pts.push(`${x(i)},${y(v)}`));
    l.vals.map((v, i) => [v, i]).reverse().forEach(([v, i]) => v != null && pts.push(`${x(i)},${y(v)}`));
    out.push(`<polygon points="${pts.join(' ')}" fill="${ind.color}" opacity=".08"/>`); }
  if (cloud) {   // 일목 구름: 선행스팬1 ≥ 2 초록, 아니면 빨강
    for (let i = 1; i < cloud.a.length; i++) {
      const a0 = cloud.a[i - 1], a1 = cloud.a[i], b0 = cloud.b[i - 1], b1 = cloud.b[i];
      if ([a0, a1, b0, b1].some(v => v == null)) continue;
      out.push(`<polygon points="${x(i - 1)},${y(a0)} ${x(i)},${y(a1)} ${x(i)},${y(b1)} ${x(i - 1)},${y(b0)}" fill="${a1 >= b1 ? '#22c55e' : '#ef4444'}" opacity=".16"/>`);
    }
    const ci = cloud.a.findIndex((v, i) => v != null && cloud.b[i] != null) + 6;
    if (cloud.a[ci] != null) out.push(`<text x="${x(ci)}" y="${Math.min(y(cloud.a[ci]), y(cloud.b[ci])) - 8}" class="ind-guide-svg-label">구름</text>`);
  }
  bars.forEach((b, i) => { const col = b.close >= b.open ? C_UP : C_DN;
    out.push(`<line x1="${x(i)}" x2="${x(i)}" y1="${y(b.high)}" y2="${y(b.low)}" stroke="${col}" opacity="${fade}"/>`,
      `<rect x="${x(i) - bw / 2}" y="${y(Math.max(b.open, b.close))}" width="${bw}" height="${Math.max(1, Math.abs(y(b.open) - y(b.close)))}" fill="${col}" opacity="${fade}"/>`); });
  if (ind.id === 'vwap') {   // VWAP: 첫 봉부터 누적 평균 단가
    let pv = 0, vv = 0;
    const vw = bars.map(b => { pv += (b.high + b.low + b.close) / 3 * b.volume; vv += b.volume; return pv / vv; });
    out.push(`<polyline points="${vw.map((v, i) => `${x(i)},${y(v)}`).join(' ')}" fill="none" stroke="${ind.color}" stroke-width="3"/>`);
    out.push(`<text x="${x(14)}" y="${y(vw[14]) - 12}" class="ind-guide-svg-label">평균 단가</text>`);
  }
  if (ind.id === 'vprof') {   // 매물대: 가격대 24칸 거래량 → 오른쪽 가로 막대, 가장 긴 칸은 파랑
    const nb = 24, step = (hi - lo) / nb, bins = new Array(nb).fill(0);
    bars.forEach(b => { const a0 = Math.max(0, Math.floor((b.low - lo) / step)), z = Math.min(nb - 1, Math.floor((b.high - lo) / step));
      for (let k = a0; k <= z; k++) bins[k] += b.volume / (z - a0 + 1); });
    const mx = Math.max(...bins), poc = bins.indexOf(mx);
    bins.forEach((v, k) => { const top = y(lo + step * (k + 1)) + 1, h = Math.max(1, y(lo + step * k) - y(lo + step * (k + 1)) - 2), len = v / mx * W * 0.24;
      out.push(`<rect x="${W - 10 - len}" y="${top}" width="${len}" height="${h}" fill="${k === poc ? '#58a6ff' : '#8b949e'}" opacity="${k === poc ? .45 : .3}"/>`); });
    out.push(`<text x="${W - 150}" y="${y(lo + step * (poc + 1)) - 6}" class="ind-guide-svg-label">많이 거래된 가격대</text>`);
  }
  if (ind.id === 'ggr') {    // 공구리: 확정 고점 계단선
    const top = _calcGongguri(bars);
    let d = '', prev = null;
    top.forEach((v, i) => { if (v == null) return; d += prev == null ? `M${x(i)},${y(v)}` : (v !== prev ? `L${x(i)},${y(prev)} L${x(i)},${y(v)}` : `L${x(i)},${y(v)}`); prev = v; });
    out.push(`<path d="${d}" fill="none" stroke="${ind.color}" stroke-width="3"/>`);
    const li = Math.round(N * 0.8);
    if (top[li] != null) out.push(`<text x="${x(li)}" y="${y(top[li]) - 10}" class="ind-guide-svg-label">공구리</text>`);
  }
  if (ind.id === 'ymgp') {   // 역매공파: 바닥권의 작은 양봉 아래 네모 (설명용 위치)
    let last = -99, n = 0;
    for (let i = 55; i < 95 && n < 3; i++) {
      const b = bars[i];
      if (b.close > b.open && (b.close - b.open) / b.open < 0.012 && i - last >= 10) {
        out.push(`<rect x="${x(i) - 5}" y="${y(b.low) + 8}" width="10" height="10" fill="${n === 1 ? ind.color2 : ind.color}"/>`);
        if (n === 0) out.push(`<text x="${x(i) + 10}" y="${y(b.low) + 34}" class="ind-guide-svg-label">바닥 매집</text>`);
        last = i; n++;
      }
    }
  }
  const pts = vals => vals.map((v, i) => v == null ? null : `${x(i)},${y(v)}`).filter(Boolean).join(' ');
  over.forEach(o => {
    out.push(`<polyline points="${pts(o.vals)}" fill="none" stroke="${o.color}" stroke-width="${o.bold ? 3 : o.thin ? 1 : 1.2}" opacity="${o.bold ? 1 : .35}"${o.dash ? ' stroke-dasharray="7 5"' : ''}/>`);
    const at = o.label ? Math.round((o.vals.length - 1) * .45) : o.vals.length - 1;
    if (o.label && o.vals[at] != null) out.push(`<text x="${x(at)}" y="${y(o.vals[at]) - 8}" class="ind-guide-svg-label">${o.label}</text>`);
    else if (o.bold && o.name) out.push(`<text x="${x(at) - 60}" y="${y(o.vals[at]) - 10}" class="ind-guide-svg-label">${o.name}</text>`);
  });
  if (isBlue) out.push(`<line x1="${x(N - 1)}" x2="${x(N - 1)}" y1="5" y2="${priceH}" stroke="#30363d" stroke-dasharray="3 3"/>`,
    `<text x="${x(N - 1) + 6}" y="20" class="ind-guide-svg-note">오늘 → 25봉 앞</text>`);
  if (sub) {
    out.push(`<line x1="0" x2="${W}" y1="${subTop - 6}" y2="${subTop - 6}" stroke="#30363d"/>`);
    const sy = (v, a, b) => subTop + (1 - (v - a) / (b - a)) * subH;
    const pl = (vals, a, b, col) => `<polyline points="${vals.map((v, i) => v == null ? null : `${x(i)},${sy(v, a, b)}`).filter(Boolean).join(' ')}" fill="none" stroke="${col}" stroke-width="2"/>`;
    const band = (v, a, b, t) => `<line x1="0" x2="${W}" y1="${sy(v, a, b)}" y2="${sy(v, a, b)}" stroke="#6e7681" stroke-dasharray="4 4"/><text x="6" y="${sy(v, a, b) - 4}" class="ind-guide-svg-note">${t}</text>`;
    if (ind.id === 'rsi') out.push(band(70, 0, 100, '70 과열'), band(30, 0, 100, '30 침체'), pl(_calcRSI(closes), 0, 100, ind.color));
    if (ind.id === 'macd') {
      const e12 = _calcEMA(closes, 12), e26 = _calcEMA(closes, 26);
      const m = e12.map((v, i) => v == null || e26[i] == null ? null : v - e26[i]);
      const mv = m.filter(v => v != null), sg = [...Array(m.length - mv.length).fill(null), ..._calcEMA(mv, 9)];
      const a = Math.min(...mv) - .5, b = Math.max(...mv) + .5;
      m.forEach((v, i) => { if (v == null || sg[i] == null) return; const h = v - sg[i];
        out.push(`<rect x="${x(i) - bw / 2}" y="${Math.min(sy(h, a, b), sy(0, a, b))}" width="${bw}" height="${Math.abs(sy(h, a, b) - sy(0, a, b))}" fill="${h >= 0 ? C_UP : C_DN}" opacity=".4"/>`); });
      out.push(band(0, a, b, '0선'), pl(m, a, b, ind.color), pl(sg, a, b, ind.color2));
    }
    if (ind.id === 'sto') { const s = _calcStochastic(bars);
      out.push(band(80, 0, 100, '80 과매수'), band(20, 0, 100, '20 과매도'), pl(s.k, 0, 100, ind.color), pl(s.d, 0, 100, ind.color2)); }
    if (ind.id === 'volma') { const vs = bars.map(b => b.volume), top = Math.max(...vs) * 1.1;
      bars.forEach((b, i) => out.push(`<rect x="${x(i) - bw / 2}" y="${sy(b.volume, 0, top)}" width="${bw}" height="${subTop + subH - sy(b.volume, 0, top)}" fill="${b.close >= b.open ? C_UP : C_DN}" opacity=".45"/>`));
      out.push(pl(_calcMA(vs, 20), 0, top, ind.color)); }
    if (ind.id === 'obv') { const o = _calcOBV(bars), a = Math.min(...o), b = Math.max(...o);
      out.push(pl(o, a - (b - a) * .05, b + (b - a) * .05, ind.color)); }
  }
  return out.join('');
}

// ── 가격 알림 ─────────────────────────────────────────────────────────────────
function _alertLoad() {
  try { return JSON.parse(localStorage.getItem(_ALERT_KEY) || '[]'); } catch { return []; }
}
function _alertSave(list) {
  localStorage.setItem(_ALERT_KEY, JSON.stringify(list));
}
function _alertAdd(ticker, targetPrice, direction) {
  const list = _alertLoad();
  list.push({ id: Date.now(), ticker, targetPrice, direction });
  _alertSave(list);
}
function _alertRemove(id) {
  _alertSave(_alertLoad().filter(a => a.id !== id));
}

// 차트 탭을 안 보고 있어도(다른 탭이거나 다른 티커를 보는 중이어도) 알림이 동작하도록,
// main.js의 stocks_update 소켓 푸시(5분 주기, US 전종목)에서 저장된 알림 티커들을 훑어 확인
function _checkAllAlerts(stocksArr) {
  const list = _alertLoad();
  if (!list.length || !stocksArr || !stocksArr.length) return;
  const alertTickers = new Set(list.map(a => a.ticker));
  for (const s of stocksArr) {
    if (alertTickers.has(s.ticker) && s.price != null) _alertCheck(s.ticker, s.price);
  }
}

function _alertCheck(ticker, price) {
  if (!ticker || price == null) return;
  const list = _alertLoad();
  for (const a of list) {
    if (a.ticker !== ticker) continue;
    if (_alertFired.has(a.id)) continue;
    const triggered = a.direction === 'above' ? price >= a.targetPrice : price <= a.targetPrice;
    if (!triggered) continue;
    _alertFired.add(a.id);
    _showNotification(ticker, a.targetPrice, a.direction, price);
    _alertRemove(a.id);
    _renderAlertList();
    _updateAlertBadge();
  }
}

function _showNotification(ticker, target, direction, price) {
  const msg = `${ticker} ${direction === 'above' ? '▲' : '▼'} $${target} 도달 (현재: $${price.toFixed(2)})`;
  if (Notification.permission === 'granted') {
    new Notification('📈 StockView 가격 알림', { body: msg, icon: '/static/img/icon.png' });
  } else {
    alert(msg);
  }
}

function _renderAlertList() {
  const el = document.getElementById('alert-list');
  if (!el) return;
  const list = _alertLoad().filter(a => a.ticker === _currentTicker);
  if (!list.length) {
    el.innerHTML = '<div class="alert-empty">설정된 알림 없음</div>';
    return;
  }
  el.innerHTML = list.map(a =>
    `<div class="alert-item">
      <span class="alert-dir ${a.direction === 'above' ? 'up' : 'down'}">${a.direction === 'above' ? '▲' : '▼'}</span>
      <span class="alert-price">$${a.targetPrice}</span>
      <button class="alert-del-btn" onclick="_alertRemove(${a.id});_renderAlertList();_updateAlertBadge()">✕</button>
    </div>`
  ).join('');
}

function _updateAlertBadge() {
  const badge = document.getElementById('chart-alert-badge');
  if (!badge) return;
  const cnt = _alertLoad().filter(a => a.ticker === _currentTicker).length;
  if (cnt > 0) { badge.textContent = cnt; badge.style.display = 'inline'; }
  else { badge.style.display = 'none'; }
}

function _bindAlertEvents() {
  const btn   = document.getElementById('chart-alert-btn');
  const panel = document.getElementById('chart-alert-panel');
  const addBtn = document.getElementById('alert-add-btn');

  btn?.addEventListener('click', () => {
    if (!_currentTicker) return;
    const open = panel.style.display !== 'none';
    panel.style.display = open ? 'none' : '';
    if (!open) {
      document.getElementById('alert-ticker-label').textContent = _currentTicker;
      _renderAlertList();
      if (Notification.permission === 'default') Notification.requestPermission();
    }
  });

  addBtn?.addEventListener('click', () => {
    const price = parseFloat(document.getElementById('alert-price-input').value);
    const dir   = document.getElementById('alert-direction').value;
    if (!_currentTicker || isNaN(price) || price <= 0) return;
    _alertAdd(_currentTicker, price, dir);
    document.getElementById('alert-price-input').value = '';
    _renderAlertList();
    _updateAlertBadge();
  });

  document.getElementById('alert-price-input')?.addEventListener('keydown', e => {
    if (e.key === 'Enter') addBtn?.click();
  });
}

// ── 비교 모드 ─────────────────────────────────────────────────────────────────
async function _loadCompareChart(ticker2) {
  if (!_currentTicker || !ticker2) return;
  _compareTicker = ticker2.toUpperCase();

  const enc1 = encTk(_currentTicker);
  const enc2 = encTk(_compareTicker);
  const mkUrl = (enc) => _currentInterval === '1d'
    ? `/api/chart/${enc}?interval=1d&period=${_currentPeriod}`
    : `/api/chart/${enc}?interval=${_currentInterval}`;

  let data1, data2;
  try {
    [data1, data2] = await Promise.all([api(mkUrl(enc1)), api(mkUrl(enc2))]);
  } catch { return; }
  if (!data1.length || !data2.length) return;

  // 공통 타임스탬프만 사용 (교집합)
  const set2 = new Set(data2.map(d => d.time));
  const f1   = data1.filter(d => set2.has(d.time));
  const set1 = new Set(f1.map(d => d.time));
  const f2   = data2.filter(d => set1.has(d.time));
  if (!f1.length) return;

  const base1 = f1[0].close;
  const base2 = f2[0].close;
  const norm1 = f1.map(d => ({ time: d.time, value: +(d.close / base1 * 100).toFixed(3) }));
  const norm2 = f2.map(d => ({ time: d.time, value: +(d.close / base2 * 100).toFixed(3) }));

  // 캔들/볼륨 숨김
  _candleSeries.applyOptions({ visible: false });
  _volSeries.applyOptions({ visible: false });
  document.getElementById('rsi-panel').style.display  = 'none';
  document.getElementById('macd-panel').style.display = 'none';
  document.getElementById('sto-panel').style.display  = 'none';
  document.querySelectorAll('#ind-settings-btn').forEach(b => { b.disabled = true; b.style.opacity = '.4'; });

  // 기존 비교 시리즈 제거
  if (_cmpMainSeries) { _lwChart.removeSeries(_cmpMainSeries); _cmpMainSeries = null; }
  if (_cmpSeries)     { _lwChart.removeSeries(_cmpSeries);     _cmpSeries     = null; }

  _cmpMainSeries = _lwChart.addLineSeries({
    color: '#58a6ff', lineWidth: 2.5,
    priceLineVisible: false, lastValueVisible: true,
    title: _currentTicker,
    crosshairMarkerRadius: 4,
  });
  _cmpSeries = _lwChart.addLineSeries({
    color: '#ffa64d', lineWidth: 2.5,
    priceLineVisible: false, lastValueVisible: true,
    title: _compareTicker,
    crosshairMarkerRadius: 4,
  });
  _cmpMainSeries.setData(norm1);
  _cmpSeries.setData(norm2);
  _lwChart.timeScale().fitContent();

  _compareMode = true;
  _clearSignalExtras(); _renderSignalCard();   // 비교 모드에선 신호 가격선·배경·배지 숨김
  _scheduleIndOverlay();   // 비교 모드에선 구름·매물대 지움

  // 범례 표시
  const legend = document.getElementById('cmp-legend');
  if (legend) {
    legend.style.display = '';
    document.getElementById('cmp-leg-main').textContent    = _currentTicker;
    document.getElementById('cmp-leg-compare').textContent = _compareTicker;
  }
  // 비교 버튼 활성 표시
  document.getElementById('chart-cmp-toggle')?.classList.add('active');
}

function _exitCompare() {
  _compareMode   = false;
  _compareTicker = null;

  if (_cmpMainSeries) { _lwChart.removeSeries(_cmpMainSeries); _cmpMainSeries = null; }
  if (_cmpSeries)     { _lwChart.removeSeries(_cmpSeries);     _cmpSeries     = null; }

  _candleSeries.applyOptions({ visible: true });
  _volSeries.applyOptions({ visible: true });

  // 활성 지표 패널 복원
  if (_activeInds.has('rsi'))  document.getElementById('rsi-panel').style.display  = '';
  if (_activeInds.has('macd')) document.getElementById('macd-panel').style.display = '';
  if (_activeInds.has('sto'))  document.getElementById('sto-panel').style.display  = '';

  document.querySelectorAll('#ind-settings-btn').forEach(b => { b.disabled = false; b.style.opacity = ''; });

  const row = document.getElementById('chart-compare-row');
  if (row) row.style.display = 'none';
  const inp = document.getElementById('chart-cmp-input');
  if (inp) inp.value = '';

  const legend = document.getElementById('cmp-legend');
  if (legend) legend.style.display = 'none';

  document.getElementById('chart-cmp-toggle')?.classList.remove('active');
  if (_lastOhlcv.length) { _applySignalMarkers(); _renderSignalCard(); }
  _scheduleIndOverlay();   // 구름·매물대 다시 표시
}

function _bindCompareEvents() {
  const toggleBtn = document.getElementById('chart-cmp-toggle');
  const goBtn     = document.getElementById('chart-cmp-go');
  const clearBtn  = document.getElementById('chart-cmp-clear');
  const input     = document.getElementById('chart-cmp-input');

  const _run = async () => {
    const raw = input?.value.trim();
    // 한글 이름("마이크로소프트")·초성도 받는다 — 지금 종목과 같은 시장에서 찾고, 없으면 입력값 그대로 (11-24)
    const t = raw ? (resolveTickerInput(raw, _isKrStock(_currentTicker || '') ? 'kr' : 'us') || resolveTickerInput(raw) || raw).toUpperCase() : '';
    if (!t || !_currentTicker) return;
    if (t === _currentTicker) { input.value = ''; return; }
    await _loadCompareChart(t);
  };

  toggleBtn?.addEventListener('click', () => {
    if (_compareMode) {
      _exitCompare();
    } else {
      const row = document.getElementById('chart-compare-row');
      if (row) row.style.display = '';
      input?.focus();
    }
  });

  goBtn?.addEventListener('click', _run);
  input?.addEventListener('keydown', e => { if (e.key === 'Enter') _run(); });
  clearBtn?.addEventListener('click', _exitCompare);
}

function _renderHeader(stock) {
  const isIdx = _isIndex(stock.ticker || '');
  // 지수·환율 등은 Yahoo 심볼(^KS11·KRW=X)이 낯설어 큰 제목을 한글 이름으로, 심볼은 옆에 작게
  // 11-24: 미국 종목은 큰 제목을 한글이름(티커), 옆에 영어 이름 — 한글 이름이 없으면 지금처럼 티커 + 영어
  const usKo = !isIdx && !_isKrStock(stock.ticker || '') && stock.name_ko;
  document.getElementById('chart-ticker-label').textContent  = isIdx ? stock.name : usKo ? stockLabel(stock) : stock.ticker;
  const companyEl = document.getElementById('chart-company-label');
  companyEl.textContent =
    isIdx ? (_INDEX_DISPLAY_SYMBOL[stock.ticker] || stock.ticker) : stock.name;
  if (isIdx) companyEl.title = `야후 심볼: ${stock.ticker}`;
  else companyEl.removeAttribute('title');
  if (!isIdx && stockKind(stock) !== 'stock')
    companyEl.insertAdjacentHTML('beforeend', ' ' + kindBadgeHtml(stock));
  if (!isIdx && earnBadgeHtml(stock.ticker)) companyEl.insertAdjacentHTML('beforeend', ' ' + earnBadgeHtml(stock.ticker));
  if (isIdx) {
    companyEl.insertAdjacentHTML('beforeend', _relatedEtfHtml(stock.ticker));
    companyEl.querySelectorAll('.related-etf-btn').forEach(b =>
      b.addEventListener('click', () => loadChart(b.dataset.ticker)));
  }
  _updatePriceBadge(stock);
  // 지수(S&P500·VIX 등)는 관심종목 대상이 아니라 ★ 버튼 숨김
  const starWrap = document.getElementById('chart-star-wrap');
  if (starWrap) starWrap.innerHTML = _isIndex(stock.ticker) ? '' : starBtn(stock.ticker);
}

function _updatePriceBadge(stock) {
  const cls  = colorCls(stock.change_pct || 0);
  const price  = stock.price ? _fmtQuote(stock.price, stock.ticker) : '—';
  const change = _fmtQuoteChange(stock.change, stock.ticker);
  const pct = stock.change_pct != null ? fmtPct(stock.change_pct) : '—';
  document.getElementById('chart-price-badge').innerHTML = `
    <span class="${cls}" style="font-size:20px;font-weight:800">${price}</span>${sessTagHtml(stock)}<br>
    <span class="${cls}">${change} (${pct})</span>
  `;
}

function _setUpdatedAt(text) {
  const el = document.getElementById('chart-updated-at');
  if (el) el.textContent = text ? `업데이트: ${text}` : '';
}

// ── 자동 갱신 ─────────────────────────────────────────────────────────────────
function _startAutoRefresh() {
  const liveBadge = document.getElementById('chart-live-badge');
  if (liveBadge) liveBadge.style.display = 'inline';

  // 10초마다 현재가 + 가격 배지 갱신 (서버가 보는 종목을 10초마다 네이버 실시간 값으로 갱신)
  _priceTimer = setInterval(async () => {
    if (!_currentTicker) return;
    try {
      if (_isIndex(_currentTicker)) {
        const indices = await api('/api/indices');
        const idxName = _indexNameOf(_currentTicker);
        const idx = indices.find(i => i.name === idxName);
        if (idx) {
          const s = { ticker: _currentTicker, price: idx.value,
                      change: idx.change, change_pct: idx.change_pct,
                      name: _INDEX_NAMES[_currentTicker] || koIndex(idxName),
                      name_ko:'', sector:'Index', volume:null,
                      market_cap:null, pe:null, eps:null,
                      week52_high:null, week52_low:null };
          _updatePriceBadge(s);
          renderStockInfo(s);
          _alertCheck(_currentTicker, s.price);
        }
      } else {
        const stock = await api(`/api/stock/${encTk(_currentTicker)}`);
        _updatePriceBadge(stock);
        renderStockInfo(stock);
        _alertCheck(_currentTicker, stock.price);
      }
    } catch {}
  }, 10_000);

  // interval별 주기로 캔들 업데이트
  const candleMs = _CANDLE_REFRESH[_currentInterval] || 60_000;
  _candleTimer = setInterval(async () => {
    if (!_currentTicker) return;
    try {
      const chartUrl = _buildChartUrl(_currentTicker);
      const ohlcv = await api(chartUrl);
      if (!ohlcv.length) return;

      const refDummy = _isDummyOhlcv(ohlcv);
      // 실데이터를 보고 있는데 이번 응답이 더미면(일시적 조회 실패) 갱신 건너뜀 — 화면 보존
      if (refDummy && !_chartIsDummy) return;
      // 더미를 보던 중 실데이터 복구 → 배너 내리고 지표/신호 정상화, 전체 재렌더
      if (!refDummy && _chartIsDummy) {
        _chartIsDummy = false;
        _setDummyBanner(false);
        _lastOhlcv = ohlcv;
        _renderCandles(ohlcv, { fit: false });
        _setUpdatedAt(new Date().toLocaleTimeString('ko-KR'));
        return;
      }

      const latest = ohlcv[ohlcv.length - 1];
      const prev   = _lastOhlcv[_lastOhlcv.length - 1];

      if (prev && latest.time === prev.time) {
        // 같은 날짜: 마지막 캔들만 업데이트 (화면 깜빡임 없음)
        _candleSeries.update(_mainPoint(latest));
        _volSeries.update(_volPoint(latest));
      } else {
        // 새 날짜 캔들 추가: 데이터만 갱신, 사용자가 맞춰둔 확대/스크롤 위치는 유지
        _lastOhlcv = ohlcv;
        _renderCandles(ohlcv, { fit: false });
      }

      _lastOhlcv = ohlcv;
      _updateVolLegend(null);
      _setUpdatedAt(new Date().toLocaleTimeString('ko-KR'));
    } catch {}
  }, candleMs);
}

// ── 종목 종합 진단 (참고용 — 항목별 근거만 제공, 자동 매수/매도 결론 없음) ─────
const _ANALYSIS_VERDICT_ICON  = { buy: '🟢', sell: '🔴', neutral: '⚪', unknown: '⚪' };
const _ANALYSIS_VERDICT_LABEL = { buy: '매수 우호', sell: '매도 우호', neutral: '중립', unknown: '정보부족' };

async function renderStockAnalysis(ticker) {
  const card = document.getElementById('stock-analysis-card');
  if (!card) return;
  card.style.display = '';
  card.innerHTML = `<div class="info-section-title">📊 종합 진단</div><div class="analysis-loading">분석 중…</div>`;

  let data;
  try {
    data = await api(`/api/stock-analysis/${encTk(ticker)}`);
  } catch {
    card.style.display = 'none';
    return;
  }
  if (!data || data.error || !data.items) {
    card.style.display = 'none';
    return;
  }

  const { items, info, summary } = data;

  const itemsHtml = items.map(it => `
    <div class="analysis-item">
      <span class="analysis-icon">${_ANALYSIS_VERDICT_ICON[it.verdict] || '⚪'}</span>
      <div class="analysis-item-body">
        <div class="analysis-item-label">${it.label} <span class="analysis-item-verdict verdict-${it.verdict}">${_ANALYSIS_VERDICT_LABEL[it.verdict] || ''}</span></div>
        <div class="analysis-item-detail">${it.detail}</div>
      </div>
    </div>`).join('');

  const infoHtml = (info || []).map(it => {
    if (it.key === 'news' && it.items && it.items.length) {
      return `
        <div class="analysis-info-block">
          <div class="analysis-info-label">${it.label} <span class="analysis-info-note">(${it.detail})</span></div>
          ${it.items.map(n => `<div class="analysis-news-item">${n.title}<span class="analysis-news-src"> — ${n.source}</span></div>`).join('')}
        </div>`;
    }
    return `<div class="analysis-info-block"><div class="analysis-info-label">${it.label}</div><div class="analysis-info-note">${it.detail}</div></div>`;
  }).join('');

  // 11-23: 오른쪽 칸 맨 아래·기본 접힘. 제목 줄에 요약, 누르면 펼침 (펼침 상태는 localStorage SAO)
  let open = false;
  try { open = localStorage.getItem('SAO') === '1'; } catch {}
  card.classList.toggle('sa-open', open);
  card.innerHTML = `
    <button type="button" class="sa-head" aria-expanded="${open}" onclick="_toggleStockAnalysis()">
      <span class="sa-caret">▸</span><span class="sa-title">📊 종합 진단</span>
      <span class="sa-sum">${summary.total}개 · 매수 우호 ${summary.buy} · 매도 우호 ${summary.sell} · 중립 ${summary.neutral}</span>
    </button>
    <div class="sa-body">
      <div class="analysis-summary">${summary.total}개 항목 중 매수 우호 ${summary.buy} · 매도 우호 ${summary.sell} · 중립 ${summary.neutral} <span class="analysis-disclaimer">(참고용 · 투자 조언 아님)</span></div>
      <div class="analysis-items">${itemsHtml}</div>
      ${infoHtml ? `<div class="analysis-info">${infoHtml}</div>` : ''}
    </div>
  `;
}
function _toggleStockAnalysis() {
  const card = document.getElementById('stock-analysis-card');
  if (!card) return;
  const open = card.classList.toggle('sa-open');
  card.querySelector('.sa-head')?.setAttribute('aria-expanded', String(open));
  try { localStorage.setItem('SAO', open ? '1' : '0'); } catch {}
}

// ── 재무제표 (KR: 네이버 금융 / US: SEC EDGAR) ────────────────────────────────
function _fmtFinNum(v, unit) {
  if (v == null) return '—';
  const sign = v < 0 ? '-' : '';
  const abs  = Math.abs(v);
  if (unit === 'USD') {
    if (abs >= 1e9) return sign + '$' + (abs / 1e9).toFixed(2) + 'B';
    if (abs >= 1e6) return sign + '$' + (abs / 1e6).toFixed(1) + 'M';
    return sign + '$' + abs.toLocaleString('en-US');
  }
  if (unit === 'USD/주') return sign + '$' + abs.toFixed(2);
  if (unit === '억원') {
    if (abs >= 10000) return sign + (abs / 10000).toFixed(1) + '조원';
    return sign + Math.round(abs).toLocaleString('ko-KR') + '억원';
  }
  if (unit === '원') return sign + Math.round(abs).toLocaleString('ko-KR') + '원';
  if (unit === '%')  return sign + abs.toFixed(2) + '%';
  if (unit === '배')  return sign + abs.toFixed(2) + '배';
  return String(v);
}

function _renderFinancialsTable(card, data, mode) {
  const periods = mode === 'quarterly' ? data.quarterly_periods : data.annual_periods;
  const hasQuarterly = data.quarterly_periods && data.quarterly_periods.length > 0;

  const toggleHtml = hasQuarterly ? `
    <div class="fin-toggle">
      <button class="fin-toggle-btn ${mode === 'annual' ? 'active' : ''}" data-mode="annual">연간</button>
      <button class="fin-toggle-btn ${mode === 'quarterly' ? 'active' : ''}" data-mode="quarterly">분기</button>
    </div>` : '';

  const theadHtml = `<tr><th>항목</th>${periods.map(p => `<th>${p}</th>`).join('')}</tr>`;
  const tbodyHtml = data.rows.map(r => {
    const vals = mode === 'quarterly' ? r.quarterly : r.annual;
    return `<tr><th class="fin-row-label">${r.label}</th>${vals.map(v => `<td>${_fmtFinNum(v, r.unit)}</td>`).join('')}</tr>`;
  }).join('');

  card.innerHTML = `
    <div class="info-section-title">📑 재무제표 <span class="analysis-disclaimer">(${data.market === 'KR' ? '네이버 금융' : 'SEC EDGAR'})</span></div>
    ${toggleHtml}
    <div class="fin-table-wrap"><table class="fin-table">
      <thead>${theadHtml}</thead>
      <tbody>${tbodyHtml}</tbody>
    </table></div>
  `;
  // 표가 사이드바(260px)보다 넓어 최신 연도(맨 오른쪽)가 가려졌음 → 처음부터 최신 쪽이 보이게
  const wrap = card.querySelector('.fin-table-wrap');
  if (wrap) wrap.scrollLeft = wrap.scrollWidth;

  if (hasQuarterly) {
    card.querySelectorAll('.fin-toggle-btn').forEach(btn => {
      btn.onclick = () => _renderFinancialsTable(card, data, btn.dataset.mode);
    });
  }
}

async function renderFinancials(ticker) {
  const card = document.getElementById('financials-card');
  if (!card) return;
  card.style.display = '';
  card.innerHTML = `<div class="info-section-title">📑 재무제표</div><div class="analysis-loading">불러오는 중…</div>`;

  let data;
  try {
    data = await api(`/api/financials/${encTk(ticker)}`);
  } catch {
    card.style.display = 'none';
    return;
  }
  if (!data || data.error || !data.rows || !data.annual_periods || !data.annual_periods.length) {
    card.style.display = 'none';
    return;
  }
  _renderFinancialsTable(card, data, 'annual');
}

// ── 종목 정보 사이드바 ────────────────────────────────────────────────────────
function renderStockInfo(s) {
  const cls    = colorCls(s.change_pct || 0);
  const isKr   = _isKrStock(s.ticker || '');
  const fmtP   = v => isKr ? _fmtKrPrice(v) : fmt$(v);
  const fmtKrCap = v => v >= 1e12 ? (v/1e12).toFixed(1)+'조원' : v >= 1e8 ? Math.round(v/1e8)+'억원' : '—';
  const peStr  = s.pe  > 0 ? s.pe.toFixed(1) : '—';
  const epsStr = s.eps != null && s.eps !== 0
    ? (s.eps > 0 ? fmtP(s.eps) : `<span class="down">${fmtP(Math.abs(s.eps))}</span>`)
    : '—';
  const capStr = isKr
    ? (s.market_cap ? fmtKrCap(s.market_cap) : '—')
    : (s.market_cap ? fmtCap(s.market_cap) : '—');
  const hiPct  = s.week52_high && s.price
    ? ((s.price / s.week52_high - 1) * 100).toFixed(1) + '%'
    : '—';

  // 주요 지표(현재가·변동·등락률·거래량·시가총액)는 📋 일별 시세 창 맨 위로 옮김 (11-23)
  _dqInfo = { s, isKr, cls, capStr, peStr, epsStr, fmtP,
              sector: stockKind(s) !== 'stock' ? stockKind(s).toUpperCase() : s.sector ? (isKr ? s.sector : koSector(s.sector)) : '' };
  document.getElementById('stock-info-panel').innerHTML = `
    <div class="info-section-title">가치 평가</div>
    <div class="info-row">
      <span class="info-label">PER</span>
      <span class="info-val">${peStr}</span>
    </div>
    <div class="info-row">
      <span class="info-label">EPS</span>
      <span class="info-val">${epsStr}</span>
    </div>
    <div class="info-row">
      <span class="info-label">${isKr ? '업종' : '섹터'}</span>
      <span class="info-val info-sector-badge" style="font-size:11px">${stockKind(s) !== 'stock' ? stockKind(s).toUpperCase() : s.sector ? (isKr ? s.sector : koSector(s.sector)) : '—'}</span>
    </div>
    <div class="info-section-title" style="margin-top:4px">52주 범위</div>
    <div class="info-row">
      <span class="info-label">최고</span>
      <span class="info-val up">${s.week52_high ? fmtP(s.week52_high) : '—'}</span>
    </div>
    <div class="info-row">
      <span class="info-label">최저</span>
      <span class="info-val down">${s.week52_low ? fmtP(s.week52_low) : '—'}</span>
    </div>
    <div class="info-row">
      <span class="info-label">52주 최고 대비</span>
      <span class="info-val ${colorCls(s.price && s.week52_high ? s.price/s.week52_high*100-100 : 0)}">
        ${hiPct}
      </span>
    </div>
    ${isKr ? '<div id="kr-investor-section"></div>' : ''}
  `;
  if (isKr) _loadKrInvestor(s.ticker);
}

async function _loadKrInvestor(ticker) {
  const section = document.getElementById('kr-investor-section');
  if (!section) return;
  const code = ticker.replace(/\.(KS|KQ)$/, '');
  section.innerHTML = `<div class="info-section-title" style="margin-top:10px">수급 동향 (최근 5일)</div>
    <div style="color:var(--muted);font-size:11px;padding:4px 0">불러오는 중…</div>`;
  try {
    const rows = await api(`/api/kr-investor/${code}`);
    if (!rows || !rows.length) {
      section.innerHTML = `<div class="info-section-title" style="margin-top:10px">수급 동향</div>
        <div style="color:var(--muted);font-size:11px;padding:4px 0">정보 없음</div>`;
      return;
    }
    const fmtV = v => {
      if (!v) return '<span style="color:var(--muted)">—</span>';
      const abs = Math.abs(v).toLocaleString('ko-KR');
      return v >= 0
        ? `<span class="up">+${abs}</span>`
        : `<span class="down">-${abs}</span>`;
    };
    const header = `<div class="investor-row investor-header">
      <span>날짜</span><span>개인</span><span>외인</span><span>기관</span>
    </div>`;
    const body = rows.map(r => `
      <div class="investor-row">
        <span class="investor-date">${r.date.slice(5)}</span>
        ${fmtV(r.individual)}${fmtV(r.foreign)}${fmtV(r.institution)}
      </div>`).join('');
    section.innerHTML = `<div class="info-section-title" style="margin-top:10px">수급 동향 (최근 5일)</div>
      <div class="investor-table">${header}${body}</div>`;
  } catch {
    section.innerHTML = '';
  }
}

// 관련 뉴스 한 줄씩 — 한글 제목 우선(마우스를 올리면 원문), 미국 기사 중 종목 이름이 제목·요약에 없는 것(rel 0)은 흐리게 (11-24)
function _stockNewsItems(list) {
  return list.map(n => {
    const cls = n.sentiment === 'positive' ? 'up' : n.sentiment === 'negative' ? 'down' : '';
    const when = n.time || (n.timestamp ? new Date(n.timestamp * 1000).toLocaleString('ko-KR', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' }) : '');
    return `<div class="stock-news-item${n.rel === 0 ? ' low-rel' : ''}" onclick="window.open('${_escHtml(n.url)}','_blank')">
      <span class="stock-news-dot ${cls}"></span>
      <span class="stock-news-title"${n.title_ko ? ` title="${_escHtml(n.title)}"` : ''}>${_escHtml(n.title_ko || n.title || '')}${n.title_ko ? '<span class="nx-tr">번역</span>' : ''}</span>
      <div class="stock-news-meta">${_escHtml(n.source || '')} · ${_escHtml(when)}${n.rel === 0 ? ' · <span class="low-rel-tag">관련도 낮음</span>' : ''}</div>
    </div>`;
  }).join('');
}

// 📅 실적 (11-25, 미국) — 다음 발표일, EPS 예상, 최근 4분기 서프라이즈와 발표 뒤 주가 반응
async function _loadEarningsStock(ticker) {
  const sec = document.getElementById('earnings-section');
  if (!sec) return;
  let d = null;
  try { d = await api(`/api/earnings-stock/${encTk(ticker)}`); } catch {}
  if (_currentTicker && _currentTicker !== ticker) return;
  if (d && d.market === 'KR') { sec.innerHTML = _krEarningsHtml(d); return; }
  if (!d || (!d.next && !(d.history || []).length)) { sec.innerHTML = ''; return; }
  const pct = v => v == null ? '—' : `<span class="${v > 0 ? 'up' : v < 0 ? 'down' : ''}">${v > 0 ? '+' : ''}${(+v).toFixed(1)}%</span>`;
  const hourKo = h => h === 'amc' ? '장 후' : h === 'bmo' ? '장 전' : '';
  const n = d.next;
  const q = (d.quarterly || [])[0];
  const head = n ? `<div class="er-next${n.days <= 7 ? ' soon' : ''}">
      <b>${n.days === 0 ? '오늘' : 'D-' + n.days}</b> 다음 실적 ${n.date.slice(5).replace('-', '/')}${hourKo(n.hour) ? ' ' + hourKo(n.hour) : ''}
      ${n.eps_est != null ? `<small>예상 EPS $${(+n.eps_est).toFixed(2)}</small>` : ''}</div>` : '';
  const fc = q ? `<div class="er-fc">이번 분기(${_escHtml(q.period || '')}) 예상 EPS <b>$${q.mean}</b> <small>범위 $${q.low}~$${q.high} · ${q.n}명 · 최근 상향 ${q.up}·하향 ${q.down}</small></div>` : '';
  const sm = d.summary || {};
  const sum = sm.n ? `<div class="er-sum">최근 ${sm.n}번 중 <b>${sm.beats}번 예상 상회</b>${sm.avg_abs_move != null ? ` · 발표 뒤 평균 <b>±${sm.avg_abs_move}%</b> 움직임` : ''}</div>` : '';
  const rows = (d.history || []).slice(0, 4).map(r => `<tr><td>${r.date.slice(2).replace(/-/g, '.')}${hourKo(r.hour) ? ` <small>${hourKo(r.hour)}</small>` : ''}</td>
      <td class="num">$${r.eps}</td><td class="num">$${r.est ?? '—'}</td><td class="num">${pct(r.pct)}</td><td class="num">${pct(r.r1)}</td></tr>`).join('');
  sec.innerHTML = `<div class="info-section-title" style="margin-top:10px">📅 실적</div>${head}${fc}${sum}
    ${rows ? `<table class="er-tbl"><thead><tr><th>발표</th><th class="num">실제</th><th class="num">예상</th><th class="num">서프라이즈</th><th class="num" title="발표 전 종가 → 발표 다음 거래일 종가">주가 반응</th></tr></thead><tbody>${rows}</tbody></table>` : ''}
    <div class="er-note">Nasdaq·Finnhub · 주가 반응은 발표 전 종가→다음 거래일 종가</div>`;
}

// 📅 국내 실적·공시 (11-25, DART) — 최근 잠정실적(공시 뒤 주가 반응), 분기 실적 추이, 주요 공시, IR 일정
function _krEarningsHtml(d) {
  const pct = v => v == null ? '—' : `<span class="${v > 0 ? 'up' : v < 0 ? 'down' : ''}">${v > 0 ? '+' : ''}${(+v).toFixed(1)}%</span>`;
  const pre = (d.prelim || []).find(r => krHasNum(r.data));
  const preHtml = pre ? `<div class="er-next"><b>잠정실적</b> ${_escHtml(pre.data.period || '')} <small>${pre.day.slice(5).replace('-', '/')} 공시</small>
      <div class="dart-num">${krPrelimText(pre.data)}</div>${pre.r1 != null ? `<small>공시 뒤 주가 반응 ${pct(pre.r1)}${pre.r5 != null ? ` · 5일 ${pct(pre.r5)}` : ''}</small>` : ''}</div>` : '';
  const q = (d.quarterly || []).slice(-6);
  const qHtml = q.length ? `<table class="er-tbl"><thead><tr><th>분기</th><th class="num">매출</th><th class="num">영업이익</th><th class="num">이익률</th></tr></thead><tbody>${q.slice().reverse().map(x =>
      `<tr><td>${x.period.replace(' ', '.')}</td><td class="num">${krAmt(x.sales)}</td><td class="num ${x.op < 0 ? 'down' : ''}">${krAmt(x.op)}</td><td class="num">${x.sales && x.op != null ? (x.op / x.sales * 100).toFixed(1) + '%' : '—'}</td></tr>`).join('')}</tbody></table>` : '';
  const ds = (d.disclosures || []).slice(0, 6).map(r => dartRowHtml(r, false)).join('');
  const ir = d.ir && (d.ir.irDate || d.ir.title) ? `<div class="er-fc">📣 IR 일정 ${_escHtml(String(d.ir.irDate || '').slice(0, 10))} ${_escHtml(d.ir.title || '')}</div>` : '';
  if (!preHtml && !qHtml && !ds && !ir) return '';
  return `<div class="info-section-title" style="margin-top:10px">📅 실적·공시</div>${preHtml}${ir}${qHtml}
    ${ds ? `<div class="er-sub">주요 공시 (180일)</div>${ds}` : ''}
    <div class="er-note">DART(금융감독원) · 분기 실적은 정기보고서 연결 기준 · 호재·악재는 일반적 분류</div>`;
}

// 🧭 수급·내부자 (11-25, 미국) — 공매도 잔고·일별 공매도 비율(20일 평균 대비)·기관 보유·내부자 장내 매수/매도
async function _loadFlowStock(ticker) {
  const sec = document.getElementById('flow-section');
  if (!sec) return;
  if (_isKrStock(ticker)) return _loadKrFlow(ticker, sec);   // 국내: KIS 공매도·신용·투자자별 (11-26)
  let d = null;
  try { d = await api(`/api/flow-stock/${encTk(ticker)}`); } catch {}
  if (_currentTicker && _currentTicker !== ticker) return;
  if (!d) { sec.innerHTML = ''; return; }
  const n = v => v == null ? '—' : v >= 1e9 ? (v / 1e9).toFixed(2) + 'B' : v >= 1e6 ? (v / 1e6).toFixed(1) + 'M' : v >= 1e3 ? (v / 1e3).toFixed(0) + 'K' : String(v);
  const sg = v => v == null ? '' : `<span class="${v > 0 ? 'down' : v < 0 ? 'up' : ''}">${v > 0 ? '+' : ''}${v}%</span>`;   // 공매도 증가 = 빨강
  const si = (d.short_interest || [])[0];
  const sd = d.short_daily || {};
  const inst = d.institutional || {};
  const ins = d.insider || {};
  const cells = [];
  if (si) cells.push(`<div><small>공매도 잔고 (${si.date.slice(5).replace('-', '/')})</small><b>${n(si.interest)}주</b><small>${d.si_pct_out != null ? `발행 주식의 ${d.si_pct_out}% · ` : ''}2주 전 대비 ${sg(d.si_change)}</small></div>`);
  if (si) cells.push(`<div><small>숏 커버 일수</small><b class="${si.dtc >= 5 ? 'down' : ''}">${si.dtc}일</b><small>잔고 ÷ 하루 평균 거래량</small></div>`);
  if (sd.ratio != null) cells.push(`<div><small>오늘 공매도 비율 (FINRA)</small><b class="${sd.x >= 1.3 ? 'down' : ''}">${sd.ratio}%</b><small>${sd.avg20 != null ? `20일 평균 ${sd.avg20}% · <b>${sd.x}배</b>` : `기록 ${sd.n}일째 (20일 쌓이면 비교)`}</small></div>`);
  if (inst.pct != null) cells.push(`<div><small>기관 보유 (13F)</small><b>${inst.pct}%</b><small>늘린 곳 ${(inst.increased || {}).holders ?? '—'} · 줄인 곳 ${(inst.decreased || {}).holders ?? '—'}</small></div>`);
  const insHtml = (ins.buys || ins.sells) ? `<div class="flow-ins${ins.cluster ? ' hot' : ''}">👤 내부자 90일: 장내 매수 <b class="up">${ins.buys}건</b>${ins.buy_value ? ` ($${n(ins.buy_value)})` : ''} · 장내 매도 <b class="down">${ins.sells}건</b>${ins.sell_value ? ` ($${n(ins.sell_value)})` : ''}
      ${ins.cluster ? '<div class="flow-cluster">⚡ 최근 30일 임원 여러 명이 장내 매수</div>' : ''}</div>
      ${(ins.recent || []).slice(0, 4).map(x => `<div class="flow-ins-row"><span class="${x.code === 'P' ? 'up' : 'down'}">${x.code === 'P' ? '매수' : '매도'}</span> ${_escHtml((x.name || '').slice(0, 22))} · ${n(Math.abs(x.change || 0))}주${x.price ? ` @ $${x.price}` : ''} <small>${(x.date || '').slice(5).replace('-', '/')}</small></div>`).join('')}` : '';
  if (!cells.length && !insHtml) { sec.innerHTML = ''; return; }
  sec.innerHTML = `<div class="info-section-title" style="margin-top:10px">🧭 수급·내부자</div>
    <div class="br-summary flow-grid">${cells.join('')}</div>${insHtml}
    <div class="er-note">공매도 잔고·기관: Nasdaq(2주·분기마다) · 일별 공매도: FINRA(시장조성 포함이라 평소 대비로 봄) · 내부자: Finnhub(SEC Form 4) — 공매도 증가(주가에 부담)는 파랑</div>`;
}

// 🧭 국내 수급 (11-26, 한국투자증권 KIS) — 공매도 비율(20일 평균 대비)·신용 융자 잔고(빚내서 산 주식)·투자자별 순매수 합계
async function _loadKrFlow(ticker, sec) {
  let d = null;
  try { d = await api(`/api/kr-short/${encodeURIComponent(ticker)}`); } catch {}
  if (_currentTicker && _currentTicker !== ticker) return;
  if (!d || (!d.short && !d.credit && !d.investor)) { sec.innerHTML = ''; return; }
  const md = s => (s || '').slice(5).replace('-', '/');
  const man = v => { const a = Math.abs(v); return a >= 1e4 ? (a / 1e4).toLocaleString('ko-KR', { maximumFractionDigits: a >= 1e6 ? 0 : 1 }) + '만' : a.toLocaleString('ko-KR'); };
  const sgn = v => v == null ? '—' : `<span class="${v > 0 ? 'up' : v < 0 ? 'down' : ''}">${v > 0 ? '+' : v < 0 ? '−' : ''}${man(v)}</span>`;
  const bars = (vals, hiLast) => { const mx = Math.max(...vals), mn = hiLast === 'rel' ? Math.min(...vals) * 0.9 : 0;
    return `<div class="kf-bars">${vals.map((v, i) => `<i style="height:${Math.max(3, (v - mn) / ((mx - mn) || 1) * 100)}%"${i === vals.length - 1 ? ' class="on"' : ''}></i>`).join('')}</div>`; };
  const blocks = [];
  const sh = d.short;
  if (sh) {
    const x = sh.x, word = x == null ? '' : x >= 2 ? '훨씬 많음' : x >= 1.2 ? '조금 많음' : x <= 0.8 ? '적음' : '비슷함';
    blocks.push(`<div class="kf-box"><small>공매도 비율 (${md(sh.day)}, 그날 거래량 중)</small>
      <div class="kf-big"><b class="${x >= 2 ? 'down' : ''}">${sh.ratio}%</b>${sh.avg20 != null ? `<span class="kf-chip">20일 평균 ${sh.avg20}% · ${x}배</span>` : ''}</div>
      ${bars(sh.hist.map(h => h[1]))}<div class="kf-axis"><span>${md(sh.hist[0][0])}</span><span>${md(sh.day)}</span></div>
      ${word ? `<div class="kf-note">평소보다 <b>${word}</b> · 2배 이상이면 하락에 거는 물량이 몰린다는 신호</div>` : ''}</div>`);
  }
  const cr = d.credit;
  if (cr) {
    blocks.push(`<div class="kf-box"><small>신용 융자 잔고 (${md(cr.day)}, 빚내서 산 주식)</small>
      <div class="kf-big"><b>${man(cr.remain)}주</b>${cr.rate != null ? `<span class="kf-chip">상장주식의 ${cr.rate}%</span>` : ''}</div>
      ${bars(cr.hist.map(h => h[1]), 'rel')}<div class="kf-axis"><span>${md(cr.since)}</span><span>${md(cr.day)}</span></div>
      ${cr.chg != null ? `<div class="kf-note">${md(cr.since)}보다 <b>${cr.chg > 0 ? '+' : ''}${cr.chg}%</b> — ${cr.chg >= 10 ? '빚내서 산 물량이 늘어 급락 때 반대매매가 나올 수 있음' : cr.chg <= -10 ? '빚내서 산 물량이 줄어 반대매매 부담이 작아짐' : '큰 변화 없음'}</div>` : ''}</div>`);
  }
  const iv = d.investor;
  const invHtml = iv ? `<table class="er-tbl kf-inv"><thead><tr><th>순매수 (주)</th><th class="num">${md(iv.day)}</th><th class="num">5일</th><th class="num">20일</th></tr></thead><tbody>
      ${[['개인', 'ind', 'inv-i'], ['외국인', 'frg', 'inv-f'], ['기관', 'inst', 'inv-o']].map(([n, k, c]) =>
        `<tr><td class="${c}">${n}</td><td class="num">${sgn(iv.d1[k])}</td><td class="num">${sgn(iv.d5[k])}</td><td class="num">${sgn(iv.d20[k])}</td></tr>`).join('')}
    </tbody></table>` : '';
  sec.innerHTML = `<div class="info-section-title" style="margin-top:10px">🧭 수급·공매도·신용</div>
    <div class="kf-grid">${blocks.join('')}</div>${invHtml}
    <div class="er-note">한국투자증권 Open API · 6시간마다 갱신 · 신용잔고는 결제일 기준이라 2거래일 늦음</div>`;
}

// 🏦 증권사 리포트 (11-24) — 최근 180일 이 종목 글 + 요약(증권사별 최근 목표가 평균·현재가 대비 상승 여력·의견)
async function _loadBrokerResearch(ticker, all) {
  const sec = document.getElementById('broker-research-section');
  if (!sec) return;
  let d = null;
  try { d = await api(`/api/broker-research/${encTk(ticker)}?days=180`); } catch {}
  if (_currentTicker && _currentTicker !== ticker) return;
  const posts = (d && d.posts) || [], sm = (d && d.summary) || {}, an = (d && d.analyst) || {};
  const title = `<div class="info-section-title" style="margin-top:10px">🏦 증권사 리포트 <small class="stock-news-cnt">180일 ${posts.length}건</small></div>`;
  // 미국: Nasdaq 애널리스트 컨센서스 — 목표가 범위(최저~최고, 현재가·평균 위치)와 매수/보유/매도 분포
  let usBlock = '';
  if (an.target) {
    const p = sm.price, lo = an.low, hi = an.high, pos = v => hi > lo ? Math.max(0, Math.min(100, (v - lo) / (hi - lo) * 100)) : 50;
    const tot = (an.buy || 0) + (an.hold || 0) + (an.sell || 0) || 1;
    const upv = p ? ((an.target / p - 1) * 100) : null;
    usBlock = `<div class="br-summary">
        <div><small>목표가 평균 (애널리스트 ${tot}명)</small><b>$${an.target}</b></div>
        <div><small>현재가 대비</small><b class="${upv > 0 ? 'up' : 'down'}">${upv == null ? '—' : (upv > 0 ? '+' : '') + upv.toFixed(1) + '%'}</b></div>
        <div><small>의견</small><b>${_escHtml(an.rating || '')}</b></div>
      </div>
      <div class="an-range" title="목표가 범위 — 막대 = 최저~최고, | = 평균, ● = 현재가">
        <span>$${lo}</span><div class="an-bar"><i class="an-mean" style="left:${pos(an.target)}%"></i>${p ? `<i class="an-now" style="left:${pos(p)}%"></i>` : ''}</div><span>$${hi}</span>
      </div>
      <div class="an-dist"><i class="b" style="width:${an.buy / tot * 100}%"></i><i class="h" style="width:${an.hold / tot * 100}%"></i><i class="s" style="width:${an.sell / tot * 100}%"></i></div>
      <div class="an-leg">매수 ${an.buy} · 보유 ${an.hold} · 매도 ${an.sell} <small>(Nasdaq)</small></div>`;
  }
  if (!posts.length) { sec.innerHTML = title + usBlock + '<div style="color:var(--muted);font-size:11px;padding:4px 0 8px">최근 국내 증권사 리포트가 없어요 (텔레그램·네이버·한경, 11/24부터 수집)</div>'; return; }
  const fmtT = v => sm.cur === 'USD' ? `$${v.toLocaleString('en-US', { maximumFractionDigits: 2 })}` : `${Math.round(v).toLocaleString()}원`;
  const ops = Object.entries(sm.opinions || {}).map(([k, n]) => `${({ buy: '매수', hold: '중립', sell: '매도' })[k]} ${n}`).join(' · ');
  const summary = sm.target_mean ? `<div class="br-summary">
      <div><small>목표가 평균 (증권사 ${sm.brokers}곳 최근)</small><b>${fmtT(sm.target_mean)}</b></div>
      <div><small>현재가 대비</small><b class="${sm.upside > 0 ? 'up' : sm.upside < 0 ? 'down' : ''}">${sm.upside > 0 ? '+' : ''}${sm.upside}%</b></div>
      ${ops ? `<div><small>의견</small><b>${ops}</b></div>` : ''}
    </div>` : '';
  const shown = all ? posts : posts.slice(0, 5);
  sec.innerHTML = title + (usBlock || summary) + shown.map(p => brItemHtml(p, true)).join('') +
    (posts.length > 5 && !all ? `<button type="button" class="stock-news-more" onclick="_loadBrokerResearch('${_escHtml(ticker)}', true)">리포트 ${posts.length}건 모두 보기</button>` : '');
}

// 쌓아 둔 이 종목 뉴스 30일치 (11-24 — 뉴스 기록은 11-24부터)
async function _loadStockNewsArchive(ticker) {
  const section = document.getElementById('stock-news-section');
  if (!section) return;
  const btn = section.querySelector('.stock-news-more');
  if (btn) { btn.disabled = true; btn.textContent = '불러오는 중…'; }
  let list = [];
  try { list = await api(`/api/stock-news-archive/${encTk(ticker)}?days=30`); } catch {}
  if (_currentTicker && _currentTicker !== ticker) return;
  section.innerHTML = `<div class="info-section-title" style="margin-top:10px">관련 뉴스 · 지난 30일 <small class="stock-news-cnt">${list.length}건</small></div>` +
    (list.length ? `<div class="stock-news-scroll">${_stockNewsItems(list)}</div>`
      : '<div style="color:var(--muted);font-size:11px;padding:4px 0">아직 쌓인 뉴스가 없어요 (11/24부터 기록)</div>') +
    `<button type="button" class="stock-news-more" onclick="_loadStockNews('${_escHtml(ticker)}')">최신 뉴스로 돌아가기</button>`;
}

async function _loadStockNews(ticker) {
  const section = document.getElementById('stock-news-section');
  if (!section) return;
  section.innerHTML = `<div class="info-section-title" style="margin-top:10px">관련 뉴스</div>
    <div style="color:var(--muted);font-size:11px;padding:4px 0">불러오는 중…</div>`;
  try {
    const url = _isKrStock(ticker)
      ? `/api/kr-news/${encodeURIComponent(ticker)}`
      : `/api/stock-news/${encTk(ticker)}`;
    const news = await api(url);
    if (!news || !news.length) {
      section.innerHTML = `<div class="info-section-title" style="margin-top:10px">관련 뉴스</div>
        <div style="color:var(--muted);font-size:11px;padding:4px 0">최근 뉴스가 없습니다</div>`;
      return;
    }
    if (_currentTicker && _currentTicker !== ticker) return;
    section.innerHTML = `<div class="info-section-title" style="margin-top:10px">관련 뉴스</div>${_stockNewsItems(news.slice(0, 8))}` +
      `<button type="button" class="stock-news-more" onclick="_loadStockNewsArchive('${_escHtml(ticker)}')">지난 30일 뉴스 보기</button>`;
  } catch {
    section.innerHTML = '';
  }
}

// ── 📊 실시간 수급 (11-28, 사용자 "거래할 때 외국인·기관·프로그램을 실시간으로, 차트 창 밑에" → "그래프가 실시간으로, 매수인지 매도인지 보이게") ──
// 국내 종목 차트 아래 패널. 웹소켓 서버(집 서버)는 체결마다 flow_tick으로 점이 이어지고, 아니면 3초마다 /api/kr-flow.
// 외국인·기관은 거래소 가집계(장중 5번)라 'N차 HH:MM 기준'을 같이 적는다. 그래프: 누적 순매수(억) + 1분 막대(빨강 매수 우세·파랑 매도 우세) + 주가.
let _kfCode = null, _kfTimer = null, _kfChart = null, _kfAmt = null, _kfPx = null, _kfBar = null, _kfSeq = 0;
let _kfSer = [], _kfRt = false, _kfLastFetch = 0, _kfLive = false;
let _kfChart2 = null, _kfFr = null, _kfEf = null, _kfEi = null, _kfTab = 'prog';
const _KF_FOLD = 'stockview_kf_fold', _KF_TAB = 'stockview_kf_tab';
const _KF_BLUE = 'rgba(49,130,246,';

function _kfFmtQty(v) {
  if (v == null) return '—';
  const a = Math.abs(v), s = v > 0 ? '+' : v < 0 ? '−' : '';
  return a >= 10000 ? `${s}${(a / 10000).toFixed(1)}만주` : `${s}${a.toLocaleString('ko-KR')}주`;
}
function _kfFmtEok(eok, sign = true) {
  if (eok == null) return '—';
  const a = Math.abs(eok), s = !sign ? '' : eok > 0 ? '+' : eok < 0 ? '−' : '';
  return `${s}${a >= 100 ? Math.round(a).toLocaleString('ko-KR') : a.toFixed(a >= 10 ? 0 : 1)}억`;
}
const _kfCls = v => (v > 0 ? 'up' : v < 0 ? 'down' : '');
const _kfSide = v => (v > 0 ? '<span class="kf-side up">매수</span>' : v < 0 ? '<span class="kf-side down">매도</span>' : '');
const _kfHm = h => (h ? `${h.slice(0, 2)}:${h.slice(2, 4)}` : '');
const _kfT = h => Date.UTC(2000, 0, 1, +h.slice(0, 2), +h.slice(2, 4), +(h.slice(4, 6) || 0)) / 1000;

function _kfEnsureChart() {
  if (_kfChart) return;
  const el = document.getElementById('kf-chart');
  const cs = getComputedStyle(document.documentElement);
  const bg = cs.getPropertyValue('--bg-card').trim() || '#161b22';
  const fg = cs.getPropertyValue('--muted').trim() || '#8b949e';
  const bd = cs.getPropertyValue('--border').trim() || '#30363d';
  _kfChart = LightweightCharts.createChart(el, {
    width: el.clientWidth || 600, height: 120,
    layout: { background: { type: 'solid', color: bg }, textColor: fg, fontSize: 10 },
    grid: { vertLines: { visible: false }, horzLines: { color: bd } },
    leftPriceScale: { visible: true, borderColor: bd, scaleMargins: { top: 0.08, bottom: 0.3 } },
    rightPriceScale: { visible: true, borderColor: bd, scaleMargins: { top: 0.08, bottom: 0.3 } },
    timeScale: { borderColor: bd, timeVisible: true, secondsVisible: false, rightOffset: 2 },
    handleScroll: false, handleScale: false,
  });
  const eok = { type: 'custom', formatter: v => _kfFmtEok(v) };
  _kfBar = _kfChart.addHistogramSeries({ priceScaleId: 'kfbar', priceFormat: eok, priceLineVisible: false, lastValueVisible: false });
  _kfChart.priceScale('kfbar').applyOptions({ scaleMargins: { top: 0.75, bottom: 0 } });
  _kfAmt = _kfChart.addBaselineSeries({
    priceScaleId: 'left', baseValue: { type: 'price', price: 0 }, lineWidth: 2,
    topLineColor: cUp(1), topFillColor1: cUp(0.22), topFillColor2: cUp(0.03),
    bottomLineColor: _KF_BLUE + '1)', bottomFillColor1: _KF_BLUE + '0.03)', bottomFillColor2: _KF_BLUE + '0.22)',
    priceFormat: eok, priceLineVisible: false,
  });
  _kfPx = _kfChart.addLineSeries({ priceScaleId: 'right', color: '#8b949e', lineWidth: 1, lineStyle: 2, priceLineVisible: false,
    priceFormat: { type: 'custom', formatter: v => Math.round(v).toLocaleString('ko-KR') } });
  new ResizeObserver(() => { if (_kfChart && el.clientWidth) _kfChart.resize(el.clientWidth, 120); }).observe(el);
}

// 1분 막대: 그 1분 동안 누적 순매수(억)가 얼마나 늘었나/줄었나
function _kfBars(ser) {
  const out = [];
  let prevEnd = null, cur = null;
  for (const r of ser) {
    const m = r[0].slice(0, 4), v = r[3] / 1e8;
    if (!cur || cur.m !== m) {
      if (cur) { out.push(cur); prevEnd = cur.end; }
      cur = { m, start: prevEnd ?? v, end: v };
    } else cur.end = v;
  }
  if (cur) out.push(cur);
  return out.map(b => { const d = b.end - b.start;
    return { time: _kfT(b.m + '00'), value: d, color: d > 0 ? cUp(0.85) : d < 0 ? _KF_BLUE + '0.85)' : 'rgba(139,148,158,0.4)' }; });
}

// 매수·매도 비율 막대 (fmt: 값 → 글자)
function _kfRatioHtml(buy, sell, fmt) {
  if (!Number.isFinite(buy) && !Number.isFinite(sell)) return '<div class="kf-s">매수·매도 나눔 기록 없음</div>';   // 11-28 NaN억 표시 고침
  buy = Number.isFinite(buy) ? buy : 0; sell = Number.isFinite(sell) ? sell : 0;
  const tot = (buy || 0) + (sell || 0), bp = tot ? Math.round(buy / tot * 100) : 50;
  return `<div class="kf-ratio" title="매수 ${fmt(buy)} · 매도 ${fmt(sell)}">
      <span class="kf-rb" style="width:${bp}%"></span><span class="kf-rs" style="width:${100 - bp}%"></span></div>
    <div class="kf-rl"><span class="up">매수 ${fmt(buy)} (${bp}%)</span><span class="down">매도 ${fmt(sell)} (${100 - bp}%)</span></div>`;
}
const _kfLead = v => (v > 0 ? '<b class="up">순매수 우위 ▲</b>' : v < 0 ? '<b class="down">순매도 우위 ▼</b>' : '<b>매수·매도 같음</b>');
const _kfMan = v => { const a = Math.abs(v || 0); return a >= 10000 ? `${(a / 10000).toFixed(1)}만` : a.toLocaleString('ko-KR'); };

function _kfEnsureChart2() {
  if (_kfChart2) return;
  const el = document.getElementById('kf-chart2');
  const cs = getComputedStyle(document.documentElement);
  const bg = cs.getPropertyValue('--bg-card').trim() || '#161b22';
  const fg = cs.getPropertyValue('--muted').trim() || '#8b949e';
  const bd = cs.getPropertyValue('--border').trim() || '#30363d';
  _kfChart2 = LightweightCharts.createChart(el, {
    width: el.clientWidth || 600, height: 120,
    layout: { background: { type: 'solid', color: bg }, textColor: fg, fontSize: 10 },
    grid: { vertLines: { visible: false }, horzLines: { color: bd } },
    rightPriceScale: { borderColor: bd, scaleMargins: { top: 0.1, bottom: 0.1 } },
    timeScale: { borderColor: bd, timeVisible: true, secondsVisible: false, rightOffset: 2 },
    handleScroll: false, handleScale: false,
  });
  const man = { type: 'custom', formatter: v => `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(Math.abs(v) >= 100 ? 0 : 1)}만` };
  _kfFr = _kfChart2.addLineSeries({ color: '#e3b341', lineWidth: 2, priceFormat: man, priceLineVisible: false });
  _kfEf = _kfChart2.addLineSeries({ color: cUp(0.9), lineWidth: 1, lineType: 1, pointMarkersVisible: true, priceFormat: man, priceLineVisible: false, lastValueVisible: false });
  _kfEi = _kfChart2.addLineSeries({ color: '#a371f7', lineWidth: 1, lineType: 1, pointMarkersVisible: true, priceFormat: man, priceLineVisible: false, lastValueVisible: false });
  _kfFr.createPriceLine({ price: 0, color: bd, lineWidth: 1, lineStyle: 2, axisLabelVisible: false });
  new ResizeObserver(() => { if (_kfChart2 && el.clientWidth) _kfChart2.resize(el.clientWidth, 120); }).observe(el);
}

// 외국인·기관 그래프: 외국계 창구(실시간 선) + 가집계(계단, 09:00 0에서 시작해 지금 시각까지 이어 그림)
function _kfRenderInv(fser, est, endH) {
  _kfEnsureChart2();
  _kfFr.setData(fser.map(r => ({ time: _kfT(r[0]), value: r[1] / 1e4 })));
  const step = key => {
    if (!est.length) return [];
    const pts = [{ time: _kfT('090000'), value: 0 }, ...est.map(e => ({ time: _kfT(e.at.replace(':', '') + '00'), value: e[key] / 1e4 }))];
    const lastT = pts[pts.length - 1].time, endT = endH ? _kfT(endH) : 0;
    if (endT > lastT) pts.push({ time: endT, value: pts[pts.length - 1].value });
    return pts;
  };
  _kfEf.setData(step('foreign'));
  _kfEi.setData(step('inst'));
  _kfChart2.timeScale().fitContent();
}

function _kfProgramCell(r) {
  if (!r) return `<div class="kf-cell"><div class="kf-k">프로그램</div><div class="kf-v">—</div><div class="kf-s">아직 체결 없음</div></div>`;
  const [, , q, amt, buy, sell] = r;
  return `<div class="kf-cell kf-prog"><div class="kf-k">프로그램<small>실시간</small> ${_kfLead(amt)}</div>
    <div class="kf-v ${_kfCls(q)}">${_kfFmtQty(q)} <span class="kf-amt ${_kfCls(amt)}">${_kfFmtEok(amt / 1e8)}</span></div>
    ${_kfRatioHtml(buy, sell, v => _kfFmtEok(v / 1e8, false))}</div>`;
}

function _kfRenderProgram() {
  const el = document.getElementById('kf-prog-slot');
  if (el) el.innerHTML = _kfProgramCell(_kfSer[_kfSer.length - 1]);
  const last = _kfSer[_kfSer.length - 1];
  document.getElementById('kf-upd').innerHTML = !_kfLive ? '장 시작 전·휴일 — 전 거래일 마지막 기록'
    : `${_kfRt ? '<span class="kf-live">● 실시간</span> 체결마다' : '3초마다 갱신'}${last ? ` · ${_kfHm(last[0])}:${last[0].slice(4, 6)} 체결까지` : ''}`;
}

function _kfRender(d) {
  const nums = document.getElementById('kf-nums');
  const note = document.getElementById('kf-note');
  if (d.error) { nums.innerHTML = `<div class="kf-muted">${_escHtml(d.error)}</div>`; note.textContent = ''; return; }
  _kfRt = !!d.rt; _kfLive = !!d.live;
  // 실시간으로 받은 점이 조회보다 새로우면 유지
  const ser = d.series || [], tail = _kfSer.filter(r => ser.length && r[0] > ser[ser.length - 1][0]);
  _kfSer = ser.concat(tail);
  const est = d.est || [], e = est[est.length - 1], mk = d.market || {};
  const estTxt = v => (e ? `가집계 ${e.n}차 ${e.at}: ${_kfSide(v)}<b class="${_kfCls(v)}">${_kfFmtQty(v)}</b>`
    : (d.live ? '가집계 아직 없음 (첫 집계 09:30)' : '가집계 없음'));
  const f = d.foreign;
  // 확정 매수·매도 (장 마감 뒤 KIS 값): 오늘 것이 나왔으면 칸의 주인공으로, 아니면 아래에 전일(최근 거래일) 막대
  const conf = d.confirmed || {}, ct = conf.today, cp = conf.prev;
  const md = day => (day ? `${day.slice(5, 7)}-${day.slice(8, 10)}` : '');
  const confSub = (r, key) => !r ? '' : `<div class="kf-sub"><div class="kf-k">${d.live ? '전일' : '최근 거래일'}(${md(r.day)}) 확정</div>
      ${_kfRatioHtml(r[key].buy, r[key].sell, _kfMan)}
      <div class="kf-s">${r[key].net >= 0 ? '순매수' : '순매도'} <b class="${_kfCls(r[key].net)}">${_kfFmtQty(r[key].net)}</b> <span class="${_kfCls(r[key].net_amt)}">${_kfFmtEok(r[key].net_amt / 1e8)}</span></div></div>`;
  const confMain = (label, r, key, cmp) => `<div class="kf-cell${key === 'frg' ? ' kf-frgn' : ''}"><div class="kf-k">${label}<small>오늘(${md(r.day)}) 확정</small> ${_kfLead(r[key].net)}</div>
      <div class="kf-v ${_kfCls(r[key].net)}">${_kfFmtQty(r[key].net)} <span class="kf-amt ${_kfCls(r[key].net_amt)}">${_kfFmtEok(r[key].net_amt / 1e8)}</span></div>
      ${_kfRatioHtml(r[key].buy, r[key].sell, _kfMan)}
      <div class="kf-s">${cmp}</div></div>`;
  const frgnCell = ct ? confMain('외국인', ct, 'frg', `비교: 외국계 창구 ${f ? _kfFmtQty(f.net) : '—'}${e ? ` · 가집계 ${e.n}차 ${_kfFmtQty(e.foreign)}` : ''}`)
    : `<div class="kf-cell kf-frgn"><div class="kf-k">외국인<small title="외국계 증권사 창구 순매수 — 외국인이 국내 증권사로 낸 주문은 안 잡혀요">외국계 창구 · 실시간</small> ${f ? _kfLead(f.net) : ''}</div>
      <div class="kf-v ${_kfCls(f && f.net)}">${f ? _kfFmtQty(f.net) : '—'}</div>
      ${f ? _kfRatioHtml(f.buy, f.sell, _kfMan) : ''}
      <div class="kf-s">${estTxt(e && e.foreign)}</div>${confSub(cp, 'frg')}</div>`;
  const instCell = ct ? confMain('기관', ct, 'inst', e ? `비교: 가집계 ${e.n}차 ${_kfFmtQty(e.inst)}` : '')
    : `<div class="kf-cell"><div class="kf-k">기관<small>가집계</small></div>
      <div class="kf-v ${_kfCls(e && e.inst)}">${e ? `${_kfSide(e.inst)}${_kfFmtQty(e.inst)}` : '—'}</div>
      <div class="kf-s">${e ? `${e.n}차 ${e.at} 기준 (하루 5번)` : (d.live ? '아직 없음 (첫 집계 09:30)' : '집계 없음')}</div>
      <div class="kf-s kf-why">실시간 매수·매도는 거래소가 장중에 공개하지 않아 전일 확정을 보여 줘요</div>${confSub(cp, 'inst')}</div>`;
  const mkLine = (nm, r) => `<div><span class="kf-s">${nm}</span> ${r ? _kfSide(r[1]) : ''}<b class="${_kfCls(r && r[1])}">${r ? _kfFmtEok(r[1]) : '—'}</b></div>`;
  nums.innerHTML = `<div id="kf-prog-slot"></div>
    ${frgnCell}
    ${instCell}
    <div class="kf-cell"><div class="kf-k">시장 프로그램</div>${mkLine('코스피', mk.K)}${mkLine('코스닥', mk.Q)}</div>`;
  _kfRenderProgram();
  _kfEnsureChart();
  _kfAmt.setData(_kfSer.map(r => ({ time: _kfT(r[0]), value: r[3] / 1e8 })));
  _kfPx.setData(_kfSer.map(r => ({ time: _kfT(r[0]), value: r[1] })));
  _kfBar.setData(_kfBars(_kfSer));
  _kfChart.timeScale().fitContent();
  const fser = d.fseries || [];
  _kfRenderInv(fser, est, d.live ? (fser.length ? fser[fser.length - 1][0] : (_kfSer.length ? _kfSer[_kfSer.length - 1][0] : '')) : '');
  note.textContent = !_kfSer.length ? '프로그램 체결 기록이 아직 없어요'
    : (d.live && _kfSer[0][0] > '090500') ? `그래프는 ${_kfHm(_kfSer[0][0])}부터 — 서버가 이 종목을 처음 조회한 뒤부터 모아요 (증권사는 최근 30건만 줌)`
    : (!d.live ? '전 거래일 마지막 30건' : '');
}

// 웹소켓 체결 한 건 → 그래프 끝에 이어 붙이기
function _kfOnTick(msg) {
  if (!msg || msg.code !== _kfCode || !_kfChart || !msg.pt) return;
  const r = msg.pt, last = _kfSer[_kfSer.length - 1];
  if (last && r[0] < last[0]) return;
  if (last && r[0] === last[0]) _kfSer[_kfSer.length - 1] = r; else _kfSer.push(r);
  _kfRt = true;
  const t = _kfT(r[0]);
  _kfAmt.update({ time: t, value: r[3] / 1e8 });
  _kfPx.update({ time: t, value: r[1] });
  const m = r[0].slice(0, 4);                                   // 이번 1분 막대만 다시 계산
  let i = _kfSer.length - 1;
  while (i >= 0 && _kfSer[i][0].slice(0, 4) === m) i--;
  const d = r[3] / 1e8 - _kfSer[i >= 0 ? i : i + 1][3] / 1e8;
  _kfBar.update({ time: _kfT(m + '00'), value: d, color: d > 0 ? cUp(0.85) : d < 0 ? _KF_BLUE + '0.85)' : 'rgba(139,148,158,0.4)' });
  _kfRenderProgram();
}

async function _kfTick(force) {
  if (!_kfCode) return;
  if (!force && (_currentView !== 'chart' || document.hidden)) return;
  const sock = window._rtSocket;
  if (sock && sock.connected) sock.emit('flow_watch', { code: _kfCode });   // 웹소켓 서버: 이 종목 실시간 구독 유지
  if (!force && _kfRt && Date.now() - _kfLastFetch < 15000) return;          // 실시간이 들어오면 조회는 15초마다 보정만
  if (!force && !_kfLive && Date.now() - _kfLastFetch < 60000) return;       // 장 밖엔 1분마다
  _kfLastFetch = Date.now();
  const seq = ++_kfSeq, code = _kfCode;
  try {
    const d = await api(`/api/kr-flow/${code}`);
    if (seq !== _kfSeq || code !== _kfCode) return;
    _kfRender(d || { error: '수급을 못 받았어요' });
  } catch { /* 다음에 다시 */ }
}

function flowOnChart(ticker) {
  const box = document.getElementById('kr-flow');
  if (!box) return;
  const m = /^(\d[0-9A-Z]{5})(\.(KS|KQ))?$/.exec(String(ticker || '').toUpperCase());
  const code = m ? m[1] : null;
  if (code === _kfCode && !box.hidden) return;
  _kfCode = code; _kfSer = []; _kfRt = false; _kfLive = false;
  clearInterval(_kfTimer); _kfTimer = null;
  box.hidden = !code;
  if (!code) { if (typeof _resizeChartPanels === 'function') _resizeChartPanels(); return; }
  document.getElementById('kf-nums').innerHTML = '<div class="kf-muted">불러오는 중…</div>';
  document.getElementById('kf-note').textContent = '';
  document.getElementById('kf-upd').textContent = '';
  if (_kfAmt) { _kfAmt.setData([]); _kfPx.setData([]); _kfBar.setData([]); }
  if (_kfFr) { _kfFr.setData([]); _kfEf.setData([]); _kfEi.setData([]); }
  _kfTick(true);
  _kfTimer = setInterval(() => _kfTick(false), 3000);
  setTimeout(() => { if (typeof _resizeChartPanels === 'function') _resizeChartPanels(); }, 0);
}

document.addEventListener('DOMContentLoaded', () => {
  const btn = document.getElementById('kf-fold');
  if (!btn) return;
  const apply = fold => {
    document.getElementById('kf-graphs').hidden = fold;   // 11-28: 숫자 칸·비율막대는 늘 보이고 그래프만 접힘
    btn.textContent = fold ? '그래프 펴기 ▾' : '그래프 접기 ▴';
    btn.setAttribute('aria-expanded', String(!fold));
    if (typeof _resizeChartPanels === 'function') _resizeChartPanels();
  };
  let fold = true;
  try { fold = localStorage.getItem(_KF_FOLD) !== '0'; } catch { /* 없으면 그래프 접힘 */ }
  apply(fold);
  btn.addEventListener('click', () => {
    fold = !fold;
    try { localStorage.setItem(_KF_FOLD, fold ? '1' : '0'); } catch { /* 저장 못 해도 동작 */ }
    apply(fold);
  });
  // 소켓은 main.js가 DOMContentLoaded에서 만든다 → 조금 뒤 붙임
  const setTab = tab => {
    _kfTab = tab === 'inv' ? 'inv' : 'prog';
    document.querySelectorAll('#kr-flow .kf-tabs button').forEach(b => b.setAttribute('aria-selected', String(b.dataset.kf === _kfTab)));
    document.querySelectorAll('#kr-flow .kf-legend, #kr-flow .kf-chart').forEach(x => { x.hidden = x.dataset.kf !== _kfTab; });
  };
  try { setTab(localStorage.getItem(_KF_TAB) || 'prog'); } catch { setTab('prog'); }
  document.querySelectorAll('#kr-flow .kf-tabs button').forEach(b => b.addEventListener('click', () => {
    setTab(b.dataset.kf);
    try { localStorage.setItem(_KF_TAB, _kfTab); } catch { /* 저장 못 해도 동작 */ }
  }));
  let tries = 0;
  const hook = () => { if (window._rtSocket) window._rtSocket.on('flow_tick', _kfOnTick); else if (++tries < 40) setTimeout(hook, 500); };
  setTimeout(hook, 0);
});
