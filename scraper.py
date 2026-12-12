import os
import re
import time
import urllib.parse
import requests
from bs4 import BeautifulSoup

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK", "")
TARGET_URL = "https://www.trefac.jp/store/search/?sort=new"
MIN_PROFIT = 1500
SHIPPING = 750
MAX_ITEMS_PER_RUN = 25

HEADERS = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15"
}

def get_mercari_median_price(keyword):
    encoded = urllib.parse.quote(keyword)
    url = f"https://jp.mercari.com/search?keyword={encoded}&status=sold_out"
    try:
        res = requests.get(url, headers=HEADERS, timeout=12)
        prices = [int(p.replace(",", "")) for p in re.findall(r'"price":(\d+)', res.text)]
        prices = [p for p in prices if 500 <= p <= 300000]
        if not prices:
            return 0
        prices.sort()
        return prices[len(prices) // 2]
    except Exception:
        return 0

def extract_title(text, price_str):
    before_price = text.split(price_str)[0].strip()
    before_price = re.sub(r'^NEW\s*', '', before_price).strip()
    # 「サイズ：〇〇 ブランド名」のような形ならブランド以降を優先
    m = re.search(r'サイズ[:：]\s*\S+\s+(.+)$', before_price)
    if m and m.group(1).strip():
        return m.group(1).strip()[:40]
    return before_price[:40]

def main():
    res = requests.get(TARGET_URL, headers=HEADERS, timeout=15)
    soup = BeautifulSoup(res.text, "html.parser")
    items = soup.select("a[href*='/store/']")
    hits = []
    seen_urls = set()
    checked_count = 0

    print(f"取得リンク総数: {len(items)}件 / 最大調査数: {MAX_ITEMS_PER_RUN}件")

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
            print(f"[SKIP 価格なし] {full_url} | text={own_text[:40]}")
            continue

        buy_price = int(price_match.group(1).replace(",", ""))
        title = extract_title(combined_text, price_match.group(0))

        if not title or buy_price < 500:
            print(f"[SKIP 条件外] {full_url} | price={buy_price} | title={title}")
            continue

        seen_urls.add(full_url)
        checked_count += 1

        market_price = get_mercari_median_price(title)
        profit = int(market_price * 0.9 - buy_price - SHIPPING) if market_price > 0 else None

        print(f"[{checked_count}] {title} | 仕入:{buy_price}円 | 相場:{market_price}円 | 利益:{profit}円 | {full_url}")

        if profit is not None and profit >= MIN_PROFIT:
            hits.append(
                f"**{title}**\n仕入: {buy_price:,}円 / メルカリ相場目安: {market_price:,}円\n**見込み利益: +{profit:,}円**\n{full_url}"
            )
        time.sleep(1.2)

    if hits and WEBHOOK_URL.startswith("http"):
        message = "🚨 **【利益候補アラート】**\n\n" + "\n\n---\n\n".join(hits[:8])
        requests.post(WEBHOOK_URL, json={"content": message})

if __name__ == "__main__":
    main()
