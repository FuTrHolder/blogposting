# 경제지표 발표일 이중 검증

- Actions의 원고 생성 시 대시보드 7일 USD 일정, 공급자와 조회 시각을 확인한다. 15분 이상 오래된 데이터, 추정 fallback, 날짜/시간 불일치 및 미확인 이벤트는 제외한다. 2026년 지표 날짜 배열과 대시보드 자체 요일 기반 추정 일정을 제거했다.
- BLS 공식 월간 발표 목록은 고용보고서, CPI, PPI, ECI, JOLTS를 검증한다. BEA 공식 온라인 ICS는 PCE, GDP, 무역수지를 검증한다. Fed 공식 회의 캘린더는 FOMC 금리 결정과 기자회견을 검증하며 전략 회의는 제외한다.
- 그 외 인식 가능한 지표는 Investing.com과 Forex Factory가 동일한 UTC 시각을 제공한 경우만 통과한다. 대시보드가 Forex Factory를 사용했다면 같은 출처의 재조회는 독립 확인으로 간주하지 않는다.
- 공식 기관 대상 지표는 해당 기관에서 확인해야 한다. 변경/불일치/조회 실패 시 일정을 추정하거나 단독 출처의 날짜로 덮어쓰지 않는다. 양쪽 일정이 다음 조회에서 일치하면 다시 표시된다.
- UTC를 대조하고 zoneinfo로 KST 및 ET를 계산한다. 저녁 원고는 이후 10시간 이내, 오전 원고는 이후 7일 안의 확인된 항목만 코드가 HTML로 삽입한다.
- AI에는 경제지표 발표 시점을 서술하지 않도록 지시한다. 원고 검사에서 일정 문구를 발견하면 최대 3회 재생성 시도하며 모두 실패하면 업로드하지 않는다. 자연어 검사는 규칙 기반이므로 누락 표현은 계속 회귀 테스트에 추가한다.
- 대시보드 두 공급자 모두 실패하면 503과 빈 목록을 반환한다. 원고는 이중 확인 불가 안내를 표시하며 미확인 일정은 쓰지 않는다. 기존 기업 실적 일정 및 SNS 마케팅 로직은 유지한다.
- GitHub Actions 로그의 '경제지표 2차 출처', '경제지표 이중 검증', '2차 확인 불가/불일치', '동일 출처 중복 검증 차단'을 확인한다.
- Forex Factory는 이번 주에 한정될 수 있으며 Fed 일정은 잠정적이므로 변경될 수 있다. 공식 페이지 변경·차단 시에도 미확인 항목을 제외한다.

공개 출처(새 API 키나 유료 구독 없음):
- https://www.bls.gov/schedule/
- https://www.bea.gov/news/schedule/icalendar
- https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm
- https://nfs.faireconomy.media/ff_calendar_thisweek.json

공식 소스는 고정 URL, 제한 시간, 응답 크기 제한, 리디렉션 차단을 사용한다. 달력 공급자에 자격증명·원고·뉴스·사용자 데이터를 전송하지 않는다. 기존 PR의 Verify marketing without publishing 워크플로에서 Python 및 Node 회귀 테스트를 실행한다.
