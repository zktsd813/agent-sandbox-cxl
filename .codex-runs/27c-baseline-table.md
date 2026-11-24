# Metal suite comparison

first = first hop of each trial; steady excludes those hops; p90 = linear interpolation; ns use host-local monotonic clocks; old tcp_ack_wait_ns is TCP ACK wait, not guest ACK or stop; absent metrics are blank

S1: `/home/ijkim/agent-sandbox-cxl-latest/implementation/virtual_machine/.local/metal/20261123-mapper-free/suite-01` (passed)

## Correctness

| Suite | Case | Lane | Result | Hops | Hashes | Mismatch | Guest errors | Fault detection | SWE verifier |
|---|---|---|---|---|---|---|---|---|---|
| S1 | smoke |  | passed | 2 | 4 | 0 | 0 |  |  |
| S1 | dirty-1 |  | passed | 400 | 800 | 0 | 0 |  |  |
| S1 | dirty-2 |  | passed | 400 | 800 | 0 | 0 |  |  |
| S1 | race-2 |  | passed | 400 | 800 | 0 | 0 |  |  |
| S1 | tier-smoke |  | passed | 4 | 8 | 0 | 0 |  |  |
| S1 | fault-ram-invalidate |  | detected-stopped | 1 | 2 | 0 | 0 | METAL_HASH_REJECT guest_stopped=true |  |
| S1 | fault-ram-writeback |  | detected-stopped | 0 | 0 | 0 |  | METAL_HASH_REJECT guest_stopped=true |  |
| S1 | fault-ept-invalidate |  | detected-stopped | 1 | 2 | 0 | 0 | METAL_HASH_REJECT guest_stopped=true |  |
| S1 | fault-ept-writeback |  | detected-stopped | 0 | 0 | 0 |  | METAL_HASH_REJECT guest_stopped=true |  |
| S1 | swe-gin-gonic__gin-3741 |  | passed | 3 | 6 | 0 |  |  | passed |
| S1 | swe-php-cs-fixer__php-cs-fixer-8331 |  | passed | 5 | 10 | 0 |  |  | passed |
| S1 | swe-micropython__micropython-13039 |  | passed | 6 | 12 | 0 |  |  | passed |

Options:
- O1 (S1): vcpus=2, flush_cpus=4, preclean=False, release_invalidate=False, coherence=noncoherent

## Timing

| Suite | Arm | Options | Direction | Hops | Metric | Unit | N | Median | p90 |
|---|---|---|---|---|---|---|---|---|---|
| S1 | adopt | O1 | A→B | first | controller_pause_to_verified | ms | 2 | 2511.488 | 2518.097 |
| S1 | adopt | O1 | A→B | first | export.ept_writeback | ms | 2 | 0.138 | 0.139 |
| S1 | adopt | O1 | A→B | first | export.get_state | ms | 2 | 0.266 | 0.304 |
| S1 | adopt | O1 | A→B | first | export.oracle_export | ms | 2 | 0.059 | 0.059 |
| S1 | adopt | O1 | A→B | first | export.ram_writeback_publish | ms | 2 | 0.763 | 0.768 |
| S1 | adopt | O1 | A→B | first | export.release | ms | 2 | 9.010 | 9.337 |
| S1 | adopt | O1 | A→B | first | export.release_owner | ms | 2 | 0.047 | 0.048 |
| S1 | adopt | O1 | A→B | first | export.serialize | ms | 2 | 0.247 | 0.249 |
| S1 | adopt | O1 | A→B | first | export | ms | 2 | 17.961 | 18.307 |
| S1 | adopt | O1 | A→B | first | export_tail | ms | 2 | 7.431 | 7.493 |
| S1 | adopt | O1 | A→B | first | guest_ack_monotonic | ms (host local) | 0 |  |  |
| S1 | adopt | O1 | A→B | first | import.adopt | ms | 2 | 0.063 | 0.063 |
| S1 | adopt | O1 | A→B | first | import.devices | ms | 2 | 0.035 | 0.036 |
| S1 | adopt | O1 | A→B | first | import.invalidate | ms | 2 | 1662.224 | 1673.850 |
| S1 | adopt | O1 | A→B | first | import.resume | ms | 2 | 0.085 | 0.092 |
| S1 | adopt | O1 | A→B | first | import.set_state | ms | 2 | 1.621 | 1.674 |
| S1 | adopt | O1 | A→B | first | import | ms | 2 | 1664.031 | 1675.702 |
| S1 | adopt | O1 | A→B | first | import_tail | ms | 2 | 0.002 | 0.003 |
| S1 | adopt | O1 | A→B | first | ram_invalidate_lines | lines | 2 | 33554432.000 | 33554432.000 |
| S1 | adopt | O1 | A→B | first | ram_invalidate | ms | 2 | 1655.581 | 1667.214 |
| S1 | adopt | O1 | A→B | first | ram_writeback_lines | lines | 2 | 23808.000 | 23808.000 |
| S1 | adopt | O1 | A→B | first | ram_writeback | ms | 2 | 0.433 | 0.436 |
| S1 | adopt | O1 | A→B | first | receiver_packet_to_ack | ms | 0 |  |  |
| S1 | adopt | O1 | A→B | first | resume_to_guest_ack | ms | 0 |  |  |
| S1 | adopt | O1 | A→B | first | send | ms | 2 | 0.025 | 0.026 |
| S1 | adopt | O1 | A→B | first | source_pause_to_sent | ms | 0 |  |  |
| S1 | adopt | O1 | A→B | first | stop | ms | 0 |  |  |
| S1 | adopt | O1 | A→B | first | tcp_ack_wait | ms | 2 | 1667.027 | 1678.625 |
| S1 | adopt | O1 | A→B | first | transport_estimate | ms | 0 |  |  |
| S1 | adopt | O1 | A→B | steady | controller_pause_to_verified | ms | 398 | 882.225 | 892.209 |
| S1 | adopt | O1 | A→B | steady | export.ept_writeback | ms | 398 | 0.421 | 0.432 |
| S1 | adopt | O1 | A→B | steady | export.get_state | ms | 398 | 0.221 | 0.323 |
| S1 | adopt | O1 | A→B | steady | export.oracle_export | ms | 398 | 0.031 | 0.035 |
| S1 | adopt | O1 | A→B | steady | export.ram_writeback_publish | ms | 398 | 27.657 | 27.787 |
| S1 | adopt | O1 | A→B | steady | export.release | ms | 398 | 5.757 | 9.601 |
| S1 | adopt | O1 | A→B | steady | export.release_owner | ms | 398 | 0.042 | 0.044 |
| S1 | adopt | O1 | A→B | steady | export.serialize | ms | 398 | 0.223 | 0.231 |
| S1 | adopt | O1 | A→B | steady | export | ms | 398 | 42.520 | 46.412 |
| S1 | adopt | O1 | A→B | steady | export_tail | ms | 398 | 8.105 | 8.253 |
| S1 | adopt | O1 | A→B | steady | guest_ack_monotonic | ms (host local) | 0 |  |  |
| S1 | adopt | O1 | A→B | steady | import.adopt | ms | 398 | 0.101 | 0.113 |
| S1 | adopt | O1 | A→B | steady | import.devices | ms | 398 | 0.042 | 0.051 |
| S1 | adopt | O1 | A→B | steady | import.invalidate | ms | 398 | 29.226 | 29.485 |
| S1 | adopt | O1 | A→B | steady | import.resume | ms | 398 | 0.187 | 0.228 |
| S1 | adopt | O1 | A→B | steady | import.set_state | ms | 398 | 1.330 | 1.555 |
| S1 | adopt | O1 | A→B | steady | import | ms | 398 | 30.818 | 31.414 |
| S1 | adopt | O1 | A→B | steady | import_tail | ms | 398 | 0.001 | 0.001 |
| S1 | adopt | O1 | A→B | steady | ram_invalidate_lines | lines | 398 | 4226880.000 | 4227347.200 |
| S1 | adopt | O1 | A→B | steady | ram_invalidate | ms | 398 | 27.323 | 27.492 |
| S1 | adopt | O1 | A→B | steady | ram_writeback_lines | lines | 398 | 4226880.000 | 4227347.200 |
| S1 | adopt | O1 | A→B | steady | ram_writeback | ms | 398 | 26.582 | 26.714 |
| S1 | adopt | O1 | A→B | steady | receiver_packet_to_ack | ms | 0 |  |  |
| S1 | adopt | O1 | A→B | steady | resume_to_guest_ack | ms | 0 |  |  |
| S1 | adopt | O1 | A→B | steady | send | ms | 398 | 0.026 | 0.038 |
| S1 | adopt | O1 | A→B | steady | source_pause_to_sent | ms | 0 |  |  |
| S1 | adopt | O1 | A→B | steady | stop | ms | 0 |  |  |
| S1 | adopt | O1 | A→B | steady | tcp_ack_wait | ms | 398 | 33.888 | 34.701 |
| S1 | adopt | O1 | A→B | steady | transport_estimate | ms | 0 |  |  |
| S1 | adopt | O1 | B→A | steady | controller_pause_to_verified | ms | 400 | 1200.302 | 1217.282 |
| S1 | adopt | O1 | B→A | steady | export.ept_writeback | ms | 400 | 0.657 | 0.673 |
| S1 | adopt | O1 | B→A | steady | export.get_state | ms | 400 | 0.574 | 0.631 |
| S1 | adopt | O1 | B→A | steady | export.oracle_export | ms | 400 | 0.048 | 0.055 |
| S1 | adopt | O1 | B→A | steady | export.ram_writeback_publish | ms | 400 | 28.623 | 28.711 |
| S1 | adopt | O1 | B→A | steady | export.release | ms | 400 | 5.810 | 9.147 |
| S1 | adopt | O1 | B→A | steady | export.release_owner | ms | 400 | 0.093 | 0.096 |
| S1 | adopt | O1 | B→A | steady | export.serialize | ms | 400 | 0.411 | 0.425 |
| S1 | adopt | O1 | B→A | steady | export | ms | 400 | 42.805 | 46.765 |
| S1 | adopt | O1 | B→A | steady | export_tail | ms | 400 | 3.737 | 7.441 |
| S1 | adopt | O1 | B→A | steady | guest_ack_monotonic | ms (host local) | 0 |  |  |
| S1 | adopt | O1 | B→A | steady | import.adopt | ms | 400 | 0.052 | 0.058 |
| S1 | adopt | O1 | B→A | steady | import.devices | ms | 400 | 0.020 | 0.023 |
| S1 | adopt | O1 | B→A | steady | import.invalidate | ms | 400 | 27.658 | 27.734 |
| S1 | adopt | O1 | B→A | steady | import.resume | ms | 400 | 0.035 | 0.159 |
| S1 | adopt | O1 | B→A | steady | import.set_state | ms | 400 | 0.626 | 0.719 |
| S1 | adopt | O1 | B→A | steady | import | ms | 400 | 28.425 | 28.616 |
| S1 | adopt | O1 | B→A | steady | import_tail | ms | 400 | 0.001 | 0.001 |
| S1 | adopt | O1 | B→A | steady | ram_invalidate_lines | lines | 400 | 4227008.000 | 4227456.000 |
| S1 | adopt | O1 | B→A | steady | ram_invalidate | ms | 400 | 26.594 | 26.655 |
| S1 | adopt | O1 | B→A | steady | ram_writeback_lines | lines | 400 | 4227008.000 | 4227456.000 |
| S1 | adopt | O1 | B→A | steady | ram_writeback | ms | 400 | 26.909 | 26.987 |
| S1 | adopt | O1 | B→A | steady | receiver_packet_to_ack | ms | 0 |  |  |
| S1 | adopt | O1 | B→A | steady | resume_to_guest_ack | ms | 0 |  |  |
| S1 | adopt | O1 | B→A | steady | send | ms | 400 | 0.057 | 0.089 |
| S1 | adopt | O1 | B→A | steady | source_pause_to_sent | ms | 0 |  |  |
| S1 | adopt | O1 | B→A | steady | stop | ms | 0 |  |  |
| S1 | adopt | O1 | B→A | steady | tcp_ack_wait | ms | 400 | 30.482 | 30.737 |
| S1 | adopt | O1 | B→A | steady | transport_estimate | ms | 0 |  |  |
| S1 | baseline | O1 | A→B | first | controller_pause_to_verified | ms | 2 | 2507.091 | 2512.016 |
| S1 | baseline | O1 | A→B | first | export.ept_writeback | ms | 2 | 0.000 | 0.000 |
| S1 | baseline | O1 | A→B | first | export.get_state | ms | 2 | 0.188 | 0.210 |
| S1 | baseline | O1 | A→B | first | export.oracle_export | ms | 2 | 0.061 | 0.062 |
| S1 | baseline | O1 | A→B | first | export.ram_writeback_publish | ms | 2 | 0.762 | 0.764 |
| S1 | baseline | O1 | A→B | first | export.release | ms | 2 | 0.001 | 0.001 |
| S1 | baseline | O1 | A→B | first | export.release_owner | ms | 2 | 0.046 | 0.046 |
| S1 | baseline | O1 | A→B | first | export.serialize | ms | 2 | 0.247 | 0.248 |
| S1 | baseline | O1 | A→B | first | export | ms | 2 | 11.713 | 12.162 |
| S1 | baseline | O1 | A→B | first | export_tail | ms | 2 | 10.407 | 10.881 |
| S1 | baseline | O1 | A→B | first | guest_ack_monotonic | ms (host local) | 0 |  |  |
| S1 | baseline | O1 | A→B | first | import.adopt | ms | 2 | 0.003 | 0.003 |
| S1 | baseline | O1 | A→B | first | import.devices | ms | 2 | 0.036 | 0.036 |
| S1 | baseline | O1 | A→B | first | import.invalidate | ms | 2 | 1652.742 | 1653.259 |
| S1 | baseline | O1 | A→B | first | import.resume | ms | 2 | 0.131 | 0.181 |
| S1 | baseline | O1 | A→B | first | import.set_state | ms | 2 | 1.620 | 1.621 |
| S1 | baseline | O1 | A→B | first | import | ms | 2 | 1654.533 | 1655.001 |
| S1 | baseline | O1 | A→B | first | import_tail | ms | 2 | 0.001 | 0.002 |
| S1 | baseline | O1 | A→B | first | ram_invalidate_lines | lines | 2 | 33554432.000 | 33554432.000 |
| S1 | baseline | O1 | A→B | first | ram_invalidate | ms | 2 | 1644.921 | 1645.390 |
| S1 | baseline | O1 | A→B | first | ram_writeback_lines | lines | 2 | 23680.000 | 23731.200 |
| S1 | baseline | O1 | A→B | first | ram_writeback | ms | 2 | 0.434 | 0.437 |
| S1 | baseline | O1 | A→B | first | receiver_packet_to_ack | ms | 0 |  |  |
| S1 | baseline | O1 | A→B | first | resume_to_guest_ack | ms | 0 |  |  |
| S1 | baseline | O1 | A→B | first | send | ms | 2 | 0.027 | 0.027 |
| S1 | baseline | O1 | A→B | first | source_pause_to_sent | ms | 0 |  |  |
| S1 | baseline | O1 | A→B | first | stop | ms | 0 |  |  |
| S1 | baseline | O1 | A→B | first | tcp_ack_wait | ms | 2 | 1657.510 | 1657.976 |
| S1 | baseline | O1 | A→B | first | transport_estimate | ms | 0 |  |  |
| S1 | baseline | O1 | A→B | steady | controller_pause_to_verified | ms | 398 | 936.812 | 946.629 |
| S1 | baseline | O1 | A→B | steady | export.ept_writeback | ms | 398 | 0.000 | 0.000 |
| S1 | baseline | O1 | A→B | steady | export.get_state | ms | 398 | 0.378 | 0.416 |
| S1 | baseline | O1 | A→B | steady | export.oracle_export | ms | 398 | 0.033 | 0.035 |
| S1 | baseline | O1 | A→B | steady | export.ram_writeback_publish | ms | 398 | 29.415 | 29.530 |
| S1 | baseline | O1 | A→B | steady | export.release | ms | 398 | 0.001 | 0.001 |
| S1 | baseline | O1 | A→B | steady | export.release_owner | ms | 398 | 0.043 | 0.045 |
| S1 | baseline | O1 | A→B | steady | export.serialize | ms | 398 | 0.223 | 0.230 |
| S1 | baseline | O1 | A→B | steady | export | ms | 398 | 40.057 | 40.788 |
| S1 | baseline | O1 | A→B | steady | export_tail | ms | 398 | 9.993 | 10.691 |
| S1 | baseline | O1 | A→B | steady | guest_ack_monotonic | ms (host local) | 0 |  |  |
| S1 | baseline | O1 | A→B | steady | import.adopt | ms | 398 | 0.003 | 0.004 |
| S1 | baseline | O1 | A→B | steady | import.devices | ms | 398 | 0.039 | 0.048 |
| S1 | baseline | O1 | A→B | steady | import.invalidate | ms | 398 | 31.135 | 31.702 |
| S1 | baseline | O1 | A→B | steady | import.resume | ms | 398 | 0.188 | 0.231 |
| S1 | baseline | O1 | A→B | steady | import.set_state | ms | 398 | 1.326 | 1.507 |
| S1 | baseline | O1 | A→B | steady | import | ms | 398 | 32.716 | 33.442 |
| S1 | baseline | O1 | A→B | steady | import_tail | ms | 398 | 0.001 | 0.001 |
| S1 | baseline | O1 | A→B | steady | ram_invalidate_lines | lines | 398 | 4548640.000 | 4549568.000 |
| S1 | baseline | O1 | A→B | steady | ram_invalidate | ms | 398 | 29.164 | 29.360 |
| S1 | baseline | O1 | A→B | steady | ram_writeback_lines | lines | 398 | 4548640.000 | 4549568.000 |
| S1 | baseline | O1 | A→B | steady | ram_writeback | ms | 398 | 28.365 | 28.482 |
| S1 | baseline | O1 | A→B | steady | receiver_packet_to_ack | ms | 0 |  |  |
| S1 | baseline | O1 | A→B | steady | resume_to_guest_ack | ms | 0 |  |  |
| S1 | baseline | O1 | A→B | steady | send | ms | 398 | 0.026 | 0.038 |
| S1 | baseline | O1 | A→B | steady | source_pause_to_sent | ms | 0 |  |  |
| S1 | baseline | O1 | A→B | steady | stop | ms | 0 |  |  |
| S1 | baseline | O1 | A→B | steady | tcp_ack_wait | ms | 398 | 35.793 | 36.648 |
| S1 | baseline | O1 | A→B | steady | transport_estimate | ms | 0 |  |  |
| S1 | baseline | O1 | B→A | steady | controller_pause_to_verified | ms | 400 | 1369.700 | 1378.711 |
| S1 | baseline | O1 | B→A | steady | export.ept_writeback | ms | 400 | 0.001 | 0.001 |
| S1 | baseline | O1 | B→A | steady | export.get_state | ms | 400 | 0.602 | 0.661 |
| S1 | baseline | O1 | B→A | steady | export.oracle_export | ms | 400 | 0.046 | 0.050 |
| S1 | baseline | O1 | B→A | steady | export.ram_writeback_publish | ms | 400 | 30.599 | 30.692 |
| S1 | baseline | O1 | B→A | steady | export.release | ms | 400 | 0.002 | 0.002 |
| S1 | baseline | O1 | B→A | steady | export.release_owner | ms | 400 | 0.080 | 0.084 |
| S1 | baseline | O1 | B→A | steady | export.serialize | ms | 400 | 0.383 | 0.394 |
| S1 | baseline | O1 | B→A | steady | export | ms | 400 | 41.984 | 43.849 |
| S1 | baseline | O1 | B→A | steady | export_tail | ms | 400 | 10.300 | 12.043 |
| S1 | baseline | O1 | B→A | steady | guest_ack_monotonic | ms (host local) | 0 |  |  |
| S1 | baseline | O1 | B→A | steady | import.adopt | ms | 400 | 0.001 | 0.002 |
| S1 | baseline | O1 | B→A | steady | import.devices | ms | 400 | 0.021 | 0.023 |
| S1 | baseline | O1 | B→A | steady | import.invalidate | ms | 400 | 29.667 | 29.754 |
| S1 | baseline | O1 | B→A | steady | import.resume | ms | 400 | 0.035 | 0.143 |
| S1 | baseline | O1 | B→A | steady | import.set_state | ms | 400 | 0.632 | 0.685 |
| S1 | baseline | O1 | B→A | steady | import | ms | 400 | 30.397 | 30.544 |
| S1 | baseline | O1 | B→A | steady | import_tail | ms | 400 | 0.001 | 0.001 |
| S1 | baseline | O1 | B→A | steady | ram_invalidate_lines | lines | 400 | 4548864.000 | 4549824.000 |
| S1 | baseline | O1 | B→A | steady | ram_invalidate | ms | 400 | 28.605 | 28.673 |
| S1 | baseline | O1 | B→A | steady | ram_writeback_lines | lines | 400 | 4548864.000 | 4549824.000 |
| S1 | baseline | O1 | B→A | steady | ram_writeback | ms | 400 | 28.773 | 28.856 |
| S1 | baseline | O1 | B→A | steady | receiver_packet_to_ack | ms | 0 |  |  |
| S1 | baseline | O1 | B→A | steady | resume_to_guest_ack | ms | 0 |  |  |
| S1 | baseline | O1 | B→A | steady | send | ms | 400 | 0.057 | 0.089 |
| S1 | baseline | O1 | B→A | steady | source_pause_to_sent | ms | 0 |  |  |
| S1 | baseline | O1 | B→A | steady | stop | ms | 0 |  |  |
| S1 | baseline | O1 | B→A | steady | tcp_ack_wait | ms | 400 | 32.465 | 32.736 |
| S1 | baseline | O1 | B→A | steady | transport_estimate | ms | 0 |  |  |
