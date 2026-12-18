"""Box and arrow diagrams with matplotlib.

Coordinates are in units of 100 px, y grows downwards. A figure script makes
a Fig, adds boxes, lines and labels and calls save().
"""
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

KIND = {
    "flop": ("#d5e8d4", "#82b366"),
    "comb": ("#fff2cc", "#d6b656"),
    "sram": ("#dae8fc", "#6c8ebf"),
    "ext":  ("#f5f5f5", "#999999"),
    "mem":  ("#ffffff", "#666666"),
}
BLACK = "#333333"
BLUE = "#1f6fb5"
GREEN = "#2e8b3d"
ORANGE = "#d9730d"
GREY = "#555555"


class Fig:
    def __init__(self, w, h, title=None):
        self.w, self.h = w, h
        self.fig = plt.figure(figsize=(w, h), dpi=100)
        self.ax = self.fig.add_axes([0, 0, 1, 1])
        self.ax.set_xlim(0, w)
        self.ax.set_ylim(h, 0)
        self.ax.axis("off")
        if title:
            self.text(0.45, 0.45, title, size=14, weight="bold", ha="left")

    def box(self, x, y, w, h, text, kind="flop", size=10.5, **kw):
        face, edge = KIND[kind]
        self.ax.add_patch(Rectangle((x, y), w, h, facecolor=face, edgecolor=edge,
                                    linewidth=1.3, zorder=2, **kw))
        self.ax.text(x + w / 2, y + h / 2, text, ha="center", va="center",
                     fontsize=size, color="#1a1a1a", zorder=3, linespacing=1.25)
        return (x, y, w, h)

    def text(self, x, y, s, size=9.5, color=GREY, ha="center", va="center", weight="normal"):
        self.ax.text(x, y, s, fontsize=size, color=color, ha=ha, va=va,
                     fontweight=weight, zorder=4, linespacing=1.25)

    def line(self, pts, color=BLACK, arrow=True, both=False, dashed=False, width=1.8):
        """Polyline through pts; an arrow head on the last segment."""
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        style = (0, (5, 4)) if dashed else "-"
        end = -1 if arrow else None
        self.ax.plot(xs[:end] if arrow and len(pts) > 2 else xs[:1] if arrow else xs,
                     ys[:end] if arrow and len(pts) > 2 else ys[:1] if arrow else ys,
                     color=color, linewidth=width, linestyle=style, zorder=1,
                     solid_capstyle="butt", solid_joinstyle="miter")
        if arrow:
            self.ax.annotate("", xy=pts[-1], xytext=pts[-2], zorder=1,
                             arrowprops=dict(arrowstyle="<|-|>" if both else "-|>",
                                             color=color, linewidth=width,
                                             linestyle=style, shrinkA=0, shrinkB=0,
                                             mutation_scale=16))

    def vdash(self, x, y0, y1):
        self.ax.plot([x, x], [y0, y1], color="#777777", linewidth=1,
                     linestyle=(0, (6, 5)), zorder=0)

    def legend(self, x, y, kinds=("sram", "flop", "comb")):
        names = dict(sram="SRAM", flop="flops", comb="combinational",
                     ext="outside the design", mem="host memory")
        for k in kinds:
            face, edge = KIND[k]
            self.ax.add_patch(Rectangle((x, y), 0.28, 0.28, facecolor=face,
                                        edgecolor=edge, linewidth=1.3))
            self.text(x + 0.38, y + 0.14, names[k], size=10, color="#1a1a1a", ha="left")
            x += 0.6 + 0.085 * len(names[k]) + 0.5

    def save(self, path):
        self.fig.savefig(path, dpi=200, facecolor="white")
        plt.close(self.fig)
