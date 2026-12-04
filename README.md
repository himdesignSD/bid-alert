# 나라장터 공고 알림 (힘디자인)

나라장터에 회사 조건에 맞는 공고가 올라오면 이메일로 알려줍니다.
GitHub Actions가 **평일 08·10·12·14·16·18시**에 자동으로 돌기 때문에 PC를 켜 둘 필요가 없습니다.
조건에 맞는 새 공고가 있을 때만 메일이 갑니다.

## 무엇을 거르나요?

| 종류 | 조건 |
|---|---|
| 공사 | 면허제한에 **실내건축공사업** 포함, 추정가격 **5억 이하** (임시값) |
| 용역 | 공고명에 관심 키워드가 있거나, 직접생산 품목번호와 일치 |
| 물품 | 간판·안내판 품목만 |
| 사전규격 | 공사·용역·물품, 위와 같은 키워드 |
| 공통 | 제외 키워드가 있으면 탈락 / 지역제한 공고는 서울 포함일 때만 |

조건은 [config.yaml](config.yaml)에서 고칩니다. (시공능력평가액 확인 후 `max_amount` 수정)

---

## 처음 설정하기 (약 30분)

### 1. 공공데이터포털 인증키 받기
1. [data.go.kr](https://www.data.go.kr) 회원가입 후 로그인
2. 아래 두 API를 검색해서 **활용신청** (개발계정은 보통 바로 승인)
   - `조달청_나라장터 입찰공고정보서비스`
   - `조달청_나라장터 사전규격정보서비스`
3. 마이페이지 → 개발계정 → **일반 인증키(Decoding)** 복사

### 2. 보내는 메일 준비 (Gmail 예시)
1. Google 계정 → 보안 → **2단계 인증** 켜기
2. Google 계정 → 보안 → **앱 비밀번호** 만들기 → 16자리 비밀번호 복사
   - 회사 메일(네이버웍스, 다음 등)을 쓰려면 아래 `SMTP_HOST`, `SMTP_PORT`도 넣으세요.

### 3. GitHub 저장소 만들기
1. [github.com](https://github.com) 가입 → 오른쪽 위 **+ → New repository**
2. 이름: `bid-alert`, **Private(비공개)** 선택 → Create
3. **uploading an existing file** 클릭 → 이 `bid-alert` 폴더 안의 파일을 **전부** 끌어다 놓기
   - `.github` 폴더가 숨김 폴더라 안 보이면, 탐색기 → 보기 → 숨긴 항목 체크
   - ⚠️ 상위 폴더의 사업자등록증·통장사본 등은 올리지 마세요. `bid-alert` 폴더 안의 것만 올립니다.
4. Commit changes

### 4. 비밀값 넣기
저장소 → **Settings → Secrets and variables → Actions → New repository secret**

| 이름 | 값 |
|---|---|
| `DATA_GO_KR_KEY` | 1번의 인증키 |
| `SMTP_USER` | 보내는 메일 주소 |
| `SMTP_PASSWORD` | 2번의 앱 비밀번호 |
| `MAIL_TO` | 받는 사람 (여러 명은 `a@x.com,b@x.com`) |
| `SMTP_HOST` | (Gmail이 아니면) 예: `smtp.worksmobile.com` |
| `SMTP_PORT` | (Gmail이 아니면) 예: `465` 또는 `587` |

### 5. 첫 실행
저장소 → **Actions** 탭 → `나라장터 공고 알림` → **Run workflow**
- 초록 체크: 성공 (조건에 맞는 공고가 있으면 메일 도착)
- 빨간 X: 클릭해서 로그 확인 (인증키 오류, 메일 로그인 오류 등)

실패하면 GitHub가 계정 메일로 알려줍니다.

---

## 자주 바꾸는 것

- **키워드 추가/삭제**: `config.yaml`의 `include_keywords`, `exclude_keywords`
- **공사 금액 상한**: `construction.max_amount` (원 단위, 예: 5억 = `500000000`)
- **알림 시간**: `.github/workflows/bid-alert.yml`의 `cron` (UTC 기준, 한국시간 −9시간)

GitHub 웹에서 파일을 열고 연필 아이콘으로 바로 고치면 다음 실행부터 반영됩니다.

## PC에서 직접 돌려보기 (선택)

```powershell
pip install -r requirements.txt
$env:DATA_GO_KR_KEY="인증키"
python bid_alert.py --dry-run --hours 48 -v
```
`--dry-run`은 메일을 보내지 않고 결과와 통과/탈락 이유만 보여줍니다.
`--dump raw`를 붙이면 API 원본 응답이 `raw/` 폴더에 저장됩니다.

## 알아둘 점
- 공공데이터포털 API는 한 번에 최대 **7일**까지만 조회됩니다. 1주일 넘게 멈춰 있었다면 그 사이 공고는 일부 빠질 수 있습니다.
- 개발계정 인증키는 하루 호출 수 제한이 있습니다. 현재 설정은 하루 약 50~100회 수준입니다.
- 정정공고(차수 변경)는 새 공고로 보고 다시 알립니다.
- 참가자격 판단은 보조용입니다. 입찰 전에는 반드시 공고문을 확인하세요.
