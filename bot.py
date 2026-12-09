def get_bybit_usdt_mmk():
    """Bybit P2P မှ Buy နှင့် Sell နှစ်ခုလုံးကို Real-time ရယူပြီး ကွာဟချက်ကို ညှိပေးခြင်း"""
    url = "https://api2.bybit.com/fiat/otc/item/online"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Origin": "https://www.bybit.com",
        "Referer": "https://www.bybit.com/fiat/trade/otc/"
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
            "canTrade": False
        }
        for attempt in range(2):
            try:
                res = requests.post(url, json=payload, headers=headers, timeout=10)
                data = res.json()
                items = data.get("result", {}).get("items", [])
                prices = sorted([float(item["price"]) for item in items if float(item.get("price", 0)) > 1000])
                if prices:
                    # အစွန်းထွက်တန်ဖိုးများကို ဖယ်ပြီး အလယ်ပိုင်း offer များ၏ ပျမ်းမျှကို ယူခြင်း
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

        # ပုံအဟောင်းကဲ့သို့ Buy နှင့် Sell ကွာဟချက် (ဥပမာ 1.5% ခန့်) ရှိစေလိုပါက လိုအပ်သလို ချိန်ညှိနိုင်သည်
        min_spread_pct = float(os.environ.get("SPREAD_PERCENT", "1.5"))  # ဥပမာ 1.5%
        current_spread = sell_val - buy_val
        desired_spread = ((buy_val + sell_val) / 2) * (min_spread_pct / 100.0)

        if current_spread < desired_spread:
            half_diff = (desired_spread - current_spread) / 2.0
            buy_val -= half_diff
            sell_val += half_diff

        return round(buy_val, 2), round(sell_val, 2)

    raise RuntimeError("Bybit P2P မှ လက်ရှိဈေးနှုန်း ရယူ၍ မရပါ။")
