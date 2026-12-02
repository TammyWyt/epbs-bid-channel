"""
Capital barrier on the public bid channel (D0): how often each prospective
ePBS rule binds as a function of a builder's free balance.

Shows the headline of the capital analysis: were the proposed per-builder bid
limit to ship, it would bind orders of magnitude more often than the
collateral value cap. The improving-bid curves bind in the double digits of
per-cent at 32 ETH, while the value cap is already satisfied almost
everywhere. The 32 ETH reference line marks the figures quoted in the text.

The three improving-bid variants are one rule counted differently, so they
share a hue and are separated by linestyle and marker; the value cap (the
contrast) is a distinct hue, and the "all bids" reference is recessive grey.

Reads:   data/bids/d0_binding_grid.csv        (share each rule binds, by free balance)
Writes:  figures/security/capital_barrier.pdf
"""

import sys
from pathlib import Path

import pandas as pd
import matplotlib.pyplot as plt

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR.parent))
from pubstyle import apply, BLUE, ORANGE, GREY, INK, COL_W  # noqa: E402

DATA_PATH = PROJECT_ROOT / "data" / "bids" / "d0_binding_grid.csv"
OUT_PATH = PROJECT_ROOT / "figures" / "security" / "capital_barrier.pdf"

# (column, label, color, linestyle, marker)
SERIES = [
    ("share_bidcount_all_binds",               "Bid limit, all bids",            GREY,   (0, (1, 1.2)), None),
    ("share_bidcount_improving_binds",         "Bid limit, improving",           BLUE,   "-",           "o"),
    ("top_share_bidcount_improving_binds",     "Bid limit, top 10",             BLUE,   (0, (5, 1.6)), "s"),
    ("share_bidcount_improving_preslot_binds", "Bid limit, by slot start",       BLUE,   (0, (1, 1, 3, 1)), "^"),
    ("share_valuecap_binds",                   "Value cap",                      ORANGE, "-",           "D"),
]


def main():
    if not DATA_PATH.exists():
        print(f"Missing {DATA_PATH}. Run the D0 bid-data analysis first.")
        return

    df = pd.read_csv(DATA_PATH).sort_values("free_balance_eth")
    x = df["free_balance_eth"]

    apply()
    # exact final width: no tight bbox, constrained layout keeps labels inside
    plt.rcParams["savefig.bbox"] = "standard"
    fig, ax = plt.subplots(figsize=(COL_W, 2.25), layout="constrained")

    for col, label, color, ls, mk in SERIES:
        y = df[col] * 100.0
        mask = y > 0  # log-y cannot show exact zeros
        ax.plot(
            x[mask], y[mask],
            color=color, linestyle=ls, marker=mk, markersize=3.0,
            markeredgewidth=0, linewidth=1.0, label=label,
            zorder=3 if color != GREY else 2,
        )

    ax.set_xscale("log", base=2)
    ax.set_yscale("log")
    ax.set_ylim(top=3e2)
    ax.set_xlim(x.min(), x.max())

    ax.axvline(32, color=INK, linestyle=(0, (1, 1.5)), linewidth=0.9, zorder=1)
    ax.text(29, 1.6e-3, "32 ETH", va="center", ha="right",
            color=INK, fontsize=7)

    ax.set_xlabel("Builder free balance $f$ (ETH)")
    ax.set_ylabel("Observations binding (%)")
    ax.set_xticks([1, 4, 16, 64, 256, 1024])
    ax.set_xticklabels(["1", "4", "16", "64", "256", "1024"])
    ax.grid(True, which="major", axis="both", color="#dcdcdc", linewidth=0.6)
    ax.grid(True, which="minor", axis="both", color="#eeeeee", linewidth=0.4)

    leg = fig.legend(loc="outside upper center", ncol=2, fontsize=6.5, handlelength=2.4,
                     labelspacing=0.15, columnspacing=1.0, frameon=False)
    leg.get_frame().set_facecolor("white")
    leg.get_frame().set_edgecolor("none")
    leg.get_frame().set_alpha(0.45)

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(OUT_PATH)
    plt.close()
    print(f"Saved {OUT_PATH}")


if __name__ == "__main__":
    main()
