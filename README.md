# agent-sandbox-cxl

에이전트 sandbox VM의 대기 길이에 따라 메모리를 DRAM, 공유 CXL, 디스크에 배치한다.
서버 사이의 메모리 불균형은 공유 CXL pool로 다루고, CPU 불균형은 명령 사이에 VM 실행을 다른 서버로 옮겨 다룬다.
설계와 실측 결과는 [연구 문서](docs/RESEARCH.md)에 있다.

## 저장소 구조

```text
patches/firecracker/   Firecracker 95f868c8 기반 패치
patches/linux-host/    CXL 고정 용량과 KVM EPT 재사용 패치
patches/linux-guest/   게스트 커널 패치와 설정
host/e2pool/           공유 CXL을 관리하는 호스트 커널 모듈
host/daemon/           DSA 복사, 페이지 반납, DRAM 예산을 맡는 pvcopyd-fleet
guest/                 게스트 초기화와 initramfs 구성
runner/                서버별 VM 실행기
harness/               두 서버의 trace 재생기
traces/                trace와 실행 목록 생성기
analysis/              느려짐, 메모리 계층, snapshot 분석기
scripts/               빌드와 실행 스크립트
docs/                  연구 문서와 측정 결과
```

## 빌드와 실행

[`scripts/build.sh`](scripts/build.sh)로 패치와 실행 구성 요소를 빌드한다. 서버와 실제 이미지를 준비한 뒤 `scripts/run-*.sh`에서 실험에 맞는 실행 스크립트를 고른다.

명령은 [scripts/README.md](scripts/README.md) 참고.
