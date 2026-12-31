"""Vulkan's rules of dependencies, played through for each stage alone."""

bits = lambda v: [1 << i for i in range(64) if v >> i & 1]


class Memory:
    """One thing by the rules of synchronisation: what a stage did is over for another one when barriers lead from the one to the other, and can be seen when it had reached memory on that way"""

    def __init__(self, all_writes: int):
        self.all_writes = all_writes
        self.before = []                # what was done: whether it wrote, its stage and accesses, the stages for which it is over, whether it is in memory, and who sees it

    def barrier(self, b: tuple, turns: bool) -> None:
        stages, access, to, to_access = b
        for d in self.before:
            if stages & (d["stage"] | d["over"]):
                if d["writes"] & ~access == 0 or d["there"]:
                    d["there"] = True
                    d["seen"] |= {(s, a) for s in bits(to) for a in bits(to_access)}
                d["over"] |= to
            elif turns:
                assert False, "the layout changes while somebody still uses it"
        if turns:
            assert all(d["there"] for d in self.before if d["writes"]), "the layout changes before a write is in memory"
            self.before = [dict(writes=1, stage=0, over=to, there=True, seen={(s, a) for s in bits(to) for a in bits(to_access)})]

    def wants(self, stages: int, access: int) -> bool:
        """Whether something is missing for this use"""
        writes = access & self.all_writes
        for d in self.before:
            if d["writes"] or writes:
                if any(not d["over"] & s for s in bits(stages)):
                    return True
                if d["writes"] and not writes and any((s, a) not in d["seen"] for s in bits(stages) for a in bits(access)):
                    return True
                if d["writes"] and not d["there"]:
                    return True
        return False

    def use(self, stages: int, access: int) -> None:
        writes = access & self.all_writes
        if writes:
            self.before = []
        self.before += [dict(writes=writes, stage=s, over=0, there=not writes, seen=set()) for s in bits(stages)]
