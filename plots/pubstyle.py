"""Shared publication figure style — single source of truth for the paper's plots.

Use once per script:

    from pubstyle import apply, BLUE, ORANGE, GREY, COL_W
    apply()

Design targets: print- and colorblind-safe. The categorical palette is the
'colorblind' set (Wong/Okabe-Ito ordering); it passes the CVD and
normal-vision separation checks. Figures are authored at their final column
width (COL_W / TEXT_W) so text is never rescaled when included at \\linewidth.
Figure text stays at or below 7 pt so it never reads larger than the 8 pt
captions of the IEEEtran build (Arial at 7 pt matches Times at 8 pt).
Identity within a related family of curves is carried by linestyle and marker,
not by near-identical hues.

Within a plot, series a reader must tell apart (e.g. the highlighted builders
in consecutive_float.pdf) get distinct palette hues, with linestyle and marker
as a redundant cue for print. BLUE is the lead series of every plot. RED is kept
for the adversary and attack surfaces in the TikZ figures and Table 4, so plots
use the other hues.
"""

import matplotlib as mpl

# Categorical palette — fixed order, never cycled.
BLUE = "#0173B2"
ORANGE = "#DE8F05"
GREEN = "#029E73"
RED = "#C0392B"
PURPLE = "#CC78BC"
PALETTE = [BLUE, ORANGE, GREEN, RED, PURPLE]

# Neutral ink and recessive grey (de-emphasised reference series, axes, grid).
INK = "#1a1a1a"
GREY = "#707070"
GRID = "#dcdcdc"

# IEEE column geometry, inches.
COL_W = 3.26   # single-column figure width (IEEEtran compsoc \columnwidth = 235.5 pt)
TEXT_W = 6.77  # full-width figure* span (\textwidth = 489.1 pt)


def apply():
    """Install the shared rcParams. Call once, before creating any figure."""
    mpl.rcParams.update({
        "figure.dpi": 150,
        "savefig.dpi": 300,
        "savefig.bbox": "tight",
        "savefig.pad_inches": 0.02,
        "font.family": "sans-serif",
        "font.sans-serif": ["Arial", "Helvetica", "DejaVu Sans"],
        "font.size": 7,
        "axes.titlesize": 7,
        "axes.labelsize": 7,
        "axes.labelcolor": INK,
        "axes.edgecolor": INK,
        "axes.linewidth": 0.8,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.axisbelow": True,
        "axes.grid": True,
        "axes.grid.axis": "y",
        "grid.color": GRID,
        "grid.linewidth": 0.6,
        "xtick.labelsize": 6.5,
        "ytick.labelsize": 6.5,
        "xtick.color": INK,
        "ytick.color": INK,
        "xtick.direction": "out",
        "ytick.direction": "out",
        "lines.linewidth": 1.6,
        "lines.markersize": 4.5,
        "legend.fontsize": 6.5,
        "legend.frameon": False,
        "legend.handlelength": 1.9,
        "legend.labelspacing": 0.3,
        "legend.columnspacing": 1.0,
        "legend.handletextpad": 0.5,
        "legend.borderaxespad": 0.3,
        "text.color": INK,
        "mathtext.fontset": "custom",
        "mathtext.rm": "Arial",
        "mathtext.it": "Arial:italic",
        "mathtext.bf": "Arial:bold",
        "mathtext.sf": "Arial",
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
    })
