"""Draw the figures in the docs as inline SVG.

  uv run script/figures.py

Each figure goes to docs/assets/figures/NAME.svg, and a page pulls it in with
--8<-- "docs/assets/figures/NAME.svg". The SVG has no colors or fonts of its own.
The classes in docs/assets/stylesheets/extra.css style it, so it follows the light
and dark schemes. The timelines read the vault's constants from a vault on
CoreSim, so a figure cannot drift from the contract.
The other numbers come from the worked examples on each page.
"""

from __future__ import annotations

import sys
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

import helpers as h

OUT = ROOT / "docs" / "assets" / "figures"
W = 720
LEFT = 178


class Scale:
    """Piecewise linear scale. Each segment maps [t0, t1] to [x0, x1]."""

    def __init__(self, *segments: tuple[float, float, float, float]):
        self.segments = segments

    def __call__(self, t: float) -> float:
        for t0, t1, x0, x1 in self.segments:
            if t0 <= t <= t1:
                return x0 + (t - t0) * (x1 - x0) / (t1 - t0)
        raise ValueError(f"{t} is outside the scale")


class Svg:
    def __init__(self, height: int, label: str, width: int = W, left: int = LEFT):
        self.width, self.height, self.label = width, height, label
        self.left, self.right = left, width - 20
        self.parts: list[str] = []

    def line(self, x1, y1, x2, y2, cls="rule"):
        self.parts.append(
            f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" class="{cls}"/>'
        )

    def path(self, points, cls, close=False):
        d = " ".join(
            f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}"
            for i, (x, y) in enumerate(points)
        )
        self.parts.append(f'<path d="{d}{" Z" if close else ""}" class="{cls}"/>')

    def rect(self, x, y, w, h, cls="band"):
        self.parts.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" class="{cls}"/>'
        )

    def dot(self, x, y, cls, r=3.5):
        self.parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" class="{cls}"/>')

    def text(self, x, y, s, cls="", anchor="start"):
        self.parts.append(
            f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="{anchor}" class="{cls}">{escape(s)}</text>'
        )

    def cross(self, x, y, cls="stop", r=4):
        self.line(x - r, y - r, x + r, y + r, cls)
        self.line(x - r, y + r, x + r, y - r, cls)

    def arrow(self, x, y, dx, dy):
        """A small filled head with its tip at (x, y), pointing along (dx, dy)."""
        bx, by = x - 7 * dx, y - 7 * dy
        self.path(
            [(x, y), (bx - 4 * dy, by - 4 * dx), (bx + 4 * dy, by + 4 * dx)],
            "accf",
            True,
        )

    def lane(self, y, title, sub=""):
        self.text(self.left - 14, y + 4, title, "ink", "end")
        if sub:
            self.text(self.left - 14, y + 18, sub, "small", "end")

    def bracket(self, x1, x2, y, label):
        self.path([(x1, y - 4), (x1, y), (x2, y), (x2, y - 4)], "rule")
        self.text((x1 + x2) / 2, y + 15, label, "small", "middle")

    def axis(self, x_of, y, ticks, labels):
        self.line(self.left, y, self.right, y, "rule")
        for t in ticks:
            self.line(x_of(t), y, x_of(t), y + 4, "rule")
        for t, s in labels:
            self.text(x_of(t), y + 17, s, "small", "middle")

    def broken_axis(self, x_of, y, x_gap, labels):
        """A time axis with a break at x_gap, drawn as two short slashes."""
        self.line(self.left, y, x_gap - 12, y, "rule")
        self.line(x_gap + 12, y, self.right, y, "rule")
        for dx in (-3, 3):
            self.line(x_gap + dx - 3, y + 5, x_gap + dx + 3, y - 5, "rule")
        for t, s in labels:
            self.line(x_of(t), y, x_of(t), y + 4, "rule")
            self.text(x_of(t), y + 17, s, "small", "middle")

    def render(self):
        return (
            f'<svg viewBox="0 0 {self.width} {self.height}" style="max-width:{self.width * 1.1:.0f}px" role="img" '
            f'aria-label="{escape(self.label)}">' + "".join(self.parts) + "</svg>"
        )


def save(name: str, caption: str, *panels: Svg, wide: bool = True):
    """Write one figure. Two or more panels sit side by side and wrap on a phone."""
    body = "".join(p.render() for p in panels)
    if len(panels) > 1:
        body = f'<div class="panels">{body}</div>'
    cls = "cc-fig wide" if wide else "cc-fig"
    (OUT / f"{name}.svg").write_text(
        f'<figure class="{cls}">{body}<figcaption>{escape(caption)}</figcaption></figure>\n'
    )


def usd(n) -> str:
    return f"${n:,}"


_deployed = h.make_vault(h.install_sim())
VAULT = _deployed.vault
RULES = VAULT._constants  # the fixed rules, read from the compiled vault
WAIT, LOCK = VAULT.redeem_wait() // h.DAY, VAULT.timelock() // h.DAY


def hour():
    """Three requests around the cutoff, from the table on the page."""
    f = Svg(
        200,
        "Three requests around the 11:00 cutoff and the settle that prices each one",
    )
    x = Scale((0, 150, f.left, f.right))
    top, bottom = 38, 162
    cut, hr = RULES.CUTOFF / 60, RULES.PERIOD // 60

    def clock(m):
        return f"{10 + int(m) // 60}:{int(m) % 60:02d}:{round(m % 1 * 60):02d}"

    for at in (hr, 2 * hr):
        f.rect(x(at - cut), top, x(at) - x(at - cut), bottom - top)
        f.line(x(at), top, x(at), bottom, "rule strong")
        f.text(x(at), top - 22, f"{clock(at)[:-3]} settle", "ink", "middle")
        f.text(x(at - cut) - 4, top - 6, "cutoff", "small", "end")

    def request(y, t, at, who, ask, wait_note, claim_note):
        f.lane(y, who, f"asks at {ask}")
        f.line(x(t), y, x(at), y, "wait")
        f.line(x(at), y, x(150), y, "claim")
        f.dot(x(t), y, "hollow")
        f.dot(x(at), y, "accf")
        if wait_note:
            f.text(x(t) + 6, y - 9, wait_note, "small")
        f.text(x(at) + 6, y - 9, f"{claim_note}priced at {clock(at)[:-3]}", "small")

    carol, dan = hr - cut - 1 / 60, hr - cut
    request(66, 20, hr, "Bob", "10:20", "waits for the next settle", "")
    request(104, carol, hr, "Carol", clock(carol), "", "1 second early, so ")
    request(142, dan, 2 * hr, "Dan", clock(dan), "inside the cutoff, so it waits", "")
    f.axis(
        x,
        172,
        range(0, 151, 15),
        [(m, clock(m)[:-3]) for m in range(0, 151, 30)],
    )
    save(
        "hour",
        f"The last settle ran at 10:00. Each shaded band is the {cut:g}-minute cutoff before a "
        "settle. A thin line waits for a price, and a thick line is ready to claim.",
        f,
    )


def loop():
    """Home: the $10M vault example, as who owns the value after each step."""
    names = ("Others", "Alice", "Bob", "Fee")
    shares = {"Others": Decimal(9_000_000), "Alice": Decimal(1_000_000)}
    value = Decimal(10_000_000)
    steps = [("Start", dict(shares), value, None, ["no cash moved"])]

    deposit = Decimal(1_000_500)
    shares["Bob"] = deposit / (
        value / sum(shares.values()) * (10_000 + RULES.SPREAD) / 10_000
    )
    value += deposit
    steps.append(
        ("1. Bob deposits", dict(shares), value, None, [f"push {usd(deposit)}"])
    )

    total = sum(shares.values())
    high_water, value = (
        value / total,
        Decimal(12_100_000),
    )  # the spread lifted the high-water mark
    fee = (value / total - high_water) * total / 5
    shares["Fee"] = fee * total / (value - fee)
    steps.append(("2. The fee", dict(shares), value, None, ["no cash moved"]))

    redeemed = shares.pop("Alice")
    paid = (
        value
        / sum(shares.values(), redeemed)
        * redeemed
        * (10_000 - RULES.SPREAD)
        / 10_000
    )
    pull = paid * (10_000 + RULES.PULL_MARGIN) / 10_000
    value -= paid
    cash = [f"pull ${pull:,.2f}", f"push back ${pull - paid:,.2f}"]
    steps.append(("3. Alice redeems", dict(shares), value, paid, cash))
    assert (round(fee), round(shares["Fee"], 2), round(paid, 2)) == (
        219_900,
        Decimal("203609.40"),
        Decimal("1079469.09"),
    )

    f = Svg(
        392,
        "The value of the example vault after each step, split by who owns it",
        left=20,
    )
    base, k = 300, 260 / 12_100_000
    tone = dict(zip(names, ("tone1", "tone2", "tone3", "accf")))
    for i, (title, held, value, claim, cash) in enumerate(steps):
        x = f.left + i * 172
        total, y, labels = sum(held.values()), base, []
        for who in names:
            if who in held:
                worth = held[who] * value / total
                h = float(worth) * k
                f.rect(x, y - h, 40, h, f"{tone[who]} seg")
                labels.append([y - h / 2, f"{who} {usd(round(worth))}", "small num"])
                y -= h
        if claim:
            h = float(claim) * k
            f.rect(x, y - 6 - h, 40, h, "need")
            labels.append([y - 6 - h / 2 + 7, usd(round(claim)), "small num"])
            labels.append([y - 6 - h / 2 - 6, "Set aside for Alice", "small"])
        for a, b in pairwise(labels):
            b[0] = min(b[0], a[0] - 13)
        for ly, s, cls in labels:
            f.text(x + 48, ly + 4, s, cls)
        f.text(x, base + 22, title, "ink")
        f.text(x, base + 40, f"${value / total:.2f} a share", "small num")
        f.text(
            x, base + 55, f"{total:,.2f}".removesuffix(".00") + " shares", "small num"
        )
        for j, s in enumerate(cash):
            f.text(x, base + 73 + 15 * j, s, "small num")
    save(
        "loop",
        "The vault's value after each step, split by who owns it. The dashed box is "
        "Alice's USDC, set aside until she claims it.",
        f,
    )


def redemptions():
    """Redemptions: what the settles around the due hour do in each of the three cash cases."""
    f = Svg(200, "What the settles around the due hour do in each of the three cases")
    gap = f.left + 62
    freed, end = 3, 6  # the hour the manager frees the cash in the third case
    x = Scale((-5, -4, f.left, gap - 14), (-3, end, gap + 14, f.right))
    for t in range(-2, end):
        f.line(x(t), 18, x(t), 166, "rule faint")

    def case(y, title, sub):
        f.lane(y, title, sub)
        f.line(x(-4.5), y, x(-4), y, "wait")
        f.line(x(-3), y, x(-2), y, "wait")
        f.dot(x(-4.5), y, "hollow")
        f.dot(x(-2), y, "hollow")

    y = 42
    case(y, "Free on HyperCore", "")
    f.line(x(-2), y, x(0), y, "wait")
    f.line(x(0), y, x(end), y, "claim")
    f.text(x(-2) + 6, y - 9, "pull", "small")
    f.dot(x(0), y, "accf")
    f.text(x(0) + 6, y - 9, "filled at the due hour", "small")

    y = 88
    case(y, "Price rises 2%", "in the last hour")
    f.line(x(-2), y, x(1), y, "wait")
    f.line(x(1), y, x(end), y, "claim")
    f.text(x(-2) + 6, y - 9, "pull", "small")
    f.dot(x(0), y, "hollow")
    f.text(x(0), y + 18, "pull the rest", "small", "middle")
    f.dot(x(1), y, "accf")
    f.text(x(1) + 6, y - 9, "filled an hour late", "small")

    y = 134
    case(y, "Held in positions", "manager frees it late")
    f.line(x(-2), y, x(freed + 1), y, "wait dash")
    f.line(x(freed + 1), y, x(end), y, "claim")
    f.text(x(-2) + 6, y - 9, "waits for the manager", "small")
    f.dot(x(freed), y, "hollow")
    f.text(x(freed), y + 18, "manager frees it, pull", "small", "middle")
    f.dot(x(freed + 1), y, "accf")
    f.text(x(freed + 1) + 6, y - 9, "filled", "small")
    f.broken_axis(
        x,
        174,
        gap,
        [(-4.5, "request")]
        + [(t, "due hour" if t == 0 else f"{t:+d} h") for t in range(-2, end, 2)],
    )
    save(
        "redemptions",
        f"Each case starts with a request. The break in the axis hides the wait, {WAIT} days in "
        "our vault, while the money keeps trading. In the third case the manager frees the "
        "cash after the due hour. The redemption waits, the next settle pulls the cash, and the one "
        "after it fills the batch.",
        f,
    )


def timelock():
    """Safety, timelock: a risky change and a redemption asked for on the same day."""
    f = Svg(
        200,
        f"A risky change waits {LOCK} days, and a redemption asked for on day 0 is paid by day {WAIT}",
    )
    x = Scale((0, LOCK + 1, f.left, f.right))
    paid = WAIT
    y = 48
    f.lane(y, "Owner proposes 10x", "Proposed event")
    f.line(x(0), y, x(LOCK), y, "wait")
    f.dot(x(0), y, "hollow")
    f.dot(x(LOCK), y, "stopf")
    f.text(x(0) + 6, y - 9, "pending. A guardian or the owner can cancel it", "small")
    f.text(x(LOCK) - 6, y - 9, "can start", "small", "end")

    y = 100
    f.lane(y, "Alice redeems", "asks on day 0")
    f.line(x(0), y, x(WAIT), y, "wait")
    f.line(x(paid), y, x(LOCK + 1), y, "claim")
    f.dot(x(0), y, "hollow")
    f.dot(x(WAIT), y, "accf")
    f.text(x(0) + 6, y - 9, "stays in the vault for the wait", "small")
    f.text(x(WAIT) + 6, y - 9, "paid at the due hour", "small")
    f.text(x(paid) + 6, y + 18, "can claim, about a week before the change", "small")

    f.bracket(x(0), x(WAIT), 140, f"redeem_wait, {WAIT} days")
    f.bracket(
        x(WAIT),
        x(LOCK),
        140,
        f"about {LOCK - WAIT} days spare, to see the change and ask",
    )
    f.axis(
        x,
        172,
        range(LOCK + 2),
        [(d, f"day {d}" if d == 0 else str(d)) for d in range(LOCK + 2)],
    )
    save(
        "timelock",
        f"redeem_wait is {WAIT} days and the timelock is {LOCK} days. The manager frees the cash "
        "during the wait, so the redemption is paid at its due hour.",
        f,
    )


def late():
    """Deposits, cutoff: a settle that runs late, and the two requests around it."""
    f = Svg(172, "A settle that runs 20 minutes late, and the two requests after 11:00")
    x = Scale((30, 170, f.left, f.right))
    top, bottom = 38, 124
    cut, hr = RULES.CUTOFF / 60, RULES.PERIOD // 60
    due, ran = hr, hr + 20
    after = ran + hr

    def clock(m):
        return f"{10 + int(m) // 60}:{int(m) % 60:02d}"

    for at in (due, after):
        f.rect(x(at - cut), top, x(at) - x(at - cut), bottom - top)
        f.text(x(at - cut) - 4, top - 6, "cutoff", "small", "end")
    f.line(x(due), top, x(due), bottom, "need")
    f.text(x(due), top - 22, f"{clock(due)} due", "small", "middle")
    for at in (ran, after):
        f.line(x(at), top, x(at), bottom, "rule strong")
        f.text(x(at), top - 22, f"{clock(at)} settle", "ink", "middle")

    def request(y, t, who, note=""):
        f.lane(y, who, f"asks at {clock(t)}")
        f.line(x(t), y, x(after), y, "wait")
        f.line(x(after), y, x(170), y, "claim")
        f.dot(x(t), y, "hollow")
        f.dot(x(after), y, "accf")
        if note:
            f.text(x(ran) + 6, y - 9, note, "small")
        f.text(x(after) + 6, y - 9, f"priced at {clock(after)}", "small")

    request(70, due + 10, "Erin", "after 11:00, so 11:20 skips it")
    request(108, ran + 20, "Frank")
    f.axis(
        x,
        134,
        range(30, 171, 10),
        [(m, clock(m)) for m in range(30, 171, 30)],
    )
    save(
        "late",
        f"The 11:00 settle runs at 11:20. Its {cut:g}-minute cutoff still counts from 11:00, so "
        "Erin waits for the next settle like Frank. The next settle can run from 12:20, an hour "
        "after the last one.",
        f,
    )


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for draw in (hour, late, loop, redemptions, timelock):
        draw()
        print(f"wrote {draw.__name__}.svg")
