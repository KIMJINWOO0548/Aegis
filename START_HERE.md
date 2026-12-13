# Aegis Insight 시작 안내

Aegis Insight는 산업 장비의 신호를 모듈별로 수집하고, 이상 징후를 발견한 시점의 원본과 진단 근거를 함께 검토하는 읽기 전용 작업대입니다. 공개 예제는 가상의 유량·압력 계통을 사용합니다. 로컬 AI는 `SHADOW` 모드에서 판단 근거만 제공합니다. 장비 제어와 기존 경보는 그대로 유지합니다.

## 먼저 볼 화면

| 목적 | 시작 방법 | 확인할 내용 |
|---|---|---|
| 설치 없이 흐름 보기 | [Stageshow 브라우저 데모](docs/demo/README.md)의 HTML을 내려받아 열기 | 두 모듈 비교 → 이상 패킷 선택 → AI 근거 확인 → 원본 바이트와 해시 대조 |
| Windows에서 직접 수집하기 | [Windows 실행 안내](scripts/windows_release/README.ko.md)에 따라 `Aegis.cmd` 실행 | 합성 수집기 두 개의 신호, 오버레이, 로컬 보관 이력 |
| 최신 진단 기능 재현하기 | 아래 절차로 `main`을 빌드한 뒤 **Diagnosis Lab → 점검 순서** 열기 | 내장 합성 기록의 유량계·공급압·하류 부하·밸브 근거를 확인하며 후보와 보류 사유 비교 |

브라우저 데모는 정해진 장면을 재생합니다. 배포된 Windows 패키지의 기능은 릴리스 시점에 따라 다릅니다. [데모 가이드](docs/DEMO_GUIDE.md)에서 각 화면의 확인 범위와 이전 WPF 시연을 구분해 볼 수 있습니다.

## 소스에서 최신 작업대 실행하기

Windows에서 PowerShell 7 이상, Python 3.12, .NET SDK 10.0.401, Node.js 22.18 이상, pnpm 10.17.1, WebView2 Runtime을 준비합니다. 저장소 루트에서 실행하세요. Python을 자동으로 찾지 못하면 첫 명령에 `-PythonPath`와 실행 파일 경로를 추가합니다.

~~~powershell
.\scripts\setup.ps1
.\scripts\verify.ps1
.venv\Scripts\python.exe scripts\run_hybrid_demo.py --count 3 --scenario NOISY-FLOW --seconds 120
~~~

`verify.ps1`은 시험과 Release 빌드를 수행합니다. 마지막 명령은 세 모듈을 120초 동안 실행합니다. 첫 모듈에 잡음 시나리오를 적용하고 나머지 두 모듈은 정상 입력으로 둡니다. [하이브리드 작업대](docs/HYBRID_DASHBOARD.md)의 실시간 수집 기록은 실행별 SQLite에 남습니다. 진단 실험실은 실시간 입력과 별도로 고정된 합성 기록을 재생합니다.

## 검증 범위

- [합성 모듈 설정](config/modules.example.json)과 [수집 구조](docs/PORTFOLIO.md)에서 원본 수집과 프로필별 진단을 구분합니다.
- [시계열 비교](docs/EQUIPMENT_AI_V4_FLOW_PROFILES.md)에서 합성 72건 중 64건의 세부 현상이 일치했고 8건은 판단을 보류했습니다. 현장 고장 원인 판별 성능은 아직 검증하지 못했습니다.
- [실시간 화면 시험](docs/EQUIPMENT_AI_V4_FLOW_PROFILES.md#실시간-화면의-프레임과-송신-주기)에서 송신기가 목표 주기를 충족하지 못해 60 Hz 입력에서 60 FPS 유지는 미확인입니다.
- 이전 시험 자료는 [원시 수집](docs/DURABLE_INGESTION_REPORT.md), [잡음과 짧은 변화](docs/SIGNAL_REVIEW.md), [수집 성능](docs/PERFORMANCE.md), [설치 재현](docs/REPRODUCIBILITY.md)에 있습니다.
