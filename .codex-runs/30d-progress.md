# 30d progress

- 완료: lane EPT/metadata1968/1984MiB,4016MiB 창, node0/SLIT와 host별 pool env.
- 완료: guest 부팅 NUMA JSON, 양쪽2MiB C 검사, dirty node 선택, 새 initramfs3개 재포장/재추출 비교.
- 완료: demote→preclean→hop→확인→선택 promote, tier/mapping/pf_fixed/CXL 수집.
- 완료: import와 promote 뒤 양쪽 pool 보존 검사. homes fault는 정확한 stopped marker만 인정.
- 완료: NUMA 정확성4개, ABAB 시간20개, 선택 SWE2개; N0별 보고 표/용량 시간선.
- 확인: 최종 build.sh test Python82개, Rust고유21개/실행22회, failed/ignored0. C/sh/compile/diff 검사 통과.
- 미실행: 실제 DAX/VM/root/원격 변경. 합친30a/b/c/d의 실제 측정 명령은30d.report.md에 기록.
- 병합 확인: base FC의 baseline tier 제한을 확인했고05:29 UTC30c 작업 patch에서 enabled guard/baseline tier 지원을 읽었다. 합친 binary는 미검증이다.
- 측정 경계: pf_fixed는 stopped import 직전부터 guest 확인 뒤까지. import 내부 resume 직전 hook은 추가하지 않았다.
- Firecracker/KVM patch를 건드리지 않았으며 로컬 commit으로 인계한다. push하지 않는다.
