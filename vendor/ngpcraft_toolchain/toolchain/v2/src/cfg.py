#!/usr/bin/env python3
from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field

sys.path.insert(0, os.path.dirname(__file__))

from tac_parser import (
    Function, Quad, Label, Branch, CallArg, Call, FuncEnd,
)

@dataclass
class BasicBlock:
    bid: int
    label: int | None = None
    items: list = field(default_factory=list)
    succ: list[int] = field(default_factory=list)
    pred: list[int] = field(default_factory=list)
    falls_through: bool = True
    returns: bool = False

    def __repr__(self) -> str:
        lbl = f"L{self.label}" if self.label is not None else "entry"
        return (f"BB{self.bid}[{lbl}] items={len(self.items)} "
                f"succ={self.succ} {'RET' if self.returns else ''}")

@dataclass
class CFG:
    fn_name: str
    blocks: list[BasicBlock] = field(default_factory=list)
    label_to_block: dict[int, int] = field(default_factory=dict)

    def back_edges(self) -> list[tuple[int, int]]:
        out = []
        for b in self.blocks:
            for s in b.succ:
                if s <= b.bid:
                    out.append((b.bid, s))
        return out

    def has_loops(self) -> bool:
        return len(self.back_edges()) > 0

def build_cfg(fn: Function) -> CFG:
    body = fn.body
    n = len(body)

    leaders: set[int] = set()
    if n > 0:
        leaders.add(0)
    label_pos: dict[int, int] = {}
    for i, it in enumerate(body):
        if isinstance(it, Label):
            label_pos[it.target] = i
            leaders.add(i)
        elif isinstance(it, Branch):
            if i + 1 < n:
                leaders.add(i + 1)
        elif isinstance(it, FuncEnd):
            if i + 1 < n:
                leaders.add(i + 1)

    sorted_leaders = sorted(leaders)

    cfg = CFG(fn_name=fn.name)
    pos_to_bid: dict[int, int] = {}
    for bid, start in enumerate(sorted_leaders):
        end = sorted_leaders[bid + 1] if bid + 1 < len(sorted_leaders) else n
        bb = BasicBlock(bid=bid)
        pos_to_bid[start] = bid
        items = body[start:end]
        if items and isinstance(items[0], Label):
            bb.label = items[0].target
            cfg.label_to_block[items[0].target] = bid
            items = items[1:]
        bb.items = items
        cfg.blocks.append(bb)

    for bid, bb in enumerate(cfg.blocks):
        term = None
        for it in reversed(bb.items):
            if isinstance(it, (Branch, FuncEnd)):
                term = it
                break
            if isinstance(it, (Quad, Call, CallArg)):
                break
        if isinstance(term, FuncEnd):
            bb.returns = True
            bb.falls_through = False
            continue
        if isinstance(term, Branch):
            tgt_bid = cfg.label_to_block.get(term.target)
            if tgt_bid is not None and tgt_bid not in bb.succ:
                bb.succ.append(tgt_bid)
            if term.kind == "jmp":
                bb.falls_through = False
        if bb.falls_through and bid + 1 < len(cfg.blocks):
            if (bid + 1) not in bb.succ:
                bb.succ.append(bid + 1)

    for bb in cfg.blocks:
        for s in bb.succ:
            if bb.bid not in cfg.blocks[s].pred:
                cfg.blocks[s].pred.append(bb.bid)

    return cfg

def _dump(fn_name: str, cfg: CFG) -> None:
    print(f"=== CFG {fn_name} ===")
    for bb in cfg.blocks:
        print(f"  {bb}")
        for it in bb.items:
            print(f"      {it!r}")
    be = cfg.back_edges()
    print(f"  back-edges (loops): {be}" if be else "  (pas de boucle)")

if __name__ == "__main__":
    from tac_parser import parse_tac_file
    if len(sys.argv) < 2:
        print("usage: cfg.py <file.tac> [fn_name]")
        sys.exit(1)
    mod = parse_tac_file(sys.argv[1])
    want = sys.argv[2] if len(sys.argv) > 2 else None
    for fn in mod.functions:
        if want and fn.name != want:
            continue
        _dump(fn.name, build_cfg(fn))
        print()
