"""
Proposer revenue lost to bid suppression, against how early suppression starts.

Once the adversary's high bid is the running maximum, honest bids below it no
longer reach the proposer; the adversary's moderate bid only has to beat the
best honest bid that arrived before that moment. The x-axis is how many seconds
before the proposer's choice (slot start, ePBS timing) suppression starts; the
y-axis is the share of the proposer's revenue that is lost. The full-week
archive carries the median with its interquartile band and the value-weighted
share (total ETH lost over total ETH at stake); the census median (complete
relay bid lists, 297 slots) is the robustness check.

Reads:   data/bids/suppression_gap_curve.csv   (scripts/bids_suppression_gap.py)
Writes:  figures/security/suppression_gap.pdf
"""

import sys
from pathlib import Path

import pandas as pd
import matplotlib.pyplot as plt

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR.parent))
from pubstyle import apply, BLUE, ORANGE, GREY, COL_W  # noqa: E402

DATA_PATH = PROJECT_ROOT / "data" / "bids" / "suppression_gap_curve.csv"
OUT_PATH = PROJECT_ROOT / "figures" / "security" / "suppression_gap.pdf"
X_MAX = 8.0


def main():
    df = pd.read_csv(DATA_PATH)
    df = df[(df.t_sel == "epbs") & (df.delta_s <= X_MAX + 1e-9)]
    a = df[df.bid_set == "archive"].sort_values("delta_s")
    c = df[df.bid_set == "census"].sort_values("delta_s")

    apply()
    plt.rcParams["savefig.bbox"] = "standard"
    fig, ax = plt.subplots(figsize=(COL_W, 2.0), layout="constrained")

    ax.fill_between(a.delta_s, a.frac_p25 * 100, a.frac_p75 * 100, color=BLUE, alpha=0.18,
                    linewidth=0, label="Archive, interquartile range")
    ax.plot(a.delta_s, a.frac_p50 * 100, color=BLUE, linewidth=1.0, label="Archive, median slot")
    ax.plot(a.delta_s, a.value_weighted_frac * 100, color=ORANGE, linewidth=1.0,
            linestyle=(0, (5, 1.6)), label="Archive, value-weighted")
    ax.plot(c.delta_s, c.frac_p50 * 100, color=GREY, linewidth=0.9,
            linestyle=(0, (1, 1.2)), label="Census, median slot")

    ax.set_xlim(0, X_MAX)
    ax.set_ylim(0, 100)
    ax.set_xticks(range(0, int(X_MAX) + 1))
    ax.set_yticks([0, 25, 50, 75, 100])
    ax.set_xlabel("Suppression starts before the proposer's choice (s)")
    ax.set_ylabel("Proposer revenue lost (%)")
    fig.legend(loc="outside upper center", ncol=2, handlelength=2.2, labelspacing=0.15, columnspacing=1.0)

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(OUT_PATH)
    plt.close()
    print(f"Saved {OUT_PATH}")


if __name__ == "__main__":
    main()
