import io
import logging
from datetime import datetime, timezone, timedelta
import requests
from PIL import Image, ImageDraw, ImageFont
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

# ================= ပြင်ဆင်ရန် အချက်အလက်များ =================
BOT_TOKEN = "9029378042:AAHaUuGsbmQfSO0Upol7woI0i_IVuDlDsE8"
ADMIN_USER_ID = 123456789  # @userinfobot မှရသော သင်၏ ID ထည့်ပါ
FONT_PATH = "font.ttf"     # Pyidaungsu သို့မဟုတ် NotoSansMyanmar ဖောင့်ဖိုင်အမည်
LOGO_PATH = "logo.png"     # ညာဘက်အပေါ်ထောင့်တွင် ထည့်မည့် Logo ပုံ
# ============================================================

logging.basicConfig(level=logging.INFO)
MM_TZ = timezone(timedelta(hours=6, minutes=30))

# အရောင်သတ်မှတ်ချက်များ
BG_COLOR = (15, 17, 21)
CARD_BG = (24, 27, 33)
ROW_ALT = (30, 34, 42)
GOLD_ACCENT = (234, 179, 8)
TEXT_WHITE = (245, 245, 245)
TEXT_GRAY = (160, 165, 175)
GREEN_BUY = (34, 197, 94)    # Buy အတွက် အစိမ်းရောင်
RED_SELL = (239, 68, 68)     # Sell အတွက် အနီရောင်

def get_bybit_usdt_mmk():
    """Bybit P2P မှ USDT/MMK Buy နှင့် Sell ဈေးနှုန်းများ ရယူခြင်း"""
    url = "https://api2.bybit.com/fiat/otc/item/online"
    headers = {"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"}
    
    def fetch_side(side):
        # side "1" = Buy USDT (သင်ဝယ်မည့်ဈေး), "0" = Sell USDT (သင်ရောင်းမည့်ဈေး)
        payload = {
            "userId": "",
            "tokenId": "USDT",
            "currencyId": "MMK",
            "payment": [],
            "side": side,
            "size": "5",
            "page": "1",
            "amount": ""
        }
        res = requests.post(url, json=payload, headers=headers, timeout=10).json()
        items = res.get("result", {}).get("items", [])
        prices = [float(item["price"]) for item in items[:5]]
        return sum(prices) / len(prices) if prices else 0.0

    try:
        sell_rate = fetch_side("1") # Market တွင် ဝယ်ရမည့်ဈေး (Customer Sell / User Buy)
        buy_rate = fetch_side("0")  # Market တွင် ပြန်ရောင်းဈေး
        # Buy ဈေးက Sell ဈေးထက် အနည်းငယ်နိမ့်အောင် စီစဉ်ခြင်း
        if buy_rate > sell_rate:
            buy_rate, sell_rate = sell_rate, buy_rate
        return buy_rate, sell_rate
    except Exception as e:
        logging.error(f"Bybit API Error: {e}")
        return 5150.0, 5220.0

def get_forex_rates():
    """USD နှင့် အခြားငွေကြေးများ လဲလှယ်နှုန်း ရယူခြင်း"""
    try:
        res = requests.get("https://open.er-api.com/v6/latest/USD", timeout=10).json()
        return res.get("rates", {})
    except Exception as e:
        logging.error(f"Forex API Error: {e}")
        return {"THB": 34.0, "JPY": 155.0, "CNY": 7.25, "MYR": 4.45, "SGD": 1.34}

def get_world_gold_usd():
    """ကမ္ဘာ့ရွှေဈေး (1 Troy Ounce in USD) ရယူခြင်း"""
    try:
        res = requests.get("https://data-asg.goldprice.org/dbXRates/USD", headers={"User-Agent": "Mozilla/5.0"}, timeout=10).json()
        return float(res["items"][0]["xauPrice"])
    except Exception:
        return 2650.0

def generate_rates_image():
    usd_buy, usd_sell = get_bybit_usdt_mmk()
    fx = get_forex_rates()
    
    currencies = [
        ("USD (ဒေါ်လာ)", 1.0),
        ("THB (ထိုင်းဘတ်)", fx.get("THB", 34.0)),
        ("JPY (ဂျပန်ယန်း)", fx.get("JPY", 155.0)),
        ("CNY (တရုတ်ယွမ်)", fx.get("CNY", 7.25)),
        ("MYR (မလေးရှားရင်းဂစ်)", fx.get("MYR", 4.45)),
        ("SGD (စင်ကာပူဒေါ်လာ)", fx.get("SGD", 1.34)),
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

    # Header
    now_str = datetime.now(MM_TZ).strftime("%d %b %Y • %I:%M %p")
    draw.text((40, 30), "Exchange Rates", fill=GOLD_ACCENT, font=title_font)
    draw.text((40, 82), f"MMK • Updated • {now_str}", fill=TEXT_GRAY, font=sub_font)

    # Logo ထည့်ခြင်း
    try:
        logo = Image.open(LOGO_PATH).convert("RGBA").resize((90, 90))
        img.paste(logo, (W - 130, 25), logo)
    except Exception:
        pass

    # Top Highlight Box (1 USD)
    draw.rounded_rectangle([40, 125, W - 40, 225], radius=14, fill=CARD_BG, outline=GOLD_ACCENT, width=2)
    draw.text((60, 138), "Dollar to MMK (1 USD)", fill=GOLD_ACCENT, font=box_label_font)
    draw.text((60, 175), f"Buy: {usd_buy:,.2f} MMK", fill=GREEN_BUY, font=box_val_font)
    draw.text((460, 175), f"Sell: {usd_sell:,.2f} MMK", fill=RED_SELL, font=box_val_font)

    # Table Headers
    draw.text((50, 255), "Currency", fill=GOLD_ACCENT, font=header_font)
    draw.text((470, 255), "Buy", fill=GREEN_BUY, font=header_font)
    draw.text((680, 255), "Sell", fill=RED_SELL, font=header_font)
    draw.line([(40, 292), (W - 40, 292)], fill=(60, 65, 75), width=2)

    # Table Rows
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

    # Footer (Bybit စာသား မထည့်ဘဲ စိတ်ကြိုက်စာသားထည့်ထားသည်)
    draw.text((40, H - 45), "Market Reference Rates • Type /rates for latest update", fill=TEXT_GRAY, font=footer_font)

    bio = io.BytesIO()
    img.save(bio, format="PNG")
    bio.seek(0)
    return bio

def generate_gold_image():
    usd_buy, usd_sell = get_bybit_usdt_mmk()
    xau_usd = get_world_gold_usd()
    
    # ၁ ကျပ်သား = 0.525 Troy Ounce (16.3293 grams)
    TICAL_TO_OZ = 0.525
    
    # ၁၆ ပဲရည် (အခေါက်ရွှေ)
    k16_buy = xau_usd * TICAL_TO_OZ * usd_buy
    k16_sell = xau_usd * TICAL_TO_OZ * usd_sell
    
    # ၁၅ ပဲရည် (၁၆ ပဲရည်၏ 15/16)
    k15_buy = k16_buy * (15 / 16)
    k15_sell = k16_sell * (15 / 16)

    # ၁ ဂရမ် ဈေးနှုန်း (1 Troy Ounce = 31.1035g)
    gram_buy = (xau_usd / 31.1035) * usd_buy
    gram_sell = (xau_usd / 31.1035) * usd_sell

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

    # Top Box (World Gold Spot)
    draw.rounded_rectangle([40, 125, W - 40, 220], radius=14, fill=CARD_BG, outline=GOLD_ACCENT, width=2)
    draw.text((60, 138), f"World Gold Spot: ${xau_usd:,.2f} / oz", fill=GOLD_ACCENT, font=box_label_font)
    draw.text((60, 173), f"16K Buy: {k16_buy:,.0f} MMK", fill=GREEN_BUY, font=box_val_font)
    draw.text((460, 173), f"16K Sell: {k16_sell:,.0f} MMK", fill=RED_SELL, font=box_val_font)

    # Table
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
    return bio

async def notify_admin(update: Update, context: ContextTypes.DEFAULT_TYPE, command_name: str):
    """လာကြည့်သူ၏ အချက်အလက်ကို Admin ဆီ သီးသန့်ပို့ပေးခြင်း"""
    user = update.effective_user
    chat = update.effective_chat
    if not user or user.id == ADMIN_USER_ID:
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
        await context.bot.send_message(chat_id=ADMIN_USER_ID, text=log_msg, parse_mode="HTML")
    except Exception as e:
        logging.error(f"Admin notify error: {e}")

async def rates_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await notify_admin(update, context, "rates")
    img_bio = generate_rates_image()
    await update.message.reply_photo(photo=img_bio)

async def gold_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await notify_admin(update, context, "gold")
    img_bio = generate_gold_image()
    await update.message.reply_photo(photo=img_bio)

def main():
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("rates", rates_command))
    app.add_handler(CommandHandler("gold", gold_command))
    print("Bot is running...")
    app.run_polling()

if __name__ == "__main__":
    main()
