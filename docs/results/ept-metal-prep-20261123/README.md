# 물리 두 서버 EPT adopt 준비

코드 commit `c2a7c68`. 실제 모듈 적재·장치 조작·DAX mmap·VM·hop은 실행하지 않았다.
명령과 복구 절차는 [METAL.md](../../../implementation/virtual_machine/METAL.md), hash·점검 증거는 [summary.json](summary.json)이다.

현재 kernel용 KVM/Intel/mapper 세 모듈을 격리 tree에서 빌드했다. Modpost 미해결 symbol 0,
core CRC 불일치 0, Intel의 새 KVM CRC 202개·mapper의 2개가 일치한다.
현재 Niagara core header(mm_types 등 확장 포함)를 복사해 빌드했다.
Niagara build tree의 stamp 전후 find-newer 결과는 모두 비었다.

Firecracker와 guest를 재빌드하고 원본 SWE 3개·dirty/race 자산을 양쪽에 포장했다.
20개 자산 hash와 runner 코드 hash가 일치한다. Python 48개, Rust 15개 고유 계약(실행16회),
file TCP 왕복·page_hash 변조 검출, 4 KiB–64 MiB shm cache 정리30조건이 통과했다.

실행 preflight는 거절 상태다. bud04 dax62/63은 kmem·2 MiB 정렬이다.
추가로 bud05는 SMT active=1/control=on, bud04는 active=0/control=off였다.
운영자가 기존 세션에 영향 없이 이 차이를 해소하고 root HPA/fuser 검사·모듈 교체를 해야 한다.
실제 비일관성·cache 오류 검출·EPT INIT·물리 hop·SWE 결과는 아직 검증하지 않았다.

Bud04의 일반 파일로 page_hash, 정적 probe, Firecracker --version도 확인했다.
초기 probe의 GLIBC_2.38 의존성은 정적 링크로 제거했다.

TCP19124의 두 물리 서버 왕복도 일반 파일 fixture로 확인했다. KVM API·DAX·VM hop은 사용하지 않았다.
