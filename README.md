# stock-forensic-brief (관심종목 AI 포렌식 심층 분석 프로그램)

관심 있는 국내 상장사의 **OpenDART 재무제표·분기보고서 주석**, **주가·차트 기술적 지표**, **외국인·기관·개인 수급**, **최신 공시·뉴스**를 파이썬이 자동으로 수집·계산하고, AI(Gemini)가 보수적 회계사·애널리스트 관점에서 교차 분석한 심층 리포트(`.md`, `.html`)와 **종합 비교 대시보드(`output/index.html`)**를 무료로 만들어 주는 프로그램입니다.

> 🌐 **웹 대시보드 (GitHub Pages)**: https://agger2121.github.io/stock-forensic-brief/  
> *(매주 금요일 한국 장 마감 후 GitHub Actions가 모든 관심종목을 자동 분석·배포하고 텔레그램으로 요약 알림을 발송합니다.)*

---

## 1. 가장 많이 쓰는 실행 명령어

터미널(PowerShell)에서 프로젝트 폴더(`stock-forensic-brief`)로 이동한 뒤 아래 명령어를 입력합니다.
*(명령어 앞의 `.venv\Scripts\python.exe`는 이 프로젝트 전용 파이썬 가상환경을 사용해 실행한다는 뜻입니다.)*

```powershell
# 1) 모든 관심종목 일괄 분석 + 종합 대시보드(output/index.html) 자동 생성 (추천!)
.venv\Scripts\python.exe main.py --all

# 2) 모든 관심종목 데이터 수치만 빠르게 검증 (AI 호출 없음)
.venv\Scripts\python.exe main.py --all --only-data

# 3) 특정 1개 종목만 단독 분석 (예: 실리콘투 257720 / 삼성전자 005930 / 파마리서치 214450)
.venv\Scripts\python.exe main.py 257720

# 4) 캐시 무시하고 OpenDART 원본·시세 새로 수집
.venv\Scripts\python.exe main.py 257720 --refresh

# 5) 이미 분석된 데이터로 종합 대시보드(output/index.html)만 1초 만에 다시 생성
.venv\Scripts\python.exe modules\dashboard_builder.py

# 6) 텔레그램 주간 요약 알림 테스트 (--dry-run 붙이면 전송 없이 미리보기만 출력)
.venv\Scripts\python.exe modules\telegram_notifier.py --dry-run
```

---

## 2. 완성된 대시보드 & 리포트 열어보는 법

실행이 끝나면 **`output/`** 폴더에 아래 파일들이 자동으로 생성됩니다.
- **`index.html`** *(종합 비교 대시보드 — 가장 추천!)*: 윈도우 탐색기에서 **더블클릭**하면 모든 관심종목의 **4대 축 신호등(펀더멘털·재무·차트·수급)**과 **핵심 지표(PER, ROE, OPM, RSI, 최근 5일 외국인 수급)**를 한 표로 비교하고, **`리포트 보기 →`** 버튼으로 개별 심층 리포트와 자유롭게 오갈 수 있습니다.
- **`종목코드_종목명_날짜.html`**: 신호등 배지와 반응형 표, 상단 **`← 종합 대시보드로 돌아가기`** 버튼이 포함된 단독 실행 리포트입니다. (`Ctrl + P`로 깔끔한 PDF 저장 가능!)
- **`종목코드_종목명_날짜.md`**: 텍스트 기반 마크다운 원본 파일입니다. (노션·옵시디언 보관용)

---

## 3. 내 관심종목 새로 추가하는 법 (코드 수정 불필요!)

새로운 종목을 추가할 때는 파이썬 코드를 건드리지 말고 **[config/watchlist.json](config/watchlist.json)** 파일만 열어 아래 형식대로 1블록을 추가하면 됩니다.

```json
{
  "ticker": "000660",
  "name": "SK하이닉스",
  "market": "KOSPI",
  "yf_symbol": "000660.KS",
  "industry": "semiconductor_mfg",
  "search_query": "SK하이닉스",
  "include_lease_in_debt": true,
  "enabled": true,
  "memo": "메모리 반도체 관심종목"
}
```

### 입력할 때 꼭 확인할 3가지
1. **`yf_symbol` (야후 파이낸스 종목 기호)**:
   - 코스피(KOSPI): 종목코드 뒤에 **`.KS`** (예: `005930.KS`)
   - 코스닥(KOSDAQ): 종목코드 뒤에 **`.KQ`** (예: `257720.KQ`, `214450.KQ`)
2. **`industry` (업종 태그 — 4대 핵심 업종 규칙 탑재)**:
   - `distribution_export`: 글로벌 유통·수출·소비재 (예: 실리콘투)
   - `semiconductor_mfg`: 반도체·첨단 제조 (예: 삼성전자, SK하이닉스)
   - `bio_healthcare`: 바이오·헬스케어·에스테틱 (예: 파마리서치)
   - `construction_plant`: 건설·플랜트 (미청구공사·PF 우발채무·충당부채 집중 점검)
3. **`enabled`**: `true`로 두면 `--all` 일괄 실행에 포함되고, `false`로 바꾸면 목록은 유지한 채 일시 제외됩니다.

---

## 4. 주간 자동화 (GitHub Actions · GitHub Pages · 텔레그램 알림)

[.github/workflows/weekly_report.yml](.github/workflows/weekly_report.yml)을 통해 매주 금요일 한국 시간 **오후 5시 30분**(장 마감·수급 확정 후)에 아래 작업이 완전 자동으로 실행됩니다.
1. `python main.py --all` 실행 → 전 관심종목 AI 심층 리포트 및 `output/index.html` 생성
2. **GitHub Pages 자동 배포** → 휴대폰 브라우저에서 바로 볼 수 있는 웹 대시보드 최신화
3. **텔레그램 알림 자동 발송** → 4대 축 신호등 요약 + 웹 대시보드 바로가기 링크 전송

### GitHub Secrets 필수 등록 항목 (`Settings → Secrets and variables → Actions`)
| Secret 이름 | 설명 | 필수 여부 |
| :--- | :--- | :---: |
| `DART_API_KEY` | OpenDART 전자공시 API 인증키 | 필수 |
| `GEMINI_API_KEY` | Google Gemini API 키 | 필수 |
| `TELEGRAM_BOT_TOKEN` | 텔레그램 `@BotFather` 발급 봇 토큰 | 선택 (미설정 시 생략) |
| `TELEGRAM_CHAT_ID` | 내 텔레그램 숫자 채팅방 ID | 선택 (미설정 시 생략) |

---

## 5. 폴더 구조 한눈에 보기

- **`main.py`**: 통합 CLI 실행 진입점 (`--all`, `--refresh`, `--only-data` 지원)
- **`config/`**: 설정 파일 모음 (`watchlist.json` 관심종목, `account_mapping.json` 회계 용어 동의어 사전, `industry_rules.json` 4대 업종 주석·AI 점검 규칙)
- **`modules/`**: 기능별 파이썬 엔진
  - `dart_fetcher.py` (OpenDART 재무·주석 수집)
  - `financial_calculator.py` (단독 분기 역산·TTM·20여 개 정량 지표 계산)
  - `flow_adapter.py` (수급 수집 어댑터 — 네이버 증권 / 향후 한투 API 교체 대비)
  - `market_analyzer.py` (시세·차트 기술적 지표·수급·밸류에이션 결합)
  - `news_fetcher.py` (공시 및 구글 뉴스 RSS 중복 제거 수집)
  - `ai_reporter.py` (Gemini 심층 분석, 주석 억원 사전 환산, 표 자동 보정, HTML 렌더링)
  - `dashboard_builder.py` (`output/index.html` 종합 비교 대시보드 생성)
  - `telegram_notifier.py` (텔레그램 주간 요약 및 웹 대시보드 링크 발송)
- **`templates/`**: HTML 리포트 디자인 틀 (`report_template.html`)
- **`.github/workflows/`**: 주간 자동 실행·배포·알림 워크플로우 (`weekly_report.yml`)
- **`data/raw/` & `data/processed/`**: OpenDART 원본 캐시 및 통합 분석 스냅샷 JSON (`.gitignore` 제외)
- **`output/`**: 최종 리포트(`.html`, `.md`) 및 종합 대시보드(`index.html`) 저장 폴더 (`.gitignore` 제외)

---

## 6. 보안 및 자주 묻는 문제 해결

### API 키 보안 (매우 중요)
- `DART_API_KEY`, `GEMINI_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`는 절대 소스코드에 적지 않고 로컬 **`.env`** 파일과 **GitHub Secrets**에만 보관합니다.
- `.env` 및 `.env.*` 파일은 `.gitignore`에 차단되어 있으며, 오류 로그 출력 시에도 API 키와 봇 토큰이 `***`로 자동 마스킹(가림 처리)됩니다.

### 자주 만날 수 있는 상황별 대처법
1. **터미널에 `[참고] 매핑되지 않은 계정 키`가 뜰 때**:
   - 기업마다 재무제표 항목 이름을 조금씩 다르게 적어서 생기는 정상 안내입니다. 프로그램은 멈추지 않고 계속 진행되며, 필요 시 `config/account_mapping.json`에 한글 동의어 1줄만 추가하면 바로 반영됩니다.
2. **`Gemini 일시적 혼잡/제한 감지 -> 8초 후 재시도` 메시지가 뜰 때**:
   - 무료 Gemini 서버가 순간 혼잡할 때 자동으로 최대 3회(`8초 → 20초 → 45초`) 재시도하는 안전장치입니다.
3. **로컬에서 빠르게 결과만 확인하고 싶을 때**:
   - GitHub Actions(2~3분 소요)를 기다리지 않고, 내 컴퓨터 `output/index.html`을 브라우저로 열어둔 상태에서 수정 후 `F5`(새로고침)로 1초 만에 확인할 수 있습니다.
