"""Neutral means for words and data: a display on a desk, plates that come forward, large sheets on the ground, labels, bars.

They are paper and letters, not pictures: the words, the real objects and the action come from the film (SET.md, "Parts"). Every part has
the same light, edge and print, so a strong scene and a quiet scene of one film look like one film.
A surface is a dict from display(), plate() or sheet(); 0, 0 is its centre (of the display: the middle of its lower edge), x = right, y = up."""

import math

from kit import grp, mat, rbox
from mathutils import Vector as V3
from stage import LABELS, T0, P, anim, box, fade, gone, label, out3, seen, show, smooth, span

INK, GREY, WHITE, ACC = "#26282d", "#5d6068", "#ffffff", P["accent"]
DARK, PALE = "#1b1e24", "#aeb3bc"  # a dark sheet and the grey print on it
LIT, DIM = "#ffffff", "#d3d6db"  # a plate in front, a plate that waits on the display
W, H, Z0, TILT = 17.0, 8.03, 0.75, math.radians(74)  # the display leans back 16 degrees, as a real one
S = 0.6  # size of the display in the room: the studio lights stand clear of it


def _means(root):
    return {
        "root": root,
        "edge": mat("edge", "#f2f4f7", rough=0.22, metal=0.85),
        "soft": mat("soft", "#ccd0d6", rough=0.6),
        "ink": mat("ink", INK, rough=0.45, coat=0.2),
        "acc": mat("acc", ACC, rough=0.45, coat=0.2, emit=0.2, emit_col=ACC),
        "white": mat("white", WHITE, rough=0.6, emit=0.4, emit_col=WHITE),
    }


def display():
    """one thin display, 17 wide and 8 high, on an empty desk. Put plates on it; frame() says which part the picture shows.
    display()["base"] is the parent of a real object that stands beside it."""
    base, root = grp(), grp()
    base.scale = (S, S, S)
    root.parent, root.location, root.rotation_euler = base, (0, 0, Z0), (TILT, 0, 0)
    alu, M = mat("alu", "#c4c7cd", rough=0.34, metal=0.9), {**_means(root), "base": base}
    slab(M, 0, H / 2, W + 0.16, H + 0.16, -0.14, alu, 0.16, 0.16)
    slab(M, 0, H / 2, W + 0.1, H + 0.1, -0.05, mat("bezel", "#15171b", rough=0.3), 0.14, 0.06)
    slab(M, 0, H / 2, W - 0.12, H - 0.12, -0.01, mat("screen", "#bfc4cb", rough=0.75, spec=0.2, emit=0.1, emit_col="#dfe5ee"), 0.08, 0.03)
    slab(M, 0, 0.9, 2.2, 3.1, -0.3, alu, 0.05, 0.12)
    box(4.4, 2.3, 0.07, alu, (0, 0.05, 0), 0.05).parent = base
    return M


def frame(x0, x1, y0, y1, n=0.0):
    """this part of the display, at the distance n in front of it, must be in the picture"""
    for x in (x0, x1):
        for v in (y0, y1):
            y, z = v * math.cos(TILT) - n * math.sin(TILT), Z0 + v * math.sin(TILT) + n * math.cos(TILT)
            seen(x * S, y * S, z * S, 0.02, 0.02, 0.02)


def slab(Q, x, y, w, h, n, m, r=0.1, t=0.04):
    """thin panel on a surface: centre x, y, distance n in front of it"""
    o = rbox(w, h, t, r, m, 8)
    o.location, o.parent = (x, y, n), Q["root"]
    return o


def size(lines, h, fit):
    """one height for all lines of a text: h, or less when the longest would be wider than fit"""
    return min([h] + [fit / LABELS[s]["ratio"] for s in lines])


def text(Q, s, h, x, y, col=None, n=0.07, align=-1, fit=None):
    """print on a surface, from x to the right (align=0: x is the middle)"""
    o = label(s, h, col or Q.get("print", INK), (x, y, n), align=align, fit=fit, extent=False, glow=1.0)
    b = o.data.materials[0].node_tree.nodes["Principled BSDF"].inputs  # print shines by itself: no studio light on it
    b["Base Color"].default_value, b["Specular IOR Level"].default_value = (0, 0, 0, 1), 0
    o.parent = Q["root"]
    k = min(h, fit / LABELS[s]["ratio"]) if fit else h
    w = k * LABELS[s]["ratio"]
    o["line"] = (x - (align + 1) * w / 2, y - k * 0.6, w)  # where under() draws: left end, height, width
    return o


def _body(root, means, name, w, h, m, r, col):
    Q = {**means, "root": root, "w": w, "h": h, "print": col, "name": name}
    slab(Q, 0, 0, w + 0.05, h + 0.05, -0.01, means["edge"], r + 0.02, 0.05)
    slab(Q, 0, 0, w, h, 0, m, r, 0.08)
    return Q


def plate(M, name, x, y, w, h, path, on=LIT, r=0.12):
    """a satin plate on the display. path = [(second, distance from the display, size, lit)]: the first is how it starts; it moves there
    in 0.8 seconds. In front: 0.45 to 1.25 and lit; waiting: 0.05 and not lit."""
    m = mat(name, DIM, rough=0.5, coat=0.15, emit=0.06, emit_col=on)
    col = [on if p[3] else DIM for p in path]
    seq = [(T0 - 0.1, col[0])]
    for p, a, b in zip(path[1:], col, col[1:]):
        seq += [(p[0], a), (p[0] + 0.45, b)]
    fade(m, seq)
    g = grp()
    g.parent = M["root"]

    def go(f):
        n, s = path[0][1:3]
        for t, n1, s1, _ in path[1:]:
            k = smooth(span(f, t, t + 0.8))
            n, s = n + (n1 - n) * k, s + (s1 - s) * k
        return (x, y, n), (0, 0, 0), (s, s, 1)

    anim(g, go, scale=True)
    return _body(g, M, name, w, h, m, r, INK)


def sheet(name, x, w, h, y=0.0, turn=0.0, dark=False, at=None, r=0.09):
    """a large sheet that stands on the ground, no display and no desk: white paper, or dark for what the program holds. turn = degrees
    towards the middle; at = second at which it slides in from the right. The picture shows every sheet whole."""
    m = mat(name, DARK if dark else LIT, rough=0.35 if dark else 0.55, coat=0.4 if dark else 0.1, emit=0.0 if dark else 0.06, emit_col=LIT)
    g = grp()
    spot = V3((x, y, h / 2 + 0.03))

    def go(f):
        k = 1 if at is None else smooth(span(f, at, at + 1.3))
        return spot + V3((20 * (1 - k), 0, 0)), (math.pi / 2, 0, math.radians(turn))

    anim(g, go)  # it waits 20 to the right, outside every view: a hidden group would leave its children visible
    seen(x, y, 0, w, 0.6, h)
    return _body(g, _means(g), name, w, h, m, r, WHITE if dark else INK)


def come(Q, parts, t, dy=-0.22):
    """parts of a surface appear together at t and settle softly"""
    g = grp(*parts)
    g.parent = Q["root"]
    anim(g, lambda f: ((0, dy * (1 - out3(span(f, t, t + 0.55))), 0), (0, 0, 0)))
    show(g, t)
    return g


def leave(o, t):
    """there from the first picture, goes away at t"""
    show(o, T0)
    gone(o, t)


def grow(o, x0, y, n, w, a, b):
    """a slab of width w grows from its left end x0 between the seconds a and b"""

    def go(f):
        k = max(0.001, smooth(span(f, a, b)))
        return (x0 + w * k / 2, y, n), (0, 0, 0), (k, 1, 1)

    anim(o, go, scale=True)
    show(o, a)


def head(Q, s, h=0.54):
    """the name of a page or a window, with a thin line under it. Returns the height of the first line of text below it."""
    top, left = Q["h"] / 2, -Q["w"] / 2 + 0.35
    text(Q, s, h, left, top - 0.55, fit=Q["w"] - 0.7)
    slab(Q, 0, top - 1.02, Q["w"] - 0.7, 0.025, 0.045, Q["soft"], 0.01, 0.01)
    return top - 1.65


def lines(Q, words, y, h=0.6, step=1.4, when=None, x=None, col=None):
    """lines of text, one size for all, the first at height y. when = seconds at which each one comes."""
    left = -Q["w"] / 2 + 0.35 if x is None else x
    k, out = size(words, h, Q["w"] / 2 - left - 0.35), []
    for j, s in enumerate(words):
        out.append(text(Q, s, k, left, y - k * step * j, col))
        if when:
            come(Q, [out[-1]], when[j])
    return out


def tag(Q, s, x, y, t, m="acc", h=0.5):
    """a label lands on the surface at t; x = its left edge; m = "acc" (what the voice speaks about) or "ink"."""
    w = h * LABELS[s]["ratio"] + h
    return come(Q, [slab(Q, x + w / 2, y, w, h * 1.55, 0.06, Q[m], h * 0.22, 0.06), text(Q, s, h, x + w / 2, y, WHITE, 0.11, align=0)], t)


def under(Q, o, a, b):
    """a line in the accent grows under a printed line: the voice speaks about these words"""
    o["minor"] = False
    x, y, w = o["line"]
    grow(slab(Q, 0, 0, w, 0.06, 0.06, Q["acc"], 0.02, 0.02), x, y, 0.06, w, a, b)


def bar(Q, x, y, w, k, t, h=0.26):
    """a share k (0 to 1) of a grey bar of width w fills in one second from t"""
    slab(Q, x + w / 2, y, w, h, 0.045, Q["soft"], 0.05, 0.02)
    grow(slab(Q, 0, 0, w * k, h, 0.06, Q["acc"], 0.05, 0.03), x, y, 0.06, w * k, t, t + 1)


def tick(Q, x, y, m="white", h=0.5):
    """the two strokes of a check mark; give them to come()"""
    a, b = slab(Q, x - 0.1 * h / 0.5, y - 0.07 * h / 0.5, 0.18 * h, 0.6 * h, 0.09, Q[m], 0.02, 0.02), slab(Q, x + 0.11 * h / 0.5, y + 0.02 * h / 0.5, 0.18 * h, 1.04 * h, 0.09, Q[m], 0.02, 0.02)
    a.rotation_euler, b.rotation_euler = (0, 0, math.radians(45)), (0, 0, math.radians(-40))
    return [a, b]
