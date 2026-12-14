#!/usr/bin/env python3
"""
Alpaca BTC 5-minute UP/DOWN pair research simulator.

IMPORTANT:
- Reads live BTC/USD trades from Alpaca Market Data.
- UP/DOWN contracts and their quotes are SYNTHETIC model estimates, not real
  Polymarket/Kalshi prices or executable contracts.
- Does not submit orders and does not access a trading account.
- Use only for experimentation; synthetic P&L is not evidence of a real edge.

Install:
    py -m pip install requests

Set your Alpaca MARKET DATA credentials in this terminal:
    set APCA_API_KEY_ID=your_key
    set APCA_API_SECRET_KEY=your_secret

Run:
    py alpaca_btc_pair_simulator.py
"""

import os
import sys
import time
import math
import csv
import random
from datetime import datetime, timezone, timedelta
from pathlib import Path
from statistics import NormalDist

import requests

BASE_URL = "https://data.alpaca.markets"
SYMBOL = "BTC/USD"
WINDOW_SECONDS = 300
POLL_SECONDS = 5

# Model assumptions; tune these only for research.
FIVE_MIN_VOL = 0.0018       # assumed 5-minute BTC volatility (0.18%)
SYNTHETIC_NOISE = 0.012     # independent model noise per outcome (1.2 cents)
HALF_SPREAD = 0.005         # synthetic half-spread (0.5 cents)
PAIR_ENTRY_LIMIT = 1.015    # maximum combined ask to open a virtual pair
PAIR_EXIT_TARGET = 1.025    # minimum combined bid to close for gross profit
PAIR_SIZE = 100             # shares per side
STARTING_CASH = 5000.00
FEE_RATE = 0.0              # no Polymarket fees are charged by Alpaca; set a research fee assumption if desired
CSV_PATH = Path("alpaca_pair_sim_trades.csv")


def now_utc():
    return datetime.now(timezone.utc)


def get_latest_btc_trade(session):
    url = f"{BASE_URL}/v1beta3/crypto/us/latest/trades"
    response = session.get(url, params={"symbols": SYMBOL}, timeout=10)
    response.raise_for_status()
    payload = response.json()
    trades = payload.get("trades", {})
    trade = trades.get(SYMBOL) or trades.get("BTCUSD")
    if not trade or "p" not in trade:
        raise RuntimeError(f"Unexpected Alpaca response: {payload}")
    return float(trade["p"]), trade.get("t")


def clamp(value, low=0.01, high=0.99):
    return max(low, min(high, value))


def synthetic_contract_quotes(spot, window_open, seconds_left, rng):
    """Create illustrative binary-contract quotes from BTC spot movement.

    Independent noise intentionally represents hypothetical disagreement/
    temporary mispricing. Alpaca does not publish these binary contract books.
    """
    remaining_fraction = max(seconds_left / WINDOW_SECONDS, 1 / WINDOW_SECONDS)
    denom = FIVE_MIN_VOL * math.sqrt(remaining_fraction)
    z = math.log(spot / window_open) / max(denom, 1e-9)
    fair_up = NormalDist().cdf(z)

    up_mid = clamp(fair_up + rng.gauss(0, SYNTHETIC_NOISE))
    down_mid = clamp((1.0 - fair_up) + rng.gauss(0, SYNTHETIC_NOISE))

    up_bid = clamp(up_mid - HALF_SPREAD)
    up_ask = clamp(up_mid + HALF_SPREAD)
    down_bid = clamp(down_mid - HALF_SPREAD)
    down_ask = clamp(down_mid + HALF_SPREAD)

    return {
        "up_bid": up_bid, "up_ask": up_ask,
        "down_bid": down_bid, "down_ask": down_ask,
        "fair_up": fair_up, "fair_down": 1.0 - fair_up,
    }


def ensure_csv():
    if not CSV_PATH.exists():
        with CSV_PATH.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow([
                "timestamp_utc", "action", "btc_price", "window_open",
                "up_bid", "up_ask", "down_bid", "down_ask",
                "pair_cost_or_proceeds", "shares_each", "gross_pnl",
                "fees_assumed", "net_pnl", "cash_after", "note"
            ])


def log_trade(row):
    with CSV_PATH.open("a", newline="", encoding="utf-8") as f:
        csv.writer(f).writerow(row)


def main():
    key = os.getenv("APCA_API_KEY_ID")
    secret = os.getenv("APCA_API_SECRET_KEY")
    if not key or not secret:
        print("Missing Alpaca data credentials.")
        print("Set APCA_API_KEY_ID and APCA_API_SECRET_KEY in Command Prompt.")
        print("Use your Alpaca PAPER account's API keys; this script is read-only.")
        sys.exit(1)

    session = requests.Session()
    session.headers.update({
        "APCA-API-KEY-ID": key,
        "APCA-API-SECRET-KEY": secret,
        "accept": "application/json",
    })

    rng = random.Random()
    ensure_csv()

    print("\nALPACA BTC PAIR RESEARCH SIMULATOR")
    print("Live input: Alpaca BTC/USD latest trades")
    print("UP/DOWN prices: SYNTHETIC model quotes — not real event-contract prices")
    print("Execution: virtual only; no orders will be sent\n")
    print(f"Pair size: {PAIR_SIZE} shares per side | Cash: ${STARTING_CASH:,.2f}")
    print(f"Entry limit: ${PAIR_ENTRY_LIMIT:.3f} combined | Exit target: ${PAIR_EXIT_TARGET:.3f}")
    print("Press Ctrl+C to stop.\n")

    cash = STARTING_CASH
    open_pair = None
    window_start = None
    window_open = None
    last_window_id = None

    try:
        while True:
            spot, trade_time = get_latest_btc_trade(session)
            now = now_utc()
            epoch = int(now.timestamp())
            window_id = epoch // WINDOW_SECONDS
            window_start_epoch = window_id * WINDOW_SECONDS
            seconds_left = WINDOW_SECONDS - (epoch - window_start_epoch)

            if window_id != last_window_id:
                window_start = datetime.fromtimestamp(window_start_epoch, timezone.utc)
                window_open = spot
                last_window_id = window_id
                print(f"\n--- New 5-minute model window | open BTC ${window_open:,.2f} ---")

            q = synthetic_contract_quotes(spot, window_open, seconds_left, rng)
            pair_ask = q["up_ask"] + q["down_ask"]
            pair_bid = q["up_bid"] + q["down_bid"]

            if open_pair is None and pair_ask <= PAIR_ENTRY_LIMIT:
                cost = pair_ask * PAIR_SIZE
                if cash >= cost:
                    cash -= cost
                    open_pair = {
                        "cost": cost,
                        "entry_pair": pair_ask,
                        "opened_at": now.isoformat(),
                    }
                    log_trade([
                        now.isoformat(), "BUY_BOTH", spot, window_open,
                        q["up_bid"], q["up_ask"], q["down_bid"], q["down_ask"],
                        pair_ask, PAIR_SIZE, 0, 0, 0, cash,
                        "Synthetic quotes; virtual fill"
                    ])
                    print(f"\nVIRTUAL BUY BOTH: pair ask ${pair_ask:.3f}; "
                          f"cash ${cash:,.2f}")

            elif open_pair is not None:
                proceeds = pair_bid * PAIR_SIZE
                gross_pnl = proceeds - open_pair["cost"]
                fees = (open_pair["cost"] + proceeds) * FEE_RATE
                net_pnl = gross_pnl - fees

                if pair_bid >= PAIR_EXIT_TARGET or seconds_left <= 2:
                    cash += proceeds
                    cash -= fees
                    action = "SELL_BOTH" if seconds_left > 2 else "CLOSE_WINDOW"
                    log_trade([
                        now.isoformat(), action, spot, window_open,
                        q["up_bid"], q["up_ask"], q["down_bid"], q["down_ask"],
                        pair_bid, PAIR_SIZE, gross_pnl, fees, net_pnl, cash,
                        "Synthetic quotes; virtual fill"
                    ])
                    print(f"\n{action}: pair bid ${pair_bid:.3f} | "
                          f"gross ${gross_pnl:+.2f} | net ${net_pnl:+.2f} | "
                          f"cash ${cash:,.2f}")
                    open_pair = None

            position_text = "FLAT"
            if open_pair:
                mark = pair_bid * PAIR_SIZE
                unrealized = mark - open_pair["cost"]
                position_text = f"PAIR OPEN | unrealized ${unrealized:+.2f}"

            print(
                f"\r{now.strftime('%H:%M:%S')} UTC | BTC ${spot:,.2f} "
                f"| UP {q['up_bid']:.3f}/{q['up_ask']:.3f} "
                f"| DOWN {q['down_bid']:.3f}/{q['down_ask']:.3f} "
                f"| ask pair {pair_ask:.3f} bid pair {pair_bid:.3f} "
                f"| {seconds_left:3d}s left | {position_text}   ",
                end="", flush=True
            )
            time.sleep(POLL_SECONDS)

    except KeyboardInterrupt:
        print("\n\nStopped. No live orders were sent.")
        print(f"Virtual cash remaining: ${cash:,.2f}")
        print(f"Trade log: {CSV_PATH.resolve()}")
    except requests.HTTPError as exc:
        print(f"\nAlpaca HTTP error: {exc}")
        if exc.response is not None:
            print(exc.response.text[:1000])
    except Exception as exc:
        print(f"\nError: {exc}")


if __name__ == "__main__":
    main()
