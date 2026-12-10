"""Charts for the Word report, from metrics.json. Palette: reference categorical slots 1-3 (blue, orange, aqua), single-hue blue for magnitude."""
import json
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

H = Path(__file__).parent
r = json.load(open(H / "metrics.json"))
OUT = H / "charts"
OUT.mkdir(exist_ok=True)
BLUE, ORANGE, AQUA = "#2a78d6", "#eb6834", "#1baf7a"
INK, MUTED, GRID = "#0b0b0b", "#52514e", "#e3e2de"
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9, "axes.edgecolor": GRID, "axes.labelcolor": MUTED, "xtick.color": MUTED,
                     "ytick.color": MUTED, "axes.spines.top": False, "axes.spines.right": False, "figure.dpi": 100})


def clean(ax, x=False):
    ax.grid(axis="x" if x else "y", color=GRID, linewidth=0.7)
    ax.set_axisbelow(True)


# 1. training articles per domain
D = r["data"]
fig, ax = plt.subplots(figsize=(6.6, 3.6))
tr = D["by_split"]["train"]["domain"]
names = [f"{d}  {n}" for d, n in zip(D["domains"], D["domain_names"])]
order = sorted(range(len(tr)), key=lambda i: tr[i])
ax.barh([names[i] for i in order], [tr[i] for i in order], color=BLUE, height=0.62)
for y, i in enumerate(order):
    ax.text(tr[i] + 120, y, f"{tr[i]:,}  ({100 * tr[i] / sum(tr):.1f}%)", va="center", color=INK, fontsize=8)
ax.set_xlim(0, max(tr) * 1.4)
ax.set_xlabel("Training articles (TRAIN split, 61,557 in total)")
clean(ax, x=True)
fig.tight_layout()
fig.savefig(OUT / "train_by_domain.png", dpi=200)
plt.close(fig)

# 2. F1 per topic (dot plot: values do not start at zero, so no bars)
T = sorted(r["per_topic"], key=lambda x: x["f1"])
fig, ax = plt.subplots(figsize=(7.6, 8.4))
ys = list(range(len(T)))
for y, t in zip(ys, T):
    ax.plot([0.6, t["f1"]], [y, y], color=GRID, linewidth=0.9, zorder=1)
ax.scatter([t["f1"] for t in T], ys, color=BLUE, s=26, zorder=3)
ax.set_yticks(ys)
ax.set_yticklabels([f"{t['id']}  {t['name']}" for t in T], fontsize=7.5)
mf = r["ensemble"]["topic"]["macro_f1"]
ax.axvline(mf, color=ORANGE, linewidth=1.3, zorder=2)
ax.text(mf + 0.004, -1.3, f"macro-F1 {mf:.3f}", color=ORANGE, fontsize=8, va="bottom")
for y, t in zip(ys, T):
    ax.text(t["f1"] + 0.006, y, f"{t['f1']:.3f}", va="center", color=INK, fontsize=7)
ax.set_xlim(0.6, 1.0)
ax.set_ylim(-1.8, len(T) - 0.4)
ax.set_xlabel("F1 on TEST, 38 topics (axis starts at 0.60)")
clean(ax, x=True)
fig.subplots_adjust(left=0.47, right=0.97, top=0.99, bottom=0.05)
fig.savefig(OUT / "f1_by_topic.png", dpi=200)
plt.close(fig)

# 3. confidence floor
C = r["topic_mass_floor_test"]
fig, ax = plt.subplots(figsize=(6.6, 3.5))
xs = [c["tau"] for c in C]
for key, col, lab in (("coverage", AQUA, "Coverage (share of articles kept)"), ("accuracy", BLUE, "Micro-F1 (= accuracy) on kept articles"), ("macro_f1", ORANGE, "Macro-F1 on kept articles")):
    ys = [100 * c[key] for c in C]
    ax.plot(xs, ys, color=col, linewidth=2, marker="o", markersize=4, label=lab)
    dy = {"accuracy": 1.6, "macro_f1": -1.6}.get(key, 0)
    ax.text(xs[-1] + 0.01, ys[-1] + dy, f"{ys[-1]:.1f}%", color=INK, fontsize=8, va="center")
ax.axvline(0.65, color=MUTED, linewidth=0.8, linestyle="--")
ax.text(0.655, 52, "floor 0.65 used\nin the guide", color=MUTED, fontsize=7.5)
ax.set_xlim(-0.02, 0.97)
ax.set_ylim(50, 102)
ax.set_xlabel("Minimum topic mass kept (articles below it are left unassigned)")
ax.set_ylabel("Percent")
ax.legend(frameon=False, fontsize=8, loc="lower left", bbox_to_anchor=(0.0, 0.0))
clean(ax)
fig.tight_layout()
fig.savefig(OUT / "confidence_floor.png", dpi=200)
plt.close(fig)

# 4. architecture comparison (category tier, TEST, 5-seed means)
A = r["architectures_category_test"]
label = {"A0": "A0 linear heads\n(deployed)", "A1": "A1 MLP-512\nheads", "A2": "A2 LoRA +\nheads", "A3": "A3 LoRA\nhierarchical", "A3C": "A3C parent-\nconstrained", "A4": "A4 Laya"}
keys = ["A0", "A1", "A2", "A3", "A3C", "A4"]
fig, ax = plt.subplots(figsize=(6.6, 3.5))
w = 0.26
for k, (m, col, lab) in enumerate((("macro_f1", BLUE, "Macro-F1"), ("macro_precision", ORANGE, "Macro-precision"), ("macro_recall", AQUA, "Macro-recall"))):
    ax.bar([i + (k - 1) * (w + 0.02) for i in range(len(keys))], [A[x][m] for x in keys], width=w, color=col, label=lab)
for i, x in enumerate(keys):
    ax.text(i - (w + 0.02), A[x]["macro_f1"] + 0.01, f"{A[x]['macro_f1']:.3f}", ha="center", fontsize=7, color=INK)
ax.set_xticks(range(len(keys)))
ax.set_xticklabels([label[x] for x in keys], fontsize=7.5)
ax.set_ylim(0, 0.92)
ax.set_ylabel("TEST, 105 categories")
ax.legend(frameon=False, fontsize=8, ncol=3, loc="upper right")
clean(ax)
fig.tight_layout()
fig.savefig(OUT / "architectures.png", dpi=200)
plt.close(fig)
print("charts ok")
