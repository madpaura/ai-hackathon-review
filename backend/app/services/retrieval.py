"""Small BM25 search over one team's evidence (a few hundred items), so prompts carry only what is relevant."""
from __future__ import annotations

import math
import re
from collections import Counter

_WORD = re.compile(r"[a-z0-9_]{2,}")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")
STOP = set("the and for with that this from are was were has have will can not but you your our their its into "
           "use using used also than then them they what when where which who how all any each more most other some "
           "such only own same too very just should could would may might must shall does did done been being per".split())


def tokens(text: str) -> list[str]:
    text = _CAMEL.sub(" ", text or "").lower().replace(".", " ").replace("/", " ")
    return [w for w in _WORD.findall(text) if w not in STOP]


class Index:
    def __init__(self, docs: list[tuple[int, str]], k1: float = 1.4, b: float = 0.75):
        self.ids = [d[0] for d in docs]
        self.tf = [Counter(tokens(t)) for _, t in docs]
        self.len = [sum(c.values()) or 1 for c in self.tf]
        self.avg = (sum(self.len) / len(self.len)) if self.len else 1
        df: Counter = Counter()
        for c in self.tf:
            df.update(c.keys())
        n = len(docs)
        self.idf = {w: math.log(1 + (n - f + 0.5) / (f + 0.5)) for w, f in df.items()}
        self.k1, self.b = k1, b

    def search(self, query: str, k: int = 8, kinds: dict[int, str] | None = None, per_kind: int = 0) -> list[int]:
        q = Counter(tokens(query))
        scored = []
        for i, tf in enumerate(self.tf):
            s = 0.0
            for w in q:
                f = tf.get(w)
                if f:
                    s += self.idf.get(w, 0) * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * self.len[i] / self.avg))
            if s > 0:
                scored.append((s, self.ids[i]))
        scored.sort(key=lambda x: -x[0])
        if not per_kind or not kinds:
            return [i for _, i in scored[:k]]
        # keep a mix of sources (code, slides, video) instead of k hits from one file
        out, seen = [], Counter()
        for _, i in scored:
            kd = kinds.get(i, "")
            if seen[kd] < per_kind:
                out.append(i)
                seen[kd] += 1
            if len(out) >= k:
                break
        return out
