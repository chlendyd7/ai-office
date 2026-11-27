# 설계: M11 기업 분석 에이전트 (OpenDART 공시)

상태: **백엔드 구현 완료 (2026-11-27)** — 화면(M12)은 사용자 결정으로 나중. 테스트 +30, 변이 21종 모두 잡힘, 실제 호출 1회 확인(`docs/project-notes.md`). 아래는 설계와 확인한 사실. 사용자 결정: 기업 분석은 OpenDART API, 파이프라인의 자동 단계. 키는 `backend/.env`의 `DART_API_KEY`(사용자가 넣음, 40자 확인됨, git 제외 확인됨).

## 원칙
- **모델이 없다.** 공시 사실을 코드가 가져와 정해진 서식으로 적는다: 비용 0, 지어낼 수 없음. 값은 응답의 필드 그대로(고치거나 요약하지 않음).
- **추측하지 않는다.** 이름이 정확히 하나의 회사와 맞을 때만 자동 선택. 여럿이면(예: "카카오" = 상장사 + 비상장사) 후보를 보여 주고 사람이 고른다. 없으면 없다고 말한다.
- 결과는 프로젝트 전용 자료(`source_type="dart"`, `converted_by="text"` → 검증됨, 역할 `reference`)로 저장돼 작성자·매칭이 이미 읽는 경로(`career.build_input`의 참고 자료)를 그대로 탄다. 사람이 읽고 틀린 곳을 지울 수는 있다(자료 화면).
- 키는 환경에서만 읽고 **어디에도 남기지 않는다**: 기록, 오류 메시지, 로그, 응답. 호출은 `opendart.fss.or.kr`만. 보내는 정보는 고유번호(회사 이름은 로컬 목록에서 찾음).
- 실패는 파이프라인을 멈추지 않는다: 키 없음 / 회사 없음 / 후보 여럿 / DART 오류는 **건너뜀 + 이유**.

## 실제 응답으로 확인한 것 (2026-11-27, 실제 키)
- `corpCode.xml`: zip 3.6MB, `CORPCODE.xml`, 120,085건, 필드 `corp_code, corp_name, corp_eng_name, stock_code, modify_date`. 상장사는 4,021건(stock_code 있음).
- **영문 이름으로 찾아야 한다**: 사용자의 "LS ITC"는 `corp_name`이 "엘에스아이티씨", `corp_eng_name`이 "LS ITC CO., LTD". 영문 이름이 빈 항목도 979건.
- 이름 중복이 실제로 있음: "카카오" 2건(상장 `00258801`, 비상장 `00918444`).
- `company.json`: `corp_name, corp_name_eng, stock_name, stock_code, ceo_nm, corp_cls(Y 유가/K 코스닥/N 코넥스/E 기타), adres, hm_url, ir_url, induty_code, est_dt, acc_mt`.
- `list.json`: `report_nm, rcept_no, rcept_dt, flr_nm`, `total_count`. 상장사는 임원 소유상황보고서가 대부분이라 **종류별로 묶어** 보여 준다.
- `empSttus.json`: `fo_bbm == '성별합계'` 행(남/여)에 `sm`(직원 수), `avrg_cnwk_sdytrn`(평균 근속), `jan_salary_am`(1인 평균 급여).
- `fnlttSinglAcnt.json`: `fs_div` CFS(연결)/OFS(별도), `account_nm`(매출액, 영업이익, 당기순이익(손실), 자산총계, 부채총계, 자본총계), `thstrm_amount`, `frmtrm_amount`.
- 오류 모양: 잘못된 키 `{"status":"010"}`, 데이터 없음 `{"status":"013"}`.
- **LS ITC 실제 결과**: 기업개황(대표·설립 2021-01-04·업종코드 62021·홈페이지·주소)과 공시 목록(주로 공정위 대규모기업집단 공시)은 있고, **직원 현황·재무는 013(없음)**. 비상장 외감 법인은 사업보고서가 없어서 그렇다. → 이 회사에는 공시 기반 분석이 얇다는 것을 화면이 솔직히 말해야 한다.

## 구조
- `core/dart.py` (HTTP는 주입 가능: 테스트는 `httpx.MockTransport`)
  - `normalize(name)`: NFKC, 소문자, `(주)·㈜·주식회사`·`co., ltd` 류 접미사와 기호 제거.
  - `load_corps(client, key, cache_path, today)`: 목록을 `data/dart_corp_codes.json`에 캐시, 7일 지나면 갱신(갱신 실패 시 낡은 캐시 사용).
  - `resolve(name, corps)`: `corp_name` 또는 `corp_eng_name`의 정규화 일치 → 고유번호로 중복 제거 → `found`(정확히 1) / `ambiguous`(여럿, 상장 먼저) / `none`.
  - `fetch_facts(client, key, corp_code, today)`: 위 5개 호출. `013`은 "없음"(None), 그 밖의 오류 코드는 `DartError`(한국어 이유, 키 없음). 사업연도는 작년 → 재작년 순으로 데이터 있는 첫 해.
  - `render(facts, today)`: 정해진 서식의 글 + 출처 안내(공시 원문 보기 주소는 `rcept_no`로 코드가 만듦).
  - `analyze(...)`: 위를 묶어 `{"status", "candidates", "text", "meta"}`.
- 앱: `POST /api/projects/{id}/company` (`corp_code` 선택 가능), `project_facts`에 `company`(기록에서 계산: 없음/완료 + 고유번호·조회일), 파이프라인 단계 `company`(매칭 앞, 기본 켜짐). 단계 계획은 네트워크를 쓰지 않는다: 이미 있으면 건너뜀, 키 없으면 건너뜀(이유).
- 다시 조회하면 새 자료를 만든 뒤 옛 자료를 지움(`matching.save_answers`와 같은 방식).

## 검증 계획
- pytest: 가짜 전송만. 이름 정규화(영문명·접미사), 유일 일치만 자동, 여럿이면 후보, 없음, 013 처리, 오류 코드, 키가 글·메타·오류에 없음, 허용 호스트 밖 거부, 캐시 재사용·갱신, 단계 건너뜀 이유, 단계가 실패로 끝나지 않음.
- 변이: 첫 후보 자동 선택, 영문명 비교 제거, 키를 메타에 남김, 호스트 검사 제거, 오류를 건너뜀 대신 실패로, 가짜 전송이 아닌 실제 전송 사용 방지.
- 실제 호출은 임시 DB에서 1회(삼성전자 = 풍부한 경우, LS ITC = 얇은 경우).
