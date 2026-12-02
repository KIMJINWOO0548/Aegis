# Aegis Insight 브라우저 데모

[데모 HTML 파일](aegis-insight-demo.html)을 다운로드해 브라우저에서 엽니다. GitHub에서는 파일 화면의 다운로드 버튼을 사용하세요. 다운로드한 파일은 서버 없이 열 수 있습니다.

합성 공급 압력이 임계치를 넘으면 작업자가 스트림을 일시정지하고 이상 패킷을 선택합니다. HEX 바이트와 대응하는 ASCII 문자가 함께 강조된 뒤, 해시 체인에 `VALID`가 표시됩니다. **다시 재생**으로 처음부터 볼 수 있고, **결과 보기**로 마지막 장면을 바로 열 수 있습니다.

![패킷 04218의 해시 체인을 확인한 데모 결과](aegis-insight-preview.png)

## 소스와 빌드

React 데모는 실제 작업대의 Canvas 차트를 재사용하고, Stageshow의 Stage와 커서 동작으로 합성 시나리오를 재생합니다. 이 시나리오에서 표시하는 값과 패킷은 데모용으로 정의했습니다. [React 소스](../../ui/demo/main.tsx) · [Stageshow 소스 및 MIT 라이선스](https://github.com/benjitaylor/skills/tree/299140fafd08df55a9c234e610c3f64af3f45531/stageshow)

저장소의 UI 개발 의존성이 준비된 환경에서 저장소 루트에서 실행합니다.

```sh
node ui/demo/build.mjs
```
