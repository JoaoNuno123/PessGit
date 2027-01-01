#!/usr/bin/env python3
"""Bot de meme coins em modo simulação (paper trading).

Usa preços reais da DexScreener e dinheiro fictício. Não tem acesso a nenhuma
carteira e não envia transações. Só precisa de Python 3.9+.

    python3 bot.py run          corre até Ctrl+C
    python3 bot.py run --once   faz um único ciclo
    python3 bot.py report       mostra os resultados
"""
import argparse
import csv
import json
import os
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import dashboard

HERE = Path(__file__).resolve().parent
DEX = "https://api.dexscreener.com"
RUGCHECK = "https://api.rugcheck.xyz/v1"
TRADE_FIELDS = ["time", "side", "symbol", "token", "usd", "price", "pnl", "reason"]


def num(value):
    """Converte para float; campos em falta na API contam como 0."""
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


# --------------------------------------------------------------- dados

class Market:
    """Acesso às APIs públicas (não é preciso chave)."""

    def __init__(self, chain):
        self.chain = chain

    def _get(self, url):
        req = urllib.request.Request(
            url, headers={"User-Agent": "memebot/1.0", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)

    def candidates(self):
        """Endereços de tokens em destaque na DexScreener."""
        found = {}
        for path in ("token-profiles/latest/v1", "token-boosts/latest/v1",
                     "token-boosts/top/v1"):
            for item in self._get(f"{DEX}/{path}"):
                if item.get("chainId") == self.chain and item.get("tokenAddress"):
                    found[item["tokenAddress"]] = True
        return list(found)

    def pairs(self, tokens):
        """Todos os pares dos tokens indicados (a API aceita 30 por pedido)."""
        out = []
        for i in range(0, len(tokens), 30):
            out += self._get(f"{DEX}/tokens/v1/{self.chain}/{','.join(tokens[i:i + 30])}")
        return out

    def is_safe(self, token, max_score):
        """Verificação RugCheck. Devolve (ok, motivo)."""
        if self.chain != "solana":
            return False, "RugCheck só cobre Solana"
        rep = self._get(f"{RUGCHECK}/tokens/{token}/report/summary")
        dangers = [r.get("name", "?") for r in rep.get("risks") or []
                   if r.get("level") == "danger"]
        if dangers:
            return False, "RugCheck: " + ", ".join(dangers)
        score = rep.get("score_normalised")
        if score is None or score > max_score:
            return False, f"RugCheck: pontuação {score}"
        return True, ""


# ---------------------------------------------------------- estratégia

def reject_reason(pair, cfg, now):
    """Motivo para não comprar este par, ou None se passar todos os filtros."""
    liq = num((pair.get("liquidity") or {}).get("usd"))
    vol = num((pair.get("volume") or {}).get("h1"))
    change = pair.get("priceChange") or {}
    m5, h1 = num(change.get("m5")), num(change.get("h1"))
    tx = (pair.get("txns") or {}).get("m5") or {}
    buys, sells = num(tx.get("buys")), num(tx.get("sells"))
    created = num(pair.get("pairCreatedAt")) / 1000
    age = (now - created) / 3600

    if num(pair.get("priceUsd")) <= 0:
        return "sem preço"
    if liq < cfg["min_liquidity_usd"]:
        return "liquidez baixa"
    if vol < cfg["min_volume_h1_usd"]:
        return "volume baixo"
    if not created or not cfg["min_age_hours"] <= age <= cfg["max_age_hours"]:
        return "idade fora do intervalo"
    if not cfg["min_change_m5_pct"] <= m5 <= cfg["max_change_m5_pct"]:
        return "variação 5m fora do intervalo"
    if not cfg["min_change_h1_pct"] <= h1 <= cfg["max_change_h1_pct"]:
        return "variação 1h fora do intervalo"
    if buys + sells < max(1, cfg["min_txns_m5"]):
        return "poucas transações"
    # Quase sem vendas pode significar que ninguém consegue vender (honeypot).
    if not cfg["min_buy_ratio_m5"] <= buys / (buys + sells) <= cfg["max_buy_ratio_m5"]:
        return "rácio de compras fora do intervalo"
    return None


def exit_signal(pos, price, liq, cfg, now):
    """Devolve (fração a vender, motivo), ou None para manter a posição."""
    gain = (price / pos["entry"] - 1) * 100
    from_peak = (price / pos["peak"] - 1) * 100
    if liq < pos["entry_liq"] * (1 - cfg["max_liquidity_drop_pct"] / 100):
        return 1.0, "liquidez a fugir"
    if gain <= -cfg["stop_loss_pct"]:
        return 1.0, "stop loss"
    if pos["took_profit"] and from_peak <= -cfg["trailing_stop_pct"]:
        return 1.0, "trailing stop"
    if now - pos["opened"] >= cfg["max_hold_minutes"] * 60:
        return 1.0, "tempo máximo"
    if not pos["took_profit"] and gain >= cfg["take_profit_pct"]:
        return cfg["take_profit_sell_pct"] / 100, "take profit"
    return None


# ------------------------------------------------------ bot / carteira

class Bot:
    def __init__(self, cfg, market, folder=HERE, clock=time.time):
        self.cfg, self.market, self.clock = cfg, market, clock
        self.state_file = Path(folder) / "state.json"
        self.trades_file = Path(folder) / "trades.csv"
        self.dashboard_file = Path(folder) / "dashboard.html"
        self.scan = []  # resultado da última procura, para o painel
        if self.state_file.exists():
            self.state = json.loads(self.state_file.read_text(encoding="utf-8"))
        else:
            self.state = {"initial": cfg["initial_cash_usd"],
                          "cash": cfg["initial_cash_usd"], "positions": {},
                          "cooldown": {}, "day": "", "day_equity": 0}

    # --- custos simulados

    def _keep(self, usd, liq):
        """Fração que sobra de uma troca após comissão, slippage e impacto.

        Impacto de um pool de produto constante, em que metade da liquidez
        está do lado do dinheiro.
        """
        side = liq / 2
        impact = usd / (side + usd) if usd > 0 else 0
        cost = (self.cfg["swap_fee_pct"] + self.cfg["extra_slippage_pct"]) / 100
        return (1 - impact) * (1 - cost)

    def _proceeds(self, qty, price, liq):
        gross = qty * price
        return max(0.0, gross * self._keep(gross, liq) - self.cfg["network_fee_usd"])

    def equity(self):
        """Valor total se tudo fosse vendido agora, já com custos."""
        return self.state["cash"] + sum(
            self._proceeds(p["qty"], p["last"], p["last_liq"])
            for p in self.state["positions"].values())

    # --- ordens simuladas

    def _log(self, side, pos, token, usd, price, pnl, reason):
        when = datetime.fromtimestamp(self.clock(), timezone.utc)
        new = not self.trades_file.exists()
        with self.trades_file.open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(TRADE_FIELDS)
            w.writerow([when.isoformat(timespec="seconds"), side, pos["symbol"], token,
                        f"{usd:.4f}", f"{price:.12g}",
                        "" if pnl is None else f"{pnl:.4f}", reason])
        extra = "" if pnl is None else f"  resultado ${pnl:+.2f}"
        print(f"[{when:%H:%M:%S}] {side} {pos['symbol']}  ${usd:.2f}{extra}  ({reason})")

    def buy(self, token, pair):
        usd = min(self.equity() * self.cfg["position_pct"] / 100, self.state["cash"])
        spend = usd - self.cfg["network_fee_usd"]
        if spend <= 0:
            return
        price, liq = num(pair["priceUsd"]), num(pair["liquidity"]["usd"])
        now = self.clock()
        pos = {"symbol": (pair.get("baseToken") or {}).get("symbol", "?"),
               "pair": pair["pairAddress"], "qty": spend * self._keep(spend, liq) / price,
               "cost": usd, "entry": price, "peak": price, "last": price,
               "entry_liq": liq, "last_liq": liq, "opened": now,
               "took_profit": False}
        self.state["cash"] -= usd
        self.state["positions"][token] = pos
        self._log("COMPRA", pos, token, usd, price, None, "entrada")
        self.save()

    def sell(self, token, fraction, price, liq, reason):
        pos = self.state["positions"][token]
        received = self._proceeds(pos["qty"] * fraction, price, liq)
        cost = pos["cost"] * fraction
        self.state["cash"] += received
        if fraction >= 1:
            del self.state["positions"][token]
            self.state["cooldown"][token] = self.clock() + self.cfg["cooldown_hours"] * 3600
        else:
            pos["qty"] *= 1 - fraction
            pos["cost"] -= cost
            pos["took_profit"] = True
        self._log("VENDA", pos, token, received, price, received - cost, reason)
        self.save()

    # --- ciclo

    def manage_positions(self):
        positions = self.state["positions"]
        if not positions:
            return
        # Se o pedido falhar há exceção, e a posição não é dada como perdida.
        pairs = {p.get("pairAddress"): p for p in self.market.pairs(list(positions))}
        now = self.clock()
        for token, pos in list(positions.items()):
            pair = pairs.get(pos["pair"])
            price = num(pair.get("priceUsd")) if pair else 0
            if price <= 0:
                # O par deixou de existir na API: o mais prudente é assumir perda total.
                pos["missing"] = pos.get("missing") or now
                if now - pos["missing"] >= self.cfg["missing_data_minutes"] * 60:
                    self.sell(token, 1.0, 0.0, 0.0, "par desapareceu")
                continue
            pos.pop("missing", None)
            liq = num((pair.get("liquidity") or {}).get("usd"))
            pos.update(last=price, last_liq=liq, peak=max(pos["peak"], price))
            signal = exit_signal(pos, price, liq, self.cfg, now)
            if signal:
                self.sell(token, signal[0], price, liq, signal[1])

    def can_open(self):
        """Limites globais de risco."""
        day = datetime.fromtimestamp(self.clock(), timezone.utc).date().isoformat()
        equity = self.equity()
        if self.state["day"] != day:
            self.state.update(day=day, day_equity=equity)
        floor = self.state["day_equity"] * (1 - self.cfg["max_daily_loss_pct"] / 100)
        return (equity > floor
                and len(self.state["positions"]) < self.cfg["max_open_positions"])

    def find_entries(self):
        now = self.clock()
        self.scan = []
        self.state["cooldown"] = {t: u for t, u in self.state["cooldown"].items() if u > now}
        if not self.can_open():
            return
        skip = self.state["positions"].keys() | self.state["cooldown"].keys()
        tokens = [t for t in self.market.candidates() if t not in skip]

        best = {}  # o par com mais liquidez de cada token
        for pair in self.market.pairs(tokens):
            token = (pair.get("baseToken") or {}).get("address")
            liq = num((pair.get("liquidity") or {}).get("usd"))
            if token in tokens and (token not in best or liq > best[token][0]):
                best[token] = (liq, pair)

        good, scan = [], {}
        for token, (liq, pair) in best.items():
            why = reject_reason(pair, self.cfg, now)
            scan[token] = {"symbol": pair["baseToken"].get("symbol", "?"), "liq": liq,
                           "why": why or "passou os filtros"}
            if why is None:
                good.append((token, pair))
        self.scan = list(scan.values())
        good.sort(key=lambda x: num(x[1]["volume"]["h1"]), reverse=True)
        for token, pair in good:
            if not self.can_open():
                break
            try:
                ok, why = self.market.is_safe(token, self.cfg["max_rugcheck_score"])
            except Exception as e:  # sem verificação não se compra
                ok, why = False, f"RugCheck indisponível: {e}"
            if ok:
                self.buy(token, pair)
                scan[token]["why"] = "comprada"
            else:
                scan[token]["why"] = why
                print(f"  rejeitado {pair['baseToken'].get('symbol', '?')}: {why}")

    def cycle(self):
        # Falhar a procura de entradas nunca pode impedir a gestão das saídas.
        for step in (self.manage_positions, self.find_entries):
            try:
                step()
            except Exception as e:
                print(f"  erro em {step.__name__}: {e}")
        self.save()
        try:
            self.dashboard_file.write_text(dashboard.render(self), encoding="utf-8")
        except Exception as e:  # o painel nunca pode parar o bot
            print(f"  erro no painel: {e}")

    def save(self):
        tmp = self.state_file.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.state, indent=1), encoding="utf-8")
        os.replace(tmp, self.state_file)

    def report(self):
        eq, start = self.equity(), self.state["initial"]
        print(f"Valor total: ${eq:.2f}  ({(eq / start - 1) * 100:+.2f}% desde ${start:.2f})")
        print(f"Dinheiro livre: ${self.state['cash']:.2f}")
        for p in self.state["positions"].values():
            print(f"  aberta {p['symbol']}: {(p['last'] / p['entry'] - 1) * 100:+.1f}%")
        pnls = []
        if self.trades_file.exists():
            with self.trades_file.open(newline="", encoding="utf-8") as f:
                pnls = [float(r["pnl"]) for r in csv.DictReader(f) if r["pnl"]]
        if pnls:
            wins = [p for p in pnls if p > 0]
            print(f"Vendas: {len(pnls)}  |  com lucro: {len(wins) / len(pnls):.0%}  |  "
                  f"resultado: ${sum(pnls):+.2f}  |  melhor ${max(pnls):+.2f}, pior ${min(pnls):+.2f}")
        else:
            print("Ainda não há vendas.")


def main():
    ap = argparse.ArgumentParser(description="Bot de meme coins (simulação)")
    ap.add_argument("command", choices=["run", "report"])
    ap.add_argument("--once", action="store_true", help="faz só um ciclo")
    args = ap.parse_args()
    cfg = json.loads((HERE / "config.json").read_text(encoding="utf-8"))
    bot = Bot(cfg, Market(cfg["chain"]))
    if args.command == "report":
        return bot.report()
    print("SIMULAÇÃO: preços reais, dinheiro fictício. Ctrl+C para parar.")
    print(f"Painel: abre {bot.dashboard_file} no browser.")
    try:
        while True:
            bot.cycle()
            print(f"  valor ${bot.equity():.2f}, {len(bot.state['positions'])} posições abertas")
            if args.once:
                break
            time.sleep(cfg["poll_seconds"])
    except KeyboardInterrupt:
        print()
    bot.report()


if __name__ == "__main__":
    main()
