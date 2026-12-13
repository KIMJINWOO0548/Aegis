# Aegis Insight 데모 가이드

## 브라우저에서 흐름 보기

[Stageshow 데모](demo/README.md)의 HTML을 다운로드해 브라우저에서 여세요. `MOD-01`과 `MOD-02`의 유량을 비교하고 `T599`를 선택하는 장면이 나옵니다. 5초 뒤 위험 점수와 현재 이탈의 근거를 구분해 살펴보고, 예시 패킷의 바이트와 직전 해시를 대조합니다. 브라우저는 미리 계산한 합성 기록을 읽으며 실제 장비에 접속하지 않습니다.

[![Stageshow 여섯 장면 중 근거 네 가지를 모두 확인한 결과](demo/aegis-insight-preview.png)](demo/README.md)

## 작업대에서 직접 확인하기

| 확인할 내용 | 실행 방법 |
|---|---|
| 모듈별 수신 시각과 신호 품질, 오버레이, 보관 이력 | [Windows 패키지](PORTFOLIO_WINDOWS.md)로 두 합성 모듈 실행 |
| 유량계 편차와 공급압 저하가 겹친 경우의 점검 근거 | [소스에서 작업대 실행](../START_HERE.md) 후 **Diagnosis Lab → 점검 순서** 선택 |

**점검 순서**는 실시간 화면에서 선택한 모듈과 별도로 내장 합성 기록을 재생합니다. 다음 예제에서는 충분한 근거가 모일 때까지 결론을 보류하는 과정을 확인할 수 있습니다.

1. **기록 03**과 시드 **1701**을 고르고 **기록 확인**으로 유량계와 공급압을 차례로 엽니다.
2. 두 신호가 모두 이탈해도 하류 부하와 밸브를 직접 확인하기 전에는 세부 현상 판정이 **판단 보류 2/4**로 남습니다.
3. **나머지 근거 대조**를 선택합니다. 네 근거가 모이면 **세부 현상 일치 4/4**와 각 신호의 이탈 방향·지속 시간을 볼 수 있습니다. **이전 단계**를 누르면 방금 연 근거를 제외하고 다시 보류합니다.

[모바일 보류 화면](demo/diagnosis-lab-mobile.png) · [네 근거를 모두 확인한 화면](demo/diagnosis-lab-review.png)

이 결과는 관측한 현상에 맞는 원인 후보를 검토할 때 씁니다. 고장 원인을 확정하거나 장비를 제어하지 않으며, 로컬 AI는 기존 경보와 분리된 `SHADOW` 모드입니다. [합성 시험 결과와 검증 한계](EQUIPMENT_AI_V4_FLOW_PROFILES.md)

## 이전 WPF 신호 품질 시연

아래 [12초 GIF](evidence/portfolio/demo-data-quality.gif)는 합성 에뮬레이터에 연결한 WPF 화면 세 장을 GOOD·준비 중 → 결측 → 유량 −5 범위 오류 → GOOD·준비 중 순서로 배치했습니다. 과거 신호 품질 검토용이며 각 장면의 재생 시간으로 실제 지연을 측정할 수 없습니다.

![이전 WPF 작업대의 합성 신호 품질 변화](evidence/portfolio/demo-data-quality.gif)

[센서 BAD 화면](evidence/emulator-fault-desktop-details.png), [일시 수집 지연·STALE 화면](evidence/portfolio/demo-frames/record-05.png)과 [캡처 목록](evidence/portfolio/demo-frames/captures.json)을 함께 보세요. GOOD은 해당 신호의 품질만 나타냅니다. 값이 범위를 벗어나면 품질이 GOOD이어도 점검이 필요합니다.

[종료 후 원시 기록 검사](evidence/portfolio/demo-observations.json)에서 모듈 3개와 모듈당 신호 256개, 원시 순번의 연속성·무결성, 첫 모듈의 GOOD·MISSING·BAD·GOOD(−5) 구간을 확인했습니다. 일시적인 `POLL_TIMEOUT`도 관측했습니다.

### WPF 시연 재현

Windows·PowerShell 7 이상에서 Release 빌드가 끝난 뒤 실행합니다. verify.ps1도 Release 빌드와 시험을 포함합니다.

~~~powershell
.\scripts\setup.ps1
.\scripts\verify.ps1
.venv\Scripts\python.exe scripts\run_emulator_demo.py --isolate --count 3 --scenario DATA-QUALITY --seconds 70
~~~

원시 SQLite 파일은 데모 종료 뒤에도 보존됩니다. 실제 경로는 실행 로그에서 확인합니다. DATA-QUALITY 시나리오는 에뮬레이터 시작을 기준으로 60초 주기를 반복합니다. API와 WPF가 뜨기 전에 에뮬레이터 주기가 시작되므로 화면에서 보이는 구간은 아래 시간과 어긋날 수 있습니다.

### WPF 검토 순서 예시

| 영상 흐름 | 소스 시작 기준 | 보여줄 내용 |
|---|---:|---|
| 0–10초 | 시작 | 세 에뮬레이터와 모듈 연결 상태, 관측 데이터 시각을 보여주고 로컬 합성 시험임을 밝힙니다. |
| 10–25초 | 0–15초 정상 구간 | 연결됨·GOOD 상태의 신호를 확인합니다. 창이 늦게 떴다면 UI가 이미 다음 단계일 수 있으므로 DB에서 정상 행을 확인합니다. |
| 25–38초 | 15–30초 | 결측/null 구간입니다. 품질 상태와 최신 관측 시각을 확인합니다. |
| 38–51초 | 30–45초 | BAD/null 구간입니다. 화면에서 유효하지 않은 입력과 점검 사유가 정상 판정을 막는지 확인합니다. |
| 51–64초 | 45–60초 | 원본 품질은 GOOD이지만 실제 유량이 -5인 구간입니다. 원시 값은 유지되고 평가에서 범위 오류가 표시되는지 확인합니다. |
| 64–85초 | 반복 확인 | 실행 로그의 SQLite 경로를 열어 raw_batches의 sequence, observed_at_utc, quality, value가 네 구간을 보존하는지 보여줍니다. 필요하면 GET /v1/ingestion의 저장 커서와 데이터 나이를 함께 확인합니다. |

### WPF 검토 항목

- 결측과 BAD 입력이 최신 정상으로 보이지 않고 평가 불가 또는 점검 상태로 전달되는지
- -5 원시 값과 품질이 기록에서 그대로 남고, 평가 결과에 OUT_OF_RANGE 사유가 붙는지
- 화면의 API 조회가 원시 전체 이력 대신 최신 요약을 표시하는지
- 저장 커서가 마지막 커밋 sequence와 맞는지

이 시연은 합성 값의 기능 확인입니다. 실장비 정확도, 설치 안정성, 장시간 처리량을 증명하지 않습니다. 코드 수준의 잠금·디스크 가득 참·재시도 확인은 [저장 시험](../tests/test_archive.py)과 [재생 시험](../tests/test_replay_collector.py)에 있습니다.
