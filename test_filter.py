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
        N("C2", "○○센터 리모델링 공사", "1500000000"),                # 금액 초과 (상한 13.58억)
        N("C6", "○○청사 안내 사인물 설치공사", "100000000"),          # 면허 일치 + '사인' → 인테리어·그래픽 둘 다
        N("C7", "대구○○초 실내건축공사", "100000000", cnstrtsiteRgnNm="대구광역시"),  # 지역정보 없음 + 현장 대구 → 탈락
        N("C8", "서울○○초 실내건축공사", "100000000", cnstrtsiteRgnNm="서울특별시 강남구"),  # 현장 서울 → 통과
        N("C3", "○○도로 포장 공사", "100000000"),                      # 제외어
        N("C4", "○○학교 전기설비 공사", "100000000"),                  # 면허 불일치(전기공사업)
        N("C5", "○○ 부산 지사 실내 개선공사", "200000000"),           # 지역제한(부산)
    ],
    "getBidPblancListInfoServc02": [
        N("S1", "2027 홍보관 전시 콘텐츠 제작 용역", "800000000"),     # 통과 (금액 무제한)
        N("S2", "청사 청소 용역", "50000000"),                          # 제외어
        N("S3", "정보시스템 유지관리", "50000000", pubPrcrmntClsfcNo="82141502"),  # 품목번호 통과
        N("S4", "급여 관리 시스템 구축", "50000000"),                   # 키워드 없음
        N("S5", "○○연구원 홍보 영상 제작 용역", "50000000"),            # 업종 불일치(방송영상독립제작사)
        N("S6", "○○ 홍보 동영상 제작", "50000000"),                     # 업종 일치(디자인)
        N("S7", "무인민원발급기 유지보수 용역", "50000000"),             # 제품팀 제외어 → 아무 부서도 안 받음
        N("S8", "전시 부스 유지관리 용역", "50000000"),                  # 제품팀만 빠지고 인테리어는 받음
        N("S9", "시청 행사 홍보물 제작", "50000000"),                    # 그래픽디자인
        N("S10", "○○ 시행사 선정 검사인력 용역", "50000000"),           # '행사'·'사인' 오탐 → 탈락
    ],
    "getBidPblancListInfoThng02": [
        N("G1", "청사 안내 사인 구매", "30000000", dtilPrdctClsfcNoNm="간판"),  # 통과
        N("G2", "사무용 의자 구매", "30000000", dtilPrdctClsfcNoNm="의자"),     # 탈락
        N("G3", "민원실 무인 키오스크 구매", "40000000", dtilPrdctClsfcNoNm="키오스크"),  # 제품
        N("G4", "○○센터 전기설비 자재 구매", "40000000", dtilPrdctClsfcNoNm="부스덕트"),  # 물품명 제외어
        N("G5", "○○청사 방음부스 및 펌프 구매", "40000000", dtilPrdctClsfcNoNm="급수펌프"),  # 물품명 제외어
    ],
    "getBidPblancListInfoLicenseLimit02": [
        {"bidNtceNo": "C1", "bidNtceOrd": "000", "lcnsLmtNm": "실내건축공사업/4993"},
        {"bidNtceNo": "C2", "bidNtceOrd": "000", "lcnsLmtNm": "실내건축공사업/4993"},
        {"bidNtceNo": "C4", "bidNtceOrd": "000", "lcnsLmtNm": "전기공사업/0036"},
        {"bidNtceNo": "C5", "bidNtceOrd": "000", "lcnsLmtNm": "실내건축공사업/4993"},
        {"bidNtceNo": "C6", "bidNtceOrd": "000", "lcnsLmtNm": "실내건축공사업/4993"},
        {"bidNtceNo": "S5", "bidNtceOrd": "000", "lcnsLmtNm": "방송영상독립제작사/3230"},
        {"bidNtceNo": "S5", "bidNtceOrd": "000", "lcnsLmtNm": "비디오물제작업/3244"},
        {"bidNtceNo": "S6", "bidNtceOrd": "000", "lcnsLmtNm": "산업디자인전문회사(시각디자인)/4441"},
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

# 부서별로 메일에 들어가야 할 공고 (겹치는 공고는 양쪽 모두)
EXPECT = {
    "인테리어": {"C1", "C6", "C8", "S1", "S8", "P1"},
    "제품": {"G3"},
    "그래픽디자인": {"C6", "S3", "S6", "S9", "G1"},  # S1('콘텐츠')·P1('디자인')은 키워드를 좁혀서 빠짐
}
ALL_IDS = ("C1", "C2", "C3", "C4", "C5", "C6", "C7", "C8", "S1", "S2", "S3", "S4", "S5", "S6", "S7", "S8", "S9", "S10",
           "G1", "G2", "G3", "G4", "G5", "P1", "P2")


def ids_in(body: str) -> set[str]:
    return {i for i in ALL_IDS if f"example.test/{i}\"" in body or f">{i}<" in body or f">{i}-000<" in body}


def main():
    sent = []
    # 실제 설정에서 꺼 둔 부서도 테스트에서는 모두 켭니다.
    import yaml
    cfg = yaml.safe_load(ba.CONFIG_PATH.read_text(encoding="utf-8"))
    for d in cfg["departments"]:
        d["enabled"] = True
    ba.CONFIG_PATH = Path(__file__).with_name("_test_config.yaml")
    ba.CONFIG_PATH.write_text(yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")
    assert ba.short_dt("2026-12-15 10:00:00") == "12/15" and ba.short_dt("202604201000") == "4/20"

    ba.Api.fetch = lambda self, bases, op, params: FAKE[op]
    ba.send_mails = lambda mails: sent.extend(mails)
    ba.SEEN_PATH = Path(__file__).with_name("_test_seen.json")
    ba.SEEN_PATH.unlink(missing_ok=True)
    os.environ.setdefault("DATA_GO_KR_KEY", "test")
    os.environ["MAIL_TO"] = "me@example.test"
    os.environ["MAIL_TO_PRODUCT"] = "product@example.test"
    os.environ.pop("MAIL_TO_GRAPHIC", None)  # 비어 있으면 MAIL_TO로 가야 함

    args = SimpleNamespace(dry_run=False, dump=None, hours=None, verbose=True, test_dept=None)
    assert ba.run(args) == 0

    import json
    seen = json.loads(ba.SEEN_PATH.read_text(encoding="utf-8"))
    by_dept = {}
    for to, subject, body in sent:
        dept = subject.split("·")[1].split("]")[0]
        by_dept[dept] = (to, body)
    assert set(by_dept) == set(EXPECT), by_dept.keys()
    for dept, want in EXPECT.items():
        got = ids_in(by_dept[dept][1])
        assert got == want, f"{dept}: 기대 {sorted(want)} / 실제 {sorted(got)}"
    assert by_dept["제품"][0] == ["product@example.test"]
    assert by_dept["인테리어"][0] == ["me@example.test"]
    assert by_dept["그래픽디자인"][0] == ["me@example.test"], "빈 비밀값 → MAIL_TO 대체 실패"
    assert "같이 받는 부서: 그래픽디자인" in by_dept["인테리어"][1]
    assert len(seen["items"]) == 25, len(seen["items"])

    # 두 번째 실행: 이미 본 공고라 메일이 나가지 않아야 함
    sent.clear()
    assert ba.run(args) == 0
    assert not sent, "같은 공고로 메일이 다시 나감"

    # 테스트 발송: 이미 본 공고라도 제품 부서에만 다시 보내고, 기록은 그대로
    before = ba.SEEN_PATH.read_text(encoding="utf-8")
    assert ba.run(SimpleNamespace(**{**vars(args), "test_dept": "제품"})) == 0
    assert len(sent) == 1 and sent[0][1].startswith("[테스트] [나라장터·제품]"), sent
    assert sent[0][0] == ["product@example.test"]
    assert ba.SEEN_PATH.read_text(encoding="utf-8") == before, "테스트 발송이 기록을 바꿈"

    # 미리보기 발송: 그래픽디자인 메일을 기본 주소(본인)로
    sent.clear()
    os.environ["MAIL_TO_GRAPHIC"] = "graphic@example.test"
    assert ba.run(SimpleNamespace(**{**vars(args), "test_dept": "그래픽디자인", "test_to_me": True})) == 0
    os.environ.pop("MAIL_TO_GRAPHIC")
    assert len(sent) == 1 and sent[0][0] == ["me@example.test"], sent
    assert sent[0][1].startswith("[테스트·미리보기] [나라장터·그래픽디자인]"), sent[0][1]
    assert ba.SEEN_PATH.read_text(encoding="utf-8") == before

    for dept, (_, body) in by_dept.items():
        Path(__file__).with_name(f"_test_mail_{dept}.html").write_text(body, encoding="utf-8")
    ba.SEEN_PATH.unlink()
    ba.CONFIG_PATH.unlink()
    print("\n모든 테스트 통과. 메일 미리보기: _test_mail_<부서>.html")


if __name__ == "__main__":
    sys.exit(main())
