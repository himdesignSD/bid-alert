"""가짜 공고 데이터로 필터·메일 화면을 확인하는 테스트.  실행: python test_filter.py"""

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import bid_alert as ba

N = lambda no, name, price="", ord_="000", **kw: {  # noqa: E731
    "bidNtceNo": no, "bidNtceOrd": ord_, "bidNtceNm": name, "presmptPrce": price,
    "dminsttNm": "테스트기관", "bidNtceDt": "2026-12-04 10:00:00",
    "bidClseDt": "2026-12-15 10:00:00", "bidNtceDtlUrl": f"https://example.test/{no}", **kw,
}

FAKE = {
    "getBidPblancListInfoCnstwk02": [
        N("C1", "○○청사 사무실 인테리어 공사", "300000000"),          # 통과
        N("C2", "○○센터 리모델링 공사", "900000000"),                 # 금액 초과
        N("C3", "○○도로 포장 공사", "100000000"),                      # 제외어
        N("C4", "○○학교 전기설비 공사", "100000000"),                  # 면허 불일치(전기공사업)
        N("C5", "○○ 부산 지사 실내 개선공사", "200000000"),           # 지역제한(부산)
    ],
    "getBidPblancListInfoServc02": [
        N("S1", "2027 홍보관 전시 콘텐츠 제작 용역", "800000000"),     # 통과 (금액 무제한)
        N("S2", "청사 청소 용역", "50000000"),                          # 제외어
        N("S3", "정보시스템 유지관리", "50000000", pubPrcrmntClsfcNo="82141502"),  # 품목번호 통과
        N("S4", "급여 관리 시스템 구축", "50000000"),                   # 키워드 없음
    ],
    "getBidPblancListInfoThng02": [
        N("G1", "청사 안내 사인 구매", "30000000", dtilPrdctClsfcNoNm="간판"),  # 통과
        N("G2", "사무용 의자 구매", "30000000", dtilPrdctClsfcNoNm="의자"),     # 탈락
    ],
    "getBidPblancListInfoLicenseLimit02": [
        {"bidNtceNo": "C1", "bidNtceOrd": "000", "lcnsLmtNm": "실내건축공사업/4993"},
        {"bidNtceNo": "C2", "bidNtceOrd": "000", "lcnsLmtNm": "실내건축공사업/4993"},
        {"bidNtceNo": "C4", "bidNtceOrd": "000", "lcnsLmtNm": "전기공사업/0036"},
        {"bidNtceNo": "C5", "bidNtceOrd": "000", "lcnsLmtNm": "실내건축공사업/4993"},
    ],
    "getBidPblancListInfoPrtcptPsblRgn02": [
        {"bidNtceNo": "C5", "bidNtceOrd": "000", "prtcptPsblRgnNm": "부산광역시"},
        {"bidNtceNo": "S1", "bidNtceOrd": "000", "prtcptPsblRgnNm": "서울특별시"},
    ],
    "getPublicPrcureThngInfoServc": [
        {"bfSpecRgstNo": "P1", "prdctClsfcNoNm": "박물관 전시 리뉴얼 디자인 용역",
         "asignBdgtAmt": "450000000", "rlDminsttNm": "○○박물관", "opninRgstClseDt": "2026-12-10 18:00"},
        {"bfSpecRgstNo": "P2", "prdctClsfcNoNm": "경비 용역", "asignBdgtAmt": "100000000"},
    ],
    "getPublicPrcureThngInfoCnstwk": [],
    "getPublicPrcureThngInfoThng": [],
}

EXPECT_PASS = {"bid:C1-000", "bid:S1-000", "bid:S3-000", "bid:G1-000", "pre:P1"}


def main():
    captured = {}
    ba.Api.fetch = lambda self, bases, op, params: FAKE[op]
    ba.send_mail = lambda subject, body: captured.update(subject=subject, body=body)
    ba.SEEN_PATH = Path(__file__).with_name("_test_seen.json")
    ba.SEEN_PATH.unlink(missing_ok=True)
    os.environ.setdefault("DATA_GO_KR_KEY", "test")

    args = SimpleNamespace(dry_run=False, dump=None, hours=None, verbose=True)
    assert ba.run(args) == 0

    import json
    seen = json.loads(ba.SEEN_PATH.read_text(encoding="utf-8"))
    body = captured["body"]
    got = {k for k in EXPECT_PASS if k.split(":")[1].split("-")[0] in body}
    assert got == EXPECT_PASS, f"통과해야 할 공고 누락: {EXPECT_PASS - got}"
    for bad in ("C2", "C3", "C4", "C5", "S2", "S4", "G2", "P2"):
        assert f"example.test/{bad}\"" not in body and f">{bad}<" not in body, f"{bad}가 메일에 들어감"
    assert len(seen["items"]) == 13, len(seen["items"])

    # 두 번째 실행: 이미 본 공고라 메일이 나가지 않아야 함
    captured.clear()
    assert ba.run(args) == 0
    assert not captured, "같은 공고로 메일이 다시 나감"

    out = Path(__file__).with_name("_test_mail.html")
    out.write_text(body, encoding="utf-8")
    ba.SEEN_PATH.unlink()
    print(f"\n모든 테스트 통과. 메일 미리보기: {out.name}")


if __name__ == "__main__":
    sys.exit(main())
