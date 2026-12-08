# 0/1 Knapsack Blitz — fastest exact solver (V2)

Exact 0/1 knapsack solver in Python 3.13 (standard library only).

## Mechanism

The DP tables are packed into single Python big integers — one lane per
capacity (or per value) — so one item update is a handful of C-level
big-int operations instead of one Python-level loop iteration per table
cell (SWAR / SIMD-within-a-register). Lane-wise max/min uses the
guard-bit trick. Per case the solver picks the cheapest exact method
from a cost model: SWAR DP over capacity, SWAR DP over value,
meet-in-the-middle (n ≤ 34), or a Pareto-frontier fallback.

Sound reductions first: unusable items (weight > W) and zero-value
items are dropped; when every usable item fits, the answer is their
total value; within one weight class only the best W//w values can ever
be taken (same-weight capping — never cross-weight dominance pruning,
which is unsound for 0/1 knapsack); within one value class only the
lightest total_value//v weights survive.

## Usage

Reads the batch from `/input/<id>.in` (or `MAKEFUN_INPUT_DIR`, or
`main.py <input> <output>`), writes one answer line per case to
`/output/<id>.out`.
