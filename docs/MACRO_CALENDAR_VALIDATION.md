# 경제지표·미국 거래소 일정 실시간 검증

## 경제지표 채택 기준

Actions가 실행될 때마다 대시보드와 발표기관을 조회한다. 한국 달력 8개 날짜를 요청한 뒤 작성 시각부터 정확히 168시간 이내의 미국 지표만 표시한다. 발표 시각은 UTC로 비교하고 한국·미국 동부 시각은 시간대 데이터로 변환한다. 연도별 고정 날짜 및 대시보드 추정 일정은 사용하지 않는다.

| 조건 | 원고 처리 |
| --- | --- |
| 발표기관과 대시보드 일치 | 두 출처를 표시하고 한 번만 기재 |
| 발표기관과 대시보드 불일치 또는 대시보드 누락 | 발표기관이 명시한 일정 사용. 이전 예상치나 발표값을 옮기지 않음 |
| 공식 사이트 주소 이동(301·302·303·307·308) | HTTPS와 호스트를 매번 검증해 최대 3회 이동한다. 최종 응답에서 발표기관 일정이 파싱돼야 사용한다. |
| BLS·DOL·EIA·ISM 공식 경로가 모두 접근 제한(403 또는 ISM 외부 이동 차단)이거나 제한과 일시 장애가 섞인 경우 | 대시보드 Investing.com 일정과 Forex Factory가 일치하면 교차 확인, 대조 일정이 없으면 Investing.com 단독 잠정 표시, 시각 충돌 시 보류 |
| 그 외 기관의 모든 경로가 403 | Investing.com과 Forex Factory 시각이 정확히 일치할 때만 사용. 접근 거부와 일시 장애가 섞이면 생략 |
| 해당 지표·미국 동부 월의 모든 공식 경로에서 시간 초과, 연결 장애, HTTP 408·429·5xx 발생 | 대시보드에 유효한 시각이 하나이며 다른 공급원의 시각과 충돌하지 않을 때만 ‘잠정’과 ‘공식 확인 전’을 붙여 표시. AI 사실표에서는 제외 |
| 공식 응답이 비어 있거나 해석 불가, 취소·연기·시간 미정, 공식 자료 상충 | 장애 예외를 적용하지 않음. 신뢰할 수 있는 공식 시각이 없으면 생략 |
| 허용되지 않은 주소 이동(위 ISM 예외 제외), 401·404, 인증서·프록시 오류 | 장애 예외를 적용하지 않음 |
| 시카고 PMI | Investing.com과 Forex Factory 시각이 일치하면 교차 확인, 대조 일정이 없으면 Investing.com 단독 잠정 표시 |

대시보드의 허용 출처는 kr.investing.com과 forexfactory다. 조회 시각이 15분을 초과해 오래됐거나 2분을 초과해 미래인 응답, USD가 아닌 항목, UTC와 한국 시각이 다른 항목, 결과가 이미 입력된 항목은 잠정 일정에 사용할 수 없다. BLS의 iCal과 월간표는 같은 기관의 별도 경로다. 같은 UID의 최신 수정본을 우선하고 폐기된 기존 시각은 월간표에 남아 있어도 제외한다.

공식기관이 접근을 거부하면 사용 가능한 다른 공식 경로를 먼저 확인한다. BLS의 월간표와 iCal이 모두 403이면 고용·CPI·PPI·ECI·JOLTS의 개별 발표표를 확인한다. DOL 실업수당은 별도의 공식 보관 페이지를, ISM은 대체 주소를 조회한다. 공식 시각이 확인되면 두 민간 공급원이 같은 다른 시각을 제시해도 공식 시각을 사용한다.

Forex Factory의 주간 피드에 다음 주 일정이 없어도 위 대상에 한해 대시보드의 유효한 Investing.com 시각이 하나이면 원고 일정표에 ‘잠정 · 공식 확인 전’으로 기재한다. 단독 일정은 AI 확정 사실표에서 제외한다. 접근 제한·미연결 시 단독 일정은 dashboard_investing, 일시 장애는 dashboard_outage, 두 공급원 대조는 cross_checked_403 또는 cross_checked_restricted로 기록한다. ISM 외부 이동 주소는 요청하지 않는다.

## 직접 조회하는 발표기관

- BLS, BEA, Census Bureau, ISM에서 고용·물가·GDP·소비·주택·제조업 등 담당 지표를 확인한다.
- 연준의 월간 일정에서 명시된 발표일과 시각을 읽는다. FOMC 연간 회의 날짜만으로 발표·기자회견 시각을 채워 넣지 않는다. 뉴욕·필라델피아 연은 제조업지수는 해당 지역 연은 자료를 쓴다.
- DOL 실업수당과 EIA 재고는 각 기관의 주간 공시 규칙과 예외일 표를 함께 확인한다. 예외일 자료가 해당 연도를 담지 않으면 통상 요일만으로 일정을 만들지 않는다.
- ADP 월간 고용, NAR 주택판매, 미시간대 소비자심리, 콘퍼런스보드 소비자신뢰 및 경기선행지수는 발표기관의 공지에서 시각을 읽는다.

## 휴장과 원고 생성

- 미국 주식시장 휴장일/조기폐장 고정표를 제거했다. NYSE, Nasdaq, Cboe 공식 연간 캘린더를 실행마다 읽고, 완전한 연도 범위의 자료만 인정한다. 일치하는 다중 출처 또는 한 곳의 검증된 연도 일정이 필요하다. 동일 날짜에 공식 자료끼리 충돌하거나 조기폐장 시각을 확인할 수 없다면 원고 작성 전에 실패한다. 주말은 정규장이 없다. 연초 이전 연도가 현행 공식 페이지에서 누락되면 NYSE 모회사 ICE의 공식 연간 공지(연도별 URL)를 과거 연도에만 추가 확인하고, 현행 공식 일정은 덮어쓰지 않는다.
- 같은 거래소 스냅샷으로 최근 마감된 날짜, 시세 신선도, 프리마켓 및 선물 기준가, 기업 실적 시간대와 본문을 계산한다. 휴장 시 ETF 프리마켓을 제외하며, 선물은 별도 수집·신선도 검증한다. KST·ET 변환은 zoneinfo로 계산한다.
- 오전은 향후 7일, 저녁은 작성 후 10시간 이내와 그 이후 7일 범위까지를 구분해 HTML로 삽입한다. 26일 21시 원고는 27일 07시까지를 오늘 밤으로 표시하고 28일 22시 30분 발표는 이후 일정에 표시한다. 최근 마감과 한국시간 오늘 밤 거래를 분리하며 휴장 시 사유와 다음 개장 시각을 표시한다. AI가 경제지표 발표 시점이나 휴장 당일 개장을 주장하면 최대 3회 재생성하고 모두 실패 시 업로드하지 않는다. 자연어 검사는 규칙 기반으로 완전하지 않으므로 누락 표현은 회귀 테스트에 추가한다.
- 대시보드 두 공급자 실패 시 503과 빈 목록을 반환한다. 공식 지표는 대시보드가 실패해도 독립 조회하여 채택하며, 모두 확인 불가 시 본문에 미확인 안내만 표시한다. 거래소 일정 자체 확인 실패는 원고 작성 중단 사유다.
- 로그에서 '경제지표 2차 출처', '공식 우선', '공식 거래소 일정', 연도 범위와 불일치/조회 실패 등을 확인한다. 공식 페이지 구조 변경·차단·잠정 일정에 주의한다.

## 주요 공개 출처

- https://www.bls.gov/schedule/
- https://www.bls.gov/schedule/news_release/bls.ics
- https://www.bls.gov/schedule/news_release/cpi.htm (지표별 일정표 예시)
- https://www.bea.gov/news/schedule/ics/online-calendar-subscription.ics
- https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm
- https://www.census.gov/economic-indicators/calendar-listview.html
- https://www.ismworld.org/supply-management-news-and-reports/reports/rob-report-calendar
- https://www.federalreserve.gov/newsevents/
- https://oui.doleta.gov/unemploy/claims_arch.asp
- https://oui.doleta.gov/unemploy/archive.asp
- https://www.eia.gov/petroleum/supply/weekly/schedule.php
- https://ir.eia.gov/ngs/schedule.html
- https://www.nar.realtor/press-releases/nar-statistical-news-release-schedule
- https://www.sca.isr.umich.edu/
- https://mediacenter.adp.com/press-releases
- https://www.newyorkfed.org/research/calendars/
- https://www.philadelphiafed.org/surveys-and-data/regional-economic-analysis/manufacturing-business-outlook-survey
- https://www.conference-board.org/topics/consumer-confidence/
- https://www.conference-board.org/topics/us-leading-indicators/
- https://nfs.faireconomy.media/ff_calendar_thisweek.json
- https://www.nyse.com/trade/hours-calendars
- https://www.nasdaq.com/market-activity/stock-market-holiday-schedule
- https://www.cboe.com/about/hours/
- https://ir.theice.com/press/news-details/ (연도 기반 공식 과거 공지 조회)

공식 소스 고정 URL, 요청 제한시간, 응답 크기 제한을 적용한다. 경제지표 발표기관은 원래 호스트로만 이동하며 ISM은 www 없는 원 도메인도 허용한다. 임의 하위 도메인, 사용자 정보가 포함된 주소, 비표준 포트, 반복 이동과 비교 피드 주소 이동은 거부한다. 달력 공급자에 자격증명·원고·뉴스·사용자 데이터를 전송하지 않는다. 기존 비게시 CI에서 회귀 테스트와 공개 캘린더 진단을 실행한다(진단 결과는 로그에서 구분).
