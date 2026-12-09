import io
import os
import time
import asyncio
import logging
import traceback
from datetime import datetime, timezone, timedelta
import requests
from PIL import Image, ImageDraw, ImageFont
from telegram import Update
from telegram.error import TimedOut, NetworkError, Conflict
from telegram.ext import Application, CommandHandler, ContextTypes

# ================= Environment Variables & Token =================
DEFAULT_BOT_TOKEN = "9029378042:AAHaUuGsbmQfSO0Upol7woI0i_IVuDlDsE8"
BOT_TOKEN = (os.environ.get("BOT_TOKEN") or DEFAULT_BOT_TOKEN).strip()
ADMIN_USER_ID_RAW = os.environ.get("ADMIN_USER_ID", "0").strip()
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "").strip().rstrip("/")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "ngwemya_secret_token").strip()
PORT = int(os.environ.get("PORT", "10000").strip() or "10000")
FONT_PATH = "font.ttf"
LOGO_PATH = "logo.png"
# =================================================================

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
MM_TZ = timezone(timedelta(hours=6, minutes=30))

BG_COLOR = (15, 17, 21)
CARD_BG = (24, 27, 33)
ROW_ALT = (30, 34, 42)
GOLD_ACCENT = (234, 179, 8)
TEXT_WHITE = (245, 245, 245)
TEXT_GRAY = (160, 165, 175)
GREEN_BUY = (34, 197, 94)
RED_SELL = (239, 68, 68)

DEFAULT_FOREX = {
    "THB": 33.8,
    "JPY": 150.0,
    "CNY": 7.2,
    "MYR": 4.2,
    "SGD": 1.33,
}

CACHE = {
    "usd_mmk": None,
    "forex": None,
    "gold_spot": None,
}
IMG_LOCK = asyncio.Lock()
BG_TASK = None


def safe_float(env_name: str, default_val: float) -> float:
    raw = os.environ.get(env_name, "").strip()
    if not raw:
        return default_val
    try:
        return float(raw)
    except ValueError:
        return default_val


def get_admin_user_id() -> int:
    try:
        return int(ADMIN_USER_ID_RAW)
    except ValueError:
        return 0


def load_font(size: int):
    try:
        if os.path.exists(FONT_PATH):
            return ImageFont.truetype(FONT_PATH, size)
    except Exception as e:
        logging.warning(f"Font load fallback ({FONT_PATH}): {e}")
    return ImageFont.load_default()


def fetch_bybit_usdt_mmk_live():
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
        try:
            res = requests.post(url, json=payload, headers=headers, timeout=4)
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
            logging.warning(f"Bybit side={side_code} fetch error: {e}")
        return None

    sell_raw = fetch_side("1")
    buy_raw = fetch_side("0")

    if sell_raw and buy_raw:
        buy_val = min(buy_raw, sell_raw)
        sell_val = max(buy_raw, sell_raw)

        min_spread_pct = safe_float("SPREAD_PERCENT", 1.5)
        current_spread = sell_val - buy_val
        desired_spread = ((buy_val + sell_val) / 2) * (min_spread_pct / 100.0)

        if current_spread < desired_spread:
            half_diff = (desired_spread - current_spread) / 2.0
            buy_val -= half_diff
            sell_val += half_diff

        fx_scale = safe_float("FX_SCALE", 0.99)
        buy_val = round(buy_val * fx_scale, 2)
        sell_val = round(sell_val * fx_scale, 2)

        CACHE["usd_mmk"] = (buy_val, sell_val, time.time())
        return buy_val, sell_val

    return None


def get_bybit_usdt_mmk():
    live = fetch_bybit_usdt_mmk_live()
    if live:
        return live
    if CACHE["usd_mmk"] is not None:
        buy_val, sell_val, ts = CACHE["usd_mmk"]
        logging.warning(f"Using cached USD/MMK (age={int(time.time() - ts)}s)")
        return buy_val, sell_val
    fx_scale = safe_float("FX_SCALE", 0.99)
    return round(5227.0 * fx_scale, 2), round(5306.0 * fx_scale, 2)


def fetch_forex_rates_live():
    try:
        res = requests.get("https://open.er-api.com/v6/latest/USD", timeout=4)
        res.raise_for_status()
        rates = res.json().get("rates",
