# Aegis Insight · 장비 이상 신호 조사

[오프라인 HTML 다운로드](https://github.com/KIMJINWOO0548/Aegis/raw/refs/heads/main/docs/demo/aegis-insight-demo.html) · [정지 화면](aegis-insight-preview.png) · [여섯 장면 GIF](aegis-insight-demo.gif) · [실제 작업대에서 재현](../DEMO_GUIDE.md)

[HTML 파일](aegis-insight-demo.html)을 내려받아 브라우저에서 열면 첫 장면부터 한 번 재생됩니다. 상단의 각 단계를 선택하면 그 장면에 멈춥니다. **다시 재생**은 처음으로 돌아가고 **결과 보기**는 마지막 해시 대조 장면을 엽니다. 동작 줄이기를 사용하면 마지막 화면부터 표시되며 각 단계를 직접 선택할 수 있습니다.

![합성 모듈 MOD-02에서 유량계 편차와 공급압 저하를 대조하는 장면](aegis-insight-preview.png)

## 여섯 장면에서 확인할 내용

| 장면 | 확인할 내용 |
|---|---|
| 모듈 비교 | 비교용 정상 기록 `MOD-01`과 복합 이상 기록 `MOD-02`의 실측 유량을 확인합니다. |
| 이상 감지 | `T180`부터 유량이 낮아집니다. 6틱 연속 초과 기준으로 `T185`에서 두 현상이 감지됩니다. |
| 패킷 선택 | `T599`를 고정합니다. 두 근거만 직접 확인해 세부 판단을 보류합니다. |
| 진단 근거 | 하류 부하와 밸브 응답까지 확인합니다. 유량계 편차와 공급압 저하가 함께 나타났습니다. 물리적 원인은 추가 확인이 필요합니다. |
| 원본 대조 | 예시 바이트열 `MOD02\|F=9.062`에서 HEX `39`와 ASCII `9`의 위치를 비교합니다. |
| 해시 확인 | `T599`의 이전 해시 참조를 `T598`의 SHA-256과 대조합니다. `VALID`는 이 한 쌍의 일치만 의미합니다. |

## 점수와 관측의 차이

로컬 유량 모델의 `T599` 점수는 **0.063**입니다. [로지스틱 회귀 모델](../evidence/flow-risk-logistic-v1-model.json)이 5초 뒤의 위험에 대해 계산한 값입니다. 현재 고장의 확률이나 원인에 대한 확신도를 나타내지 않습니다.

현재의 이탈은 [합성 관측 기록](../evidence/equipment-ai-v4-residuals.json)과 [점검 결과](../evidence/equipment-ai-v4-flow-checks.json), [시계열 분석](../EQUIPMENT_AI_V4_FLOW_PROFILES.md)을 사용합니다. 이 사례에서는 주 유량계가 기준계보다 낮고 공급압도 예상보다 낮은 상태가 7초간 지속됐습니다. 예측 점수가 낮아도 현재의 이탈 근거가 그대로 표시됩니다.

- 두 모듈은 시드 `1701`로 생성한 별도 합성 실행 `normal-steady`와 `pressure-and-sensor`에 붙인 데모 이름입니다. 모델 입력은 60 Hz이고 차트는 6틱마다 한 점을 뽑아 마지막 관측을 덧붙였습니다. 표는 일부 틱만 발췌합니다.
- [재생 자료 생성기](../../scripts/build_demo_replay.py)가 Python에서 각 틱까지의 관측만 사용해 점수를 계산합니다. 브라우저는 [저장된 값](../../ui/demo/replay.json)을 읽습니다. 현장 데이터, 네트워크, 제어 권한이 필요하지 않습니다.
- HEX는 데모용 ASCII 패킷입니다. 해시는 이 바이트열에 대해 계산합니다. 실제 장비 프로토콜과 보관 파일 전체의 무결성 검증은 시연 범위 밖입니다.

## 실제 작업대

아래 캡처는 `main`에서 빌드한 React 작업대의 **Diagnosis Lab**입니다. 이 화면은 사용자가 직접 근거를 열고 순서를 바꿀 수 있습니다. [사건 분석](diagnosis-lab.png)과 [모바일 판단 보류 화면](diagnosis-lab-mobile.png)도 함께 확인하세요.

![기록 03 시드 1701의 근거 네 가지를 확인한 실제 작업대](diagnosis-lab-review.png)

## 재현

[Stageshow](https://github.com/benjitaylor/skills/tree/299140fafd08df55a9c234e610c3f64af3f45531/stageshow)의 Stage와 커서, [작업대의 2D Canvas 차트](../../ui/src/LiveSignalChart.tsx)를 사용합니다. [데모 소스](../../ui/demo/main.tsx)와 [MIT 라이선스](../../ui/demo/stageshow/LICENSE)는 저장소에 있고 독립 실행 HTML에도 라이선스 고지를 포함합니다.

프로젝트의 Python 환경과 UI 의존성을 준비한 뒤 저장소 루트에서 실행하세요. 저장된 자료로 HTML만 다시 만들 때는 `node ui/demo/build.mjs` 한 줄이면 됩니다.

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
python -m scripts.build_demo_replay
python -m pytest -q tests/test_demo_replay.py
node ui/node_modules/typescript/bin/tsc -p ui/demo/tsconfig.json
node ui/demo/build.mjs
```

[브라우저 검사](../../scripts/check_stageshow_demo.mjs)는 Chrome, Puppeteer를 포함한 Lighthouse 패키지와 FFmpeg를 사용합니다. `CHROME_PATH`는 Chrome 실행 파일, `LIGHTHOUSE_DIR`는 Lighthouse 패키지 폴더로 지정하고 `ffmpeg`가 PATH에 있는지 확인하세요.

```powershell
node scripts/check_stageshow_demo.mjs --output $env:TEMP
```

검사기는 데스크톱과 모바일에서 외부 요청을 차단하고 자동 재생·장면 이동·동작 줄이기·근거·바이트·해시 결과를 확인합니다. 실행마다 새 폴더에 장면별 PNG와 GIF를 저장합니다. GIF는 각 장면을 2.5초씩 보여주는 요약입니다. 커서 이동과 단계 선택은 HTML에서 확인할 수 있습니다.
