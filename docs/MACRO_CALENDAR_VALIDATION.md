# 경제지표·미국 거래소 일정 실시간 검증

- Actions 실행 때마다 대시보드 7일 USD 일정, 공급자 및 조회 시각을 확인한다. 15분 이상 오래된 데이터, 추정 fallback, 날짜/시간 불일치는 대시보드 후보에서 제외한다. 2026년 지표 날짜 배열과 대시보드 요일 기반 추정 일정을 제거했다.
- 공식 발표기관 일정이 우선이다. BLS(고용·CPI·PPI·ECI·JOLTS), BEA(PCE·GDP·무역수지), Fed(FOMC 금리 결정·기자회견), Census Bureau(소매판매·내구재 주문·주택착공/건축허가·신규주택판매), ISM(제조업·서비스업 PMI)의 명시된 발표 시각을 읽는다. 대시보드가 늦거나 누락된 경우 공식 날짜로 대체하고, 종전 예상치/발표값은 복사하지 않는다.
- 공식 출처 미지원 지표는 독립 Investing.com 및 Forex Factory의 동일 UTC 시각일 때만 통과한다. 대시보드가 Forex Factory를 사용했다면 같은 출처 재조회는 독립 검증이 아니다. 공식 출처 미확인 대상 또는 서로 다른 비공식 출처 날짜는 추정하지 않는다.
- 미국 주식시장 휴장일/조기폐장 고정표를 제거했다. NYSE, Nasdaq, Cboe 공식 연간 캘린더를 실행마다 읽고, 완전한 연도 범위의 자료만 인정한다. 일치하는 다중 출처 또는 한 곳의 검증된 연도 일정이 필요하다. 동일 날짜에 공식 자료끼리 충돌하거나 조기폐장 시각을 확인할 수 없다면 원고 작성 전에 실패한다. 주말은 정규장이 없다. 연초 이전 연도가 현행 공식 페이지에서 누락되면 NYSE 모회사 ICE의 공식 연간 공지(연도별 URL)를 과거 연도에만 추가 확인하고, 현행 공식 일정은 덮어쓰지 않는다.
- 같은 거래소 스냅샷으로 최근 마감된 날짜, 시세 신선도, 프리마켓 및 선물 기준가, 기업 실적 시간대와 본문을 계산한다. 휴장 시 ETF 프리마켓을 제외하며, 선물은 별도 수집·신선도 검증한다. KST·ET 변환은 zoneinfo로 계산한다.
- 오전 원고에는 향후 7일, 저녁 원고에는 향후 10시간 내 공식 또는 독립 교차 확인된 경제지표만 코드가 HTML로 삽입한다. 미국 현지일의 거래 일정/최근 정규장 마감도 코드가 별도 삽입한다. AI가 경제지표 발표 시점이나 휴장 당일 개장을 주장하면 최대 3회 재생성하고 모두 실패 시 업로드하지 않는다. 자연어 검사는 규칙 기반으로 완전하지 않으므로 누락 표현은 회귀 테스트에 추가한다.
- 대시보드 두 공급자 실패 시 503과 빈 목록을 반환한다. 공식 지표는 대시보드가 실패해도 독립 조회하여 채택하며, 모두 확인 불가 시 본문에 미확인 안내만 표시한다. 거래소 일정 자체 확인 실패는 원고 작성 중단 사유다.
- 로그에서 '경제지표 2차 출처', '공식 우선', '공식 거래소 일정', 연도 범위와 불일치/조회 실패 등을 확인한다. 공식 페이지 구조 변경·차단·잠정 일정에 주의한다.

공개 출처(새 API 키/유료 구독 없음):
- https://www.bls.gov/schedule/
- https://www.bls.gov/schedule/news_release/bls.ics
- https://www.bea.gov/news/schedule/icalendar
- https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm
- https://www.census.gov/economic-indicators/calendar-listview.html
- https://www.ismworld.org/supply-management-news-and-reports/reports/rob-report-calendar
- https://nfs.faireconomy.media/ff_calendar_thisweek.json
- https://www.nyse.com/trade/hours-calendars
- https://www.nasdaq.com/market-activity/stock-market-holiday-schedule
- https://www.cboe.com/about/hours/
- https://ir.theice.com/press/news-details/ (연도 기반 공식 과거 공지 조회)

공식 소스 고정 URL, 요청 제한시간, 응답 크기 제한 및 리디렉션 차단을 적용한다. 달력 공급자에 자격증명·원고·뉴스·사용자 데이터를 전송하지 않는다. 기존 비게시 CI에서 회귀 테스트와 공개 캘린더 진단을 실행한다(진단 결과는 로그에서 구분).
