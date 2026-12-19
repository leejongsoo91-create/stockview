"""
실시간 데이터 수집 모듈
  - 주가: Yahoo Finance API (requests 직접 호출, yfinance 의존성 없음)
  - S&P500 목록: Wikipedia HTML 파싱 (html.parser 내장 모듈 사용)
  - 뉴스: RSS 피드 파싱 (feedparser)
  - 감성 분석: VADER
"""

import base64
import calendar
import json
import logging
import math
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import html
from html.parser import HTMLParser

import feedparser
import requests
from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer

log = logging.getLogger(__name__)

SIGNAL_HISTORY_FILE = os.path.join(os.path.dirname(__file__), "data", "signal_history.json")

YF_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json",
}

_API_KEY_DIR = os.path.join(os.path.dirname(__file__), "api")
_RENDER_SECRETS_DIR = "/etc/secrets"  # Render Secret Files는 파일명에 '/'를 허용하지 않아 여기 평평하게 저장됨


def _resolve_api_file(filename: str) -> str:
    """api/<filename>(로컬) 또는 /etc/secrets/<filename>(Render Secret Files) 중 실제 존재하는 경로를 반환.
    둘 다 없으면 로컬 경로를 그대로 반환(에러 메시지 일관성 유지용)."""
    local_path = os.path.join(_API_KEY_DIR, filename)
    if os.path.exists(local_path):
        return local_path
    render_path = os.path.join(_RENDER_SECRETS_DIR, filename)
    if os.path.exists(render_path):
        return render_path
    return local_path


def _load_api_key(filename: str) -> str:
    """api/<filename>(로컬) 또는 /etc/secrets/<filename>(Render)에서 API 키를 읽어 반환.
    파일이 없거나 비어 있으면 "" (해당 소스만 조용히 스킵).

    키를 소스에 평문으로 두지 않기 위한 분리 -- api/ 폴더는 .gitignore 처리됨.
    """
    path = _resolve_api_file(filename)
    try:
        with open(path, encoding="utf-8") as f:
            key = f.read().strip()
        if not key:
            log.warning(f"API 키 파일 비어 있음: {path} -- 해당 뉴스 소스 스킵")
        return key
    except OSError:
        log.warning(f"API 키 파일 없음: api/{filename} (Render: /etc/secrets/{filename}) -- 해당 뉴스 소스 스킵")
        return ""


FINNHUB_KEY  = _load_api_key("finnhub.txt")

RSS_FEEDS = [
    # 11-18 정리: Yahoo 전체 피드(rssindex 404) → 종목 헤드라인 피드(SPY·QQQ)로 교체,
    # WSJ Markets(1.8년 전에 멈춤)·Reddit 3개(404·429 차단) 제거, CNBC 2·Investing·Nasdaq 추가 — 모두 실제 접속 확인
    {"url": "https://feeds.finance.yahoo.com/rss/2.0/headline?s=SPY&region=US&lang=en-US", "source": "Yahoo Finance"},
    {"url": "https://feeds.finance.yahoo.com/rss/2.0/headline?s=QQQ&region=US&lang=en-US", "source": "Yahoo Finance"},
    {"url": "https://www.cnbc.com/id/100003114/device/rss/rss.html",              "source": "CNBC"},
    # 12-04 MarketWatch 제거 — 매일 약 30번 400 거절
    {"url": "https://seekingalpha.com/market_currents.xml",                       "source": "Seeking Alpha"},
    {"url": "https://www.fool.com/feeds/index.aspx",                              "source": "Motley Fool"},
    {"url": "https://rss.nytimes.com/services/xml/rss/nyt/Business.xml",          "source": "NYT Business"},
    {"url": "https://www.ft.com/rss/home",                                        "source": "Financial Times"},
    # 추가 5개
    {"url": "https://www.thestreet.com/.rss/full",                                "source": "TheStreet"},
    {"url": "https://www.benzinga.com/feed",                                      "source": "Benzinga"},
    {"url": "https://www.cnbc.com/id/15839069/device/rss/rss.html",               "source": "CNBC Markets"},
    {"url": "https://www.cnbc.com/id/20910258/device/rss/rss.html",               "source": "CNBC Economy"},
    {"url": "https://www.investing.com/rss/news.rss",                             "source": "Investing.com"},
    {"url": "https://www.nasdaq.com/feed/rssoutbound?category=Markets",           "source": "Nasdaq"},
    # 11-22 App Economy Insights 제거(신뢰도·인기도 낮고 13시간 전 글). 아래는 다른 분야 — "cat"이 없으면 경제(econ).
    # cat: econ 경제·증시 / world 세계·정치 / tech 기술 / energy 에너지 / policy 정책기관 / general 종합
    # "auto:<기본>"은 제목 단어로 분야를 고르고, 안 맞으면 <기본>. "gnews": Google 뉴스 RSS 경유(제목 끝 " - 언론사" 제거)
    {"url": "https://news.google.com/rss/search?q=site:reuters.com+when:1d&hl=en-US&gl=US&ceid=US:en", "source": "Reuters", "cat": "auto:world", "gnews": True},
    {"url": "https://news.google.com/rss/search?q=site:apnews.com+when:1d&hl=en-US&gl=US&ceid=US:en",  "source": "AP", "cat": "auto:world", "gnews": True},
    {"url": "https://feeds.bbci.co.uk/news/world/rss.xml",                        "source": "BBC World",       "cat": "world"},
    {"url": "https://rss.nytimes.com/services/xml/rss/nyt/World.xml",             "source": "NYT World",       "cat": "world"},
    {"url": "https://rss.nytimes.com/services/xml/rss/nyt/Politics.xml",          "source": "NYT Politics",    "cat": "world"},
    {"url": "https://www.cnbc.com/id/100727362/device/rss/rss.html",              "source": "CNBC World",      "cat": "world"},
    {"url": "https://feeds.bbci.co.uk/news/technology/rss.xml",                   "source": "BBC Technology",  "cat": "tech"},
    {"url": "https://rss.nytimes.com/services/xml/rss/nyt/Technology.xml",        "source": "NYT Technology",  "cat": "tech"},
    {"url": "https://www.cnbc.com/id/19854910/device/rss/rss.html",               "source": "CNBC Technology", "cat": "tech"},
    {"url": "https://oilprice.com/rss/main",                                      "source": "OilPrice.com",    "cat": "energy"},
    {"url": "https://www.sec.gov/news/pressreleases.rss",                         "source": "SEC",             "cat": "policy"},
    {"url": "https://www.ecb.europa.eu/rss/press.html",                           "source": "ECB",             "cat": "policy"},
    # 11-23 스포츠 분야 (주요 뉴스에는 안 나옴)
    {"url": "https://feeds.bbci.co.uk/sport/rss.xml",                             "source": "BBC Sport",       "cat": "sports"},
]

# 국내 경제/증시 뉴스 -- 실제 접속 테스트로 살아있는 피드만 선정 (2026-08-25)
KR_RSS_FEEDS = [
    {"url": "https://www.yna.co.kr/rss/economy.xml",                              "source": "연합뉴스 경제"},
    {"url": "http://rss.edaily.co.kr/stock_news.xml",                             "source": "이데일리 증권"},
    {"url": "https://www.newsis.com/RSS/economy.xml",                             "source": "뉴시스 경제"},
    {"url": "https://rss.donga.com/economy.xml",                                  "source": "동아일보 경제"},
    {"url": "https://www.asiae.co.kr/rss/economy.htm",                            "source": "아시아경제"},
    {"url": "https://www.sedaily.com/rss/finance",                                "source": "서울경제 금융"},
    {"url": "https://kr.investing.com/rss/news.rss",                              "source": "Investing.com 한국"},
    # naive_tz: 발행 시각에 시간대 표시가 없을 때의 기준 시각. 인포스탁은 "2026-11-09 17:11:16"(KST)을 줘서
    # feedparser가 UTC로 읽으면 9시간 미래 → "-4시간 전" 표시(11-09 수정). Investing.com 한국은 시간대 없이 UTC라 그대로.
    {"url": "https://www.infostockdaily.co.kr/rss/allArticle.xml",                "source": "인포스탁데일리", "naive_tz": "KST"},
    # 11-18 추가 (실제 접속 확인: 각 9~100건, 최신 글 몇 시간 이내). 머니투데이(1년 전 멈춤)·파이낸셜뉴스(발행 시각 없음)·
    # 뉴스핌·비즈니스포스트·머니S(404)·헤럴드경제(증권 외 기사 섞임)는 제외
    {"url": "https://www.hankyung.com/feed/finance",                              "source": "한국경제 증권"},
    {"url": "https://www.mk.co.kr/rss/50200011/",                                 "source": "매일경제 증권"},
    {"url": "https://biz.chosun.com/arc/outboundfeeds/rss/category/stock/?outputType=xml", "source": "조선비즈 증권"},
    {"url": "https://rss.etoday.co.kr/eto/etoday_news_all.xml",                   "source": "이투데이", "cat": "auto:general"},
    {"url": "https://news.einfomax.co.kr/rss/allArticle.xml",                     "source": "연합인포맥스", "naive_tz": "KST"},
    # 11-22 다른 분야 (11-21 접속 확인: 각 29~120건, 최신 글 0.1~0.4시간). KBS·연합 IT(404)·한겨레(날짜 없음)는 제외
    {"url": "https://www.yna.co.kr/rss/news.xml",                                 "source": "연합뉴스",      "cat": "auto:general"},
    {"url": "https://www.yna.co.kr/rss/politics.xml",                             "source": "연합뉴스 정치", "cat": "world"},
    {"url": "https://www.yna.co.kr/rss/international.xml",                        "source": "연합뉴스 국제", "cat": "world"},
    {"url": "https://www.yna.co.kr/rss/industry.xml",                             "source": "연합뉴스 산업", "cat": "auto:econ"},
    {"url": "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=01",         "source": "SBS 뉴스",      "cat": "auto:general"},
    # 11-23 스포츠 분야 (실제 접속 확인: 연합 120건·SBS 29건)
    {"url": "https://www.yna.co.kr/rss/sports.xml",                               "source": "연합뉴스 스포츠", "cat": "sports"},
    {"url": "https://news.sbs.co.kr/news/SectionRssFeed.do?sectionId=09",         "source": "SBS 스포츠",    "cat": "sports"},
]

REPORT_FEEDS = [
    {"url": "https://www.globenewswire.com/RssFeed/subjectcode/19-Earnings%20Releases%20%26%20Operating%20Results",
     "source": "Globe Newswire", "report_type": "Earnings"},
    {"url": "https://www.prnewswire.com/rss/news-releases-list.rss",
     "source": "PR Newswire",    "report_type": "Press Release"},
    {"url": "https://www.federalreserve.gov/feeds/press_all.xml",
     "source": "Federal Reserve","report_type": "Fed"},
]

# 더미 데이터에서 복사한 한글 종목명 매핑
NAME_KO: dict[str, str] = {
    # ── 기술 ──────────────────────────────────────────────────────────────────
    "AAPL": "애플", "MSFT": "마이크로소프트", "NVDA": "엔비디아",
    "GOOGL": "알파벳A", "GOOG": "알파벳C", "META": "메타", "TSLA": "테슬라",
    "AMD": "AMD", "INTC": "인텔", "AVGO": "브로드컴", "ORCL": "오라클",
    "CRM": "세일즈포스", "ADBE": "어도비", "QCOM": "퀄컴", "MU": "마이크론",
    "ACN": "액센츄어", "IBM": "IBM", "CSCO": "시스코", "TXN": "텍사스인스트루먼트",
    "AMAT": "어플라이드머티리얼즈", "LRCX": "램리서치", "KLAC": "KLA",
    "MRVL": "마블테크놀로지", "ANET": "아리스타네트웍스",
    "ADI": "아날로그디바이시스", "MCHP": "마이크로칩테크놀로지",
    "NXPI": "NXP세미컨덕터", "SWKS": "스카이웍스솔루션즈", "QRVO": "코르보",
    "ON": "온세미컨덕터", "STX": "씨게이트", "WDC": "웨스턴디지털",
    "HPQ": "HP", "HPE": "휴렛팩커드엔터프라이즈", "DELL": "델테크놀로지스",
    "FTNT": "포티넷", "AKAM": "아카마이", "CTSH": "코그니전트",
    "INTU": "인튜이트", "ANSS": "앤시스", "PTC": "PTC", "IT": "가트너",
    "BR": "브로드리지파이낸셜", "MSI": "모토로라솔루션즈",
    "KEYS": "키사이트테크놀로지", "TRMB": "트림블", "CDW": "CDW",
    "GEN": "젠디지털", "GDDY": "고대디", "SAIC": "SAIC",
    "LDOS": "레이도스", "BAH": "부즈알렌해밀턴", "TYL": "타일러테크놀로지스",
    "EPAM": "EPAM시스템즈", "MANH": "맨해튼어소시에이츠",
    "DDOG": "데이터독", "NET": "클라우드플레어", "CRWD": "크라우드스트라이크",
    "PANW": "팔로알토네트웍스", "NOW": "서비스나우", "WDAY": "워크데이",
    "SNOW": "스노우플레이크", "PLTR": "팔란티어", "TEAM": "아틀라시안",
    "ZM": "줌", "COIN": "코인베이스", "SHOP": "쇼피파이",
    # ── 금융 ──────────────────────────────────────────────────────────────────
    "JPM": "JP모건", "BAC": "뱅크오브아메리카", "GS": "골드만삭스",
    "MS": "모건스탠리", "V": "비자", "MA": "마스터카드", "WFC": "웰스파고",
    "BLK": "블랙록", "C": "씨티그룹", "AXP": "아메리칸익스프레스",
    "BRK-B": "버크셔해서웨이B", "BRK-A": "버크셔해서웨이A",
    "SPGI": "S&P글로벌", "MCO": "무디스", "ICE": "인터콘티넨털익스체인지",
    "CME": "CME그룹", "CB": "처브",
    "BK": "뉴욕멜론은행", "USB": "US뱅코프", "PNC": "PNC파이낸셜",
    "TFC": "트루이스트파이낸셜", "SCHW": "찰스슈왑",
    "COF": "캐피탈원", "DFS": "디스커버파이낸셜", "SYF": "싱크로니파이낸셜",
    "FITB": "피프스서드뱅코프", "HBAN": "헌팅턴뱅크셰어스",
    "RF": "리전스파이낸셜", "CFG": "시티즌스파이낸셜",
    "MTB": "M&T뱅크", "KEY": "키코프",
    "STT": "스테이트스트리트", "NTRS": "노던트러스트",
    "AFL": "애플락", "MET": "메트라이프", "PRU": "프루덴셜파이낸셜",
    "AIG": "AIG", "ALL": "올스테이트", "PGR": "프로그레시브",
    "HIG": "하트포드파이낸셜", "CINF": "신시내티파이낸셜",
    "AON": "에이온", "MMC": "마쉬맥레넌", "AJG": "아서제이갤러거",
    "BRO": "브라운&브라운", "WTW": "윌리스타워스왓슨",
    "NDAQ": "나스닥", "CBOE": "CBOE글로벌마켓",
    "IVZ": "인베스코", "BEN": "프랭클린리소시스", "TROW": "T.로우프라이스",
    "EFX": "에퀴팩스", "TRU": "트랜스유니온", "VRSK": "버리스크애널리틱스",
    "PAYC": "페이컴소프트웨어", "FIS": "피델리티인포메이션서비시스",
    "FISV": "피서브", "GPN": "글로벌페이먼츠",
    "PYPL": "페이팔", "SQ": "블록",
    # ── 헬스케어 ──────────────────────────────────────────────────────────────
    "JNJ": "존슨앤드존슨", "UNH": "유나이티드헬스", "PFE": "화이자",
    "ABBV": "애브비", "LLY": "일라이릴리", "MRK": "머크",
    "TMO": "써모피셔", "ABT": "애보트",
    "AMGN": "암젠", "GILD": "길리어드사이언시스", "REGN": "리제네론",
    "VRTX": "버텍스파마슈티컬즈", "BIIB": "바이오젠", "MRNA": "모더나",
    "ZTS": "조에티스", "EW": "에드워즈라이프사이언시스",
    "DXCM": "덱스콤", "GEHC": "GE헬스케어",
    "IDXX": "아이덱스래보라토리스", "ALGN": "얼라인테크놀로지",
    "HOLX": "홀로직", "PODD": "인슐레트", "BAX": "백스터인터내셔널",
    "HCA": "HCA헬스케어", "CNC": "센텐", "ELV": "엘레반스헬스",
    "MOH": "몰리나헬스케어", "DVA": "다비타",
    "LH": "래보라토리코프", "DGX": "퀘스트다이아그노스틱스",
    "CAH": "카디널헬스", "MCK": "맥케슨",
    "CVS": "CVS헬스", "CI": "시그나", "HUM": "휴마나",
    "ISRG": "인튜이티브서지컬", "MDT": "메드트로닉", "BSX": "보스턴사이언티픽",
    "SYK": "스트라이커", "ZBH": "짐머바이오멧", "BDX": "벡톤디킨슨",
    "DHR": "다나허", "A": "에질런트", "IQV": "IQVIA",
    "MTD": "메틀러톨레도", "WAT": "워터스", "RVTY": "레비티",
    "INCY": "인사이트", "ALNY": "알나일람파마슈티컬즈",
    "BMRN": "바이오마린파마슈티컬", "SRPT": "사렙타테라퓨틱스",
    "IONS": "아이오니스파마슈티컬즈", "NBIX": "뉴로크라인바이오사이언시스",
    # ── 에너지 ────────────────────────────────────────────────────────────────
    "XOM": "엑슨모빌", "CVX": "셰브론", "COP": "코노코필립스", "SLB": "슐룸베르거",
    "OXY": "옥시덴털페트롤리엄", "MPC": "마라톤페트롤리엄",
    "PSX": "필립스66", "VLO": "발레로에너지",
    "HES": "헤스", "DVN": "데본에너지", "FANG": "다이아몬드백에너지",
    "APA": "APA코퍼레이션", "MRO": "마라톤오일",
    "HAL": "핼리버튼", "BKR": "베이커휴즈",
    "OKE": "원오크", "KMI": "킨더모건", "WMB": "윌리엄스컴퍼니즈",
    "LNG": "체니에르에너지", "EQT": "EQT코퍼레이션",
    "AR": "안테로리소시스", "RRC": "레인지리소시스",
    # ── 산업재 ────────────────────────────────────────────────────────────────
    "BA": "보잉", "CAT": "캐터필러", "HON": "허니웰", "UPS": "UPS", "RTX": "RTX",
    "GE": "GE에어로스페이스", "GEV": "GE버노바", "MMM": "3M",
    "EMR": "에머슨일렉트릭", "ETN": "이튼", "PH": "파커하네핀",
    "DE": "존디어", "GD": "제너럴다이나믹스", "LMT": "록히드마틴",
    "NOC": "노스롭그루먼", "LHX": "L3해리스", "TDG": "트랜스다이제스트그룹",
    "TT": "트레인테크놀로지", "CARR": "캐리어글로벌", "OTIS": "오티스월드와이드",
    "UNP": "유니온퍼시픽", "CSX": "CSX코퍼레이션", "NSC": "노폭서던",
    "FDX": "페덱스", "XPO": "XPO", "JBHT": "J.B.헌트트랜스포트",
    "ODFL": "올드도미니언화물선", "EXPD": "익스피다이터스인터내셔널",
    "GWW": "W.W.그레인저", "FAST": "패스트널", "ROK": "록웰오토메이션",
    "AME": "아메텍", "PNR": "펜테어", "IR": "잉거솔랜드",
    "GNRC": "제너락홀딩스",
    "WM": "웨이스트매니지먼트", "RSG": "리퍼블릭서비시스", "CLH": "클린하버스",
    "AXON": "액손엔터프라이즈", "CBRE": "CBRE그룹", "JLL": "존스랭라살",
    "HEI": "HEICO", "CW": "커티스라이트", "HWM": "하웨트",
    "CHRW": "C.H.로빈슨월드와이드", "ROP": "로퍼테크놀로지스",
    "FLR": "플루어", "AECOM": "에이컴",
    # ── 경기소비재 ────────────────────────────────────────────────────────────
    "AMZN": "아마존", "HD": "홈디포", "COST": "코스트코", "NKE": "나이키",
    "MCD": "맥도날드", "SBUX": "스타벅스",
    "LOW": "로우스", "TGT": "타겟", "TJX": "TJX컴퍼니즈",
    "ROST": "로스스토어스", "BURL": "벌링턴스토어스",
    "AZO": "오토존", "ORLY": "오라일리오토모티브",
    "AAP": "어드밴스오토파츠", "AN": "오토네이션", "KMX": "카맥스",
    "CMG": "치폴레멕시칸그릴", "YUM": "얌브랜즈", "DRI": "다든레스토랑",
    "QSR": "레스토랑브랜즈인터내셔널", "DPZ": "도미노피자",
    "RL": "랄프로렌", "PVH": "PVH코프", "TPR": "테이퍼스트리",
    "VFC": "VF코퍼레이션", "HAS": "해즈브로", "MAT": "마텔",
    "POOL": "풀코퍼레이션", "APTV": "앱티브", "BWA": "보르그워너",
    "MHK": "모호크인더스트리즈", "WHR": "월풀",
    "PHM": "펄트그룹", "DHI": "DR호튼", "LEN": "레나", "TOL": "톨브라더스",
    "F": "포드모터", "GM": "제너럴모터스",
    "UBER": "우버", "LYFT": "리프트", "ABNB": "에어비앤비", "DASH": "도어대시",
    "BKNG": "부킹홀딩스", "EXPE": "익스피디아",
    "MAR": "메리어트인터내셔널", "HLT": "힐튼월드와이드",
    "CCL": "카니발", "RCL": "로열캐리비안그룹", "NCLH": "노르웨이지언크루즈라인",
    "ETSY": "엣시", "W": "웨이페어", "CHWY": "츄이",
    "BBY": "베스트바이", "DG": "달러제너럴", "DLTR": "달러트리",
    "FIVE": "파이브빌로우",
    # ── 필수소비재 ────────────────────────────────────────────────────────────
    "WMT": "월마트", "PG": "P&G", "KO": "코카콜라", "PEP": "펩시코",
    "CL": "콜게이트팜올리브", "EL": "에스티로더", "KMB": "킴벌리클라크",
    "GIS": "제너럴밀스", "K": "켈라노바", "HSY": "허쉬",
    "PM": "필립모리스", "MO": "알트리아", "BTI": "브리티시아메리칸토바코",
    "KHC": "크라프트하인즈", "STZ": "컨스텔레이션브랜즈",
    "MNST": "몬스터베버리지", "KDP": "큐리그닥터페퍼",
    "SYY": "시스코코퍼레이션", "USFD": "US푸즈",
    "CLX": "클로락스", "CHD": "처치앤드와이트",
    "SJM": "JM스머커", "CAG": "코나그라브랜즈",
    "HRL": "호멜푸즈", "CPB": "캠벨수프", "MKC": "맥코믹",
    "BJ": "BJ스홀세일클럽",
    # ── 통신서비스 ────────────────────────────────────────────────────────────
    "NFLX": "넷플릭스", "DIS": "월트디즈니", "T": "AT&T",
    "CMCSA": "컴캐스트", "CHTR": "차터커뮤니케이션", "VZ": "버라이즌",
    "TMUS": "T-모바일",
    "EA": "일렉트로닉아츠", "TTWO": "테이크투인터랙티브",
    "MTCH": "매치그룹", "LYV": "라이브네이션",
    "PARA": "파라마운트글로벌", "WBD": "워너브라더스디스커버리",
    "OMC": "옴니콤그룹", "IPG": "인터퍼블릭그룹",
    "SNAP": "스냅", "PINS": "핀터레스트",
    # ── 부동산 ────────────────────────────────────────────────────────────────
    "AMT": "아메리칸타워", "PLD": "프로로지스",
    "O": "리얼티인컴", "SPG": "사이먼프로퍼티",
    "EQR": "에퀴티레지던셜", "AVB": "어반티레지던셜", "VTR": "벤타스",
    "EQIX": "에퀴닉스", "DLR": "디지털리얼티",
    "WELL": "웰타워", "VICI": "VICI프로퍼티스",
    "PSA": "퍼블릭스토리지", "EXR": "엑스트라스페이스스토리지",
    "NNN": "내셔널리테일프로퍼티스",
    "BXP": "보스턴프로퍼티스", "VNO": "보나도리얼티",
    "KIM": "킴코리얼티", "REG": "레갠시센터스",
    "WY": "웨이어하우저",
    # ── 소재 ──────────────────────────────────────────────────────────────────
    "FCX": "프리포트맥모란", "NEM": "뉴몬트",
    "LIN": "린데", "APD": "에어프로덕츠",
    "SHW": "쉐어윈-윌리엄스", "ECL": "에코랩", "PPG": "PPG인더스트리즈",
    "ALB": "알베마를", "CF": "CF인더스트리즈",
    "MOS": "모자이크", "IFF": "IFF", "EMN": "이스트만케미컬",
    "NUE": "뉴코어", "STLD": "스틸다이나믹스", "RS": "릴라이언스스틸",
    "AA": "알코아", "X": "US스틸",
    "BLL": "볼코퍼레이션", "AMCR": "암코르", "PKG": "패키징코퍼레이션오브아메리카",
    "IP": "인터내셔널페이퍼", "AVY": "에이버리데니슨",
    # ── 유틸리티 ──────────────────────────────────────────────────────────────
    "NEE": "넥스트에라에너지", "DUK": "듀크에너지",
    "SO": "서던컴퍼니", "AEP": "아메리칸일렉트릭",
    "EXC": "엑셀론", "D": "도미니언에너지", "SRE": "셈프라",
    "PCG": "PG&E", "ED": "컨솔리데이티드에디슨",
    "EIX": "에디슨인터내셔널", "PPL": "PPL코퍼레이션",
    "XEL": "엑셀에너지", "WEC": "WEC에너지그룹",
    "CMS": "CMS에너지", "AES": "AES코퍼레이션",
    "AWK": "아메리칸워터웍스",
}

TICKER_SET = set(NAME_KO.keys())

# ── 미국 종목 한글명 (네이버 해외주식 목록) ───────────────────────────────────
# NAME_KO는 손으로 적은 373개뿐이라, 네이버 해외주식 시총 목록(약 7,000종목)의 한글명을 우선 쓴다.
# app.refresh_us_names_ko()가 주 1회 받아 data/us_names_ko.json에 저장 → 서버 시작 시 여기서 읽는다.
# 네이버에 없거나 이름이 영어 그대로인 종목만 NAME_KO로 채운다.
US_NAMES_KO_FILE = os.path.join(os.path.dirname(__file__), "data", "us_names_ko.json")
_HANGUL_RE = re.compile(r"[가-힣]")
_us_names_ko: dict[str, str] = {}


def _norm_us_ticker(t: str) -> str:
    """티커 표기 통일: 우리 BRK/B·BRK-B ↔ 네이버 "BRK B" → 모두 BRK/B."""
    return re.sub(r"[ .\-]", "/", (t or "").strip().upper())


def yahoo_symbol(t: str) -> str:
    """야후·SEC 조회용 표기: BRK/B·LEN.B → BRK-B·LEN-B, OXY.WS·RAC/WS → OXY-WT.
    나스닥 목록은 /·. 표기라 그대로 보내면 404(11-11 확인, 변환 시 27개 전부 조회 성공).
    국내(.KS/.KQ, 두 글자)·지수(^GSPC, DX-Y.NYB)·우선주(GL-PD)는 그대로 둔다."""
    t = (t or "").strip().upper()
    m = re.fullmatch(r"([A-Z]{1,6})[./]WS", t)
    if m:
        return f"{m.group(1)}-WT"
    m = re.fullmatch(r"([A-Z]{1,6})[./]([A-Z])", t)
    return f"{m.group(1)}-{m.group(2)}" if m else t


def set_us_names_ko(names: dict[str, str]) -> None:
    global _us_names_ko
    _us_names_ko = {_norm_us_ticker(k): v for k, v in (names or {}).items() if v}


def load_us_names_ko() -> dict:
    """{"updated_at": 유닉스초, "data": {ticker: 한글명}} — 없거나 깨졌으면 {}."""
    try:
        if os.path.exists(US_NAMES_KO_FILE):
            with open(US_NAMES_KO_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception as e:
        log.warning(f"us_names_ko.json 로드 실패: {e}")
    return {}


def name_ko(ticker: str) -> str:
    """미국 종목 한글명: 네이버 → 수동 사전(NAME_KO) → 빈칸."""
    return _us_names_ko.get(_norm_us_ticker(ticker)) or NAME_KO.get(ticker, "")


def _naver_us_market_rows(tag: str, sleep: float = 0.3):
    """네이버 해외주식 시총 목록(NASDAQ·NYSE·AMEX, 100개씩 약 70페이지)을 한 행씩 돌려준다.
    국내 수급·PER과 같은 api.stock.naver.com 계열(무료·키 없음, 비공식 — 바뀌거나 막힐 수 있음).
    페이지 하나라도 실패하면 그 거래소는 거기까지만 — 호출부가 개수로 사용 여부를 판단한다."""
    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    for ex in ("NASDAQ", "NYSE", "AMEX"):
        page = 1
        while page <= 100:   # 안전장치 (NASDAQ 약 40페이지)
            try:
                r = session.get(f"https://api.stock.naver.com/stock/exchange/{ex}/marketValue",
                                params={"page": page, "pageSize": 100}, timeout=15)
                r.raise_for_status()
                d = r.json()
            except Exception as e:
                log.warning(f"{tag} {ex} {page}페이지 실패: {e}")
                break
            stocks = d.get("stocks") or []
            yield from stocks
            if not stocks or page * 100 >= (d.get("totalCount") or 0):
                break
            page += 1
            time.sleep(sleep)


# 12-19: Nasdaq 스크리너가 이 집 인터넷에서 응답을 안 할 때(12-15~ 시간 초과) 쓰는 미국 종목 목록.
#   네이버 해외주식 시총 목록(보통주만, ADR 제외) 시총 상위 5,000개. 섹터는 네이버(로이터 TRBC) 업종 코드 앞 두 자리로
#   어림 — GICS(우리 섹터 기준)와 조금 다를 수 있어 호출부가 S&P 500 섹터로 덮는다.
_TRBC_SECTOR = {"50": "Energy", "51": "Materials", "52": "Industrial", "53": "Consumer Disc.", "54": "Consumer Staples",
                "55": "Finance", "56": "Healthcare", "57": "Technology", "58": "Communication", "59": "Utilities",
                "60": "Real Estate"}


def fetch_us_list_naver(limit: int = 5000) -> list[dict]:
    """미국 보통주 목록 (fetch_nasdaq_stocks와 같은 모양). 실패·부족하면 빈 목록."""
    out, seen = [], set()
    for s in _naver_us_market_rows("fetch_us_list_naver", sleep=0.2):
        if (s.get("stockEndType") or "") != "stock":
            continue
        name = (s.get("stockNameEng") or s.get("stockName") or "").strip()
        if "ADR" in (s.get("stockName") or "") or " ADR" in name:
            continue
        sym = (s.get("symbolCode") or "").strip()
        price = _naver_num(s.get("closePriceRaw") or s.get("closePrice"))
        mv = _naver_num(s.get("marketValueRaw"))
        if not sym or not price or not mv:
            continue
        ticker = _norm_us_ticker(sym)
        if ticker in seen:
            continue
        seen.add(ticker)
        trbc = str(s.get("reutersIndustryCode") or "")
        sector = _TRBC_SECTOR.get(trbc[:2], "Other")
        if ticker in _TICKER_OVERRIDE:
            sector, industry = _TICKER_OVERRIDE[ticker]
        else:
            industry = sector
        out.append({
            "ticker": ticker, "name": name if is_non_common(ticker, name) else clean_us_name(name),
            "name_ko": name_ko(ticker), "sector": sector, "industry": industry, "country": "USA",
            "price": round(price, 2), "change": _naver_num(s.get("compareToPreviousClosePriceRaw")) or 0.0,
            "change_pct": _naver_num(s.get("fluctuationsRatioRaw")) or 0.0,
            "volume": int(_naver_num(s.get("accumulatedTradingVolumeRaw")) or 0),
            "market_cap": round(mv / 1e9, 2), "pe": None, "eps": None, "week52_high": None, "week52_low": None,
            # 로이터 555010 = 폐쇄형 펀드·BDC 등 집합투자(12-19 QA58: 314개) — 보통주 아님으로 표시
            "non_common": is_non_common(ticker, name) or trbc.startswith("555010"), "list_src": "naver",
        })
    out.sort(key=lambda x: x["market_cap"] or 0, reverse=True)
    out = out[:limit]
    log.info(f"fetch_us_list_naver: 미국 보통주 {len(out)}개 (Nasdaq 대신)")
    return out if len(out) >= 3000 else []


def fetch_us_names_ko_naver() -> dict[str, str]:
    """네이버 해외주식 시총 목록에서 한글명 수집. 반환: {티커(BRK/B 표기): 한글명}. 이름이 영어 그대로인 종목은 뺀다."""
    result: dict[str, str] = {}
    t0 = time.time()
    for s in _naver_us_market_rows("fetch_us_names_ko_naver"):
        sym, ko = (s.get("symbolCode") or "").strip(), (s.get("stockName") or "").strip()
        if sym and _HANGUL_RE.search(ko):
            result.setdefault(_norm_us_ticker(sym), ko)
    log.info(f"fetch_us_names_ko_naver: 한글명 {len(result)}개, {time.time() - t0:.0f}초")
    return result


def fetch_us_quotes_naver() -> dict[str, dict]:
    """미국 전 종목 현재 시세 (네이버 해외주식 시총 목록). 장중 실시간 값.
    Nasdaq 스크리너 API(fetch_nasdaq_stocks)는 장중에도 전일 종가를 돌려줘(11-06 확인) 가격·등락률을 이걸로 덮어쓴다.
    반환: {티커(BRK/B 표기): {price, change, change_pct, volume, market_cap(십억달러), reuters, traded_at}}"""
    result: dict[str, dict] = {}
    t0 = time.time()
    regular, n_ext = regular_session_now("US"), 0
    for s in _naver_us_market_rows("fetch_us_quotes_naver", sleep=0.2):
        sym   = (s.get("symbolCode") or "").strip()
        price = _naver_num(s.get("closePrice"))
        if not sym or not price:
            continue
        mv = _naver_num(s.get("marketValue"))   # 천 달러 단위 (AAPL 5,017,817,123 = 약 $5.0T)
        result.setdefault(_norm_us_ticker(sym), {
            "price":      round(price, 4),
            "change":     _naver_num(s.get("compareToPreviousClosePrice")) or 0.0,
            "change_pct": _naver_num(s.get("fluctuationsRatio")) or 0.0,
            "volume":     int(_naver_num(s.get("accumulatedTradingVolume")) or 0),
            "market_cap": round(mv / 1e6, 3) if mv else None,
            "reuters":    s.get("reutersCode") or "",
            "traded_at":  s.get("localTradedAt") or "",
            "value":      _naver_num(s.get("accumulatedTradingValueRaw")) or 0.0,   # 실제 체결 금액 누적(달러) — 시장 거래 기록용
            **_NO_EXT,
        })
        ext = _naver_ext(s, regular)   # 정규장 밖: 프리·애프터 가격이 현재가 (시총도 같은 비율로)
        q = result[_norm_us_ticker(sym)]
        if ext and not q["session"]:
            if q.get("market_cap"):
                q["market_cap"] = round(q["market_cap"] * ext["price"] / q["price"], 3)
            q.update(ext, price=round(ext["price"], 4))
            n_ext += 1
    log.info(f"fetch_us_quotes_naver: {len(result)}종목 (시간외 가격 {n_ext}), {time.time() - t0:.0f}초")
    return result


set_us_names_ko(load_us_names_ko().get("data") or {})

# Wikipedia GICS 섹터명 → 앱 내부 섹터명 매핑
_SECTOR_MAP: dict[str, str] = {
    "Information Technology":  "Technology",
    "Financials":              "Finance",
    "Health Care":             "Healthcare",
    "Consumer Discretionary":  "Consumer Disc.",
    "Consumer Staples":        "Consumer Staples",
    "Industrials":             "Industrial",
    "Communication Services":  "Communication",
    "Energy":                  "Energy",
    "Real Estate":             "Real Estate",
    "Materials":               "Materials",
    "Utilities":               "Utilities",
}

_vader = SentimentIntensityAnalyzer()


# ── Wikipedia 파싱 공통 ───────────────────────────────────────────────────────

class _WikiIndexParser(HTMLParser):
    """Wikipedia 페이지의 모든 wikitable을 수집 (중첩 테이블 안전 처리)."""

    def __init__(self):
        super().__init__()
        self._depth = 0
        self._in_wiki = False
        self._in_row = False
        self._in_cell = False
        self.tables: list[list[list[str]]] = []
        self._cur_table: list[list[str]] = []
        self._cur_row: list[str] = []
        self._cur_cell = ""

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._depth += 1
            if self._depth == 1 and "wikitable" in dict(attrs).get("class", ""):
                self._in_wiki = True
                self._cur_table = []
            return
        if self._in_wiki and self._depth == 1:
            if tag == "tr":
                self._in_row = True
                self._cur_row = []
            elif tag in ("td", "th") and self._in_row:
                self._in_cell = True
                self._cur_cell = ""

    def handle_endtag(self, tag):
        if tag == "table":
            if self._depth == 1 and self._in_wiki:
                self._in_wiki = False
                if self._cur_table:
                    self.tables.append(self._cur_table[:])
                self._cur_table = []
            self._depth = max(0, self._depth - 1)
            return
        if self._in_wiki and self._depth == 1:
            if tag == "tr" and self._in_row:
                if self._cur_row:
                    self._cur_table.append(self._cur_row[:])
                self._in_row = False
                self._cur_row = []
            elif tag in ("td", "th") and self._in_row:
                self._cur_row.append(self._cur_cell.strip())
                self._in_cell = False

    def handle_data(self, data):
        if self._in_cell:
            self._cur_cell += data


def _wiki_find_ticker_col(table: list[list[str]], keywords: tuple[str, ...] = ("ticker", "symbol")) -> int:
    """헤더 행에서 티커 컬럼 인덱스 반환. 없으면 -1."""
    if not table:
        return -1
    for i, cell in enumerate(table[0]):
        if any(kw in cell.strip().lower() for kw in keywords):
            return i
    return -1


# ── Wikipedia S&P 500 파싱 ────────────────────────────────────────────────────

class _WikiTableParser(HTMLParser):
    """Wikipedia 첫 번째 wikitable만 파싱하는 간이 파서"""

    def __init__(self):
        super().__init__()
        self._in_table = False
        self._done = False
        self._table_count = 0
        self._in_row = False
        self._in_cell = False
        self.rows: list[list[str]] = []
        self._cur_row: list[str] = []
        self._cur_cell = ""

    def handle_starttag(self, tag, attrs):
        if self._done:
            return
        ad = dict(attrs)
        if tag == "table" and "wikitable" in ad.get("class", ""):
            self._table_count += 1
            if self._table_count == 1:
                self._in_table = True
        if self._in_table:
            if tag == "tr":
                self._in_row = True
                self._cur_row = []
            elif tag in ("td", "th") and self._in_row:
                self._in_cell = True
                self._cur_cell = ""

    def handle_endtag(self, tag):
        if self._done:
            return
        if self._in_table and tag == "table":
            self._in_table = False
            self._done = True
        if self._in_table and tag == "tr" and self._in_row:
            if self._cur_row:
                self.rows.append(self._cur_row)
            self._in_row = False
        if self._in_row and tag in ("td", "th"):
            self._cur_row.append(self._cur_cell.strip())
            self._in_cell = False

    def handle_data(self, data):
        if self._in_cell:
            self._cur_cell += data


# ── fetch_nasdaq_stocks() 전용 매핑 테이블 (함수 밖으로 분리 — 실제 파싱 로직은 아래 함수 참고) ──
# Nasdaq 섹터명 → 앱 섹터명 매핑
_NASDAQ_SECTOR: dict[str, str] = {
    "Technology":              "Technology",
    "Finance":                 "Finance",
    "Health Care":             "Healthcare",
    "Consumer Discretionary":  "Consumer Disc.",
    "Consumer Staples":        "Consumer Staples",
    "Industrials":             "Industrial",
    "Communication Services":  "Communication",
    "Energy":                  "Energy",
    "Real Estate":             "Real Estate",
    "Materials":               "Materials",
    "Utilities":               "Utilities",
    "Basic Industries":        "Materials",
    "Capital Goods":           "Industrial",
    "Consumer Non-Durables":   "Consumer Staples",
    "Consumer Durables":       "Consumer Disc.",
    "Consumer Services":       "Consumer Disc.",
    "Transportation":          "Industrial",
    "Public Utilities":        "Utilities",
    "Miscellaneous":           "Industrial",
}

# 업종명 단축 매핑 (Nasdaq API 실제 반환값 기준)
_INDUSTRY_SHORT: dict[str, str] = {
    # Technology
    "Semiconductors":                                                    "Semiconductors",
    "Computer Software: Prepackaged Software":                           "Software",
    "Computer Software: Programming Data Processing":                    "Software",
    "EDP Services":                                                      "IT Services",
    "Business Services":                                                 "Business Services",
    "Computer Manufacturing":                                            "Hardware",
    "Computer Communications Equipment":                                 "Comm Equipment",
    "Telecommunications Equipment":                                      "Telecom Equip.",
    "Radio And Television Broadcasting And Communications Equipment":     "Comm Equipment",
    "Electronic Components":                                             "Electronics",
    "Electrical Products":                                               "Electrical",
    "Military/Government/Technical":                                     "Defense Tech",
    "Industrial Specialties":                                            "Spec. Industrial",
    # Healthcare
    "Biotechnology: Pharmaceutical Preparations":                        "Biotech/Pharma",
    "Biotechnology: Biological Products (No Diagnostic Substances)":     "Biotech",
    "Biotechnology: Laboratory Analytical Instruments":                  "Lab Instruments",
    "Biotechnology: Electromedical & Electrotherapeutic Apparatus":      "Electro Medical",
    "Medical/Dental Instruments":                                        "Med Devices",
    "Medical Specialities":                                              "Medical Spec.",
    "Medical/Nursing Services":                                          "Health Services",
    "Hospital/Nursing Management":                                       "Hospitals",
    # Finance
    "Major Banks":                                                       "Banks",
    "Banks":                                                             "Banks",
    "Savings Institutions":                                              "Savings Banks",
    "Investment Managers":                                               "Asset Mgmt",
    "Investment Bankers/Brokers/Service":                                "Investment Banking",
    "Finance: Consumer Services":                                        "Consumer Finance",
    "Finance Companies":                                                 "Finance",
    "Finance/Investors Services":                                        "Finance Services",
    "Property-Casualty Insurers":                                        "P&C Insurance",
    "Life Insurance":                                                    "Life Insurance",
    "Specialty Insurers":                                                "Specialty Insurance",
    "Trusts Except Educational Religious and Charitable":                "Trusts",
    # Real Estate
    "Real Estate Investment Trusts":                                     "REITs",
    "Real Estate":                                                       "Real Estate",
    # Energy
    "Oil & Gas Production":                                              "Oil & Gas",
    "Integrated oil Companies":                                          "Integrated Oil",
    "Oilfield Services/Equipment":                                       "Oil Services",
    "Oil and Gas Field Machinery":                                       "Oil Machinery",
    "Oil/Gas Transmission":                                              "Gas Pipeline",
    "Coal Mining":                                                       "Coal",
    # Consumer Disc.
    "Restaurants":                                                       "Restaurants",
    "Hotels/Resorts":                                                    "Hotels",
    "Department/Specialty Retail Stores":                                "Retail",
    "Other Specialty Stores":                                            "Specialty Retail",
    "Clothing/Shoe/Accessory Stores":                                    "Apparel Retail",
    "Retail-Auto Dealers and Gas Stations":                              "Auto Dealers",
    "RETAIL: Building Materials":                                        "Home Improvement",
    "Other Consumer Services":                                           "Consumer Svcs",
    "Services-Misc. Amusement & Recreation":                             "Entertainment",
    "Homebuilding":                                                      "Homebuilding",
    "Home Furnishings":                                                  "Home Furnishings",
    "Catalog/Specialty Distribution":                                    "E-Commerce",
    "Auto Parts:O.E.M.":                                                 "Auto Parts",
    "Apparel":                                                           "Apparel",
    # Consumer Staples
    "Packaged Foods":                                                    "Packaged Foods",
    "Food Chains":                                                       "Grocery",
    "Farming/Seeds/Milling":                                             "Food/Farming",
    "Beverages (Production/Distribution)":                               "Beverages",
    "Package Goods/Cosmetics":                                           "Cosmetics",
    # Industrial
    "Industrial Machinery/Components":                                   "Industrial Mach.",
    "Aerospace":                                                         "Aerospace",
    "Construction/Ag Equipment/Trucks":                                  "Heavy Equipment",
    "Metal Fabrications":                                                "Metal Fab.",
    "Containers/Packaging":                                              "Packaging",
    "Trucking Freight/Courier Services":                                 "Trucking",
    "Air Freight/Delivery Services":                                     "Air Freight",
    "Marine Transportation":                                             "Marine",
    "Transportation Services":                                           "Transportation",
    "Engineering & Construction":                                        "Engineering",
    "Professional Services":                                             "Prof. Services",
    "Diversified Commercial Services":                                   "Comm. Services",
    "Staffing":                                                          "Staffing",
    # Communication
    "Broadcasting":                                                      "Broadcasting",
    "Cable & Other Pay Television Services":                             "Cable/Media",
    # Utilities
    "Electric Utilities: Central":                                       "Electric Util.",
    "Natural Gas Distribution":                                          "Natural Gas",
    "Power Generation":                                                  "Power Gen.",
    "Water Supply":                                                      "Water",
    # Materials
    "Major Chemicals":                                                   "Chemicals",
    "Steel/Iron Ore":                                                    "Steel",
    "Metal Mining":                                                      "Mining",
    "Mining & Quarrying of Nonmetallic Minerals (No Fuels)":             "Mining",
}

# 보통주가 아닌 상장 증권(워런트·권리·유닛·우선주·예탁우선주·채권) 판별 — 이름 기준.
# 나스닥은 이런 증권에도 모회사 시가총액을 붙여 줘서(GOOGM 516B, TBB 130B) 히트맵·브리핑에 섞여 들어옴.
# 합자회사 "Common Units"(MPLX·CQP)나 "Holding L.P. Units"(AB)는 정상 종목이라 제외하지 않는다.
_NON_COMMON_NAME_RE = re.compile(
    r"\bWarrants?\b|\bRights?\b|Preferred|\bNotes?\b|Debentures?|Fixed[- ]to[- ]Floating"
    r"|Depositary Shares?,? (each )?(representing|rep)\b.*(Preferred|Series|Interest)"
    r"|(?<!American )Deposit[ao]ry Shares?\s*$"  # "Cadiz Inc. Depositary Shares"(CDZIP) — ADR(American …)은 제외
    r"|\d+(\.\d+)?%\s"
    r"|(?<!Common )(?<!L\.P\. )(?<!LP )\bUnits?\b",
    re.I,
)


def _nasdaq_pref_to_yahoo(sym: str) -> str:
    """나스닥 우선주 표기 → 야후 표기: GL^D → GL-PD, DCOM^ → DCOM-P.
    예전엔 ^만 지워 GLD(금 ETF)·META(메타) 등 실제 종목과 티커가 겹쳤음(11-11 발견, 13개 충돌).
    야후 표기로 바꾸면 겹치지 않고 차트 조회도 됨(표본 40개 전부 확인)."""
    m = re.fullmatch(r"([A-Z]+)\^([A-Z]*)", sym or "")
    return f"{m.group(1)}-P{m.group(2)}" if m else (sym or "")


def is_non_common(ticker: str, name: str) -> bool:
    """워런트·권리·유닛·우선주·채권 등 보통주가 아닌 증권이면 True."""
    t = (ticker or "").upper()
    # /PR?: 네이버 우선주 표기(JPM/PRC·BA/PRA, 12-19 QA58) — Nasdaq은 -P? 로 바꿔 받음
    if t.endswith(".WS") or t.endswith("/WS") or re.search(r"-P[A-Z]?$|/PR[A-Z]?$", t):
        return True
    # "Holding L.P.  Units"처럼 공백이 겹친 이름이 있어 정리 후 판별 (lookbehind는 고정 폭)
    return bool(_NON_COMMON_NAME_RE.search(re.sub(r"\s+", " ", name or "")))


# 나스닥 종목명 끝의 증권 종류 꼬리("Common Stock" 등, 약 4,000개) — 보통주에만 적용.
# Class A/B·Series C는 같은 회사의 다른 주식(GOOGL/GOOG, FWONA/FWONK) 구분이라 남긴다.
# 꼬리 키워드부터 끝까지 제거("Common Stock New", "Common Stock ($0.10 Par Value)", "Ordinary Shares (Ireland)" 포함).
_NAME_TAIL_RE = re.compile(
    r"(?:\s+|(?<=[.)]))(?:American Depositary Shares?|Common Units?|Shares of Beneficial Interest"
    r"|Common Stock|Ordinary Shares?|Common Shares?|Capital Stock|Subordinate Voting Shares)\b.*$",
    re.I,
)


def clean_us_name(name: str) -> str:
    """'Apple Inc. Common Stock' → 'Apple Inc.', 'CBRE Group Inc Common Stock Class A' → 'CBRE Group Inc Class A',
    'Sea Limited American Depositary Shares …' → 'Sea Limited ADR'."""
    n = re.sub(r"\s+", " ", (name or "").strip())
    m = _NAME_TAIL_RE.search(n)
    if not m:
        return n
    head, tail = n[:m.start()].rstrip(" ,-"), m.group(0)
    if not head:
        return n
    if re.match(r"\s*American Depositary", tail, re.I):
        return head + " ADR"
    # 꼬리 뒤에 붙은 클래스 표기는 살림 (같은 회사 다른 주식 구분)
    cls = re.search(r"\b(Class [A-Z]|Series [A-Z])\b", tail)
    if cls and cls.group(1) not in head:
        head += " " + cls.group(1)
    return head


def _clean_industry(raw: str) -> str:
    if not raw:
        return ""
    return _INDUSTRY_SHORT.get(raw.strip(), raw.strip())

# Nasdaq API 오분류 종목 수동 오버라이드 (sector, industry)
_TICKER_OVERRIDE: dict[str, tuple[str, str]] = {
    # Technology → Industrial (Nasdaq이 잘못 분류)
    "GE":   ("Industrial",  "Aerospace"),
    "EMR":  ("Industrial",  "Industrial Mach."),
    "OTIS": ("Industrial",  "Industrial Mach."),
    "ROK":  ("Industrial",  "Industrial Mach."),
    "ETN":  ("Industrial",  "Electrical"),
    # Healthcare → Industrial (3M)
    "MMM":  ("Industrial",  "Industrial Mach."),
    # Technology → Utilities (NextEra Energy)
    "NEE":  ("Utilities",   "Electric Util."),
    "AEP":  ("Utilities",   "Electric Util."),
    "DUK":  ("Utilities",   "Electric Util."),
    "SO":   ("Utilities",   "Electric Util."),
    # 업종 정밀 수정 (섹터는 Technology가 맞음)
    "QCOM": ("Technology",  "Semiconductors"),
    "PANW": ("Technology",  "Cybersecurity"),
    "FTNT": ("Technology",  "Cybersecurity"),
    "CRWD": ("Technology",  "Cybersecurity"),
    "ZS":   ("Technology",  "Cybersecurity"),
    "SNYK": ("Technology",  "Cybersecurity"),
}

def fetch_nasdaq_stocks(min_market_cap_b: float = 0.3) -> list[dict]:
    """
    Nasdaq 스크리너 API로 미국 상장 전체 종목 조회 (단 1회 요청).

    min_market_cap_b: 최소 시가총액 (십억달러). 기본 0.3B = Russell 2000 최소 수준
    반환: STOCKS 형식 딕셔너리 리스트 (가격·시총·섹터 포함)
    실패 시 빈 리스트 반환.
    """
    url = (
        "https://api.nasdaq.com/api/screener/stocks"
        "?tableonly=true&limit=5000&offset=0&download=true"
    )
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
        "Accept": "application/json, text/plain, */*",
    }
    try:
        r = requests.get(url, headers=headers, timeout=20)
        r.raise_for_status()
        rows = r.json()["data"]["rows"]
    except Exception as e:
        log.warning(f"fetch_nasdaq_stocks 실패: {e}")
        return []

    result = []
    for s in rows:
        if s.get("country") != "United States":
            continue

        # 시가총액 파싱
        mc_str = s.get("marketCap") or "0"
        try:
            mc_b = round(float(mc_str) / 1_000_000_000, 2)
        except (ValueError, TypeError):
            mc_b = 0.0
        if mc_b < min_market_cap_b:
            continue

        # 가격 파싱
        price_str = (s.get("lastsale") or "").replace("$", "").replace(",", "")
        try:
            price = round(float(price_str), 2)
        except (ValueError, TypeError):
            price = None
        if not price:
            continue

        # 등락률 파싱
        pct_str = (s.get("pctchange") or "0").replace("%", "")
        try:
            change_pct = round(float(pct_str), 2)
        except (ValueError, TypeError):
            change_pct = 0.0

        change_str = (s.get("netchange") or "0")
        try:
            change = round(float(change_str), 2)
        except (ValueError, TypeError):
            change = 0.0

        # 거래량 파싱
        vol_str = (s.get("volume") or "0").replace(",", "")
        try:
            volume = int(float(vol_str))
        except (ValueError, TypeError):
            volume = 0

        ticker  = _nasdaq_pref_to_yahoo((s.get("symbol") or "").strip())
        if not ticker:
            continue
        name    = (s.get("name") or "").strip()
        sector_raw   = (s.get("sector")   or "")
        industry_raw = (s.get("industry") or "")
        sector   = _NASDAQ_SECTOR.get(sector_raw, sector_raw or "Other")
        industry = _clean_industry(industry_raw) or sector

        # 오분류 종목 오버라이드 적용
        if ticker in _TICKER_OVERRIDE:
            sector, industry = _TICKER_OVERRIDE[ticker]

        country_raw = (s.get("country") or "United States")
        country = "USA" if country_raw == "United States" else country_raw

        result.append({
            "ticker":      ticker,
            "name":        name if is_non_common(ticker, name) else clean_us_name(name),
            "name_ko":     name_ko(ticker),
            "sector":      sector,
            "industry":    industry,
            "country":     country,
            "price":       price,
            "change":      change,
            "change_pct":  change_pct,
            "volume":      volume,
            "market_cap":  mc_b,
            "pe":          None,
            "eps":         None,
            "week52_high": None,
            "week52_low":  None,
            "non_common":  is_non_common(ticker, name),
        })

    result.sort(key=lambda x: x["market_cap"] or 0, reverse=True)
    result = result[:5000]
    log.info(f"Nasdaq stocks 로드 완료: {len(result)}개 (시총 상위 5000개, ${min_market_cap_b}B 이상 필터)")
    return result


def fetch_extra_fields(tickers: list[str], max_workers: int = 40) -> dict[str, dict]:
    """Yahoo Finance v8 chart API로 52W 고저 수집 (병렬 처리).

    PE/EPS는 Yahoo Finance 인증 정책 변경으로 현재 수집 불가.
    반환: {ticker: {"week52_high", "week52_low"}}
    """
    exc_count = 0

    def _fetch_one(ticker: str) -> tuple[str, dict] | None:
        nonlocal exc_count
        url = (
            f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol(ticker)}"
            "?interval=1d&range=1d"
        )
        try:
            r = requests.get(url, headers=YF_HEADERS, timeout=8)
            r.raise_for_status()
            meta = r.json()["chart"]["result"][0]["meta"]
            def _to_float(v):
                try:
                    f = float(v)
                    return None if (math.isnan(f) or math.isinf(f)) else f
                except (TypeError, ValueError):
                    return None
            hi = _to_float(meta.get("fiftyTwoWeekHigh"))
            lo = _to_float(meta.get("fiftyTwoWeekLow"))
            if hi or lo:
                return ticker, {
                    "week52_high": round(hi, 2) if hi else None,
                    "week52_low":  round(lo, 2) if lo else None,
                }
        except Exception:
            exc_count += 1
        return None

    result: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(_fetch_one, t): t for t in tickers}
        for fut in as_completed(futures):
            res = fut.result()
            if res:
                result[res[0]] = res[1]

    exc_note = f", 예외 {exc_count}건" if exc_count else ""
    log.info(f"fetch_extra_fields 완료: {len(result)}/{len(tickers)}개 (52W 데이터{exc_note})")
    return result


def fetch_sp500_list() -> list[dict]:
    """
    Wikipedia에서 S&P 500 구성 종목을 파싱해 기본 종목 딕셔너리 목록으로 반환.
    실패 시 빈 리스트 반환 (호출자가 폴백 처리).

    반환 필드: ticker, name, name_ko, sector, price(None), change(0), change_pct(0),
               volume(0), market_cap(None), pe(None), eps(None),
               week52_high(None), week52_low(None)
    """
    WIKI_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        r = requests.get(WIKI_URL, headers=headers, timeout=15)
        r.raise_for_status()
        parser = _WikiTableParser()
        parser.feed(r.text)

        result = []
        for row in parser.rows:
            if len(row) < 3 or row[0] == "Symbol":
                continue
            ticker  = row[0].replace(".", "-").strip()
            name    = row[1].strip()
            sector_raw = row[2].strip()
            sector  = _SECTOR_MAP.get(sector_raw, sector_raw)
            result.append({
                "ticker":      ticker,
                "name":        name,
                "name_ko":     name_ko(ticker),
                "sector":      sector,
                "price":       None,
                "change":      0.0,
                "change_pct":  0.0,
                "volume":      0,
                "market_cap":  None,
                "pe":          None,
                "eps":         None,
                "week52_high": None,
                "week52_low":  None,
            })
        log.info(f"Wikipedia S&P500 파싱 완료: {len(result)}개 종목")
        return result
    except Exception as e:
        log.warning(f"fetch_sp500_list 실패: {e}")
        return []


def fetch_nasdaq100_list() -> set[str]:
    """Wikipedia에서 Nasdaq-100 구성 종목 티커 Set 반환. 실패 시 빈 set."""
    url = "https://en.wikipedia.org/wiki/Nasdaq-100"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        r = requests.get(url, headers=headers, timeout=15)
        r.raise_for_status()
        parser = _WikiIndexParser()
        parser.feed(r.text)
        for table in parser.tables:
            col = _wiki_find_ticker_col(table)
            if col < 0:
                continue
            tickers = {
                row[col].strip().replace(".", "-")
                for row in table[1:]
                if col < len(row) and row[col].strip() not in ("", "Ticker", "Symbol")
            }
            tickers = {t for t in tickers if 1 <= len(t) <= 6}
            if len(tickers) >= 90:
                log.info(f"Nasdaq-100 Wikipedia 파싱: {len(tickers)}개")
                return tickers
        log.warning("Nasdaq-100 파싱 실패: 적합한 테이블 없음")
        return set()
    except Exception as e:
        log.warning(f"fetch_nasdaq100_list 실패: {e}")
        return set()


def fetch_dow30_list() -> set[str]:
    """Wikipedia에서 Dow Jones 30 구성 종목 티커 Set 반환. 실패 시 빈 set."""
    url = "https://en.wikipedia.org/wiki/Dow_Jones_Industrial_Average"
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    try:
        r = requests.get(url, headers=headers, timeout=15)
        r.raise_for_status()
        parser = _WikiIndexParser()
        parser.feed(r.text)
        for table in parser.tables:
            col = _wiki_find_ticker_col(table, ("symbol", "ticker"))
            if col < 0:
                continue
            tickers = {
                row[col].strip().replace(".", "-")
                for row in table[1:]
                if col < len(row) and row[col].strip() not in ("", "Symbol", "Ticker")
            }
            tickers = {t for t in tickers if 1 <= len(t) <= 5}
            if 25 <= len(tickers) <= 35:
                log.info(f"Dow 30 Wikipedia 파싱: {len(tickers)}개")
                return tickers
        log.warning("Dow 30 파싱 실패: 적합한 테이블 없음")
        return set()
    except Exception as e:
        log.warning(f"fetch_dow30_list 실패: {e}")
        return set()


def fetch_russell2000_iwm() -> set[str]:
    """iShares IWM ETF CSV에서 Russell 2000 구성 종목 파싱. 실패 시 빈 set.

    iShares CSV 구조:
      - 상단 몇 줄: 펀드 메타데이터
      - 'Ticker' 헤더 행 이후: 실제 종목 데이터
    """
    sess = requests.Session()
    sess.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9",
    })
    # 쿠키 확보
    try:
        sess.get(
            "https://www.ishares.com/us/products/239726/ishares-russell-2000-etf",
            timeout=15,
        )
    except Exception:
        pass

    csv_url = (
        "https://www.ishares.com/us/products/239726/IWM"
        "/1467271812596.ajax?tab=all&fileType=csv"
    )
    try:
        r = sess.get(csv_url, timeout=30)
        r.raise_for_status()
    except Exception as e:
        log.warning(f"fetch_russell2000_iwm 다운로드 실패: {e}")
        return set()

    tickers: set[str] = set()
    ticker_col = -1
    asset_col  = -1

    for line in r.text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        parts = [p.strip().strip('"') for p in stripped.split(",")]

        # 헤더 행 탐색
        if ticker_col == -1:
            lower = [p.lower() for p in parts]
            if "ticker" in lower:
                ticker_col = lower.index("ticker")
                asset_col  = lower.index("asset class") if "asset class" in lower else -1
            continue

        # 데이터 행: Equity만 처리
        if ticker_col >= len(parts):
            continue
        if asset_col >= 0 and asset_col < len(parts):
            if "equity" not in parts[asset_col].lower():
                continue
        t = parts[ticker_col].replace(".", "-").upper()
        if t and 1 <= len(t) <= 5 and re.match(r'^[A-Z][A-Z0-9\-]*$', t):
            tickers.add(t)

    if len(tickers) >= 1500:
        log.info(f"Russell 2000 IWM CSV 파싱: {len(tickers)}개")
        return tickers

    log.warning(f"IWM CSV 결과 부족: {len(tickers)}개 (1500 미만) — 폴백 사용")
    return set()


# ── 국내주식 가격 배치 수집 ────────────────────────────────────────────────────
_kr_tls = threading.local()


def _kr_session() -> requests.Session:
    """스레드별 Session 재사용 -- 종목마다 TLS 핸드셰이크를 새로 하지 않아 CPU·지연이 줄어든다
    (저사양 호스팅에서 3천여 종목을 5분 안에 돌리기 위함)."""
    s = getattr(_kr_tls, "session", None)
    if s is None:
        s = requests.Session()
        s.headers.update(YF_HEADERS)
        _kr_tls.session = s
    return s


def _fetch_kr_price_one(stock: dict) -> tuple[dict, str]:
    """반환: (행, 상태). 상태: "ok" | "429"(Yahoo 요청 제한) | "fail". ok가 아니면 행은 입력 그대로."""
    ticker = stock["ticker"]
    try:
        url = (
            f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol(ticker)}"
            f"?interval=1d&range=2d"
        )
        r = _kr_session().get(url, timeout=8)
        if r.status_code == 429:
            return dict(stock), "429"
        r.raise_for_status()
        data  = r.json()
        res   = data["chart"]["result"][0]
        meta  = res["meta"]
        price = meta.get("regularMarketPrice") or meta.get("previousClose", 0) or 0
        if not price:
            # 현재가를 못 얻은 응답으로 기존 값을 0원으로 덮어쓰지 않는다
            return dict(stock), "fail"
        prev  = meta.get("chartPreviousClose") or meta.get("previousClose", price) or price
        chg   = (price - prev) if price else 0
        chg_pct = round((chg / prev * 100), 2) if (prev and price) else 0.0
        # KRX 상하한가 ±30% 초과는 stale chartPreviousClose(거래정지 종목 등) 오류로 판단해 무시
        if abs(chg_pct) > 30:
            chg, chg_pct = 0, 0.0
        vol   = meta.get("regularMarketVolume", 0) or 0
        # v8 chart API는 KR 종목의 marketCap을 반환하지 않으므로 base 값 유지
        cap   = meta.get("marketCap", 0) or stock.get("market_cap", 0) or 0
        # 52W High/Low는 v8 meta에서 제공됨
        w52h  = meta.get("fiftyTwoWeekHigh",  0) or stock.get("week52_high", 0) or 0
        w52l  = meta.get("fiftyTwoWeekLow",   0) or stock.get("week52_low",  0) or 0
        # EPS는 base(스크립트 수집 시점) 값을 고정 앵커로 유지, PER은 현재가/EPS로 실시간 재계산
        # (EPS가 없거나 0이면 — 예: 적자기업 — base PER을 그대로 유지)
        eps = stock.get("eps", 0) or 0
        per = round(price / eps, 1) if eps > 0 and price > 0 else (stock.get("pe", 0) or 0)
        row   = dict(stock)
        row.update(price=price, change=round(chg, 0),
                   change_pct=chg_pct, volume=vol, market_cap=cap,
                   week52_high=w52h, week52_low=w52l, pe=per, eps=eps,
                   updated_at=int(time.time()))   # 실제로 갱신된 행 표시 (없으면 파일 기준 옛 값)
        return row, "ok"
    except Exception:
        return dict(stock), "fail"


def fetch_kr_prices(base_stocks: list[dict], max_workers: int = 25,
                    chunk_size: int = 400, on_progress=None) -> list[dict]:
    """kr_stocks.json 기반 종목 목록에 Yahoo Finance 가격을 채워 반환.

    시가총액 큰 종목부터 chunk_size개씩 갱신하고, chunk가 끝날 때마다 on_progress(행 목록 복사본)를
    호출한다. 느린 서버에서 전체가 늦어져도 대형주(히트맵 KOSPI200·KOSDAQ150 등)는 먼저 최신화된다.
    반환 목록의 순서는 입력 순서와 같고, 실패한 종목은 입력 값을 그대로 유지한다.
    """
    rows  = [dict(s) for s in base_stocks]
    order = sorted(range(len(rows)),
                   key=lambda i: _safe(rows[i].get("market_cap"), 0) or 0, reverse=True)
    total = len(rows)
    ok = fail = limited = 0
    t0 = time.time()

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        for start in range(0, total, chunk_size):
            idxs = order[start:start + chunk_size]
            futs = {ex.submit(_fetch_kr_price_one, rows[i]): i for i in idxs}
            chunk_limited = 0
            for fut in as_completed(futs):
                row, status = fut.result()
                if status == "ok":
                    rows[futs[fut]] = row
                    ok += 1
                else:
                    fail += 1
                    if status == "429":
                        limited += 1
                        chunk_limited += 1
            if on_progress:
                try:
                    on_progress(list(rows))
                except Exception as e:
                    log.warning(f"fetch_kr_prices on_progress 오류: {e}")
            if chunk_limited > len(idxs) * 0.3:
                time.sleep(3)   # Yahoo 요청 제한이 잦으면 잠깐 쉬었다가 다음 chunk 진행

    elapsed = time.time() - t0
    log.info(f"fetch_kr_prices: 성공 {ok}/{total}, 실패 {fail} (429 제한 {limited}건), {elapsed:.0f}초")
    if fail:
        log.warning(f"fetch_kr_prices: {fail}/{total}개 실패 (기존 값 유지)")
    return rows


# ── 국내주식 실시간 시세·지수 (네이버) ──────────────────────────────────────────
def fetch_kr_quotes_naver() -> dict[str, dict]:
    """국내 전 종목 현재 시세 (네이버 국내 시총 목록 KOSPI·KOSDAQ, 100개씩 약 44페이지). 장중 실시간 값.
    Yahoo(fetch_kr_prices)는 3,900여 건 개별 요청이라 한 바퀴가 느리고, 전일 종가·시가총액이 네이버와 달랐음
    (11-06: 삼성전자 시총 1,838조 vs 실제 약 1,178조). 반환: {종목코드: {price, change, change_pct, volume, market_cap(원)}}"""
    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    result: dict[str, dict] = {}
    not_krx: dict[str, str] = {}   # 넥스트레이드 가격이 들어온 종목 {야후 티커: 코드} (거래정지 종목은 제외 — 가격 그대로)
    regular, n_ext = regular_session_now("KR"), 0
    t0 = time.time()
    for mkt in ("KOSPI", "KOSDAQ"):
        page = 1
        while page <= 60:   # 안전장치 (KOSPI 약 25페이지)
            try:
                r = session.get(f"https://m.stock.naver.com/api/stocks/marketValue/{mkt}",
                                params={"page": page, "pageSize": 100}, timeout=15)   # pageSize는 100까지만 허용
                r.raise_for_status()
                d = r.json()
            except Exception as e:
                log.warning(f"fetch_kr_quotes_naver {mkt} {page}페이지 실패: {e}")
                break
            stocks = d.get("stocks") or []
            for s in stocks:
                code, price = s.get("itemCode"), _naver_num(s.get("closePrice"))
                if not code or not price:
                    continue
                ext = _naver_ext(s, regular)
                if (not ext and not _naver_is_krx(s)
                        and (s.get("tradeStopType") or {}).get("name") != "HALTED"):
                    not_krx[f"{code}.{'KS' if mkt == 'KOSPI' else 'KQ'}"] = code
                mv = _naver_num(s.get("marketValue"))   # 억원 단위 (삼성전자 11,780,251 = 약 1,178조)
                if ext:   # 정규장 밖: 넥스트레이드 프리·애프터 가격이 현재가 (11-20, 시총도 같은 비율로)
                    n_ext += 1
                    result[code] = {
                        "price":      ext["price"],
                        "change":     ext["change"],
                        "change_pct": ext["change_pct"],
                        "volume":     int(_naver_num(s.get("accumulatedTradingVolume")) or 0),
                        "value":      _naver_num(s.get("accumulatedTradingValueRaw")) or 0.0,   # 실제 거래대금 누적(원, 11-23)
                        "market_cap": int(mv * 1e8 * ext["price"] / price) if mv else None,
                        "kind":       s.get("stockEndType") or "stock",
                        **{k: ext[k] for k in _NO_EXT},
                    }
                    continue
                result[code] = {
                    "price":      price,
                    "change":     _naver_num(s.get("compareToPreviousClosePrice")) or 0.0,
                    "change_pct": _naver_num(s.get("fluctuationsRatio")) or 0.0,
                    "volume":     int(_naver_num(s.get("accumulatedTradingVolume")) or 0),
                    "value":      _naver_num(s.get("accumulatedTradingValueRaw")) or 0.0,   # 실제 거래대금 누적(원, 11-23)
                    "market_cap": int(mv * 1e8) if mv else None,
                    "kind":       s.get("stockEndType") or "stock",   # 주식·ETF·ETN 구분 (11-06: ETF 856·ETN 324개가 섞여 있었음)
                    **_NO_EXT,
                }
            if not stocks or page * 100 >= (d.get("totalCount") or 0):
                break
            page += 1
            time.sleep(0.2)
    if not_krx:
        # 목록에 시간외 정보(overMarketPriceInfo)가 없는데 정규장 밖인 종목 — 11-20 확인: 그중 1,257개는 closePrice가
        # 넥스트레이드 체결가(삼성전자우 158,500 / KRX 157,500)이고 등락은 전일 KRX 종가 기준이라 둘이 맞물린다
        # (대한항공 32,650 − 1,350 = 전일 31,300). 목록의 시각은 생성 시각이라, 종목별 실시간 시세의 체결 시각으로
        # 정규장 밖 체결(= 시간외 가격)인지 가려 라벨만 단다. 가격·등락은 네이버 값 그대로가 현재가.
        n_rt = 0
        for x in _naver_rt_datas("domestic/stock", list(not_krx.values())):
            q = result.get(x.get("itemCode"))
            if not q:
                continue
            ext = _kr_rt_ext(x, regular)
            if ext:
                if q.get("market_cap") and q["price"]:
                    q["market_cap"] = int(q["market_cap"] * ext["price"] / q["price"])
                q.update(ext)
                n_rt += 1
                n_ext += 1
        log.info(f"fetch_kr_quotes_naver: 목록에 시간외 정보가 없는 {len(not_krx)}종목 중 {n_rt}개 시간외 가격 (실시간 시세로 확인)")
    log.info(f"fetch_kr_quotes_naver: {len(result)}종목 (시간외 가격 {n_ext}), {time.time() - t0:.0f}초")
    return result


def _naver_is_krx(x: dict) -> bool:
    """네이버 국내 시세의 closePrice가 KRX 가격인지 — 체결 시각이 09:00~15:30일 때만.
    15:30 이후(넥스트레이드 애프터마켓 ~20:00)·09:00 전(프리마켓)에는 closePrice가 넥스트레이드 체결가이고
    등락폭만 KRX 전일 종가 기준이라 둘이 섞인다(11-17 확인: 삼성전자 11-16 네이버 195,000 / KRX 196,800).
    시총 목록(marketValue)의 localTradedAt은 체결 시각이 아니라 목록 생성 시각이라 장 밖이면 전 종목이 해당된다.
    overMarketPriceInfo 유무로는 못 가른다(목록에 그 정보가 없는 종목도 20:00까지 넥스트레이드 체결가가 들어옴)."""
    hm = str(x.get("localTradedAt") or "")[11:16]
    return "09:00" <= hm <= "15:30"


_kr_close_memo: dict[str, tuple[float, dict]] = {}   # {야후 티커: (받은 시각, 값)} — 10분간 재사용


def fetch_kr_close_yahoo(tickers: list[str]) -> dict[str, dict]:
    """국내 종목 KRX 종가 (야후 spark, 한 요청 20종목·키 불필요). 장 밖에 네이버 가격을 대신할 때 쓴다.
    반환: {야후 티커(005930.KS): {price, prev, change, change_pct}}, 실패한 종목은 빠진다."""
    now, out, need = time.time(), {}, []
    for t in tickers:
        m = _kr_close_memo.get(t)
        if m and now - m[0] < 600:
            out[t] = m[1]
        else:
            need.append(t)

    def _one(chunk: list[str]) -> dict:
        got = {}
        try:
            r = requests.get("https://query1.finance.yahoo.com/v7/finance/spark",
                             params={"symbols": ",".join(chunk), "range": "1d", "interval": "1d"},
                             headers=YF_HEADERS, timeout=10)
            r.raise_for_status()
            for x in (r.json().get("spark") or {}).get("result") or []:
                meta = ((x.get("response") or [{}])[0] or {}).get("meta") or {}
                p, prev = _safe(meta.get("regularMarketPrice")), _safe(meta.get("chartPreviousClose"))
                if p and prev:
                    got[x.get("symbol")] = {"price": round(p, 2), "prev": round(prev, 2), "change": round(p - prev, 2),
                                            "change_pct": round((p - prev) / prev * 100, 2)}
        except Exception as e:
            log.warning(f"fetch_kr_close_yahoo 실패({chunk[0]} 외 {len(chunk) - 1}개): {e}")
        time.sleep(0.2)
        return got

    chunks = [need[i:i + 20] for i in range(0, len(need), 20)]   # 21개부터 400 오류
    with ThreadPoolExecutor(max_workers=5) as ex:
        for got in ex.map(_one, chunks):
            for t, v in got.items():
                _kr_close_memo[t] = (now, v)
                out[t] = v
    return out


def fetch_kr_indices_naver() -> dict[str, dict]:
    """코스피·코스닥 실시간 지수 (네이버 polling, 요청 1번). Yahoo ^KS11/^KQ11은 등락률이 틀렸음
    (11-06 코스닥: Yahoo -3.69% vs 실제 -5.11%). 반환: {"KOSPI": {value, change, change_pct}, ...}, 실패 시 {}"""
    try:
        r = requests.get("https://polling.finance.naver.com/api/realtime/domestic/index/KOSPI,KOSDAQ",
                         headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}, timeout=8)
        r.raise_for_status()
        out = {}
        for x in r.json().get("datas") or []:
            v = _naver_num(x.get("closePrice"))
            if x.get("itemCode") in ("KOSPI", "KOSDAQ") and v:
                out[x["itemCode"]] = {"value": v,
                                      "change": _naver_num(x.get("compareToPreviousClosePrice")) or 0.0,
                                      "change_pct": _naver_num(x.get("fluctuationsRatio")) or 0.0}
        return out
    except Exception as e:
        log.warning(f"fetch_kr_indices_naver 실패: {e}")
        return {}


# ── 화면 종목 실시간 시세 (네이버 polling, 10초) ──────────────────────────────
_NAVER_RT = "https://polling.finance.naver.com/api/realtime"
_NAVER_RT_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}


def _naver_rt_datas(path: str, codes: list[str]) -> list[dict]:
    """네이버 실시간 시세 — 한 요청에 100개까지 (11-06 확인). 실패한 묶음은 건너뛴다."""
    out = []
    for i in range(0, len(codes), 100):
        try:
            r = requests.get(f"{_NAVER_RT}/{path}/" + ",".join(codes[i:i + 100]),
                             headers=_NAVER_RT_HEADERS, timeout=8)
            r.raise_for_status()
            out.extend(r.json().get("datas") or [])
        except Exception as e:
            log.warning(f"naver realtime {path} 실패: {e}")
    return out


# ── 시간외(프리·애프터) 현재가 (11-20) ─────────────────────────────────────────
# 가격 칸은 "지금 마지막으로 거래된 가격" — 정규장 밖이면 네이버 overMarketPriceInfo(국내 넥스트레이드 프리 08:00~08:50·
# 애프터 15:30~20:00, 미국 프리 04:00~09:30·애프터 16:00~20:00 뉴욕)의 가격을 쓰고 session에 "pre"/"after"를 단다.
# 등락은 네이버 값(전일 정규장 종가 대비, 국내 11-19 확인: 삼성전자 애프터 197,300 = 전일 194,700 + 2,600).
# 일봉·신호는 정규장 값을 그대로 쓴다(이 값은 현재가 표시 전용).
def regular_session_now(market: str) -> bool:
    """시계 기준 정규장 시간인지 (평일 국내 09:00~15:30 KST, 미국 09:30~16:00 뉴욕). 휴장일은 marketStatus로 따로 거른다."""
    from zoneinfo import ZoneInfo
    if market == "KR":
        t, start, end = datetime.now(ZoneInfo("Asia/Seoul")), 9 * 60, 15 * 60 + 30
    else:
        t, start, end = datetime.now(ZoneInfo("America/New_York")), 9 * 60 + 30, 16 * 60
    hm = t.hour * 60 + t.minute
    return t.weekday() < 5 and start <= hm < end


def _kr_ext_open(sess: str) -> bool:
    """넥스트레이드 프리(08:00~08:50)·애프터(15:30~20:00)가 지금 진행 중인지 (평일 KST 시계 기준)."""
    from zoneinfo import ZoneInfo
    t = datetime.now(ZoneInfo("Asia/Seoul"))
    hm = t.hour * 60 + t.minute
    if t.weekday() >= 5:
        return False
    return (8 * 60 <= hm < 8 * 60 + 50) if sess == "pre" else (15 * 60 + 30 <= hm < 20 * 60)


def _naver_ext(x: dict, regular: bool) -> dict | None:
    """정규장 밖이면 시간외 현재가 {price, change, change_pct, session, session_open, session_at}, 아니면 None.
    regular: 정규장 시간인지(regular_session_now). 정규장 시간이어도 marketStatus가 OPEN이 아니면(휴장일) 시간외 값을 쓴다."""
    if regular and x.get("marketStatus") in (None, "OPEN"):
        return None
    o = x.get("overMarketPriceInfo") or {}
    typ = {"PRE_MARKET": "pre", "AFTER_MARKET": "after"}.get(o.get("tradingSessionType"))
    p = _naver_num(o.get("overPrice"))
    if not typ or not p:
        return None
    # 등락 = 전일 정규장 종가 대비 (11-21). 네이버 시간외 등락은 국내는 전일 종가, 미국 애프터는 "당일 정규장 종가" 대비라
    # (NVDA 11-20 정규 −14%인데 애프터 +3.47%만 보임) 직접 계산: 애프터 기준 = 정규 종가 − 정규 등락, 프리 기준 = 정규 종가.
    c, cc = _naver_num(x.get("closePrice")), _naver_num(x.get("compareToPreviousClosePrice"))
    base = (c if typ == "pre" else c - cc) if c and cc is not None else None
    if base and base > 0:
        change, pct = round(p - base, 4), round((p / base - 1) * 100, 2)
    else:
        change = _naver_num(o.get("compareToPreviousClosePrice")) or 0.0
        pct = _naver_num(o.get("fluctuationsRatio")) or 0.0
    return {"price": p, "change": change, "change_pct": pct,
            "session": typ, "session_open": o.get("overMarketStatus") == "OPEN",
            "session_at": str(o.get("localTradedAt") or "")[:16]}


_NO_EXT = {"session": "", "session_open": False, "session_at": ""}


def _kr_rt_ext(x: dict, regular: bool) -> dict | None:
    """국내 실시간 시세 한 종목의 시간외 현재가. overMarketPriceInfo가 있으면 그것, 없어도 체결 시각이 정규장 밖이면
    closePrice(넥스트레이드 체결가, 등락은 전일 KRX 종가 기준 — 11-20 확인)를 시간외 가격으로.
    정규장 체결·KRX 확정 종가·거래정지면 None (closePrice가 곧 정규장 값)."""
    ext = _naver_ext(x, regular)
    if ext or _naver_is_krx(x):
        return ext
    p = _naver_num(x.get("closePrice"))
    at = str(x.get("localTradedAt") or "")
    if not p or len(at) < 16 or (x.get("tradeStopType") or {}).get("name") == "HALTED":
        return None
    # 장 시작 전(PREOPEN, 08:00~09:00)엔 네이버가 모든 종목의 체결 시각을 "지금"으로 준다 → 시간외 정보가 없는 종목은
    # 프리마켓 거래가 없는 것(11-20 08:42: KODEX 200 등 4,199종목에 '프리'가 잘못 붙었음)
    if x.get("marketStatus") == "PREOPEN":
        return None
    # KRX에서만 거래되는 종목(ETF 등 1,554개, 11-20)은 장 마감 뒤 KRX 확정 종가를 closePriceSendTime(16:30)에 받는다 → 정규장 값
    send = str((x.get("stockExchangeType") or {}).get("closePriceSendTime") or "1630")
    if at[11:16] == f"{send[:2]}:{send[2:4]}":
        return None
    sess = "pre" if at[11:16] < "09:00" else "after"
    return {"price": p,
            "change": _naver_num(x.get("compareToPreviousClosePrice")) or 0.0,
            "change_pct": _naver_num(x.get("fluctuationsRatio")) or 0.0,
            "session": sess, "session_open": _kr_ext_open(sess), "session_at": at[:16]}


def _naver_rt_quote(x: dict) -> dict | None:
    price = _naver_num(x.get("closePrice"))
    if not price:
        return None
    return {"price": price,
            "change": _naver_num(x.get("compareToPreviousClosePrice")) or 0.0,
            "change_pct": _naver_num(x.get("fluctuationsRatio")) or 0.0,
            "volume": int(_naver_num(x.get("accumulatedTradingVolume")) or 0)}


def fetch_rt_kr(tickers: list[str]) -> dict[str, dict]:
    """국내 종목(005930.KS 등) 실시간 시세 — KRX 정규장 값만. 반환: {티커: {price, change, change_pct, volume}}"""
    by_code = {t.split(".")[0]: t for t in tickers}
    regular = regular_session_now("KR")
    out = {}
    for x in _naver_rt_datas("domestic/stock", list(by_code)):
        t, q = by_code.get(x.get("itemCode")), _naver_rt_quote(x)
        if not t or not q:
            continue
        ext = _kr_rt_ext(x, regular)   # 정규장 밖: 넥스트레이드 프리·애프터 가격이 현재가 (11-20)
        out[t] = {**q, **(ext or _NO_EXT)}
    return out


def fetch_rt_us(reuters_to_ticker: dict[str, str]) -> dict[str, dict]:
    """미국 종목 실시간 시세. reuters_to_ticker: {"AAPL.O": "AAPL", ...} (로이터 코드는 시장 목록에서 얻은 값)."""
    regular = regular_session_now("US")
    out = {}
    for x in _naver_rt_datas("worldstock/stock", list(reuters_to_ticker)):
        q, t = _naver_rt_quote(x), reuters_to_ticker.get(x.get("reutersCode"))
        if q and t:
            out[t] = {**q, **(_naver_ext(x, regular) or _NO_EXT)}
    return out


def fetch_us_indices_naver() -> dict[str, dict]:
    """S&P 500·나스닥·다우 실시간 지수. 반환 키는 앱 지수 이름("S&P 500", "NASDAQ", "Dow Jones")."""
    names = {".INX": "S&P 500", ".IXIC": "NASDAQ", ".DJI": "Dow Jones"}
    out = {}
    for x in _naver_rt_datas("worldstock/index", list(names)):
        v, n = _naver_num(x.get("closePrice")), names.get(x.get("reutersCode"))
        if v and n:
            out[n] = {"value": v, "change": _naver_num(x.get("compareToPreviousClosePrice")) or 0.0,
                      "change_pct": _naver_num(x.get("fluctuationsRatio")) or 0.0}
    return out


# ── 국내주식 PER/EPS (네이버 integration API, 1일 1회) ─────────────────────────
def kr_code(s) -> str:
    """국내 티커·코드 → 6자리 종목코드 ("005930.KS" → "005930", "0126z0" → "0126Z0").
    2024년부터 KRX 신규 상장은 영문이 섞인 코드(삼성에피스홀딩스 0126Z0 등)라 숫자만 남기면 안 된다(11-09)."""
    return re.sub(r"[^0-9A-Z]", "", str(s or "").split(".")[0].upper())[:6]


def _naver_num(s) -> float | None:
    """네이버 표시값("22,292원", "9.89배", "N/A", "-")을 숫자로. 파싱 불가면 None."""
    m = re.search(r"-?[\d,]+(?:\.\d+)?", str(s or ""))
    if not m:
        return None
    try:
        return float(m.group().replace(",", ""))
    except ValueError:
        return None


def _fetch_kr_per_eps_one(session: requests.Session, code: str) -> dict | None:
    try:
        r = session.get(f"https://m.stock.naver.com/api/stock/{code}/integration", timeout=8)
        if r.status_code != 200:
            return None
        info = {i.get("code"): i.get("value") for i in r.json().get("totalInfos", [])}
        if "eps" not in info and "per" not in info:
            return None   # ETF 등 PER/EPS 항목 자체가 없는 종목
        return {"pe": _naver_num(info.get("per")) or 0, "eps": _naver_num(info.get("eps")) or 0}
    except Exception:
        return None


def fetch_kr_per_eps(codes: list[str], max_workers: int = 8) -> dict[str, dict]:
    """국내주식 최신 PER/EPS(최근 4분기 합산 기준) 수집. 반환: {code: {"pe": float, "eps": float}}.

    finance.naver.com/sise/sise_market_sum.naver(scripts/fetch_kr_stocks.py의 PER 소스)가
    네이버 개편으로 폐기돼(302 → stock.naver.com SPA), 수급과 같은 모바일 JSON API로 대체.
    적자기업은 PER이 "N/A"라 pe=0, eps는 음수 그대로 — 가격 갱신 쪽에서 eps>0일 때만 PER을 재계산한다.
    조회 실패 종목은 결과에서 빠진다(호출부가 기존 값 유지).
    """
    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    result: dict[str, dict] = {}
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = {ex.submit(_fetch_kr_per_eps_one, session, c): c for c in codes}
        for fut in as_completed(futs):
            v = fut.result()
            if v is not None:
                result[futs[fut]] = v
    log.info(f"fetch_kr_per_eps: {len(result)}/{len(codes)}개, {time.time() - t0:.0f}초")
    return result


# ── 국내주식 수급 동향 ────────────────────────────────────────────────────────
def fetch_kr_investor(code: str) -> list[dict]:
    """
    국내주식 수급 동향: 외국인·기관·개인 최근 5일 순매수(주) 반환.
    네이버 모바일 증권 내부 API 사용(UTF-8 JSON).
    URL: https://m.stock.naver.com/api/stock/{code}/integration
    기존엔 finance.naver.com/item/frgn.naver(HTML 테이블)를 정규식 파싱했으나,
    네이버가 이 URL을 폐기(Next.js SPA로 개편, HTTP 410/구조변경)해 완전히 깨짐
    — 2026-10-31 새 API로 교체. individual(개인)도 기존 근사값(-(foreign+institution))
    대신 API가 직접 제공하는 값으로 정확도 향상.
    """
    try:
        url = f"https://m.stock.naver.com/api/stock/{code}/integration"
        resp = requests.get(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        }, timeout=8)
        if resp.status_code != 200:
            log.warning(f"KR 수급(네이버) HTTP {resp.status_code} code={code}")
            return []
        data = resp.json()

        def to_int(s):
            try:
                return int(str(s).replace(',', '').replace('+', '')) if s else 0
            except ValueError:
                return 0

        rows = []
        for d in data.get("dealTrendInfos", [])[:5]:
            bizdate = d.get("bizdate", "")
            if len(bizdate) != 8:
                continue
            rows.append({
                "date":        f"{bizdate[:4]}.{bizdate[4:6]}.{bizdate[6:]}",
                "foreign":     to_int(d.get("foreignerPureBuyQuant")),
                "institution": to_int(d.get("organPureBuyQuant")),
                "individual":  to_int(d.get("individualPureBuyQuant")),
            })

        if not rows:
            log.warning(f"KR 수급(네이버) 0건 code={code} status={resp.status_code} len={len(resp.text)}")
        return rows
    except Exception as e:
        log.warning(f"KR investor fetch failed ({code}): {e}")
        return []


def get_kr_investor_leaders(pool: list[dict], limit: int = 15, max_workers: int = 10) -> dict:
    """11번: KR 시총 상위 풀(pool)에서 외국인 순매수/순매도 상위 종목 스캔.
    종목당 네이버 페이지 1회 조회 — 배치 규모라 워커 수를 보수적으로 제한."""
    def _one(stock: dict) -> dict | None:
        code = kr_code(stock["ticker"])
        if not code:
            return None
        rows = fetch_kr_investor(code)
        if not rows:
            return None
        foreign = rows[0].get("foreign", 0)
        if not foreign:
            return None
        return {
            "ticker":      stock["ticker"],
            "name":        stock.get("name_ko") or stock.get("name") or stock["ticker"],
            "sector":      stock.get("sector"),
            "price":       stock.get("price"),
            "change_pct":  stock.get("change_pct"),
            "market_cap":  stock.get("market_cap") or 0,
            "foreign_net": foreign,
        }

    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = [ex.submit(_one, s) for s in pool]
        for fut in as_completed(futures):
            r = fut.result()
            if r:
                results.append(r)

    buy  = sorted((r for r in results if r["foreign_net"] > 0), key=lambda r: -r["foreign_net"])[:limit]
    sell = sorted((r for r in results if r["foreign_net"] < 0), key=lambda r: r["foreign_net"])[:limit]
    log.info(f"get_kr_investor_leaders: {len(results)}/{len(pool)}개 수급 데이터 확보")
    return {"buy": buy, "sell": sell}


# ── 국내주식 종목별 뉴스 ──────────────────────────────────────────────────────
def fetch_kr_stock_news(code: str, limit: int = 8) -> list[dict]:
    """국내 종목 뉴스 — 네이버 증권 모바일 API(키 불필요, 네이버가 종목에 묶어 둔 기사).
    11-18 교체: 예전 finance.naver.com/item/news_news.naver HTML은 410으로 폐기돼 Google 뉴스로 대체되며
    광고성 기사(주가 전망 홍보 등)가 섞였음. 응답은 묶음(cluster) 목록이고 각 묶음의 items에 기사가 있다.
    감성분석 없음(VADER는 한글 미지원). 반환: {"title", "source", "time", "url"}"""
    code = kr_code(code)
    if not code:
        return []
    try:
        r = requests.get(f"https://m.stock.naver.com/api/news/stock/{code}?pageSize={max(limit, 10)}&page=1",
                         headers=_NAVER_RT_HEADERS, timeout=8)
        r.raise_for_status()
        clusters = r.json() or []
    except Exception as e:
        log.warning(f"KR 종목 뉴스(네이버 모바일) 실패 {code}: {e}")
        return []
    kst = timezone(timedelta(hours=9))
    out, seen = [], set()
    for c in clusters:
        for it in (c.get("items") or []):
            title = html.unescape(str(it.get("titleFull") or it.get("title") or "")).strip()
            if not title or title in seen:
                continue
            oid, aid = it.get("officeId"), it.get("articleId")
            url = it.get("mobileNewsUrl") or (f"https://n.news.naver.com/mnews/article/{oid}/{aid}" if oid and aid else "")
            if not url.startswith("http"):
                continue
            dt = str(it.get("datetime") or "")
            try:
                pub = datetime.strptime(dt[:12], "%Y%m%d%H%M").replace(tzinfo=kst)
                when = _time_ago(time.gmtime(min(pub.timestamp(), time.time())))
            except ValueError:
                when = ""
            seen.add(title)
            out.append({"title": title, "source": html.unescape(str(it.get("officeName") or "네이버")),
                        "time": when, "url": url})
            if len(out) >= limit:
                return out
    if not out:
        log.info(f"KR 종목 뉴스(네이버 모바일) 0건 code={code}")
    return out


_NAVER_ID_ENV, _NAVER_SECRET_ENV = "NAVER_CLIENT_ID", "NAVER_CLIENT_SECRET"


def _load_naver_credentials() -> tuple[str, str]:
    """네이버 검색 API 키(Client ID, Client Secret)를 읽는다. 없으면 ("", "").
    우선순위: 환경변수 -> naver-client.txt(1행 ID, 2행 Secret 또는 'ID:Secret') -> 
    naver-client-id.txt + naver-client-secret.txt. 파일은 api/ 또는 /etc/secrets/ 에서 찾는다."""
    cid, sec = os.environ.get(_NAVER_ID_ENV, "").strip(), os.environ.get(_NAVER_SECRET_ENV, "").strip()
    if cid and sec:
        return cid, sec

    def _read(name: str) -> str:
        path = _resolve_api_file(name)
        try:
            with open(path, encoding="utf-8") as f:
                return f.read().strip()
        except OSError:
            return ""

    for name in ("naver-client.txt", "naver.txt", "naver-api.txt"):
        raw = _read(name)
        if raw:
            # 줄마다 'Client ID: xxx' / 'secret=xxx' 같은 라벨이 붙어 있어도 값만 취한다
            lines = [re.split(r"[:=]", ln)[-1].strip().strip("\"'") for ln in raw.splitlines() if ln.strip()]
            lines = [x for x in lines if x]
            if len(lines) == 1:                       # 'ID,Secret' 한 줄 형식
                lines = [x.strip() for x in re.split(r"[,\s]+", lines[0]) if x.strip()]
            if len(lines) >= 2:
                return lines[0], lines[1]
    cid, sec = _read("naver-client-id.txt"), _read("naver-client-secret.txt")
    return (cid, sec) if cid and sec else ("", "")


def fetch_kr_stock_news_naver_api(name: str, limit: int = 5) -> list[dict]:
    """네이버 검색 API(공식, 뉴스)로 종목명 뉴스 검색. 키가 없으면 [] (조용히 스킵).
    반환 형식은 fetch_kr_stock_news와 같다: {"title", "source", "time", "url"}."""
    if not name:
        return []
    cid, sec = _load_naver_credentials()
    if not cid:
        log.warning("KR 뉴스(네이버 검색API) 키 없음 -- Secret File naver-client.txt(1행 ID, 2행 Secret) 또는 "
                    "환경변수 NAVER_CLIENT_ID/NAVER_CLIENT_SECRET 확인")
        return []
    import html as _html
    import urllib.parse
    from email.utils import parsedate_to_datetime
    try:
        r = requests.get(
            "https://openapi.naver.com/v1/search/news.json",
            params={"query": name, "display": max(limit * 2, 10), "sort": "date"},
            headers={"X-Naver-Client-Id": cid, "X-Naver-Client-Secret": sec},
            timeout=8,
        )
        if r.status_code != 200:
            log.warning(f"KR 뉴스(네이버 검색API) HTTP {r.status_code} name={name} body={r.text[:120]}")
            return []
        kst = timezone(timedelta(hours=9))
        result, seen = [], set()
        for it in r.json().get("items", []):
            title = _html.unescape(re.sub(r"<[^>]+>", "", it.get("title", ""))).strip()
            if not title or title in seen:
                continue
            seen.add(title)
            link = it.get("originallink") or it.get("link") or ""
            host = urllib.parse.urlparse(link).netloc.lower()
            source = re.sub(r"^(www|news|m)\.", "", host) or "네이버뉴스"
            try:
                when = parsedate_to_datetime(it.get("pubDate", "")).astimezone(kst).strftime("%Y.%m.%d %H:%M")
            except Exception:
                when = ""
            result.append({"title": title, "source": source, "time": when,
                           "url": it.get("link") or link})
            if len(result) >= limit:
                break
        if not result:
            log.warning(f"KR 뉴스(네이버 검색API) 0건 name={name} items={len(r.json().get('items', []))}")
        return result
    except Exception as e:
        log.warning(f"KR 뉴스(네이버 검색API) 조회 실패 {name}: {e}")
        return []


def fetch_kr_stock_news_google(name: str, limit: int = 5) -> list[dict]:
    """종목명으로 Google News RSS(한국어) 검색 -- 네이버가 해외 IP에서 막힐 때의 대체 소스(키 불필요).
    반환 형식은 fetch_kr_stock_news와 같다: {"title", "source", "time", "url"}."""
    if not name:
        return []
    import urllib.parse
    try:
        q   = urllib.parse.quote(f"{name} 주식 when:7d")
        url = f"https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
        resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; StockView/1.0)"}, timeout=8)
        resp.raise_for_status()
        feed = feedparser.parse(resp.text)
        kst  = timezone(timedelta(hours=9))
        result = []
        for e in feed.entries:
            title = (e.get("title") or "").strip()
            src   = e.get("source")
            source = (src.get("title", "") if isinstance(src, dict) else str(src or "")).strip()
            if source and title.endswith(" - " + source):
                title = title[: -(len(source) + 3)].strip()   # Google은 제목 끝에 " - 매체명"을 붙임
            if not title:
                continue
            pp = e.get("published_parsed")
            when = (datetime(*pp[:6], tzinfo=timezone.utc).astimezone(kst).strftime("%Y.%m.%d %H:%M")
                    if pp else "")
            result.append({"title": title, "source": source or "Google News",
                           "time": when, "url": e.get("link", "")})
            if len(result) >= limit:
                break
        return result
    except Exception as e:
        log.warning(f"KR 뉴스(Google News) 조회 실패 {name}: {e}")
        return []


# ── 재무제표 (KR: 네이버 '기업실적분석' 스크래핑 / US: SEC EDGAR companyfacts API) ──
_SEC_HEADERS = {"User-Agent": "StockView Personal Research App admin@stockview-personal.app"}
_sec_cik_map: dict[str, str] | None = None

_KR_FIN_ROWS = [
    ("매출액", "억원"), ("영업이익", "억원"), ("당기순이익", "억원"),
    ("영업이익률", "%"), ("순이익률", "%"), ("ROE(지배주주)", "%"),
    ("부채비율", "%"), ("유보율", "%"),
    ("EPS(원)", "원"), ("PER(배)", "배"), ("BPS(원)", "원"), ("PBR(배)", "배"),
    ("주당배당금(원)", "원"),
    # 시가배당률·배당성향은 11-09 모바일 재무 API 교체 후 제공되지 않아 제외 (항상 빈칸이었음)
]

_US_GAAP_TAGS = {
    "revenue":         ["Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"],
    "operating_income": ["OperatingIncomeLoss"],
    "net_income":       ["NetIncomeLoss"],
    "eps_diluted":      ["EarningsPerShareDiluted"],
}


def _load_sec_cik_map() -> dict[str, str]:
    """SEC 공식 티커→CIK 매핑 (무료, 키 불필요). 프로세스 생애주기 동안 메모리 캐시."""
    global _sec_cik_map
    if _sec_cik_map is not None:
        return _sec_cik_map
    try:
        r = requests.get("https://www.sec.gov/files/company_tickers.json",
                          headers=_SEC_HEADERS, timeout=10)
        data = r.json()
        _sec_cik_map = {row["ticker"].upper(): str(row["cik_str"]).zfill(10) for row in data.values()}
        log.info(f"SEC CIK 매핑 로드 완료: {len(_sec_cik_map)}개")
    except Exception as e:
        log.warning(f"SEC CIK 매핑 로드 실패: {e}")
        _sec_cik_map = {}
    return _sec_cik_map


def _sec_pick_concept(gaap: dict, keys: list[str]) -> list[dict]:
    """여러 대체 태그명(회사·연도별로 다른 태그를 쓰는 경우가 많음)의 항목을 전부 합쳐 반환."""
    merged = []
    for k in keys:
        units = gaap.get(k, {}).get("units", {})
        for unit_key in ("USD", "USD/shares"):
            if unit_key in units:
                merged.extend(units[unit_key])
                break
    return merged


def fetch_us_financials(ticker: str) -> dict | None:
    """SEC EDGAR companyfacts API로 미국 상장사 연간(10-K) 재무제표 조회. 무료, 키 불필요."""
    cik = _load_sec_cik_map().get(yahoo_symbol(ticker))  # SEC도 BRK-B 표기
    if not cik:
        return None
    try:
        r = requests.get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json",
                          headers=_SEC_HEADERS, timeout=15)
        if r.status_code != 200:
            return None
        gaap = r.json().get("facts", {}).get("us-gaap", {})
    except Exception as e:
        log.warning(f"SEC EDGAR 조회 실패 ({ticker}): {e}")
        return None

    def annual_series(keys: list[str]) -> dict[str, float]:
        """10-K(연간) 항목만, 실제 회계기간 종료일(end)로 그룹핑 -- fy/fp 태그는 회사·개정판마다
        일관성이 없어(예: NVDA 회계연도 라벨 밀림) end 날짜 기준이 훨씬 안정적."""
        best: dict[str, dict] = {}
        for e in _sec_pick_concept(gaap, keys):
            if e.get("form") != "10-K":
                continue
            start, end = e.get("start"), e.get("end")
            if not start or not end:
                continue
            try:
                days = (datetime.fromisoformat(end) - datetime.fromisoformat(start)).days
            except ValueError:
                continue
            if not (350 <= days <= 380):  # 연간(약 1년) 구간만, 분기/누적 값 제외
                continue
            if end not in best or e["filed"] > best[end]["filed"]:
                best[end] = e
        return {end: e["val"] for end, e in best.items()}

    rev, op, ni, eps = (annual_series(_US_GAAP_TAGS[k])
                         for k in ("revenue", "operating_income", "net_income", "eps_diluted"))
    end_dates = sorted(set(rev) | set(op) | set(ni))[-4:]
    if not end_dates:
        return None
    years = [f"FY{d[:4]}" for d in end_dates]

    def row(series: dict[str, float]) -> list[float | None]:
        return [series.get(d) for d in end_dates]

    revenue_row, op_row, ni_row, eps_row = row(rev), row(op), row(ni), row(eps)
    op_margin  = [round(o / r * 100, 1) if (o is not None and r) else None for o, r in zip(op_row, revenue_row)]
    net_margin = [round(n / r * 100, 1) if (n is not None and r) else None for n, r in zip(ni_row, revenue_row)]

    return {
        "market": "US",
        "annual_periods": years,
        "quarterly_periods": [],
        "rows": [
            {"label": "매출액",     "unit": "USD", "annual": revenue_row, "quarterly": []},
            {"label": "영업이익",   "unit": "USD", "annual": op_row,      "quarterly": []},
            {"label": "당기순이익", "unit": "USD", "annual": ni_row,      "quarterly": []},
            {"label": "영업이익률", "unit": "%",   "annual": op_margin,   "quarterly": []},
            {"label": "순이익률",   "unit": "%",   "annual": net_margin,  "quarterly": []},
            {"label": "EPS(희석)",  "unit": "USD/주", "annual": eps_row,  "quarterly": []},
        ],
    }


# 네이버 모바일 재무 API 행 제목 → _KR_FIN_ROWS 라벨 (라벨과 제목이 같은 항목은 생략)
_KR_FIN_API_TITLE = {"ROE(지배주주)": "ROE", "EPS(원)": "EPS", "PER(배)": "PER", "BPS(원)": "BPS",
                     "PBR(배)": "PBR", "주당배당금(원)": "주당배당금"}


def fetch_kr_financials(code: str) -> dict | None:
    """국내 재무 요약 -- 연간 4개(최근3년+컨센서스)·분기 6개.
    네이버 모바일 API m.stock.naver.com/api/stock/{code}/finance/{annual|quarter} (11-09 교체).
    예전 finance.naver.com/item/main.naver 표 스크래핑은 302(stock.naver.com 개편)로 전 종목 실패했음."""
    session = requests.Session()
    session.headers["User-Agent"] = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"

    def _get(kind: str, n: int) -> tuple[list, dict]:
        """(기간 라벨 목록, {행 제목: [값...]}) — 최근 n개 기간. 예상치는 "2026.12(E)"."""
        r = session.get(f"https://m.stock.naver.com/api/stock/{code}/finance/{kind}", timeout=8)
        if r.status_code != 200 or "json" not in r.headers.get("content-type", ""):
            return [], {}
        info = (r.json() or {}).get("financeInfo") or {}
        titles = (info.get("trTitleList") or [])[-n:]
        keys = [t.get("key") for t in titles]
        periods = [(t.get("title") or "").rstrip(".") + ("(E)" if t.get("isConsensus") == "Y" else "")
                   for t in titles]
        rows = {}
        for row in info.get("rowList") or []:
            cols = row.get("columns") or {}
            rows[row.get("title")] = [_naver_num((cols.get(k) or {}).get("value")) for k in keys]
        return periods, rows

    try:
        annual_periods, ann_rows = _get("annual", 4)
        quarterly_periods, qtr_rows = _get("quarter", 6)

        rows = []
        for label, unit in _KR_FIN_ROWS:
            title = _KR_FIN_API_TITLE.get(label, label)
            ann = ann_rows.get(title) or [None] * len(annual_periods)
            qtr = qtr_rows.get(title) or [None] * len(quarterly_periods)
            rows.append({"label": label, "unit": unit, "annual": ann, "quarterly": qtr})

        if not annual_periods or all(v is None for r in rows for v in r["annual"]):
            return None

        return {
            "market": "KR",
            "annual_periods": annual_periods,
            "quarterly_periods": quarterly_periods,
            "rows": rows,
        }
    except Exception as e:
        log.warning(f"KR 재무제표 조회 실패 {code}: {e}")
        return None


# ── 국내주식 공시 피드 (KRX KIND) ─────────────────────────────────────────────
def fetch_kr_disclosures(page_size: int = 20) -> list[dict]:
    """
    KRX KIND 오늘 공시 목록 반환.
    POST https://kind.krx.co.kr/disclosure/todaydisclosure.do
    컬럼: 시간 | 회사명 | 공시제목 | 유형
    """
    url = "https://kind.krx.co.kr/disclosure/todaydisclosure.do"
    hdrs = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": "https://kind.krx.co.kr/",
        "X-Requested-With": "XMLHttpRequest",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    body = (
        f"method=searchTodayDisclosureSub&currentPageSize={page_size}"
        "&pageIndex=1&orderMode=0&orderStat=D"
        "&forward=todaydisclosure_sub&chose=S&todayFlag=Y&isuCd="
    )
    try:
        resp = requests.post(url, headers=hdrs, data=body.encode("utf-8"), timeout=10)
        html = resp.content.decode("utf-8", errors="replace")

        results = []
        for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", html, re.DOTALL):
            cells = re.findall(r"<td[^>]*>(.*?)</td>", row_html, re.DOTALL)
            def _cl(s):
                return re.sub(r"<[^>]+>", "", s).strip().replace("\xa0", "").replace("&nbsp;", "")
            texts = [_cl(c) for c in cells]
            texts = [t for t in texts if t]
            if not texts or not re.match(r"\d{2}:\d{2}", texts[0]):
                continue
            artcl_m = re.search(r"artclId=(\w+)", row_html)
            artcl_id = artcl_m.group(1) if artcl_m else ""
            link = (
                f"https://kind.krx.co.kr/common/disclsviewer.do?method=search&acptNo={artcl_id}"
                if artcl_id else "https://kind.krx.co.kr/"
            )
            title = texts[2] if len(texts) > 2 else ""
            dtype = texts[3] if len(texts) > 3 else ""
            results.append({
                "time":     texts[0] if len(texts) > 0 else "",
                "company":  texts[1] if len(texts) > 1 else "",
                "title":    title,
                "type":     dtype,
                "link":     link,
                "category": _classify_disclosure(title, dtype),
            })
        return results
    except Exception as e:
        log.warning(f"KR disclosures fetch failed: {e}")
        return []


_DISCLOSURE_SURVEILLANCE_TYPES = {"시장감시위원회", "유가증권시장본부", "코스닥시장본부"}
_EARNINGS_TITLE_RE = re.compile(r"(사업보고서|분기보고서|반기보고서|잠정실적|실적발표|결산)")


def _classify_disclosure(title: str, dtype: str) -> str:
    """공시를 실적발표/시장감시/기업공시 3종으로 분류."""
    if _EARNINGS_TITLE_RE.search(title or ""):
        return "earnings"
    if dtype in _DISCLOSURE_SURVEILLANCE_TYPES:
        return "market"
    return "company"


_FG_COMPONENTS = ("market_momentum_sp500", "stock_price_strength", "stock_price_breadth", "put_call_options",
                  "market_volatility_vix", "junk_bond_demand", "safe_haven_demand")   # CNN 지수를 이루는 7개 지표
# 원본 값과 같이 그릴 비교선 (S&P 500 ↔ 125일 평균, VIX ↔ 50일 평균) — 11-20 상세 창 원본 데이터 보기
_FG_COMPARE = {"market_momentum_sp500": "market_momentum_sp125", "market_volatility_vix": "market_volatility_vix_50"}


def _fg_series(c: dict) -> list:
    """CNN 지표 data [{x, y, rating}] → [[유닉스 ms, 값], ...] (하루 1개, 1년). 날짜별 rating은 점수와 안 맞아 버린다.
    날짜 점은 UTC 0시(= 미국 거래일), 마지막 점은 장중 실시간 값이라 같은 UTC 날짜가 두 번 올 수 있다 → 날짜당 마지막 값만."""
    by_day: dict[str, list] = {}
    for p in (c.get("data") or []):
        x, y = _safe(p.get("x")), _safe(p.get("y"))
        if x and y is not None:
            by_day[time.strftime("%Y-%m-%d", time.gmtime(x / 1000))] = [int(x), round(float(y), 4)]
    return sorted(by_day.values())


def fetch_fear_greed() -> dict | None:
    """CNN Fear & Greed Index 현재값 반환. 실패 시 None.
    history: 1년 추이 [[유닉스 ms, 점수], ...](하루 1개), components: 구성 지표 7개 [{key, score, rating}]
    — 홈 상세 창용(11-17). 둘 다 못 받으면 빈 리스트(현재값·지난 값만으로도 동작).
    11-20: components마다 series(원본 값 1년)·compare(비교선, 모멘텀·VIX만)도 — 지표를 누르면 원본 데이터 보기."""
    url = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
    try:
        r = requests.get(url, headers=YF_HEADERS, timeout=10)
        r.raise_for_status()
        raw = r.json()
        d = raw.get("fear_and_greed", {})
        score = d.get("score")
        if score is None:
            return None
        history = []
        for p in ((raw.get("fear_and_greed_historical") or {}).get("data") or []):
            x, y = _safe(p.get("x")), _safe(p.get("y"))
            if x and y is not None:
                history.append([int(x), round(y, 1)])
        components = []
        for k in _FG_COMPONENTS:
            c = raw.get(k) or {}
            if _safe(c.get("score")) is not None:
                item = {"key": k, "score": round(float(c["score"]), 1), "rating": (c.get("rating") or "").title(),
                        "series": _fg_series(c)}
                if k in _FG_COMPARE:
                    item["compare"] = _fg_series(raw.get(_FG_COMPARE[k]) or {})
                components.append(item)
        return {
            "score":      round(float(score), 1),
            "rating":     d.get("rating", "").title(),
            "prev_close": round(float(d.get("previous_close") or 0), 1),
            "prev_1w":    round(float(d.get("previous_1_week") or 0), 1),
            "prev_1m":    round(float(d.get("previous_1_month") or 0), 1),
            "prev_1y":    round(float(d.get("previous_1_year") or 0), 1),
            "history":    history,
            "components": components,
        }
    except Exception as e:
        log.warning(f"Fear & Greed fetch 실패: {e}")
        return None


# ── 시가총액 수집 (Yahoo Finance HTML 파싱) ───────────────────────────────────

_MC_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
    "Accept-Encoding": "gzip, deflate",
}
_MC_PAT = re.compile(r"Market Cap.*?(\d+\.?\d*[TBM])", re.DOTALL)


def _parse_cap_str(s: str) -> float | None:
    """'4.49T' / '809.16B' / '530M' → 십억달러(B) 단위로 변환"""
    try:
        s = s.strip().replace(",", "")
        if s.endswith("T"): return round(float(s[:-1]) * 1000, 2)
        if s.endswith("B"): return round(float(s[:-1]), 2)
        if s.endswith("M"): return round(float(s[:-1]) / 1000, 4)
    except (ValueError, TypeError):
        pass
    return None


def _fetch_mc_html(ticker: str) -> tuple[str, float | None]:
    """Yahoo Finance 페이지에서 시가총액 파싱"""
    try:
        r = requests.get(
            f"https://finance.yahoo.com/quote/{yahoo_symbol(ticker)}/",
            headers=_MC_HEADERS, timeout=12,
        )
        m = _MC_PAT.search(r.text)
        return ticker, _parse_cap_str(m.group(1)) if m else None
    except Exception as e:
        log.debug(f"_fetch_mc_html({ticker}): {e}")
        return ticker, None


# ── 섹터 ETF 등락률 (홈 섹터 줄) ──────────────────────────────────────────────
# S&P 500 섹터 지수를 따라가는 SPDR ETF 11개 — 뉴스·증권사가 말하는 "섹터 등락"의 표준 기준(시총 가중, GICS 분류).
# 예전 방식(우리 5,000종목 단순평균)은 작은 종목이 왜곡(11-06 통신 +6.40% vs XLC -0.85%)하고, 1주·1개월은
# 5,000종목을 Yahoo에 하나씩 요청해 75초 걸렸음. 분류는 GICS라 앱 섹터(Nasdaq 분류)와 다름(구글·메타=커뮤니케이션).
SECTOR_ETFS = [   # (ETF, 한글 이름)
    ("XLK", "기술"), ("XLC", "커뮤니케이션"), ("XLY", "경기소비재"), ("XLP", "필수소비재"),
    ("XLE", "에너지"), ("XLF", "금융"), ("XLV", "헬스케어"), ("XLI", "산업재"),
    ("XLB", "소재"), ("XLRE", "부동산"), ("XLU", "유틸리티"),
]


# 자주 보는 미국 ETF 한글 이름 (나스닥 주식 목록에 ETF가 없어 차트·관심종목에서 이름이 비던 문제, 11-12)
US_ETF_KO: dict[str, str] = {
    "SPY": "SPDR S&P 500", "VOO": "뱅가드 S&P 500", "IVV": "iShares S&P 500", "SPLG": "SPDR 포트폴리오 S&P 500",
    "QQQ": "인베스코 나스닥100", "QQQM": "인베스코 나스닥100 M", "DIA": "SPDR 다우존스", "IWM": "iShares 러셀 2000",
    "VTI": "뱅가드 미국 전체 주식", "VT": "뱅가드 전세계 주식", "VEA": "뱅가드 선진국 주식", "VWO": "뱅가드 신흥국 주식",
    "EEM": "iShares 신흥국 주식", "EWY": "iShares 한국 주식 MSCI Korea", "EWJ": "iShares 일본 주식",
    "INDA": "iShares 인도 주식", "FXI": "iShares 중국 대형주", "KWEB": "KraneShares 중국 인터넷",
    "SCHD": "슈왑 미국 배당", "VIG": "뱅가드 배당 성장", "VYM": "뱅가드 고배당",
    "JEPI": "JP모건 프리미엄 인컴", "JEPQ": "JP모건 나스닥 프리미엄 인컴",
    "VGT": "뱅가드 IT 섹터", "SOXX": "iShares 반도체", "SMH": "반에크 반도체",
    "SOXL": "반도체 3배 레버리지", "SOXS": "반도체 -3배 인버스", "TQQQ": "나스닥100 3배 레버리지",
    "SQQQ": "나스닥100 -3배 인버스", "UPRO": "S&P 500 3배 레버리지", "SPXL": "디렉시온 S&P 500 3배 레버리지",
    "TSLL": "테슬라 2배 레버리지", "NVDL": "엔비디아 2배 레버리지", "ARKK": "ARK 혁신 기술",
    "TLT": "미국 장기국채 20년+", "IEF": "미국 중기국채 7-10년", "SHY": "미국 단기국채 1-3년",
    "TMF": "미국 장기국채 3배 레버리지", "AGG": "iShares 미국 종합 채권", "BND": "뱅가드 미국 종합 채권",
    "GLD": "SPDR 금", "IAU": "iShares 금", "SLV": "iShares 은", "USO": "WTI 원유",
    "UUP": "달러 강세", "IBIT": "iShares 비트코인 현물", "FBTC": "피델리티 비트코인 현물",
    "VNQ": "뱅가드 미국 리츠",
}


def fetch_sector_etf_perf(period: str = "1d") -> list[dict]:
    """섹터 ETF 등락률. period: 1d(전일 종가 대비) | 1w(7일 전 종가 대비) | 1m(30일 전 종가 대비).
    기준가는 '그 날짜 이전 마지막 거래일 종가', 현재가는 Yahoo 실시간 값(미국 장중 지연 없음, 11-06 확인).
    반환: [{etf, name, pct}] (실패한 ETF는 빠짐)"""
    days = {"1w": 7, "1m": 30}.get(period)
    rng = "1d" if period == "1d" else "3mo"

    def _one(etf: str, name: str):
        try:
            r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{etf}?interval=1d&range={rng}",
                             headers=YF_HEADERS, timeout=8)
            r.raise_for_status()
            res  = r.json()["chart"]["result"][0]
            meta = res["meta"]
            cur  = meta.get("regularMarketPrice")
            if not cur:
                return None
            if days is None:
                base = meta.get("chartPreviousClose") or meta.get("previousClose")
            else:
                cutoff = time.time() - days * 86400
                ts     = res.get("timestamp") or []
                closes = res["indicators"]["quote"][0].get("close") or []
                past   = [c for t, c in zip(ts, closes) if c is not None and t <= cutoff]
                base   = past[-1] if past else None
            if not base:
                return None
            return {"etf": etf, "name": name, "pct": round((cur / base - 1) * 100, 2)}
        except Exception as e:
            log.warning(f"fetch_sector_etf_perf({etf}, {period}) 실패: {e}")
            return None

    with ThreadPoolExecutor(max_workers=4) as ex:
        out = [x for x in ex.map(lambda p: _one(*p), SECTOR_ETFS) if x]
    return sorted(out, key=lambda x: -x["pct"])


def fetch_heatmap_perf(tickers: list[str], period: str = "1w", max_workers: int = 40) -> dict[str, float]:
    """히트맵 기간 수익률 수집. period: '1w'(5거래일)|'1m'(1개월)|'3m'|'6m'|'ytd'(연초대비)"""
    range_map = {"1w": "5d", "1m": "1mo", "3m": "3mo", "6m": "6mo", "ytd": "ytd"}
    yf_range = range_map.get(period, "5d")

    rate_limited = 0

    def _fetch_one(ticker: str):
        nonlocal rate_limited
        url = (
            f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol(ticker)}"
            f"?interval=1d&range={yf_range}"
        )
        try:
            r = requests.get(url, headers=YF_HEADERS, timeout=8)
            if r.status_code == 429:
                rate_limited += 1
                return None
            r.raise_for_status()
            res = r.json()["chart"]["result"][0]
            closes = res["indicators"]["quote"][0].get("close", [])
            closes = [c for c in closes if c is not None]
            if len(closes) < 2:
                return None
            # 12-19: 기준은 기간 시작 전 종가(chartPreviousClose). closes[0](첫날 종가)이면 1주가 4일치만 됐다
            base = (res.get("meta") or {}).get("chartPreviousClose") or closes[0]
            perf = round((closes[-1] / base - 1) * 100, 2)
            return ticker, perf
        except Exception:
            return None

    result: dict[str, float] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(_fetch_one, t): t for t in tickers}
        for fut in as_completed(futures):
            res = fut.result()
            if res:
                result[res[0]] = res[1]

    rl_note = f", 429 차단 {rate_limited}건" if rate_limited else ""
    log.info(f"fetch_heatmap_perf({period}): {len(result)}/{len(tickers)}개 성공{rl_note}")
    return result


def fetch_week_perf(tickers: list[str], max_workers: int = 80) -> dict[str, list]:
    """이번 주 등락(12-19, 주말판용): 마지막 봉이 있는 주의 월요일 전 마지막 종가 기준.
    range=5d(최근 5거래일)는 휴장 주에 지난주까지 넘어가므로 1개월 일봉에서 직접 고른다.
    값: {ticker: [주간 등락%, 마지막 종가, 마지막 날 등락%, 마지막 봉 날짜]} — 모두 같은 야후 일봉(정규장 종가)."""
    rate_limited = 0

    def _fetch_one(ticker: str):
        nonlocal rate_limited
        url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol(ticker)}"
               f"?interval=1d&range=1mo")
        try:
            r = requests.get(url, headers=YF_HEADERS, timeout=8)
            if r.status_code == 429:
                rate_limited += 1
                return None
            r.raise_for_status()
            res = r.json()["chart"]["result"][0]
            off = int((res.get("meta") or {}).get("gmtoffset") or 0)
            ts = res.get("timestamp") or []
            closes = res["indicators"]["quote"][0].get("close", [])
            bars = [(datetime.fromtimestamp(t + off, tz=timezone.utc).date(), c)
                    for t, c in zip(ts, closes) if c is not None]
            if len(bars) < 2:
                return None
            last_d, last_c = bars[-1]
            monday = last_d - timedelta(days=last_d.weekday())
            before = [c for d, c in bars if d < monday]
            if not before:
                return None
            base = before[-1]
            prev = bars[-2][1]
            return ticker, [round((last_c / base - 1) * 100, 2), round(last_c, 4),
                            round((last_c / prev - 1) * 100, 2), last_d.isoformat()]
        except Exception:
            return None

    result: dict[str, list] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        for fut in as_completed([ex.submit(_fetch_one, t) for t in tickers]):
            res = fut.result()
            if res:
                result[res[0]] = res[1]
    rl_note = f", 429 차단 {rate_limited}건" if rate_limited else ""
    log.info(f"fetch_week_perf: {len(result)}/{len(tickers)}개 성공{rl_note}")
    return result


def fetch_all_market_caps(tickers: list[str], max_workers: int = 25) -> dict[str, float]:
    """
    S&P500 전체 시가총액 수집 (Yahoo Finance HTML 병렬 파싱).
    반환: {ticker: market_cap_billion, ...}   실패 종목은 포함하지 않음
    """
    total = len(tickers)
    log.info(f"시가총액 수집 시작: {total}개 / workers={max_workers}")
    t0 = time.time()

    results: dict[str, float] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        for ticker, cap in pool.map(_fetch_mc_html, tickers):
            if cap is not None:
                results[ticker] = cap

    elapsed = time.time() - t0
    log.info(f"시가총액 수집 완료: {len(results)}/{total}개 성공 / {elapsed:.1f}초")
    return results


# ── 병렬 가격 갱신 ────────────────────────────────────────────────────────────

def refresh_prices_parallel(base: list[dict], max_workers: int = 30) -> list[dict]:
    """
    base 목록의 모든 종목을 ThreadPoolExecutor로 병렬 가격 조회.
    실패한 종목은 기존 base 값을 그대로 유지.
    """
    total = len(base)
    log.info(f"병렬 가격 갱신 시작: {total}개 / workers={max_workers}")
    t0 = time.time()

    # ticker → base_item 인덱스 맵
    ticker_map: dict[str, dict] = {s["ticker"]: dict(s) for s in base}

    def _fetch(ticker: str) -> tuple[str, dict | None]:
        return ticker, fetch_quote(ticker)

    success = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(_fetch, t): t for t in ticker_map}
        for future in as_completed(futures):
            ticker, q = future.result()
            if q and q.get("price"):
                ticker_map[ticker].update({k: q[k] for k in ("price", "change", "change_pct", "volume")})
                success += 1

    updated = [ticker_map[s["ticker"]] for s in base if s["ticker"] in ticker_map]
    elapsed = time.time() - t0
    log.info(f"병렬 가격 갱신 완료: {success}/{total}개 성공 / {elapsed:.1f}초")
    return updated


def _safe(val, default=None):
    try:
        if val is None:
            return default
        f = float(val)
        return default if (math.isnan(f) or math.isinf(f)) else f
    except (TypeError, ValueError):
        return default


def fetch_quote(ticker: str) -> dict | None:
    """Yahoo Finance v8 API로 단일 종목 현재가 조회"""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol(ticker)}?interval=1d&range=1d"
    try:
        r = requests.get(url, headers=YF_HEADERS, timeout=10)
        r.raise_for_status()
        data = r.json()
        meta = data["chart"]["result"][0]["meta"]

        price = _safe(meta.get("regularMarketPrice")) or _safe(meta.get("previousClose"))
        prev  = (_safe(meta.get("previousClose"))
                 or _safe(meta.get("chartPreviousClose"))
                 or price)
        change = round(price - prev, 4) if price and prev else 0.0
        change_pct = round(change / prev * 100, 4) if prev else 0.0

        hi, lo = _safe(meta.get("fiftyTwoWeekHigh")), _safe(meta.get("fiftyTwoWeekLow"))
        return {
            "price":      round(price, 2) if price else None,
            "change":     round(change, 2),
            "change_pct": round(change_pct, 2),
            "volume":     int(meta.get("regularMarketVolume") or 0),
            # 목록 밖 종목(ETF 등) 기본 정보용 — 같은 응답에 이미 들어 있음(추가 요청 없음)
            "long_name":       (meta.get("longName") or meta.get("shortName") or "").strip(),
            "instrument_type": meta.get("instrumentType") or "",
            "week52_high":     round(hi, 2) if hi else None,
            "week52_low":      round(lo, 2) if lo else None,
        }
    except Exception as e:
        log.debug(f"fetch_quote({ticker}): {e}")
        return None


# interval → (yf_interval, yf_range) 매핑
# 일봉은 period 파라미터로 별도 조절
_INTERVAL_MAP: dict[str, tuple[str, str]] = {
    "1m":  ("1m",  "1d"),
    "5m":  ("5m",  "5d"),
    "15m": ("15m", "5d"),
    "30m": ("30m", "1mo"),
    "60m": ("60m", "3mo"),
    "1d":  ("1d",  "1y"),   # 일봉 기본값 (period 인수로 덮어씀)
}

# 일봉 period → yf range
_PERIOD_RANGE: dict[str, str] = {
    "1mo": "1mo", "3mo": "3mo", "6mo": "6mo", "1y": "1y", "2y": "2y",
}


# 일봉 계열(기간/연수 파라미터를 쓰는 인터벌) — 값은 실제 Yahoo interval
# 'yr'(연봉)은 Yahoo API에 없어 월봉을 받아 _resample_yearly()로 직접 집계함
_DAILY_FAMILY_YF_INTERVAL: dict[str, str] = {"1d": "1d", "mo": "1mo", "yr": "1mo"}


_KR_DAILY_DAYS = {"1mo": 31, "3mo": 92, "6mo": 183, "1y": 366, "2y": 731}


def _fetch_kr_daily_naver(ticker: str, period: str = "1y", years: int | None = None) -> list[dict]:
    """국내 일봉 — 네이버 차트 API(키 불필요, 10년치 0.1초). 실패하면 [].
    주의(11-13·14 확인): 고가·저가·종가에 넥스트레이드 애프터마켓(~20:00) 가격이 섞임
    (삼성전자 11-11 네이버 208,000 / KRX 공식 206,000 = 야후. 시가·거래량은 KRX와 같음).
    그래서 야후 조회가 아예 실패했을 때만 쓴다. 최신 거래일 보충은 _kr_latest_bar_rt()(야후 meta)."""
    code = kr_code(ticker)
    if not code:
        return []
    days = years * 366 if years else _KR_DAILY_DAYS.get(period, 366)
    end = datetime.now(timezone(timedelta(hours=9)))
    start = end - timedelta(days=days)
    url = (f"https://api.stock.naver.com/chart/domestic/item/{code}/day"
           f"?startDateTime={start:%Y%m%d}0000&endDateTime={end:%Y%m%d}2359")
    try:
        r = requests.get(url, headers=_NAVER_RT_HEADERS, timeout=10)
        r.raise_for_status()
        rows = []
        for x in r.json() or []:
            c = _safe(x.get("closePrice"))
            ld = str(x.get("localDate") or "")
            if not c or len(ld) != 8:
                continue
            rows.append({
                "time":   f"{ld[:4]}-{ld[4:6]}-{ld[6:]}",
                "open":   round(_safe(x.get("openPrice")) or c, 2),
                "high":   round(_safe(x.get("highPrice")) or c, 2),
                "low":    round(_safe(x.get("lowPrice")) or c, 2),
                "close":  round(c, 2),
                "volume": int(x.get("accumulatedTradingVolume") or 0),
            })
        return rows
    except Exception as e:
        log.warning(f"_fetch_kr_daily_naver({ticker}): {e}")
        return []


def _kr_naver_day_bar(ticker: str, day: str) -> dict | None:
    """네이버로 그날(YYYY-MM-DD) KRX 정규장 봉의 시가·고가·저가·거래량을 만든다. 실패하면 None.
    - 시가·고가·저가: 분봉 중 09:00~15:30만 (그 밖의 08:00~08:50·15:31~20:00 줄은 넥스트레이드 가격) —
      11-18 확인: 40종목 11-16 값이 야후 일봉(KRX)과 모두 일치
    - 거래량: 일봉 API의 accumulatedTradingVolume (KRX 정규장 거래량, 20종목 일치). 분봉 거래량 합계는
      시가 동시호가가 빠져 3~5% 적어 쓰지 않음
    일봉 API의 고가·저가·종가, 실시간 시세의 closePrice는 넥스트레이드가 섞여 쓰지 않는다."""
    code = kr_code(ticker)
    if not code:
        return None
    d = day.replace("-", "")
    base = f"https://api.stock.naver.com/chart/domestic/item/{code}"
    try:
        r = requests.get(f"{base}/minute?startDateTime={d}0900&endDateTime={d}1530",
                         headers=_NAVER_RT_HEADERS, timeout=10)
        r.raise_for_status()
        reg = [x for x in (r.json() or [])
               if str(x.get("localDateTime", ""))[:8] == d
               and "0900" <= str(x.get("localDateTime", ""))[8:12] <= "1530"
               and _safe(x.get("lowPrice"))]
        if not reg:
            return None
        r = requests.get(f"{base}/day?startDateTime={d}0000&endDateTime={d}2359",
                         headers=_NAVER_RT_HEADERS, timeout=10)
        r.raise_for_status()
        vol = next((int(x.get("accumulatedTradingVolume") or 0) for x in (r.json() or [])
                    if str(x.get("localDate")) == d), 0)
        if not vol:
            return None
        return {"open": _safe(reg[0].get("openPrice")) or _safe(reg[0].get("currentPrice")),
                "high": max(_safe(x.get("highPrice")) or 0 for x in reg),
                "low":  min(_safe(x.get("lowPrice")) for x in reg),
                "volume": vol}
    except Exception as e:
        log.warning(f"_kr_naver_day_bar({ticker}): {e}")
        return None


def _kr_latest_bar_rt(ticker: str) -> dict | None:
    """국내 최신 거래일 봉 — 종가는 야후 일봉 응답의 meta(KRX), 나머지는 시각에 따라:
    - 장중·장 마감 직후: meta 고가·저가·거래량 + 그날 봉의 시가
    - 밤(11-18 확인: 장 마감 몇 시간 뒤 meta 거래량·고가·저가가 0이 되어 최신 봉이 다음 날 낮까지 빠졌음):
      _kr_naver_day_bar()(네이버 정규장 분봉 시가·고가·저가 + 일봉 거래량)
    야후는 최신 거래일 일봉의 종가를 하루 가까이 비워 두지만 meta.regularMarketPrice에는 KRX 종가가 바로 들어온다.
    네이버 실시간 값은 쓰지 않는다: 15:30 이후 종가·고가·저가에 넥스트레이드 애프터마켓 가격이 섞임
    (11-17 확인: 삼성전자 11-16 네이버 종가 195,000·저가 194,900 / KRX 196,800·195,000).
    09:00 전 시각이거나 그날 거래가 없으면(거래정지) None."""
    try:
        r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol(ticker)}"
                         "?interval=1d&range=5d", headers=YF_HEADERS, timeout=10)
        r.raise_for_status()
        res = r.json()["chart"]["result"][0]
    except Exception as e:
        log.warning(f"_kr_latest_bar_rt({ticker}): {e}")
        return None
    meta = res.get("meta") or {}
    c, ts = _safe(meta.get("regularMarketPrice")), meta.get("regularMarketTime")
    if not c or not ts:
        return None
    kst = datetime.fromtimestamp(ts, tz=timezone(timedelta(hours=9)))
    if kst.hour < 9:
        return None
    day = kst.strftime("%Y-%m-%d")
    vol = int(meta.get("regularMarketVolume") or 0)
    h, l = _safe(meta.get("regularMarketDayHigh")), _safe(meta.get("regularMarketDayLow"))
    if vol and h and l:                   # meta가 살아 있음 (장중·장 마감 직후)
        o = None
        q = (res.get("indicators") or {}).get("quote", [{}])[0]
        for k, bts in enumerate(res.get("timestamp") or []):
            if datetime.fromtimestamp(bts, tz=timezone(timedelta(hours=9))).strftime("%Y-%m-%d") == day:
                o = _safe((q.get("open") or [None] * (k + 1))[k])
    else:                                 # 밤: meta가 비어 있음 → 네이버 정규장 분봉·일봉 거래량
        nb = _kr_naver_day_bar(ticker, day)
        if not nb:
            return None
        o, h, l, vol = nb["open"], nb["high"], nb["low"], nb["volume"]
    o = o or c
    return {"time":   day,
            "open":   round(o, 2),
            "high":   round(max(h, o, c), 2),
            "low":    round(min(l, o, c), 2),
            "close":  round(c, 2),
            "volume": vol}


def _resample_yearly(monthly_rows: list[dict]) -> list[dict]:
    """월봉 rows(시간순 정렬)를 연도 단위 OHLCV로 집계."""
    buckets: dict[str, dict] = {}
    for row in monthly_rows:
        year = row["time"][:4]
        b = buckets.get(year)
        if b is None:
            buckets[year] = {
                "time": f"{year}-01-01", "open": row["open"],
                "high": row["high"], "low": row["low"],
                "close": row["close"], "volume": row["volume"],
            }
        else:
            b["high"]   = max(b["high"], row["high"])
            b["low"]    = min(b["low"],  row["low"])
            b["close"]  = row["close"]        # 시간순이므로 마지막에 덮어쓴 값이 연말 종가
            b["volume"] += row["volume"]
    return list(buckets.values())


# ── 시장 전체 거래량·거래대금 (11-18) ────────────────────────────────────────
# ── 국내 투자자별 순매수 (다음 금융, 11-20) ────────────────────────────────────
# 코스피·코스닥 시장 전체 개인·외국인·기관 순매수(산 금액 − 판 금액, 원) + 기관 세부 7개·기타법인·기타외국인.
# 일별 약 10년치, 장중은 1~2분마다 갱신(11-19는 20:00까지 바뀜 — 넥스트레이드 포함 잠정치로 추정).
# 다음 금융 사이트 내부 주소라 Referer가 없으면 403. 총 매수·매도 금액과 주식 수는 KRX에만 있고 로그인 필요(11-20 확인).
_DAUM_INV_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                     "Referer": "https://finance.daum.net/domestic/investors"}
_DAUM_INV_DETAIL = {"FINANCIAL_INVESTOR": "fin_invest", "INSURANCE_COMPANIES": "insurance", "MUTUAL_FUND": "trust",
                    "PRIVATE_EQUITY_FUND": "private_eq", "BANK": "bank", "ETC_FINANCIAL_INSTITUTION": "etc_fin",
                    "PENSION_FUND": "pension", "ETC_CORPORATION": "etc_corp", "ETC_FOREIGN": "etc_foreign"}


def _daum_inv_row(x: dict) -> dict:
    row = {"individual": int(_safe(x.get("individualStraightPurchasePrice")) or 0),
           "foreign": int(_safe(x.get("foreignStraightPurchasePrice")) or 0),
           "institution": int(_safe(x.get("institutionStraightPurchasePrice")) or 0)}
    det = x.get("details") or {}
    for k, n in _DAUM_INV_DETAIL.items():
        if _safe(det.get(k)) is not None:
            row[n] = int(det[k])
    return row


def fetch_kr_investor_days(market: str, days: int = 260) -> list[dict]:
    """코스피·코스닥 일별 투자자별 순매수 [{date, individual, foreign, institution, fin_invest, ...}] (오래된 날 먼저). 실패 시 []."""
    try:
        r = requests.get(f"https://finance.daum.net/api/investor/{market}/days",
                         params={"perPage": max(1, min(days, 300)), "page": 1, "details": "true"},
                         headers=_DAUM_INV_HEADERS, timeout=10)
        r.raise_for_status()
        data = r.json().get("data") or []
    except Exception as e:
        log.warning(f"fetch_kr_investor_days({market}): {e}")
        return []
    out = [{"date": str(x.get("date") or "")[:10], **_daum_inv_row(x)} for x in data if x.get("date")]
    return sorted(out, key=lambda r: r["date"])


def fetch_kr_investor_now(market: str) -> dict | None:
    """가장 최근 장중 투자자별 순매수 (분 단위, 잠정) {date, time, individual, ...}. 장이 끝난 뒤엔 그날 마지막 값."""
    try:
        r = requests.get(f"https://finance.daum.net/api/investor/{market}/times",
                         params={"perPage": 1, "page": 1, "details": "true"}, headers=_DAUM_INV_HEADERS, timeout=8)
        r.raise_for_status()
        data = r.json().get("data") or []
    except Exception as e:
        log.warning(f"fetch_kr_investor_now({market}): {e}")
        return None
    if not data:
        return None
    x = data[0]
    return {"date": str(x.get("date") or "")[:10], "time": str(x.get("time") or "")[:5], **_daum_inv_row(x)}


def fetch_kr_market_history_daum(index: str, count: int = 500) -> dict[str, dict]:
    """코스피·코스닥 일별 시장 전체 거래량(주)·거래대금(원) 과거치 — 다음 금융 지수 일별(약 12,400거래일, 한 번에 500일).
    단위: accTradeVolume 천주, accTradePrice 백만원 (11-18 코스피 219,090천주·15,662,627백만 = 네이버 저장값과 일치, 11-21 확인).
    장중에는 오늘 줄이 진행 중 값이라 15:40(KST) 전이면 오늘 줄은 뺀다. {날짜: {volume, amount}}, 실패 시 {}."""
    from zoneinfo import ZoneInfo
    try:
        r = requests.get("https://finance.daum.net/api/market_index/days",
                         params={"page": 1, "perPage": max(1, min(count, 500)), "market": index, "pagination": "true"},
                         headers={**_DAUM_INV_HEADERS, "Referer": "https://finance.daum.net/domestic"}, timeout=10)
        r.raise_for_status()
        data = r.json().get("data") or []
    except Exception as e:
        log.warning(f"fetch_kr_market_history_daum({index}): {e}")
        return {}
    now = datetime.now(ZoneInfo("Asia/Seoul"))
    today, closed = now.strftime("%Y-%m-%d"), now.hour * 60 + now.minute >= 15 * 60 + 40
    out = {}
    for x in data:
        d = str(x.get("date") or "")[:10]
        vol, amt = _safe(x.get("accTradeVolume")), _safe(x.get("accTradePrice"))
        if len(d) != 10 or not vol or not amt or (d == today and not closed):
            continue
        out[d] = {"volume": int(vol * 1000), "amount": int(amt * 1e6)}
    return out


# ── 증권사 텔레그램 리서치 (11-24) ───────────────────────────────────────────
# 증권사 공식 리서치 채널의 공개 미리보기(t.me/s/채널, 로그인 없음 — 최근 약 20개 글)를 읽어 쌓는다(app.py가 15분마다).
# 글마다 종목(국내 코드·미국 티커)·투자의견·목표주가·애널리스트를 뽑는다. 증권사 자료라 개인 참고용 — 재배포 안 함, 원문은 링크만.
TELEGRAM_RESEARCH = [   # (채널 주소, 표시 이름) — 사용자 가입 채널 포함 (11-24 접속 확인, 12-08 8개 추가)
    ("meritz_research", "메리츠증권"), ("kiwoomresearch", "키움증권"), ("kwusa", "키움증권 미국"),
    ("shinhanresearch", "신한투자증권"), ("hmsecresearch", "현대차증권"), ("HanaResearch", "하나증권"),
    ("ssi_research", "상상인증권"), ("yuantaresearch", "유안타증권"), ("jw_tech", "삼성증권 테크"),
    ("leadingR", "리딩투자증권"), ("hanaglobalbottomup", "하나증권 해외주식"), ("dsrsc", "대신증권"),
    ("sksresearch", "SK증권"), ("KyoboRSC", "교보증권"), ("lovequant", "흥국증권"),
    ("valuefinder", "밸류파인더"), ("kirsofficial", "한국IR협의회"),
]
TELEGRAM_GRADE = {   # 출처 등급 (12-08) — 저장 구조(DB 열)는 바꾸지 않고 채널로 조회 ('공식'|'독립리서치'|'공공')
    "meritz_research": "공식", "kiwoomresearch": "공식", "kwusa": "공식",
    "shinhanresearch": "공식", "hmsecresearch": "공식", "HanaResearch": "공식",
    "ssi_research": "공식", "yuantaresearch": "공식", "jw_tech": "공식",
    "leadingR": "공식", "hanaglobalbottomup": "공식", "dsrsc": "공식",
    "sksresearch": "공식", "KyoboRSC": "공식", "lovequant": "공식",
    "valuefinder": "독립리서치", "kirsofficial": "공공",
}
_TG_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}


def _tg_text(frag: str) -> str:
    t = re.sub(r"(?i)<br\s*/?>", "\n", frag)
    t = re.sub(r"<[^>]+>", "", t)
    return html.unescape(t).replace("\xa0", " ").strip()


def fetch_tg_channel(ch: str) -> list[dict]:
    """공개 채널 최근 글 [{msg, ts, text, links, views}] (오래된 것 먼저). 실패 시 []."""
    try:
        r = requests.get(f"https://t.me/s/{ch}", headers=_TG_HEADERS, timeout=12, allow_redirects=False)
        if r.status_code != 200:
            log.warning(f"텔레그램 {ch}: HTTP {r.status_code}")
            return []
        page = r.text
    except Exception as e:
        log.warning(f"텔레그램 {ch} 실패: {e}")
        return []
    out = []
    for block in page.split('data-post="')[1:]:
        m = re.match(r"[^/\"]+/(\d+)\"", block)
        if not m:
            continue
        tm = re.search(r'<time datetime="([^"]+)"', block)
        txt = re.search(r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', block, re.S)
        doc = re.findall(r'tgme_widget_message_document_title[^>]*>(.*?)</div>', block, re.S)
        text = _tg_text(txt.group(1)) if txt else ""
        if doc:
            text = (text + "\n" + " / ".join(_tg_text(d) for d in doc)).strip()
        if not text or not tm:
            continue
        try:
            ts = int(datetime.fromisoformat(tm.group(1)).timestamp())
        except ValueError:
            continue
        links = [u for u in re.findall(r'href="(https?://[^"]+)"', txt.group(1) if txt else "") if "t.me/" not in u][:5]
        views = re.search(r'tgme_widget_message_views">([^<]+)<', block)
        out.append({"msg": int(m.group(1)), "ts": ts, "text": text[:4000], "links": links,
                    "views": views.group(1) if views else ""})
    return sorted(out, key=lambda x: x["msg"])


_TG_OPINION = [   # 위에서부터 먼저 — 매수·중립·매도 셋으로
    ("buy", r"Trading\s*Buy|Strong\s*Buy|BUY|매수|Outperform|비중\s*확대|Overweight|Add"),
    ("hold", r"HOLD|중립|Neutral|Market\s*Perform|Marketperform|보유|Not\s*Rated|NR"),
    ("sell", r"SELL|매도|Underperform|비중\s*축소|Underweight|Reduce"),
]


def _tg_opinion(text: str) -> str | None:
    # 1) "투자의견 BUY", "투자의견: 매수(유지)"  2) "(088350.KS/매수)" 꼴  3) 영어 대문자 단어 BUY·HOLD
    m = re.search(r"투자\s*의견\s*[:：]?\s*['\"‘“]?\s*([A-Za-z가-힣 ]{2,16})", text) or \
        re.search(r"/\s*(매수|중립|매도|BUY|HOLD|SELL|Trading Buy|Outperform|Not Rated)\s*\)", text, re.I)
    cand = m.group(1) if m else None
    if not cand:
        m = re.search(r"(?<![A-Za-z])(BUY|HOLD|SELL|Trading Buy|Outperform|Underperform)(?![A-Za-z])", text)
        cand = m.group(1) if m else None
    if not cand:
        return None
    for k, rx in _TG_OPINION:
        if re.search(rf"(?i)(?<![A-Za-z])(?:{rx})(?![A-Za-z])", cand):
            return k
    return None


def _tg_target(text: str) -> tuple[float | None, str | None]:
    """목표주가 → (값, 'KRW'|'USD'). "목표주가 24,000원", "TP 31만원", "목표주가(12M) 250달러", "BUY/190,000원", "BUY 177,000원".
    11-24 점검: "12개월 목표주가"·"31만원"을 12원·31원으로 읽던 것 수정. 원화는 100원 미만이면 버림."""
    pats = [r"(?:목표\s*주가|목표가|적정\s*주가|TP|Target\s*Price)\s*(?:\(\s*12\s*(?:M|개월)\s*\)|12\s*개월)?\s*(?:를|은|는)?\s*[:：]?\s*"
            r"(\$|US\$|USD\s*)?\s*([\d,]+(?:\.\d+)?)\s*(만\s*원|원|달러|USD|\$)?",
            r"(?<![A-Za-z])(?:BUY|매수|Trading\s*Buy|HOLD|중립|Outperform)\s*[/,]?\s*\(?(\$)?([\d,]{3,}(?:\.\d+)?)\s*(만\s*원|원|달러|\$)"]
    for rx in pats:
        for m in re.finditer(rx, text, re.I):
            try:
                v = float(m.group(2).replace(",", ""))
            except ValueError:
                continue
            unit = (m.group(3) or "").replace(" ", "")
            usd = bool(m.group(1)) or unit in ("달러", "USD", "$")
            if unit == "만원":
                v *= 10000
            if v <= 0 or (not usd and v < 100):
                continue
            return v, "USD" if usd else "KRW"
    return None, None


# 증권사 자기 이름(상장 모회사)으로 시작하는 제목은 종목 리포트가 아님 — "상상인 FICC Brief"를 상상인(종목)으로 읽었음
_TG_SELF_NAMES = {"상상인", "메리츠금융지주", "키움증권", "신한지주", "현대차증권", "하나금융지주", "유안타증권", "삼성증권",
                  "미래에셋증권", "한국금융지주", "NH투자증권", "대신증권", "교보증권", "한화투자증권", "DB금융투자", "SK증권"}
_tg_names_src = None
_tg_names_re = None


def _tg_name_index(kr_names: dict, us_names: dict):
    """제목 맨 앞 종목 이름 찾기용 — 긴 이름 먼저(삼성전자우보다 삼성전자 오탐 방지는 아래 경계로)."""
    global _tg_names_src, _tg_names_re
    key = (len(kr_names), len(us_names))
    if _tg_names_src != key:
        names = sorted({**kr_names, **us_names}, key=len, reverse=True)
        _tg_names_re = {n: re.compile(r"^" + re.escape(n) + r"(?![가-힣A-Za-z0-9])") for n in names
                        if len(n) >= 2 and n not in _TG_SELF_NAMES}
        _tg_names_src = key
    return _tg_names_re


def tg_extract(text: str, kr_codes: dict, us_tickers: set, kr_names: dict | None = None, us_names: dict | None = None) -> dict:
    """글 → {codes: [국내 티커 005930.KS], us: [NVDA], opinion, target, cur, analyst, title, single}.
    kr_codes: {6자리 코드: 국내 티커}, us_tickers: 미국 티커 집합 (목록에 있는 것만 인정 — 숫자 오탐 방지).
    kr_names/us_names: {이름: 티커} — 코드 없이 제목이 종목 이름으로 시작하는 글("금호건설 BUY/15,000원", "테슬라").
    의견·목표가는 종목이 하나인 글(single)에서만 그 종목 것으로 본다(여러 종목 데일리·업종 글 제외)."""
    codes = []
    for m in re.finditer(r"\(\s*(?:A)?(\d[0-9A-Z]{5})(?:\s*\.?\s*K[SQ])?\s*(?:[/,][^)]{0,20})?\)|(?<![0-9A-Z])(\d[0-9A-Z]{5})\s*\.?\s*K[SQ](?![A-Za-z])", text):
        c = m.group(1) or m.group(2)
        t = kr_codes.get(c)
        if t and t not in codes:
            codes.append(t)
    us = []
    for m in re.finditer(r"(?<![A-Za-z])([A-Z]{1,5}(?:[./][A-Z])?)\s*[.\s]\s*US(?![A-Za-z])|\$([A-Z]{2,5})(?![A-Za-z])", text):
        t = (m.group(1) or m.group(2) or "").replace(".", "/")
        if t in us_tickers and t not in us:
            us.append(t)
    tgt, cur = _tg_target(text)
    head = re.match(r"\s*\[([^\]\n]{3,60})\]", text)
    lines = [l.strip(" ■□◆◈▶️►●💡📮★☆『』「」-*") for l in text.splitlines() if l.strip(" ■□◆◈▶️►●💡📮★☆『』「」-*")]
    title = next((l for l in lines if not (l.startswith("[") and l.endswith("]"))), lines[0] if lines else "")
    if not codes and not us and (kr_names or us_names):   # 코드 없이 종목 이름으로 시작하는 제목 (+ 한국IR협의회 형식, 12-08)
        cands = [re.sub(r"^\[[^\]]*\]\s*", "", title).strip()]
        m_ir = re.search(r"리서치\s*보고서\s*[:：]\s*([^\n]+)", text) or (
            re.search(r"(?m)^\s*[○ㅇ]\s*([^\n:：]+?)\s*[:：]\s*https?://", text) if "리서치 보고서" in text else None)
        if m_ir:
            cands.append(m_ir.group(1).strip())
        idx = _tg_name_index(kr_names or {}, us_names or {})
        for t0 in cands:
            for n, rx in idx.items():
                if rx.match(t0):
                    tk = (kr_names or {}).get(n) or (us_names or {}).get(n)
                    (codes if tk.endswith((".KS", ".KQ")) else us).append(tk)
                    break
            if codes or us:
                break
    single = len(codes) + len(us) == 1
    return {"codes": codes, "us": us, "opinion": _tg_opinion(text), "target": tgt if single else None,
            "cur": cur if single else None, "analyst": head.group(1).strip() if head else "", "title": title[:160],
            "single": single}


# ── 증권사 리포트 목록 (11-24) — 네이버 리서치 4종·한경 컨센서스·Nasdaq 애널리스트 ───────────────
# 텔레그램(속보·코멘트)과 함께 리포트 기록을 모은다. 네이버: 전체 증권사 종목·산업·시황·경제 리포트(본문 요약·PDF 링크),
# 한경: 목표가·투자의견이 표 칸으로 따로 있어 정확. 모두 키 없음, 사이트 내부 주소라 구조가 바뀌면 빈 목록.
NAVER_RESEARCH_CATS = {"company": "종목", "industry": "산업", "market": "시황", "economy": "경제"}
_OP_WORD = {"buy": "buy", "매수": "buy", "strongbuy": "buy", "outperform": "buy", "tradingbuy": "buy", "비중확대": "buy", "overweight": "buy",
            "hold": "hold", "중립": "hold", "neutral": "hold", "marketperform": "hold", "보유": "hold", "notrated": None, "nr": None,
            "sell": "sell", "매도": "sell", "underperform": "sell", "비중축소": "sell", "reduce": "sell", "underweight": "sell"}


def norm_opinion(v: str | None) -> str | None:
    k = re.sub(r"[\s\-_.()]", "", str(v or "")).lower()
    return _OP_WORD.get(k)


def fetch_naver_research(cat: str, size: int = 100) -> list[dict]:
    """네이버 리서치 목록 [{rid, cat, code, name, title, broker, date, url}] (최신 먼저). cat: company·industry·market·economy."""
    try:
        r = requests.get(f"https://m.stock.naver.com/api/research/{cat}", params={"pageSize": size, "page": 1},
                         headers=_TG_HEADERS, timeout=12)
        r.raise_for_status()
        items = r.json() or []
    except Exception as e:
        log.warning(f"네이버 리서치 {cat} 실패: {e}")
        return []
    out = []
    for x in items:
        rid = x.get("researchId")
        if not rid:
            continue
        out.append({"rid": int(rid), "cat": cat, "code": x.get("itemCode") or "", "name": x.get("itemName") or x.get("industryName") or "",
                    "title": (x.get("title") or "").strip(), "broker": (x.get("brokerName") or "").strip(),
                    "date": str(x.get("writeDate") or "")[:10], "url": x.get("endUrl") or ""})
    return out


def fetch_naver_research_detail(cat: str, rid: int) -> dict:
    """리포트 상세 → {text(본문 요약, 태그 뺀 글), pdf, opinion, target, cur}. 실패 시 {}."""
    try:
        r = requests.get(f"https://m.stock.naver.com/api/research/{cat}/{rid}", headers=_TG_HEADERS, timeout=12)
        r.raise_for_status()
        c = (r.json() or {}).get("researchContent") or {}
    except Exception as e:
        log.warning(f"네이버 리서치 상세 {cat}/{rid} 실패: {e}")
        return {}
    text = _tg_text(re.sub(r"(?i)</p>", "\n", c.get("content") or ""))
    tgt, cur = _tg_target(text)
    op = norm_opinion(c.get("opinion")) or _tg_opinion(text)
    return {"text": text[:3000], "pdf": c.get("attachUrl") or "", "opinion": op,
            "target": float(str(c.get("targetPrice")).replace(",", "")) if str(c.get("targetPrice") or "").replace(",", "").isdigit() else tgt,
            "cur": "KRW" if tgt or c.get("targetPrice") else None}


def fetch_hankyung_reports(sdate: str, edate: str, report_type: str = "CO", max_pages: int = 3) -> list[dict]:
    """한경 컨센서스 리포트 [{rid, date, code, name, title, summary, target, opinion, analyst, broker, pdf}].
    report_type: CO(기업)·IN(산업). 목표가·의견은 표 칸 그대로(오탐 없음)."""
    out = []
    for page in range(1, max_pages + 1):
        try:
            t = requests.get("https://consensus.hankyung.com/analysis/list",
                             params={"sdate": sdate, "edate": edate, "now_page": page, "report_type": report_type, "pagenum": 80},
                             headers=_TG_HEADERS, timeout=15).text
        except Exception as e:
            log.warning(f"한경 컨센서스 실패: {e}")
            break
        rows = re.findall(r"<tr[^>]*>(.*?)</tr>", t, re.S)[1:]
        n = 0
        for row in rows:
            cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
            rid = re.search(r"report_idx=(\d+)", row)
            if len(cells) < 6 or not rid:
                continue
            title = _tg_text(re.search(r"<a [^>]*>(.*?)</a>", cells[1], re.S).group(1)) if "<a " in cells[1] else _tg_text(cells[1])
            summary = " / ".join(_tg_text(li) for li in re.findall(r"<li>(.*?)</li>", cells[1], re.S))
            code = re.search(r"\((\d[0-9A-Z]{5})\)", title)
            tgt = _tg_text(cells[2]).replace(",", "")
            out.append({"rid": int(rid.group(1)), "date": _tg_text(cells[0])[:10], "code": code.group(1) if code else "",
                        "name": title.split("(")[0].strip() if code else "", "title": title, "summary": summary[:600],
                        "target": float(tgt) if tgt.replace(".", "").isdigit() and float(tgt) > 0 else None,
                        "opinion": norm_opinion(_tg_text(cells[3])), "analyst": _tg_text(cells[4]), "broker": _tg_text(cells[5]),
                        "pdf": f"https://consensus.hankyung.com/analysis/downpdf?report_idx={rid.group(1)}"})
            n += 1
        if n < 80:
            break
    return out


def report_change(text: str) -> str | None:
    """리포트 앞부분의 목표가·커버리지 변화 표현 → 'up'(상향)·'down'(하향)·'new'(신규·커버리지 개시)·'keep'(유지) 또는 None.
    "목표주가 84,000원으로 +12.0% 상향", "BUY/190,000원 (유지/상향)", "투자의견 BUY(신규)"."""
    head = (text or "")[:400]
    if re.search(r"커버리지\s*개시|신규\s*(?:커버|편입)|Initiat|\(\s*신규\s*\)|/\s*신규|신규\s*/", head, re.I):
        return "new"
    m = re.search(r"(?:목표\s*주가|목표가|TP)[^\n]{0,40}?(상향|하향|유지)|\(\s*유지\s*/\s*(상향|하향|유지)\s*\)|\(\s*(상향|하향)\s*\)", head)
    if m:
        w = next(g for g in m.groups() if g)
        return {"상향": "up", "하향": "down", "유지": "keep"}[w]
    return None


def broker_key(name: str) -> str:
    """증권사 이름 묶음 키 — '신한투자증권'·'신한투자증권 리서치'·'키움증권 미국' → '신한'·'키움' (같은 리포트를 출처끼리 묶을 때)."""
    n = (name or "").strip().split()[0] if (name or "").strip() else ""
    return re.sub(r"(투자증권|금융투자|증권|투자)$", "", n) or n


def fetch_nasdaq_analyst(ticker: str) -> dict:
    """미국 종목 애널리스트 컨센서스(Nasdaq) → {target, low, high, buy, hold, sell, rating, history:[{date, buy, hold, sell}]}. 실패 시 {}."""
    hdr = {**_TG_HEADERS, "Accept": "application/json"}
    sym = ticker.replace("/", ".")
    out = {}
    try:
        d = (requests.get(f"https://api.nasdaq.com/api/analyst/{sym}/targetprice", headers=hdr, timeout=12).json() or {}).get("data") or {}
        c = d.get("consensusOverview") or {}
        out = {"target": c.get("priceTarget"), "low": c.get("lowPriceTarget"), "high": c.get("highPriceTarget"),
               "buy": c.get("buy"), "hold": c.get("hold"), "sell": c.get("sell")}
        hist = []
        for h in (d.get("historicalConsensus") or [])[-12:]:
            z = h.get("z") or {}
            hist.append({"date": h.get("x"), "buy": z.get("buy"), "hold": z.get("hold"), "sell": z.get("sell"), "target": h.get("y")})
        out["history"] = hist
        r = (requests.get(f"https://api.nasdaq.com/api/analyst/{sym}/ratings", headers=hdr, timeout=12).json() or {}).get("data") or {}
        out["rating"] = r.get("meanRatingType")
        out["brokers"] = (r.get("brokerNames") or [])[:30]
    except Exception as e:
        log.warning(f"Nasdaq 애널리스트 {ticker} 실패: {e}")
    return out if out.get("target") else {}


def fetch_kr_stock_days_daum(code: str, count: int = 260) -> list[dict]:
    """국내 종목 일별 시세 — 다음 금융 종목 일별(KRX 정규장 시가·고가·저가·종가·거래량·실제 거래대금, 약 8,000일).
    단위는 주·원 그대로(11-23: 삼성전자 11-20 16,646,588주·3,074,615,398,400원). 한 쪽 100일씩.
    장 시작 전 오늘 줄은 거래량 0으로 미리 오므로 거래 없는 줄은 뺀다. [{date, open, high, low, close, volume, amount}] (오래된 날 먼저), 실패 시 []."""
    sym = "A" + code.split(".")[0]
    rows, page = [], 1
    try:
        while len(rows) < count and page <= 5:
            r = requests.get(f"https://finance.daum.net/api/quote/{sym}/days",
                             params={"symbolCode": sym, "page": page, "perPage": 100, "pagination": "true"},
                             headers={**_DAUM_INV_HEADERS, "Referer": f"https://finance.daum.net/quotes/{sym}"}, timeout=10)
            r.raise_for_status()
            j = r.json()
            data = j.get("data") or []
            for x in data:
                vol = _safe(x.get("accTradeVolume"))
                if not vol:
                    continue
                rows.append({"date": str(x.get("date") or "")[:10], "open": _safe(x.get("openingPrice")),
                             "high": _safe(x.get("highPrice")), "low": _safe(x.get("lowPrice")),
                             "close": _safe(x.get("tradePrice")), "volume": int(vol),
                             "amount": int(_safe(x.get("accTradePrice")) or 0) or None})
            if not data or page >= (j.get("totalPages") or 1):
                break
            page += 1
    except Exception as e:
        log.warning(f"fetch_kr_stock_days_daum({code}): {e}")
        if not rows:
            return []
    rows.sort(key=lambda x: x["date"])
    return rows[-count:]


def fetch_kr_market_volume_history(index: str, count: int = 300) -> dict[str, int]:
    """코스피·코스닥 일별 시장 전체 거래량(주) 과거치 — 네이버 fchart(1990년~, 단위 천주). {날짜: 주}."""
    try:
        t = requests.get(f"https://fchart.stock.naver.com/sise.nhn?symbol={index}&timeframe=day"
                         f"&count={count}&requestType=0", headers=_NAVER_RT_HEADERS, timeout=10).text
    except Exception as e:
        log.warning(f"fetch_kr_market_volume_history({index}): {e}")
        return {}
    out = {}
    for row in re.findall(r'data="([^"]+)"', t):
        p = row.split("|")
        if len(p) >= 6 and len(p[0]) == 8 and p[5].isdigit():
            out[f"{p[0][:4]}-{p[0][4:6]}-{p[0][6:]}"] = int(p[5]) * 1000
    return out


def us_market_flow(stocks: list[dict], quotes: dict | None = None, day: str | None = None) -> dict:
    """미국 시장 전체 거래량·거래대금 누적 — 보통주(우선주·워런트 등 제외)만.
    quotes(fetch_us_quotes_naver 결과)가 있으면 네이버 종목별 누적 거래량·실제 체결 금액 합계(11-21~),
    없으면 예전 방식(현재가 × 거래량 추정). 네이버 누적값은 정규장 시작 때 0부터 다시 세고 애프터까지 더해진다
    (프리마켓은 안 들어감 — 11-23 확인). day를 주면 그날 체결이 없는 종목(전날 누적이 남아 있음)은 뺀다."""
    vol = amt = 0.0
    n = 0
    for s in stocks or []:
        if s.get("non_common"):
            continue
        if quotes is not None:
            q = quotes.get(_norm_us_ticker(s.get("ticker", ""))) or {}
            if day and str(q.get("traded_at") or "")[:10] != day:
                continue
            v, a = q.get("volume") or 0, q.get("value") or 0
        else:
            v = s.get("volume") or 0
            a = v * (s.get("price") or 0)
        if v > 0 and a > 0:
            vol += v; amt += a; n += 1
    return {"volume": int(vol), "amount": int(amt), "count": n}


def fetch_ohlcv(ticker: str, period: str = "1y", interval: str = "1d", years: int | None = None,
                _kr_fill: bool = True) -> list[dict]:
    """
    Yahoo Finance chart API로 OHLCV 데이터 조회.

    interval: '1m'|'5m'|'15m'|'30m'|'60m'|'1d'|'mo'(월봉)|'yr'(연봉, 월봉을 연 단위로 재집계)
    period:   1d/mo/yr일 때만 사용: '1mo'|'3mo'|'6mo'|'1y'|'2y' (mo/yr은 무시하고 10y 기본 사용)
    years:    1d/mo/yr일 때만 사용, 지정 시 period 무시 — period1/period2(유닉스 타임스탬프)로
              정확히 N년 전부터 지금까지 조회 (range 프리셋에 없는 2년 초과 임의 기간용)
    반환 time 필드:
      - 1d/mo/yr: 'YYYY-MM-DD' 문자열 (Lightweight Charts BusinessDay)
      - 분봉/시봉: UTC UNIX 초 정수 (Lightweight Charts UTCTimestamp)
    """
    daily_family = interval in _DAILY_FAMILY_YF_INTERVAL

    # 국내 일봉: 야후는 최신 거래일 봉의 종가가 하루 가까이 비어 있어(빈 봉은 버려짐) 신호가 하루 늦게
    # 계산됐음(11-12 확인) → 야후(KRX 공식) + 야후에 없는 최신 거래일 1개를 야후 meta의 KRX 값으로 보충.
    # 야후가 아예 실패하면 네이버 차트 API 전체(애프터마켓 가격 섞임 — 없는 것보단 나음).
    if _kr_fill and interval == "1d" and ticker.upper().endswith((".KS", ".KQ")):
        rows = fetch_ohlcv(ticker, period, interval, years, _kr_fill=False)
        if not rows:
            return _fetch_kr_daily_naver(ticker, period, years)
        bar = _kr_latest_bar_rt(ticker)
        if bar and bar["time"] > rows[-1]["time"]:
            rows.append(bar)
        return rows

    if not daily_family:
        yf_interval, yf_range = _INTERVAL_MAP.get(interval, ("5m", "5d"))
        url = (
            f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol(ticker)}"
            f"?interval={yf_interval}&range={yf_range}"
        )
    else:
        yf_interval = _DAILY_FAMILY_YF_INTERVAL[interval]
        if years:
            period2 = int(time.time())
            period1 = period2 - years * 365 * 86400
            url = (
                f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol(ticker)}"
                f"?interval={yf_interval}&period1={period1}&period2={period2}"
            )
        else:
            yf_range = "10y" if interval in ("mo", "yr") else _PERIOD_RANGE.get(period, "1y")
            url = (
                f"https://query1.finance.yahoo.com/v8/finance/chart/{yahoo_symbol(ticker)}"
                f"?interval={yf_interval}&range={yf_range}"
            )
    try:
        r = requests.get(url, headers=YF_HEADERS, timeout=15)
        r.raise_for_status()
        data    = r.json()
        result  = data["chart"]["result"][0]
        ts_list = result["timestamp"]
        ohlcv   = result["indicators"]["quote"][0]

        rows   = []
        opens  = ohlcv.get("open",   [])
        highs  = ohlcv.get("high",   [])
        lows   = ohlcv.get("low",    [])
        closes = ohlcv.get("close",  [])
        vols   = ohlcv.get("volume", [])

        for i, ts in enumerate(ts_list):
            o = _safe(opens[i]  if i < len(opens)  else None)
            h = _safe(highs[i]  if i < len(highs)  else None)
            l = _safe(lows[i]   if i < len(lows)   else None)
            c = _safe(closes[i] if i < len(closes) else None)
            v = int(vols[i] or 0) if i < len(vols) and vols[i] else 0
            if c is None:
                continue

            # 1d/mo/yr: 날짜 문자열 / 분봉·시봉: UTC 타임스탬프(초)
            time_val = ts if not daily_family else datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")

            rows.append({
                "time":     time_val,
                "open":     round(o or c, 2),
                "high":     round(h or c, 2),
                "low":      round(l or c, 2),
                "close":    round(c, 2),
                "volume":   v,
            })
        if interval == "yr":
            rows = _resample_yearly(rows)
        return rows
    except Exception as e:
        log.warning(f"fetch_ohlcv({ticker}, {interval}, {period}): {e}")
        return []


def fetch_indices() -> list[dict]:
    """지수 19개를 ThreadPoolExecutor로 병렬 조회"""
    symbols_meta = [
        ("^GSPC",   "S&P 500"),
        ("^IXIC",   "NASDAQ"),
        ("^DJI",    "Dow Jones"),
        ("^RUT",    "Russell 2000"),
        ("^SOX",    "PHLX Semi"),
        ("^VIX",    "VIX"),
        ("CL=F",    "WTI Crude"),
        ("GC=F",    "Gold"),
        ("BTC-USD",  "Bitcoin"),
        ("^TNX",     "10Y Yield"),
        ("DX-Y.NYB", "DXY"),
        ("EURUSD=X", "EUR/USD"),
        ("JPY=X",    "USD/JPY"),
        ("KRW=X",    "USD/KRW"),
        ("^KS11",    "KOSPI"),
        ("^KQ11",    "KOSDAQ"),
        ("ES=F",     "US500"),
        ("YM=F",     "US30"),
        ("NQ=F",     "US Tech 100"),
    ]

    def _fetch_one(sym_label: tuple) -> tuple:
        sym, label = sym_label
        q = fetch_quote(sym)
        if q and q.get("price"):
            return label, {"name": label, "value": q["price"], "change": q["change"], "change_pct": q["change_pct"]}
        return label, _INDEX_FALLBACK.get(label, {"name": label, "value": 0, "change": 0, "change_pct": 0})

    results: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=16) as pool:
        futures = {pool.submit(_fetch_one, sm): sm for sm in symbols_meta}
        for future in as_completed(futures):
            label, data = future.result()
            results[label] = data

    return [results[label] for _, label in symbols_meta if label in results]


_INDEX_FALLBACK = {
    "S&P 500":      {"name": "S&P 500",      "value": 5248.32,  "change":  18.54,  "change_pct":  0.35},
    "NASDAQ":       {"name": "NASDAQ",        "value": 16428.82, "change": -45.23,  "change_pct": -0.27},
    "Dow Jones":    {"name": "Dow Jones",     "value": 39387.76, "change": 125.08,  "change_pct":  0.32},
    "Russell 2000": {"name": "Russell 2000",  "value": 2082.47,  "change":   8.34,  "change_pct":  0.40},
    "PHLX Semi":    {"name": "PHLX Semi",     "value": 5000.00,  "change":  25.00,  "change_pct":  0.50},
    "VIX":          {"name": "VIX",           "value":   13.52,  "change":  -0.48,  "change_pct": -3.43},
    "WTI Crude":    {"name": "WTI Crude",     "value":   82.45,  "change":   0.87,  "change_pct":  1.07},
    "Gold":         {"name": "Gold",          "value": 2325.80,  "change": -12.30,  "change_pct": -0.53},
    "Bitcoin":      {"name": "Bitcoin",       "value": 67500.0,  "change": 850.0,   "change_pct":  1.28},
    "10Y Yield":    {"name": "10Y Yield",     "value":     4.42, "change":   0.03,  "change_pct":  0.68},
    "DXY":          {"name": "DXY",           "value":    99.57, "change":  -0.18,  "change_pct": -0.18},
    "EUR/USD":      {"name": "EUR/USD",       "value":    1.082, "change":  -0.001, "change_pct": -0.11},
    "USD/JPY":      {"name": "USD/JPY",       "value":  148.50,  "change":  -0.32,  "change_pct": -0.22},
    "USD/KRW":      {"name": "USD/KRW",       "value": 1350.00,  "change":   2.50,  "change_pct":  0.19},
    "KOSPI":        {"name": "KOSPI",         "value": 2700.00,  "change":  15.00,  "change_pct":  0.56},
    "KOSDAQ":       {"name": "KOSDAQ",        "value":  870.00,  "change":   3.50,  "change_pct":  0.40},
    "US500":        {"name": "US500",         "value": 5230.00,  "change":  18.00,  "change_pct":  0.34},
    "US30":         {"name": "US30",          "value": 38950.00, "change": 120.00,  "change_pct":  0.31},
    "US Tech 100":  {"name": "US Tech 100",   "value": 18350.00, "change": -55.00,  "change_pct": -0.30},
}


_YF_HTML_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}

def fetch_pe_eps_yahoo(tickers: list[str], daily_limit: int = 500) -> dict[str, dict]:
    """Yahoo Finance 종목 페이지 HTML 파싱으로 PE(TTM), EPS(TTM) 수집.

    - 일일 한도 없음 (공개 HTML 페이지)
    - data-field="trailingPE"가 두 번 등장: 첫 번째=PE, 두 번째=EPS
    - 반환: {ticker: {"pe": float|None, "eps": float|None}}
    """
    result: dict[str, dict] = {}
    batch = tickers[:daily_limit]

    for ticker in batch:
        try:
            r = requests.get(
                f"https://finance.yahoo.com/quote/{yahoo_symbol(ticker)}/",
                headers=_YF_HTML_HEADERS,
                timeout=10,
            )
            if r.status_code != 200:
                log.debug(f"fetch_pe_eps YF {ticker}: HTTP {r.status_code}")
                continue
            vals = re.findall(
                r'data-value="([^"]+)"[^>]*data-field="trailingPE"',
                r.text,
            )
            if not vals:
                continue
            try:
                pe = round(float(vals[0]), 1) if vals[0] not in ("", "N/A") else None
            except (ValueError, TypeError):
                pe = None
            eps = None
            if len(vals) >= 2:
                try:
                    eps = round(float(vals[1]), 2) if vals[1] not in ("", "N/A") else None
                except (ValueError, TypeError):
                    eps = None
            if pe is not None or eps is not None:
                result[ticker] = {"pe": pe, "eps": eps}
        except Exception as e:
            log.debug(f"fetch_pe_eps({ticker}): {e}")
        time.sleep(0.4)

    log.info(f"fetch_pe_eps 완료: {len(result)}/{len(batch)}개")
    return result


def _clean_summary(raw: str, max_len: int = 280) -> str:
    """RSS summary/description 필드의 HTML 태그 제거 + 길이 제한 (음성 브리핑 대본 재료용)."""
    import html as _html
    text = _html.unescape(re.sub(r"<[^>]+>", "", raw or "")).strip()
    text = re.sub(r"\s+", " ", text)
    return text[:max_len]


# 12-06: 제목의 대문자 낱말을 그대로 종목으로 봐서 「F-16」→F(포드), 「C.I.A.」→C, 「U.K.」→K, 「PG&E」→PG처럼 잘못 붙었다.
# 약어 안의 글자(앞뒤에 . - & ' /)는 빼고, 한 글자·영어 낱말과 같은 종목은 「$F」「(F)」「(NYSE: F)」처럼 분명히 쓴 때만.
_AMBIG_TICKERS = {"A", "C", "D", "F", "K", "O", "T", "V", "W", "X",
                  "ALL", "AN", "ED", "FAST", "HAS", "IP", "IT", "KEY", "LOW", "NET", "NOW", "ON", "PM", "SO", "TEAM", "WELL", "FANG"}
_TICKER_TOKEN_RE = re.compile(r"(?<![\w.&'’/-])([A-Z]{1,5})(?![\w&'’/-]|\.[A-Z])")
_TICKER_EXPLICIT_RE = re.compile(r"\$([A-Z]{1,5})\b|\((?:(?:NYSE|NASDAQ|Nasdaq|NYSEARCA|AMEX)\s*:\s*)?([A-Z]{1,5})\)")


def extract_ticker(title: str) -> str | None:
    for m in _TICKER_EXPLICIT_RE.finditer(title or ""):
        cand = m.group(1) or m.group(2)
        if cand in TICKER_SET:
            return cand
    for cand in _TICKER_TOKEN_RE.findall(title or ""):
        if cand in TICKER_SET and cand not in _AMBIG_TICKERS:
            return cand
    return None


def _to_timestamp(published_parsed) -> int:
    """feedparser published_parsed(UTC struct_time) → Unix 초"""
    if not published_parsed:
        return int(time.time())
    try:
        return int(calendar.timegm(published_parsed))
    except Exception:
        return int(time.time())


_NAIVE_TIME_RE = re.compile(r"^\s*\d{4}-\d{2}-\d{2}[ T]\d{1,2}:\d{2}(:\d{2})?\s*$")


def _entry_published_utc(entry, feed_info: dict):
    """feedparser published_parsed를 UTC struct_time으로. 피드에 naive_tz="KST"가 있고 발행 시각 문자열에
    시간대 표시가 없으면(예: "2026-11-09 17:11:16") 한국 시각으로 보고 9시간을 뺀다.
    문자열에 +0900 등이 붙어 오면 feedparser가 이미 맞게 변환하므로 건드리지 않는다(이중 보정 방지)."""
    pp = entry.get("published_parsed")
    if not pp or feed_info.get("naive_tz") != "KST":
        return pp
    if not _NAIVE_TIME_RE.match(entry.get("published", "") or ""):
        return pp
    try:
        return time.gmtime(calendar.timegm(pp) - 9 * 3600)
    except Exception:
        return pp


def _time_ago(published_parsed) -> str:
    if not published_parsed:
        return "최근"
    try:
        pub = datetime(*published_parsed[:6], tzinfo=timezone.utc)
        diff = int((datetime.now(timezone.utc) - pub).total_seconds())
        if diff < 60:   # 미래 시각(피드 시간대 오류)이면 음수 대신 "방금"
            return "방금"
        if diff < 3600:
            return f"{diff // 60}분 전"
        if diff < 86400:
            return f"{diff // 3600}시간 전"
        return f"{diff // 86400}일 전"
    except Exception:
        return "최근"


# ── 뉴스 분야 (11-22) ─────────────────────────────────────────────────────────
# 출처 단위로 정하고(피드의 "cat"), "auto:<기본>" 피드만 제목 단어로 고른다. 위에서부터 먼저 맞는 분야.
NEWS_CATS = ("econ", "world", "tech", "energy", "policy", "sports", "general")
_CAT_WORDS = [
    # 스포츠는 나라 이름이 들어가도 세계·정치가 아니라 스포츠로 (11-22 "프로야구 한화, 일본서 훈련", 11-23 스포츠 분리)
    ("sports",  re.compile(r"\b(nfl|nba|mlb|nhl|soccer|football|tennis|golf|olympics?|premier league|world cup|f1|ufc)\b|야구|축구|농구|배구|골프|올림픽|월드컵|K리그|KBO|프로야구|프로축구|선수|전적\]|쇼트트랙|빙속|피겨|e스포츠", re.I)),
    # 연예·부고는 종합으로
    ("general", re.compile(r"\b(celebrity|movie|album)\b|연예|드라마|영화|배우|가수|아이돌|예능|결혼|부고", re.I)),
    ("energy", re.compile(r"\b(oil|crude|opec|brent|natural gas|lng|gasoline|refiner\w*)\b|유가|원유|석유|천연가스|정유|휘발유", re.I)),
    ("tech",   re.compile(r"\b(ai|a\.i\.|chips?|semiconductors?|software|openai|nvidia|apple|google|microsoft|meta|amazon|tesla|cyber\w*|robot\w*|quantum|smartphones?)\b|반도체|인공지능|(?<![A-Za-z])AI(?![A-Za-z])|챗GPT|엔비디아|애플|구글|테슬라|오픈AI|로봇|소프트웨어|플랫폼|해킹|사이버|스마트폰|통신사|배터리|우주", re.I)),
    ("econ",   re.compile(r"\b(stocks?|shares|markets?|economy|economic|inflation|tariffs?|fed|rates?|earnings|banks?|dollar|bonds?|treasur\w*|gdp|trade|investors?|prices?|sales|profit\w*|ipo|merger|acquisition)\b|증시|코스피|코스닥|주가|금리|환율|경제|기업|실적|수출|수입|매출|투자|부동산|은행|금융|물가|관세|산업|공장|일자리|고용|세금|예산|주식|채권|원화|달러", re.I)),
    ("world",  re.compile(r"\b(election|president|war|minister|government|parliament|congress|senate|ukraine|russia|israel|gaza|iran|china|beijing|nato|military|troops|ceasefire|diplomat\w*|sanctions?|trump|white house)\b|대통령|국회|정부|장관|여당|야당|선거|북한|외교|전쟁|국방|군|정상회담|총리|의원|민주당|국민의힘|미국|중국|일본|러시아|우크라|이스라엘|트럼프|(?<![가-힣])이란|가자지구|팔레스타인|중동|나토|유엔|EU|유럽|바레인|시리아|대만|기후총회", re.I)),
]


def _news_cat(feed_info: dict, title: str) -> str:
    cat = feed_info.get("cat", "econ")
    if not cat.startswith("auto:"):
        return cat
    for name, rx in _CAT_WORDS:
        if rx.search(title):
            return name
    return cat[5:]


_NEWS_CAT_MAX = {"econ": 200}   # 경제는 200건, 나머지 분야는 각 60건 — 경제 기사가 많아 다른 분야가 잘려 나가지 않게


def _cut_by_cat(items: list[dict]) -> list[dict]:
    """최신순 목록을 분야별 상한으로 자른다(순서 유지)."""
    cnt: dict[str, int] = {}
    out = []
    for n in items:
        c = n.get("category", "econ")
        if cnt.get(c, 0) < _NEWS_CAT_MAX.get(c, 60):
            cnt[c] = cnt.get(c, 0) + 1
            out.append(n)
    return out


def fetch_news() -> list[dict]:
    """RSS 피드 파싱 + VADER 감성 분석"""
    seen: set[str] = set()
    results: list[dict] = []

    # 11-18: MarketWatch가 이 앱 이름 User-Agent에 400을 줘서 일반 브라우저 이름으로 (다른 피드도 모두 정상 확인)
    _HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"}
    _TIMEOUT = 8  # 소스당 최대 8초 대기

    def _fetch_feed(feed_info: dict):
        """피드 1개 조회 — 여러 개를 동시에 받는다(11-18, 예전엔 하나씩 + Reddit 5초 대기)"""
        try:
            resp = requests.get(feed_info["url"], headers=_HEADERS, timeout=_TIMEOUT)
            resp.raise_for_status()
            return feed_info, feedparser.parse(resp.text), None
        except Exception as e:
            return feed_info, None, e

    with ThreadPoolExecutor(max_workers=8) as ex:
        fetched = list(ex.map(_fetch_feed, RSS_FEEDS))   # 입력 순서 유지

    for feed_info, feed, err in fetched:
        if err is not None:
            log.warning(f"RSS({feed_info['source']}): {err}")
            continue
        try:
            for entry in feed.entries[:_NEWS_PER_FEED]:
                title = html.unescape(entry.get("title", "")).strip()   # &quot; 등 HTML 기호 풀기
                if feed_info.get("gnews") and " - " in title:
                    title = title.rsplit(" - ", 1)[0].strip()   # Google 뉴스: "제목 - Reuters"
                if not title or title in seen or _too_old(entry.get("published_parsed")):
                    continue
                seen.add(title)

                score = _vader.polarity_scores(title)["compound"]
                sentiment = (
                    "positive" if score >= 0.05
                    else "negative" if score <= -0.05
                    else "neutral"
                )

                results.append({
                    "id":        len(results) + 1,
                    "title":     title,
                    "source":    feed_info["source"],
                    "time":      _time_ago(entry.get("published_parsed")),
                    "timestamp": _to_timestamp(entry.get("published_parsed")),
                    "ticker":    extract_ticker(title),
                    "sentiment": sentiment,
                    "score":     round(score, 4),
                    "url":       entry.get("link", ""),
                    "market":    "US",
                    "category":  _news_cat(feed_info, title),
                    # Google 뉴스 요약은 링크 HTML 덩어리라 버림
                    "summary":   "" if feed_info.get("gnews") else _clean_summary(entry.get("summary", "")),
                })
        except Exception as e:
            log.warning(f"RSS({feed_info['source']}): {e}")

    results.sort(key=lambda x: x["timestamp"], reverse=True)   # 피드 순서가 아니라 최신순으로 자른다
    return _cut_by_cat(results)


_NEWS_PER_FEED = 15     # 피드당 기사 수 (11-18 미국 6·국내 10 → 15)
_NEWS_MAX      = 200    # 시장별 최대 기사 수 (11-18 100 → 미국 200·국내 200)
_NEWS_MAX_AGE  = 7 * 86400   # 이보다 오래된 기사는 버림 — 갱신이 멈춘 피드의 옛 글이 섞이지 않게


def _too_old(published_parsed) -> bool:
    if not published_parsed:
        return False
    try:
        return time.time() - calendar.timegm(published_parsed) > _NEWS_MAX_AGE
    except Exception:
        return False


def fetch_kr_market_news() -> list[dict]:
    """국내 경제/증시 RSS 피드 -- VADER는 한글 미지원이라 감성분석 없이 반환(종목별 KR뉴스와 동일 정책)."""
    seen: set[str] = set()
    results: list[dict] = []

    _HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; StockView/1.0; +personal research app)"}
    _TIMEOUT = 8

    def _get_feed(feed_info: dict):
        """피드 1개 조회 -- 8개를 동시에 받아 느린 서버에서도 몇 초 안에 끝나게 한다."""
        try:
            resp = requests.get(feed_info["url"], headers=_HEADERS, timeout=_TIMEOUT)
            resp.raise_for_status()
            return feed_info, feedparser.parse(resp.text).entries[:_NEWS_PER_FEED], None
        except Exception as e:
            return feed_info, [], e

    with ThreadPoolExecutor(max_workers=len(KR_RSS_FEEDS)) as ex:
        fetched = list(ex.map(_get_feed, KR_RSS_FEEDS))   # 입력 순서 유지

    ok_feeds = 0
    for feed_info, entries, err in fetched:
        if err is not None:
            log.warning(f"KR RSS({feed_info['source']}): {err}")
            continue
        ok_feeds += 1
        for entry in entries:
            title = html.unescape(entry.get("title", "")).strip()   # &quot; 등 HTML 기호 풀기 (연합인포맥스)
            if not title or title in seen:
                continue
            pp = _entry_published_utc(entry, feed_info)
            if _too_old(pp):
                continue
            seen.add(title)

            results.append({
                "id":        len(results) + 1,
                "title":     title,
                "source":    feed_info["source"],
                "time":      _time_ago(pp),
                "timestamp": min(_to_timestamp(pp), int(time.time())),   # 미래 시각이 정렬 맨 위로 가지 않게
                "ticker":    None,
                "sentiment": "neutral",
                "score":     0,
                "url":       entry.get("link", ""),
                "market":    "KR",
                "category":  _news_cat(feed_info, title),
                "summary":   _clean_summary(entry.get("summary", "")),
            })

    # 네이버 증권 주요뉴스 (모바일 API, 키 불필요 — 여러 언론사 증시 기사를 네이버가 골라 둔 목록)
    naver = _fetch_naver_main_news(30)
    for n in naver:
        if n["title"] not in seen:
            seen.add(n["title"])
            results.append(n)

    log.info(f"KR RSS: {ok_feeds}/{len(KR_RSS_FEEDS)}개 피드 성공 + 네이버 주요뉴스 {len(naver)}건, 기사 {len(results)}건")
    # 피드 순서가 아니라 최신순으로 자른다 (예전엔 피드 순서대로 100건에서 잘라 뒤쪽 피드가 빠질 수 있었음)
    results.sort(key=lambda x: x["timestamp"], reverse=True)
    return _cut_by_cat(results)


def _fetch_naver_main_news(limit: int = 20) -> list[dict]:
    """네이버 증권 주요뉴스 — m.stock.naver.com/api/news/list?category=mainnews (11-18 확인).
    항목: tit(제목)·ohnm(언론사)·dt(YYYYMMDDHHMMSS, KST)·oid/aid(기사 주소)·subcontent(요약). 실패하면 []."""
    try:
        r = requests.get(f"https://m.stock.naver.com/api/news/list?category=mainnews&pageSize={limit}&page=1",
                         headers=_NAVER_RT_HEADERS, timeout=8)
        r.raise_for_status()
        rows = r.json() or []
    except Exception as e:
        log.warning(f"네이버 주요뉴스: {e}")
        return []
    out = []
    for x in rows:
        title = html.unescape(str(x.get("tit") or "")).strip()
        dt, oid, aid = str(x.get("dt") or ""), x.get("oid"), x.get("aid")
        if not title or len(dt) < 12 or not oid or not aid:
            continue
        try:
            ts = int(datetime.strptime(dt[:14].ljust(14, "0"), "%Y%m%d%H%M%S")
                     .replace(tzinfo=timezone(timedelta(hours=9))).timestamp())
        except ValueError:
            continue
        ts = min(ts, int(time.time()))
        out.append({
            "id":        0,
            "title":     title,
            "source":    "네이버 주요뉴스",
            "time":      _time_ago(time.gmtime(ts)),
            "timestamp": ts,
            "ticker":    None,
            "sentiment": "neutral",
            "score":     0,
            "url":       f"https://n.news.naver.com/mnews/article/{oid}/{aid}",
            "market":    "KR",
            "category":  "econ",
            "summary":   _clean_summary(html.unescape(str(x.get("subcontent") or ""))) + (f" ({x.get('ohnm')})" if x.get("ohnm") else ""),
        })
    return out


def _finnhub_item_to_dict(item: dict) -> dict:
    """Finnhub 뉴스 아이템 → 공통 포맷 변환"""
    ts    = int(item.get("datetime", 0))
    title = item.get("headline", "").strip()
    score = _vader.polarity_scores(title)["compound"]
    sentiment = (
        "positive" if score >= 0.05
        else "negative" if score <= -0.05
        else "neutral"
    )
    ticker = item.get("related", "") or None
    if ticker and ("," in ticker or len(ticker) > 6):
        ticker = None  # 복수 종목 또는 이상한 값 제거
    return {
        "id":        0,
        "title":     title,
        "source":    f"Finnhub/{item.get('source', '')}",
        "category":  "econ",
        "time":      _time_ago(__import__("time").gmtime(ts)) if ts else "최근",
        "timestamp": ts,
        "ticker":    ticker,
        "sentiment": sentiment,
        "score":     round(score, 4),
        "url":       item.get("url", ""),
    }


def fetch_finnhub_news() -> list[dict]:
    """Finnhub 일반 뉴스 (general category, 최신 50건)"""
    url = f"https://finnhub.io/api/v1/news?category=general&token={FINNHUB_KEY}"
    try:
        resp = requests.get(url, timeout=8)
        resp.raise_for_status()
        items = resp.json()
        results = [_finnhub_item_to_dict(i) for i in items[:50] if i.get("headline")]
        log.info(f"Finnhub 일반 뉴스 수집 완료: {len(results)}건")
        return results
    except Exception as e:
        log.warning(f"Finnhub 일반 뉴스 실패: {e}")
        return []


_NEWS_NAME_SUFFIX = re.compile(r",?\s+(Class [A-Z]|Common Stock|Ordinary Shares|American Depositary Shares|Inc\.?|Incorporated|"
                               r"Corporation|Corp\.?|Ltd\.?|Limited|plc|N\.V\.|S\.A\.|L\.P\.|LP|Holdings?|Group|Company|Co\.)$", re.I)
_NEWS_GENERIC_WORDS = {"american", "united", "first", "general", "international", "global", "national", "new", "the", "bank",
                       "energy", "capital", "financial", "technologies", "technology", "health", "pacific", "southern", "western",
                       "advanced", "applied", "digital", "data", "power", "realty", "royal", "standard", "super", "smart"}
_NEWS_ALIAS = {"GOOGL": ["google"], "GOOG": ["google"], "META": ["facebook", "instagram"], "BRK/B": ["berkshire"], "BRK/A": ["berkshire"]}


def _news_keys(ticker: str, name: str) -> tuple[re.Pattern, list[str]]:
    """종목 뉴스 관련도 판단용 — 티커(대소문자 구분, 단어 경계)와 회사 이름 키워드(소문자)."""
    tk = re.escape(ticker.split("/")[0].split(".")[0])
    # 1~2글자 티커(F·ON·IT 등)는 우연히 맞기 쉬워 "(F)"·"$F"·"NYSE: F" 꼴만 인정
    tk_re = (re.compile(rf"\(\s*(?:NYSE|NASDAQ|Nasdaq)?:?\s*{tk}\s*\)|\${tk}(?![A-Za-z])|(?:NYSE|NASDAQ|Nasdaq):\s*{tk}(?![A-Za-z])")
             if len(tk) <= 2 else re.compile(rf"(?<![A-Za-z]){tk}(?![A-Za-z])"))
    n = (name or "").strip()
    for _ in range(3):
        n = _NEWS_NAME_SUFFIX.sub("", n).strip()
    n = re.sub(r"\.com$", "", n, flags=re.I).strip()   # Amazon.com → Amazon
    words = []
    if n:
        words.append(n.lower())                         # "advanced micro devices", "nvidia"
        first = n.split()[0].lower().strip(",.")
        if len(first) >= 4 and first not in _NEWS_GENERIC_WORDS:
            words.append(first)                         # "meta platforms" → "meta"
    words += _NEWS_ALIAS.get(ticker.upper(), [])
    return tk_re, list(dict.fromkeys(words))


def rank_company_news(items: list[dict], ticker: str, name: str, limit: int = 20) -> list[dict]:
    """Finnhub 종목 뉴스는 그 종목 태그만 붙은 여러 종목 시황 기사가 절반쯤(11-24 AAPL 247건 중 Apple 언급 118건) →
    제목에 티커·회사 이름이 있으면 rel 2, 요약에만 있으면 rel 1, 없으면 뺀다. rel 높은 것 → 최신순, 비슷한 제목은 하나만.
    관련 기사가 3건 미만이면 최신 기사로 채우고 rel 0(화면에 '관련도 낮음')."""
    tk_re, words = _news_keys(ticker, name)
    # 이름은 단어 단위로만 (11-24 본문 대조: "affordable"의 ford, "metal·metaverse"의 meta가 잘못 걸렸음)
    name_re = re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(w) for w in words) + r")(?![a-z0-9])") if words else None
    def hit(text: str) -> bool:
        return bool(tk_re.search(text or "")) or bool(name_re and name_re.search((text or "").lower()))
    seen, rel, rest = set(), [], []
    for n in sorted(items, key=lambda x: -(x.get("timestamp") or 0)):
        key = re.sub(r"[^a-z0-9가-힣]", "", (n.get("title") or "").lower())[:60]
        if not key or key in seen:
            continue
        seen.add(key)
        r = 2 if hit(n.get("title")) else 1 if hit(n.get("summary")) else 0
        (rel if r else rest).append(dict(n, rel=r))
    rel.sort(key=lambda x: (-x["rel"], -(x.get("timestamp") or 0)))
    out = rel[:limit]
    if len(out) < 3:
        out += rest[:3 - len(out)]
    return out


def fetch_finnhub_company_news(ticker: str, name: str = "") -> list[dict]:
    """Finnhub 종목별 뉴스 (최근 7일) — name을 주면 관련도 순으로 골라 20건(rank_company_news)"""
    import datetime
    today = datetime.date.today()
    frm   = (today - datetime.timedelta(days=7)).isoformat()
    to    = today.isoformat()
    url = (
        f"https://finnhub.io/api/v1/company-news"
        f"?symbol={ticker}&from={frm}&to={to}&token={FINNHUB_KEY}"
    )
    try:
        resp = requests.get(url, timeout=8)
        resp.raise_for_status()
        items = resp.json()
        if name:
            results = [dict(_finnhub_item_to_dict(i), summary=(i.get("summary") or "")[:300]) for i in items if i.get("headline")]
            results = rank_company_news(results, ticker, name)
            log.info(f"Finnhub {ticker} 종목 뉴스: {len(items)}건 중 관련 {sum(1 for r in results if r['rel'])}건")
            return results
        results = [_finnhub_item_to_dict(i) for i in items[:20] if i.get("headline")]
        results.sort(key=lambda x: x["timestamp"], reverse=True)
        log.info(f"Finnhub {ticker} 종목 뉴스: {len(results)}건")
        return results
    except Exception as e:
        log.warning(f"Finnhub 종목 뉴스 실패 ({ticker}): {e}")
        return []


# 회사 이름이 아닌 다른 이름으로 더 자주 불리는 종목 (기사에 이 낱말이 있으면 그 종목 기사로 본다)
_NEWS_ALIASES = {"GOOGL": ("Google", "Alphabet", "YouTube", "Waymo"), "GOOG": ("Google", "Alphabet"), "META": ("Meta", "Facebook", "Instagram", "Zuckerberg"),
                 "BRK-B": ("Berkshire", "Buffett"), "TSLA": ("Tesla",), "AMZN": ("Amazon", "AWS"), "MSFT": ("Microsoft",), "AAPL": ("Apple", "iPhone"),
                 "NVDA": ("Nvidia", "NVIDIA"), "AVGO": ("Broadcom",), "JPM": ("JPMorgan", "Dimon"), "LLY": ("Lilly",), "WMT": ("Walmart",)}


def _news_mentions(n: dict, ticker: str, name: str | None) -> bool:
    """기사(제목·요약)가 정말 그 종목 이야기인지 — 티커·회사 이름 첫 낱말·별칭 중 하나라도 나오면 True"""
    text = f"{n.get('title') or ''} {n.get('summary') or ''}"
    keys = list(_NEWS_ALIASES.get(ticker, ()))
    if name:
        first = re.sub(r"[^\w&.-]", " ", name).split()
        if first and len(first[0]) >= 3:
            keys.append(first[0])
    if re.search(rf"(?<![\w.-]){re.escape(ticker)}(?![\w-])", text):
        return True
    return any(re.search(rf"\b{re.escape(k)}", text, re.I) for k in keys)


def fetch_finnhub_top_company_news(tickers: list[str], per: int = 4, names: dict | None = None) -> list[dict]:
    """시총 상위 종목의 Finnhub 종목별 뉴스 — 종목당 최신 per건, 3일 이내 (11-22, AlphaVantage 대체).
    무료 한도 분당 60회 → 종목 사이 0.3초 쉬고 30분마다 한 번. 관심종목은 브라우저에만 있어 서버는 시총 상위로 대신한다."""
    if not FINNHUB_KEY:
        return []
    out, seen, cutoff = [], set(), time.time() - 3 * 86400
    for t in tickers:
        for n in fetch_finnhub_company_news(t)[:per]:
            if n["timestamp"] < cutoff or n["title"] in seen:
                continue
            seen.add(n["title"])
            # 12-06: 그 종목으로 검색해 받았다고 다 그 종목 기사는 아님(알트리아 배당 기사에 NVDA) → 기사에 이름이 나올 때만 종목을 붙임
            n["ticker"] = t if _news_mentions(n, t, (names or {}).get(t)) else extract_ticker(n.get("title") or "")
            n["market"] = "US"
            out.append(n)
        time.sleep(0.3)
    out.sort(key=lambda x: x["timestamp"], reverse=True)
    log.info(f"Finnhub 시총 상위 {len(tickers)}종목 뉴스: {len(out)}건")
    return out


# ── 뉴스 제목 한글 번역 (11-22) ───────────────────────────────────────────────
# ① Microsoft Translator 무료판(F0, 월 200만 자) → ② Google Cloud Translation(무료 월 50만 자, 예비) → ③ 원문.
# 서비스별로 이번 달 보낸 글자 수를 직접 세서 상한(무료 한도보다 낮게)에 닿으면 다음 달까지 쓰지 않는다 — 요금 방지.
# 한 번 번역한 제목은 data/news_translations.json에 저장해 다시 보내지 않는다(14일 지나면 지움). 결정: docs/decisions/007
NEWS_TR_FILE   = os.path.join(os.path.dirname(__file__), "data", "news_translations.json")
NEWS_TR_LIMITS = {"ms": 1_900_000, "google": 450_000}   # 월 상한(글자) — 무료 200만·50만에서 여유를 뺀 값
NEWS_TR_NAMES  = {"ms": "Microsoft", "google": "Google Cloud"}
# 번역은 환경변수 STOCKVIEW_TRANSLATE=1인 서버만 한다(11-23) — 집 서버만 켜서 무료 한도를 서버 하나가 쓰게.
# 꺼진 서버(작업 PC 5001·병렬 5002~)도 이미 저장된 번역은 그대로 보여 준다.
NEWS_TR_ENABLED = os.environ.get("STOCKVIEW_TRANSLATE", "").strip() == "1"
_tr_lock  = threading.Lock()          # 파일·메모리 상태 보호
_tr_run   = threading.Lock()          # 번역 작업 한 번에 하나만
_tr_state: dict | None = None
_tr_down: dict[str, tuple[float, str]] = {}   # 서비스 → (다시 시도할 시각, 이유)
_HANGUL = re.compile(r"[가-힣]")
# 하루 몫(12-18): 12-18에 Microsoft 월 상한을 18일 만에 다 써 2주 동안 번역이 멈췄다 → 이번 달 남은 글자를
# 남은 날수로 나눈 만큼만 하루에 쓴다(안 쓴 몫은 다음 날로 넘어감). 화면 뉴스(high)는 하루 몫 전부,
# 종목별 뉴스·지난 기사(low)는 하루 몫의 절반까지만 — 화면 뉴스가 먼저 번역되게.
NEWS_TR_LOW_SHARE = 0.5


def _tr_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def _tr_load() -> dict:
    global _tr_state
    if _tr_state is None:
        try:
            with open(NEWS_TR_FILE, encoding="utf-8") as f:
                _tr_state = json.load(f)
        except (OSError, ValueError):
            _tr_state = {}
        _tr_state.setdefault("titles", {})
        _tr_state.setdefault("usage", {})
        _tr_state.setdefault("log", [])
        _tr_state.setdefault("day", {})         # {"date": "YYYY-MM-DD", 서비스: 오늘 글자}
        _tr_state.setdefault("usage_src", {})   # {월: {"news"|"stock"|"archive": 글자}} — 어디서 많이 쓰는지
    return _tr_state


def _tr_day_cap(p: str, used_month: int) -> float:
    """서비스 p의 오늘 몫 = (월 상한 − 이번 달 쓴 글자) ÷ 이번 달 남은 날수(오늘 포함). UTC 기준(월 집계와 같게)."""
    now = datetime.now(timezone.utc)
    nxt = (now.replace(day=28) + timedelta(days=4)).replace(day=1)
    days_left = max(1, (nxt.date() - now.date()).days)
    return max(0.0, (NEWS_TR_LIMITS[p] - used_month) / days_left)


def _tr_save() -> None:
    st = _tr_load()
    cut = time.time() - 14 * 86400
    st["titles"] = {k: v for k, v in st["titles"].items() if v[2] >= cut}
    st["usage"] = dict(sorted(st["usage"].items())[-6:])   # 최근 6개월만
    st["usage_src"] = dict(sorted(st.get("usage_src", {}).items())[-6:])
    st["log"] = st["log"][-30:]
    tmp = NEWS_TR_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(tmp, NEWS_TR_FILE)


def news_needs_tr(title: str) -> bool:
    """영어(라틴 글자가 있고 한글이 없는) 제목만 번역한다."""
    return bool(title) and not _HANGUL.search(title) and re.search(r"[A-Za-z]{3}", title) is not None


# 금융 기사 용어 사전 (11-26) — Microsoft 무료 번역이 틀리던 말(rout→'폭세', earnings beat→'실적 성향', ground stop→'지상 정지' 등).
# 번역 요청 때 <mstrans:dictionary>로 감싸 이 뜻으로 옮기게 한다. (영어 정규식, 한글)
_TR_GLOSSARY = [
    (r"sell-?offs?", "매도세"), (r"routs?", "폭락"), (r"meltdown", "폭락"), (r"plunges?", "급락"), (r"tumbles?", "급락"),
    (r"earnings beats?", "실적 예상 상회"), (r"beats? (?:earnings |profit |revenue )?(?:estimates|expectations|forecasts)", "예상 상회"),
    (r"miss(?:es)? (?:earnings |profit |revenue )?(?:estimates|expectations|forecasts)", "예상 하회"),
    (r"price targets?", "목표주가"), (r"downgrades?", "투자의견 하향"), (r"upgrades?", "투자의견 상향"),
    (r"guidance", "실적 전망"), (r"buybacks?", "자사주 매입"), (r"share repurchases?", "자사주 매입"),
    (r"rate cuts?", "금리 인하"), (r"rate hikes?", "금리 인상"), (r"all-time highs?", "사상 최고치"), (r"record highs?", "사상 최고치"),
    (r"bull market", "강세장"), (r"bear market", "약세장"), (r"short squeeze", "숏 스퀴즈"), (r"short sellers?", "공매도 세력"),
    (r"ground stops?", "운항 중단"), (r"(?:quant |top |biggest )?movers", "급등락 종목"), (r"chipmakers?", "반도체 기업"), (r"chip stocks", "반도체주"),
    (r"Wall Street", "월가"), (r"Treasur(?:y|ies) yields?", "국채 금리"), (r"yields", "금리"), (r"tariffs?", "관세"),
    (r"outperform", "시장 수익률 상회"), (r"underperform", "시장 수익률 하회"), (r"overweight", "비중 확대"), (r"underweight", "비중 축소"),
    (r"profit warning", "실적 경고"), (r"layoffs?", "감원"), (r"stock split", "주식 분할"),
]
_TR_GLOSS_RE = re.compile(r"\b(" + "|".join(f"(?:{g})" for g, _ in _TR_GLOSSARY) + r")\b", re.I)
_TR_GLOSS_ONE = [(re.compile(rf"^(?:{g})$", re.I), ko) for g, ko in _TR_GLOSSARY]
_TR_VER = 2   # 2 = 용어 사전 적용 (11-26). 1로 번역된 제목 중 사전 단어가 있는 것은 다시 번역


def _tr_mark(text: str) -> str:
    def f(m):
        w = m.group(1)
        ko = next((k for r, k in _TR_GLOSS_ONE if r.match(w)), None)
        return f'<mstrans:dictionary translation="{ko}">{w}</mstrans:dictionary>' if ko else w
    return _TR_GLOSS_RE.sub(f, text)


def _ko_jong(ch: str, jong: int) -> str:
    c = ord(ch) - 0xAC00
    return chr(0xAC00 + c - c % 28 + jong)


def ko_headline(s: str) -> str:
    """번역 제목을 기사 제목체로: '~했습니다/~합니다/~입니다.' → '~했다/~한다/~이다' (11-26, 말투가 섞여 어색하던 것)."""
    if not s:
        return s
    s = re.sub(r"입니다(?=[\s.,;:!?)\]'\"…·\-–—]|$)", "이다", s)
    s = re.sub(r"습니다(?=[\s.,;:!?)\]'\"…·\-–—]|$)", "다", s)
    # '중요합니다'처럼 형용사는 '~하다' (동사 '발표합니다'는 아래에서 '발표한다')
    s = re.sub(r"(중요|필요|가능|불가능|충분|불충분|유사|비슷|확실|불확실|분명|불분명|강력|부족|다양|유효|안전|위험|취약|탄탄|견조|활발|부진|신중|유리|불리|명확|모호|저렴|비싸|조용|치열|심각|미미|상당|유일|동일|적절|부적절|불안|불안정|안정|건강|타당|합리|우세|열세|선명|희박)합니다(?=[\s.,;:!?)\]'\"…·\-–—]|$)", r"\1하다", s)
    # 받침 ㅂ + 니다 (합니다·됩니다·봅니다…) → 받침 ㄴ + 다 (한다·된다·본다)
    s = re.sub(r"([가-힣])니다(?=[\s.,;:!?)\]'\"…·\-–—]|$)",
               lambda m: (_ko_jong(m.group(1), 4) + "다") if (ord(m.group(1)) - 0xAC00) % 28 == 17 else m.group(0), s)
    return s.rstrip(" .")


def news_title_ko(title: str) -> str | None:
    with _tr_lock:
        v = _tr_load()["titles"].get(title)
    return ko_headline(v[0]) if v else None


def _azure_tr_cfg() -> tuple[str, str]:
    """api/azure-translator.txt — 첫 줄 키, 둘째 줄 지역(예: koreacentral). 없으면 ("", "")."""
    try:
        with open(_resolve_api_file("azure-translator.txt"), encoding="utf-8") as f:
            lines = [x.strip() for x in f.read().splitlines() if x.strip() and not x.strip().startswith("#")]
    except OSError:
        return "", ""
    return (lines[0] if lines else ""), (lines[1] if len(lines) > 1 else "")


def _tr_batches(texts: list[str], max_n: int, max_chars: int):
    b, n = [], 0
    for t in texts:
        if b and (len(b) >= max_n or n + len(t) > max_chars):
            yield b
            b, n = [], 0
        b.append(t)
        n += len(t)
    if b:
        yield b


def _tr_err(r) -> RuntimeError:
    """번역 서비스 오류 응답 → 한 줄 설명 (터미널·상태 화면용)."""
    try:
        j = r.json()
        msg = (j.get("error") or {}).get("message") or str(j)[:120]
    except ValueError:
        msg = r.text[:120]
    msg = " ".join(str(msg).split())
    if "has not been used" in msg or "is disabled" in msg:
        msg = "Cloud Translation API가 꺼져 있음 — 콘솔에서 [사용] 필요"
    return RuntimeError(f"HTTP {r.status_code} {msg[:140]}")


def _tr_ms(texts: list[str]) -> list[str]:
    key, region = _azure_tr_cfg()
    headers = {"Ocp-Apim-Subscription-Key": key, "Content-Type": "application/json"}
    if region:
        headers["Ocp-Apim-Subscription-Region"] = region
    # 12-13: 지역 리소스 키가 전 세계 주소(api.cognitive.microsofttranslator.com)에서 401001 → 지역 주소로 (집 서버에서 확인)
    if region:
        url, params = f"https://{region}.api.cognitive.microsoft.com/translator/text/v3.0/translate", {"from": "en", "to": "ko"}
    else:
        url, params = "https://api.cognitive.microsofttranslator.com/translate", {"api-version": "3.0", "from": "en", "to": "ko"}
    r = requests.post(url, params=params, headers=headers, json=[{"Text": t} for t in texts], timeout=20)
    if r.status_code != 200:
        raise _tr_err(r)
    return [x["translations"][0]["text"] for x in r.json()]


def _tr_google(texts: list[str]) -> list[str]:
    if not os.path.exists(GOOGLE_TTS_KEY_FILE):
        raise RuntimeError("서비스 계정 키 없음")
    r = requests.post("https://translation.googleapis.com/language/translate/v2",
                      headers={"Authorization": f"Bearer {_google_tts_token()}"},
                      json={"q": texts, "source": "en", "target": "ko", "format": "text"}, timeout=20)
    if r.status_code != 200:
        raise _tr_err(r)
    return [html.unescape(x["translatedText"]) for x in r.json()["data"]["translations"]]


def _tr_ready(p: str) -> str | None:
    """서비스를 지금 쓸 수 없으면 이유, 쓸 수 있으면 None."""
    if p == "ms" and not _azure_tr_cfg()[0]:
        return "키 없음 (api/azure-translator.txt)"
    if p == "google" and not os.path.exists(GOOGLE_TTS_KEY_FILE):
        return "서비스 계정 키 없음"
    until, why = _tr_down.get(p, (0, ""))
    if time.time() < until:
        return why
    return None


def translate_news_titles(titles: list[str], src: str = "news") -> int:
    """아직 번역 안 된 영어 제목을 번역해 저장. 새로 번역한 개수를 돌려준다. 다른 번역이 돌고 있으면 0.
    src: "news"(화면 뉴스·리포트 — 하루 몫 전부) | "stock"·"archive"(종목별·지난 기사 — 하루 몫의 절반까지)."""
    if not NEWS_TR_ENABLED or not _tr_run.acquire(blocking=False):
        return 0
    try:
        with _tr_lock:
            st = _tr_load()
            # 새 제목 + 용어 사전 전에 번역한 제목 중 사전 단어가 든 것(한 번에 200개까지)
            todo = list(dict.fromkeys(t for t in titles if news_needs_tr(t) and t not in st["titles"]))
            old = [t for t in dict.fromkeys(titles) if t in st["titles"] and len(st["titles"][t]) < 4 and _TR_GLOSS_RE.search(t)]
            todo += old[:200]
        if not todo:
            return 0
        done = 0
        for p, fn, max_n in (("ms", _tr_ms, 100), ("google", _tr_google, 100)):
            if not todo:
                break
            if _tr_ready(p):
                continue
            for batch in _tr_batches(todo, max_n, 9000):
                chars = sum(len(t) for t in batch)
                with _tr_lock:
                    used = st["usage"].setdefault(_tr_month(), {}).get(p, 0)
                    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                    if st["day"].get("date") != today:
                        st["day"] = {"date": today}
                    used_today = st["day"].get(p, 0)
                cap = _tr_day_cap(p, used - used_today) * (1.0 if src == "news" else NEWS_TR_LOW_SHARE)
                while batch and used_today + chars > cap:   # 몫에 맞게 묶음을 줄여 남은 몫까지는 쓴다
                    chars -= len(batch.pop())
                if not batch:
                    # 오늘 몫을 다 씀 — 다음 서비스로(그것도 몫이 없으면 남은 제목은 내일). 하루 한 번만 알림.
                    key = f"{today}:{p}:{src}"
                    if st["day"].get("warned") != key:
                        st["day"]["warned"] = key
                        log.info(f"번역 {NEWS_TR_NAMES[p]}: 오늘 몫 {cap:,.0f}자 중 {used_today:,}자 사용 — {src} 제목은 내일로")
                    break
                if used + chars > NEWS_TR_LIMITS[p]:
                    _tr_down[p] = (time.time() + 3600, f"이번 달 상한 도달 ({used:,}자)")
                    log.warning(f"번역 {NEWS_TR_NAMES[p]}: 이번 달 상한 {NEWS_TR_LIMITS[p]:,}자 도달 — 다음 달까지 쉼")
                    break
                try:
                    out = fn([_tr_mark(t) for t in batch]) if p == "ms" else fn(batch)
                except Exception as e:
                    msg = str(e)
                    # 키·권한 문제(401·403)는 6시간, 그 밖(429·5xx·연결)은 15분 뒤 다시
                    wait = 6 * 3600 if (" 401 " in msg or " 403 " in msg or "키 없음" in msg) else 900
                    _tr_down[p] = (time.time() + wait, msg[:120])
                    log.warning(f"번역 {NEWS_TR_NAMES[p]} 실패: {msg[:200]}")
                    with _tr_lock:
                        st["log"].append([int(time.time()), p, "fail", msg[:120]])
                    break
                now = int(time.time())
                with _tr_lock:
                    u = st["usage"].setdefault(_tr_month(), {})
                    u[p] = u.get(p, 0) + chars
                    st["day"][p] = st["day"].get(p, 0) + chars
                    us = st["usage_src"].setdefault(_tr_month(), {})
                    us[src] = us.get(src, 0) + chars
                    for en, ko in zip(batch, out):
                        if ko:
                            st["titles"][en] = [ko, p, now, _TR_VER]
                    st["log"].append([now, p, "ok", f"{len(batch)}건 {chars}자"])
                done += len(batch)
                todo = [t for t in todo if t not in st["titles"] or len(st["titles"][t]) < 4]
        with _tr_lock:
            _tr_save()
        if done:
            log.info(f"뉴스 제목 번역 {done}건 (남은 {len(todo)}건)")
        return done
    finally:
        _tr_run.release()


def translation_status() -> dict:
    """서비스별 이번 달 사용량·상태 — /api/cache/status와 scripts/news_translate_status.py가 보여 준다."""
    with _tr_lock:
        st = _tr_load()
        u = st["usage"].get(_tr_month(), {})
        out = {"month": _tr_month(), "cached_titles": len(st["titles"]), "providers": [], "enabled": NEWS_TR_ENABLED,
               "last": st["log"][-5:], "today": dict(st.get("day", {})),
               "by_source": dict(st.get("usage_src", {}).get(_tr_month(), {}))}
    for p in ("ms", "google"):
        why = _tr_ready(p)
        out["providers"].append({"id": p, "name": NEWS_TR_NAMES[p], "used": u.get(p, 0),
                                 "limit": NEWS_TR_LIMITS[p], "ok": why is None, "reason": why or ""})
    return out


def fetch_reports() -> list[dict]:
    """공시·리포트 RSS 파싱 (Globe Newswire / PR Newswire / Federal Reserve)"""
    seen: set[str] = set()
    results: list[dict] = []

    for feed_info in REPORT_FEEDS:
        try:
            feed = feedparser.parse(feed_info["url"])
            for entry in feed.entries[:12]:
                title = entry.get("title", "").strip()
                if not title or title in seen:
                    continue
                seen.add(title)

                score = _vader.polarity_scores(title)["compound"]
                sentiment = (
                    "positive" if score >= 0.05
                    else "negative" if score <= -0.05
                    else "neutral"
                )

                results.append({
                    "id":          len(results) + 1,
                    "title":       title,
                    "source":      feed_info["source"],
                    "report_type": feed_info["report_type"],
                    "time":        _time_ago(entry.get("published_parsed")),
                    "timestamp":   _to_timestamp(entry.get("published_parsed")),
                    "ticker":      extract_ticker(title),
                    "sentiment":   sentiment,
                    "score":       round(score, 4),
                    "url":         entry.get("link", ""),
                })
        except Exception as e:
            log.warning(f"REPORT RSS({feed_info['source']}): {e}")

    return results[:50]


# ── 매일 매수/매도 신호 추천 (Brief) ───────────────────────────────────────────
# static/js/chart.js의 _calcSignals()(1400줄~)와 동일한 로직(MACD+RSI+STO+MA50+주봉추세+
# BB%B+RSI다이버전스+KR전략B)을 서버에서 종목 일괄 계산용으로 포팅.
# 아래 _sig_* 함수들은 chart.js의 _calcMA/_calcBB/_calcRSIDivergence/_resampleWeekly/
# _calcCandlePatterns/_calcMACD/_calcStochastic/_calcRSI(1044줄~)와 1:1 대응 — 한쪽을
# 고치면 반대쪽도 같이 확인할 것.
# 단일 파일 유지 원칙(CLAUDE.md)에 따라 별도 모듈로 분리하지 않음.

def _sig_ema(arr: list, period: int) -> list:
    k = 2 / (period + 1)
    r: list = [None] * len(arr)
    start = next((i for i, v in enumerate(arr) if v is not None), None)
    if start is None or start + period - 1 >= len(arr):
        return r
    r[start + period - 1] = sum(v for v in arr[start:start + period] if v is not None) / period
    for i in range(start + period, len(arr)):
        if arr[i] is None or r[i - 1] is None:
            continue
        r[i] = arr[i] * k + r[i - 1] * (1 - k)
    return r


def _sig_sma(arr: list, period: int) -> list:
    r: list = [None] * len(arr)
    for i in range(period - 1, len(arr)):
        sl = arr[i - period + 1:i + 1]
        if None not in sl:
            r[i] = sum(sl) / period
    return r


def _sig_macd(closes: list[float]):
    e12 = _sig_ema(closes, 12)
    e26 = _sig_ema(closes, 26)
    macd = [a - b if a is not None and b is not None else None for a, b in zip(e12, e26)]
    return macd, _sig_ema(macd, 9)


def _sig_rsi(closes: list[float], period: int = 14) -> list:
    n = len(closes)
    r: list = [None] * n
    if n < period + 1:
        return r
    avg_gain = avg_loss = 0.0
    for i in range(1, period + 1):
        d = closes[i] - closes[i - 1]
        if d > 0: avg_gain += d
        else: avg_loss += abs(d)
    avg_gain /= period
    avg_loss /= period
    r[period] = 100 if avg_loss == 0 else 100 - 100 / (1 + avg_gain / avg_loss)
    for i in range(period + 1, n):
        d = closes[i] - closes[i - 1]
        gain = d if d > 0 else 0
        loss = abs(d) if d < 0 else 0
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        r[i] = 100 if avg_loss == 0 else 100 - 100 / (1 + avg_gain / avg_loss)
    return r


def _sig_sto(ohlcv: list[dict], period: int = 14, smooth_d: int = 3):
    n = len(ohlcv)
    raw_k: list = [None] * n
    for i in range(period - 1, n):
        sl = ohlcv[i - period + 1:i + 1]
        hi = max(d["high"] for d in sl)
        lo = min(d["low"] for d in sl)
        raw_k[i] = 50 if hi == lo else (ohlcv[i]["close"] - lo) / (hi - lo) * 100
    return raw_k, _sig_sma(raw_k, smooth_d)


def _sig_bb(closes: list[float], period: int = 20, mult: float = 2.0) -> list:
    mid = _sig_sma(closes, period)
    pb: list = [None] * len(closes)
    for i in range(period - 1, len(closes)):
        sl = closes[i - period + 1:i + 1]
        if mid[i] is None:
            continue
        std = (sum((x - mid[i]) ** 2 for x in sl) / period) ** 0.5
        upper, lower = mid[i] + mult * std, mid[i] - mult * std
        bw = upper - lower
        pb[i] = (closes[i] - lower) / bw if bw > 0 else 0.5
    return pb


def _sig_rsi_divergence(closes: list[float], order: int = 5, min_gap: int = 5, max_gap: int = 60) -> list:
    n = len(closes)
    rsi = _sig_rsi(closes)
    div = [0] * n
    lows, highs = [], []
    for i in range(order, n - order):
        if rsi[i] is None:
            continue
        window = range(i - order, i + order + 1)
        if all(closes[j] >= closes[i] for j in window if j != i): lows.append(i)
        if all(closes[j] <= closes[i] for j in window if j != i): highs.append(i)
    for k in range(1, len(lows)):
        i1, i2 = lows[k - 1], lows[k]
        if not (min_gap <= i2 - i1 <= max_gap): continue
        if rsi[i1] is not None and rsi[i2] is not None and closes[i2] < closes[i1] and rsi[i2] > rsi[i1]:
            div[i2] = 1
    for k in range(1, len(highs)):
        i1, i2 = highs[k - 1], highs[k]
        if not (min_gap <= i2 - i1 <= max_gap): continue
        if rsi[i1] is not None and rsi[i2] is not None and closes[i2] > closes[i1] and rsi[i2] < rsi[i1]:
            div[i2] = -1
    return div


def _sig_resample_weekly(ohlcv: list[dict]) -> list[dict]:
    """일봉(time='YYYY-MM-DD') → 주봉(월요일 기준) 집계. ISO 날짜 문자열은 사전식 정렬이 시간 순서와 같음."""
    by_week: dict[str, dict] = {}
    for bar in ohlcv:
        d = datetime.strptime(bar["time"], "%Y-%m-%d")
        mon_key = (d - timedelta(days=d.weekday())).strftime("%Y-%m-%d")
        if mon_key not in by_week:
            by_week[mon_key] = {"time": mon_key, "high": bar["high"], "low": bar["low"], "close": bar["close"]}
        else:
            w = by_week[mon_key]
            w["high"]  = max(w["high"], bar["high"])
            w["low"]   = min(w["low"],  bar["low"])
            w["close"] = bar["close"]
    return [by_week[k] for k in sorted(by_week.keys())]


def _sig_weekly_trend(ohlcv: list[dict], ma_period: int = 13) -> list:
    weekly = _sig_resample_weekly(ohlcv)
    wc  = [w["close"] for w in weekly]
    wma = _sig_sma(wc, ma_period)
    wt_list = [(w["time"], 0 if wma[i] is None else (1 if wc[i] > wma[i] else -1))
               for i, w in enumerate(weekly)]
    result = [0] * len(ohlcv)
    j = 0
    for i, bar in enumerate(ohlcv):
        while j < len(wt_list) - 1 and wt_list[j + 1][0] <= bar["time"]:
            j += 1
        if j < len(wt_list) and wt_list[j][0] <= bar["time"]:
            result[i] = wt_list[j][1]
    return result


def _sig_candle_patterns(ohlcv: list[dict]) -> list:
    n = len(ohlcv)
    pat = [0] * n
    for i in range(1, n):
        o, h, l, c = ohlcv[i]["open"], ohlcv[i]["high"], ohlcv[i]["low"], ohlcv[i]["close"]
        po, pc = ohlcv[i - 1]["open"], ohlcv[i - 1]["close"]
        body, rng = abs(c - o), h - l
        if rng == 0 or body == 0:
            continue
        upper, lower = h - max(o, c), min(o, c) - l
        if   lower >= 2 * body and upper <= body * 0.3: pat[i] =  1  # Hammer
        elif upper >= 2 * body and lower <= body * 0.3: pat[i] = -1  # Shooting Star
        elif pc < po and c > o and o <= pc and c >= po: pat[i] =  1  # Bullish Engulfing
        elif pc > po and c < o and o >= pc and c <= po: pat[i] = -1  # Bearish Engulfing
    return pat


def _sig_base(ohlcv: list[dict]) -> list:
    """MACD 골든/데드크로스 + RSI 과매수·과매도 + STO 크로스 상태머신 합산 점수."""
    closes = [d["close"] for d in ohlcv]
    n = len(closes)
    sig = [0] * n

    macd, msig = _sig_macd(closes)
    state = 0
    for i in range(1, n):
        if macd[i] is None or msig[i] is None or macd[i-1] is None or msig[i-1] is None:
            pass
        elif macd[i-1] <= msig[i-1] and macd[i] > msig[i]:
            state = 1
        elif macd[i-1] >= msig[i-1] and macd[i] < msig[i]:
            state = -1 if macd[i] < 0 else 0
        sig[i] += state

    rsi = _sig_rsi(closes)
    state = 0
    for i in range(1, n):
        if rsi[i] is None or rsi[i-1] is None:
            pass
        elif rsi[i-1] < 30 and rsi[i] >= 30: state = 1
        elif rsi[i-1] >= 30 and rsi[i] < 30: state = -1
        elif rsi[i-1] > 70 and rsi[i] <= 70: state = -1
        elif rsi[i-1] <= 70 and rsi[i] > 70: state = 1
        sig[i] += state

    k, d = _sig_sto(ohlcv)
    state = 0
    for i in range(1, n):
        if k[i] is None or d[i] is None or k[i-1] is None or d[i-1] is None:
            pass
        else:
            cross_up   = k[i-1] <= d[i-1] and k[i] > d[i]
            cross_down = k[i-1] >= d[i-1] and k[i] < d[i]
            if cross_up and k[i-1] <= 30: state = 1
            if cross_down and k[i-1] >= 70: state = -1
        sig[i] += state

    return sig


def compute_today_signal(ohlcv: list[dict], is_kr: bool) -> int:
    """chart.js _calcSignals()와 동일 로직으로 최신 봉의 최종 신호 점수(-3~+3) 계산.
    데이터 부족(60봉 미만) 시 0 반환."""
    n = len(ohlcv)
    if n < 60:
        return 0
    closes = [d["close"] for d in ohlcv]

    sig = _sig_base(ohlcv)
    div = _sig_rsi_divergence(closes)
    combined = [sig[i] + div[i] for i in range(n)]

    # MA50 추세 필터는 11-28 뺌 — 5년 백테스트에서 넣으면 매수 적중률이 60~65% → 50%로 떨어짐
    # (decisions/003 검증 로직엔 원래 없었음, scripts/backtest_trend_signals.py)

    wtrend = _sig_weekly_trend(ohlcv)
    for i in range(n):
        if wtrend[i] == 1 and combined[i] < 0: combined[i] = 0
        if wtrend[i] == -1 and combined[i] > 0: combined[i] = 0

    pb = _sig_bb(closes)
    sell_thr = 0.85 if is_kr else 0.65
    final = list(combined)
    for i in range(n):
        if pb[i] is None: continue
        if final[i] >= 2 and pb[i] >= 0.35: final[i] = 0
        if final[i] <= -2 and pb[i] <= sell_thr: final[i] = 0

    if is_kr:
        pat = _sig_candle_patterns(ohlcv)
        for i in range(n):
            if final[i] <= -2:
                has_bearish = any(pat[j] < 0 for j in range(max(0, i - 2), i + 1))
                if not has_bearish: final[i] = 0

    # chart.js _applySignalMarkers()의 마커 표시 기준(threshold=2)과 동일하게
    # |score|<2인 약한 신호는 여기서 걸러낸다 — 백테스트 검증 대상도 |score|>=2뿐이었음
    result = final[-1]
    return result if abs(result) >= 2 else 0


_SIG_TERM = {2: "중기", 3: "장기"}
_VOLUME_SURGE_RATIO = 2.0    # 급증 판정 배율 (20일 평균 대비)
_VOLUME_POOL_RATIO  = 1.5    # 배치 계산 단계에서 후보로 남겨둘 최소 배율


def _calc_volume_ratio(ohlcv: list[dict], lookback: int = 20) -> float | None:
    """오늘 거래량 ÷ 최근 lookback거래일(오늘 제외) 평균 거래량."""
    if len(ohlcv) < lookback + 1:
        return None
    vols = [d["volume"] for d in ohlcv[-(lookback + 1):-1] if d.get("volume")]
    if not vols:
        return None
    avg = sum(vols) / len(vols)
    today_vol = ohlcv[-1].get("volume")
    if not avg or not today_vol:
        return None
    return round(today_vol / avg, 2)


def _candle_pattern_today(ohlcv: list[dict]) -> tuple[str, int] | None:
    """오늘(최신) 봉의 캔들 패턴 이름과 방향(+1 상승성/-1 하락성)을 반환. 없으면 None.
    _sig_candle_patterns()와 동일한 판정 기준을 마지막 봉에만 적용(패턴명까지 필요해서 별도 구현)."""
    if len(ohlcv) < 2:
        return None
    o, h, l, c = ohlcv[-1]["open"], ohlcv[-1]["high"], ohlcv[-1]["low"], ohlcv[-1]["close"]
    po, pc = ohlcv[-2]["open"], ohlcv[-2]["close"]
    body, rng = abs(c - o), h - l
    if rng == 0 or body == 0:
        return None
    upper, lower = h - max(o, c), min(o, c) - l
    if   lower >= 2 * body and upper <= body * 0.3: return ("Hammer", 1)
    elif upper >= 2 * body and lower <= body * 0.3: return ("Shooting Star", -1)
    elif pc < po and c > o and o <= pc and c >= po: return ("Bullish Engulfing", 1)
    elif pc > po and c < o and o >= pc and c <= po: return ("Bearish Engulfing", -1)
    return None


def compute_daily_metrics(stocks: list[dict], is_kr: bool, max_workers: int = 20) -> list[dict]:
    """종목별로 1년치 일봉을 한 번만 조회해 신호 점수 + 거래량 급증 비율 + 오늘의 캔들 패턴을
    함께 계산. 신호도 없고 거래량도 평범하고 패턴도 없으면 제외."""
    def _one(stock: dict) -> dict | None:
        ticker = stock["ticker"]
        try:
            ohlcv = fetch_ohlcv(ticker, period="1y", interval="1d")
            if len(ohlcv) < 60:
                return None
            score     = compute_today_signal(ohlcv, is_kr)
            vol_ratio = _calc_volume_ratio(ohlcv)
            pattern   = _candle_pattern_today(ohlcv)
            # 다이버전스는 스윙 확정에 order봉 지연이 있어 마지막 봉엔 거의 안 찍힘 →
            # 최근 10거래일 안에 감지된 가장 최신 신호를 본다
            _div_arr  = _sig_rsi_divergence([b["close"] for b in ohlcv])
            rsi_div   = next((v for v in reversed(_div_arr[-10:]) if v != 0), 0)
            if (not score and (vol_ratio is None or vol_ratio < _VOLUME_POOL_RATIO)
                    and not pattern and not rsi_div):
                return None
            wtrend = _sig_weekly_trend(ohlcv)
            return {
                "ticker":       ticker,
                "name":         stock.get("name_ko") or stock.get("name") or ticker,
                "sector":       stock.get("sector"),
                "price":        stock.get("price"),
                "change_pct":   stock.get("change_pct"),
                "market_cap":   stock.get("market_cap") or 0,
                "score":        score,
                "term":         _SIG_TERM.get(abs(score), "장기") if score else None,
                "volume_ratio": vol_ratio,
                "pattern":      pattern[0] if pattern else None,
                "pattern_dir":  pattern[1] if pattern else 0,
                "rsi_div":      rsi_div,
                "weekly_trend": wtrend[-1] if wtrend else 0,
            }
        except Exception:
            return None

    result: list[dict] = []
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = [ex.submit(_one, s) for s in stocks]
        for fut in as_completed(futures):
            r = fut.result()
            if r:
                result.append(r)

    log.info(f"compute_daily_metrics({'KR' if is_kr else 'US'}): {len(result)}/{len(stocks)}개 (신호 또는 거래량 급증)")
    return result


# ── 신호 연속 유지일수 기록 ──────────────────────────────────────────────────
# 다른 data/*.json과 달리 scripts/가 아닌 app.py의 일일 배치가 직접 쓰는 런타임 상태 파일.
_SIGNAL_HISTORY_STALE_DAYS = 7  # 이 기간 이상 신호가 끊긴 종목은 기록에서 정리

def _load_signal_history() -> dict:
    try:
        if os.path.exists(SIGNAL_HISTORY_FILE):
            with open(SIGNAL_HISTORY_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception as e:
        log.warning(f"signal_history.json 로드 실패: {e}")
    return {}


def _save_signal_history(history: dict) -> None:
    try:
        with open(SIGNAL_HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(history, f, ensure_ascii=False)
    except Exception as e:
        log.warning(f"signal_history.json 저장 실패: {e}")


def _touch_signal_history(history: dict, market: str, direction: str, tickers: list[str], today: str) -> dict:
    """오늘 신호가 뜬 종목들의 연속 유지일수를 갱신하고 {ticker: held_days}를 반환.
    어제도 있었으면 +1일, 끊겼다 다시 뜨면 1일로 리셋, 같은 날 재호출(서버 재시작 등)은 그대로 유지."""
    bucket = history.setdefault(market, {}).setdefault(direction, {})
    yesterday = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")

    held_days: dict = {}
    for ticker in tickers:
        entry = bucket.get(ticker)
        if entry and entry.get("last") == today:
            pass
        elif entry and entry.get("last") == yesterday:
            entry["last"] = today
            entry["days"] = entry.get("days", 1) + 1
        else:
            entry = {"start": today, "last": today, "days": 1}
        bucket[ticker] = entry
        held_days[ticker] = entry["days"]

    cutoff = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=_SIGNAL_HISTORY_STALE_DAYS)).strftime("%Y-%m-%d")
    for t in [t for t, e in bucket.items() if e.get("last", "") < cutoff]:
        del bucket[t]

    return held_days


def _enrich_with_history(items: list[dict], history: dict, market: str, direction: str, today: str) -> None:
    held = _touch_signal_history(history, market, direction, [it["ticker"] for it in items], today)
    for it in items:
        d = held.get(it["ticker"], 1)
        it["held_days"] = d
        it["is_new"] = d == 1


def build_daily_recommendations(us_stocks: list[dict], kr_stocks: list[dict], top_n: int = 500) -> dict:
    """US/KR 각각 시총 상위 top_n 종목 대상 신호+거래량 급증을 한 번의 일봉 조회로 함께 계산."""
    history = _load_signal_history()
    today = datetime.now().strftime("%Y-%m-%d")

    def _process(stocks: list[dict], is_kr: bool, market: str):
        if is_kr:
            stocks = [s for s in stocks if not _is_kr_etf(s)]
        else:
            # 워런트·우선주·채권은 모회사 시총을 달고 와 상위 500을 차지함(GOOGM·METAM·TBB 등)
            stocks = [s for s in stocks if not s.get("non_common")]
        pool =sorted(stocks, key=lambda s: s.get("market_cap") or 0, reverse=True)[:top_n]
        metrics = compute_daily_metrics(pool, is_kr)
        buy  = sorted((s for s in metrics if s["score"] and s["score"] > 0),
                      key=lambda s: (-s["score"], -(s.get("market_cap") or 0)))
        sell = sorted((s for s in metrics if s["score"] and s["score"] < 0),
                      key=lambda s: (s["score"], -(s.get("market_cap") or 0)))
        _enrich_with_history(buy,  history, market, "buy",  today)
        _enrich_with_history(sell, history, market, "sell", today)
        surges = sorted(
            (s for s in metrics if s["volume_ratio"] and s["volume_ratio"] >= _VOLUME_SURGE_RATIO),
            key=lambda s: -s["volume_ratio"],
        )[:15]
        bullish_pat = sorted((s for s in metrics if s["pattern_dir"] > 0),
                              key=lambda s: -(s.get("market_cap") or 0))[:15]
        bearish_pat = sorted((s for s in metrics if s["pattern_dir"] < 0),
                              key=lambda s: -(s.get("market_cap") or 0))[:15]
        bullish_div = sorted((s for s in metrics if s.get("rsi_div", 0) > 0),
                              key=lambda s: -(s.get("market_cap") or 0))[:15]
        bearish_div = sorted((s for s in metrics if s.get("rsi_div", 0) < 0),
                              key=lambda s: -(s.get("market_cap") or 0))[:15]
        return (
            {"buy": buy, "sell": sell},
            surges,
            {"bullish": bullish_pat, "bearish": bearish_pat},
            {"bullish": bullish_div, "bearish": bearish_div},
            pool,
        )

    us_sig, us_surges, us_patterns, us_rsidiv, _us_pool = _process(us_stocks, False, "us")
    kr_sig, kr_surges, kr_patterns, kr_rsidiv, kr_pool  = _process(kr_stocks, True, "kr")

    kr_investor_leaders = get_kr_investor_leaders(kr_pool)

    _save_signal_history(history)

    return {
        "us": us_sig,
        "kr": kr_sig,
        "volume_surges":  {"us": us_surges,   "kr": kr_surges},
        "candle_patterns": {"us": us_patterns, "kr": kr_patterns},
        "rsi_divergences": {"us": us_rsidiv,  "kr": kr_rsidiv},
        "kr_investor_leaders": kr_investor_leaders,
        "generated_at": int(time.time()),
    }


# ── 52주 신고가/신저가 근접 종목 ────────────────────────────────────────────────
# 이미 캐시된 price/week52_high/week52_low만 사용 — 네트워크 요청 없이 즉시 계산 가능

_ABNORMAL_NAME_RE = re.compile(r"\b(Warrants?|Rights?|Preferred)\b", re.I)


def _is_abnormal_listing(stock: dict) -> bool:
    """SPAC 워런트/우선주/예탁증권 등 — market_cap이 없거나 52W 데이터가 부실해 pos% 계산이 깨지는 경우가 많음."""
    if not stock.get("market_cap"):
        return True
    return bool(_ABNORMAL_NAME_RE.search(stock.get("name") or ""))


def _is_kr_etf(stock: dict) -> bool:
    """KR ETF/ETN 판별. Naver 업종 분류상 ETF·ETN은 전부 sector='기타'로 들어옴
    (개별 종목은 '기타'로 분류되는 경우가 없음 — 실데이터로 확인됨)."""
    return stock.get("sector") == "기타"


def _calc_52w_pos(stock: dict) -> float | None:
    price, hi, lo = stock.get("price"), stock.get("week52_high"), stock.get("week52_low")
    if not price or not hi or not lo or hi <= lo:
        return None
    pos = (price - lo) / (hi - lo) * 100
    if pos < 0 or pos > 100:  # 데이터 이상치(가격이 기록된 52주 범위를 벗어남) 방어
        return None
    return pos


def get_52w_movers(stocks: list[dict], near_pct: float = 10, limit: int = 15, is_kr: bool = False) -> dict:
    """52주 범위 상단/하단 near_pct% 이내 종목을 근접도순으로 반환."""
    near_high, near_low = [], []
    for s in stocks:
        if _is_abnormal_listing(s):
            continue
        if is_kr and _is_kr_etf(s):
            continue
        pos = _calc_52w_pos(s)
        if pos is None:
            continue
        if pos >= 100 - near_pct:
            near_high.append((pos, s))
        elif pos <= near_pct:
            near_low.append((pos, s))
    near_high.sort(key=lambda x: -x[0])
    near_low.sort(key=lambda x: x[0])

    def _fmt(pos: float, s: dict) -> dict:
        return {
            "ticker":     s["ticker"],
            "name":       s.get("name_ko") or s.get("name") or s["ticker"],
            "sector":     s.get("sector"),
            "price":      s.get("price"),
            "change_pct": s.get("change_pct"),
            "market_cap": s.get("market_cap") or 0,
            "pos":        round(pos, 1),
        }

    return {
        "near_high": [_fmt(p, s) for p, s in near_high[:limit]],
        "near_low":  [_fmt(p, s) for p, s in near_low[:limit]],
    }


# ── 실적 발표 임박 + 매수/매도 신호 결합 (US 전용, Nasdaq 어닝스 캘린더 소스) ──────

def get_earnings_signal_combo(earnings_items: list[dict], us_signals: dict, limit: int = 20) -> list[dict]:
    """이번 주·다음 주 실적 발표 예정 종목 중 오늘의 매수/매도 신호가 있는 것만 결합.
    날짜가 가까운 순 → 같은 날짜면 신호 강도(|score|) 큰 순으로 정렬."""
    sig_map: dict[str, dict] = {}
    for s in (us_signals or {}).get("buy", []):
        sig_map[s["ticker"]] = {**s, "direction": "buy"}
    for s in (us_signals or {}).get("sell", []):
        sig_map[s["ticker"]] = {**s, "direction": "sell"}

    combo = []
    for item in earnings_items:
        sig = sig_map.get(item.get("symbol"))
        if not sig:
            continue
        combo.append({
            "ticker":     item["symbol"],
            "name":       sig.get("name") or item.get("name") or item["symbol"],
            "date":       item["date"],
            "time":       item.get("time", "—"),
            "sector":     sig.get("sector"),
            "price":      sig.get("price"),
            "change_pct": sig.get("change_pct"),
            "score":      sig["score"],
            "term":       sig["term"],
            "direction":  sig["direction"],
        })
    combo.sort(key=lambda x: (x["date"], -abs(x["score"])))
    return combo[:limit]


# ── 종목 종합 진단 (온디맨드 단일 종목) ─────────────────────────────────────────
_ANALYSIS_PE_OUTLIER_MAX = 200  # 업종평균 계산 시 이 이상 PE는 적자/이상치로 보고 제외


def _sector_avg_pe(ticker: str, sector: str | None, market_stocks: list[dict], min_sample: int = 3) -> float | None:
    """같은 업종 종목들의 단순 평균 PE (자기 자신 제외). 표본 부족하면 None."""
    if not sector:
        return None
    pes = [
        s["pe"] for s in market_stocks
        if s.get("sector") == sector and s.get("ticker") != ticker
        and s.get("pe") and 0 < s["pe"] < _ANALYSIS_PE_OUTLIER_MAX
    ]
    if len(pes) < min_sample:
        return None
    return round(sum(pes) / len(pes), 1)


def _detect_ma_cross(closes: list[float], lookback: int = 10) -> dict:
    """MA50/MA200 골든크로스·데드크로스 감지.
    최근 lookback거래일 내 교차 이벤트가 있으면 우선 반환, 없으면 현재 정배열/역배열 상태만 반환."""
    ma50  = _sig_sma(closes, 50)
    ma200 = _sig_sma(closes, 200)
    n = len(closes)
    if n < 200 or ma200[-1] is None:
        return {"event": None, "state": None, "days_ago": None}

    for i in range(max(1, n - lookback), n):
        if None in (ma50[i - 1], ma200[i - 1], ma50[i], ma200[i]):
            continue
        if ma50[i - 1] <= ma200[i - 1] and ma50[i] > ma200[i]:
            return {"event": "golden", "state": "golden", "days_ago": n - 1 - i}
        if ma50[i - 1] >= ma200[i - 1] and ma50[i] < ma200[i]:
            return {"event": "dead", "state": "dead", "days_ago": n - 1 - i}

    if ma50[-1] > ma200[-1]:
        state = "golden"
    elif ma50[-1] < ma200[-1]:
        state = "dead"
    else:
        state = None
    return {"event": None, "state": state, "days_ago": None}


# ── 수박지표 (오리지널) — 키움 HTS 강의 커스텀 지표, US 전용 참고 항목 ─────────
# scripts/backtest_watermelon_stairs.py로 US 671종목/KR 2,509종목(코스피+코스닥) 백테스트한 결과
# US만 약한 매수 우위(20일 기준 61.2%), KR은 랜덤 수준(49.5%)이라 US 전용으로만 사용.
# EMA448 계산 필요 -> 최소 460거래일 이상 데이터 필요(build_stock_analysis에서 2년치 조회)
def _watermelon_original_shell(ohlcv: list[dict]) -> list:
    """수박지표(오리지널)의 '껍질'(x·y 중 작은 값) 시계열. 키움 커스텀 수식을 그대로 번역."""
    closes  = [d["close"] for d in ohlcv]
    highs   = [d["high"]  for d in ohlcv]
    typical = [(d["close"] + d["high"] + d["low"]) / 3 for d in ohlcv]
    n = len(ohlcv)

    ema112, ema224, ema448 = _sig_ema(closes, 112), _sig_ema(closes, 224), _sig_ema(closes, 448)
    ema26 = _sig_ema(closes, 26)
    std26: list = [None] * n
    for i in range(25, n):
        if ema26[i] is None:
            continue
        sl = typical[i - 25:i + 1]
        mean = sum(sl) / 26
        std26[i] = (sum((x - mean) ** 2 for x in sl) / 26) ** 0.5

    raw = [ema26[i] + 2.5 * std26[i] if ema26[i] is not None and std26[i] is not None else None
           for i in range(n)]
    a2 = [raw[i - 25] if i >= 25 else None for i in range(n)]
    subak = [v / 7.5 if v is not None else None for v in a2]

    size1, size2 = 7.5, 4.5
    shell: list = [None] * n
    for i in range(n):
        if subak[i] is None or ema112[i] is None or ema224[i] is None or ema448[i] is None:
            continue
        x1 = 0.0 if ema224[i] > ema448[i] else subak[i]
        x  = x1 if ema112[i] > ema224[i] else subak[i]

        b1, b2 = highs[i] / size1, highs[i] / size2
        y1 = b2 if subak[i] < b1 else b1
        y2 = 0.0 if ema224[i] > ema448[i] else y1
        y  = y2 if ema112[i] > ema224[i] else y1

        shell[i] = x if x < y else y
    return shell


def watermelon_signal(ohlcv: list[dict], lookback: int = 10) -> dict:
    """수박지표 껍질이 0에서 양수로 전환된 최근 이벤트 감지(lookback거래일 이내)."""
    shell = _watermelon_original_shell(ohlcv)
    n = len(shell)
    for i in range(max(1, n - lookback), n):
        if shell[i - 1] is None or shell[i] is None:
            continue
        if shell[i - 1] <= 0 and shell[i] > 0:
            return {"event": True, "days_ago": n - 1 - i}
    return {"event": False, "days_ago": None}


def build_stock_analysis(ticker: str, stock: dict, market_stocks: list[dict],
                          is_kr: bool, earnings_items: list[dict] | None = None) -> dict:
    """종목 하나를 여러 데이터 축(기술적 신호·밸류에이션·52주 위치·거래량·수급/뉴스감성)으로
    진단 — 기존 신호·수급·뉴스 함수를 조합만 할 뿐 새 데이터 수집은 하지 않음.
    항목별 판정 근거를 투명하게 제공하고, 자동으로 단일 매수/매도 결론을 내지 않는다."""
    items: list[dict] = []  # 방향성 있는 항목 (요약 카운트에 포함)
    info:  list[dict] = []  # 참고 정보 (방향성 없음, 요약 제외)

    # 2년치 조회 -- 수박지표(EMA448) 계산에 최소 460거래일 필요, 골든/데드크로스(MA200) 여유도 개선
    ohlcv = fetch_ohlcv(ticker, period="2y", interval="1d")

    # 1) 기술적 신호
    if len(ohlcv) >= 60:
        score = compute_today_signal(ohlcv, is_kr)
        if score >= 2:
            verdict, detail = "buy", f"기술적 신호 점수 {score:+d} (매수 신호)"
        elif score <= -2:
            verdict, detail = "sell", f"기술적 신호 점수 {score:+d} (매도 신호)"
        else:
            verdict, detail = "neutral", "뚜렷한 기술적 신호 없음"
    else:
        verdict, detail = "unknown", "가격 이력 부족(60거래일 미만)"
    items.append({"key": "technical", "label": "기술적 신호", "verdict": verdict, "detail": detail})

    # 2) 밸류에이션 (PE vs 업종평균)
    pe = stock.get("pe")
    sector = stock.get("sector")
    avg_pe = _sector_avg_pe(ticker, sector, market_stocks)
    if pe and pe > 0 and avg_pe:
        ratio = pe / avg_pe
        if ratio <= 0.85:
            verdict, detail = "buy", f"PE {pe:.1f} vs 업종평균 {avg_pe:.1f} — 저평가"
        elif ratio >= 1.15:
            verdict, detail = "sell", f"PE {pe:.1f} vs 업종평균 {avg_pe:.1f} — 고평가"
        else:
            verdict, detail = "neutral", f"PE {pe:.1f} vs 업종평균 {avg_pe:.1f} — 평균 수준"
    else:
        verdict, detail = "unknown", "PE 또는 업종평균 데이터 부족"
    items.append({"key": "valuation", "label": "밸류에이션", "verdict": verdict, "detail": detail})

    # 3) 52주 위치
    pos = _calc_52w_pos(stock)
    if pos is not None:
        if pos >= 90:
            verdict, detail = "buy", f"52주 범위 상위 {pos:.0f}% — 신고가 근접"
        elif pos <= 10:
            verdict, detail = "sell", f"52주 범위 하위 {pos:.0f}% — 신저가 근접"
        else:
            verdict, detail = "neutral", f"52주 범위 중간권 ({pos:.0f}%)"
    else:
        verdict, detail = "unknown", "52주 고저 데이터 부족"
    items.append({"key": "position_52w", "label": "52주 위치", "verdict": verdict, "detail": detail})

    # 4) 거래량 (급증 여부 + 등락 방향 결합)
    vol_ratio  = _calc_volume_ratio(ohlcv) if ohlcv else None
    change_pct = stock.get("change_pct") or 0
    if vol_ratio and vol_ratio >= 2.0:
        if change_pct > 0:
            verdict, detail = "buy", f"거래량 평균 대비 {vol_ratio:.1f}배 급증 + 상승"
        elif change_pct < 0:
            verdict, detail = "sell", f"거래량 평균 대비 {vol_ratio:.1f}배 급증 + 하락"
        else:
            verdict, detail = "neutral", f"거래량 평균 대비 {vol_ratio:.1f}배 급증"
    else:
        verdict, detail = "neutral", "거래량 평범"
    items.append({"key": "volume", "label": "거래량", "verdict": verdict, "detail": detail})

    # 5) 캔들 패턴
    pattern = _candle_pattern_today(ohlcv) if ohlcv else None
    if pattern:
        pat_name, pat_dir = pattern
        if pat_dir > 0:
            verdict, detail = "buy", f"오늘 봉: {pat_name} (상승형 패턴)"
        else:
            verdict, detail = "sell", f"오늘 봉: {pat_name} (하락형 패턴)"
    else:
        verdict, detail = "neutral", "특이 캔들 패턴 없음"
    items.append({"key": "candle_pattern", "label": "캔들 패턴", "verdict": verdict, "detail": detail})

    # 6) 골든크로스/데드크로스 (MA50 vs MA200) — 기술적 신호 점수와 일부 정보 겹칠 수 있음
    closes = [d["close"] for d in ohlcv]
    cross  = _detect_ma_cross(closes)
    if cross["event"] == "golden":
        when = "오늘" if cross["days_ago"] == 0 else f"{cross['days_ago']}거래일 전"
        verdict, detail = "buy", f"{when} 골든크로스 발생 (MA50이 MA200 상향 돌파)"
    elif cross["event"] == "dead":
        when = "오늘" if cross["days_ago"] == 0 else f"{cross['days_ago']}거래일 전"
        verdict, detail = "sell", f"{when} 데드크로스 발생 (MA50이 MA200 하향 돌파)"
    elif cross["state"] == "golden":
        verdict, detail = "neutral", "정배열 유지 중 (MA50 > MA200, 최근 교차 없음)"
    elif cross["state"] == "dead":
        verdict, detail = "neutral", "역배열 유지 중 (MA50 < MA200, 최근 교차 없음)"
    else:
        verdict, detail = "unknown", "데이터 부족(200거래일 미만)"
    items.append({"key": "ma_cross", "label": "골든/데드크로스", "verdict": verdict, "detail": detail})

    # 7) KR: 외국인·기관 수급 / US: 뉴스 감성 (한글 VADER 미지원이라 KR은 감성분석 대신 수급 사용)
    if is_kr:
        code = ticker.split(".")[0]
        investor_rows = fetch_kr_investor(code)
        net5 = sum(r["foreign"] + r["institution"] for r in investor_rows) if investor_rows else None
        if net5 is not None:
            if net5 > 0:
                verdict, detail = "buy", f"최근 5일 외국인+기관 순매수 {net5:,}주"
            elif net5 < 0:
                verdict, detail = "sell", f"최근 5일 외국인+기관 순매도 {abs(net5):,}주"
            else:
                verdict, detail = "neutral", "최근 5일 수급 중립"
        else:
            verdict, detail = "unknown", "수급 데이터 조회 실패"
        items.append({"key": "supply_demand", "label": "외국인·기관 수급", "verdict": verdict, "detail": detail})

        news = fetch_kr_stock_news(code, limit=5)
        info.append({
            "key": "news", "label": "최근 뉴스",
            "detail": "감성분석 미지원(한글) — 최근 헤드라인만 제공",
            "items": [{"title": n["title"], "source": n["source"]} for n in news],
        })
    else:
        news = fetch_finnhub_company_news(ticker)[:10]
        pos_n = sum(1 for n in news if n["sentiment"] == "positive")
        neg_n = sum(1 for n in news if n["sentiment"] == "negative")
        if news:
            if pos_n > neg_n:
                verdict, detail = "buy", f"최근 뉴스 {len(news)}건 중 긍정 {pos_n} · 부정 {neg_n}"
            elif neg_n > pos_n:
                verdict, detail = "sell", f"최근 뉴스 {len(news)}건 중 긍정 {pos_n} · 부정 {neg_n}"
            else:
                verdict, detail = "neutral", f"최근 뉴스 {len(news)}건 — 긍정/부정 비슷"
        else:
            verdict, detail = "unknown", "최근 뉴스 없음"
        items.append({"key": "news_sentiment", "label": "뉴스 감성", "verdict": verdict, "detail": detail})

        # 8) 수박지표(오리지널, US 전용) -- 백테스트(20일 기준) 61.2%로 약한 우위, KR은 랜덤 수준이라 제외
        if len(ohlcv) >= 460:
            wm = watermelon_signal(ohlcv)
            if wm["event"]:
                when = "오늘" if wm["days_ago"] == 0 else f"{wm['days_ago']}거래일 전"
                verdict, detail = "buy", f"{when} 매수 신호 발생 (참고용 — 백테스트 20일 적중률 61.2%)"
            else:
                verdict, detail = "neutral", "최근 신호 없음"
        else:
            verdict, detail = "unknown", "데이터 부족(460거래일 미만)"
        items.append({"key": "watermelon", "label": "수박지표(참고)", "verdict": verdict, "detail": detail})

    # 참고 정보: 실적 발표 임박 (방향성 없음, 요약 카운트 제외)
    if earnings_items:
        upcoming = next((e for e in earnings_items if e.get("symbol") == ticker), None)
        if upcoming:
            info.append({"key": "earnings", "label": "실적 발표 임박", "detail": f"{upcoming['date']} 발표 예정"})

    buy_n  = sum(1 for it in items if it["verdict"] == "buy")
    sell_n = sum(1 for it in items if it["verdict"] == "sell")
    neu_n  = sum(1 for it in items if it["verdict"] in ("neutral", "unknown"))

    return {
        "ticker":  ticker,
        "items":   items,
        "info":    info,
        "summary": {"total": len(items), "buy": buy_n, "sell": sell_n, "neutral": neu_n},
    }


# ── 어닝스 캘린더 ──────────────────────────────────────────────────────────────
_NASDAQ_HDR = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json, text/plain, */*",
}

def _parse_usd(s: str) -> float | None:
    try:
        return float(s.replace("$", "").replace(",", ""))
    except Exception:
        return None

def fetch_earnings_calendar(date_str: str) -> list[dict]:
    """Nasdaq 어닝스 캘린더 API — 특정 날짜 실적 발표 목록.
    date_str: 'YYYY-MM-DD'
    """
    url = f"https://api.nasdaq.com/api/calendar/earnings?date={date_str}"
    try:
        r = requests.get(url, headers=_NASDAQ_HDR, timeout=10)
        if r.status_code != 200:
            log.warning(f"earnings calendar {date_str}: HTTP {r.status_code}")
            return []
        rows = r.json().get("data", {}).get("rows") or []
        result = []
        for row in rows:
            sym = (row.get("symbol") or "").strip()
            if not sym:
                continue
            t = (row.get("time") or "").lower()
            time_label = (
                "Before Open" if "before" in t
                else "After Close" if "after" in t
                else "—"
            )
            result.append({
                "symbol":         sym,
                "name":           row.get("name", ""),
                "date":           date_str,
                "time":           time_label,
                "eps_forecast":   row.get("epsForecast") or "—",
                "last_year_eps":  row.get("lastYearEPS") or "—",
                "market_cap":     round(_parse_usd(row.get("marketCap", "")) / 1e9, 3) if _parse_usd(row.get("marketCap", "")) else None,
                "fiscal_quarter": row.get("fiscalQuarterEnding", ""),
                # 11-25: 발표가 끝난 날짜에는 실제 EPS·서프라이즈 %가 온다
                "eps_actual":     row.get("eps") or None,
                "surprise":       _safe(row.get("surprise")) if row.get("surprise") not in (None, "", "N/A") else None,
            })
        result.sort(key=lambda x: x.get("market_cap") or 0, reverse=True)
        log.info(f"earnings {date_str}: {len(result)}개")
        return result
    except Exception as e:
        log.warning(f"fetch_earnings_calendar({date_str}): {e}")
        return []


# ── 수급·공매도·내부자·매크로 (11-25, A4-③④⑤) ────────────────────────────────────
# 미국 종목: Nasdaq 공매도 잔고(2주마다)·기관 보유 요약, FINRA 일별 공매도 거래량(매일 쌓아 20일 평균 대비로),
# Finnhub 내부자 거래(장내 매수 P·매도 S). 매크로: FRED(키 없는 CSV)·한국은행 ECOS(api/ecos.txt). 모두 무료.
ECOS_KEY = _load_api_key("ecos.txt")


def _to_int(v) -> int | None:
    try:
        return int(str(v).replace(",", "").strip())
    except (ValueError, TypeError):
        return None


def fetch_nasdaq_short_interest(ticker: str) -> list[dict]:
    """공매도 잔고 [{date, interest, avg_vol, dtc(숏 커버 일수)}] (최신 먼저, 최대 12회 = 약 6개월)."""
    try:
        d = requests.get(f"https://api.nasdaq.com/api/quote/{ticker.replace('/', '.')}/short-interest",
                         params={"assetClass": "stocks"}, headers={**_NASDAQ_HDR, "Accept": "application/json"}, timeout=12).json()
        rows = ((d.get("data") or {}).get("shortInterestTable") or {}).get("rows") or []
    except Exception as e:
        log.warning(f"Nasdaq 공매도 {ticker}: {e}")
        return []
    out = []
    for x in rows[:12]:
        try:
            m, dd, yy = (int(v) for v in str(x.get("settlementDate")).split("/"))
        except ValueError:
            continue
        out.append({"date": f"{yy:04d}-{m:02d}-{dd:02d}", "interest": _to_int(x.get("interest")),
                    "avg_vol": _to_int(x.get("avgDailyShareVolume")), "dtc": round(float(x.get("daysToCover") or 0), 2)})
    return out


def fetch_nasdaq_institutional(ticker: str) -> dict:
    """기관 보유 요약 {pct, shares_out(백만), increased·decreased·new·soldout: {holders, shares}} (13F, 분기마다·45일 늦음)."""
    try:
        d = (requests.get(f"https://api.nasdaq.com/api/company/{ticker.replace('/', '.')}/institutional-holdings",
                          params={"limit": 1, "type": "TOTAL"}, headers={**_NASDAQ_HDR, "Accept": "application/json"}, timeout=12).json() or {}).get("data") or {}
    except Exception as e:
        log.warning(f"Nasdaq 기관 {ticker}: {e}")
        return {}
    o = d.get("ownershipSummary") or {}
    out = {"pct": _safe(str((o.get("SharesOutstandingPCT") or {}).get("value") or "").rstrip("%")),
           "shares_out": _safe(str((o.get("ShareoutstandingTotal") or {}).get("value") or "").replace(",", ""))}
    for blk, keys in (("activePositions", {"Increased Positions": "increased", "Decreased Positions": "decreased"}),
                      ("newSoldOutPositions", {"New Positions": "new", "Sold Out Positions": "soldout"})):
        for r in ((d.get(blk) or {}).get("rows") or []):
            k = keys.get(r.get("positions"))
            if k:
                out[k] = {"holders": _to_int(r.get("holders")), "shares": _to_int(r.get("shares"))}
    return out if out.get("pct") is not None else {}


def fetch_finnhub_insider(ticker: str, days: int = 180) -> list[dict]:
    """내부자 거래 [{name, date, code, change, price}] (최근 days일, 최신 먼저). code: P 장내 매수·S 장내 매도·A 부여·F 세금 등."""
    if not FINNHUB_KEY:
        return []
    since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
    try:
        r = requests.get("https://finnhub.io/api/v1/stock/insider-transactions",
                         params={"symbol": ticker.replace("/", "."), "from": since, "token": FINNHUB_KEY}, timeout=12).json()
    except Exception as e:
        log.warning(f"Finnhub 내부자 {ticker}: {e}")
        return []
    out = [{"name": x.get("name"), "date": x.get("transactionDate"), "code": x.get("transactionCode"),
            "change": x.get("change"), "price": x.get("transactionPrice")}
           for x in (r.get("data") or []) if not x.get("isDerivative") and (x.get("transactionDate") or "") >= since]
    return sorted(out, key=lambda x: x["date"] or "", reverse=True)


def fetch_finra_short(day: str) -> dict[str, tuple[int, int]]:
    """FINRA 일별 공매도 거래량(통합, CNMS) {티커(BRK/B 표기): (공매도 주수, 전체 주수)} — 미국 동부 18시쯤 올라옴. 없으면 {}."""
    try:
        r = requests.get(f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{day.replace('-', '')}.txt", timeout=20)
        if r.status_code != 200:
            return {}
    except Exception as e:
        log.warning(f"FINRA {day}: {e}")
        return {}
    out = {}
    for line in r.text.splitlines()[1:]:
        f = line.split("|")
        if len(f) >= 5:
            try:
                out[_norm_us_ticker(f[1])] = (int(float(f[2])), int(float(f[4])))
            except ValueError:
                continue
    return out


# (FRED id, 이름, 단위, 주기, 쉬운 설명, 위험 방향 up=높을수록 위험·down=낮을수록 위험·'')
MACRO_FRED = [
    ("DGS10", "미국 10년물 금리", "%", "d", "장기 금리. 오르면 성장주·부동산에 부담, 대출 이자 상승", "up"),
    ("DGS2", "미국 2년물 금리", "%", "d", "연준 금리 기대를 가장 빨리 반영", ""),
    ("T10Y2Y", "장단기 금리차 (10년−2년)", "%p", "d", "0 아래(역전)면 과거 경기 침체 전 신호로 자주 나타남", "down"),
    ("DFF", "미국 기준금리(실효 연방기금)", "%", "d", "연준 정책 금리", ""),
    ("VIXCLS", "VIX 변동성 지수", "", "d", "공포 지수. 20 위면 불안, 30 위면 공포", "up"),
    ("BAMLH0A0HYM2", "하이일드 스프레드", "%p", "d", "위험 회사채 추가 금리. 벌어지면 신용 위험·경기 걱정", "up"),
    ("DTWEXBGS", "달러 지수(무역가중)", "", "d", "달러 강세는 신흥국·원자재·수출 기업 이익에 부담", "up"),
    ("DCOILWTICO", "WTI 유가", "$", "d", "유가 급등은 물가·비용 부담", ""),
    ("CPIAUCSL", "미국 소비자물가(전년비)", "%", "m", "물가 상승률. 높으면 금리 인하 어려움", "up"),
    ("UNRATE", "미국 실업률", "%", "m", "빠르게 오르면 경기 둔화 신호", "up"),
]
# (ECOS 통계표, 항목, 주기, 이름, 단위, 설명)
MACRO_ECOS = [
    ("722Y001", "0101000", "D", "한국 기준금리", "%", "한국은행 정책 금리"),
    ("817Y002", "010200000", "D", "국고채 3년", "%", "한국 시장 금리 기준"),
    ("731Y001", "0000001", "D", "원/달러 환율", "원", "오르면(원화 약세) 외국인 매도 압력·수입 물가 상승"),
]


def fetch_fred(series: str) -> list[tuple[str, float]]:
    """FRED 시계열 [(날짜, 값)] 최근 약 3년 (키 없는 CSV)."""
    try:
        t = requests.get(f"https://fred.stlouisfed.org/graph/fredgraph.csv", params={"id": series,
                         "cosd": (datetime.now() - timedelta(days=3 * 366)).strftime("%Y-%m-%d")},
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=20).text
    except Exception as e:
        log.warning(f"FRED {series}: {e}")
        return []
    out = []
    for line in t.strip().splitlines()[1:]:
        d, _, v = line.partition(",")
        try:
            out.append((d, float(v)))
        except ValueError:
            continue
    return out


def fetch_ecos(code: str, item: str, cycle: str = "D", days: int = 800) -> list[tuple[str, float]]:
    """한국은행 ECOS 시계열 [(YYYY-MM-DD, 값)]."""
    if not ECOS_KEY:
        return []
    end = datetime.now()
    st = (end - timedelta(days=days)).strftime("%Y%m%d")
    try:
        j = requests.get(f"https://ecos.bok.or.kr/api/StatisticSearch/{ECOS_KEY}/json/kr/1/1000/{code}/{cycle}/{st}/{end.strftime('%Y%m%d')}/{item}",
                         timeout=20).json()
    except Exception as e:
        log.warning(f"ECOS {code}: {e}")
        return []
    out = []
    for r in ((j.get("StatisticSearch") or {}).get("row") or []):
        t = str(r.get("TIME") or "")
        try:
            out.append((f"{t[:4]}-{t[4:6]}-{t[6:8]}" if len(t) == 8 else t, float(r.get("DATA_VALUE"))))
        except (ValueError, TypeError):
            continue
    return out


# ── 국내 공시·잠정실적 (DART, 11-25) ─────────────────────────────────────────
# 금융감독원 DART Open API(무료 키 api/dart.txt, 하루 2만 건). 공시 목록(거래소공시 I·주요사항보고 B)을 투자 판단용으로 분류하고,
# 영업(잠정)실적 공시 본문에서 매출·영업이익·순이익(당기·전기·전년 같은 기간·증감률)을 뽑는다. 정기보고서 주요 계정으로 분기 실적.
DART_KEY = _load_api_key("dart.txt")
DART_CORP_FILE = os.path.join(os.path.dirname(__file__), "data", "dart_corp_codes.json")
# 공시 제목 → (종류, 성향). 성향은 일반적 경향일 뿐 — 실제 반응은 events 기록으로 검증(결정 문서 참고). 위에서부터 먼저 맞는 것.
_DART_RULES = [
    ("prelim", "earn", r"영업\(잠정\)실적|잠정\)실적|매출액또는손익구조"),
    ("buyback", "pos", r"자기주식취득결정|자기주식취득신탁계약체결결정|주식소각결정|자기주식소각"),
    ("bonus", "pos", r"무상증자결정"),
    ("contract", "pos", r"단일판매ㆍ공급계약체결|단일판매·공급계약체결|공급계약체결"),
    ("dividend", "pos", r"현금ㆍ현물배당결정|현금·현물배당결정|분기배당|중간배당"),
    ("rights", "neg", r"유상증자결정"),
    ("cb", "neg", r"전환사채권발행결정|신주인수권부사채권발행결정|교환사채권발행결정"),
    ("reduction", "neg", r"감자결정"),
    # 11-25 점검: 소유주식 변동 신고(정기적 지분 변동)·기술적 거래정지(병합·분할, 중요 공시 시 잠깐)는 중립
    ("owner_report", "neu", r"최대주주등소유주식변동신고서|주식등의대량보유상황"),
    ("halt_tech", "neu", r"매매거래정지\(주식의병합|매매거래정지및정지해제\(중요내용공시\)|매매거래정지해제"),
    ("owner", "neg", r"최대주주변경"),
    ("legal", "neg", r"소송등의제기|횡령|배임|불성실공시|관리종목|상장폐지|매매거래정지|거래정지|영업정지|회생절차|부도"),
    ("treasury_sale", "neg", r"자기주식처분결정"),
    ("ma", "neu", r"합병결정|분할결정|분할합병결정|영업양수|영업양도|타법인주식및출자증권취득결정|타법인주식및출자증권처분결정"),
    ("ir", "neu", r"기업설명회"),
]


def dart_classify(report_nm: str) -> tuple[str | None, str | None]:
    t = re.sub(r"\s+", "", report_nm or "")
    for kind, tone, rx in _DART_RULES:
        if re.search(rx, t):
            return kind, tone
    return None, None


def load_dart_corp_map(force: bool = False) -> dict[str, str]:
    """{6자리 종목코드: DART 회사코드} — corpCode.xml(전체 회사, zip)을 받아 상장사만. data/dart_corp_codes.json에 7일 보관."""
    import io
    import zipfile
    try:
        if not force and os.path.exists(DART_CORP_FILE) and time.time() - os.path.getmtime(DART_CORP_FILE) < 7 * 86400:
            with open(DART_CORP_FILE, encoding="utf-8") as f:
                return json.load(f)
    except (OSError, ValueError):
        pass
    if not DART_KEY:
        return {}
    try:
        r = requests.get("https://opendart.fss.or.kr/api/corpCode.xml", params={"crtfc_key": DART_KEY}, timeout=60)
        z = zipfile.ZipFile(io.BytesIO(r.content))
        x = z.read(z.namelist()[0]).decode("utf-8")
    except Exception as e:
        log.warning(f"DART 회사코드 받기 실패: {re.sub(r'crtfc_key=[^&\s)]+', 'crtfc_key=***', str(e))}")
        try:
            if os.path.exists(DART_CORP_FILE):
                with open(DART_CORP_FILE, encoding="utf-8") as f:
                    return json.load(f)
        except (OSError, ValueError):
            pass
        return {}
    m = {}
    for blk in re.findall(r"<list>(.*?)</list>", x, re.S):
        sc = re.search(r"<stock_code>\s*([0-9A-Z]{6})\s*</stock_code>", blk)
        cc = re.search(r"<corp_code>(\d{8})</corp_code>", blk)
        if sc and cc:
            m[sc.group(1)] = cc.group(1)
    if len(m) > 1000:
        with open(DART_CORP_FILE, "w", encoding="utf-8") as f:
            json.dump(m, f)
    return m


def fetch_dart_list(bgn: str, end: str, ptype: str = "", corp_code: str = "", max_pages: int = 10) -> list[dict]:
    """DART 공시 목록 [{rcept_no, corp, code, cls, title, day, filer}] — ptype: I(거래소공시)·B(주요사항보고) 등(빈 값이면 전체). bgn·end YYYYMMDD."""
    if not DART_KEY:
        return []
    out = []
    for page in range(1, max_pages + 1):
        params = {"crtfc_key": DART_KEY, "bgn_de": bgn, "end_de": end, "page_no": page, "page_count": 100}
        if ptype:
            params["pblntf_ty"] = ptype
        if corp_code:
            params["corp_code"] = corp_code
        try:
            j = requests.get("https://opendart.fss.or.kr/api/list.json", params=params, timeout=20).json()
        except Exception as e:
            log.warning(f"DART 목록 실패 ({ptype} {page}): {re.sub(r'crtfc_key=[^&\s)]+', 'crtfc_key=***', str(e))}")
            break
        if j.get("status") not in ("000",):
            if j.get("status") != "013":   # 013 = 조회 결과 없음
                log.warning(f"DART 목록 {ptype}: {j.get('status')} {j.get('message')}")
            break
        for x in j.get("list") or []:
            out.append({"rcept_no": x.get("rcept_no"), "corp": x.get("corp_name"), "code": (x.get("stock_code") or "").strip(),
                        "cls": x.get("corp_cls"), "title": re.sub(r"\s+", " ", x.get("report_nm") or "").strip(),
                        "day": f"{x['rcept_dt'][:4]}-{x['rcept_dt'][4:6]}-{x['rcept_dt'][6:8]}" if x.get("rcept_dt") else "",
                        "filer": x.get("flr_nm")})
        if page >= int(j.get("total_page") or 1):
            break
        time.sleep(0.2)
    return out


def _dart_num(v: str) -> float | None:
    v = (v or "").replace(",", "").replace(" ", "").strip()
    if v in ("", "-", "N/A"):
        return None
    neg = v.startswith("(") and v.endswith(")") or v.startswith("△") or v.startswith("-")
    v = v.strip("()△-")
    try:
        x = float(v)
    except ValueError:
        return None
    return -x if neg else x


def parse_dart_prelim(rcept_no: str) -> dict:
    """영업(잠정)실적 공시 본문 → {unit, period, sales·op·pretax·net: {cur, prev, qoq, yoy_base, yoy}, consolidated}.
    표: 항목 | 당해실적 | 당기 | 전기 | 전기대비% | 흑자적자 | 전년동기 | 전년동기대비% | 흑자적자. 금액은 원 단위로 바꿔 돌려준다. 실패 시 {}."""
    import io
    import zipfile
    if not DART_KEY:
        return {}
    try:
        r = requests.get("https://opendart.fss.or.kr/api/document.xml", params={"crtfc_key": DART_KEY, "rcept_no": rcept_no}, timeout=30)
        z = zipfile.ZipFile(io.BytesIO(r.content))
        x = z.read(z.namelist()[0]).decode("utf-8", "ignore")
    except Exception as e:
        log.warning(f"DART 문서 {rcept_no} 실패: {e}")
        return {}
    cells = [html.unescape(re.sub(r"<[^>]+>", " ", c)).strip()
             for c in re.findall(r"<(?:TD|TE|TU|TH)[^>]*>(.*?)</(?:TD|TE|TU|TH)>", x, re.S | re.I)]
    cells = [re.sub(r"\s+", " ", c) for c in cells]
    flat = " ".join(cells)
    um = re.search(r"단위\s*[:：]\s*(백만원|억원|천원|원)", flat)
    mult = {"백만원": 1e6, "억원": 1e8, "천원": 1e3, "원": 1}.get(um.group(1) if um else "백만원", 1e6)
    pm = re.search(r"\((\d{4})\s*\.\s*(\d{1,2})\s*(?:Q|분기|월)?\)", flat) or re.search(r"(\d{4})\s*년\s*(\d)\s*분기", flat)
    out = {"unit": um.group(1) if um else "", "period": f"{pm.group(1)}.{pm.group(2)}" if pm else "",
           "consolidated": "연결" in flat[:3000]}
    names = {"sales": r"^매출액$|^영업수익$|^매출$", "op": r"^영업이익", "pretax": r"^법인세비용차감전", "net": r"^당기순이익|^지배기업"}
    for key, rx in names.items():
        for i, c in enumerate(cells):
            if re.search(rx, c.replace(" ", "")) and i + 1 < len(cells) and "당해" in cells[i + 1]:
                v = cells[i + 2:i + 9]
                if len(v) < 6:
                    break
                cur, prev, qoq, yb, yoy = _dart_num(v[0]), _dart_num(v[1]), _dart_num(v[2]), _dart_num(v[4]), _dart_num(v[5])
                if cur is None:   # 월간 수주 보고 등 금액 칸이 비어 있는 공시(11-25 HD한국조선해양)
                    break
                out[key] = {"cur": cur * mult if cur is not None else None, "prev": prev * mult if prev is not None else None,
                            "qoq": qoq, "yoy_base": yb * mult if yb is not None else None, "yoy": yoy,
                            "turn": (v[3] or v[6] or "").strip() or None}
                break
    return out if any(k in out for k in names) else {}


def dart_quarter_of(day: str) -> str:
    """공시 날짜 → 실적 분기(직전 분기) 'YYYY Qn' — 잠정실적 기간 표시가 본문에 없을 때."""
    try:
        y, m = int(day[:4]), int(day[5:7])
    except (ValueError, TypeError):
        return ""
    q = (m - 1) // 3
    return f"{y - 1} Q4" if q == 0 else f"{y} Q{q}"


def fetch_dart_quarterly(corp_code: str, years: int = 2) -> list[dict]:
    """정기보고서 주요 계정(연결 우선) → 분기별 [{period 'YYYY Qn', sales, op, net}] (오래된 것 먼저).
    1Q·반기·3Q·사업보고서는 누계라 차이로 분기 값을 만든다."""
    if not DART_KEY:
        return []
    codes = [("11013", 1), ("11012", 2), ("11014", 3), ("11011", 4)]
    cum = {}
    y0 = datetime.now().year
    for y in range(y0 - years, y0 + 1):
        for rc, q in codes:
            try:
                j = requests.get("https://opendart.fss.or.kr/api/fnlttSinglAcnt.json",
                                 params={"crtfc_key": DART_KEY, "corp_code": corp_code, "bsns_year": y, "reprt_code": rc}, timeout=15).json()
            except Exception:
                continue
            if j.get("status") != "000":
                continue
            rows = j.get("list") or []
            fs = "CFS" if any(r.get("fs_div") == "CFS" for r in rows) else "OFS"
            v = {}
            for r in rows:
                if r.get("fs_div") != fs:
                    continue
                nm = r.get("account_nm", "").replace(" ", "")
                amt = _dart_num(r.get("thstrm_amount") or "")   # 1Q·반기·3Q는 그 분기 3개월, 사업보고서는 1년
                k = "sales" if nm in ("매출액", "수익(매출액)", "영업수익") else "op" if nm == "영업이익" else "net" if nm in ("당기순이익", "당기순이익(손실)") else None
                if k and amt is not None and k not in v:
                    v[k] = amt
            if v:
                cum[(y, q)] = v
            time.sleep(0.15)
    out = []
    for (y, q), v in sorted(cum.items()):
        # 반기·3Q 보고서의 thstrm_amount는 그 분기 3개월 값, 사업보고서는 1년 값 → 4Q = 1년 − (1Q+2Q+3Q)
        if q == 4:
            prev = [cum.get((y, k)) for k in (1, 2, 3)]
            if all(prev):
                v = {k: v[k] - sum(p.get(k, 0) for p in prev) for k in v if all(k in p for p in prev)}
            else:
                continue
        out.append({"period": f"{y} Q{q}", **v})
    return out


# ── 미국 종목 실적 (11-25) — 다음 발표일·EPS 예상·과거 서프라이즈 ─────────────────────────
def fetch_finnhub_earnings_hist(symbol: str, years: int = 3) -> list[dict]:
    """Finnhub 실적 캘린더(종목) — 과거·다음 발표 [{date, hour(bmo·amc·''), quarter, year, eps_est, eps_act, rev_est, rev_act}]."""
    if not FINNHUB_KEY:
        return []
    today = datetime.now().date()
    try:
        r = requests.get("https://finnhub.io/api/v1/calendar/earnings",
                         params={"symbol": symbol.replace("/", "."), "from": (today - timedelta(days=365 * years)).isoformat(),
                                 "to": (today + timedelta(days=150)).isoformat(), "token": FINNHUB_KEY}, timeout=15)
        r.raise_for_status()
        rows = r.json().get("earningsCalendar") or []
    except Exception as e:
        log.warning(f"Finnhub 실적 캘린더 {symbol}: {e}")
        return []
    out = [{"date": x.get("date"), "hour": x.get("hour") or "", "quarter": x.get("quarter"), "year": x.get("year"),
            "eps_est": x.get("epsEstimate"), "eps_act": x.get("epsActual"),
            "rev_est": x.get("revenueEstimate"), "rev_act": x.get("revenueActual")} for x in rows if x.get("date")]
    return sorted({x["date"]: x for x in out}.values(), key=lambda x: x["date"])


def fetch_nasdaq_eps(ticker: str) -> dict:
    """Nasdaq — {quarterly·yearly: [{period, mean, high, low, n, up, down}], surprise: [{date, period, eps, est, pct}]}."""
    hdr = {**_NASDAQ_HDR, "Accept": "application/json"}
    sym = ticker.replace("/", ".")
    out = {"quarterly": [], "yearly": [], "surprise": []}
    try:
        d = (requests.get(f"https://api.nasdaq.com/api/analyst/{sym}/earnings-forecast", headers=hdr, timeout=12).json() or {}).get("data") or {}
        for k, key in (("quarterly", "quarterlyForecast"), ("yearly", "yearlyForecast")):
            for x in ((d.get(key) or {}).get("rows") or [])[:2]:
                out[k].append({"period": x.get("fiscalEnd"), "mean": x.get("consensusEPSForecast"), "high": x.get("highEPSForecast"),
                               "low": x.get("lowEPSForecast"), "n": x.get("noOfEstimates"), "up": x.get("up"), "down": x.get("down")})
        d = (requests.get(f"https://api.nasdaq.com/api/company/{sym}/earnings-surprise", headers=hdr, timeout=12).json() or {}).get("data") or {}
        for x in ((d.get("earningsSurpriseTable") or {}).get("rows") or []):
            try:
                m, dd, yy = (int(v) for v in str(x.get("dateReported")).split("/"))
                out["surprise"].append({"date": f"{yy:04d}-{m:02d}-{dd:02d}", "period": x.get("fiscalQtrEnd"), "eps": x.get("eps"),
                                        "est": _safe(x.get("consensusForecast")), "pct": _safe(x.get("percentageSurprise"))})
            except (ValueError, TypeError):
                continue
    except Exception as e:
        log.warning(f"Nasdaq EPS {ticker}: {e}")
    return out


# ── 경제 지표 캘린더 ──────────────────────────────────────────────────────────
# 2026~2027년 주요 미국 경제 지표 발표 일정. 2026은 BLS/Fed 공식 일정, 2027은
# FOMC만 연준 공표일이고 나머지는 2026 패턴 +52주 근사(위젯이 "다가오는 일정 안내"
# 용도라 월 단위 정확도면 충분). 목록이 소진되기 전 fetch_economic_calendar()가 경고 로그.
_ECO_EVENTS: list[tuple] = [
    # (날짜, 이벤트명, 중요도, 카테고리)
    # ── FOMC 금리 결정 ──────────────────────────────────────────────────
    ("2026-01-29", "FOMC Rate Decision",          "high",   "Fed Policy"),
    ("2026-03-18", "FOMC Rate Decision",          "high",   "Fed Policy"),
    ("2026-05-06", "FOMC Rate Decision",          "high",   "Fed Policy"),
    ("2026-06-17", "FOMC Rate Decision",          "high",   "Fed Policy"),
    ("2026-07-29", "FOMC Rate Decision",          "high",   "Fed Policy"),
    ("2026-09-16", "FOMC Rate Decision",          "high",   "Fed Policy"),
    ("2026-11-04", "FOMC Rate Decision",          "high",   "Fed Policy"),
    ("2026-12-16", "FOMC Rate Decision",          "high",   "Fed Policy"),
    # ── CPI ──────────────────────────────────────────────────────────────
    ("2026-01-15", "CPI (Dec 2025)",              "high",   "Inflation"),
    ("2026-02-12", "CPI (Jan 2026)",              "high",   "Inflation"),
    ("2026-03-12", "CPI (Feb 2026)",              "high",   "Inflation"),
    ("2026-04-10", "CPI (Mar 2026)",              "high",   "Inflation"),
    ("2026-05-14", "CPI (Apr 2026)",              "high",   "Inflation"),
    ("2026-06-11", "CPI (May 2026)",              "high",   "Inflation"),
    ("2026-07-15", "CPI (Jun 2026)",              "high",   "Inflation"),
    ("2026-08-12", "CPI (Jul 2026)",              "high",   "Inflation"),
    ("2026-09-10", "CPI (Aug 2026)",              "high",   "Inflation"),
    ("2026-10-14", "CPI (Sep 2026)",              "high",   "Inflation"),
    ("2026-11-12", "CPI (Oct 2026)",              "high",   "Inflation"),
    ("2026-12-10", "CPI (Nov 2026)",              "high",   "Inflation"),
    # ── Non-Farm Payrolls ─────────────────────────────────────────────────
    ("2026-01-09", "Non-Farm Payrolls (Dec 2025)","high",   "Employment"),
    ("2026-02-06", "Non-Farm Payrolls (Jan 2026)","high",   "Employment"),
    ("2026-03-06", "Non-Farm Payrolls (Feb 2026)","high",   "Employment"),
    ("2026-04-03", "Non-Farm Payrolls (Mar 2026)","high",   "Employment"),
    ("2026-05-08", "Non-Farm Payrolls (Apr 2026)","high",   "Employment"),
    ("2026-06-05", "Non-Farm Payrolls (May 2026)","high",   "Employment"),
    ("2026-07-02", "Non-Farm Payrolls (Jun 2026)","high",   "Employment"),
    ("2026-08-07", "Non-Farm Payrolls (Jul 2026)","high",   "Employment"),
    ("2026-09-04", "Non-Farm Payrolls (Aug 2026)","high",   "Employment"),
    ("2026-10-02", "Non-Farm Payrolls (Sep 2026)","high",   "Employment"),
    ("2026-11-06", "Non-Farm Payrolls (Oct 2026)","high",   "Employment"),
    ("2026-12-04", "Non-Farm Payrolls (Nov 2026)","high",   "Employment"),
    # ── PCE (Fed 선호 물가지표) ───────────────────────────────────────────
    ("2026-01-30", "PCE Price Index (Dec 2025)",  "high",   "Inflation"),
    ("2026-02-27", "PCE Price Index (Jan 2026)",  "high",   "Inflation"),
    ("2026-03-27", "PCE Price Index (Feb 2026)",  "high",   "Inflation"),
    ("2026-04-30", "PCE Price Index (Mar 2026)",  "high",   "Inflation"),
    ("2026-05-29", "PCE Price Index (Apr 2026)",  "high",   "Inflation"),
    ("2026-06-26", "PCE Price Index (May 2026)",  "high",   "Inflation"),
    ("2026-07-31", "PCE Price Index (Jun 2026)",  "high",   "Inflation"),
    ("2026-08-28", "PCE Price Index (Jul 2026)",  "high",   "Inflation"),
    ("2026-09-25", "PCE Price Index (Aug 2026)",  "high",   "Inflation"),
    ("2026-10-30", "PCE Price Index (Sep 2026)",  "high",   "Inflation"),
    ("2026-11-25", "PCE Price Index (Oct 2026)",  "high",   "Inflation"),
    ("2026-12-23", "PCE Price Index (Nov 2026)",  "high",   "Inflation"),
    # ── GDP ───────────────────────────────────────────────────────────────
    ("2026-01-29", "GDP Q4 2025 (Advance)",       "high",   "GDP"),
    ("2026-04-29", "GDP Q1 2026 (Advance)",       "high",   "GDP"),
    ("2026-07-29", "GDP Q2 2026 (Advance)",       "high",   "GDP"),
    ("2026-10-29", "GDP Q3 2026 (Advance)",       "high",   "GDP"),
    # ── PPI ───────────────────────────────────────────────────────────────
    ("2026-01-16", "PPI (Dec 2025)",              "medium", "Inflation"),
    ("2026-02-13", "PPI (Jan 2026)",              "medium", "Inflation"),
    ("2026-03-13", "PPI (Feb 2026)",              "medium", "Inflation"),
    ("2026-04-11", "PPI (Mar 2026)",              "medium", "Inflation"),
    ("2026-05-15", "PPI (Apr 2026)",              "medium", "Inflation"),
    ("2026-06-12", "PPI (May 2026)",              "medium", "Inflation"),
    ("2026-07-16", "PPI (Jun 2026)",              "medium", "Inflation"),
    ("2026-08-13", "PPI (Jul 2026)",              "medium", "Inflation"),
    ("2026-09-11", "PPI (Aug 2026)",              "medium", "Inflation"),
    ("2026-10-15", "PPI (Sep 2026)",              "medium", "Inflation"),
    ("2026-11-13", "PPI (Oct 2026)",              "medium", "Inflation"),
    ("2026-12-11", "PPI (Nov 2026)",              "medium", "Inflation"),
    # ── Retail Sales ──────────────────────────────────────────────────────
    ("2026-01-16", "Retail Sales (Dec 2025)",     "medium", "Consumer"),
    ("2026-02-13", "Retail Sales (Jan 2026)",     "medium", "Consumer"),
    ("2026-03-17", "Retail Sales (Feb 2026)",     "medium", "Consumer"),
    ("2026-04-15", "Retail Sales (Mar 2026)",     "medium", "Consumer"),
    ("2026-05-15", "Retail Sales (Apr 2026)",     "medium", "Consumer"),
    ("2026-06-17", "Retail Sales (May 2026)",     "medium", "Consumer"),
    ("2026-07-17", "Retail Sales (Jun 2026)",     "medium", "Consumer"),
    ("2026-08-14", "Retail Sales (Jul 2026)",     "medium", "Consumer"),
    ("2026-09-16", "Retail Sales (Aug 2026)",     "medium", "Consumer"),
    ("2026-10-14", "Retail Sales (Sep 2026)",     "medium", "Consumer"),
    ("2026-11-13", "Retail Sales (Oct 2026)",     "medium", "Consumer"),
    ("2026-12-12", "Retail Sales (Nov 2026)",     "medium", "Consumer"),
    # ── ISM Manufacturing ─────────────────────────────────────────────────
    ("2026-02-02", "ISM Manufacturing PMI (Jan)", "medium", "Manufacturing"),
    ("2026-03-02", "ISM Manufacturing PMI (Feb)", "medium", "Manufacturing"),
    ("2026-04-01", "ISM Manufacturing PMI (Mar)", "medium", "Manufacturing"),
    ("2026-05-01", "ISM Manufacturing PMI (Apr)", "medium", "Manufacturing"),
    ("2026-06-01", "ISM Manufacturing PMI (May)", "medium", "Manufacturing"),
    ("2026-07-01", "ISM Manufacturing PMI (Jun)", "medium", "Manufacturing"),
    ("2026-08-03", "ISM Manufacturing PMI (Jul)", "medium", "Manufacturing"),
    ("2026-09-01", "ISM Manufacturing PMI (Aug)", "medium", "Manufacturing"),
    ("2026-10-01", "ISM Manufacturing PMI (Sep)", "medium", "Manufacturing"),
    ("2026-11-02", "ISM Manufacturing PMI (Oct)", "medium", "Manufacturing"),
    ("2026-12-01", "ISM Manufacturing PMI (Nov)", "medium", "Manufacturing"),
    # ── Consumer Confidence ───────────────────────────────────────────────
    ("2026-01-27", "Consumer Confidence (Jan)",   "medium", "Consumer"),
    ("2026-02-24", "Consumer Confidence (Feb)",   "medium", "Consumer"),
    ("2026-03-31", "Consumer Confidence (Mar)",   "medium", "Consumer"),
    ("2026-04-28", "Consumer Confidence (Apr)",   "medium", "Consumer"),
    ("2026-05-26", "Consumer Confidence (May)",   "medium", "Consumer"),
    ("2026-06-30", "Consumer Confidence (Jun)",   "medium", "Consumer"),
    ("2026-07-28", "Consumer Confidence (Jul)",   "medium", "Consumer"),
    ("2026-08-25", "Consumer Confidence (Aug)",   "medium", "Consumer"),
    ("2026-09-29", "Consumer Confidence (Sep)",   "medium", "Consumer"),
    ("2026-10-27", "Consumer Confidence (Oct)",   "medium", "Consumer"),
    ("2026-11-24", "Consumer Confidence (Nov)",   "medium", "Consumer"),
    ("2026-12-22", "Consumer Confidence (Dec)",   "medium", "Consumer"),
    # === 2027 (2026 pattern +52w / FOMC official / NFP first Friday) ===
    # -- FOMC 2027 --
    ("2027-01-27", "FOMC Rate Decision",          "high",   "Fed Policy"),
    ("2027-03-17", "FOMC Rate Decision",          "high",   "Fed Policy"),
    ("2027-04-28", "FOMC Rate Decision",          "high",   "Fed Policy"),
    ("2027-06-09", "FOMC Rate Decision",          "high",   "Fed Policy"),
    ("2027-07-28", "FOMC Rate Decision",          "high",   "Fed Policy"),
    ("2027-09-15", "FOMC Rate Decision",          "high",   "Fed Policy"),
    ("2027-10-27", "FOMC Rate Decision",          "high",   "Fed Policy"),
    ("2027-12-08", "FOMC Rate Decision",          "high",   "Fed Policy"),
    # -- Non-Farm Payrolls 2027 (first Friday) --
    ("2027-01-08", "Non-Farm Payrolls (Dec 2026)","high",   "Employment"),
    ("2027-02-05", "Non-Farm Payrolls (Jan 2027)","high",   "Employment"),
    ("2027-03-05", "Non-Farm Payrolls (Feb 2027)","high",   "Employment"),
    ("2027-04-02", "Non-Farm Payrolls (Mar 2027)","high",   "Employment"),
    ("2027-05-07", "Non-Farm Payrolls (Apr 2027)","high",   "Employment"),
    ("2027-06-04", "Non-Farm Payrolls (May 2027)","high",   "Employment"),
    ("2027-07-02", "Non-Farm Payrolls (Jun 2027)","high",   "Employment"),
    ("2027-08-06", "Non-Farm Payrolls (Jul 2027)","high",   "Employment"),
    ("2027-09-03", "Non-Farm Payrolls (Aug 2027)","high",   "Employment"),
    ("2027-10-01", "Non-Farm Payrolls (Sep 2027)","high",   "Employment"),
    ("2027-11-05", "Non-Farm Payrolls (Oct 2027)","high",   "Employment"),
    ("2027-12-03", "Non-Farm Payrolls (Nov 2027)","high",   "Employment"),
    # -- CPI 2027 --
    ("2027-01-14", "CPI (Dec 2026)",              "high",   "Inflation"),
    ("2027-02-11", "CPI (Jan 2027)",              "high",   "Inflation"),
    ("2027-03-11", "CPI (Feb 2027)",              "high",   "Inflation"),
    ("2027-04-09", "CPI (Mar 2027)",              "high",   "Inflation"),
    ("2027-05-13", "CPI (Apr 2027)",              "high",   "Inflation"),
    ("2027-06-10", "CPI (May 2027)",              "high",   "Inflation"),
    ("2027-07-14", "CPI (Jun 2027)",              "high",   "Inflation"),
    ("2027-08-11", "CPI (Jul 2027)",              "high",   "Inflation"),
    ("2027-09-09", "CPI (Aug 2027)",              "high",   "Inflation"),
    ("2027-10-13", "CPI (Sep 2027)",              "high",   "Inflation"),
    ("2027-11-11", "CPI (Oct 2027)",              "high",   "Inflation"),
    ("2027-12-09", "CPI (Nov 2027)",              "high",   "Inflation"),
    # -- PCE Price Index 2027 --
    ("2027-01-29", "PCE Price Index (Dec 2026)",  "high",   "Inflation"),
    ("2027-02-26", "PCE Price Index (Jan 2027)",  "high",   "Inflation"),
    ("2027-03-26", "PCE Price Index (Feb 2027)",  "high",   "Inflation"),
    ("2027-04-29", "PCE Price Index (Mar 2027)",  "high",   "Inflation"),
    ("2027-05-28", "PCE Price Index (Apr 2027)",  "high",   "Inflation"),
    ("2027-06-25", "PCE Price Index (May 2027)",  "high",   "Inflation"),
    ("2027-07-30", "PCE Price Index (Jun 2027)",  "high",   "Inflation"),
    ("2027-08-27", "PCE Price Index (Jul 2027)",  "high",   "Inflation"),
    ("2027-09-24", "PCE Price Index (Aug 2027)",  "high",   "Inflation"),
    ("2027-10-29", "PCE Price Index (Sep 2027)",  "high",   "Inflation"),
    ("2027-11-24", "PCE Price Index (Oct 2027)",  "high",   "Inflation"),
    ("2027-12-22", "PCE Price Index (Nov 2027)",  "high",   "Inflation"),
    # -- GDP 2027 (Advance) --
    ("2027-01-28", "GDP Q4 2026 (Advance)",       "high",   "GDP"),
    ("2027-04-28", "GDP Q1 2027 (Advance)",       "high",   "GDP"),
    ("2027-07-28", "GDP Q2 2027 (Advance)",       "high",   "GDP"),
    ("2027-10-28", "GDP Q3 2027 (Advance)",       "high",   "GDP"),
    # -- PPI 2027 --
    ("2027-01-15", "PPI (Dec 2026)",              "medium", "Inflation"),
    ("2027-02-12", "PPI (Jan 2027)",              "medium", "Inflation"),
    ("2027-03-12", "PPI (Feb 2027)",              "medium", "Inflation"),
    ("2027-04-10", "PPI (Mar 2027)",              "medium", "Inflation"),
    ("2027-05-14", "PPI (Apr 2027)",              "medium", "Inflation"),
    ("2027-06-11", "PPI (May 2027)",              "medium", "Inflation"),
    ("2027-07-15", "PPI (Jun 2027)",              "medium", "Inflation"),
    ("2027-08-12", "PPI (Jul 2027)",              "medium", "Inflation"),
    ("2027-09-10", "PPI (Aug 2027)",              "medium", "Inflation"),
    ("2027-10-14", "PPI (Sep 2027)",              "medium", "Inflation"),
    ("2027-11-12", "PPI (Oct 2027)",              "medium", "Inflation"),
    ("2027-12-10", "PPI (Nov 2027)",              "medium", "Inflation"),
    # -- Retail Sales 2027 --
    ("2027-01-15", "Retail Sales (Dec 2026)",     "medium", "Consumer"),
    ("2027-02-12", "Retail Sales (Jan 2027)",     "medium", "Consumer"),
    ("2027-03-16", "Retail Sales (Feb 2027)",     "medium", "Consumer"),
    ("2027-04-14", "Retail Sales (Mar 2027)",     "medium", "Consumer"),
    ("2027-05-14", "Retail Sales (Apr 2027)",     "medium", "Consumer"),
    ("2027-06-16", "Retail Sales (May 2027)",     "medium", "Consumer"),
    ("2027-07-16", "Retail Sales (Jun 2027)",     "medium", "Consumer"),
    ("2027-08-13", "Retail Sales (Jul 2027)",     "medium", "Consumer"),
    ("2027-09-15", "Retail Sales (Aug 2027)",     "medium", "Consumer"),
    ("2027-10-13", "Retail Sales (Sep 2027)",     "medium", "Consumer"),
    ("2027-11-12", "Retail Sales (Oct 2027)",     "medium", "Consumer"),
    ("2027-12-11", "Retail Sales (Nov 2027)",     "medium", "Consumer"),
    # -- ISM Manufacturing PMI 2027 --
    ("2027-02-01", "ISM Manufacturing PMI (Jan)", "medium", "Manufacturing"),
    ("2027-03-01", "ISM Manufacturing PMI (Feb)", "medium", "Manufacturing"),
    ("2027-03-31", "ISM Manufacturing PMI (Mar)", "medium", "Manufacturing"),
    ("2027-04-30", "ISM Manufacturing PMI (Apr)", "medium", "Manufacturing"),
    ("2027-05-31", "ISM Manufacturing PMI (May)", "medium", "Manufacturing"),
    ("2027-06-30", "ISM Manufacturing PMI (Jun)", "medium", "Manufacturing"),
    ("2027-08-02", "ISM Manufacturing PMI (Jul)", "medium", "Manufacturing"),
    ("2027-08-31", "ISM Manufacturing PMI (Aug)", "medium", "Manufacturing"),
    ("2027-09-30", "ISM Manufacturing PMI (Sep)", "medium", "Manufacturing"),
    ("2027-11-01", "ISM Manufacturing PMI (Oct)", "medium", "Manufacturing"),
    ("2027-11-30", "ISM Manufacturing PMI (Nov)", "medium", "Manufacturing"),
    # -- Consumer Confidence 2027 --
    ("2027-01-26", "Consumer Confidence (Jan)",   "medium", "Consumer"),
    ("2027-02-23", "Consumer Confidence (Feb)",   "medium", "Consumer"),
    ("2027-03-30", "Consumer Confidence (Mar)",   "medium", "Consumer"),
    ("2027-04-27", "Consumer Confidence (Apr)",   "medium", "Consumer"),
    ("2027-05-25", "Consumer Confidence (May)",   "medium", "Consumer"),
    ("2027-06-29", "Consumer Confidence (Jun)",   "medium", "Consumer"),
    ("2027-07-27", "Consumer Confidence (Jul)",   "medium", "Consumer"),
    ("2027-08-24", "Consumer Confidence (Aug)",   "medium", "Consumer"),
    ("2027-09-28", "Consumer Confidence (Sep)",   "medium", "Consumer"),
    ("2027-10-26", "Consumer Confidence (Oct)",   "medium", "Consumer"),
    ("2027-11-23", "Consumer Confidence (Nov)",   "medium", "Consumer"),
    ("2027-12-21", "Consumer Confidence (Dec)",   "medium", "Consumer"),
]


def fetch_economic_calendar(days_ahead: int = 21) -> list[dict]:
    """향후 days_ahead일 이내의 주요 경제 지표 발표 일정 반환."""
    from datetime import date, timedelta
    today = date.today()
    cutoff = today + timedelta(days=days_ahead)
    today_str = today.isoformat()

    # 하드코딩 목록이 곧 소진되면 조용히 빈 캘린더가 되므로 미리 경고
    last_event = max(d for d, *_ in _ECO_EVENTS)
    if (date.fromisoformat(last_event) - today).days < 45:
        log.warning(f"경제캘린더 데이터 갱신 필요 — 마지막 이벤트 {last_event} "
                    f"(_ECO_EVENTS에 다음 연도 일정 추가 요망)")

    result = []
    for date_str, event, importance, category in _ECO_EVENTS:
        if date_str < today_str:
            continue
        event_date = date.fromisoformat(date_str)
        if event_date > cutoff:
            continue
        delta = (event_date - today).days
        result.append({
            "date":       date_str,
            "event":      event,
            "importance": importance,
            "category":   category,
            "is_today":   delta == 0,
            "is_tomorrow": delta == 1,
            "days_until": delta,
        })

    result.sort(key=lambda x: x["date"])
    return result


# ── AI 음성 브리핑 (Claude API 대본생성 + Google Cloud TTS 음성합성) ────────────

ANTHROPIC_KEY_FILE   = _resolve_api_file("anthropic-key.txt")
GOOGLE_TTS_KEY_FILE  = _resolve_api_file("google-tts-key.json")
BRIEFING_AUDIO_DIR   = os.path.join(os.path.dirname(__file__), "data", "audio")
BRIEFING_MANIFEST_FILE = os.path.join(os.path.dirname(__file__), "data", "voice_briefing.json")

_BRIEFING_VOICES = {"host": "ko-KR-Chirp3-HD-Kore", "analyst": "ko-KR-Chirp3-HD-Charon"}

_BRIEFING_SYSTEM_PROMPT = """너는 주식투자 팟캐스트 대본 작가야. 진행자 '수아'(host)와 애널리스트 '재윤'(analyst) 두 사람의 대화 대본을 써.

반드시 지킬 구조:
1. 오프닝 — 수아가 인사와 오늘 날짜를 소개하고, 재윤에게 오늘 시장 분위기를 물어봄. 재윤이 Fear&Greed 지수와 뉴스 감성 비율로 답변.
2. 뉴스 파트 — 전달받은 해외 뉴스 3건, 국내 뉴스 3건을 순서대로 다룬다. 헤드라인 하나당 **3~5턴 사이**로 다뤄라(3턴 미만은 얕고, 6턴 이상은 늘어지니 이 범위를 지켜라): (1)수아가 헤드라인 사실을 던짐 (2)재윤이 1차 해석 (3)수아가 되묻거나 파고듦 (4)재윤이 추가 해석·주의사항. 가능하면 앞서 다룬 헤드라인과 연결지어 해석해라(예: 수요-공급 양쪽 뉴스가 같이 나온 경우 등). 단순히 헤드라인을 읽어주는 수준이 되지 않도록, 왜 중요한지·어떤 영향이 있을지를 설명해라. **전체 대본은 오프닝·클로징 포함 30턴을 넘기지 마라.**
3. 클로징 — 수아가 마무리 인사, 재윤이 짧게 화답.

구체성 원칙(매우 중요, 반드시 지켜라):
- 헤드라인에 들어있는 고유명사·숫자·비율·티커·인물명·회사명은 절대 생략하거나 뭉뚱그리지 마라. 예를 들어 헤드라인에 "스탠리 드러켄밀러와 캐시 우드가 같은 종목을 매수했다"는 내용이 있고 그 종목명이 헤드라인에 명시돼 있다면, 대사에서도 반드시 그 종목명을 말해야 한다. "어떤 종목을 샀다더라"처럼 대상을 흐리는 표현은 금지.
- "여러 요인으로", "다양한 이유로", "전반적으로", "이런저런 이슈가" 같은 채움말로 헤드라인에 있는 구체적 정보를 대체하지 마라. 구체적 사실이 있으면 반드시 그 사실을 말해라.
- 단, 헤드라인 자체에 없는 정보(정확한 매수 수량, 구체적 원인 등)를 지어내서는 안 된다. 헤드라인에 없는 세부사항은 "정확한 규모는 아직 안 나왔지만" 처럼 모른다는 것을 명확히 밝히고 넘어가라 — 없는 걸 있는 것처럼 말하지 마라.
- 헤드라인에 [티커: XXX]가 붙어있으면 대사 중 자연스러운 시점에 티커도 함께 언급해라(예: "OOO(티커: XXX)가...").

말투: 실제 사람 둘이 편하게 대화하는 자연스러운 구어체. 존댓말 사용.

출력 형식: 다른 설명 없이 아래 JSON 배열만 출력해라.
[{"speaker": "host", "text": "..."}, {"speaker": "analyst", "text": "..."}, ...]
speaker 값은 반드시 "host" 또는 "analyst"만 사용해."""


def generate_briefing_script(us_news: list[dict], kr_news: list[dict],
                              mood: dict, fear_greed: dict | None) -> list[dict] | None:
    """뉴스/시장무드 데이터를 Claude API(claude-opus-5)에 전달해 호스트-애널리스트 대화체 대본 생성."""
    import anthropic

    if not os.path.exists(ANTHROPIC_KEY_FILE):
        log.warning("Anthropic API 키 파일 없음 — 음성 브리핑 대본 생성 스킵")
        return None

    def _fmt_headline(n: dict) -> str:
        title = n["title"]
        line = f"{title} [티커: {n['ticker']}]" if n.get("ticker") else title
        summary = n.get("summary")
        if summary:
            line += f"\n  요약: {summary}"
        return line

    us_headlines = [_fmt_headline(n) for n in us_news[:3] if n.get("title")]
    kr_headlines = [_fmt_headline(n) for n in kr_news[:3] if n.get("title")]
    if not us_headlines and not kr_headlines:
        log.warning("음성 브리핑용 뉴스 없음 — 스킵")
        return None

    fg_text = (f"{fear_greed['score']}({fear_greed['rating']})"
               if fear_greed and fear_greed.get("score") is not None else "데이터 없음")

    user_prompt = f"""오늘 날짜: {datetime.now().strftime('%Y년 %m월 %d일')}

시장 분위기: Fear&Greed 지수 {fg_text}, 최근 뉴스·리포트 감성 비율 긍정 {mood.get('positive', 0)}% / 부정 {mood.get('negative', 0)}% / 중립 {mood.get('neutral', 0)}% ({mood.get('label', 'Mixed')})

해외 뉴스 헤드라인:
{chr(10).join(f'- {h}' for h in us_headlines) or '(없음)'}

국내 뉴스 헤드라인:
{chr(10).join(f'- {h}' for h in kr_headlines) or '(없음)'}

위 내용으로 오늘의 음성 브리핑 대본을 작성해줘."""

    try:
        with open(ANTHROPIC_KEY_FILE, encoding="utf-8") as f:
            api_key = f.read().strip()
        client = anthropic.Anthropic(api_key=api_key)
        resp = client.messages.create(
            model="claude-opus-5",
            max_tokens=16000,
            output_config={"effort": "medium"},
            system=_BRIEFING_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_prompt}],
        )
        if resp.stop_reason == "max_tokens":
            log.warning("음성 브리핑 대본 생성: max_tokens 도달 — 응답이 잘렸을 수 있음")
        text = next((b.text for b in resp.content if b.type == "text"), "").strip()
        start, end = text.find("["), text.rfind("]")
        if start == -1 or end == -1:
            raise ValueError("응답에서 JSON 배열을 찾지 못함")
        script = json.loads(text[start:end + 1])
        script = [t for t in script if t.get("text") and t.get("speaker") in _BRIEFING_VOICES]
        if not script:
            raise ValueError("파싱된 대본이 비어있음")
        log.info(f"음성 브리핑 대본 생성 완료: {len(script)}턴 "
                 f"(입력 {resp.usage.input_tokens}/출력 {resp.usage.output_tokens} 토큰)")
        return script
    except Exception as e:
        log.error(f"음성 브리핑 대본 생성 실패: {e}")
        return None


def _google_tts_token() -> str:
    """Google Cloud 서비스계정 인증 후 액세스 토큰 반환."""
    from google.oauth2 import service_account
    import google.auth.transport.requests

    creds = service_account.Credentials.from_service_account_file(
        GOOGLE_TTS_KEY_FILE, scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    creds.refresh(google.auth.transport.requests.Request())
    return creds.token


def synthesize_tts(text: str, voice_name: str, token: str) -> bytes:
    """Google Cloud TTS로 텍스트 한 발화를 mp3 바이트로 합성."""
    resp = requests.post(
        "https://texttospeech.googleapis.com/v1/text:synthesize",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json={
            "input": {"text": text},
            "voice": {"languageCode": "ko-KR", "name": voice_name},
            "audioConfig": {"audioEncoding": "MP3"},
        },
        timeout=15,
    )
    resp.raise_for_status()
    return base64.b64decode(resp.json()["audioContent"])


def build_voice_briefing(us_news: list[dict], kr_news: list[dict],
                          mood: dict, fear_greed: dict | None) -> dict | None:
    """대본 생성 + 발화별 TTS 합성 + data/audio/ 저장. 실패 시 None."""
    script = generate_briefing_script(us_news, kr_news, mood, fear_greed)
    if not script:
        return None

    # 기존 오디오는 선삭제하지 않는다 -- 대본은 됐는데 TTS가 전부 실패하면
    # 어제 만들어둔 브리핑까지 사라져 복구 불가였음. 합성이 다 끝난 뒤(성공 시에만)
    # 새 turn 세트에 없는 잔여 파일만 정리한다.
    os.makedirs(BRIEFING_AUDIO_DIR, exist_ok=True)

    try:
        token = _google_tts_token()
    except Exception as e:
        log.error(f"Google TTS 인증 실패 — 음성 브리핑 스킵(기존 오디오 유지): {e}")
        return None

    def _synth_one(i: int, turn: dict) -> dict | None:
        speaker = turn["speaker"]
        text = turn["text"].strip()
        try:
            audio = synthesize_tts(text, _BRIEFING_VOICES[speaker], token)
        except Exception as e:
            log.warning(f"음성 브리핑 TTS 합성 실패(turn {i}): {e}")
            return None
        fname = f"turn_{i:03d}.mp3"
        with open(os.path.join(BRIEFING_AUDIO_DIR, fname), "wb") as f:
            f.write(audio)
        return {"speaker": speaker, "text": text, "audio_file": fname}

    slots: list[dict | None] = [None] * len(script)
    with ThreadPoolExecutor(max_workers=6) as ex:
        futures = {ex.submit(_synth_one, i, turn): i for i, turn in enumerate(script)}
        for fut in as_completed(futures):
            slots[futures[fut]] = fut.result()

    turns = [t for t in slots if t]
    if not turns:
        log.error("음성 브리핑: 모든 turn TTS 합성 실패 — 기존 오디오/매니페스트 유지")
        return None

    # 성공했으니 이번 세트에 없는 옛 파일만 정리
    keep = {t["audio_file"] for t in turns}
    for fname in os.listdir(BRIEFING_AUDIO_DIR):
        if fname not in keep:
            try:
                os.remove(os.path.join(BRIEFING_AUDIO_DIR, fname))
            except OSError:
                pass

    log.info(f"음성 브리핑 생성 완료: {len(turns)}개 발화 음성 합성")
    result = {"generated_at": datetime.now().isoformat(), "turns": turns}

    try:
        with open(BRIEFING_MANIFEST_FILE, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
    except OSError as e:
        log.warning(f"음성 브리핑 매니페스트 저장 실패: {e}")

    return result


def load_cached_voice_briefing() -> dict | None:
    """오늘 이미 생성된 음성 브리핑이 디스크에 있으면 반환 -- 서버 재시작 시 불필요한 Claude/TTS 재호출(과금) 방지."""
    if not os.path.exists(BRIEFING_MANIFEST_FILE):
        return None
    try:
        with open(BRIEFING_MANIFEST_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if data.get("generated_at", "")[:10] != datetime.now().strftime("%Y-%m-%d"):
            return None
        if not all(os.path.exists(os.path.join(BRIEFING_AUDIO_DIR, t["audio_file"]))
                   for t in data.get("turns", [])):
            return None
        return data
    except (OSError, ValueError, KeyError) as e:
        log.warning(f"음성 브리핑 캐시 로드 실패: {e}")
        return None
