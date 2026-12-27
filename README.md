# Aegis Insight

**Aegis Insight는 여러 장비 모듈의 신호를 기록하고, 이상 징후를 로컬 AI의 예측 및 원본 데이터와 대조하는 읽기 전용 작업대입니다.** 운영자는 같은 시점의 신호를 비교하고, 판단을 보류한 이유와 추가로 확인할 근거를 살펴볼 수 있습니다.

수집·기록·재생은 장비와 모듈별로 분리합니다. 진단은 각 장비에서 확인할 수 있는 신호와 단위, 운전 조건에 맞는 프로필을 사용합니다. 첫 예제는 가상의 유량·압력 루프입니다. [합성 모듈 설정](config/modules.example.json)과 [진단 프로필 설계](docs/EQUIPMENT_AI_V4_DESIGN.md#장비별로-먼저-만드는-명세)에서 공통 기능과 개별 검증 범위를 확인할 수 있습니다.

[Stageshow 데모 다운로드](https://github.com/KIMJINWOO0548/Aegis/raw/refs/heads/main/docs/demo/aegis-insight-demo.html) · [브라우저 데모 안내](docs/demo/README.md) · [최신 소스 실행](START_HERE.md) · [Windows x64 릴리스](https://github.com/KIMJINWOO0548/Aegis/releases/latest)

[![합성 모듈 두 개를 비교한 뒤 T599의 진단 근거 네 가지와 원본 바이트, 직전 패킷 해시를 확인하는 시연](docs/demo/aegis-insight-demo.gif)](docs/demo/README.md)

GIF는 브라우저 데모의 여섯 장면을 요약합니다. [정지 화면](docs/demo/aegis-insight-preview.png)으로 보거나 [HTML 파일](docs/demo/aegis-insight-demo.html)을 내려받아 원하는 단계에서 멈춰 보세요. 실장비 연결 없이 미리 계산한 합성 기록을 재생합니다.

## 장비 진단 실험실

**현재 어떤 신호가 달라졌는지**와 **5초 뒤 유량 위험 점수가 얼마인지**를 구분합니다. 예를 들어 합성 기록 03의 마지막 틱에서 예측 점수는 `0.063`입니다. 같은 기록에서 주 유량계는 기준계보다 낮았고 공급압도 예상보다 낮았습니다. 낮은 예측 점수만 보고 현재의 이탈을 무시하지 않습니다.

![실제 Diagnosis Lab에서 유량계·공급압·하류 부하·밸브 응답을 대조한 점검 결과](docs/demo/diagnosis-lab-review.png)

`main`의 **Diagnosis Lab → 점검 순서**에서 기록 03과 시드 1701을 열어 보세요. 두 신호만 검토하면 세부 판단을 보류합니다. 네 가지 근거를 모두 확인하면 관측한 현상과 일치하는 후보를 표시합니다. 물리적 고장 원인은 추가 확인이 필요합니다.

**조치 검토 초안**을 펼치면 유량계 편차와 공급압 저하의 점검 방법, 반증 조건, 회복 확인 방법을 각각 검토할 수 있습니다. 의견은 JSON으로 기기에 저장합니다. [비교 설계와 판단 기준](docs/EQUIPMENT_AI_INCIDENT_REVIEW.md)에서 조치 검토와 실제 회복을 구분하는 방법을 설명합니다.

- [실제 작업대의 사건 분석](docs/demo/diagnosis-lab.png) · [모바일 판단 보류 화면](docs/demo/diagnosis-lab-mobile.png) · [점검 재현 방법](docs/DEMO_GUIDE.md)
- [로컬 예측 모델](docs/LOCAL_FLOW_AI_V2_DESIGN.md)과 [관측 근거 비교](docs/EQUIPMENT_AI_V4_FLOW_PROFILES.md)는 `SHADOW`로 유지합니다. 장비 명령을 내리거나 기존 경보를 변경하지 않습니다.
- [합성 재생 72건](docs/EQUIPMENT_AI_V4_FLOW_PROFILES.md#같은-기록과-후보로-비교)에서 시계열 현상이 64건 일치했고 약한 변화 8건은 보류했습니다. 현장 정확도와 [60 Hz 입력에서의 브라우저 60 FPS](docs/EQUIPMENT_AI_V4_FLOW_PROFILES.md#실시간-화면의-프레임과-송신-주기)는 검증이 남아 있습니다.

## Windows 작업대

[Windows 작업대 원본 캡처](docs/images/windows-workbench/aegis-main.png) · [동반 모드](docs/WINDOWS_COMPANION.md) · [릴리스 시연 범위](docs/PORTFOLIO_WINDOWS.md). 아래 화면은 이전 Windows 배포 후보에서 촬영했습니다. 릴리스와 최신 소스는 제공 기능이 다를 수 있습니다.

### 읽기 전용 오버레이

![Aegis 오버레이의 합성 유량과 고정한 압력, 전류, 온도, 밸브 피드백](docs/images/windows-workbench/aegis-overlay.png)

장비를 조작하는 화면을 사용하는 동안에도 Aegis에서 고정한 신호의 값과 시각을 확인할 수 있습니다. 오버레이를 켰을 때 작업대가 전경을 유지하는 동작을 Windows에서 확인했습니다. [작업대와 오버레이를 함께 연 화면](docs/images/windows-workbench/aegis-workbench-with-overlay.png)

### 주요 작업

- **수집 상태 확인.** 모듈별로 실제 값 0, 누락, 오래된 값, 다시 불러온 이력을 구분합니다. 선택 태그의 시각과 추세를 확인하고 원본 이력을 엽니다.
- **사건 조사.** 경고의 근거 신호를 확인하고 운영자 확인을 남깁니다. 앱을 다시 열어 같은 사건과 이전 세션의 원본을 찾아볼 수 있습니다.
- **이력 분석과 진단.** 합성 보관 기록에서 유량 예측 방식의 오차를 비교하고, 상태와 건수만 담은 진단 JSON을 로컬에 저장합니다.

## 실행과 검증

[Windows x64 포터블 ZIP](https://github.com/KIMJINWOO0548/Aegis/releases/latest)을 로컬 폴더에 풀고 마이크로소프트 Edge WebView2 Runtime이 준비된 PC에서 `Aegis.cmd`를 실행합니다. 합성 수집기 두 개로 수신·보관·작업대를 확인할 수 있습니다. [실행, 저장 위치, 사용자별 설치 안내](scripts/windows_release/README.ko.md).

기본 브랜치의 검사 결과는 [Windows CI](https://github.com/KIMJINWOO0548/Aegis/actions/workflows/windows-ci.yml?query=branch%3Amain)와 [Linux 보관 CI](https://github.com/KIMJINWOO0548/Aegis/actions/workflows/posix-archive-ci.yml?query=branch%3Amain)에서 확인할 수 있습니다. 날짜별 개발 결과와 이전 하이브리드 실행 절차는 [이전 개발 및 검증 기록](docs/DEVELOPMENT_HISTORY.md)에 있습니다.

Windows에서는 합성 신호의 원본을 로컬 NTFS 경로에 저장합니다. [Windows 설정과 보관 기록](scripts/windows_release/README.ko.md#설정과-보관-기록)에서 데이터 위치와 지원 범위를, [아카이브 백업·복원 안내](docs/ARCHIVE_BACKUP_20261109.md)에서 백업 도구의 실행 조건을 확인할 수 있습니다. 실제 설비 연결은 검증 범위 밖입니다.

## 코드와 증거

- 수집 계약·페이지 검증: [collector.py](src/aegis/collector.py)
- 트랜잭션 저장·커서·중복 처리: [archive.py](src/aegis/archive.py)
- 모듈 프로세스 경계와 요약 검증: [module_worker.py](src/aegis/module_worker.py), [processes.py](src/aegis/processes.py)
- 품질 검사와 개발용 EWMA: [evaluation.py](src/aegis/evaluation.py)
- 화면과 API 연결: [DesktopApiClient.cs](src/Aegis.Desktop/DesktopApiClient.cs), [MainWindow.xaml.cs](src/Aegis.Desktop/MainWindow.xaml.cs)
- 저장·재생 회귀 사례: [test_archive.py](tests/test_archive.py), [test_replay_collector.py](tests/test_replay_collector.py)

설계 선택, 시험 범위, 알려진 한계와 인터뷰 토론 주제는 [docs/PORTFOLIO.md](docs/PORTFOLIO.md)에 정리했습니다.
