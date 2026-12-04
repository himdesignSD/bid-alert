"""나라장터 공고 알림

조달청 나라장터 OpenAPI(공공데이터포털)에서 새 공고를 가져와
config.yaml 조건에 맞는 것만 골라 이메일로 보냅니다.

사용법
  python bid_alert.py              # 조회 → 필터 → 메일 발송 → seen.json 갱신
  python bid_alert.py --dry-run    # 메일·기록 없이 결과만 화면에 출력
  python bid_alert.py --dump raw   # API 원본 응답을 raw/ 폴더에 저장 (필드 확인용)
  python bid_alert.py --hours 72   # 조회 기간을 직접 지정

필요한 환경변수
  DATA_GO_KR_KEY   공공데이터포털 인증키 (Decoding 키 권장, Encoding 키도 가능)
  SMTP_USER        보내는 메일 주소
  SMTP_PASSWORD    메일 비밀번호 (Gmail은 '앱 비밀번호')
  MAIL_TO          받는 사람 (여러 명이면 쉼표로 구분)
  SMTP_HOST        기본값 smtp.gmail.com
  SMTP_PORT        기본값 465 (587이면 STARTTLS)
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import smtplib
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.yaml"
SEEN_PATH = ROOT / "seen.json"
KST = dt.timezone(dt.timedelta(hours=9))

# 공공데이터포털 서비스 주소. 앞의 것이 실패(404)하면 다음 주소를 시도합니다.
BID_BASES = [
    "https://apis.data.go.kr/1230000/ad/BidPublicInfoService02",  # 2026.12 현재 End Point
]
PRE_BASES = [
    "https://apis.data.go.kr/1230000/ao/HrcspSsstndrdInfoService",
]

# BidPublicInfoService02는 오퍼레이션 이름 끝에도 '02'가 붙습니다.
BID_OPS = {
    "공사": "getBidPblancListInfoCnstwk02",
    "용역": "getBidPblancListInfoServc02",
    "물품": "getBidPblancListInfoThng02",
}
LICENSE_OP = "getBidPblancListInfoLicenseLimit02"
REGION_OP = "getBidPblancListInfoPrtcptPsblRgn02"
PRE_OPS = {
    "공사": "getPublicPrcureThngInfoCnstwk",
    "용역": "getPublicPrcureThngInfoServc",
    "물품": "getPublicPrcureThngInfoThng",
}

MAX_QUERY_DAYS = 7  # 2026.11.10부터 API 조회기간 최대 7일


# ───────────────────────── 공통 도우미 ─────────────────────────

def pick(item: dict, *names: str, default=""):
    """여러 후보 필드명 중 값이 있는 첫 번째를 돌려줍니다."""
    for n in names:
        v = item.get(n)
        if v not in (None, "", "null"):
            return v
    return default


def to_int(v) -> int | None:
    if v in (None, ""):
        return None
    try:
        return int(float(str(v).replace(",", "")))
    except ValueError:
        return None


def won(v) -> str:
    n = to_int(v)
    if n is None:
        return "-"
    if n >= 100_000_000:
        return f"{n / 100_000_000:,.2f}억"
    if n >= 10_000:
        return f"{n / 10_000:,.0f}만"
    return f"{n:,}원"


def short_dt(v) -> str:
    """'2026-12-15 10:00:00' → '12/15'"""
    s = str(v or "").strip().replace("/", "-").replace(".", "-")
    if s[:8].isdigit():  # 202612151000 형식
        s = f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    try:
        d = dt.datetime.strptime(s[:10], "%Y-%m-%d")
        return f"{d.month}/{d.day}"
    except ValueError:
        return s[:10] if s else "-"


def contains_any(text: str, words) -> str | None:
    for w in words or []:
        if w and w in text:
            return w
    return None


def log(msg: str):
    print(msg, flush=True)


# ───────────────────────── API 호출 ─────────────────────────

class ApiError(Exception):
    pass


class Api:
    def __init__(self, key: str, rows: int, max_pages: int, dump_dir: Path | None):
        # Encoding 키를 넣어도 동작하도록 한 번 풀어 둡니다.
        self.key = urllib.parse.unquote(key.strip())
        self.rows = rows
        self.max_pages = max_pages
        self.dump_dir = dump_dir
        self.calls = 0

    def _get(self, url: str) -> str:
        for attempt in range(3):
            try:
                self.calls += 1
                req = urllib.request.Request(url, headers={"Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=40) as r:
                    return r.read().decode("utf-8", errors="replace")
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    raise
                body = e.read().decode("utf-8", errors="replace")
                if "returnAuthMsg" in body or e.code in (400, 401, 403):
                    # 인증키 미등록(30), 서비스 없음(12) 등은 재시도해도 같습니다.
                    try:
                        h = json.loads(body)["OpenAPI_ServiceResponse"]["cmmMsgHeader"]
                        msg = f"{h.get('returnAuthMsg')} ({h.get('errMsg')})"
                    except (ValueError, KeyError, TypeError):
                        msg = " ".join(body.split())[:200]
                    if "등록되지 않은 서비스키" in msg:
                        msg += " → 공공데이터포털에서 이 API 활용신청·승인 여부를 확인하세요 (승인 후 반영까지 최대 1~2시간)"
                    raise ApiError(f"HTTP {e.code}: {msg}") from e
                if attempt == 2:
                    raise ApiError(f"HTTP {e.code}") from e
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt == 2:
                    raise ApiError(f"연결 실패: {e}") from e
            time.sleep(2 * (attempt + 1))
        raise ApiError("알 수 없는 오류")

    @staticmethod
    def _parse(text: str) -> tuple[list[dict], int]:
        t = text.lstrip()
        if t.startswith("<"):
            # 인증키 오류 등은 JSON을 요청해도 XML로 옵니다.
            raise ApiError("API 오류 응답: " + " ".join(t.split())[:300])
        data = json.loads(t)
        resp = data.get("response", data)
        header = resp.get("header", {}) or {}
        code = str(header.get("resultCode", "00"))
        if code not in ("00", "0", "000"):
            raise ApiError(f"API 오류 {code}: {header.get('resultMsg')}")
        body = resp.get("body", {}) or {}
        items = body.get("items") or []
        if isinstance(items, dict):
            items = items.get("item") or []
        if isinstance(items, dict):
            items = [items]
        total = to_int(body.get("totalCount")) or len(items)
        return list(items), total

    def fetch(self, bases: list[str], op: str, params: dict) -> list[dict]:
        last_err: Exception | None = None
        for base in bases:
            try:
                return self._fetch_all(base, op, params)
            except urllib.error.HTTPError as e:  # 404 → 다음 주소
                last_err = ApiError(f"{base}/{op} 없음 (HTTP {e.code})")
        raise last_err or ApiError("서비스 주소 없음")

    def _fetch_all(self, base: str, op: str, params: dict) -> list[dict]:
        out: list[dict] = []
        for page in range(1, self.max_pages + 1):
            q = {
                "serviceKey": self.key,
                "pageNo": page,
                "numOfRows": self.rows,
                "type": "json",
                **params,
            }
            url = f"{base}/{op}?{urllib.parse.urlencode(q)}"
            text = self._get(url)
            if self.dump_dir and page == 1:
                self.dump_dir.mkdir(parents=True, exist_ok=True)
                (self.dump_dir / f"{op}.json").write_text(text, encoding="utf-8")
            items, total = self._parse(text)
            out.extend(items)
            if not items or len(out) >= total:
                break
        return out


# ───────────────────────── 기록(seen.json) ─────────────────────────

def load_seen() -> dict:
    if SEEN_PATH.exists():
        try:
            return json.loads(SEEN_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"last_run": None, "items": {}}


def save_seen(seen: dict, keep_days: int = 30):
    cutoff = (dt.datetime.now(KST) - dt.timedelta(days=keep_days)).strftime("%Y-%m-%d")
    seen["items"] = {k: v for k, v in seen["items"].items() if v >= cutoff}
    SEEN_PATH.write_text(json.dumps(seen, ensure_ascii=False, indent=1), encoding="utf-8")


# ───────────────────────── 필터 ─────────────────────────

def bid_key(item: dict) -> tuple[str, str]:
    return (str(pick(item, "bidNtceNo")), str(pick(item, "bidNtceOrd", default="000")))


def group_by_notice(rows: list[dict], field_names: tuple[str, ...]) -> dict:
    out: dict[tuple[str, str], list[str]] = {}
    for r in rows:
        val = " ".join(str(r.get(f, "")) for f in field_names if r.get(f))
        if val:
            out.setdefault(bid_key(r), []).append(val)
    return out


def region_ok(key, regions: dict, allowed) -> tuple[bool, str]:
    names = regions.get(key)
    if not names:
        return True, ""
    joined = ", ".join(names)
    if contains_any(joined, allowed):
        return True, f"지역제한: {joined}"
    return False, f"지역제한: {joined}"


def item_code_hit(item: dict, codes) -> str | None:
    codes = [str(c) for c in codes or []]
    # 물품: 세부품명번호(10자리) / 용역: 공공조달분류번호(8자리 = 세부품명번호 앞 8자리)
    for f in ("dtilPrdctClsfcNo", "pubPrcrmntClsfcNo"):
        v = str(item.get(f) or "")
        if len(v) >= 8:
            for c in codes:
                if c == v or c.startswith(v):
                    return c
    # 구매대상물품 목록 '[1^6010939901^품명]' 안의 번호
    lst = str(item.get("purchsObjPrdctList") or "")
    for c in codes:
        if f"^{c}^" in lst:
            return c
    return None


def dept_hits(cfg: dict, text: str, item: dict, goods: bool = False) -> dict[str, str]:
    """부서별로 걸린 이유 {부서이름: 이유}. 아무 부서도 안 걸리면 빈 dict."""
    out: dict[str, str] = {}
    for d in cfg["departments"]:
        if not d.get("enabled", True):
            continue
        code = item_code_hit(item, d.get("item_codes"))
        # 부서별 제외어(예: '유지보수')는 키워드로 걸린 공고만 뺍니다.
        # 품목번호(직생 보유 품목 등)로 걸린 공고는 그대로 받습니다.
        if not code and contains_any(text, d.get("exclude_keywords")):
            continue
        hit = contains_any(text, d.get("goods_keywords" if goods else "keywords"))
        if code:
            nm = (cfg.get("direct_production") or {}).get(code)
            out[d["name"]] = f"직생 보유: {nm}" if nm else f"품목 {code}"
        elif hit:
            out[d["name"]] = f"'{hit}'"
    return out


def filter_bid(kind: str, item: dict, cfg: dict, licenses: dict, regions: dict):
    """조건에 맞으면 (True, 공통비고, {부서: 이유}) / 아니면 (False, 이유, {})"""
    name = str(pick(item, "bidNtceNm"))
    key = bid_key(item)
    # 물품은 물품명(예: '부스덕트', '급수펌프')에도 제외어를 적용합니다.
    prod = str(pick(item, "dtilPrdctClsfcNoNm", "prdctClsfcNoNm", "dtilPrdctClsfcNm")) if kind == "물품" else ""

    bad = contains_any(prod + " " + name, cfg["exclude_keywords"])
    if bad:
        return False, f"제외어 '{bad}'", {}

    allowed = cfg["region"]["allowed"]
    ok, region_note = region_ok(key, regions, allowed)
    if not ok:
        return False, region_note, {}
    if kind == "공사" and not region_note and cfg["region"].get("guess_from_site", True):
        # API에 참가가능지역이 안 올라온 공사는 공고문 첨부파일에만 지역제한이 있는 경우가 많습니다.
        # 소규모 공사는 대부분 공사현장 지역으로 제한되므로, 현장이 허용 지역 밖이면 뺍니다.
        site = str(pick(item, "cnstrtsiteRgnNm", "cnstrtSiteRgnNm", "cnstwkSiteRgnNm"))
        if site and not contains_any(site, allowed):
            return False, f"공사현장 {site} (지역제한 추정)", {}
        if site:
            region_note = f"공사현장: {site}"

    notes = [region_note] if region_note else []
    amount = to_int(pick(item, "presmptPrce", "asignBdgtAmt", "bdgtAmt"))

    if kind == "공사":
        c = cfg["construction"]
        lic = licenses.get(key)
        hits = dept_hits(cfg, name, item)
        if lic:
            joined = ", ".join(lic)
            if not contains_any(joined, c["licenses"]):
                return False, f"면허 불일치: {joined[:60]}", {}
            notes.append(f"면허: {joined[:60]}")
            for d in cfg["departments"]:
                if d.get("construction_license") and d.get("enabled", True):
                    hits.setdefault(d["name"], "면허 일치")
        else:
            if not c.get("use_keywords_when_no_license"):
                return False, "면허정보 없음", {}
            if not hits:
                return False, "면허정보 없음 + 키워드 없음", {}
            notes.append("면허정보 없음")
        limit = c.get("max_amount")
    else:
        if kind == "용역":
            hits = dept_hits(cfg, name, item)
            if not hits:
                return False, "키워드 없음", {}
            limit = cfg["service"].get("max_amount")
        else:  # 물품
            hits = dept_hits(cfg, prod + " " + name, item, goods=True)
            if not hits:
                return False, "물품 키워드 없음", {}
            limit = cfg["goods"].get("max_amount")
        sec = cfg["service" if kind == "용역" else "goods"]
        if sec.get("only_direct_production") and not item_code_hit(item, list(cfg.get("direct_production") or {})):
            return False, "직생 보유 품목 아님", {}
        # 업종 제한(예: 방송영상독립제작사/3230)이 걸린 공고는 회사 보유 업종이 있어야 받습니다.
        lic = licenses.get(key)
        if lic:
            joined = ", ".join(lic)
            if not contains_any(joined, cfg.get("company_licenses")):
                return False, f"업종 불일치: {joined[:60]}", {}
            notes.append(f"업종: {joined[:60]}")
        else:
            notes.append("업종제한 정보 없음")

    if limit and amount and amount > limit:
        return False, f"금액 초과 {won(amount)}", {}
    if amount is None:
        notes.append("금액 미기재")
    return True, " / ".join(notes), hits


def filter_pre(kind: str, item: dict, cfg: dict):
    name = str(pick(item, "prdctClsfcNoNm", "bsnsNm", "bidNtceNm"))
    bad = contains_any(name, cfg["exclude_keywords"])
    if bad:
        return False, f"제외어 '{bad}'", {}
    hits = dept_hits(cfg, name, item, goods=(kind == "물품"))
    if not hits:
        return False, "키워드 없음", {}
    # 사전규격에는 지역 정보가 없어서 기관명으로 판단합니다. (예: '서울특별시 서초구')
    must = (cfg.get("pre_spec") or {}).get("agency_must_contain")
    if must:
        orgs = f"{item.get('rlDminsttNm') or ''} {item.get('orderInsttNm') or ''}"
        if not contains_any(orgs, must):
            return False, f"기관 지역 아님: {orgs.strip()[:40]}", {}
    amount = to_int(pick(item, "asignBdgtAmt"))
    if kind == "공사":
        limit = cfg["construction"].get("max_amount")
        if limit and amount and amount > limit:
            return False, f"금액 초과 {won(amount)}", {}
    return True, "", hits


def describe(r: dict, dept: str | None = None) -> str:
    """메일·로그용 비고: 이 부서에 걸린 이유 + 공통 비고 + 같이 받는 부서"""
    parts = []
    if dept:
        parts.append(r["depts"][dept])
        others = [d for d in r["depts"] if d != dept]
        if others:
            parts.append("같이 받는 부서: " + ", ".join(others))
    else:
        parts.append(" · ".join(f"{d} {why}" for d, why in r["depts"].items()))
    if r["note"]:
        parts.append(r["note"])
    return " / ".join(parts)


# ───────────────────────── 메일 ─────────────────────────

def notice_link(item: dict) -> str:
    url = pick(item, "bidNtceDtlUrl", "bidNtceUrl")
    return url or "https://www.g2b.go.kr"


NOWRAP = "white-space:nowrap"  # 줄바꿈 금지 (구분·금액·날짜가 세로로 꺾이지 않게)


def build_rows(results: list[dict], dept: str | None = None) -> str:
    rows = []
    for r in results:
        it = r["item"]
        if r["section"] == "사전규격":
            title = pick(it, "prdctClsfcNoNm", "bsnsNm")
            org = pick(it, "rlDminsttNm", "orderInsttNm")
            amount = won(pick(it, "asignBdgtAmt"))
            date1 = short_dt(pick(it, "rcptDt", "rgstDt"))
            date2 = short_dt(pick(it, "opninRgstClseDt"))
            link = pick(it, "specDocFileUrl1", default="https://www.g2b.go.kr")  # 규격서 파일
            no = pick(it, "bfSpecRgstNo")
        else:
            title = pick(it, "bidNtceNm")
            org = pick(it, "dminsttNm", "ntceInsttNm")
            amount = won(pick(it, "presmptPrce", "asignBdgtAmt", "bdgtAmt"))
            date1 = short_dt(pick(it, "bidNtceDt", "rgstDt"))
            date2 = short_dt(pick(it, "bidClseDt"))
            link = notice_link(it)
            no = f"{pick(it, 'bidNtceNo')}-{pick(it, 'bidNtceOrd', default='000')}"
        rows.append(
            "<tr>"
            f"<td style='{NOWRAP};text-align:center'>{html.escape(r['kind'])}</td>"
            f"<td><a href=\"{html.escape(str(link))}\">{html.escape(str(title))}</a>"
            f"<br><small style='color:#888'>{html.escape(str(no))}</small></td>"
            f"<td style='text-align:center'>{html.escape(str(org))}</td>"
            f"<td style='{NOWRAP};text-align:right'>{amount}</td>"
            f"<td style='{NOWRAP};text-align:center'>{date1}</td>"
            f"<td style='{NOWRAP};text-align:center'><b>{date2}</b></td>"
            f"<td><small>{html.escape(describe(r, dept))}</small></td>"
            "</tr>"
        )
    return "\n".join(rows)


def build_html(results: list[dict], now: dt.datetime, dept: str | None = None) -> str:
    th = "style='background:#f2f2f2;padding:6px;border:1px solid #ddd;white-space:nowrap'"
    title = f"[{dept}] " if dept else ""
    parts = [
        "<div style='font-family:Malgun Gothic,sans-serif;font-size:13px'>",
        f"<h3>{title}나라장터 새 공고 {len(results)}건 <small style='color:#888'>"
        f"({now:%Y-%m-%d %H:%M} 기준)</small></h3>",
    ]
    for section, date_label in (("입찰공고", "입찰마감"), ("사전규격", "의견마감")):
        sec = [r for r in results if r["section"] == section]
        if not sec:
            continue
        parts.append(f"<h4>{section} {len(sec)}건</h4>")
        parts.append(
            "<table style='border-collapse:collapse' border='1' cellpadding='6'>"
            f"<tr><th {th}>구분</th><th {th}>공고명</th><th {th}>수요기관</th>"
            f"<th {th}>금액</th><th {th}>게시일</th><th {th}>{date_label}</th>"
            f"<th {th}>비고</th></tr>"
            + build_rows(sec, dept) + "</table>"
        )
    parts.append(
        "<p style='color:#888;font-size:11px'>금액: 입찰공고는 추정가격(없으면 배정예산), "
        "사전규격은 배정예산. 참가자격은 반드시 공고문에서 다시 확인하세요.</p></div>"
    )
    return "\n".join(parts)


def recipients(dept: dict) -> list[str]:
    """부서 비밀값(예: MAIL_TO_PRODUCT)이 비어 있으면 기본 MAIL_TO로 보냅니다."""
    raw = os.environ.get(dept.get("mail_to_secret") or "MAIL_TO") or ""
    if not raw.strip():
        log(f"  ({dept['name']}: {dept.get('mail_to_secret')} 비어 있음 → MAIL_TO로 보냄)")
        raw = os.environ.get("MAIL_TO", "")
    return [a.strip() for a in raw.split(",") if a.strip()]


def send_mails(mails: list[tuple[list[str], str, str]]):
    """[(받는사람들, 제목, 본문HTML), ...] 을 한 번 로그인해서 모두 보냅니다."""
    user = os.environ["SMTP_USER"].strip()
    pw = "".join(os.environ["SMTP_PASSWORD"].split())  # 붙여넣기로 섞인 공백·줄바꿈 제거
    host = os.environ.get("SMTP_HOST") or "smtp.gmail.com"  # 빈 값이어도 기본값 사용
    port = int(os.environ.get("SMTP_PORT") or "465")

    ctx = ssl.create_default_context()
    if port == 465:
        s = smtplib.SMTP_SSL(host, port, context=ctx, timeout=30)
    else:
        s = smtplib.SMTP(host, port, timeout=30)
        s.starttls(context=ctx)
    with s:
        s.login(user, pw)
        for to, subject, body_html in mails:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = subject
            msg["From"] = user
            msg["To"] = ", ".join(to)
            msg.attach(MIMEText(body_html, "html", "utf-8"))
            s.sendmail(user, to, msg.as_string())


# ───────────────────────── 실행 ─────────────────────────

def query_window(seen: dict, cfg: dict, hours: float | None, now: dt.datetime):
    f = cfg["fetch"]
    if hours:
        start = now - dt.timedelta(hours=hours)
    elif seen.get("last_run"):
        start = dt.datetime.fromisoformat(seen["last_run"]) - dt.timedelta(
            minutes=f["overlap_minutes"]
        )
    else:
        start = now - dt.timedelta(hours=f["first_run_hours"])
    earliest = now - dt.timedelta(days=MAX_QUERY_DAYS) + dt.timedelta(minutes=5)
    return max(start, earliest), now


def run(args) -> int:
    cfg = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    key = os.environ.get("DATA_GO_KR_KEY")
    if not key:
        log("DATA_GO_KR_KEY 환경변수가 없습니다.")
        return 2

    now = dt.datetime.now(KST)
    seen = load_seen()
    start, end = query_window(seen, cfg, args.hours, now)
    window = {"inqryBgnDt": start.strftime("%Y%m%d%H%M"), "inqryEndDt": end.strftime("%Y%m%d%H%M")}
    log(f"조회기간 {start:%Y-%m-%d %H:%M} ~ {end:%Y-%m-%d %H:%M}")

    f = cfg["fetch"]
    api = Api(key, f["rows_per_page"], f["max_pages"], Path(args.dump) if args.dump else None)
    results: list[dict] = []
    new_keys: list[str] = []
    errors: list[str] = []
    ok_calls = 0
    today = now.strftime("%Y-%m-%d")

    def get(bases, op, params):
        nonlocal ok_calls
        try:
            rows = api.fetch(bases, op, params)
            ok_calls += 1
            return rows
        except Exception as e:  # 하나가 실패해도 나머지는 계속
            errors.append(f"{op}: {e}")
            log(f"  ! {op} 실패: {e}")
            return None

    # ── 입찰공고 ──
    enabled = {
        "공사": cfg["construction"]["enabled"],
        "용역": cfg["service"]["enabled"],
        "물품": cfg["goods"]["enabled"],
    }
    notices: dict[str, list[dict]] = {}
    for kind, op in BID_OPS.items():
        if enabled[kind]:
            rows = get(BID_BASES, op, {"inqryDiv": 1, **window})
            notices[kind] = rows or []
            log(f"{kind} 공고 {len(notices[kind])}건")
            if kind == "공사" and rows:  # 지역 관련 필드 확인용
                rgn = sorted({k for r in rows for k, v in r.items() if "gn" in k.lower() and v})
                log(f"  공사 지역 관련 필드: {', '.join(rgn) or '없음'}")

    # 같은 공고번호의 차수(정정공고)가 여러 개 오면 마지막 차수만 남깁니다.
    for kind, rows in notices.items():
        latest: dict[str, dict] = {}
        for it in rows:
            no, ord_ = bid_key(it)
            if no not in latest or ord_ > bid_key(latest[no])[1]:
                latest[no] = it
        notices[kind] = list(latest.values())

    # 테스트 발송이면 이미 보낸 공고도 다시 봅니다.
    known = {} if args.test_dept else seen["items"]
    fresh = {
        kind: [it for it in rows if f"bid:{'-'.join(bid_key(it))}" not in known]
        for kind, rows in notices.items()
    }
    if any(fresh.values()):
        lic_rows = get(BID_BASES, LICENSE_OP, {"inqryDiv": 1, **window}) or []
        rgn_rows = get(BID_BASES, REGION_OP, {"inqryDiv": 1, **window}) or []
        licenses = group_by_notice(lic_rows, ("lcnsLmtNm", "permsnIndstrytyList"))
        regions = group_by_notice(rgn_rows, ("prtcptPsblRgnNm",))
        log(f"면허제한 {len(lic_rows)}행, 참가가능지역 {len(rgn_rows)}행")
    else:
        licenses, regions = {}, {}

    for kind, rows in fresh.items():
        for it in rows:
            k = f"bid:{'-'.join(bid_key(it))}"
            ok, note, depts = filter_bid(kind, it, cfg, licenses, regions)
            if args.verbose:
                log(f"  [{'O' if ok else 'x'}] {kind} {pick(it, 'bidNtceNm')[:50]} ← {note} {depts or ''}")
            if ok:
                results.append({"section": "입찰공고", "kind": kind, "item": it, "note": note,
                                "depts": depts, "key": k})
            else:
                new_keys.append(k)

    # ── 사전규격 ──
    pc = cfg["pre_spec"]
    if pc["enabled"]:
        for kind, op in PRE_OPS.items():
            flag = {"공사": "construction", "용역": "service", "물품": "goods"}[kind]
            if not pc.get(flag):
                continue
            rows = get(PRE_BASES, op, {"inqryDiv": 1, **window}) or []
            log(f"사전규격 {kind} {len(rows)}건")
            for it in rows:
                k = f"pre:{pick(it, 'bfSpecRgstNo')}"
                if k in known:
                    continue
                ok, note, depts = filter_pre(kind, it, cfg)
                if args.verbose:
                    log(f"  [{'O' if ok else 'x'}] 사전 {kind} {str(pick(it, 'prdctClsfcNoNm'))[:50]} ← {note} {depts or ''}")
                if ok:
                    results.append({"section": "사전규격", "kind": kind, "item": it, "note": note,
                                    "depts": depts, "key": k})
                else:
                    new_keys.append(k)

    # 같은 공고가 두 번 잡히지 않게 정리
    uniq, dedup = set(), []
    for r in results:
        if r["key"] not in uniq:
            uniq.add(r["key"])
            dedup.append(r)
    results = dedup

    log(f"API 호출 {api.calls}회 / 조건에 맞는 새 공고 {len(results)}건")
    for r in results:
        title = pick(r["item"], "bidNtceNm", "prdctClsfcNoNm")
        log(f"  - [{r['section']}·{r['kind']}] {title}  ({describe(r)})")

    if ok_calls == 0:
        log("모든 API 호출이 실패했습니다. 인증키·서비스 주소를 확인하세요.")
        for e in errors:
            log("  " + e)
        return 1

    if args.dry_run:
        log("(dry-run: 메일 발송·기록 저장 안 함)")
        return 0

    mails = []
    for d in cfg["departments"]:
        if args.test_dept and d["name"] != args.test_dept:
            continue
        mine = [r for r in results if d["name"] in r["depts"]]
        if not mine:
            continue
        subject = f"[나라장터·{d['name']}] 새 공고 {len(mine)}건 ({now:%m/%d %H:%M})"
        if args.test_dept:
            subject = "[테스트] " + subject
        to = recipients(d)
        if getattr(args, "test_to_me", False):
            # 부서 대신 기본 주소(MAIL_TO)로 미리보기 발송
            to = recipients({"mail_to_secret": "MAIL_TO"})
            subject = subject.replace("[테스트] ", "[테스트·미리보기] ")
        mails.append((to, subject, build_html(mine, now, d["name"])))
        log(f"{d['name']} 메일: {len(mine)}건")
    if mails:
        send_mails(mails)
        log(f"메일 발송 완료 ({len(mails)}통)")
    elif args.test_dept:
        log(f"테스트: {args.test_dept} 부서에 맞는 공고가 없어 메일을 보내지 않았습니다.")

    if args.test_dept:
        log("(테스트 발송: 보낸 공고 기록은 저장하지 않음)")
        return 0

    for k in new_keys + [r["key"] for r in results]:
        seen["items"][k] = today
    seen["last_run"] = now.isoformat(timespec="minutes")
    save_seen(seen)
    return 0


def main():
    p = argparse.ArgumentParser(description="나라장터 공고 알림")
    p.add_argument("--dry-run", action="store_true", help="메일·기록 없이 결과만 출력")
    p.add_argument("--dump", metavar="DIR", help="API 원본 응답 저장 폴더")
    p.add_argument("--hours", type=float, help="최근 몇 시간을 조회할지 (기본: 지난 실행 이후)")
    p.add_argument("-v", "--verbose", action="store_true", help="공고마다 통과/탈락 이유 출력")
    p.add_argument("--test-dept", metavar="부서", help="테스트 발송: 이 부서에만, 이미 보낸 공고 포함, 기록 저장 안 함")
    p.add_argument("--test-to-me", action="store_true", help="--test-dept와 함께: 그 부서 메일을 기본 주소(MAIL_TO)로 보냄")
    sys.exit(run(p.parse_args()))


if __name__ == "__main__":
    main()
