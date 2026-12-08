"""0/1 knapsack exact solver: SWAR packed-integer DP + meet-in-the-middle.

DP tables are packed into single big ints (one lane per capacity/value),
so one item update is a handful of C-level big-int ops, not one Python
iteration per table cell; lane-wise max/min uses the guard-bit trick.
Per case the cheapest exact method is picked by a cost model (SWAR over
capacity, SWAR over value, meet-in-the-middle, Pareto fallback). Sound
reductions: drop unusable/zero-value items; all-fit shortcut; same-weight
capping (best W//w values) and same-value capping (lightest weights).
Reads /input/<id>.in (or MAKEFUN_INPUT_DIR, or argv paths), writes
/output/<id>.out. Python 3.13 stdlib only, deterministic.
"""

import os
import sys
from bisect import bisect_right

# A packed integer holds at most 2**27 bits (~16 MiB); bigger tables are
# left to meet-in-the-middle / Pareto instead of building a giant int.
_MAX_PACKED_BITS = 1 << 27


def _pack_masks(lanes, width):
    # rep: 1 at the foot of every lane; hmask: guard bit of every lane;
    # vmask: every value bit.
    rep = ((1 << (lanes * width)) - 1) // ((1 << width) - 1)
    hmask = rep << (width - 1)
    vmask = ((1 << (lanes * width)) - 1) ^ hmask
    return rep, hmask, vmask


def _swar_capacity(items, total_value, capacity):
    # Lane w: best value with total weight AT MOST w (prefix form), so
    # the answer is lane `capacity`. Per item: add v to every lane,
    # shift up by w lanes (lanes below w stay zero), mask, lane-wise
    # max. Adding v first is safe: a lane then holds a subset value
    # plus this item, at most the total value, below the guard bit.
    width = total_value.bit_length() + 1
    rep, hmask, vmask = _pack_masks(capacity + 1, width)
    shift = width - 1
    dp = 0
    for w, v in items:
        cand = ((dp + v * rep) << (w * width)) & vmask
        # lane-wise max, inlined: guard bit set exactly where cand >= dp
        ge = ((cand | hmask) - dp) & hmask
        sel = ge - (ge >> shift)
        dp = (cand & sel) | (dp & ~sel)
    return (dp >> (capacity * width)) & ((1 << shift) - 1)


def _swar_value(items, total_weight, total_value, capacity):
    # Lane v: least weight for exact total value v (INF if unreachable).
    # Per item: add w to every lane, shift up by v lanes, refill lanes
    # below v with INF (a bare zero would wrongly claim the value free),
    # lane-wise min. Answer: highest lane with weight <= capacity.
    width = (max(total_weight, capacity) + max(w for w, _ in items) + 1).bit_length() + 1
    rep, hmask, vmask = _pack_masks(total_value + 1, width)
    shift = width - 1
    inf = max(total_weight, capacity) + 1  # > capacity, < 2**(width-1)
    dp = inf * (rep - 1)  # lane 0 is 0, every other lane is INF
    for w, v in items:
        low = rep & ((1 << (v * width)) - 1)  # 1 at the foot of lanes < v
        cand = (((dp + w * rep) << (v * width)) & vmask) | (inf * low)
        # lane-wise min, inlined: guard bit set exactly where dp >= cand
        ge = ((dp | hmask) - cand) & hmask
        sel = ge - (ge >> shift)
        dp = (cand & sel) | (dp & ~sel)
    ok = (((capacity * rep) | hmask) - dp) & hmask
    return (ok.bit_length() - 1) // width


def _mitm(items, capacity):
    # Meet-in-the-middle: enumerate both halves, keep the left half's
    # Pareto frontier, binary-search the best left partner per right
    # subset. Subsets over capacity are dropped while enumerating.
    half = len(items) // 2
    left, right = items[:half], items[half:]

    def subsets(part):
        subs = [(0, 0)]
        for w, v in part:
            subs += [(sw + w, sv + v) for sw, sv in subs if sw + w <= capacity]
        return subs

    left_subs = subsets(left)
    left_subs.sort()
    lw, lv = [], []
    best = -1
    for w, v in left_subs:
        if v > best:
            best = v
            lw.append(w)
            lv.append(v)
    ans = 0
    for w, v in subsets(right):
        i = bisect_right(lw, capacity - w) - 1
        if i >= 0:
            tot = v + lv[i]
            if tot > ans:
                ans = tot
    return ans


def _pareto(items, capacity):
    # Pareto-frontier DP fallback (always correct; only used when no
    # packed method or MITM is feasible).
    front = [(0, 0)]
    for w, v in items:
        cand = [(sw + w, sv + v) for sw, sv in front if sw + w <= capacity]
        merged = sorted(front + cand)
        new = []
        best = -1
        for sw, sv in merged:
            if sv > best:
                best = sv
                new.append((sw, sv))
        front = new
    return front[-1][1] if front else 0


def _cap_by_weight(items, capacity):
    # Sound core reduction: among items of equal weight w at most
    # capacity//w can ever be taken, so only the best-valued that many
    # survive. NOTE: never prune across different weights — a dominated
    # item can still join the optimum together with its dominator.
    ordered = sorted(items, key=lambda t: (t[0], -t[1]))
    out = []
    i, n = 0, len(ordered)
    while i < n:
        w = ordered[i][0]
        j = i
        while j < n and ordered[j][0] == w:
            j += 1
        out.extend(ordered[i:min(j, i + capacity // w)])
        i = j
    return out


def _cap_by_value(items, total_value):
    # Sound core reduction: among items of equal value v at most
    # total_value//v can ever be taken, so only the lightest survive.
    ordered = sorted(items, key=lambda t: (t[1], t[0]))
    out = []
    i, n = 0, len(ordered)
    while i < n:
        v = ordered[i][1]
        j = i
        while j < n and ordered[j][1] == v:
            j += 1
        out.extend(ordered[i:min(j, i + total_value // v)])
        i = j
    return out


def solve_case(raw_items, capacity):
    """Exact optimum for one case."""
    items = []
    total_w = total_v = 0
    for w, v in raw_items:
        if w <= capacity and v > 0:
            items.append((w, v))
            total_w += w
            total_v += v
    if not items:
        return 0
    if total_w <= capacity:
        return total_v

    # Cost model on uncapped items (packed-DP work ~ items x packed-int
    # bits; MITM work ~ 2**(n/2)); cap only for the method chosen, so
    # small cases never pay for a sort they do not need.
    n = len(items)
    width_cap = total_v.bit_length() + 1
    bits_cap = (capacity + 1) * width_cap
    cost_cap = n * bits_cap if bits_cap <= _MAX_PACKED_BITS else None
    width_val = (max(total_w, capacity) + max(w for w, _ in items) + 1).bit_length() + 1
    bits_val = (total_v + 1) * width_val
    cost_val = n * bits_val if bits_val <= _MAX_PACKED_BITS else None
    cost_mitm = (1 << (n // 2 + 1)) * 64 if n <= 34 else None

    options = [(c, m) for c, m in
               ((cost_cap, "cap"), (cost_val, "val"), (cost_mitm, "mitm"))
               if c is not None]
    if not options:
        return _pareto(_cap_by_weight(items, capacity), capacity)
    _, method = min(options)
    if method == "cap":
        capped = _cap_by_weight(items, capacity) if n > 64 else items
        return _swar_capacity(capped, sum(v for _, v in capped), capacity)
    if method == "val":
        capped = _cap_by_value(items, total_v) if n > 64 else items
        return _swar_value(capped, sum(w for w, _ in capped),
                           sum(v for _, v in capped), capacity)
    capped = _cap_by_weight(items, capacity) if n > 64 else items
    return _mitm(capped, capacity)


def _find_paths():
    # Server: the single file in /input, answer to /output/<id>.out.
    # Env overrides (grade-local's process driver) and argv paths also work.
    if len(sys.argv) >= 3:
        return sys.argv[1], sys.argv[2]
    in_dir = os.environ.get("MAKEFUN_INPUT_DIR", "/input")
    out_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "/output")
    if os.path.isfile(in_dir):
        in_path = in_dir
        stem = os.path.basename(in_dir)
    else:
        names = sorted(os.listdir(in_dir))
        stem = names[0]
        in_path = os.path.join(in_dir, stem)
    if stem.endswith(".in"):
        stem = stem[:-3]
    return in_path, os.path.join(out_dir, stem + ".out")


def main():
    in_path, out_path = _find_paths()
    with open(in_path, "rb") as fh:
        nums = list(map(int, fh.read().split()))
    pos = 0
    cases = nums[0] if nums else 0
    pos = 1
    answers = []
    for _ in range(cases):
        n, capacity = nums[pos], nums[pos + 1]
        pos += 2
        # pairs via C-speed slicing + zip, not a per-item index loop
        raw = list(zip(nums[pos:pos + 2 * n:2], nums[pos + 1:pos + 2 * n:2]))
        pos += 2 * n
        answers.append(str(solve_case(raw, capacity)))
    data = ("\n".join(answers) + "\n").encode()
    with open(out_path, "wb") as fh:
        fh.write(data)
    os.chmod(out_path, 0o644)


if __name__ == "__main__":
    main()
