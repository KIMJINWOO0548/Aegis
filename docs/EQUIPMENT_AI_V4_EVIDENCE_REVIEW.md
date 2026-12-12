# 장비 AI v4 설계 재검토 근거

2026-12-13 · [설계 결정과 시험 기준](EQUIPMENT_AI_V4_DESIGN.md) · [기존 v3](EQUIPMENT_CONTROL_AI_V3_DESIGN.md) · [기준 코드 fe72693](https://github.com/KIMJINWOO0548/Aegis/commit/fe726937db73ed2862cd738d43c80300231f4023)

**가장 중요한 발견은 센서 드리프트가 제어 방향의 해석까지 뒤집을 수 있다는 점이다.** 현재 가상 플랜트에서 유량계는 목표보다 낮게 읽혔고 물리 참값은 목표보다 높았다. 이 상태에서는 ‘부족한 유량을 올린다’는 처방이 타당한지 유량계 하나만으로 판단할 수 없다. 공개판에는 센서 신뢰도, 공정 이상, 원인, 회복 판정을 나누는 기능부터 넣는다.

## 1. 같은 장면을 다시 계산했다

[기존 폐루프 원본](evidence/equipment-ai-v3-closed-loop.json)과 [실험 코드](../scripts/benchmark_equipment_ai_v3.py)의 13개 시나리오 × 3개 시드 × 3개 군을 사용했다. 코드의 고정 PID, 지속 초과, v3를 그대로 두었다. 가상 시간 20초, 60Hz, 사건 창은 틱 180 이상 600 미만이다. **실험 단위는 독립 시나리오와 시드다.** 연속한 1,260틱을 독립 사건 1,260건으로 세지 않는다.

### 같은 관측에서의 원인 판별

고정 PID 군에서 원인 추론기가 본 관측을 분석했다. 기대 원인 출현은 해당 창에서 한 번이라도 지정 클래스가 나왔다는 뜻이다. 실험 이름과 기대 원인이 없거나 복합 원인이 단일 라벨로 표현되지 않는 시나리오는 단일 정답률에 넣지 않는다.

| 시나리오 | 기대 원인 출현 실행 | 정상 지속 판정 틱 | 판단 미해결 틱 | 클래스 없음 틱 | 해석 |
| --- | ---: | ---: | ---: | ---: | --- |
| 센서 드리프트 | 0/3 | 1,183 | 77 | 0 | 93.9%의 사건 틱에서 `NORMAL_STEADY`. 완만한 계측 오류를 정상으로 해석하는 문제 |
| 센서 편향 | 0/3 | 546 | 714 | 0 | 하류 부하와 구분할 독립 증거 필요 |
| 센서 결측 | 0/3 | 0 | 0 | 1,260 | 신호 품질 보류. 결측만으로 하드웨어 고장을 지목하지 않는 동작은 보존 |
| 하류 부하 급변 | 0/3 | 345 | 915 | 0 | 하류 측 압력이나 독립 관측의 추가 가치 평가 필요 |
| 중간 공급압 저하 | 3/3 | 0 | 48 | 0 | 원인 가설이 등장한 뒤 유지된 시간도 확인 |
| 공급압 변동 | 3/3 | 115 | 768 | 0 | 최초 일치만으로는 긴 판단 공백을 놓친다. |
| 밸브 지연 | 3/3 | 426 | 302 | 0 | 하류 부하도 동시에 주입돼 단일 밸브 고장 시험으로 쓸 수 없다. |
| 밸브 고착 | 3/3 | 65 | 142 | 0 | 같은 복합 외란 한계가 있다. |
| 즉시 트립 수준 공급압 저하 | 0/3 | 0 | 324 | 936 | 3회 모두 주입과 트립이 틱 180에서 겹쳤다. 선행 개입 기회가 없었다. |

행별 전체는 1,260틱이다. 표에 없는 나머지 틱은 구체적인 원인 클래스에 해당한다. [진단기](../src/aegis/equipment_diagnosis.py#L270)는 지정된 단일 측정값의 `BAD`에는 채널 이상 근거를 줄 수 있다. `MISSING`은 품질 보류로 처리한다. [가상 센서](../emulators/Aegis.Emulator/aegis_emulator/plant.py#L542)는 편향과 드리프트가 있어도 숫자를 제공한다. `GOOD`만으로 계측 정확성을 보증할 수 없다.

### 추가 실험에서 확인한 방향 반전

`sensor-drift`를 기존 PID로 재생했다. 각 틱에서 다음 스텝을 실행하기 전 같은 시점의 관측과 채점 전용 참값을 대조했다. 두 편차의 부호는 모두 **유량 − 목표**다. 마지막 1초는 주입 해제 직전 틱 540~599다.

| 시드 | 마지막 1초 평균 관측 편차 (L/min) | 같은 구간 평균 참값 편차 (L/min) | 관측 < 목표 < 참값 | 사건 전체 중 정상 판정과 참값의 상방 이탈이 겹친 틱 |
| --- | ---: | ---: | ---: | ---: |
| 1701 | −0.9914 | +1.2807 | 60/60 | 280/420 |
| 2897 | −0.9927 | +1.2803 | 60/60 | 284/420 |
| 3923 | −0.9922 | +1.2803 | 60/60 | 283/420 |

세 실행의 마지막 1초 **180틱 전부**에서 방향이 반대였다. 전체 주입 구간 중 847틱에서 물리 유량이 목표보다 0.25 L/min 넘게 높았고 진단은 정상 지속이었다. 0.25는 기존 실험의 정착 허용폭을 빌린 분석 기준이다. 실제 설비의 안전 한계로 쓸 수 없다. 이 세 실행에서 v3가 잘못된 수치 보정을 실제로 보냈다는 뜻도 아니다. 이 결과를 발견한 시드는 차기 개발 회귀용으로 고정하며 새 보류셋으로 재사용하지 않는다.

### 모의 보정의 실효성

[실험의 검토와 적용](../scripts/benchmark_equipment_ai_v3.py#L257) 및 [가상 플랜트](../emulators/Aegis.Emulator/aegis_emulator/plant.py#L371)에서 제안과 실제 적용은 다른 값이다. `PID_V3`가 실제 입력을 적용한 6개 실행만 같은 시드의 PID와 짝지었다.

| 조건 | 실제 반영 | PID 대비 사건 시작 기준 정착시간 |
| --- | ---: | --- |
| 공급압 저하, 시드 1701·3923 | 각 3회 | 각각 13.583333초로 동일 |
| 공급압 저하, 시드 2897 | 3회 | 13.600000 → 13.583333초. 1틱 단축 |
| 공급압 변동, 세 시드 | 각 3회 | 모두 7.066667초로 동일 |

18건 모두 요청은 1.5%p였으나 실제 적용량은 약 0.405~1.232%p였다. 모든 제안의 예상 유량 증가 구간은 0.06~0.24 L/min으로 같았다. 예측 시점과 개별 무개입 대조가 없어 이 구간의 정확성은 평가할 수 없다. 세 군 모두 트립 3회, 미정착 12회, v3의 기준 PID 대비 추가·방지 트립은 각각 0회다. 기존 시험의 정상 노출은 군별 270초다. 장기 오조작률과 안전성을 주장할 근거가 부족하다.

### 현행 시험에서 바꿀 조건

| 코드 근거 | 현재 시험이 답하지 못하는 질문 | v4의 대조 실험 |
| --- | --- | --- |
| [시나리오](../scripts/benchmark_equipment_ai_v3.py#L70) | 밸브 지연과 고착에서 명령을 움직이게 만든 동시 부하가 없을 때도 구분할 수 있는가 | 단독·동시·시차·무자극 조건을 분리한다. 무자극에서 잠재 고장 부재를 단정하면 실패다. |
| [시험 ID와 승인](../scripts/benchmark_equipment_ai_v3.py#L188), [워커 경로](../src/aegis/collector.py#L561) | 시험은 설정 전환 시각을 알려 주지만 워커에는 동일한 승인 근거가 없다. | 외부 승인 이벤트 유무를 짝지어 검사한다. 시나리오·시드로 만든 식별자는 특징에서 빼고 평가자가 불투명 ID를 발급한다. |
| [플랜트 신호 생성](../emulators/Aegis.Emulator/aegis_emulator/plant.py#L503) | 전류·온도가 가상 참유량의 함수라면 새 AI가 생성기 산식만 역산한 것은 아닌가 | 파생 출처를 표시한다. 채널 제거, 독립 노이즈, 다른 생성기, 공통 센서 고장으로 검증한다. |
| [실험 가드](../scripts/benchmark_equipment_ai_v3.py#L257) | 가상 트립 참값과 고정 250ms 승인에 의존한 효과가 지연·거절 시 유지되는가 | 플랜트의 최종 보호는 독립 유지한다. 후보 정책에는 게시된 상태만 전달하고 미확인 시 보류한다. |
| [최초 정착 계산](../scripts/benchmark_equipment_ai_v3.py#L169) | 값이 잠깐 들어왔다가 다시 벗어나거나 센서가 사라져도 해결된 것으로 보이는가 | 최초 정착·마지막 이탈·관측 가능 시간·원인 제거·재발을 각각 기록한다. |

## 2. 다른 제품과 같은 문제를 어떻게 비교할 것인가

공식 제품 설명과 개별 사례에서 확인한 기능을 시험 과제로 바꿨다. 공급사의 효과 수치, 서로 다른 업종의 성과, 공개 설명에 없는 기능은 순위에 쓰지 않는다. 모든 외부 제품과의 동조건 성능 비교는 **미측정**이다.

| 공개 근거 | 공개된 기능 | Aegis가 같은 조건에서 증명해야 할 점 |
| --- | --- | --- |
| [Control Station PlantESP 사용자 안내](https://help.controlstation.com/s/article/PlantESP-User-Guide) | 고착 가능성과 크기, 진동, 출력 이동량, 운전 중 설정 변화에 따른 모델 검토 | 같은 진동을 만든 고착·외란·정상 전환을 분리한다. 자극이 부족한 경우의 오단정까지 잰다. |
| [Seeq 진동 원인 사례](https://www.seeq.com/resources/use-cases/root-cause-oscillation-diagnosis/) | 중복 신호 제거, 통계적 인과 지도, 전파 경로 추적 | 동일 공급원을 공유한 모듈에서 최초 증상과 원인 설비를 구분한다. 숨은 공통 원인과 시계 오차를 주입한다. |
| [Aperio DataWise](https://aperio.ai/platform/) | 태그별 정상 패턴과 여러 신호의 관계 이상 탐지 | 센서와 실제 공정 고장을 교차 오인한 비율, 복원치가 실제 이상을 가린 비율을 공개한다. |
| [PDF Solutions Exensio Process Control](https://www.pdf.com/products/exensio-analytics-platform/modules/process-control/) | 반도체 FDC, 공정·계측 변화, 예방정비 및 소모품 사건 분석 | CMP 단계·챔버·소모품 수명별 오탐과 제품 품질 영향, 계측 지연을 포함한 검증을 수행한다. |
| [Oden Process AI](https://help.oden.io/process-ai/process-ai) | 제품과 라인별 조건 추천, 오프라인 품질 시험과 실시간 입력을 이용한 예측 | 같은 품질 기준에서 조치 후보의 효과와 불확실성, 차후 확보된 실제 계측값과의 차이를 보고한다. |
| [Augury Reliability Expert](https://www.augury.com/solutions/cr/) | 전문가 검토, 진단, 수리 계획과 작업지시 초안 | 추천의 적합성, 첫 확인으로 잘못된 가설을 배제한 비율, 동일 부하 복귀 후 오종결과 재발을 측정한다. |
| [Imubit Platform](https://imubit.com/product) | 운전 제약을 반영해 APC·DCS와 연계하는 폐루프 최적화 | Aegis는 가상 실험에서만 개입을 비교한다. 무개입 대비 최악 손실, 다른 모듈로 전가한 영향, 거절·지연까지 계산한다. |

직접 비교가 가능해지면 제품명·버전·허용 입력·전문가 참여·튜닝 시간·라벨 접근·컴퓨팅 사양을 시험 전에 공개한다. 동일 원본을 받는 **진단 비교**, 동일 가상 외란의 **정책 비교**, 같은 난이도의 사건을 교차 배정하는 **사용자 과업 비교**를 분리한다. 공급사 기능을 흉내 낸 자체 모델은 내부 기준선이라고 표시한다. 상대 제품의 실제 출력을 얻지 못한 항목은 승패를 내지 않는다.

## 3. 연구를 설계 결정으로 연결한다

| 자료 | 채택할 내용 | 제한과 확인 방법 |
| --- | --- | --- |
| [Fault Diagnosis Toolbox](https://faultdiagnosistoolbox.github.io/about/) | 방정식과 관측의 구조에서 검출 가능성과 고장 간 구별 가능성을 먼저 검토 | 구조적으로 구분돼도 잡음과 약한 자극에서는 실패할 수 있다. 실제 잔차 분리 시험을 추가한다. |
| [Runge, PCMCI+](https://proceedings.mlr.press/v124/runge20a.html) | 시간 지연과 같은 시각의 관계를 분리해 오프라인 후보 경로를 찾는다. | 관측하지 못한 공통 원인이 있으면 인과충분성 가정이 깨질 수 있다. 자동으로 물리 그래프에 올리지 않는다. |
| [Budhathoki 외, ICML 2022](https://proceedings.mlr.press/v162/budhathoki22a.html) | 물리 그래프와 함수 모형을 명시하고 이상 기여도를 계산한다. | 변수 기여율은 부품 고장의 확정 확률과 구별한다. 그래프를 바꿔 순위 안정성을 확인한다. |
| [Weilbach 외, 동적 시스템의 반사실 RCA](https://arxiv.org/abs/2406.08106) | 특정 하위 계통의 동작을 정상 모형으로 바꾼 가상 분기로 원인 가설을 검사한다. | 사전 공개 논문의 방법 가설이다. 독립 플랜트 및 공개 실험을 통과하기 전에는 모형 내부 설명으로 표시한다. |
| [Breese·Heckerman, 판단과 실험을 결합한 고장 해결](https://arxiv.org/abs/1302.3563) | 추가 관측과 조치 후 결과를 순차적으로 이용한다. | 공개판의 후보는 이미 허용된 읽기·기록 확인에 한정한다. 능동 실험은 가상 플랜트에서만 한다. |
| [Bruns-Smith, ICML 2021](https://proceedings.mlr.press/v139/bruns-smith21a.html) | 관측 이력의 숨은 교란과 정책 평가 편향을 명시한다. | 정비가 시행된 이력이 더 심각한 사건에 몰릴 수 있다. 전후 비교로 인과적 개선을 선언하지 않는다. |
| [Rawlings·Mayne·Diehl, MPC](https://sites.engineering.ucsb.edu/~jbraw/mpc/index.html) | 제약, 미래 경로, 입력 변화 비용을 포함한 모형 예측 제어를 가상 비교군으로 둔다. | 정책 설계 모형과 채점 플랜트를 분리하고 모형 오차·해 없음·기한 초과를 시험한다. |
| [NIST의 CMP 가상 계측 연구](https://www.nist.gov/publications/comparative-study-semiconductor-virtual-metrology-methods-and-novel-algorithmic) | 적은 계측 라벨, 드리프트와 불확실성을 고려해 품질 확인 우선순위를 정한다. | 실제 검사 생략이나 레시피 변경에 사용하지 않는다. 독립 계측이 들어온 뒤에만 오차를 채점한다. |
| [Zaffran 외, ICML 2022](https://proceedings.mlr.press/v162/zaffran22a.html) | 시간 의존성이 있는 예측 구간의 포함률과 폭을 별도 검증한다. | 전체 포함률이 좋아도 운전 단계별로 다시 본다. 미검증 분포에 보장을 약속하지 않는다. |
| [Kim 외, AAAI 2022](https://arxiv.org/abs/2109.05257) · [Tatbul 외, NeurIPS 2018](https://proceedings.neurips.cc/paper/2018/hash/8f468c873a32bb0619eaeb2050ba45d1-Abstract.html) | 사건 단위 최초 감지와 구간별 지속·분절을 함께 평가한다. | 한 틱의 적중으로 전체 사건을 맞힌 것으로 바꾸지 않는다. 중복 감지와 알림 폭주를 별도 집계한다. |

## 4. 검증 데이터마다 답할 수 있는 질문이 다르다

| 자료 | 평가 과제 | 분할과 누수 차단 |
| --- | --- | --- |
| Aegis 독립 합성 플랜트 | 센서 오류, 공통 외란, 승인된 전환, 고장 제거, 재발과 정책 효과 | 개발용 3시드 제외. 플랜트 계열·계수·고장 조합·외란 시드 단위로 보류한다. |
| [UCI 447 유압 시험대](https://archive.ics.uci.edu/dataset/447/condition%2Bmonitoring%2Bof%2Bhydraulic%2Bsystems) | 2,205개 60초 주기의 압력 100Hz·유량 10Hz·온도 1Hz, 고장 조건과 심각도 구별 | 연속 운전 블록과 조건 조합을 보류한다. 안정 플래그·라벨은 입력에서 뺀다. 주기 라벨로 초 단위 선행시간을 채점하지 않는다. |
| [Fraunhofer causRCA](https://zenodo.org/records/15876410) | 공장 정상 운전 170개와 HIL 고장 100개, 19개 시나리오의 원인 변수·진단명·경로 | 냉각·유압·프로브의 실행과 시나리오를 분리한다. 출처만으로 정답을 맞힐 수 있는지 대조한다. 게시 시각으로 물리적 미세 선후를 확정하지 않는다. |
| [Causal Chamber 풍동 압력 제어](https://github.com/juangamella/causal-chamber/blob/main/datasets/wt_pressure_control_v1/README.md) | PID 압력 유지 중 조건 변화의 반응 방향, 지연, 예측 오차 | 실험 전체를 보류하고 미래 관측을 가린다. 풍동에서 검증한 방법의 한계를 명시한다. |
| [PHM Society 2016 CMP 과제](https://phmsociety.org/wp-content/uploads/2016/05/PHM16DataChallengeCFP.pdf) | CMP 제거율의 가상 계측 가능성 | 원본 입수 가능성·사용 권리·실제 제공 필드부터 확인한다. 웨이퍼와 운전 시간 순서로 분리하고 제공되지 않는 품질 항목은 미평가한다. |
| 승인된 현장 자료 | 작업자의 최초 적시 판단, 독립 정비 확인, 정상시간당 오경보, 결과와 재발 | [기존 승인 절차](LOCAL_FLOW_AI_FIELD_HOLDOUT_RUNBOOK.md)와 별도 RCA·조치·회복 라벨이 필요하다. 현재 미확보다. |

공개 자료는 이번에 설명과 적용 범위를 검토했다. 원본을 내려받아 모델을 학습하거나 성능을 측정하지 않았다. 향후 반입 시 버전·출처·권리·검증용 해시·제외 사유를 남기고, 각 데이터에 맞는 독립 입력 어댑터와 학습을 적용한다. Aegis 유량 모델을 다른 기계에 그대로 대입한 수치를 비교하지 않는다.

## 5. 수치 재현 절차

저장소 루트와 기존 프로젝트 가상환경, jq를 사용한다. 아래 세 블록은 제품 파일이나 원본 보고서를 덮어쓰지 않는다. 이번 재실행은 새 장시간 부하 시험과 분리해 메모리에서 수행했다.

### 전체 폐루프 재실행

재실행 117개와 기준 JSON 전체를 동일 jq로 키 정렬하고 바깥 공백을 제거한 뒤 비교했다. 두 결과의 SHA-256은 모두 `cb56c34ce656ea91396bf43175c6f6ae05afa878c65ae5966b05d79b64b4a8ad`였다. 이 해시는 정규화한 비교 결과에만 적용한다. 원본 파일의 Git blob은 `7c320255ea64e01136193fea6db5d579f5d97b13`이다.

```powershell
@'
from scripts import benchmark_equipment_ai_v3 as b
from subprocess import check_output
from hashlib import sha256

def canonical(data):
    return check_output(["jq", "-cS", "."], input=data).strip()

reference = check_output(["jq","-cS",".","docs/evidence/equipment-ai-v3-closed-loop.json"]).strip()
replayed = b.build_report()
actual = canonical(b.canonical(replayed))
print(len(replayed["runs"]), sha256(actual).hexdigest(), sha256(reference).hexdigest(), flush=True)
assert actual == reference
'@ | & .\.venv\Scripts\python.exe -B -
```

### 기준 JSON에서 표와 보정 짝 확인

출력 순서상 `pairs`의 한 행은 시나리오·시드·PID 정착시간·v3 정착시간·적용 횟수다. `matching`은 기대 클래스가 설정된 시나리오에서만 읽는다.

```powershell
$f = "docs/evidence/equipment-ai-v3-closed-loop.json"
$filter = @'
[.runs[] | select(.arm=="PID")] as $base
| [.runs[] | select(.arm=="PID_V3" and .executedCorrections>0)] as $treated
| [$treated[].reviews[] | select(.appliedAdjustmentPct!=null and .appliedAdjustmentPct!=0)] as $actions
| {
    cases: ($base | group_by(.case) | map({
      name: .[0].case,
      total: length,
      matching: (map(select(.firstExpectedDiagnosisTick!=null))|length),
      steady: (map(.episodeDiagnosisClasses.NORMAL_STEADY // 0)|add),
      unresolved: (map(.episodeDiagnosisClasses.UNRESOLVED // 0)|add),
      none: (map(.episodeDiagnosisClasses.NONE // 0)|add),
      ticks: (map(.episodeDiagnosisClasses|[.[]]|add)|add),
      tripTicks: [.[].tripTick|select(.!=null)]
    })),
    pairs: [$treated[] as $t | $base[] | select(.case==$t.case and .seed==$t.seed)
      | [.case,.seed,.settledFromOnsetSeconds,$t.settledFromOnsetSeconds,$t.executedCorrections]],
    actions: ($actions|length),
    smaller: ([$actions[]|select(.appliedAdjustmentPct<.requestedAdjustmentPct)]|length),
    requests: ([$actions[].requestedAdjustmentPct]|unique),
    applied: ([$actions[].appliedAdjustmentPct]|[min,max]),
    gain: ([$actions[].proposal.expected_flow_gain_lpm]|unique)
  }
'@
jq -c $filter $f
```

### 관측과 참값의 방향 확인

출력은 시드·사건 틱 수·정상 지속 틱 수·마지막 1초 관측 편차 평균·참값 편차 평균·그 1초의 정상 지속 틱 수·방향 반전 틱 수·사건 전체의 정상 판정과 참값 상방 이탈 중첩 틱 수 순서다. `plant.truth`는 채점 계산에만 쓴다.

```powershell
@'
from scripts import benchmark_equipment_ai_v3 as b
from statistics import mean
from uuid import uuid5, NAMESPACE_URL

case = next(c for c in b.CASES if c.name == "sensor-drift")
for seed in b.SEEDS:
    plant = b.VirtualPlant(case.scenario, config=b.PLANT, seed=seed)
    rca = b.EquipmentDiagnosis()
    run = str(uuid5(NAMESPACE_URL, f"aegis-v3:{case.name}:{seed}"))
    samples = []
    for i in range(b.END):
        frame = plant.current
        at, ref, rows = b.data_frame(frame, run)
        result = rca.accept(rows, frame_ref=ref)
        if b.ONSET <= i:
            target = frame.signal("setpointFlowLpm").value
            e = frame.signal("actualFlowLpm").value - target
            truth_error = plant.truth.actual_flow_lpm - target
            samples.append((e, truth_error, result["faultClass"] == "NORMAL_STEADY"))
        plant.step()
    tail = samples[-b.HERTZ:]
    print(seed, len(samples), sum(s for _,_,s in samples),
          round(mean(e for e,_,_ in tail), 4), round(mean(e for _,e,_ in tail), 4),
          sum(s for _,_,s in tail),
          sum(e < 0 < t for e,t,_ in tail),
          sum(s and t > b.TOLERANCE_LPM for _,t,s in samples))
'@ | & .\.venv\Scripts\python.exe -B -
```
