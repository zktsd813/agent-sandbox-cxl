"""Creation scheduling and template-based temporary memory reservations."""
import math
import importlib.util
import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

DEFAULT_TEMPLATES = '/Serverless/agent-sandbox-cxl/wt48/61/templates'


def add_options(parser):
    from pathlib import Path
    parser.add_argument('--start', choices=('boot', 'restore'), default='boot')
    parser.add_argument('--templates', type=Path, default=Path(DEFAULT_TEMPLATES))
    parser.add_argument('--warm-pool', type=int, default=0)
    parser.add_argument('--create-at-arrival', action='store_true')


def cached_images(args):
    source = Path(__file__).resolve().parents[2]/'implementation/virtual_machine/e2_start.py'
    spec = importlib.util.spec_from_file_location('e2_start_options',source)
    start = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(start)
    images = {}
    for vm,shape in enumerate(args.profiles):
        if shape.get('tier') == 'dram':
            continue
        path = start.template_path(args.templates,start.shape_key(shape,args))/'image.json'
        if path.is_file():
            images[vm] = json.loads(path.read_text())
        else:
            # The host creates cold templates before the final owner admission.
            images[vm] = dict(image_bytes=min(shape['mib'],512)<<20,node1_pages=0,estimated=True)
    return images


def image_reservations(profiles, live, images, jobs, overhead, paired, expected):
    # Standby has no RAM image. Each owner accounts for the template's resident
    # node 1 pages, plus the recorded workload prior when that is larger.
    by_identity = {id(v): images[i] for i,v in enumerate(profiles)}
    def image(v):
        return by_identity[id(v)]
    slow = math.fsum(max(max(0, v['expected_mib']-v['n0']) if expected else v['mib']-v['n0'],
                        image(v)['node1_pages']/256) for v in live)
    transient = sum(sorted((math.ceil(image(v)['image_bytes']/(1<<20)) for v in live), reverse=True)[:jobs])
    staging = max((v['n0'] for v in profiles), default=0) if paired else 0
    return dict(pool_mib=math.ceil(slow)+staging, dram_mib=overhead+sum(v['n0'] for v in live)+transient,
                overhead_mib=overhead, boot_pool_mib=math.ceil(slow), boot_extra_mib=0,
                template_image_mib=transient, template_image_estimated=any(image(v).get('estimated',False) for v in live), guest_mib=sum(v['n0'] for v in live), spill_mib=slow)


def prewarm(items, profiles, count, jobs, create):
    selected, counts = [], {}
    for vm, source in sorted(items, key=lambda item: profiles[item[0]].get('start_s',0)):
        shape = profiles[vm]
        key = (source, shape['mib'], shape['n0'], shape.get('vcpus',2), bool(shape.get('rootfs')))
        if counts.get(key, 0) < count:
            counts[key] = counts.get(key, 0)+1
            selected.append((vm, source))
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for _ in pool.map(lambda item: create(*item), selected): pass
    return len(selected)
