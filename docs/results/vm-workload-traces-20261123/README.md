# VM이 필요한 agent workload의 공개 trace 조사 (2026-11-23)

사용자 판단(11-23): SWE는 container가 맞다. microVM과 VM의 workload는 computer use처럼 실제로 VM에서 도는 것으로 고른다. 그래서 그런 workload의 공개 trajectory를 찾았다.

기준은 DSec의 구분을 따랐다. DSec은 SWE·tool-use를 container에, 보안·computer-use를 microVM에, Android·GUI·상용 OS를 QEMU full VM에 둔다. 거기에 더해 재생에 필요한 두 가지를 봤다. 동작마다 시각이 기록돼 있는지, 그리고 open-loop로 다시 돌릴 수 있는지다.

**표시.** "확인"은 표본 파일에서 필드를 직접 본 것이다. 큰 zip은 HTTP Range로 파일 하나만 꺼냈고, 전부 합쳐 약 60 MB를 받았다. "문서"는 README·논문·코드만 본 것이다.

## 후보

| 순위 | trace | 환경 | VM이 필요한 이유 | 동작별 시각 | 재생 |
|---|---|---|---|---|---|
| 1 | CUA Speedrun, HF `anonymousmypcbench/cua-speedrun-trajectories`(라이선스 표기 없음) | Ubuntu 데스크톱, QEMU/KVM(Modal). base image `osworld_ubuntu.qcow2` | 자기 OS | **확인.** `runlog.jsonl`의 observe·step 사건마다 `wall_ts`, `t_mono_arrive`, `t_mono_complete`, `dur`가 있다. `meta.json`에 `env_boot_sec`(표본 72.9초)와 `agent_wall_sec`가 있다 | 동작이 `{"mouse":{"left_click":[x,y]}}`, `{"keyboard":{"text":..}}`, `{"action":"wait"}` 꼴이다. OSWorld task ID와 seed가 있다. 모델 9종(GPT-5.6, Claude 5, Gemini 3, Kimi K3 등), 약 70개 묶음, 158 GB |
| 2 | Terminal-Bench 2.0 제출 기록, HF `harborframework/terminal-bench-2-leaderboard`(Apache-2.0). task는 `qemu-startup`, `qemu-alpine-ssh`, `install-windows-3.11` | container 안에서 QEMU가 guest OS를 소프트웨어 emulation(TCG)으로 띄운다. CPU 1~2, 4 GB | sandbox 안의 OS | **확인.** `trajectory.json`의 `steps[].timestamp`(µs). `result.json`에 `environment_setup`·`agent_setup`·`agent_execution`·`verifier` 구간의 시작·끝이 있다. Terminus-2는 `recording.cast`로 키 입력을 녹화했다 | 키 입력을 tmux로 재생한다. image가 고정돼 있다(`alexgshaw/qemu-startup:20251031`). 제출 75개, task마다 5번 이상 |
| 3 | AndroidWorld: Xiaomi-GUI-0 `SeerRay-Lab/Android-World-Eval`(MIT, rollout 464개), Qwen3-VL-4B `gavinlaw/androidworld-qwen3vl4b-rollouts`(Apache-2.0, 약 21k, task마다 8개) | Android emulator(KVM) | 자기 OS | 조사 agent 확인. Xiaomi: `turns[].timestamp`(µs)와 단계 구간 tree(환경 받기, reset, 생성, 실행). Qwen: `steps[].latency_s`(LLM 시간)뿐이다 | 좌표 action JSON. Qwen은 instance seed가 있다 |
| 4 | Windows Agent Arena, STEVE-R1 `Fanbin/waa_steve_trajectories`(약 2.4k trajectory) | Windows 11, QEMU/KVM | 자기 OS | **확인.** 1초 단위, `action_timestamp`(`20250219@073724`) | WAA API 호출 꼴. Windows 11 평가판 ISO, 30 GB image가 필요하다. 기본 8 GB·8코어 |
| 5 | OSWorld-Verified의 새 zip, `xlangai/ubuntu_osworld_verified_trajs` | Ubuntu(지금 쓰는 image) | 자기 OS | 조사 agent 확인. DART-GUI, EvoCUA, Claude Sonnet 4.5, Seed 1.8 등은 µs(`20260122@200147100039`). 그 전 zip은 1초 단위 | 지금 재생기 그대로 쓸 수 있다 |
| 6 | Cybench 공식 로그(Google Drive, repo Apache-2.0) | Kali + docker-compose 대상 서비스 | 보안 작업, VM 안 Docker | 조사 agent 확인. LLM 시간(`time_taken_in_ms`)만 있고 명령 실행 시간은 없다 | shell 명령이다 |

## 찾지 못하거나 뺀 것

- **macOS**: agent trajectory가 공개된 것이 없다. Apple 하드웨어 밖에서 돌리면 라이선스도 어긋난다.
- **Docker-in-Docker, systemd, kernel module이 필요한 agent trace**: 없다. 가장 가까운 것이 Terminal-Bench의 QEMU task다.
- **computer-use RL 학습 rollout**(ComputerRL, ARPO, UI-TARS-2, DART-GUI): 공개된 것이 없다. 평가 run만 있다.
- **사람 시연 데이터**: AgentNet, AndroidControl, AITW. 시각과 초기 상태가 없다.
- **WAA 공식 repo, WindowsWorld, macOSWorld, MacArena**: trajectory가 없다.
- **GUI-360**: Windows Office agent run이지만 시각이 없다.
- **NYU CTF leaderboard, AutoPenBench, HackSynth**: run 단위 시간뿐이거나 기록이 없다.

## 이번 쓰임

- **데스크톱은 CUA Speedrun을 우선으로 한다.** 최신 agent 속도(표본 생각 시간 3~6초, 동작 0.5~3.5초)가 있다. 지금 재생하는 Claude 3.7 기록은 1초 단위이고, 생각 시간 중앙값이 11~13초다. 환경 부팅이 73초로 기록돼 있어, snapshot이나 warm pool로 시작하는 쪽의 근거도 된다.
- **Android**는 AndroidWorld emulator로 한다. Qwen rollout은 group 8개 모양이라 GRPO 모사에 쓸 수 있다.
- **Firecracker microVM 쪽**은 Terminal-Bench의 QEMU task(CPU를 많이 쓴다)와 Cybench(VM 안 Docker)다.
- **Windows**는 image 준비 비용이 커서 뒤로 미룬다.
