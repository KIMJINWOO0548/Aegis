# 로컬 유량 AI 현장 보류셋 평가 실행 안내

이 절차는 승인된 현장 유량 기록을 오프라인에서 재생해 SHADOW 후보, 기존 유량 모델 v1, 지속 초과 규칙을 비교합니다. 결과는 승격 심사에 제출할 보고서입니다. 실행 중에는 SHADOW 모드를 유지하며 경보 판정은 기존 경로, 설비 제어는 현장 제어기와 인터록에서 처리합니다. [현장 승격 검토와 판단 기준](LOCAL_FLOW_AI_STAGE4_PROMOTION_REVIEW.md)

## 반입 자료 준비

1. 현장 데이터 관리자에게 승인 기록, 독립 현장 보류 실행의 목록, 원본 반출 기록을 받습니다. 설비·실행 ID, 관측 범위, 출처와 수집 방법, 승인자와 승인 근거를 확인합니다. 같은 현장 데이터 계열의 학습·검증셋과 시간순으로 분리됐는지는 승인 시 확인합니다. `FIELD` 평가기는 함께 제출하는 모델 검증 보고서에 기록된 학습·검증·보류 실행 ID와의 중복을 검사합니다.
2. 승인된 기록에서 프레임을 내보냅니다. 원본 관측 UTC, 수신 UTC, 실행 ID와 순번, 운전 모드와 상태 버전, 신호 값·단위·품질, 확인된 간격을 보존합니다. 미수신과 값 `0`을 구분합니다. 원본 정보가 누락된 기록은 반입 근거에 누락 상태로 남깁니다.
3. 승인 기록, 프레임, 라벨을 닫힌 로컬 작업 폴더에 저장합니다. 원본과 반입 사본을 구분하고, 승인 기록에 있는 해시와 평가에 전달할 파일의 SHA-256을 대조합니다. 담당 운영자는 승인자의 권한과 승인 내역을 원본 승인 절차에서 확인합니다. 파일 해시는 승인 기록에 연결된 바이트를 대조하는 데 사용합니다.
4. 2단계 모델과 검증 보고서의 연결을 확인합니다. 승인 범위에 기록된 모델 버전과 SHA-256, 검증셋에서 고정한 임계치를 사용합니다. 기존 유량 모델과 지속 초과 규칙은 기존 설정으로 비교합니다. 보류셋은 이렇게 고정한 구성의 평가에 사용합니다. [2단계 모델·검증 근거](LOCAL_FLOW_AI_V2_DESIGN.md#2단계-오프라인-학습과-검증)

기존 `RAW_V1` 수집·재생 계약은 `SIMULATOR` 출처를 사용합니다. 현장 평가에는 출처를 보존한 승인 프레임 파일을 준비합니다. 합성 리허설은 합성 출처를 유지한 별도 실행으로 기록합니다. [원본 보전과 입력 한계](SOURCE_CONTEXT_CONTRACT_20261109.md#원본-보전과-입력-한계)

## 프레임과 승인 매니페스트 형식

`approved.ndjson`에는 첫 줄에 `flow-holdout-frames-1` 헤더를, 그 다음부터 한 줄에 원본 프레임 하나를 기록합니다. 현장 기록은 `FIELD`, 합성 기록은 `SIMULATOR`로 선언합니다. `exportRef`는 승인 절차에서 사용하는 고정 반출 식별자입니다. 다음은 합성 리허설 파일의 첫 두 줄 예시입니다.

```jsonl
{"schemaVersion":"flow-holdout-frames-1","sourceKind":"SIMULATOR","exportRef":"example-rehearsal-export"}
{"deviceId":"example-loop-a","runId":"10000000-0000-4000-8000-000000000001","sequence":1,"observedAtUtc":"2026-12-01T00:00:00Z","receivedAtUtc":"2026-12-01T00:00:01Z","modeId":"PRODUCTION","deviceStateVersion":1,"signals":[{"signalKey":"setpointFlowLpm","unit":"L/min","value":30,"quality":"GOOD"},{"signalKey":"actualFlowLpm","unit":"L/min","value":29.8,"quality":"GOOD"},{"signalKey":"supplyPressureKpa","unit":"kPa","value":290,"quality":"GOOD"},{"signalKey":"valveCommandPct","unit":"%","value":40,"quality":"GOOD"},{"signalKey":"valveFeedbackPct","unit":"%","value":39.5,"quality":"GOOD"},{"signalKey":"motorCurrentAmp","unit":"A","value":5.1,"quality":"GOOD"},{"signalKey":"temperatureC","unit":"degC","value":25,"quality":"GOOD"},{"signalKey":"cycleCount","unit":"count","value":100,"quality":"GOOD"}]}
```

같은 장비·실행에 속한 프레임은 한 묶음으로 이어서 기록하고, 실행 ID에는 원본 UUID를 사용합니다. 묶음 내 순번과 관측 UTC는 엄격히 증가해야 합니다. 수신 UTC는 관측 UTC 이상이며 뒤로 가지 않아야 합니다. 순번이나 시간의 공백은 그대로 보존합니다. 기존 신호에는 원본 표준 단위와 `GOOD`, `BAD`, `STALE`, `MISSING` 품질을 사용합니다. 미수신 태그는 생략하거나 `MISSING`과 `null`로 기록할 수 있습니다. 추가 태그는 원본 파일에 보존하며 비교기는 등록된 입력을 사용합니다.

SHADOW는 `PRODUCTION`에서 유량·압력·밸브 신호 다섯 개를 사용합니다. v1과 지속 초과 규칙은 기존 여덟 태그의 프레임 검증을 따릅니다. 필요한 현장 태그가 누락되면 각 방식의 판단 가능 비율과 공통 정상 시간에 반영됩니다.

`approval.json`은 프레임 헤더와 같은 `sourceKind`와 `exportRef`를 담습니다. 승인 근거, 라벨 근거와 각각의 담당자를 기록합니다. 프레임 시각은 라벨 잠금 시각 이하여야 하며, 라벨 잠금은 승인 시각 이하여야 합니다. 다음 해시 값은 형식 예시입니다. 실제 매니페스트에 승인된 네 파일의 전체 SHA-256을 넣습니다.

```json
{
  "schemaVersion": "flow-holdout-approval-1",
  "sourceKind": "SIMULATOR",
  "exportRef": "example-rehearsal-export",
  "approvalRef": "example-rehearsal-approval",
  "approvedBy": "example-reviewer",
  "approvedAtUtc": "2026-12-01T00:04:00Z",
  "labelRef": "example-independent-labels",
  "labelledBy": "example-label-operator",
  "labelsLockedAtUtc": "2026-12-01T00:03:00Z",
  "framesSha256": "0000000000000000000000000000000000000000000000000000000000000000",
  "labelsSha256": "1111111111111111111111111111111111111111111111111111111111111111",
  "modelSha256": "2222222222222222222222222222222222222222222222222222222222222222",
  "validationReportSha256": "3333333333333333333333333333333333333333333333333333333333333333"
}
```

평가에 전달할 파일의 해시를 읽는 PowerShell 예시입니다.

```powershell
$holdout = 'C:\AegisReview\approved-holdout'
$approvedFiles = @(
  (Join-Path $holdout 'approved.ndjson')
  (Join-Path $holdout 'labels.json')
  'docs\evidence\flow-risk-logistic-v1-model.json'
  'docs\evidence\flow-risk-logistic-v1-validation.json'
)
Get-FileHash -Algorithm SHA256 -LiteralPath $approvedFiles | ForEach-Object {
  '{0} {1}' -f $_.Hash.ToLowerInvariant(), $_.Path
}
```

## 독립 라벨 작성

후보와 비교기의 점수를 열기 전에 현장 운전 기록과 조치 근거에서 정상 구간, 편차 시작, 조치 기준 도달, 복구를 기록합니다. 정상 확인 구간은 `normalIntervals`에, 독립 사건은 `episodes`에 둡니다. `startAtUtc`는 포함하고 `endAtUtc`는 제외합니다. 사건의 `actionAtUtc`에는 사전에 정한 조치 기준에 도달한 시각을 넣습니다. 복구 시각은 사건의 `endAtUtc`와 라벨 근거에 남깁니다. 정상과 사건을 확인할 수 없는 구간은 두 목록 사이에 비워 둡니다. [라벨 평가 설계](LOCAL_FLOW_AI_V2_DESIGN.md#1단계-재생-비교-결과)

각 실행의 첫 관측은 `fromUtc` 이하여야 합니다. 마지막 관측과 `toUtc` 사이에 남은 간격은 1.5초 이하여야 합니다. 라벨 평가 범위는 `fromUtc`를 포함하고 `toUtc`를 제외합니다.

다음은 입력 형식을 보여 주는 예시입니다. 실제 평가에는 승인된 실행의 식별자, 시간 범위와 독립 라벨을 사용합니다.

```json
{
  "schemaVersion": "flow-early-warning-labels-2",
  "runs": [
    {
      "deviceId": "example-loop-a",
      "runId": "10000000-0000-4000-8000-000000000001",
      "fromUtc": "2026-12-01T00:00:00Z",
      "toUtc": "2026-12-01T00:02:00Z",
      "normalIntervals": [
        {"startAtUtc": "2026-12-01T00:00:00Z", "endAtUtc": "2026-12-01T00:00:40Z"}
      ],
      "episodes": [
        {
          "startAtUtc": "2026-12-01T00:01:00Z",
          "endAtUtc": "2026-12-01T00:01:40Z",
          "actionAtUtc": "2026-12-01T00:01:15Z"
        }
      ]
    }
  ]
}
```

## 평가 실행

저장소 루트의 준비된 Python 환경에서 입력 세 파일과 아직 존재하지 않는 보고서 경로를 지정합니다. 기본 실행은 `FIELD` 입력을 받습니다. 예시의 경로를 승인된 반입 작업 폴더에 맞춥니다.

```powershell
$holdout = 'C:\AegisReview\approved-holdout'
.venv\Scripts\python.exe -m scripts.evaluate_flow_holdout `
  --approval (Join-Path $holdout 'approval.json') `
  --frames (Join-Path $holdout 'approved.ndjson') `
  --labels (Join-Path $holdout 'labels.json') `
  --report (Join-Path $holdout 'review-new.json')
```

기본 모델과 검증 보고서는 저장소의 2단계 고정 산출물입니다. 다른 승인 조합이 있으면 `--model`과 `--validation-report`에 승인 기록과 일치하는 파일을 지정합니다. [기본 모델](evidence/flow-risk-logistic-v1-model.json) · [기본 검증 보고서](evidence/flow-risk-logistic-v1-validation.json)

`SIMULATOR`로 선언한 합성 파일로 절차를 리허설할 때는 같은 명령에 `--rehearsal`을 추가하고 별도의 새 보고서 경로를 지정합니다. 입력 검증 오류가 나면 승인·반출·라벨 기록과 전달한 파일을 대조한 뒤 승인된 파일 묶음으로 다시 실행합니다.

## 결과 검토

JSON 보고서에서 세 방식의 모델별·사건별 선행시간, 미탐, 정상 판단 가능 시간당 오경보, 판단 가능 비율을 확인합니다. 관측 시각과 보관 수신 시각 기준의 선행시간과 감지 지연을 각각 읽습니다. 미확인 구간에서 시작한 경보와 공통 정상 판단 가능 시간도 함께 확인합니다. 자료가 부족하거나 기준을 충족하지 못하면 보고서에 기록된 이유를 검토합니다. [승격 기준](LOCAL_FLOW_AI_STAGE4_PROMOTION_REVIEW.md#승격-기준)

- 사건의 `[startAtUtc, endAtUtc)` 안에서 시작한 첫 신규 경보를 비교합니다. 그 경보의 관측과 수신 시각이 모두 `actionAtUtc`보다 이르면 조치 전 감지(`TIMELY`)로 셉니다. `MISSED`와 `INOPERABLE`은 미탐에 포함합니다. 전체 미탐과 조치 전 미탐을 각각 비교합니다.
- 후보와 개별 비교기가 모두 `TIMELY`인 사건끼리 짝짓습니다. 각 사건에서 후보의 선행시간에서 비교기의 선행시간을 뺍니다. 이 차이의 중앙값이 관측 기준으로 양수이고, 수신 기준으로 0 이상이어야 합니다.
- 후보의 판단 가능 비율은 두 비교기 각각 이상이어야 합니다. 오경보 시작률은 각 방식의 정상 판단 가능 시간과 세 방식의 공통 정상 판단 가능 시간으로 각각 계산하며, 후보는 두 분모 기준 모두에서 각 비교기 이하여야 합니다.
- 정상 판단 가능 시간은 순번이 연속되고 간격이 1.5초 이하인 `READY` 프레임 사이에서 누적합니다. 고립된 `READY` 프레임에서 시작한 오경보는 건수에 포함하며, 해당 프레임만으로 정상 시간은 늘어나지 않습니다. 세 방식에 수신 시계 기준 3초 신선도 조건을 적용합니다. 짝지을 사건이나 필요 비교 시간이 부족하면 `KEEP_SHADOW`로 남깁니다.

| 판정 | 해석 |
| --- | --- |
| `FIELD_REVIEW_ELIGIBLE` | `FIELD` 비교 결과를 승인 근거와 독립 라벨에 연결해 현장 승격 심사에 제출할 수 있습니다. |
| `KEEP_SHADOW` | 승격을 보류합니다. 합성 리허설은 이 판정으로 남기고 실행 절차와 보고서 형식을 확인하는 데 사용합니다. |

보고서의 적격 판정은 승격 심사의 입력입니다. 심사자는 승인 근거와 표본 범위를 함께 확인합니다. 평가가 끝난 뒤에도 운영 모드는 SHADOW입니다.
