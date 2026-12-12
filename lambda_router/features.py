"""Dependency-free text featurizer shared by training and the Lambda router.

Hashes word unigrams/bigrams and character 4-grams into a fixed number of
buckets (signed hashing trick) and applies sublinear TF + L2 normalisation.
Uses only the Python standard library so the same code runs inside AWS
Lambda without any layers.
"""
import math
import re
import zlib

N_BUCKETS = 2 ** 18
_WORD = re.compile(r"\w+", re.UNICODE)


def _h(token: str):
    v = zlib.crc32(token.encode("utf-8"))
    return v % N_BUCKETS, (1.0 if (v >> 31) & 1 else -1.0)


def normalise_prompt(prompt) -> str:
    if isinstance(prompt, (list, tuple)):
        prompt = "\n".join(str(p) for p in prompt)
    return str(prompt)


def featurize(text: str, max_chars: int = 4000):
    """Return a sparse vector as {bucket: value} (L2-normalised)."""
    text = normalise_prompt(text)[:max_chars].lower()
    counts = {}
    words = _WORD.findall(text)
    toks = ["w:" + w for w in words]
    toks += ["b:" + a + " " + b for a, b in zip(words, words[1:])]
    compact = " ".join(words)
    toks += ["c:" + compact[i:i + 4] for i in range(max(0, len(compact) - 3))]
    for t in toks:
        idx, sign = _h(t)
        counts[idx] = counts.get(idx, 0.0) + sign
    feats = {}
    for idx, c in counts.items():
        if c == 0:
            continue
        feats[idx] = math.copysign(1.0 + math.log(abs(c)), c)
    # two dense length features in reserved buckets 0 and 1
    feats[0] = math.log1p(len(text)) / 10.0
    feats[1] = math.log1p(len(words)) / 10.0
    norm = math.sqrt(sum(v * v for v in feats.values())) or 1.0
    return {k: v / norm for k, v in feats.items()}
