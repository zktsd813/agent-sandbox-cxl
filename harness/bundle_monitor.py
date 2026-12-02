"""Sample host resources and grant free CXL slots between hosts under pressure."""
import math
import threading
import time


class BundleMonitor:
    def __init__(self, hosts, origin, data_mib, record):
        self.hosts = hosts
        self.origin = origin
        self.low_mib = min(4096, data_mib // 8)
        self.record = record
        self.stop = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self.run, daemon=True)

    def sample(self):
        snapshot = {}
        begin = time.monotonic()
        for role,host in self.hosts.items():
            sent = time.monotonic()
            row = host.call('sample')
            snapshot[role] = dict(row, midpoint_s=(sent+time.monotonic())/2-self.origin)
        self.record('resource', hosts=snapshot, span_s=time.monotonic()-begin)
        return snapshot

    def balance(self, snapshot):
        if len(self.hosts) < 2 or not self.low_mib: return
        free = {h:v['cxl_free_mib']-v['cxl_reserved_mib'] for h,v in snapshot.items()}
        receiver,donor = sorted(free,key=free.get)
        # Hysteresis preserves donor headroom and avoids loans near equilibrium.
        if free[receiver]>=self.low_mib or free[donor]<=2*self.low_mib: return
        pages = int(min(1024, self.low_mib-free[receiver])*256)
        if pages<512: return
        begin=time.monotonic()
        interval=self.hosts[donor].call('lend_free',interval=(0,pages,2*self.low_mib*256))
        if not interval[1]: return
        # A lost take acknowledgement leaves the interval with at most one
        # allocator. Teardown ends the run, without regranting it to the donor.
        self.record('pool_lend',source=donor,dest=receiver,first=interval[0],pages=interval[1])
        self.hosts[receiver].call('take_free',interval=interval)
        self.record('pool_loan',source=donor,dest=receiver,first=interval[0],pages=interval[1],wall_s=time.monotonic()-begin)

    def run(self):
        due=time.monotonic()+1
        try:
            while not self.stop.wait(max(0,due-time.monotonic())):
                self.balance(self.sample())
                due+=max(1,math.floor(time.monotonic()-due)+1)
        except Exception as err:
            self.error=err

    def start(self):
        self.sample()
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread.ident is not None: self.thread.join()

    def finish(self):
        self.close()
        if self.error: raise self.error
        self.sample()
