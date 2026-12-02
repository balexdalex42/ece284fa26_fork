"""
vcd2pdf.py - render selected VCD signals into one multi-page, readable PDF.

Usage:
  python vcd2pdf.py <file.vcd> [-o out.pdf] [-s sig1 sig2 ...] [-c CYCLES_PER_PAGE]
                    [--clk NAME] [--fmt sig=hex|bin|dec ...]

Signal names match the END of the hierarchical name, so "rd_en" matches
"l0_tb.l0_instance.rd_en" and "l0_instance.full" picks that one over "l0_tb.full".
An exact full path always wins.

Example (L0 waveform):
  python vcd2pdf.py wk6/hw1/l0_tb.vcd -s clk l0_instance.out l0_instance.full o_ready rd_en
"""
import argparse
import sys
from matplotlib.backends.backend_pdf import PdfPages
import matplotlib.pyplot as plt
from matplotlib.patches import Polygon


# ---------------------------------------------------------------- VCD parsing
def parse_vcd(path, wanted_patterns):
    vars_ = []          # (fullname, code, width)
    scope = []
    with open(path, "r", errors="replace") as f:
        # header
        for line in f:
            tok = line.split()
            if not tok:
                continue
            if tok[0] == "$scope":
                scope.append(tok[2])
            elif tok[0] == "$upscope":
                scope.pop()
            elif tok[0] == "$var":
                width, code, name = int(tok[2]), tok[3], tok[4]
                vars_.append((".".join(scope + [name]), code, width))
            elif tok[0] == "$enddefinitions":
                break

        # resolve wanted names -> codes
        chosen = []  # (label, fullname, code, width)
        for pat in wanted_patterns:
            exact = [v for v in vars_ if v[0] == pat]
            cands = exact or [v for v in vars_ if v[0] == pat or v[0].endswith("." + pat)]
            if not cands:
                sys.exit(f"Signal '{pat}' not found in VCD.")
            # prefer shallowest hierarchy (fewest dots)
            cands.sort(key=lambda v: v[0].count("."))
            if len(cands) > 1 and cands[0][0].count(".") == cands[1][0].count(".") and not exact:
                print(f"note: '{pat}' is ambiguous, using {cands[0][0]} "
                      f"(others: {', '.join(c[0] for c in cands[1:4])})")
            v = cands[0]
            chosen.append((pat, v[0], v[1], v[2]))

        codes = {c[2] for c in chosen}
        changes = {c: [] for c in codes}  # code -> [(time, value_str)]
        t = 0
        for line in f:
            if not line or line[0] == "$":
                continue
            ch = line[0]
            if ch == "#":
                t = int(line[1:])
            elif ch in "01xzXZ":
                code = line[1:].strip()
                if code in codes:
                    changes[code].append((t, ch.lower()))
            elif ch in "bB":
                val, code = line[1:].split()
                if code in codes:
                    changes[code].append((t, val.lower()))
            # real values ('r') ignored
        end_time = t
    return chosen, changes, end_time


def value_at_changes(chg):
    """Collapse duplicate times (keep last value at a timestamp)."""
    out = []
    for t, v in chg:
        if out and out[-1][0] == t:
            out[-1] = (t, v)
        elif out and out[-1][1] == v:
            continue
        else:
            out.append((t, v))
    return out


def fmt_value(bits, width, mode):
    if any(c in "xz" for c in bits):
        if all(c == "x" for c in bits):
            return "x"
        if all(c == "z" for c in bits):
            return "z"
        return bits.zfill(width) if mode == "bin" else "x"
    if mode == "bin":
        return bits.zfill(width)
    n = int(bits, 2)
    if mode == "dec":
        return str(n)
    return format(n, "0{}x".format((width + 3) // 4))


# ---------------------------------------------------------------- drawing
def draw_bit(ax, y, segs, t0, t1, h):
    xs, ys = [], []
    for (s, e, v) in segs:
        lvl = {"1": h, "0": 0}.get(v)
        if lvl is None:  # x / z
            ax.add_patch(Polygon([(s, y), (e, y), (e, y + h), (s, y + h)],
                                 closed=True, color="red" if v == "x" else "orange",
                                 alpha=0.3, lw=0))
            lvl = h / 2
        xs += [s, e]
        ys += [y + lvl, y + lvl]
    ax.plot(xs, ys, color="#0b6b0b", lw=1.2, solid_joinstyle="miter")


def draw_bus(ax, y, segs, h, width, mode, pts_per_unit, fontsize):
    slope = min(0.15, 0.5 * min((e - s) for s, e, _ in segs)) if segs else 0.15
    for (s, e, v) in segs:
        d = min(slope, (e - s) / 2)
        poly = [(s, y + h / 2), (s + d, y + h), (e - d, y + h),
                (e, y + h / 2), (e - d, y), (s + d, y)]
        bad = any(c in "xz" for c in v)
        ax.add_patch(Polygon(poly, closed=True, fill=bad, alpha=0.3 if bad else 1,
                             facecolor="red" if bad else "none",
                             edgecolor="#0b4f9c", lw=1.0))
        if bad:
            ax.add_patch(Polygon(poly, closed=True, fill=False, edgecolor="#0b4f9c", lw=1.0))
        txt = fmt_value(v, width, mode)
        avail_pts = (e - s - 2 * d) * pts_per_unit
        fs = fontsize
        while fs > 4 and 0.62 * fs * len(txt) > avail_pts:
            fs -= 0.5
        if 0.62 * fs * len(txt) <= avail_pts:
            ax.text((s + e) / 2, y + h / 2, txt, ha="center", va="center",
                    fontsize=fs, family="monospace")
        # else too narrow to label; value still visible on neighbouring pages/zoom


def segments(chg, t0, t1):
    """Return [(start, end, value)] clipped to [t0, t1]."""
    segs = []
    for i, (t, v) in enumerate(chg):
        nt = chg[i + 1][0] if i + 1 < len(chg) else t1
        s, e = max(t, t0), min(nt, t1)
        if e > s:
            segs.append((s, e, v))
    return segs


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("vcd")
    ap.add_argument("-o", "--out")
    ap.add_argument("-s", "--signals", nargs="+",
                    default=["clk", "l0_instance.out", "l0_instance.full", "o_ready", "rd_en"])
    ap.add_argument("-c", "--cycles", type=int, default=16, help="clock cycles per page")
    ap.add_argument("--clk", default="clk", help="clock signal used to split pages / draw grid")
    ap.add_argument("--fmt", nargs="*", default=[],
                    help="per-signal radix, e.g. out=hex rd_en=bin (default: bin for <=8 bits, else hex)")
    ap.add_argument("--fontsize", type=float, default=8)
    args = ap.parse_args()

    out_pdf = args.out or args.vcd.rsplit(".", 1)[0] + "_wave.pdf"
    fmts = dict(f.split("=") for f in args.fmt)

    want = list(args.signals)
    clk_in_list = args.clk in want
    if not clk_in_list:
        want.append(args.clk)
    chosen, changes, end_time = parse_vcd(args.vcd, want)
    for k in changes:
        changes[k] = value_at_changes(changes[k])

    clk_code = next(c[2] for c in chosen if c[0] == args.clk)
    if not clk_in_list:
        chosen = [c for c in chosen if c[0] != args.clk]
    posedges = [t for (t, v), prev in zip(changes[clk_code][1:], changes[clk_code])
                if v == "1" and prev[1] == "0"]
    if not posedges:
        sys.exit("No clock rising edges found.")
    period = posedges[1] - posedges[0] if len(posedges) > 1 else 1

    # page boundaries: start each page one half-period before a rising edge
    starts = list(range(0, len(posedges), args.cycles))
    pages = []
    for k, i in enumerate(starts):
        t0 = 0 if k == 0 else posedges[i] - period / 2
        j = i + args.cycles
        t1 = end_time if j >= len(posedges) else posedges[j] - period / 2
        pages.append((t0, t1, i))

    row_h, gap = 0.7, 0.5
    n = len(chosen)
    with PdfPages(out_pdf) as pdf:
        for pno, (t0, t1, first_cyc) in enumerate(pages, 1):
            fig = plt.figure(figsize=(11, 8.5))
            label_w = 0.17
            ax = fig.add_axes([label_w, 0.08, 0.98 - label_w, 0.82])
            ax.set_xlim(t0, t1)
            ax.set_ylim(-gap, n * (row_h + gap))
            ax.set_yticks([])
            for sp in ("left", "right", "top"):
                ax.spines[sp].set_visible(False)

            # points per time unit for text-fit decisions
            ax_w_pts = fig.get_figwidth() * 72 * (0.98 - label_w)
            ppu = ax_w_pts / (t1 - t0)

            # clock grid + cycle numbers
            for ci, pe in enumerate(posedges):
                if t0 <= pe <= t1:
                    ax.axvline(pe, color="#bbbbbb", lw=0.5, ls="--", zorder=0)
                    ax.text(pe, n * (row_h + gap) - gap / 2, str(ci), ha="center",
                            va="bottom", fontsize=6, color="#777777")

            for r, (label, full, code, width) in enumerate(chosen):
                y = (n - 1 - r) * (row_h + gap)
                segs = segments(changes[code], t0, t1)
                if width == 1:
                    draw_bit(ax, y, segs, t0, t1, row_h)
                else:
                    mode = fmts.get(label) or fmts.get(full.split(".")[-1]) or ("bin" if width <= 8 else "hex")
                    draw_bus(ax, y, segs, row_h, width, mode, ppu, args.fontsize)
                name = full.split(".", 1)[-1]
                if width > 1:
                    name += f"[{width-1}:0]"
                fig.text(0.01, 0.08 + 0.82 * (y + row_h / 2 + gap) / (n * (row_h + gap) + gap),
                         name, fontsize=8, va="center", family="monospace")

            ax.set_xlabel("time (VCD units)", fontsize=8)
            ax.tick_params(axis="x", labelsize=7)
            fig.suptitle(f"{args.vcd}   —   cycles {first_cyc}–{min(first_cyc + args.cycles, len(posedges)) - 1}"
                         f"   (t = {t0:g} … {t1:g})   page {pno}/{len(pages)}", fontsize=10)
            pdf.savefig(fig)
            plt.close(fig)
    print(f"wrote {out_pdf}  ({len(pages)} pages, {len(posedges)} clock cycles)")


if __name__ == "__main__":
    main()
