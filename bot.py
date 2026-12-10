import io
import os
import time
import asyncio
import logging
import traceback
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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

# Reasonable sanity range for XAU/USD spot price per troy ounce
MIN_VALID_GOLD_SPOT = 1000.0
MAX_VALID_GOLD_SPOT = 15000.0

CACHE = {
    "usd_mmk": None,
    "forex": None,
    "gold_spot": None,
}
IMG_LOCK = asyncio.Lock()
BG_TASK = None
HEALTH_STARTED = False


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


def is_valid_gold_spot(val: float) -> bool:
    return MIN_VALID_GOLD_SPOT <= val <= MAX_VALID_GOLD_SPOT


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK")

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-type", "text/plain; charset=utf-8")
        self.end_headers()

    def log_message(self, format, *args):
        return


def start_health_server():
    global HEALTH_STARTED
    if HEALTH_STARTED:
        return
    try:
        server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        HEALTH_STARTED = True
    except OSError as e:
        logging.warning(f"Health server bind notice: {e}")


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


def get_usd_mmk_fast():
    if CACHE["usd_mmk"] is not None:
        buy_val, sell_val, ts = CACHE["usd_mmk"]
        if (time.time() - ts) < 120:
            return buy_val, sell_val

    live = fetch_bybit_usdt_mmk_live()
    if live:
        return live

    if CACHE["usd_mmk"] is not None:
        buy_val, sell_val, _ = CACHE["usd_mmk"]
        return buy_val, sell_val

    fx_scale = safe_float("FX_SCALE", 0.99)
    return round(5227.0 * fx_scale, 2), round(5306.0 * fx_scale, 2)


def fetch_forex_rates_live():
    try:
        res = requests.get("https://open.er-api.com/v6/latest/USD", timeout=4)
        res.raise_for_status()
        rates = res.json().get("rates", {})
        if rates:
            CACHE["forex"] = (rates, time.time())
            return rates
    except Exception as e:
        logging.warning(f"Forex live fetch error: {e}")
    return None


def get_forex_fast():
    if CACHE["forex"] is not None:
        rates, ts = CACHE["forex"]
        if (time.time() - ts) < 300:
            return rates

    live = fetch_forex_rates_live()
    if live:
        return live

    if CACHE["forex"] is not None:
        rates, _ = CACHE["forex"]
        return rates

    return DEFAULT_FOREX.copy()


def _fetch_gold_freegoldapi():
    res = requests.get("https://freegoldapi.com/data/latest.json", timeout=4)
    res.raise_for_status()
    rows = res.json()
    if isinstance(rows, list) and rows:
        val = float(rows[-1].get("price", 0))
        if is_valid_gold_spot(val):
            return val
    return None


def _fetch_gold_swissquote():
    url = "https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/XAU/USD"
    res = requests.get(url, timeout=4)
    res.raise_for_status()
    data = res.json()
    prices = []
    if isinstance(data, list):
        for entry in data:
            for item in entry.get("spreadProfilePrices", []):
                bid = float(item.get("bid", 0) or 0)
                ask = float(item.get("ask", 0) or 0)
                if is_valid_gold_spot(bid) and is_valid_gold_spot(ask):
                    prices.append((bid + ask) / 2.0)
                elif is_valid_gold_spot(bid):
                    prices.append(bid)
                elif is_valid_gold_spot(ask):
                    prices.append(ask)
    if prices:
        return sum(prices) / len(prices)
    return None


def _fetch_gold_paxg_coingecko():
    url = "https://api.coingecko.com/api/v3/simple/price"
    res = requests.get(url, params={"ids": "pax-gold", "vs_currencies": "usd"}, timeout=4)
    res.raise_for_status()
    val = float(res.json().get("pax-gold", {}).get("usd", 0) or 0)
    if is_valid_gold_spot(val):
        return val
    return None


def fetch_world_gold_usd_live():
    override_raw = os.environ.get("GOLD_SPOT_OVERRIDE", "").strip()
    if override_raw:
        try:
            val = float(override_raw)
            if is_valid_gold_spot(val):
                CACHE["gold_spot"] = (val, time.time())
                return val
        except ValueError:
            pass

    fetchers = (
        ("swissquote", _fetch_gold_swissquote),
        ("coingecko_paxg", _fetch_gold_paxg_coingecko),
        ("freegoldapi", _fetch_gold_freegoldapi),
    )

    for name, fn in fetchers:
        try:
            val = fn()
            if val is not None and is_valid_gold_spot(val):
                CACHE["gold_spot"] = (val, time.time())
                return val
        except Exception as e:
            logging.warning(f"Gold source ({name}) error: {e}")

    return None


def get_gold_spot_fast():
    if CACHE["gold_spot"] is not None:
        spot, ts = CACHE["gold_spot"]
        if is_valid_gold_spot(spot) and (time.time() - ts) < 180:
            return spot

    live = fetch_world_gold_usd_live()
    if live is not None:
        return live

    if CACHE["gold_spot"] is not None:
        spot, _ = CACHE["gold_spot"]
        if is_valid_gold_spot(spot):
            return spot

    return 3774.13


def generate_rates_image():
    usd_buy, usd_sell = get_usd_mmk_fast()
    fx = get_forex_fast()

    currencies = [
        ("USD (ဒေါ်လာ)", 1.0),
        ("THB (ထိုင်းဘတ်)", fx.get("THB", DEFAULT_FOREX["THB"])),
        ("JPY (ဂျပန်ယန်း)", fx.get("JPY", DEFAULT_FOREX["JPY"])),
        ("CNY (တရုတ်ယွမ်)", fx.get("CNY", DEFAULT_FOREX["CNY"])),
        ("MYR (မလေးရှားရင်းဂစ်)", fx.get("MYR", DEFAULT_FOREX["MYR"])),
        ("SGD (စင်ကာပူဒေါ်လာ)", fx.get("SGD", DEFAULT_FOREX["SGD"])),
    ]

    W, H = 900, 680
    img = Image.new("RGB", (W, H), BG_COLOR)
    draw = ImageDraw.Draw(img)

    title_font = load_font(42)
    sub_font = load_font(20)
    box_label_font = load_font(22)
    box_val_font = load_font(30)
    header_font = load_font(24)
    row_font = load_font(25)
    footer_font = load_font(18)

    now_str = datetime.now(MM_TZ).strftime("%d %b %Y • %I:%M %p")
    draw.text((40, 30), "Exchange Rates", fill=GOLD_ACCENT, font=title_font)
    draw.text((40, 82), f"MMK • Updated • {now_str}", fill=TEXT_GRAY, font=sub_font)

    try:
        if os.path.exists(LOGO_PATH):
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
    usd_buy, usd_sell = get_usd_mmk_fast()
    xau_usd = get_gold_spot_fast()
    gold_scale = safe_float("GOLD_SCALE", 1.0)

    TICAL_TO_OZ = 0.525
    TICAL_GRAMS = 16.329

    k24_buy = xau_usd * TICAL_TO_OZ * usd_buy * gold_scale
    k24_sell = xau_usd * TICAL_TO_OZ * usd_sell * gold_scale

    k22_5_buy = k24_buy * (22.5 / 24.0)
    k22_5_sell = k24_sell * (22.5 / 24.0)

    gram_buy = k24_buy / TICAL_GRAMS
    gram_sell = k24_sell / TICAL_GRAMS

    gold_rows = [
        ("24K (အခေါက်ရွှေ - ၁ ကျပ်သား)", k24_buy, k24_sell),
        ("22.5K (၁ ကျပ်သား)", k22_5_buy, k22_5_sell),
        ("အခေါက်ရွှေ (၁ ဂရမ်)", gram_buy, gram_sell),
    ]

    W, H = 900, 540
    img = Image.new("RGB", (W, H), BG_COLOR)
    draw = ImageDraw.Draw(img)

    title_font = load_font(40)
    sub_font = load_font(20)
    box_label_font = load_font(22)
    box_val_font = load_font(28)
    header_font = load_font(24)
    row_font = load_font(23)
    footer_font = load_font(18)

    now_str = datetime.now(MM_TZ).strftime("%d %b %Y • %I:%M %p")
    draw.text((40, 30), "Myanmar Gold Prices", fill=GOLD_ACCENT, font=title_font)
    draw.text((40, 82), f"MMK • Updated • {now_str}", fill=TEXT_GRAY, font=sub_font)

    try:
        if os.path.exists(LOGO_PATH):
            logo = Image.open(LOGO_PATH).convert("RGBA").resize((90, 90))
            img.paste(logo, (W - 130, 25), logo)
    except Exception:
        pass

    draw.rounded_rectangle([40, 125, W - 40, 220], radius=14, fill=CARD_BG, outline=GOLD_ACCENT, width=2)
    draw.text((60, 138), f"World Gold Spot: ${xau_usd:,.2f} / oz", fill=GOLD_ACCENT, font=box_label_font)
    draw.text((60, 173), f"24K Buy: {k24_buy:,.0f} MMK", fill=GREEN_BUY, font=box_val_font)
    draw.text((460, 173), f"24K Sell: {k24_sell:,.0f} MMK", fill=RED_SELL, font=box_val_font)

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


async def send_photo_with_retry(update: Update, img_bio: io.BytesIO, max_retries: int = 3):
    for attempt in range(max_retries + 1):
        try:
            img_bio.seek(0)
            await update.message.reply_photo(photo=img_bio, read_timeout=25, write_timeout=25)
            return
        except (TimedOut, NetworkError) as e:
            logging.warning(f"reply_photo timeout/network (attempt {attempt + 1}): {e}")
            if attempt < max_retries:
                await asyncio.sleep(1.5)
            else:
                raise


async def send_admin_log(context: ContextTypes.DEFAULT_TYPE, log_msg: str):
    admin_id = get_admin_user_id()
    if not admin_id:
        return
    try:
        await context.bot.send_message(chat_id=admin_id, text=log_msg, parse_mode="HTML")
    except Exception as e:
        logging.error(f"Admin notify error: {e}")


def schedule_admin_notify(update: Update, context: ContextTypes.DEFAULT_TYPE, command_name: str):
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
    asyncio.create_task(send_admin_log(context, log_msg))


async def rates_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    schedule_admin_notify(update, context, "rates")
    async with IMG_LOCK:
        try:
            img_bio = await asyncio.to_thread(generate_rates_image)
            await send_photo_with_retry(update, img_bio)
        except Exception as e:
            logging.error(f"/rates error: {e}", exc_info=True)
            try:
                await update.message.reply_text("ငွေလဲနှုန်းပုံ ထုတ်နေစဉ် ခဏကြာသွားပါသည်။ တစ်ချက်ပြန်နှိပ်ကြည့်ပါ။")
            except Exception:
                pass


async def gold_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    schedule_admin_notify(update, context, "gold")
    async with IMG_LOCK:
        try:
            img_bio = await asyncio.to_thread(generate_gold_image)
            await send_photo_with_retry(update, img_bio)
        except Exception as e:
            logging.error(f"/gold error: {e}", exc_info=True)
            try:
                await update.message.reply_text("ရွှေဈေးနှုန်းပုံ ထုတ်နေစဉ် ခဏကြာသွားပါသည်။ တစ်ချက်ပြန်နှိပ်ကြည့်ပါ။")
            except Exception:
                pass


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    if isinstance(context.error, Conflict):
        logging.warning("Telegram Conflict ignored safely.")
        return
    logging.error(f"Telegram error: {context.error}")


async def background_refresher():
    for fn in (fetch_bybit_usdt_mmk_live, fetch_forex_rates_live, fetch_world_gold_usd_live):
        try:
            await asyncio.to_thread(fn)
        except asyncio.CancelledError:
            return
        except Exception:
            pass

    try:
        while True:
            await asyncio.sleep(60)
            for fn in (fetch_bybit_usdt_mmk_live, fetch_forex_rates_live, fetch_world_gold_usd_live):
                try:
                    await asyncio.to_thread(fn)
                except asyncio.CancelledError:
                    return
                except Exception:
                    pass
    except asyncio.CancelledError:
        return


async def post_init(app: Application):
    global BG_TASK
    await app.bot.delete_webhook(drop_pending_updates=True)
    BG_TASK = asyncio.create_task(background_refresher())


async def post_shutdown(app: Application):
    global BG_TASK
    if BG_TASK and not BG_TASK.done():
        BG_TASK.cancel()
        try:
            await BG_TASK
        except asyncio.CancelledError:
            pass


def run_bot_once():
    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    app.add_handler(CommandHandler("rates", rates_command))
    app.add_handler(CommandHandler("gold", gold_command))
    app.add_error_handler(error_handler)
    print("Bot is running...", flush=True)
    app.run_polling(
        timeout=30,
        poll_interval=1.0,
        bootstrap_retries=-1,
        drop_pending_updates=True,
        allowed_updates=Update.ALL_TYPES,
    )


def main():
    start_health_server()
    while True:
        try:
            run_bot_once()
        except Exception:
            print("BOT LOOP RESTARTING AFTER ERROR:", flush=True)
            traceback.print_exc()
            time.sleep(3)


if __name__ == "__main__":
    main()
