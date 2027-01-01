"""Gera o painel visual (dashboard.html) a partir do estado do bot."""
import csv
from datetime import datetime, timezone
from html import escape

CSS = """
:root{color-scheme:light dark;--bg:#f5f5f2;--card:#fff;--ink:#1b1b19;--soft:#62625c;--line:#e2e1db;--up:#08703c;--down:#b3261e}
@media(prefers-color-scheme:dark){:root{--bg:#151514;--card:#20201e;--ink:#f3f2ec;--soft:#aaa9a1;--line:#373632;--up:#5ccb8d;--down:#ff8f86}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.45 system-ui,sans-serif}
main{max-width:760px;margin:auto;padding:20px 16px 48px}
header{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}
h1{font-size:20px;margin:0}h2{font-size:17px;margin:32px 0 8px}
.soft{color:var(--soft);font-size:14px}p{margin:4px 0}
.total{font-size:44px;font-weight:650;line-height:1.1;margin:20px 0 4px}
.up{color:var(--up)}.down{color:var(--down)}
dl{display:grid;grid-template-columns:repeat(3,1fr);margin:20px 0 0;background:var(--card);border:1px solid var(--line);border-radius:10px}
dl div{padding:12px 14px}dl div+div{border-left:1px solid var(--line)}
dt{color:var(--soft);font-size:13px}dd{margin:2px 0 0;font-size:20px;font-weight:600}
ul{list-style:none;margin:0;padding:0;background:var(--card);border:1px solid var(--line);border-radius:10px}
li{display:flex;justify-content:space-between;gap:16px;padding:10px 14px}
li+li{border-top:1px solid var(--line)}
li>span{min-width:0;overflow-wrap:anywhere}li>span:last-child{text-align:right;flex-shrink:0;max-width:60%}
li .soft{display:block}.empty{color:var(--soft)}
"""


def change(value, text):
    """Ganho ou perda: seta e sinal, para não depender só da cor."""
    if abs(value) < 0.005:
        return text
    return f'<span class="{"up" if value > 0 else "down"}">{"▲" if value > 0 else "▼"} {text}</span>'


def signed(usd):
    return f"{'-' if usd < 0 else '+'}${abs(usd):.2f}"


def row(title, sub, value, note=""):
    # Os nomes das moedas são escritos por desconhecidos: escapar sempre.
    return (f"<li><span>{escape(str(title))}<span class=soft>{escape(sub)}</span></span>"
            f"<span>{value}<span class=soft>{escape(note)}</span></span></li>")


def listing(rows, empty):
    return "<ul>" + ("".join(rows) or f"<li class=empty>{empty}</li>") + "</ul>"


def render(bot, refresh=True):
    st, now = bot.state, bot.clock()
    equity, start = bot.equity(), st["initial"]
    trades = []
    if bot.trades_file.exists():
        with bot.trades_file.open(newline="", encoding="utf-8") as f:
            trades = list(csv.DictReader(f))

    positions = []
    for p in st["positions"].values():
        pct = (p["last"] / p["entry"] - 1) * 100
        positions.append(row(p["symbol"], f"há {(now - p['opened']) / 60:.0f} min",
                             change(pct, f"{pct:+.1f}%"), f"custou ${p['cost']:.2f}"))
    history = []
    for t in reversed(trades[-20:]):
        value = f"${float(t['usd']):.2f}"
        if t["pnl"]:
            value = change(float(t["pnl"]), signed(float(t["pnl"])))
        history.append(row(f"{t['side'].capitalize()} {t['symbol']}",
                           f"{t['time'][11:16]} UTC", value, t["reason"]))
    scan = sorted(bot.scan, key=lambda s: -s["liq"])
    seen = [row(s["symbol"], f"liquidez ${s['liq']:,.0f}".replace(",", " "),
                escape(s["why"])) for s in scan[:15]]

    stamp = datetime.fromtimestamp(now, timezone.utc).strftime("%d/%m/%Y %H:%M:%S UTC")
    gain = equity - start
    reload_tag = f'<meta http-equiv="refresh" content="{bot.cfg["poll_seconds"]}">' if refresh else ""
    return f"""<!DOCTYPE html>
<html lang="pt"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">{reload_tag}
<title>Memebot</title><style>{CSS}</style></head><body><main>
<header><h1>Memebot</h1><span class=soft>Simulação, dinheiro fictício</span></header>
<p class=total>${equity:.2f}</p>
<p>{change(gain, f"{signed(gain)} ({gain / start * 100:+.2f}%)")} desde o início</p>
<p class=soft>Atualizado: {stamp}</p>
<dl><div><dt>Dinheiro livre</dt><dd>${st['cash']:.2f}</dd></div>
<div><dt>Moedas abertas</dt><dd>{len(positions)} de {bot.cfg['max_open_positions']}</dd></div>
<div><dt>Vendas feitas</dt><dd>{sum(1 for t in trades if t['pnl'])}</dd></div></dl>
<h2>Moedas que tenho</h2>{listing(positions, "Nenhuma, por agora.")}
<h2>Últimos negócios</h2>{listing(history, "Ainda não houve compras nem vendas.")}
<h2>Última procura</h2>
<p class=soft>{len(scan)} moedas analisadas. As de maior liquidez e o que o bot decidiu:</p>
{listing(seen, "Sem resultados nesta procura.")}
</main></body></html>"""
