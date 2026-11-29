from pathlib import Path
import shutil,subprocess
v=Path('implementation/virtual_machine').resolve();m=v/'.local/metal/20261124-bg';remote='bud04:/home/ijkim/agent-sandbox-cxl-metal/bg-20261124/'
code=m/'code';code.mkdir(exist_ok=True)
for name in subprocess.check_output(['git','ls-files','implementation/virtual_machine'],text=True).splitlines():
 p=Path(name).resolve();target=code/p.relative_to(v);target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(p,target)
subprocess.run(['rsync','-a',str(code),remote],check=True)
# Existing remote raw images were reused inside bud04; never transfer/rewrite them.
subprocess.run(['rsync','-a','--exclude=*.raw',str(m/'bundle')+'/',remote+'bundle/'],check=True)
