import os
import re
import time
import urllib.parse
import requests
from bs4 import BeautifulSoup

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK", "")
BASE_TARGET_URL = "https://www.trefac.jp/store/search_result.html?srchword="

MAX_BUY_PRICE = 10000       # トレファク仕入値 10,000円以下のみ調査
MIN_PRICE_DIFF = 2000       # フリマ相場がトレファクより2,000円以上高い場合に通知
MAX_ITEMS_PER_RUN = 50      # 1回の実行で相場調査する最大件数
MAX_PAGES = 15              # 最大何ページ目まで巡回するか
SLEEP_SEC = 0.6             # リクエスト間の待機秒数

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1"
    ),
    "Accept-Language": "ja-JP,ja;q=0.9,en;q=0.8",
}

def build_page_url(base_url, page_num):
    if page_num <= 1:
        return base_url
    parsed = urllib.parse.urlparse(base_url)
    query = urllib.parse.parse_qs(parsed.query)
    query["page"] = [str(page_num)]
    new_query = urllib.parse.urlencode(query, doseq=True)
    return urllib.parse.unquote(urllib.parse.urlunparse(parsed._replace(query=new_query)))

def extract_prices_from_html(html_text, site_name=""):
    soup = BeautifulSoup(html_text, "html.parser")
    prices = []

    for el in soup.select(".Price__value"):
        m = re.search(r'([\d,]+)\s*円', el.get_text())
        if m:
            val = int(m.group(1).replace(",", ""))
            if 500 <= val <= 300000:
                prices.append(val)

    if not prices:
        for val_str in re.findall(r'"price"\s*:\s*(\d+)', html_text):
            val = int(val_str)
            if 500 <= val <= 300000:
                prices.append(val)

    if not prices and site_name == "mercari":
        # メルカリのHTML/JSON内に埋め込まれやすい価格パターンも念のため確認
        for m in re.findall(r'(?:¥|￥)\s*([\d,]{3,7})', html_text):
            val = int(m.replace(",", ""))
            if 500 <= val <= 300000:
                prices.append(val)

    return prices

def calc_trimmed_median(prices):
    if not prices:
        return 0
    prices = sorted(prices)
    n = len(prices)
    if n >= 10:
        cut = max(1, int(n * 0.2))
        trimmed = prices[cut:n - cut]
        if trimmed:
            prices = trimmed
    return prices[len(prices) // 2]

def get_sold_median_price(site_name, url):
    try:
        res = requests.get(url, headers=HEADERS, timeout=12)
        if res.status_code != 200:
            print(f"   -> {site_name}(sold) status={res.status_code}, hits=0, trimmed_med=0")
            return 0
        prices = extract_prices_from_html(res.text, site_name=site_name)
        med = calc_trimmed_median(prices)
        print(f"   -> {site_name}(sold) status={res.status_code}, hits={len(prices)}, trimmed_med={med}")
        return med
    except Exception as e:
        print(f"   -> {site_name}(sold) error: {e}")
        return 0

def clean_search_keyword(title):
    kw = title
    kw = re.sub(r'\b(?:SALE|NEW)\b', ' ', kw, flags=re.IGNORECASE)
    kw = re.sub(r'(?:レディース|メンズ|キッズ|ユニセックス)', ' ', kw)
    kw = re.sub(r'サイズ\s*[:：]\s*(?:SIZE\s*)?[A-Za-z0-9\-/]+', ' ', kw, flags=re.IGNORECASE)
    kw = re.sub(r'\b(?:XXS|XS|S|M|L|XL|XXL|SM|ML|FREE|F)\b', ' ', kw)
    kw = re.sub(r'[¥￥]', ' ', kw)
    kw = re.sub(r'\s+', ' ', kw).strip()
    return kw[:35]

def shorten_keyword(kw):
    # 長いタイトルでヒットしないとき用に先頭2〜3語に絞る
    parts = kw.split()
    if len(parts) >= 2:
        return " ".join(parts[:2])
    return kw

def get_mercari_sold_price(keyword):
    q = clean_search_keyword(keyword)
    if not q:
        return 0
    encoded = urllib.parse.quote(q)
    url = f"https://jp.mercari.com/search?keyword={encoded}&status=sold_out"
    med = get_sold_median_price("mercari", url)
    if med == 0:
        short_q = shorten_keyword(q)
        if short_q and short_q != q:
            time.sleep(SLEEP_SEC)
            short_encoded = urllib.parse.quote(short_q)
            short_url = f"https://jp.mercari.com/search?keyword={short_encoded}&status=sold_out"
            med = get_sold_median_price("mercari(short)", short_url)
    return med

def get_yahoo_fleamarket_sold_price(keyword):
    q = clean_search_keyword(keyword)
    if not q:
        return 0
    encoded = urllib.parse.quote(q)
    url = f"https://paypayfleamarket.yahoo.co.jp/search/{encoded}"
    return get_sold_median_price("yahoo_fleamarket", url)

def extract_title(text, price_str):
    before_price = text.split(price_str)[0].strip()
    before_price = re.sub(r'^NEW\s*', '', before_price).strip()
    before_price = re.sub(r'^サイズ[:：]\s*\S+\s*', '', before_price).strip()
    before_price = re.sub(r'^(?:XXS|XS|S|M|L|XL|XXL|\d{1,2})\s+', '', before_price).strip()
    return before_price[:40]

def main():
    hits = []
    seen_urls = set()
    checked_count = 0
    over_budget_count = 0
    skipped_parse_count = 0

    print(f"対象URL: {BASE_TARGET_URL}")
    print(
        f"最大調査数: {MAX_ITEMS_PER_RUN}件 / 最大巡回ページ: {MAX_PAGES}ページ / "
        f"上限仕入: {MAX_BUY_PRICE:,}円 / 差額条件: {MIN_PRICE_DIFF:,}円以上"
    )

    for page in range(1, MAX_PAGES + 1):
        if checked_count >= MAX_ITEMS_PER_RUN:
            break

        page_url = build_page_url(BASE_TARGET_URL, page)
        try:
            res = requests.get(page_url, headers=HEADERS, timeout=15)
        except Exception as e:
            print(f"[page {page}] 取得エラー: {e}")
            break

        if res.status_code != 200:
            print(f"[page {page}] status={res.status_code}（正常取得できず終了）")
            break

        soup = BeautifulSoup(res.text, "html.parser")
        items = soup.select("a[href*='/store/']")
        print(f"[page {page}] status={res.status_code}, リンク数={len(items)}件")

        if not items:
            break

        new_items_in_page = 0

        for item in items:
            if checked_count >= MAX_ITEMS_PER_RUN:
                break

            href = item.get("href", "")
            full_url = href if href.startswith("http") else f"https://www.trefac.jp{href}"
            if not href or full_url in seen_urls:
                continue

            seen_urls.add(full_url)
            new_items_in_page += 1

            own_text = " ".join(item.get_text().split())
            parent_text = " ".join(item.parent.get_text().split()) if item.parent else ""
            combined_text = parent_text if re.search(r'[\d,]+\s*(?:円|税込)', parent_text) else own_text

            price_match = re.search(r'([\d,]+)\s*(?:円|税込)', combined_text)
            if not price_match:
                skipped_parse_count += 1
                continue

            buy_price = int(price_match.group(1).replace(",", ""))
            title = extract_title(combined_text, price_match.group(0))

            if not title or buy_price < 500:
                skipped_parse_count += 1
                continue

            if buy_price > MAX_BUY_PRICE:
                over_budget_count += 1
                continue

            checked_count += 1

            mercari_sold = get_mercari_sold_price(title)
            time.sleep(SLEEP_SEC)
            yahoo_sold = get_yahoo_fleamarket_sold_price(title)
            time.sleep(SLEEP_SEC)

            valid_prices = []
            if mercari_sold > 0:
                valid_prices.append(("メルカリ(売切)", mercari_sold))
            if yahoo_sold > 0:
                valid_prices.append(("Yahoo!フリマ(売切)", yahoo_sold))

            if valid_prices:
                ref_source, ref_price = max(valid_prices, key=lambda x: x[1])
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

        if new_items_in_page == 0:
            break

        time.sleep(SLEEP_SEC)

    print(
        f"集計完了: 相場調査={checked_count}件 / 10,000円超除外={over_budget_count}件 / "
        f"抽出対象外={skipped_parse_count}件 / 通知候補={len(hits)}件"
    )

    if hits and WEBHOOK_URL.startswith("http"):
        message = "🚨 **【トレファクが2,000円以上安い候補】**\n\n" + "\n\n---\n\n".join(hits[:8])
        requests.post(WEBHOOK_URL, json={"content": message})

if __name__ == "__main__":
    main()
