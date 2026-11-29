"""
Improving-bid arrival time relative to slot start, per builder entity (D0).

Ridgeline of the ten largest entities, in the order and with the short names of
the per-entity figure (capital_entities.pdf). For each entity: the distribution
of the relay arrival time of its improving bids relative to slot start, in
100 ms bins, each row scaled to its own peak. The mass before slot start (when an
ePBS proposer commits) is filled in the bid-limit hue (light blue), the mass
after it in light grey; an ink line marks slot start and a short ink tick each
entity's median. The right column prints the share of the entity's improving
bids that arrive by slot start (dt <= 0), so meaning never rests on colour.

The x-range is [-8, +4) s; the script prints the share of each entity's
improving bids outside it (at most 0.023%, Quasar), quoted in the caption.

Reads:   data/bids/arrival_by_entity.csv       (share_by_slot_start, p50)
         data/bids/arrival_by_entity_hist.csv  (100 ms bins of dt)
Writes:  figures/security/arrival_entities.pdf
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib as mpl
import matplotlib.pyplot as plt

SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
sys.path.insert(0, str(SCRIPT_DIR.parent))
from pubstyle import apply, BLUE, GRID, INK, COL_W  # noqa: E402

SUM_PATH = PROJECT_ROOT / "data" / "bids" / "arrival_by_entity.csv"
HIST_PATH = PROJECT_ROOT / "data" / "bids" / "arrival_by_entity_hist.csv"
OUT_PATH = PROJECT_ROOT / "figures" / "security" / "arrival_entities.pdf"

FIG_H = 1.90          # inches (48.3 mm)
XLO, XHI = -8000, 4000
OVERLAP = 1.15        # peak height in row pitches
PRE_FILL = mpl.colors.to_hex(np.array(mpl.colors.to_rgb(BLUE)) * 0.30 + 0.70)
POST_FILL = "#e2e2e2"
BASE_LINE = "#9a9a9a"
FS = 6.5              # tick labels, matching capital_entities.pdf
FS_SMALL = 6.0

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


def load():
    s = pd.read_csv(SUM_PATH)
    h = pd.read_csv(HIST_PATH)
    s = s[s.rk > 0].sort_values("rk").reset_index(drop=True)
    h = h[h.rk > 0]
    missing = set(s.entity) - set(SHORT_NAME)
    if missing:
        raise KeyError(f"no short name for {sorted(missing)}")
    s["name"] = s.entity.map(SHORT_NAME)
    return s, h


def step_xy(lo, hi, y):
    """Closed step outline through bin edges, starting and ending at zero."""
    xs = np.r_[lo[0], np.repeat(np.r_[lo, hi[-1]], 2)[1:-1], hi[-1]]
    ys = np.r_[0, np.repeat(y, 2), 0]
    return xs, ys


def main():
    s, h = load()
    apply()
    mpl.rcParams["savefig.bbox"] = "standard"
    fig = plt.figure(figsize=(COL_W, FIG_H))
    ax = fig.add_axes([0.3, 0.2, 0.5, 0.7])

    outside = {}
    for i, r in s.iterrows():
        g = h[h.rk == r.rk]
        tot = g.n_improving.sum()
        assert tot == r.n_improving, r.entity
        b = g[g.kind == "bin"].sort_values("bin_lo_ms")
        out = tot - b[(b.bin_lo_ms >= XLO) & (b.bin_hi_ms <= XHI)].n_improving.sum()
        outside[r["name"]] = out / tot
        b = b[(b.bin_lo_ms >= XLO) & (b.bin_hi_ms <= XHI)]
        lo = b.bin_lo_ms.to_numpy(float)
        hi = b.bin_hi_ms.to_numpy(float)
        y = b.n_improving.to_numpy(float)
        y = y / y.max() * OVERLAP
        base = float(i)
        xs, ys = step_xy(lo, hi, y)
        top = base - ys
        z = 10 + 3 * i
        ax.fill_between(xs, base, top, where=xs <= 0, color=PRE_FILL,
                        linewidth=0, zorder=z)
        ax.fill_between(xs, base, top, where=xs >= 0, color=POST_FILL,
                        linewidth=0, zorder=z)
        ax.plot([XLO, XHI], [base, base], color=BASE_LINE, linewidth=0.4,
                zorder=z + 1, solid_capstyle="butt")
        ax.plot(xs, top, color=INK, linewidth=0.5, zorder=z + 1,
                solid_joinstyle="miter")
        j = np.searchsorted(lo, r.p50, side="right") - 1
        ax.plot([r.p50, r.p50], [base, base - y[j]], color=INK, linewidth=1.0,
                zorder=z + 2, solid_capstyle="butt")
        ax.annotate(f"{100 * r.share_by_slot_start:.1f}%", xy=(1, base),
                    xycoords=("axes fraction", "data"), xytext=(30, 0.6),
                    textcoords="offset points", ha="right", va="bottom",
                    fontsize=FS, color=INK, annotation_clip=False)
    print("share outside x-range:",
          {k: f"{100 * v:.4f}%" for k, v in outside.items()})
    print("max:", f"{100 * max(outside.values()):.4f}%")

    n = len(s)
    for t in range(XLO, XHI + 1, 2000):
        if t:
            ax.axvline(t, color=GRID, linewidth=0.5, zorder=1)
    ax.axvline(0, color=INK, linewidth=0.7, zorder=100)

    ax.set_yticks(range(n))
    ax.set_yticklabels(s.name, va="bottom")
    ax.tick_params(axis="y", length=0, pad=3, labelsize=FS)
    ax.set_ylim(n - 1 + 0.12, -OVERLAP - 0.05)
    ax.set_xlim(XLO, XHI)
    ticks = range(XLO, XHI + 1, 2000)
    ax.set_xticks(list(ticks))
    ax.set_xticklabels([f"{t // 1000:+d}".replace("-", "−") if t else "0"
                        for t in ticks])
    ax.set_xticks(range(XLO + 1000, XHI, 2000), minor=True)
    ax.tick_params(axis="x", labelsize=FS)
    ax.tick_params(axis="x", which="minor", length=1.5)
    ax.set_xlabel("Arrival at the relay relative to slot start (s)",
                  labelpad=2, fontsize=FS)
    ax.grid(False)
    ax.spines["left"].set_visible(False)

    ax.annotate("Slot start", xy=(0, 1), xycoords=("data", "axes fraction"),
                xytext=(-3, 2), textcoords="offset points", ha="right",
                va="bottom", fontsize=FS_SMALL, color=INK, annotation_clip=False)
    hdr = ax.annotate("By slot start", xy=(1, 1), xycoords="axes fraction",
                      xytext=(30, 2), textcoords="offset points", ha="right",
                      va="bottom", fontsize=FS_SMALL, color=INK,
                      annotation_clip=False)

    # Lay the axes out from measured text extents so nothing is clipped.
    fig.canvas.draw()
    rr = fig.canvas.get_renderer()
    dpi = fig.dpi
    label_w = max(t.get_window_extent(rr).width for t in ax.get_yticklabels()) / dpi
    xt_h = max(t.get_window_extent(rr).height for t in ax.get_xticklabels()) / dpi
    xl_h = ax.xaxis.label.get_window_extent(rr).height / dpi
    left = label_w + 3 / 72 + 0.015
    right = 30 / 72 + 0.015          # right column ends 30 pt past the axes
    bottom = xt_h + xl_h + 0.13
    top = hdr.get_window_extent(rr).height / dpi + 2 / 72 + 0.02
    ax.set_position([left / COL_W, bottom / FIG_H,
                     1 - (left + right) / COL_W, 1 - (top + bottom) / FIG_H])
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    plt.savefig(OUT_PATH, metadata={"Creator": None, "Producer": None})
    plt.close()
    print(f"Saved {OUT_PATH}")


if __name__ == "__main__":
    main()
