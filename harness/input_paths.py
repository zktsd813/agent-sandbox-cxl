"""Defaults shared by the trace generators and bundle packer."""
import os
from pathlib import Path

STORE = Path(os.environ.get('E2_STORE') or '/Serverless/agent-sandbox-cxl')
INPUTS = Path(os.environ.get('E2_INPUTS') or STORE / 'inputs')
TRACES = INPUTS / 'traces'
PAYLOAD = Path(os.environ.get('E2_PAYLOAD') or INPUTS / 'payload')
TB2 = INPUTS / 'tb2'
TB2_TRAJ = TRACES / 'tb2-traj'
ROOTFS_OVERRIDE = os.environ.get('E2_ROOTFS')
ROOTFS = Path(ROOTFS_OVERRIDE or INPUTS / 'rootfs')


def rootfs_image(name, image=None):
    if image and not ROOTFS_OVERRIDE:
        return Path(image)
    return ROOTFS / name
