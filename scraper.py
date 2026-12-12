import os
import re
import time
import urllib.parse
import requests
from bs4 import BeautifulSoup

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK", "")
TARGET_URL = "https://www.trefac.jp/store/search/?sort=new"
MAX_BUY_PRICE = 10000       # トレファク仕入値 10,000円以下のみ調査
MIN_PRICE_DIFF = 2000       # フリマ売切相場がトレファクより2,000円以上高い場合に通知
MAX_ITEMS_PER_RUN = 25

HEADERS = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15"
}

def extract_prices_from_html(html_text):
    soup = BeautifulSoup(html_text, "html.parser")
    prices = []

    for el in soup.select(".Price__value"):
        m = re.search(r'([\d,]+)\s*円', el.get_text())
        if m:
            val = int(m.group(1).replace(",", ""))
            if 500 <= val <= 300000:
                prices.append(val)

    if not prices:
        for val_str in re.findall(r'"price":(\d+)', html_text):
            val = int(val_str)
            if 500 <= val <= 300000:
                prices.append(val)

    return prices

def get_sold_median_price(site_name, url):
    try:
        res = requests.get(url, headers=HEADERS, timeout=12)
        prices = extract_prices_from_html(res.text)
        print(f"   -> {site_name}(sold) status={res.status_code}, hits={len(prices)}")
        if not prices:
            return 0
        prices.sort()
        return prices[len(prices) // 2]
    except Exception as e:
        print(f"   -> {site_name}(sold) error: {e}")
        return 0

def get_mercari_sold_price(keyword):
    encoded = urllib.parse.quote(keyword)
    url = f"https://jp.mercari.com/search?keyword={encoded}&status=sold_out"
    return get_sold_median_price("mercari", url)

def get_yahoo_fleamarket_sold_price(keyword):
    encoded = urllib.parse.quote(keyword)
    url = f"https://paypayfleamarket.yahoo.co.jp/search/{encoded}?status=sold_out"
    return get_sold_median_price("yahoo_fleamarket", url)

def extract_title(text, price_str):
    before_price = text.split(price_str)[0].strip()
    before_price = re.sub(r'^NEW\s*', '', before_price).strip()
    before_price = re.sub(r'^サイズ[:：]\s*\S+\s*', '', before_price).strip()
    before_price = re.sub(r'^(?:XXS|XS|S|M|L|XL|XXL|\d{1,2})\s+', '', before_price).strip()
    return before_price[:40]

def main():
    res = requests.get(TARGET_URL, headers=HEADERS, timeout=15)
    soup = BeautifulSoup(res.text, "html.parser")
    items = soup.select("a[href*='/store/']")
    hits = []
    seen_urls = set()
    checked_count = 0

    print(
        f"取得リンク総数: {len(items)}件 / 最大調査数: {MAX_ITEMS_PER_RUN}件 / "
        f"上限仕入: {MAX_BUY_PRICE:,}円 / 相場がトレファクより高い差額条件: {MIN_PRICE_DIFF:,}円以上"
    )

    for item in items:
        if checked_count >= MAX_ITEMS_PER_RUN:
            break

        href = item.get("href", "")
        full_url = href if href.startswith("http") else f"https://www.trefac.jp{href}"
        if not href or full_url in seen_urls:
            continue

        own_text = " ".join(item.get_text().split())
        parent_text = " ".join(item.parent.get_text().split()) if item.parent else ""
        combined_text = parent_text if re.search(r'[\d,]+\s*(?:円|税込)', parent_text) else own_text

        price_match = re.search(r'([\d,]+)\s*(?:円|税込)', combined_text)
        if not price_match:
            continue

        buy_price = int(price_match.group(1).replace(",", ""))
        title = extract_title(combined_text, price_match.group(0))

        if not title or buy_price < 500 or buy_price > MAX_BUY_PRICE:
            continue

        seen_urls.add(full_url)
        checked_count += 1

        mercari_sold = get_mercari_sold_price(title)
        time.sleep(1.0)
        yahoo_sold = get_yahoo_fleamarket_sold_price(title)
        time.sleep(1.0)

        # メルカリ・Yahoo!フリマの売れた履歴のうち取れた方を基準にする
        valid_prices = []
        if mercari_sold > 0:
            valid_prices.append(("メルカリ(売切)", mercari_sold))
        if yahoo_sold > 0:
            valid_prices.append(("Yahoo!フリマ(売切)", yahoo_sold))

        if valid_prices:
            ref_source, ref_price = max(valid_prices, key=lambda x: x[1])
            # フリマ相場 - トレファク仕入値（プラスが大きいほどトレファクが安い）
            trefac_cheaper_by = ref_price - buy_price
        else:
            ref_source, ref_price, trefac_cheaper_by = ("なし", 0, None)

        print(
            f"[{checked_count}] {title} | トレファク:{buy_price}円 | "
            f"メルカリ売切:{mercari_sold}円 | Yahoo売切:{yahoo_sold}円 | "
            f"基準:{ref_source}({ref_price}円) | トレファク安さ:{trefac_cheaper_by}円 | {full_url}"
        )

        if trefac_cheaper_by is not None and trefac_cheaper_by >= MIN_PRICE_DIFF:
            hits.append(
                f"**{title}**\n"
                f"トレファク: {buy_price:,}円（{ref_source}より **{trefac_cheaper_by:,}円安い**）\n"
                f"{ref_source}売切相場: {ref_price:,}円\n"
                f"{full_url}"
            )

    if hits and WEBHOOK_URL.startswith("http"):
        message = "🚨 **【トレファクが2,000円以上安い候補】**\n\n" + "\n\n---\n\n".join(hits[:8])
        requests.post(WEBHOOK_URL, json={"content": message})

if __name__ == "__main__":
    main()
