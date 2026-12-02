# 두 실서버의 강제 cross-node context switch

bud05와 bud04가 공유 CXL을 매핑한 실장비에서 실제 SWE 이미지 VM [실측] 64대를 template snapshot으로 복원했다. [실측] 1회 실행에서 재생기가 정해진 명령 경계의 도착 서버를 번갈아 선택했다. 양쪽 커널의 게스트·장치 쓰기 기록을 사용하고, 도착 서버가 EPT(Extended Page Tables, 게스트 물리 주소를 서버 물리 주소로 바꾸는 표)를 재사용하는 경로를 썼다.

- [실측] 강제 이동 262번이 완료됐다. 출발 VM이 멈춘 뒤 도착 서버가 재개를 요청하기까지의 중앙값은 [계산] 5.590~6.150 ms였다. 두 서버 시계의 차이 때문에 이동마다 구한 하한과 상한의 중앙값을 적었다.
- 실행에서 [실측] VM 실패는 0대였고, 명령 [실측] 3,163개 중 73개의 종료 코드가 기록과 달랐다. 이 실행에서 확인한 범위는 강제 이동의 정지 구간이다.

원자료는 `/Serverless/agent-sandbox-cxl/wt48/61/physical/runs/20261129T174715Z-717819-two-host/`의 `events.jsonl`과 `results.json`이다. 이미지와 명령은 `/Serverless/agent-sandbox-cxl/wt48/61/main64.json`에 있다. 시계 오차를 반영한 정지 시간은 [두 서버 재생 분석기](../../../analysis/policy_compare.py)로 다시 계산했다.
