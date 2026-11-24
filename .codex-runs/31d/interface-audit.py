from pathlib import Path
import json,subprocess
v=Path('implementation/virtual_machine').resolve();fc=v/'.local/metal/20261124-bg/fc/src';k=v/'.local/31d-kvm/source'
groups={
 'env':(['FC_BG_PROMOTE','FC_BG_PROMOTE_BATCH','FC_BG_PROMOTE_CPU','FC_COPY_CPUS'],[v/'metal.py',fc/'vmm/src/ept_tier.rs',fc/'vmm/src/cxl_ram.rs']),
 'receipts':(['EPT_BGPROMOTE_JSON','NODE0_BENCH_JSON','EPT_TIER_JSON'],[v/'metal.py',v/'metal_report.py',v/'shared_probe.c',fc/'vmm/src/ept_tier.rs']),
 'dirty':(['mark_page_dirty_in_slot','kvm_arch_mmu_enable_log_dirty_pt_masked','kvm_tdp_mmu_clear_dirty_pt_masked','vmx_flush_pml_buffer'],[k/'arch/x86/kvm/mmu/spte.c',k/'arch/x86/kvm/mmu/mmu.c',k/'arch/x86/kvm/mmu/tdp_mmu.c',k/'arch/x86/kvm/vmx/vmx.c',k/'virt/kvm/kvm_main.c']),
 'stop':(['stop_bg_promoter','start_bg_promoter','pause_vm_inner','bg_promote_event'],[fc/'vmm/src/lib.rs',fc/'vmm/src/ept_tier.rs',fc/'vmm/src/ept_adopt.rs']),
}
rows={}
for group,(patterns,paths) in groups.items():
 rows[group]={}
 for token in patterns:
  result=subprocess.run(['rg','-n','-F',token,*map(str,paths)],text=True,capture_output=True)
  assert result.returncode==0;rows[group][token]=result.stdout.splitlines()
Path('.codex-runs/31d/interface-grep.json').write_text(json.dumps(rows,indent=2)+'\n')
# Production leaf functions: same source bytes as 31b, including bitmap marks.
old=Path('/home/ijkim/agent-sandbox-cxl-wt/31b/implementation/virtual_machine/.local/31b-kvm/source')
for n in ['arch/x86/kvm/mmu/tdp_mmu.c','arch/x86/kvm/mmu/spte.c','arch/x86/kvm/vmx/vmx.c','virt/kvm/kvm_main.c']:
 assert (old/n).read_bytes()==(k/n).read_bytes(),n
print('env/receipt/dirty/stop grep saved; KVM direct/dirty source byte-identical to verified 31b')
