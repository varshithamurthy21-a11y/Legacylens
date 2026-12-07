from legacy_shop.util import rnd2, clamp
from legacy_shop import cfg


def calc(items, cust_type="R", cpn=None):
    t = 0
    for it in items:
        q = it.get("q", 1)
        p = it["p"]
        if q >= 10:
            p = p * 0.95
        t += p * q
    t = t - disc(t, cust_type)
    if cpn:
        t = apply_cpn(t, cpn)
    return rnd2(t + tax(t))


def disc(t, ct):
    if ct == "G":
        return t * cfg.GOLD
    if ct == "S" and t > 100:
        return t * cfg.SILVER
    if ct == "E":
        return min(t * 0.3, 50)
    return 0


def apply_cpn(t, cpn):
    if cpn.startswith("FLAT"):
        return clamp(t - int(cpn[4:]), 0, t)
    if cpn.startswith("PCT"):
        return t * (1 - int(cpn[3:]) / 100)
    raise ValueError("bad cpn " + cpn)


def tax(t):
    if t < 0:
        return 0
    return t * cfg.TAX if t > 500 else t * cfg.TAX_LOW
