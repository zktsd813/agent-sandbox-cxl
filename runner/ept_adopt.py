"""Chunk selection for bare-metal EPT adoption trials."""
import json

from handoff_bench import require


def tier_chunks(c,command=None):
    arg=c.args.tier_chunks
    if arg=='written':
        require(c.args.tier_history is not None and command is not None,'written tier needs prior SWE records')
        history=json.loads(c.args.tier_history.read_text())
        return history["written_chunks"][command]
    count=c.args.memory_mib//4 if arg=='half' else int(arg)
    chunks=list(range(c.args.tier_start,c.args.tier_start+count))
    # The existing ACK transport reads GPA 64MiB from its CXL home.
    if c.args.workload and 32 in chunks:
        chunks.remove(32);chunks.append(c.args.tier_start+count)
    return chunks
