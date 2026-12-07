def rnd2(x):
    return int(x * 100 + 0.5) / 100.0


def clamp(v, lo, hi):
    return max(lo, min(v, hi))


def norm_sku(s):
    s = s.strip().upper().replace(" ", "")
    if len(s) < 6:
        s = s.rjust(6, "0")
    return s[:3] + "-" + s[3:]
