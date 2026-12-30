# stock-forensic-brief (관심종목 AI 포렌식 심층 분석 프로그램)

관심 있는 국내 상장사의 **OpenDART 재무제표·분기보고서 주석**, **주가·차트 기술적 지표**, **외국인·기관·개인 수급**, **최신 공시·뉴스**를 파이썬이 자동으로 수집·계산하고, AI(Gemini)가 보수적 회계사·애널리스트 관점에서 교차 분석한 심층 리포트(`.md`, `.html`)를 무료로 만들어 주는 프로그램입니다.

---

## 1. 가장 많이 쓰는 실행 명령어

터미널(명령 프롬프트 또는 PowerShell)에서 이 프로젝트 폴더(`stock-forensic-brief`)로 이동한 뒤 아래 명령어를 입력하면 됩니다.
*(명령어 앞의 `.venv\Scripts\python.exe`는 이 프로젝트 전용 파이썬 공구함을 사용해 실행한다는 뜻입니다.)*

```powershell
# 1) 기본 실행 (캐시 활용 + 최신 시세·수급·뉴스 반영 + AI 리포트 생성)
.venv\Scripts\python.exe main.py 257720

# 예: 삼성전자 분석하기
.venv\Scripts\python.exe main.py 005930

# 2) 강제 새로고침 실행 (새 분기보고서가 새로 공시되었을 때 원본을 다시 내려받기)
.venv\Scripts\python.exe main.py 257720 --refresh

# 3) 숫자만 빠르게 확인 (AI 호출 없이 재무·차트·수급 검증 요약만 터미널에 출력)
.venv\Scripts\python.exe main.py 257720 --only-data
```

---

## 2. 완성된 리포트 열어보는 법

실행이 끝나면 **`output/`** 폴더 안에 두 가지 파일이 자동으로 저장됩니다.
- **`종목코드_종목명_날짜.html`** *(추천)*: 윈도우 탐색기에서 **더블클릭**하면 크롬·엣지 같은 웹 브라우저에서 신호등 배지와 깔끔한 표가 적용된 리포트로 바로 볼 수 있습니다. (`Ctrl + P`를 누르면 PDF 파일로도 저장 가능!)
- **`종목코드_종목명_날짜.md`**: 텍스트 기반 마크다운 원본 파일입니다. (노션·옵시디언 등에 복사해 보관하기 좋습니다.)

---

## 3. 내 관심종목 새로 추가하는 법 (코드 수정 불필요!)

새로운 종목을 분석하고 싶을 때는 파이썬 코드를 건드리지 말고 **[config/watchlist.json](config/watchlist.json)** 파일만 메모장(또는 에디터)으로 열어 아래 형식대로 1블록만 추가하면 됩니다.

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
   - 코스피(KOSPI) 종목이면 종목코드 뒤에 **`.KS`** (예: `005930.KS`)
   - 코스닥(KOSDAQ) 종목이면 종목코드 뒤에 **`.KQ`** (예: `257720.KQ`)
2. **`industry` (업종 태그)**: 아래 4가지 중 가장 잘 맞는 업종을 골라 넣으면, AI가 해당 업종에 맞는 주석을 집중 점검합니다.
   - `distribution_export`: 유통·수출·소비재 (예: 실리콘투)
   - `semiconductor_mfg`: 반도체·첨단 제조 (예: 삼성전자, SK하이닉스)
   - `construction_plant`: 건설·플랜트
   - `bio_healthcare`: 바이오·헬스케어
3. **`search_query` (뉴스 검색어)**: 종목명이 일반 단어와 겹칠 때(예: `대상`)는 `"대상 주가"`처럼 검색어를 지정하면 관련 없는 기사를 줄일 수 있습니다.

추가하고 저장한 뒤 `.venv\Scripts\python.exe main.py 000660`을 실행하면 바로 분석됩니다!

---

## 4. 폴더 구조 한눈에 보기

- **`main.py`**: 프로그램 전체를 한 번에 실행하는 메인 버튼 파일
- **`config/`**: 내가 관리하는 설정 파일 모음 (`watchlist.json` 관심종목, `account_mapping.json` 회계 용어 동의어 사전, `industry_rules.json` 업종별 점검 규칙)
- **`modules/`**: 기능별 파이썬 엔진 (`dart_fetcher` 공시 수집, `financial_calculator` 재무 계산, `flow_adapter` 수급 어댑터, `market_analyzer` 차트·밸류에이션, `news_fetcher` 공시·뉴스, `ai_reporter` AI 리포트 생성)
- **`templates/`**: HTML 리포트 디자인 틀 (`report_template.html`)
- **`data/raw/`**: OpenDART에서 받은 원본 재무제표·주석 캐시 (한 번 받으면 재사용)
- **`data/processed/`**: 파이썬이 계산을 끝낸 중간 결과 JSON 파일
- **`output/`**: 최종 완성된 리포트(`.html`, `.md`) 저장 폴더

---

## 5. 보안 및 자주 묻는 문제 해결

### API 키 보안 (매우 중요)
- OpenDART 키(`DART_API_KEY`)와 Gemini 키(`GEMINI_API_KEY`)는 반드시 프로젝트 폴더의 **`.env`** 파일(비밀 열쇠 보관함)에만 저장하세요.
- `.env` 파일은 `.gitignore`에 등록되어 있어 GitHub 등 외부에 올라가지 않도록 보호됩니다. 절대 코드 파일에 키를 직접 적거나 남에게 공유하지 마세요.

### 자주 만날 수 있는 상황별 대처법
1. **터미널에 `[참고] 매핑되지 않은 계정 키`가 뜰 때**:
   - 기업마다 재무제표 항목 이름을 조금씩 다르게 적어서 생기는 정상적인 안내입니다. 프로그램은 멈추지 않고 계속 진행됩니다.
   - 만약 꼭 필요한 항목이 누락됐다면 `config/account_mapping.json`의 해당 키 아래 `names` 목록에 그 회사가 쓰는 한글 이름 1줄만 추가하면 다음부터 자동으로 계산됩니다.
2. **`Gemini 일시적 혼잡/제한 감지 -> 8초 후 재시도` 메시지가 뜰 때**:
   - 무료 Gemini 서버에 순간적으로 사람이 몰릴 때 나타나는 현상입니다. 프로그램이 자동으로 최대 3회(`8초 → 20초 → 45초`) 기다렸다가 다시 시도하므로 가만히 기다리시면 됩니다.
3. **`.env` 파일을 열 때 윈도우에서 암호를 물어볼 때**:
   - 암호가 걸린 파일이 아니라 일반 텍스트 파일입니다. 더블클릭하지 말고 **마우스 오른쪽 클릭 → [연결 프로그램] → [메모장]**으로 여시면 됩니다.
