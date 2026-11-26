from __future__ import annotations

from dataclasses import dataclass, field

@dataclass(frozen=True)
class ParamDesc:
    type_id: int
    is_ptr: bool

@dataclass(frozen=True)
class FnSig:
    return_id: int
    kind_char: str
    params: tuple[ParamDesc, ...]

    @property
    def bucket(self) -> int:
        return (self.return_id + len(self.params)) % 32

    @property
    def rck(self) -> tuple[int, int, str]:
        return (self.return_id, len(self.params), self.kind_char)

RESERVE = "reserve"
WRAPPER = "wrapper"
REUSE = "reuse"

class FnTypeCache:

    def __init__(self) -> None:
        self._buckets: dict[int, list[FnSig]] = {}

    def decide(self, sig: FnSig) -> str:
        entries = self._buckets.get(sig.bucket, ())
        for e in entries:
            if e.rck != sig.rck:
                continue
            verdict = self._compare(sig, e)
            if verdict is not None:
                return verdict
        return RESERVE

    def add(self, sig: FnSig) -> None:
        self._buckets.setdefault(sig.bucket, []).append(sig)

    def feed(self, sig: FnSig) -> str:
        verdict = self.decide(sig)
        if verdict != REUSE:
            self.add(sig)
        return verdict

    @staticmethod
    def _compare(sig: FnSig, cached: FnSig) -> str | None:
        for a, b in zip(sig.params, cached.params):
            if a.type_id == b.type_id:
                continue
            if a.is_ptr:
                return WRAPPER
            return None
        return REUSE
