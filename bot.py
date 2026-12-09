import io
import os
import time
import asyncio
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

# Cache for resilience when external APIs slow down or temporarily block
CACHE = {
    "usd_mmk": None,      # (buy_val, sell_val, timestamp)
    "forex": None,        # (rates_dict, timestamp)
    "gold_spot": None,    # (xau_usd, timestamp)
}
GEN_LOCK = asyncio.Lock()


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
    port_raw = os.environ.get("PORT", "10000").strip()
    try:
        port = int(port_raw)
    except ValueError:
        port = 10000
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
            logging.warning(f"Bybit fetch failed (side={side_code}): {e}")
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

    if CACHE["usd_mmk"] is not None:
        cached_buy, cached_sell, ts = CACHE["usd_mmk"]
        age_sec = int(time.time() - ts)
        logging.warning(f"Using cached Bybit USD/MMK rate (age={age_sec}s)")
        return cached_buy, cached_sell

    raise RuntimeError("Bybit P2P မှ လက်ရှိဈေးနှုန်း ရယူ၍ မရပါ။")


def get_forex_rates():
    try:
        res = requests.get("https://open.er-api.com/v6/latest/USD", timeout=4)
        res.raise_for_status()
        rates = res.json().get("rates", {})
        if rates:
            CACHE["forex"] = (rates, time.time())
            return rates
    except Exception as e:
        logging.warning(f"Forex API failed: {e}")

    if CACHE["forex"] is not None:
        cached_rates, ts = CACHE["forex"]
        age_sec = int(time.time() - ts)
        logging.warning(f"Using cached Forex rates (age={age_sec}s)")
        return cached_rates

    raise RuntimeError("Forex rates ရယူ၍ မရပါ။")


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
            timeout=4,
        )
        res.raise_for_status()
        data = res.json()
        items = data.get("items", [])
        if items and "xauPrice" in items[0]:
            val = float(items[0]["xauPrice"])
            if val > 500:
                CACHE["gold_spot"] = (val, time.time())
                return val
    except Exception as e:
        logging.warning(f"goldprice.org failed: {e}")

    try:
        res = requests.get("https://freegoldapi.com/data/latest.json", timeout=4)
        res.raise_for_status()
        rows = res.json()
        if isinstance(rows, list) and rows:
            val = float(rows[-1].get("price", 0))
            if val > 500:
                CACHE["gold_spot"] = (val, time.time())
                return val
    except Exception as e:
        logging.warning(f"freegoldapi fallback failed: {e}")

    if CACHE["gold_spot"] is not None:
        cached_spot, ts = CACHE["gold_spot"]
        age_sec = int(time.time() - ts)
        logging.warning(f"Using cached Gold Spot (age={age_sec}s)")
        return cached_spot

    raise RuntimeError("ကမ္ဘာ့ရွှေဈေး ရယူ၍ မရပါ။")


def generate_rates_image():
    usd_buy, usd_sell = get_bybit_usdt_mmk()
    fx = get_forex_rates()

    currencies = [
        ("USD (ဒေါ်လာ)", 1.0),
        ("THB (ထိုင်းဘတ်)", fx.get("THB", 33.8)),
        ("JPY (ဂျပန်ယန်း)", fx.get("JPY", 150.0)),
        ("CNY (တရုတ်ယွမ်)", fx.get("CNY", 7.2)),
        ("MYR (မလေးရှားရင်းဂစ်)", fx.get("MYR", 4.2)),
        ("SGD (စင်ကာပူဒေါ်လာ)", fx.get("SGD", 1.33)),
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
    except Exception:
        pass

    draw.rounded_rectangle([40, 125, W - 40, 225], radius=14, fill=CARD_BG, outline=GOLD_ACCENT, width=2)
    draw.text((60, 138), "Dollar to MMK (1 USD)", fill=GOLD_ACCENT, font=box_label_font)
    draw.text((60, 175), f"Buy: {usd_buy:,.2f} MMK", fill=GREEN_BUY, font=box_val_font)
    draw.text((460, 175), f"Sell: {usd_sell:,.2f} MMK", fill=RED_SELL, font=box_val_font)

    draw.text((50, 255), "Currency", fill=GOLD_ACCENT, font=header_font)
    draw.text((470, 255), "Buy", fill=GREEN_BUY, font=header_font)
    draw.text((680, 255), "Sell", fill=RED_SELL, font=header_font)
    draw.line([(40, 292), (W - 40, 292)], fill=(60, 65, 75), width=2)

    y = 305
    for idx, (label, rate_to_usd) in enumerate(currencies):
        if idx % 2 == 1:
            draw.rectangle([40, y - 5, W - 40, y + 43], fill=ROW_ALT)

        b_val = usd_buy / rate_to_usd
        s_val = usd_sell / rate_to_usd

        draw.text((50, y), label, fill=TEXT_WHITE, font=row_font)
        draw.text((470, y), f"{b_val:,.2f}", fill=GREEN_BUY, font=row_font)
        draw.text((680, y), f"{s_val:,.2f}", fill=RED_SELL, font=row_font)
        y += 52

    draw.text((40, H - 45), "Market Reference Rates • Type /rates for latest update", fill=TEXT_GRAY, font=footer_font)

    bio = io.BytesIO()
    img.save(bio, format="PNG")
    bio.seek(0)
    bio.name = "rates.png"
    return bio


def generate_gold_image():
    usd_buy, usd_sell = get_bybit_usdt_mmk()
    xau_usd = get_world_gold_usd()

    gold_scale = safe_float("GOLD_SCALE", 0.73)

    TICAL_TO_OZ = 0.525
    TICAL_GRAMS = 16.329

    k16_buy = xau_usd * TICAL_TO_OZ * usd_buy * gold_scale
    k16_sell = xau_usd * TICAL_TO_OZ * usd_sell * gold_scale

    k15_buy = k16_buy * (15 / 16)
    k15_sell = k16_sell * (15 / 16)

    gram_buy = k16_buy / TICAL_GRAMS
    gram_sell = k16_sell / TICAL_GRAMS

    gold_rows = [
        ("၁၆ ပဲရည် (အခေါက်ရွှေ - ၁ ကျပ်သား)", k16_buy, k16_sell),
        ("၁၅ ပဲရည် (၁ ကျပ်သား)", k15_buy, k15_sell),
        ("အခေါက်ရွှေ (၁ ဂရမ်)", gram_buy, gram_sell),
    ]

    W, H = 900, 540
    img = Image.new("RGB", (W, H), BG_COLOR)
    draw = ImageDraw.Draw(img)

    title_font = ImageFont.truetype(FONT_PATH, 40)
    sub_font = ImageFont.truetype(FONT_PATH, 20)
    box_label_font = ImageFont.truetype(FONT_PATH, 22)
    box_val_font = ImageFont.truetype(FONT_PATH, 28)
    header_font = ImageFont.truetype(FONT_PATH, 24)
    row_font = ImageFont.truetype(FONT_PATH, 23)
    footer_font = ImageFont.truetype(FONT_PATH, 18)

    now_str = datetime.now(MM_TZ).strftime("%d %b %Y • %I:%M %p")
    draw.text((40, 30), "Myanmar Gold Prices", fill=GOLD_ACCENT, font=title_font)
    draw.text((40, 82), f"MMK • Updated • {now_str}", fill=TEXT_GRAY, font=sub_font)

    try:
        logo = Image.open(LOGO_PATH).convert("RGBA").resize((90, 90))
        img.paste(logo, (W - 130, 25), logo)
    except Exception:
        pass

    draw.rounded_rectangle([40, 125, W - 40, 220], radius=14, fill=CARD_BG, outline=GOLD_ACCENT, width=2)
    draw.text((60, 138), f"World Gold Spot: ${xau_usd:,.2f} / oz", fill=GOLD_ACCENT, font=box_label_font)
    draw.text((60, 173), f"16K Buy: {k16_buy:,.0f} MMK", fill=GREEN_BUY, font=box_val_font)
    draw.text((460, 173), f"16K Sell: {k16_sell:,.0f} MMK", fill=RED_SELL, font=box_val_font)

    draw.text((50, 250), "အမျိုးအစား (Weight/Purity)", fill=GOLD_ACCENT, font=header_font)
    draw.text((470, 250), "Buy (ဝယ်ဈေး)", fill=GREEN_BUY, font=header_font)
    draw.text((680, 250), "Sell (ရောင်းဈေး)", fill=RED_SELL, font=header_font)
    draw.line([(40, 287), (W - 40, 287)], fill=(60, 65, 75), width=2)

    y = 302
    for idx, (label, b_val, s_val) in enumerate(gold_rows):
        if idx % 2 == 1:
            draw.rectangle([40, y - 5, W - 40, y + 43], fill=ROW_ALT)
        draw.text((50, y), label, fill=TEXT_WHITE, font=row_font)
        draw.text((470, y), f"{b_val:,.0f}", fill=GREEN_BUY, font=row_font)
        draw.text((680, y), f"{s_val:,.0f}", fill=RED_SELL, font=row_font)
        y += 55

    draw.text((40, H - 45), "Estimated Market Gold Rates • Type /gold for latest update", fill=TEXT_GRAY, font=footer_font)

    bio = io.BytesIO()
    img.save(bio, format="PNG")
    bio.seek(0)
    bio.name = "gold.png"
    return bio


async def notify_admin(update: Update, context: ContextTypes.DEFAULT_TYPE, command_name: str):
    admin_id = get_admin_user_id()
    user = update.effective_user
    chat = update.effective_chat
    if not user or not admin_id or user.id == admin_id:
        return

    now_str = datetime.now(MM_TZ).strftime("%Y-%m-%d %I:%M:%S %p")
    username = f"@{user.username}" if user.username else "မရှိပါ"
    chat_title = chat.title if chat.title else "Private Chat"

    log_msg = (
        f"👀 <b>ဈေးနှုန်းလာရောက်စစ်ဆေးမှု</b>\n"
        f"• Command: <code>/{command_name}</code>\n"
        f"• အမည်: {user.full_name}\n"
        f"• Username: {username}\n"
        f"• User ID: <code>{user.id}</code>\n"
        f"• Group: {chat_title}\n"
        f"• အချိန်: {now_str}"
    )
    try:
        await context.bot.send_message(chat_id=admin_id, text=log_msg, parse_mode="HTML")
    except Exception as e:
        logging.error(f"Admin notify error: {e}")


async def rates_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    await notify_admin(update, context, "rates")
    async with GEN_LOCK:
        try:
            img_bio = await asyncio.to_thread(generate_rates_image)
            await update.message.reply_photo(photo=img_bio)
        except Exception as e:
            logging.error(f"/rates error: {e}", exc_info=True)
            await update.message.reply_text("လက်ရှိ ငွေလဲနှုန်း ရယူနေစဉ် ခေတ္တအဆင်မပြေဖြစ်နေပါသည်။ ခဏနေ ပြန်စမ်းကြည့်ပါ။")


async def gold_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    await notify_admin(update, context, "gold")
    async with GEN_LOCK:
        try:
            img_bio = await asyncio.to_thread(generate_gold_image)
            await update.message.reply_photo(photo=img_bio)
        except Exception as e:
            logging.error(f"/gold error: {e}", exc_info=True)
            await update.message.reply_text("လက်ရှိ ရွှေဈေးနှုန်း ရယူနေစဉ် ခေတ္တအဆင်မပြေဖြစ်နေပါသည်။ ခဏနေ ပြန်စမ်းကြည့်ပါ။")


def main():
    try:
        if not BOT_TOKEN:
            raise ValueError("BOT_TOKEN environment variable is missing!")
        start_health_server()
        app = Application.builder().token(BOT_TOKEN).build()
        app.add_handler(CommandHandler("rates", rates_command))
        app.add_handler(CommandHandler("gold", gold_command))
        print("Bot is running...", flush=True)
        app.run_polling(drop_pending_updates=False)
    except Exception:
        print("FATAL ERROR IN BOT:", flush=True)
        traceback.print_exc()
        raise


if __name__ == "__main__":
    main()
