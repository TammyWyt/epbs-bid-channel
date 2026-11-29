"""
Bid-limit capital and market share per builder entity (D0): the free balance
each of the ten largest builder entities would need, under the
development-branch per-builder bid limit (one forwarded improving bid per ETH of
free balance), to keep bidding as it does on MEV-Boost today, next to the
entity's share of delivered slots.

One row per entity, in the order of the per-entity table (slots won).
Left panel, in the bid-limit hue of capital_barrier.pdf (blue):
  - circle: the entity's 99th-percentile improving-bid count;
  - open triangle: the same, counting only improving bids that reach the relay
    by slot start, when an ePBS proposer commits.
A thin grey connector spans each row, so its length is the timing effect. The
dotted line marks 32 ETH, the reference level used in the text.
Right panel (shared rows): share of delivered slots, a grey bar with the
percentage printed. The value cap and the consecutive-win float are plotted
separately (plot_consecutive_float.py).

Reads:   data/bids/d0_bidlimit_top_entities.csv  (improving-bid counts = required f)
         data/bids/builder_shares.csv            (share_of_delivered_slots)
Writes:  figures/security/capital_entities.pdf
"""

import sys
from pathlib import Path

import pandas as pd
import matplotlib as mpl
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR.parent))
from pubstyle import apply, BLUE, GREY, GRID, INK, COL_W  # noqa: E402

BIDLIMIT_PATH = PROJECT_ROOT / "data" / "bids" / "d0_bidlimit_top_entities.csv"
SHARES_PATH = PROJECT_ROOT / "data" / "bids" / "builder_shares.csv"
OUT_PATH = PROJECT_ROOT / "figures" / "security" / "capital_entities.pdf"
FIG_H = 2.10   # inches (53.3 mm)
EDGE = 1.5 / 72
BAR_C = "#a8a8a8"

SHORT_NAME = {
    "Titan (titanbuilder.xyz)": "Titan",
    "Quasar (quasar.win)": "Quasar",
    "BuilderNet": "BuilderNet",
    "Eureka (eurekabuilder.xyz)": "Eureka",
    "bombora.build": "bombora.build",
    "Builder+ www.btcs.com/builder": "Builder+",
    "bobTheBuilder.xyz": "bobTheBuilder.xyz",
    "builder.ultrasound.money": "builder.ultrasound.money",
    "ethgas-fast-rpc docs.ethgas.com": "ethgas-fast-rpc",
    "Powered by bloXroute": "Powered by bloXroute",
}

SERIES = [
    ("req_impr_preslot_p99", r"$p_{99}$, improving bids by slot start", BLUE, "^", False, 5.0, 4),
    ("req_improving_p99",    r"$p_{99}$, all improving bids",           BLUE, "o", True,  3.7, 6),
]
LEGEND_ORDER = ["req_improving_p99", "req_impr_preslot_p99"]


def load():
    df = pd.read_csv(BIDLIMIT_PATH)
    sh = pd.read_csv(SHARES_PATH)[["entity", "share_of_delivered_slots"]]
    missing = set(df["entity"]) - set(SHORT_NAME)
    if missing:
        raise KeyError(f"no short name for {sorted(missing)}")
    n0 = len(df)
    df = df.merge(sh, on="entity", how="inner", validate="one_to_one")
    if len(df) != n0:
        raise KeyError("entity strings do not match between the two CSVs")
    df["name"] = df["entity"].map(SHORT_NAME)
    df["pct"] = 100 * df["share_of_delivered_slots"]
    return df.sort_values("rk").reset_index(drop=True)


def main():
    for p in (BIDLIMIT_PATH, SHARES_PATH):
        if not p.exists():
            print(f"Missing {p}. Run the D0 bid-data analysis first.")
            return

    df = load()
    print(df[["rk", "name", "req_improving_p99", "req_impr_preslot_p99", "pct"]])
    y = list(range(len(df)))
    cols = [s[0] for s in SERIES]

    apply()
    mpl.rcParams["savefig.bbox"] = "standard"
    fig = plt.figure(figsize=(COL_W, FIG_H))
    ax = fig.add_axes([0.4, 0.2, 0.35, 0.6])
    axs = fig.add_axes([0.8, 0.2, 0.15, 0.6], sharey=ax)

    lo = df[cols].min(axis=1)
    hi = df[cols].max(axis=1)
    ax.hlines(y, lo, hi, color="#b5b5b5", linewidth=0.8, zorder=2)
    handles = {}
    for col, label, color, mk, filled, size, z in SERIES:
        style = dict(linestyle="none", marker=mk, markersize=size,
                     markerfacecolor=color if filled else "white",
                     markeredgecolor=color, markeredgewidth=0.0 if filled else 0.9)
        ax.plot(df[col], y, zorder=z, clip_on=False, **style)
        handles[col] = Line2D([], [], label=label, **style)

    ax.set_yticks(y)
    ax.set_yticklabels(df["name"])
    ax.set_ylim(len(df) - 0.5, -0.5)
    ax.tick_params(axis="y", length=0, pad=3, labelsize=6.5)
    ax.spines["left"].set_visible(False)
    ax.set_xlim(-8, 350)
    ax.set_xticks([0, 100, 200, 300])
    ax.set_xticks([50, 150, 250], minor=True)
    ax.tick_params(axis="x", which="minor", length=1.5)
    ax.tick_params(axis="x", labelsize=6.5)
    ax.set_xlabel("Required free balance $f$ (ETH)", labelpad=2, fontsize=6.5)
    ax.grid(False)
    ax.grid(True, axis="x", which="major", color=GRID, linewidth=0.5)
    ax.grid(True, axis="x", which="minor", color="#eeeeee", linewidth=0.4)
    ax.axvline(32, color=GREY, linestyle=(0, (1, 1.5)), linewidth=0.8, zorder=1)
    ref = ax.annotate("32 ETH", xy=(32, -0.5), xytext=(2, 0.5),
                      textcoords="offset points", ha="left", va="bottom",
                      fontsize=6.5, color=GREY, annotation_clip=False)

    # Right panel: share of delivered slots.
    axs.barh(y, df["pct"], height=0.56, color=BAR_C, linewidth=0, zorder=2)
    for yi, p in zip(y, df["pct"]):
        axs.annotate(f"{p:.1f}%", xy=(p, yi), xytext=(2, 0), textcoords="offset points",
                     ha="left", va="center", fontsize=6.5, color=INK)
    axs.set_xlim(0, 135)
    axs.tick_params(axis="y", left=False, labelleft=False)
    axs.set_xticks([])
    for s in ("left", "top", "right", "bottom"):
        axs.spines[s].set_visible(False)
    axs.spines["bottom"].set_visible(False)
    axs.grid(False)
    axs.axvline(0, color=INK, linewidth=0.6, zorder=3)
    # Column header on the same line as the "32 ETH" label (above the top row).
    hdr = axs.annotate("Slots won", xy=(0, -0.5), xytext=(0, 0.5),
                       textcoords="offset points", ha="left", va="bottom",
                       fontsize=6.5, color=INK, annotation_clip=False)

    leg = fig.legend(handles=[handles[c] for c in LEGEND_ORDER],
                     loc="upper center", bbox_to_anchor=(0.5, 1 - EDGE / FIG_H), ncol=2,
                     fontsize=6.5, handletextpad=0.3, columnspacing=1.4, labelspacing=0.25,
                     borderaxespad=0.0, borderpad=0.1, frameon=False)

    fig.canvas.draw()
    r = fig.canvas.get_renderer()
    dpi = fig.dpi
    label_w = max(t.get_window_extent(r).width for t in ax.get_yticklabels()) / dpi
    leg_h = leg.get_window_extent(r).height / dpi
    ref_h = ref.get_window_extent(r).height / dpi
    xt_h = max(t.get_window_extent(r).height for t in ax.get_xticklabels()) / dpi
    xl_h = ax.xaxis.label.get_window_extent(r).height / dpi
    left = label_w + 3 / 72 + 0.02
    gap = 0.16          # between panels (half of "300" tick + air)
    share_w = 0.58      # right panel incl. its printed values
    right = 0.03
    bottom = xt_h + xl_h + 0.11 + EDGE
    top = leg_h + ref_h + 0.06 + EDGE
    h = 1 - (top + bottom) / FIG_H
    dot_w = COL_W - left - gap - share_w - right
    ax.set_position([left / COL_W, bottom / FIG_H, dot_w / COL_W, h])
    axs.set_position([(left + dot_w + gap) / COL_W, bottom / FIG_H, share_w / COL_W, h])
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(OUT_PATH, metadata={"Creator": None, "Producer": None})
    plt.close()
    print(f"Saved {OUT_PATH}  dot_w={dot_w:.2f}in")


if __name__ == "__main__":
    main()
