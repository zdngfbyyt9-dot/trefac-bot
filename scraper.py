import os
import re
import time
import urllib.parse
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK", "")
BASE_TARGET_URL = "https://www.trefac.jp/store/search_result.html?srchword="

MAX_BUY_PRICE = 10000       # トレファク仕入値 10,000円以下のみ調査
MIN_PRICE_DIFF = 2000       # フリマ相場がトレファクより2,000円以上高い場合に通知
MAX_ITEMS_PER_RUN = 30      # 1回の実行で相場調査する最大件数
MAX_PAGES = 15              # 最大何ページ目まで巡回するか
SLEEP_SEC = 0.6             # リクエスト間の待機秒数

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4 Mobile/15E148 Safari/604.1"
    ),
    "Accept-Language": "ja-JP,ja;q=0.9,en;q=0.8",
}

MERCARI_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)


def build_page_url(base_url, page_num):
    if page_num <= 1:
        return base_url
    parsed = urllib.parse.urlparse(base_url)
    query = urllib.parse.parse_qs(parsed.query)
    query["page"] = [str(page_num)]
    new_query = urllib.parse.urlencode(query, doseq=True)
    return urllib.parse.unquote(urllib.parse.urlunparse(parsed._replace(query=new_query)))


def clean_search_keyword(title):
    kw = title
    kw = re.sub(r'\b(?:SALE|NEW)\b', ' ', kw, flags=re.IGNORECASE)
    kw = re.sub(r'(?:レディース|メンズ|キッズ|ユニセックス)', ' ', kw)
    kw = re.sub(r'サイズ\s*[:：]\s*(?:SIZE\s*)?[A-Za-z0-9\-/]+', ' ', kw, flags=re.IGNORECASE)
    kw = re.sub(r'\b(?:XXS|XS|S|M|L|XL|XXL|SM|ML|FREE|F)\b', ' ', kw)
    kw = re.sub(r'[¥￥]', ' ', kw)
    kw = re.sub(r'\s+', ' ', kw).strip()
    return kw[:35]


def build_mercari_search_url(keyword):
    q = clean_search_keyword(keyword)
    if not q:
        return ""
    encoded = urllib.parse.quote(q)
    return f"https://jp.mercari.com/search?keyword={encoded}&status=sold_out"


def build_yahoo_fleamarket_search_url(keyword):
    q = clean_search_keyword(keyword)
    if not q:
        return ""
    encoded = urllib.parse.quote(q)
    return f"https://paypayfleamarket.yahoo.co.jp/search/{encoded}"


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
        for val_str in re.findall(r'"price"\s*:\s*(\d+)', html_text):
            val = int(val_str)
            if 500 <= val <= 300000:
                prices.append(val)

    return prices


def extract_mercari_prices_from_page(page):
    prices = []
    try:
        page.wait_for_selector('a[href*="/item/"], [data-testid="item-cell"]', timeout=6000)
    except Exception:
        pass

    try:
        page.evaluate("window.scrollTo(0, document.body.scrollHeight * 0.5)")
        page.wait_for_timeout(1200)
    except Exception:
        pass

    blocks = page.evaluate("""() => {
        const els = Array.from(document.querySelectorAll('li[data-testid="item-cell"], a[href*="/item/"]'));
        if (els.length > 0) {
            return els.slice(0, 80).map(el => el.innerText || '');
        }
        return [];
    }""")

    for block in blocks:
        for m in re.findall(r'(?:¥|￥)\s*([\d,]{3,7})', block):
            val = int(m.replace(",", ""))
            if 800 <= val <= 250000:
                prices.append(val)

    # 商品カードが0件でも描画済み本文に売切れ一覧が出ている場合のみ補助抽出
    if not prices:
        body_text = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
        if "売り切れ" in body_text or "SOLD" in body_text.upper():
            for m in re.findall(r'(?:¥|￥)\s*([\d,]{3,7})', body_text):
                val = int(m.replace(",", ""))
                if 800 <= val <= 250000:
                    prices.append(val)

    # 共通UIの固定値（例: 3000円が3件だけ出る等）を弾く簡易ガード
    if len(prices) <= 3 and len(set(prices)) == 1:
        return []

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


def get_yahoo_fleamarket_sold_price(keyword):
    url = build_yahoo_fleamarket_search_url(keyword)
    if not url:
        print("   -> yahoo_fleamarket(sold) status=skip, hits=0, trimmed_med=0")
        return 0
    try:
        res = requests.get(url, headers=HEADERS, timeout=12)
        if res.status_code != 200:
            print(f"   -> yahoo_fleamarket(sold) status={res.status_code}, hits=0, trimmed_med=0")
            return 0
        prices = extract_prices_from_html(res.text)
        med = calc_trimmed_median(prices)
        print(f"   -> yahoo_fleamarket(sold) status={res.status_code}, hits={len(prices)}, trimmed_med={med}")
        return med
    except Exception as e:
        print(f"   -> yahoo_fleamarket(sold) error: {e}")
        return 0


def get_mercari_sold_price_playwright(mercari_page, keyword):
    url = build_mercari_search_url(keyword)
    if not url or mercari_page is None:
        print("   -> mercari(sold) status=skip, hits=0, trimmed_med=0")
        return 0
    try:
        resp = mercari_page.goto(url, wait_until="domcontentloaded", timeout=18000)
        status = resp.status if resp else 0
        mercari_page.wait_for_timeout(1500)
        prices = extract_mercari_prices_from_page(mercari_page)
        med = calc_trimmed_median(prices)
        print(f"   -> mercari(sold) status={status}, hits={len(prices)}, trimmed_med={med}")
        return med
    except Exception as e:
        print(f"   -> mercari(sold) error: {e}")
        return 0


def extract_title(text, price_str):
    before_price = text.split(price_str)[0].strip()
    before_price = re.sub(r'^NEW\s*', '', before_price).strip()
    before_price = re.sub(r'サイズ\s*[:：]\s*(?:SIZE\s*)?\S*', '', before_price, flags=re.IGNORECASE).strip()
    before_price = re.sub(r'^(?:XXS|XS|S|M|L|XL|XXL|\d{1,2})\s+', '', before_price).strip()
    before_price = re.sub(r'[¥￥]\s*$', '', before_price).strip()
    before_price = re.sub(r'\s+', ' ', before_price).strip()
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

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        context = browser.new_context(
            user_agent=MERCARI_UA,
            viewport={"width": 1280, "height": 800},
            locale="ja-JP",
        )
        context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
        mercari_page = context.new_page()

        try:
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

                    mercari_url = build_mercari_search_url(title)
                    yahoo_url = build_yahoo_fleamarket_search_url(title)

                    mercari_sold = get_mercari_sold_price_playwright(mercari_page, title)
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
                        link_lines = [
                            f"・トレファク: {full_url}",
                            f"・Yahoo!フリマ: {yahoo_url}" if yahoo_url else "",
                            f"・メルカリ(売切): {mercari_url}" if mercari_url else "",
                        ]
                        link_text = "\n".join([line for line in link_lines if line])

                        hits.append(
                            f"**{title}**\n"
                            f"トレファク: {buy_price:,}円（{ref_source}より **{trefac_cheaper_by:,}円安い**）\n"
                            f"Yahoo!フリマ相場: {yahoo_sold:,}円 / メルカリ売切相場: {mercari_sold:,}円\n"
                            f"{link_text}"
                        )

                if new_items_in_page == 0:
                    break

                time.sleep(SLEEP_SEC)
        finally:
            browser.close()

    print(
        f"集計完了: 相場調査={checked_count}件 / 10,000円超除外={over_budget_count}件 / "
        f"抽出対象外={skipped_parse_count}件 / 通知候補={len(hits)}件"
    )

    if hits and WEBHOOK_URL.startswith("http"):
        message = "🚨 **【トレファクが2,000円以上安い候補】**\n\n" + "\n\n---\n\n".join(hits[:8])
        requests.post(WEBHOOK_URL, json={"content": message})


if __name__ == "__main__":
    main()
