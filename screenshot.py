"""
Screenshots of the bot's trades, drawn on live_trading_session.html.

    python screenshot.py --test     sample picture from real prices (NO trade)

The chart page is given the bot's own Deriv candles, so prices match the trade.
"""
import base64
import json
import logging
import os
import sys
import time
from datetime import datetime, timezone

import settings

HERE = os.path.dirname(os.path.abspath(__file__))
CHART = os.path.join(HERE, "live_trading_session.html")
IMAGES = os.path.join(HERE, "trade_indicator_img")
# folder from config.ini; a relative or empty value is inside the bot folder
OUT = os.path.join(HERE, os.path.expanduser(settings.load()["folder"] or "trade_screenshots"))
TRADES_FILE = os.path.join(HERE, "open_trades.json")
MARKERS = {("buy", "open"): "buy.png", ("buy", "close"): "buy2.png",
           ("sell", "open"): "sell.png", ("sell", "close"): "sell2.png"}
# stops the page from downloading its own prices over ours
AUTO_LOAD = "fetchLiveData();\n  startAutoRefresh();"

log = logging.getLogger("bot")

DRAW_JS = """
async (d) => {
  // hide the buttons and menus: they do not apply to a saved picture
  document.querySelectorAll('header .controls, header select, .sub-toolbar')
    .forEach(el => el.style.display = 'none');
  resizeCanvas();
  state.pair = d.pair; state.tz = 'WAT'; state.hoverIndex = -1; state.mouseY = -1;
  state.drawings = []; state.showAsia = true; state.showLondon = false; state.showNY = false;
  state.candles = d.candles.map((c, i) => ({index: i, time: c.time * 1000,
    hourUTC: new Date(c.time * 1000).getUTCHours(), open: c.open, high: c.high,
    low: c.low, close: c.close, sess: {inAsia: c.asia, inLondon: false, inNY: false}}));
  statusEl.className = 'status-pill live';
  statusEl.textContent = d.title;
  draw();
  const m = getChartMetrics();
  // stretch the price scale so stop and target stay on screen
  const prices = d.lines.map(l => l.price).concat(d.markers.map(x => x.price));
  const saved = state.candles.slice();
  const first = saved[0];
  state.candles[0] = {...first, low: Math.min(first.low, ...saved.map(c => c.low), ...prices),
                      high: Math.max(first.high, ...saved.map(c => c.high), ...prices)};
  const scale = getChartMetrics();
  state.candles[0] = first;
  const original = getChartMetrics;
  getChartMetrics = () => scale;
  draw();
  getChartMetrics = original;

  ctx.font = 'bold 11px monospace'; ctx.textAlign = 'left';
  for (const l of d.lines) {
    const y = scale.priceToY(l.price);
    ctx.strokeStyle = l.color; ctx.fillStyle = l.color; ctx.lineWidth = 1;
    ctx.setLineDash([6, 4]); ctx.beginPath();
    ctx.moveTo(scale.padLeft, y); ctx.lineTo(scale.padLeft + scale.plotW, y);
    ctx.stroke(); ctx.setLineDash([]);
    // SL label sits under its line so it does not collide with the swing point
    ctx.fillText(l.label + ' ' + l.price.toFixed(d.decimals), scale.padLeft + 6,
                 l.label === 'SL' ? y + 13 : y - 4);
  }
  for (const mk of d.markers) {
    const img = new Image(); img.src = mk.image; await img.decode();
    let i = 0;
    state.candles.forEach((c, k) => { if (c.time <= mk.time * 1000) i = k; });
    const x = scale.indexToX(i), y = scale.priceToY(mk.price);
    const w = 36, h = w * img.height / img.width;
    // tag goes below the price when there is room, otherwise above
    const below = y + 24 + h < scale.padTop + scale.plotH;
    const top = below ? y + 24 : y - 24 - h;
    ctx.strokeStyle = '#ffffff'; ctx.lineWidth = 1.5; ctx.beginPath();
    ctx.moveTo(x, y); ctx.lineTo(x, below ? top : top + h); ctx.stroke();
    ctx.drawImage(img, x - w / 2, top, w, h);
    ctx.fillStyle = '#ffffff'; ctx.beginPath(); ctx.arc(x, y, 4, 0, Math.PI * 2); ctx.fill();
  }
}
"""


def render(candles, symbol, title, lines, markers, path, session_hours):
    """Draws the chart in a hidden browser and saves a PNG."""
    from playwright.sync_api import sync_playwright

    with open(CHART, encoding="utf-8") as f:
        html = f.read()
    if AUTO_LOAD not in html:
        raise RuntimeError("live_trading_session.html changed: start-up lines not found")
    html = html.replace(AUTO_LOAD, "")

    start, end = session_hours
    decimals = 2 if "XAU" in symbol else 3 if "JPY" in symbol else 5
    data = {
        "pair": f"TD:{symbol[3:6]}/{symbol[6:]}", "title": title, "decimals": decimals,
        "lines": lines,
        "candles": [{**c, "asia": start <= datetime.fromtimestamp(c["time"], timezone.utc).hour < end}
                    for c in candles],
        "markers": [],
    }
    for side, event, when, price in markers:
        with open(os.path.join(IMAGES, MARKERS[(side, event)]), "rb") as f:
            image = "data:image/png;base64," + base64.b64encode(f.read()).decode()
        data["markers"].append({"time": when, "price": price, "image": image})

    os.makedirs(os.path.dirname(path), exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(viewport={"width": 1400, "height": 800})
            # serve the page under a local name (it needs browser storage) and
            # block every other request
            page.route("**/*", lambda route: route.fulfill(body=html, content_type="text/html")
                       if route.request.url == "http://chart.local/" else route.abort())
            page.goto("http://chart.local/")
            page.evaluate(DRAW_JS, data)
            page.screenshot(path=path)
        finally:
            browser.close()


def pick_candles(api, symbol, base_seconds, first, last):
    """Candles around the trade; bigger candles if the trade lasted long."""
    for seconds in [base_seconds] + [g for g in (900, 3600, 14400) if g > base_seconds]:
        if (last - first) / seconds <= 120:
            break
    start = first - 120 * seconds
    return api.candles(symbol, start, min(last + 10 * seconds, int(time.time())), seconds)


# ---- remembering trades, so screenshots survive a restart ----
def load_trades():
    try:
        with open(TRADES_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def save_trades(trades):
    with open(TRADES_FILE, "w") as f:
        json.dump(trades, f, indent=1)


def remember(contract_id, signal, symbol, swing_point):
    save_trades(load_trades() + [{"contract_id": contract_id, "signal": signal.lower(),
                                  "symbol": symbol, "swing": swing_point,
                                  "open_shot": False, "failures": 0}])


def snapshot(api, trade, contract, event, base_seconds, session_hours):
    entry_time, entry = contract["entry_spot_time"], float(contract["entry_spot"])
    side = trade["signal"]
    markers = [(side, "open", entry_time, entry)]
    last = entry_time
    title = f"{trade['symbol']} • {side.upper()} OPEN"
    if event == "close":
        last = contract.get("exit_spot_time") or contract.get("sell_time")
        exit_price = float(contract.get("exit_spot") or contract.get("sell_price"))
        if contract.get("exit_spot") is None:
            raise RuntimeError("exit price not available yet")
        markers.append((side, "close", last, exit_price))
        title = f"{trade['symbol']} • {side.upper()} CLOSED • profit {contract.get('profit')}"

    lines = [{"label": "Swing point", "price": trade["swing"], "color": "#38bdf8"}]
    limits = contract.get("limit_order") or {}
    for key, label, color in (("stop_loss", "SL", "#f43f5e"), ("take_profit", "TP", "#10b981")):
        value = (limits.get(key) or {}).get("value")
        if value:
            lines.append({"label": label, "price": float(value), "color": color})

    stamp = datetime.fromtimestamp(entry_time, timezone.utc).strftime("%Y-%m-%d_%H-%M")
    path = os.path.join(OUT, f"{stamp}_{trade['symbol']}_{side}_{trade['contract_id']}_{event}.png")
    candles = pick_candles(api, trade["symbol"], base_seconds, entry_time, last)
    render(candles, trade["symbol"], title, lines, markers, path, session_hours)
    log.info("Screenshot saved: %s", path)


def update(api, base_seconds, session_hours):
    """Takes any screenshots that are due. Never raises: trading matters more."""
    trades = load_trades()
    if not trades:
        return
    keep = []
    for trade in trades:
        try:
            contract = api.open_contract(trade["contract_id"])
            if contract.get("entry_spot_time"):
                if not trade["open_shot"]:
                    snapshot(api, trade, contract, "open", base_seconds, session_hours)
                    trade["open_shot"] = True
                if contract.get("is_sold"):
                    snapshot(api, trade, contract, "close", base_seconds, session_hours)
                    continue                        # done, forget it
        except Exception as e:
            trade["failures"] += 1
            log.warning("Screenshot failed for %s (try %d): %s",
                        trade["contract_id"], trade["failures"], e)
            if trade["failures"] >= 200:
                log.warning("Giving up on screenshots for %s.", trade["contract_id"])
                continue
        keep.append(trade)
    save_trades(keep)


def test():
    """A made-up trade on real prices, to check the pictures work."""
    import bot
    from deriv import Deriv
    api = Deriv()
    api.connect()
    now = int(time.time())
    candles = api.candles(bot.SYMBOL, now - 4 * 86400, now, bot.CANDLE_SECONDS)[-150:]
    api.close()
    a, b = candles[-60], candles[-10]
    path = os.path.join(OUT, "SAMPLE.png")
    render(candles, bot.SYMBOL, f"{bot.SYMBOL} • SAMPLE, not a real trade", [],
           [("buy", "open", a["time"], a["close"]), ("buy", "close", b["time"], b["close"])],
           path, (bot.st.SESSION_START_HOUR, bot.st.SESSION_END_HOUR))
    print("Saved", path)


if __name__ == "__main__":
    if "--test" in sys.argv:
        test()
    else:
        print(__doc__)
