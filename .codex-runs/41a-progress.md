# 41a progress

- 2026-11-26 06:54:42.701919+00:00 시작. bud04 (143.248.188.22), branch codex41a-bulk-guest/base 4a847d6 확인. 지정 문서/patch 읽음. source/O=를 nice19 CPU8–23 membind0 cp -a로 복사, 0004 check/apply 완료. baseline40b source snapshot/hash 보존.

- 2026-11-26 07:01:03.838092+00:00 0004 적용은 git 상위 repo prefix 때문에 처음 skip됨을 확인, --directory로 수정. bud05 kernel40b-reapply 20파일과 byte 동일. gcc11.4 base40b 이미지 보존. 0005 최초 빌드의 copy2 mtime 때문에 두 기존 object가 재빌드되지 않은 것을 bulk_stats demote_calls=0으로 발견; 모든 변경 source를 새 mtime으로 복사해 재빌드 중. 이 초기 이미지는 최종 시험에서 제외. Python host bind는 bud04에서 HOST CID 대신 ANY 필요. guest 도구 strict static 빌드 PASS; 기존 host daemon은 bud04 DSA header 차이로 compile 불가하여 읽기전용 제공된 40b static binary 사용(소스 수정 없음).

- 2026-11-26 07:20:37.625156+00:00 #19 기본 core/regression/huge/off와 bulk core/regression, inflight4 status2/selective64pages·disconnect/reconnect exact quarantine·reject·upper knobs 통과. Python test server의 요청별 QMP stop/cont가 pipeline에서 stall을 만들어 burst 단위 정지/무효화/재개로 수정, 정상 pipeline+status2 재통과. direct shared-RAM TCG는 40b baseline와 unchanged daemon에서도 guest SIGSEGV 재현(보존). kswapd 실압박에서 678 pages demotion과 flush_work !WQ_MEM_RECLAIM warning 발견, opt-in pipeline 전용 queue를 lazy 생성하도록 수정. 기본 serial path는 유지. #20 재빌드 완료, 전체 matrix 및 실제 kswapd 재시험 중.

- 2026-11-26 07:37:24.405275+00:00 최종 #21 TCG 20 VM + same-compiler base40b 2 VM PASS. max_entries1/inflight64에서 실제 burst64, 10007 requests도 통과. default/pipeline absent에서 submitted/quarantine0 및 unsent fallback 계측 확인. 최종 8/11/14열·binary SHA·CPU/NUMA audit PASS. checkpatch0/0, 0001–0005 check/apply + 최종21 source byte equality, 11 daemon/map + 6 report tests PASS. 정리 4506.4 → 46.0 MiB; 최종 sparse source/out/raw evidence 보존. 보고서 작성, local commit 준비.

- 2026-11-26 07:39:16.211787+00:00 최종 보고서/README 확정, forbidden 두 host 파일 byte 불변 재확인, 최종 20 VM 전체 8/11/14열·kernel SHA·PASS·BUG/WARNING 없음 재대조. local commit 정보는 out/manifest.json 및 .local/41a/local-commit.json에 보존한다.
