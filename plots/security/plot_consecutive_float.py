"""
Consecutive-win float (D0): free balance a builder needs to keep bidding under
the value cap, as a function of how long it takes to replenish spent winnings.

Each line is one of the ten largest builder entities. The requirement at a
one-slot lag (re-deposit inside the next payload) is at least the entity's largest
single bid plus the 1 ETH reserve; it equals that for Titan and exceeds it for
BuilderNet (221.8 vs. 183.4 ETH) and builder.ultrasound.money (84.2 vs. 59.2 ETH).
Longer lags add the payments of consecutive
wins that are spent but not yet replenished. The four entities whose
requirement grows the most are highlighted; the rest are recessive grey.

Reads:   data/bids/d0_collateral_top_entities.csv  (req_w{W}: required free balance, ETH)
Writes:  figures/security/consecutive_float.pdf
"""

import sys
from pathlib import Path

import pandas as pd
import matplotlib.pyplot as plt

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR.parent))
from pubstyle import apply, BLUE, ORANGE, GREEN, PURPLE, GREY, INK, COL_W  # noqa: E402

DATA_PATH = PROJECT_ROOT / "data" / "bids" / "d0_collateral_top_entities.csv"
OUT_PATH = PROJECT_ROOT / "figures" / "security" / "consecutive_float.pdf"
FIG_H = 1.85   # inches; drawn at the final column width

WINDOWS = [1, 2, 8, 32, 64, 300, 7200]
SHORT = {
    "Titan (titanbuilder.xyz)": "Titan",
    "BuilderNet": "BuilderNet",
    "builder.ultrasound.money": "builder.ultrasound.money",
    "Quasar (quasar.win)": "Quasar",
}
HIGHLIGHT = {
    "Titan (titanbuilder.xyz)": (BLUE, "o", "-"),
    "BuilderNet": (ORANGE, "s", (0, (5, 1.6))),
    "builder.ultrasound.money": (GREEN, "^", (0, (1, 1.2))),
    "Quasar (quasar.win)": (PURPLE, "D", (0, (3, 1.2, 1, 1.2))),
}


def main():
    df = pd.read_csv(DATA_PATH)
    cols = [f"req_w{w}" for w in WINDOWS]

    apply()
    # exact final width: no tight bbox, constrained layout keeps labels inside
    plt.rcParams["savefig.bbox"] = "standard"
    plt.rcParams.update({"axes.labelsize": 7, "xtick.labelsize": 6.5,
                         "ytick.labelsize": 6.5, "legend.fontsize": 6.5})
    fig, ax = plt.subplots(figsize=(COL_W, FIG_H), layout="constrained")
    fig.get_layout_engine().set(w_pad=0.01, h_pad=0.01)

    for _, row in df.iterrows():
        y = row[cols].astype(float).values
        if row["entity"] in HIGHLIGHT:
            continue
        ax.plot(WINDOWS, y, color=GREY, alpha=0.45, linewidth=0.9, zorder=1,
                label="Other top-10" if not any(
                    l.get_label() == "Other top-10" for l in ax.lines) else None)

    for name, (color, mk, ls) in HIGHLIGHT.items():
        row = df[df["entity"] == name].iloc[0]
        y = row[cols].astype(float).values
        ax.plot(WINDOWS, y, color=color, marker=mk, markersize=3.4, linestyle=ls,
                markeredgewidth=0, linewidth=1.3, zorder=3, label=SHORT[name])

    # annotate the two numbers quoted in the text for the largest builder
    titan = df[df["entity"] == "Titan (titanbuilder.xyz)"].iloc[0]
    for w, xt, yt in [(1, 1.9, 300), (64, 64, 900)]:
        v = float(titan[f"req_w{w}"])
        ax.annotate(f"{v:.1f}", (w, v), xytext=(xt, yt), ha="center", va="bottom",
                    fontsize=6.5, color=INK,
                    arrowprops=dict(arrowstyle="-", color=INK, linewidth=0.6,
                                    shrinkA=0, shrinkB=2))

    ax.axvline(64, color=INK, linestyle=(0, (1, 1.5)), linewidth=0.8, zorder=0)

    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xticks([1, 8, 64, 300, 7200])
    ax.set_xticklabels(["1", "8", "64", "300", "7200"])
    ax.minorticks_off()
    ax.set_xlim(0.8, 9000)
    ax.set_ylim(0.8, 1800)
    ax.set_xlabel("Replenishment lag (slots)")
    ax.set_ylabel("Required free balance $f$ (ETH)")
    ax.grid(True, which="major", axis="both")
    # legend in the empty band between the lowest entity and the others
    ax.legend(loc="center", bbox_to_anchor=(0.5, 0.2), ncol=3,
              handlelength=1.5, columnspacing=0.9, handletextpad=0.4,
              labelspacing=0.25, borderpad=0.2, frameon=True, framealpha=1,
              edgecolor="none", facecolor="white")

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(OUT_PATH)
    print(f"Wrote {OUT_PATH}")


if __name__ == "__main__":
    main()
