from legacy_shop.util import norm_sku
from legacy_shop import cfg


class Inv:
    def __init__(self):
        self.d = {}
        self.log = []

    def add(self, sku, n):
        k = norm_sku(sku)
        self.d[k] = self.d.get(k, 0) + n
        self.log.append(("A", k, n))
        return self.d[k]

    def take(self, sku, n):
        k = norm_sku(sku)
        have = self.d.get(k, 0)
        if n > have:
            return False
        self.d[k] = have - n
        self.log.append(("T", k, n))
        return True

    def low(self):
        return sorted(k for k, v in self.d.items() if v <= cfg.LOW_STOCK)
