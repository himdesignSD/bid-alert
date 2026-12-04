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
    s = str(v or "").strip()
    return s[:16] if s else "-"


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


def filter_bid(kind: str, item: dict, cfg: dict, licenses: dict, regions: dict):
    """조건에 맞으면 (True, 비고) / 아니면 (False, 이유)"""
    name = str(pick(item, "bidNtceNm"))
    key = bid_key(item)

    bad = contains_any(name, cfg["exclude_keywords"])
    if bad:
        return False, f"제외어 '{bad}'"

    ok, region_note = region_ok(key, regions, cfg["region"]["allowed"])
    if not ok:
        return False, region_note

    notes = [region_note] if region_note else []
    amount = to_int(pick(item, "presmptPrce", "asignBdgtAmt", "bdgtAmt"))

    if kind == "공사":
        c = cfg["construction"]
        lic = licenses.get(key)
        if lic:
            joined = ", ".join(lic)
            if not contains_any(joined, c["licenses"]):
                return False, f"면허 불일치: {joined[:60]}"
            notes.append(f"면허: {joined[:60]}")
        else:
            if not c.get("use_keywords_when_no_license"):
                return False, "면허정보 없음"
            hit = contains_any(name, cfg["include_keywords"])
            if not hit:
                return False, "면허정보 없음 + 키워드 없음"
            notes.append(f"면허정보 없음·키워드 '{hit}'")
        limit = c.get("max_amount")
    elif kind == "용역":
        hit = contains_any(name, cfg["include_keywords"])
        code = item_code_hit(item, cfg.get("item_codes"))
        if not (hit or code):
            return False, "키워드 없음"
        notes.append(f"품목 {code}" if code else f"키워드 '{hit}'")
        limit = cfg["service"].get("max_amount")
    else:  # 물품
        prod = str(pick(item, "dtilPrdctClsfcNoNm", "prdctClsfcNoNm", "dtilPrdctClsfcNm"))
        hit = contains_any(prod + " " + name, cfg["goods"]["keywords"])
        code = item_code_hit(item, cfg.get("item_codes"))
        if not (hit or code):
            return False, "간판·안내판 아님"
        notes.append(f"품목 {code}" if code else f"'{hit}'")
        limit = cfg["goods"].get("max_amount")

    if limit and amount and amount > limit:
        return False, f"금액 초과 {won(amount)}"
    if amount is None:
        notes.append("금액 미기재")
    return True, " / ".join(notes)


def filter_pre(kind: str, item: dict, cfg: dict):
    name = str(pick(item, "prdctClsfcNoNm", "bsnsNm", "bidNtceNm"))
    bad = contains_any(name, cfg["exclude_keywords"])
    if bad:
        return False, f"제외어 '{bad}'"
    words = cfg["goods"]["keywords"] if kind == "물품" else cfg["include_keywords"]
    hit = contains_any(name, words)
    code = item_code_hit(item, cfg.get("item_codes"))
    if not (hit or code):
        return False, "키워드 없음"
    amount = to_int(pick(item, "asignBdgtAmt"))
    if kind == "공사":
        limit = cfg["construction"].get("max_amount")
        if limit and amount and amount > limit:
            return False, f"금액 초과 {won(amount)}"
    return True, f"품목 {code}" if code else f"키워드 '{hit}'"


# ───────────────────────── 메일 ─────────────────────────

def notice_link(item: dict) -> str:
    url = pick(item, "bidNtceDtlUrl", "bidNtceUrl")
    return url or "https://www.g2b.go.kr"


def build_rows(results: list[dict]) -> str:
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
            f"<td>{html.escape(r['kind'])}</td>"
            f"<td><a href=\"{html.escape(str(link))}\">{html.escape(str(title))}</a>"
            f"<br><small style='color:#888'>{html.escape(str(no))}</small></td>"
            f"<td>{html.escape(str(org))}</td>"
            f"<td style='text-align:right'>{amount}</td>"
            f"<td>{date1}</td><td><b>{date2}</b></td>"
            f"<td><small>{html.escape(r['note'])}</small></td>"
            "</tr>"
        )
    return "\n".join(rows)


def build_html(results: list[dict], now: dt.datetime) -> str:
    th = "style='background:#f2f2f2;padding:6px;border:1px solid #ddd'"
    parts = [
        "<div style='font-family:Malgun Gothic,sans-serif;font-size:13px'>",
        f"<h3>나라장터 새 공고 {len(results)}건 <small style='color:#888'>"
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
            + build_rows(sec) + "</table>"
        )
    parts.append(
        "<p style='color:#888;font-size:11px'>금액: 입찰공고는 추정가격(없으면 배정예산), "
        "사전규격은 배정예산. 참가자격은 반드시 공고문에서 다시 확인하세요.</p></div>"
    )
    return "\n".join(parts)


def send_mail(subject: str, body_html: str):
    user = os.environ["SMTP_USER"].strip()
    pw = "".join(os.environ["SMTP_PASSWORD"].split())
    to = [a.strip() for a in os.environ["MAIL_TO"].split(",") if a.strip()]
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "465"))
    print("메일 계정 확인:", user.split("@")[-1] if "@" in user else "주소에 @ 없음", "/ 비밀번호", len(pw), "자", "영문만" if pw.isalpha() else "영문 외 문자 포함")

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = user
    msg["To"] = ", ".join(to)
    msg.attach(MIMEText(body_html, "html", "utf-8"))

    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=ctx, timeout=30) as s:
            s.login(user, pw)
            s.sendmail(user, to, msg.as_string())
    else:
        with smtplib.SMTP(host, port, timeout=30) as s:
            s.starttls(context=ctx)
            s.login(user, pw)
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

    # 같은 공고번호의 차수(정정공고)가 여러 개 오면 마지막 차수만 남깁니다.
    for kind, rows in notices.items():
        latest: dict[str, dict] = {}
        for it in rows:
            no, ord_ = bid_key(it)
            if no not in latest or ord_ > bid_key(latest[no])[1]:
                latest[no] = it
        notices[kind] = list(latest.values())

    fresh = {
        kind: [it for it in rows if f"bid:{'-'.join(bid_key(it))}" not in seen["items"]]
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
            ok, note = filter_bid(kind, it, cfg, licenses, regions)
            if args.verbose:
                log(f"  [{'O' if ok else 'x'}] {kind} {pick(it, 'bidNtceNm')[:50]} ← {note}")
            if ok:
                results.append({"section": "입찰공고", "kind": kind, "item": it, "note": note, "key": k})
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
                if k in seen["items"]:
                    continue
                ok, note = filter_pre(kind, it, cfg)
                if args.verbose:
                    log(f"  [{'O' if ok else 'x'}] 사전 {kind} {str(pick(it, 'prdctClsfcNoNm'))[:50]} ← {note}")
                if ok:
                    results.append({"section": "사전규격", "kind": kind, "item": it, "note": note, "key": k})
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
        log(f"  - [{r['section']}·{r['kind']}] {title}  ({r['note']})")

    if ok_calls == 0:
        log("모든 API 호출이 실패했습니다. 인증키·서비스 주소를 확인하세요.")
        for e in errors:
            log("  " + e)
        return 1

    if args.dry_run:
        log("(dry-run: 메일 발송·기록 저장 안 함)")
        return 0

    if results:
        subject = f"[나라장터] 새 공고 {len(results)}건 ({now:%m/%d %H:%M})"
        send_mail(subject, build_html(results, now))
        log("메일 발송 완료")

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
    sys.exit(run(p.parse_args()))


if __name__ == "__main__":
    main()
