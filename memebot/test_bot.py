import json
import tempfile
import unittest
from pathlib import Path

from bot import HERE, Bot, Market, reject_reason

CFG = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
T0 = 1_800_000_000


def make_pair(**over):
    p = {"chainId": "solana", "pairAddress": "PAIR", "priceUsd": "0.001",
         "baseToken": {"address": "TOK", "symbol": "DOGGO"},
         "liquidity": {"usd": 100000}, "volume": {"h1": 90000},
         "priceChange": {"m5": 5, "h1": 30}, "txns": {"m5": {"buys": 60, "sells": 30}},
         "pairCreatedAt": (T0 - 5 * 3600) * 1000}
    p.update(over)
    return p


class FakeMarket:
    def __init__(self):
        self.data, self.safe, self.down = [make_pair()], True, False

    def candidates(self):
        return ["TOK"]

    def pairs(self, tokens):
        if self.down:
            raise OSError("API em baixo")
        return [p for p in self.data if p["baseToken"]["address"] in tokens]

    def is_safe(self, token, max_score):
        if self.safe is None:
            raise OSError("em baixo")
        return self.safe, "perigo"


class BotTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir, self.now, self.market = Path(tmp.name), T0, FakeMarket()
        self.bot = self.new_bot()

    def new_bot(self):
        return Bot(CFG, self.market, self.dir, lambda: self.now)

    def step(self, seconds=20, **pair):
        self.now += seconds
        if pair:
            self.market.data = [make_pair(**pair)]
        self.bot.cycle()

    @property
    def pos(self):
        return self.bot.state["positions"].get("TOK")

    def trades(self):
        return (self.dir / "trades.csv").read_text(encoding="utf-8")

    def test_buy_size_and_costs(self):
        self.step()
        self.assertAlmostEqual(self.bot.state["cash"], 980)
        # comprar e vender logo ao mesmo preço tem de custar dinheiro
        self.assertTrue(999 < self.bot.equity() < 999.5, self.bot.equity())

    def test_filters(self):
        self.assertIsNone(reject_reason(make_pair(), CFG, T0))
        for bad in ({"liquidity": {"usd": 1000}}, {"liquidity": None}, {"priceUsd": None},
                    {"volume": {}}, {"pairCreatedAt": None}, {"pairCreatedAt": T0 * 1000},
                    {"priceChange": {"m5": 80, "h1": 90}}, {"priceChange": {"m5": 5, "h1": 900}},
                    {"txns": {}}, {"txns": {"m5": {"buys": 90, "sells": 0}}}):
            self.assertIsNotNone(reject_reason(make_pair(**bad), CFG, T0), bad)

    def test_unsafe_or_unverified_is_not_bought(self):
        for self.market.safe in (False, None):
            self.step()
            self.assertIsNone(self.pos)

    def test_stop_loss_and_cooldown(self):
        self.step()
        self.step(priceUsd="0.0008")
        self.assertIsNone(self.pos)
        self.assertIn("stop loss", self.trades())
        self.step(priceUsd="0.001")
        self.assertIsNone(self.pos)
        self.step(25 * 3600, pairCreatedAt=(T0 + 20 * 3600) * 1000)
        self.assertIsNotNone(self.pos)

    def test_take_profit_then_trailing(self):
        self.step()
        qty = self.pos["qty"]
        self.step(priceUsd="0.0014")
        self.assertAlmostEqual(self.pos["qty"], qty / 2)
        self.step(priceUsd="0.002")
        self.assertIsNotNone(self.pos)
        self.step(priceUsd="0.0016")
        self.assertIsNone(self.pos)
        self.assertIn("trailing stop", self.trades())
        self.assertGreater(self.bot.state["cash"], 1000)

    def test_liquidity_drain(self):
        self.step()
        self.step(liquidity={"usd": 30000})
        self.assertIn("liquidez a fugir", self.trades())

    def test_timeout(self):
        self.step()
        self.step(CFG["max_hold_minutes"] * 60)
        self.assertIn("tempo máximo", self.trades())

    def test_missing_pair_is_total_loss_but_outage_is_not(self):
        self.step()
        self.market.down = True
        self.step(3600)
        self.assertIsNotNone(self.pos)
        self.market.down, self.market.data = False, []
        self.step()
        self.assertIsNotNone(self.pos)
        self.step(601)
        self.assertIsNone(self.pos)
        self.assertAlmostEqual(self.bot.state["cash"], 980)

    def test_daily_loss_limit(self):
        self.step()
        self.assertTrue(self.bot.can_open())
        self.bot.state["cash"] -= 60
        self.assertFalse(self.bot.can_open())
        self.now += 86400
        self.assertTrue(self.bot.can_open())

    def test_max_positions(self):
        self.step()
        for i in range(CFG["max_open_positions"] - 1):
            self.bot.state["positions"][f"X{i}"] = dict(self.pos)
        self.assertFalse(self.bot.can_open())

    def test_state_survives_restart(self):
        self.step()
        self.assertEqual(self.new_bot().state, self.bot.state)

    def test_dashboard(self):
        evil = {"address": "TOK", "symbol": "<script>x</script>"}
        self.step(baseToken=evil)
        page = (self.dir / "dashboard.html").read_text(encoding="utf-8")
        self.assertNotIn("<script", page)
        self.assertIn("comprada", page)
        self.step(priceUsd="0.0008", baseToken=evil)
        self.assertIn("stop loss", (self.dir / "dashboard.html").read_text(encoding="utf-8"))


class MarketTest(unittest.TestCase):
    def test_rugcheck_and_candidates(self):
        m = Market("solana")
        for rep, ok in (({"score_normalised": 5, "risks": []}, True),
                        ({"score_normalised": 5, "risks": None}, True),
                        ({"score_normalised": 90, "risks": []}, False),
                        ({}, False),
                        ({"score_normalised": 5, "risks": [{"name": "x", "level": "danger"}]}, False)):
            m._get = lambda url, rep=rep: rep
            self.assertEqual(m.is_safe("T", 40)[0], ok, rep)
        m._get = lambda url: [{"chainId": "solana", "tokenAddress": "A"},
                              {"chainId": "base", "tokenAddress": "B"}]
        self.assertEqual(m.candidates(), ["A"])


if __name__ == "__main__":
    unittest.main()
