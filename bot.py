import io
import os
import time
import logging
import threading
import traceback
from http.server import BaseHTTPRequestHandler, HTTPServer
from datetime import datetime, timezone, timedelta
import requests
from PIL import Image, ImageDraw, ImageFont
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

# ================= Environment Variables =================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
ADMIN_USER_ID_RAW = os.environ.get("ADMIN_USER_ID", "0").strip()
FONT_PATH = "font.ttf"
LOGO_PATH = "logo.png"
# =========================================================

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
MM_TZ = timezone(timedelta(hours=6, minutes=30))

BG_COLOR = (15, 17, 21)
CARD_BG = (24, 27, 33)
ROW_ALT = (30, 34, 42)
GOLD_ACCENT = (234, 179, 8)
TEXT_WHITE = (245, 245, 245)
TEXT_GRAY = (160, 165, 175)
GREEN_BUY = (34, 197, 94)
RED_SELL = (239, 68, 68)


def get_admin_user_id() -> int:
    try:
        return int(ADMIN_USER_ID_RAW)
    except ValueError:
        return 0


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain")
        self.end_headers()
        self.wfile.write(b"OK")

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, format, *args):
        return


def start_health_server():
    port = int(os.environ.get("PORT", "10000"))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()


def get_bybit_usdt_mmk():
    url = "https://api2.bybit.com/fiat/otc/item/online"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Origin": "https://www.bybit.com",
        "Referer": "https://www.bybit.com/fiat/trade/otc/",
    }

    def fetch_side(side_code):
        payload = {
            "userId": "",
            "tokenId": "USDT",
            "currencyId": "MMK",
            "payment": [],
            "side": side_code,
            "size": "10",
            "page": "1",
            "amount": "",
            "authMaker": False,
            "canTrade": False,
        }
        for attempt in range(2):
            try:
                res = requests.post(url, json=payload, headers=headers, timeout=8)
                res.raise_for_status()
                data = res.json()
                items = data.get("result", {}).get("items", [])
                prices = sorted(
                    [float(item["price"]) for item in items if float(item.get("price", 0)) > 1000]
                )
                if prices:
                    mid_prices = prices[1:-1] if len(prices) >= 4 else prices
                    return sum(mid_prices) / len(mid_prices)
            except Exception as e:
                logging.warning(f"Bybit fetch attempt {attempt + 1} failed (side={side_code}): {e}")
                time.sleep(0.5)
        return None

    sell_raw = fetch_side("1")
    buy_raw = fetch_side("0")

    if sell_raw and buy_raw:
        buy_val = min(buy_raw, sell_raw)
        sell_val = max(buy_raw, sell_raw)

        try:
            min_spread_pct = float(os.environ.get("SPREAD_PERCENT", "1.5"))
        except ValueError:
            min_spread_pct = 1.5

        current_spread = sell_val - buy_val
        desired_spread = ((buy_val + sell_val) / 2) * (min_spread_pct / 100.0)

        if current_spread < desired_spread:
            half_diff = (desired_spread - current_spread) / 2.0
            buy_val -= half_diff
            sell_val += half_diff

        try:
            fx_scale = float(os.environ.get("FX_SCALE", "0.99"))
        except ValueError:
            fx_scale = 0.99

        buy_val *= fx_scale
        sell_val *= fx_scale

        return round(buy_val, 2), round(sell_val, 2)

    raise RuntimeError("Bybit P2P မှ လက်ရှိဈေးနှုန်း ရယူ၍ မရပါ။")


def get_forex_rates():
    res = requests.get("https://open.er-api.com/v6/latest/USD", timeout=8)
    res.raise_for_status()
    return res.json().get("rates", {})


def get_world_gold_usd():
    override_raw = os.environ.get("GOLD_SPOT_OVERRIDE", "").strip()
    if override_raw:
        try:
            val = float(override_raw)
            if val > 500:
                return val
        except ValueError:
            pass

    try:
        res = requests.get(
            "https://data-asg.goldprice.org/dbXRates/USD",
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "Accept": "application/json, text/plain, */*",
                "Referer": "https://goldprice.org/",
            },
            timeout=8,
        )
        res.raise_for_status()
        data = res.json()
        items = data.get("items", [])
        if items and "xauPrice" in items[0]:
            val = float(items[0]["xauPrice"])
            if val > 500:
                return val
    except Exception as e:
        logging.warning(f"goldprice.org failed: {e}")

    try:
        res = requests.get("https://freegoldapi.com/data/latest.json", timeout=8)
        res.raise_for_status()
        rows = res.json()
        if isinstance(rows, list) and rows:
            val = float(rows[-1].get("price", 0))
            if val > 500:
                return val
    except Exception as e:
        logging.warning(f"freegoldapi fallback failed: {e}")

    raise RuntimeError("ကမ္ဘာ့ရွှေဈေး ရယူ၍ မရပါ။")


def generate_rates_image():
    usd_buy, usd_sell = get_bybit_usdt_mmk()
    fx = get_forex_rates()

    currencies = [
        ("USD (ဒေါ်လာ)", 1.0),
        ("THB (ထိုင်းဘတ်)", fx["THB"]),
        ("JPY (ဂျပန်ယန်း)", fx["JPY"]),
        ("CNY (တရုတ်ယွမ်)", fx["CNY"]),
        ("MYR (မလေးရှားရင်းဂစ်)", fx["MYR"]),
        ("SGD (စင်ကာပူဒေါ်လာ)", fx["SGD"]),
    ]

    W, H = 900, 680
    img = Image.new("RGB", (W, H), BG_COLOR)
    draw = ImageDraw.Draw(img)

    title_font = ImageFont.truetype(FONT_PATH, 42)
    sub_font = ImageFont.truetype(FONT_PATH, 20)
    box_label_font = ImageFont.truetype(FONT_PATH, 22)
    box_val_font = ImageFont.truetype(FONT_PATH, 30)
    header_font = ImageFont.truetype(FONT_PATH, 24)
    row_font = ImageFont.truetype(FONT_PATH, 25)
    footer_font = ImageFont.truetype(FONT_PATH, 18)

    now_str = datetime.now(MM_TZ).strftime("%d %b %Y • %I:%M %p")
    draw.text((40, 30), "Exchange Rates", fill=GOLD_ACCENT, font=title_font)
    draw.text((40, 82), f"MMK • Updated • {now_str}", fill=TEXT_GRAY, font=sub_font)

    try:
        logo = Image.open(LOGO_PATH).convert("RGBA").resize((90, 90))
        img.paste(logo, (W - 130, 25), logo)
