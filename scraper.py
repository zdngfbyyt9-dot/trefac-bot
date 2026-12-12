import json
import os
import re
import time
import urllib.parse
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK", "")
BASE_TARGET_URL = "https://www.trefac.jp/store/search_result.html?srchword="
NOTIFIED_CACHE_FILE = "notified_urls.json"

MAX_BUY_PRICE = 10000       # トレファク仕入値 10,000円以下のみ調査
MIN_PRICE_DIFF = 2000       # フリマ相場がトレファクより2,000円以上高い場合に通知
MAX_ITEMS_PER_RUN = 60      # 1回の実行で相場調査する最大件数
MAX_PAGES = 25              # 最大何ページ目まで巡回するか
SLEEP_SEC = 0.45            # リクエスト間の待機秒数
MAX_NOTIFY_ITEMS = 10       # 1回の実行でDiscordに載せる最大候補数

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

CATEGORY_GROUPS = {
    "hat": ["キャップ", "ハット", "ニット帽", "ビーニー", "キャスケット", "ベレー", "帽子"],
    "accessory": ["イヤリング", "ピアス", "ネックレス", "リング", "指輪", "ブレスレット", "バングル", "ブローチ", "チャーム"],
    "bag": ["バッグ", "トート", "ショルダー", "リュック", "バックパック", "ポーチ", "クラッチ", "ボディバッグ", "ハンドバッグ"],
    "shoes": ["シューズ", "スニーカー", "ブーツ", "ローファー", "サンダル", "パンプス", "革靴"],
    "outer": ["コート", "ジャケット", "ブルゾン", "ダウン", "パーカー", "フーディ", "カーディガン", "ベスト", "ジレ"],
    "tops": ["シャツ", "ブラウス", "ニット", "セーター", "スウェット", "トレーナー", "tシャツ", "カットソー", "ポロシャツ"],
    "bottoms": ["パンツ", "ジーンズ", "デニム", "スラックス", "チノ", "スカート", "ワンピース", "サロペット", "オールインワン"],
    "wallet": ["財布", "ウォレット", "コインケース", "カードケース", "キーケース"],
}

NOISE_WORDS = {
    "sale", "new", "size", "サイズ", "レディース", "メンズ", "キッズ",
    "ユニセックス", "アイテム詳細", "トップ", "ブランド", "カラー",
    "状態", "美品", "中古", "送料無料", "即購入", "人気", "定番",
    "タグ表記", "税込", "税抜", "円", "cm", "号",
    "ログイン", "ログアウト", "新規会員登録", "会員登録", "マイページ",
    "カート", "お気に入り", "店舗検索", "検索", "メニュー", "利用規約",
    "プライバシーポリシー", "ヘルプ", "ガイド", "トレファク", "トレジャーファクトリー",
    "ブラック", "ホワイト", "ネイビー", "グレー", "ベージュ", "ブラウン",
    "レッド", "ブルー", "グリーン", "イエロー", "ピンク", "パープル",
    "オレンジ", "ゴールド", "シルバー"
}

UI_PHRASE_PATTERN = re.compile(
    r'(?:ログイン|ログアウト|新規会員登録|会員登録|マイページ|お気に入り|店舗検索|利用規約|トレジャーファクトリー)'
)


def load_notified_urls(filepath=NOTIFIED_CACHE_FILE):
    if not os.path.exists(filepath):
        return set()
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                return set(str(u) for u in data)
    except Exception as e:
        print(f"通知済み履歴の読み込みエラー（新規開始）: {e}")
    return set()


def save_notified_urls(url_set, filepath=NOTIFIED_CACHE_FILE):
    try:
        trimmed = sorted(url_set)[-2500:]
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(trimmed, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"通知済み履歴の保存エラー: {e}")


def build_page_url(base_url, page_num):
    if page_num <= 1:
        return base_url
    parsed = urllib.parse.urlparse(base_url)
    query = urllib.parse.parse_qs(parsed.query)
    query["page"] = [str(page_num)]
    new_query = urllib.parse.urlencode(query, doseq=True)
    return urllib.parse.unquote(urllib.parse.urlunparse(parsed._replace(query=new_query)))


def clean_search_keyword(title):
    kw = title or ""
    kw = UI_PHRASE_PATTERN.sub(" ", kw)
    kw = re.sub(r'\b(?:SALE|NEW)\b', ' ', kw, flags=re.IGNORECASE)
    kw = re.sub(r'(?:レディース|メンズ|キッズ|ユニセックス)', ' ', kw)
    kw = re.sub(r'サイズ\s*[:：]\s*(?:SIZE\s*)?[A-Za-z0-9\-/]+', ' ', kw, flags=re.IGNORECASE)
    kw = re.sub(r'(?<![A-Za-z0-9.])(?:XXS|XS|S|M|L|XL|XXL|SM|ML|FREE|F)(?![A-Za-z0-9.])', ' ', kw, flags=re.IGNORECASE)
    kw = re.sub(r'[¥￥]', ' ', kw)
    kw = re.sub(r'\s+', ' ', kw).strip()
    return kw[:35]


def detect_category_group(text):
    low = (text or "").lower()
    for group_name, words in CATEGORY_GROUPS.items():
        for w in words:
            if w.lower() in low:
                return group_name
    return ""


def tokenize_clean(text):
    cleaned_src = UI_PHRASE_PATTERN.sub(" ", text or "")
    raw_tokens = re.findall(r'[A-Za-z0-9.\-_]{2,}|[一-龠々ぁ-んァ-ヶー]{2,}', cleaned_src)
    tokens = []
    for t in raw_tokens:
        low = t.strip(".").lower()
        if len(low) < 2 or low in NOISE_WORDS or UI_PHRASE_PATTERN.search(low):
            continue
        if re.fullmatch(r'\d+', low):
            continue
        if low not in tokens:
            tokens.append(low)
    return tokens


def extract_model_tokens(source_title, detail_text=""):
    title_tokens = tokenize_clean(source_title)
    base_set = set(title_tokens)
    detail_tokens = tokenize_clean(detail_text)

    model_tokens = []
    for t in detail_tokens:
        if t not in base_set and t not in model_tokens:
            model_tokens.append(t)

    if not model_tokens and len(title_tokens) > 1:
        model_tokens = title_tokens[1:]

    return title_tokens, model_tokens


def build_model_aware_keyword(base_title, detail_hint=""):
    base_kw = clean_search_keyword(base_title)
    _, model_tokens = extract_model_tokens(base_title, detail_hint)
    if not base_kw or not model_tokens:
        return base_kw

    extra = []
    base_low = base_kw.lower()
    for tok in model_tokens:
        if tok.lower() not in base_low and not UI_PHRASE_PATTERN.search(tok):
            extra.append(tok)
        if len(extra) >= 2:
            break

    if not extra:
        return base_kw

    combined = f"{base_kw} {' '.join(extra)}".strip()
    return clean_search_keyword(combined)[:45]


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


def fetch_trefac_detail_info(item_element, item_page_url):
    image_url = ""
    hints = []

    img = item_element.select_one("img")
    if not img and item_element.parent:
        img = item_element.parent.select_one("img")

    if img:
        src = img.get("data-src") or img.get("src") or ""
        if src and not src.startswith("data:"):
            image_url = src if src.startswith("http") else f"https://www.trefac.jp{src}"

    try:
        res = requests.get(item_page_url, headers=HEADERS, timeout=10)
        if res.status_code == 200:
            soup = BeautifulSoup(res.text, "html.parser")

            # ヘッダー・フッター・ナビなどのUI要素を除去してから本文を読む
            for tag in soup.select("header, footer, nav, script, style, noscript"):
                tag.decompose()

            if not image_url:
                og = soup.select_one('meta[property="og:image"]')
                if og and og.get("content"):
                    image_url = og["content"]
                else:
                    detail_img = soup.select_one("img[src*='/store/'], img[src*='trefac']")
                    if detail_img:
                        src = detail_img.get("src") or ""
                        if src:
                            image_url = src if src.startswith("http") else f"https://www.trefac.jp{src}"

            for el in soup.select(".breadcrumb, .pankuzu, h1, h2, .item_name, .goods_name, .detail_title, .item_info, .item_spec"):
                txt = " ".join(el.get_text(" ").split())
                txt = UI_PHRASE_PATTERN.sub(" ", txt).strip()
                if 2 <= len(txt) <= 120 and txt not in hints:
                    hints.append(txt)

            page_text = " ".join(soup.get_text(" ").split())
            page_text = UI_PHRASE_PATTERN.sub(" ", page_text)

            for _, words in CATEGORY_GROUPS.items():
                for w in words:
                    if w in page_text and w not in hints:
                        hints.append(w)

            model_codes = re.findall(r'\b[A-Za-z]{1,6}[-_ ]?\d{2,6}[A-Za-z0-9]*\b', page_text)
            for code in model_codes[:8]:
                if code not in hints and not UI_PHRASE_PATTERN.search(code):
                    hints.append(code)
    except Exception:
        pass

    return image_url, " ".join(hints[:12])


def extract_yahoo_items_from_html(html_text):
    soup = BeautifulSoup(html_text, "html.parser")
    items = []
    seen_urls = set()

    for a in soup.select("a[href]"):
        href = a.get("href", "")
        if "/item/" not in href and "/page/item/" not in href:
            continue

        full_url = href if href.startswith("http") else f"https://paypayfleamarket.yahoo.co.jp{href}"
        if full_url in seen_urls:
            continue

        own_text = " ".join(a.get_text().split())
        parent_text = " ".join(a.parent.get_text().split()) if a.parent else ""
        text = parent_text if re.search(r'[\d,]+\s*円', parent_text) else own_text

        m = re.search(r'([\d,]+)\s*円', text)
        if not m:
            continue

        val = int(m.group(1).replace(",", ""))
        if 500 <= val <= 300000:
            seen_urls.add(full_url)
            items.append((val, full_url, text.lower()))

    fallback_prices = []
    for el in soup.select(".Price__value"):
        m = re.search(r'([\d,]+)\s*円', el.get_text())
        if m:
            val = int(m.group(1).replace(",", ""))
            if 500 <= val <= 300000:
                fallback_prices.append(val)

    if not fallback_prices:
        for val_str in re.findall(r'"price"\s*:\s*(\d+)', html_text):
            val = int(val_str)
            if 500 <= val <= 300000:
                fallback_prices.append(val)

    return items, fallback_prices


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


def calc_model_priority_median(yahoo_items, fallback_prices, source_title, detail_hint=""):
    if not yahoo_items:
        return calc_trimmed_median(fallback_prices), "全体相場"

    _, model_tokens = extract_model_tokens(source_title, detail_hint)
    source_cat = detect_category_group(f"{source_title} {detail_hint}")

    model_matched_prices = []
    same_cat_prices = []
    all_prices = [p for p, _, _ in yahoo_items]

    for price, _, text_lower in yahoo_items:
        if model_tokens and any(t in text_lower for t in model_tokens):
            model_matched_prices.append(price)
        cand_cat = detect_category_group(text_lower)
        if source_cat and cand_cat == source_cat:
            same_cat_prices.append(price)

    if len(model_matched_prices) >= 3:
        return calc_trimmed_median(model_matched_prices), f"モデル一致({len(model_matched_prices)}件)"
    if len(same_cat_prices) >= 3:
        return calc_trimmed_median(same_cat_prices), f"同カテゴリ({len(same_cat_prices)}件)"
    if model_matched_prices:
        return calc_trimmed_median(model_matched_prices), f"モデル一致少({len(model_matched_prices)}件)"
    return calc_trimmed_median(all_prices), "全体相場"


def find_best_matching_yahoo_item(yahoo_items, target_median, source_title, detail_hint=""):
    if not yahoo_items or target_median <= 0:
        return ""

    base_tokens, model_tokens = extract_model_tokens(source_title, detail_hint)
    source_cat = detect_category_group(f"{source_title} {detail_hint}")

    scored = []
    for price, url, text_lower in yahoo_items:
        matched_model = [t for t in model_tokens if t in text_lower]
        matched_base = [t for t in base_tokens if t in text_lower]
        cand_cat = detect_category_group(text_lower)

        cat_penalty = 200 if (source_cat and cand_cat and source_cat != cand_cat) else 0
        model_ratio = (len(matched_model) / len(model_tokens)) if model_tokens else 0.0
        no_model_penalty = 80 if (model_tokens and not matched_model) else 0

        score = (
            cat_penalty
            + no_model_penalty
            - (120 * len(matched_model))
            - (40 * model_ratio)
            - (8 * len(matched_base))
        )
        price_diff = abs(price - target_median)

        scored.append((
            score,
            price_diff,
            price,
            url,
            matched_model,
            matched_base,
            cand_cat,
            cat_penalty > 0,
        ))

    _, _, best_price, best_url, best_model, best_base, best_cat, is_diff_cat = min(
        scored, key=lambda x: (x[0], x[1])
    )

    notes = []
    if best_model:
        notes.append(f"モデル一致:{','.join(best_model[:4])}")
    elif best_base:
        notes.append(f"モデル語一致なし（{','.join(best_base[:2])}のみ・別モデル注意）")
    else:
        notes.append("モデル語一致なし・別モデル注意")

    if is_diff_cat:
        notes.append(f"別カテゴリ({source_cat} vs {best_cat})")

    return f"{best_url} （{best_price:,}円 / {' / '.join(notes)}）"


def extract_mercari_prices_from_page(page):
    prices = []
    try:
        page.wait_for_selector('a[href*="/item/"], [data-testid="item-cell"]', timeout=5000)
    except Exception:
        pass

    blocks = page.evaluate("""() => {
        const els = Array.from(document.querySelectorAll('li[data-testid="item-cell"], a[href*="/item/"]'));
        return els.slice(0, 80).map(el => el.innerText || '');
    }""")

    for block in blocks:
        for m in re.findall(r'(?:¥|￥)\s*([\d,]{3,7})', block):
            val = int(m.replace(",", ""))
            if 800 <= val <= 250000:
                prices.append(val)

    if len(prices) <= 3 and len(set(prices)) == 1:
        return []

    return prices


def fetch_yahoo_raw(keyword):
    url = build_yahoo_fleamarket_search_url(keyword)
    if not url:
        return 0, [], []
    res = requests.get(url, headers=HEADERS, timeout=12)
    if res.status_code != 200:
        return res.status_code, [], []
    yahoo_items, fallback_prices = extract_yahoo_items_from_html(res.text)
    return res.status_code, yahoo_items, fallback_prices


def get_yahoo_fleamarket_data(base_title, detail_hint=""):
    base_kw = clean_search_keyword(base_title)
    model_kw = build_model_aware_keyword(base_title, detail_hint)

    try:
        used_kw = model_kw or base_kw
        status, yahoo_items, fallback_prices = fetch_yahoo_raw(used_kw)

        if status != 200 or (status == 200 and len(yahoo_items) < 3 and model_kw and model_kw != base_kw):
            time.sleep(SLEEP_SEC)
            b_status, b_items, b_fallback = fetch_yahoo_raw(base_kw)
            if b_status == 200 and len(b_items) > len(yahoo_items):
                used_kw = base_kw
                status, yahoo_items, fallback_prices = b_status, b_items, b_fallback

        if status != 200:
            print(f"   -> yahoo_fleamarket(sold) kw='{used_kw}' status={status}, hits=0, trimmed_med=0")
            return 0, "", [], used_kw

        med, basis_label = calc_model_priority_median(
            yahoo_items, fallback_prices, base_title, detail_hint
        )
        best_info = find_best_matching_yahoo_item(yahoo_items, med, base_title, detail_hint)
        total_hits = len(yahoo_items) if yahoo_items else len(fallback_prices)
        print(
            f"   -> yahoo_fleamarket(sold) kw='{used_kw}' status={status}, "
            f"hits={total_hits}, trimmed_med={med} [{basis_label}]"
        )
        return med, best_info, yahoo_items, used_kw
    except Exception as e:
        print(f"   -> yahoo_fleamarket(sold) error: {e}")
        return 0, "", [], base_kw


def get_mercari_sold_price_playwright(mercari_page, keyword):
    url = build_mercari_search_url(keyword)
    if not url or mercari_page is None:
        print("   -> mercari(sold) status=skip, hits=0, trimmed_med=0")
        return 0
    try:
        resp = mercari_page.goto(url, wait_until="domcontentloaded", timeout=15000)
        status = resp.status if resp else 0
        mercari_page.wait_for_timeout(1200)
        prices = extract_mercari_prices_from_page(mercari_page)
        med = calc_trimmed_median(prices)
        print(f"   -> mercari(sold) status={status}, hits={len(prices)}, trimmed_med={med}")
        return med
    except Exception as e:
        print(f"   -> mercari(sold) error: {e}")
        return 0


def extract_title(text, price_str):
    before_price = text.split(price_str)[0].strip()
    before_price = UI_PHRASE_PATTERN.sub(" ", before_price).strip()
    before_price = re.sub(r'^NEW\s*', '', before_price).strip()
    before_price = re.sub(r'サイズ\s*[:：]\s*(?:SIZE\s*)?\S*', '', before_price, flags=re.IGNORECASE).strip()
    before_price = re.sub(
        r'^(?!(?:L\.L\.|D\.A\.|A\.P\.C\.))(?:XXS|XS|S|M|L|XL|XXL|\d{1,2})\s+',
        '',
        before_price,
    ).strip()
    before_price = re.sub(r'[¥￥]\s*$', '', before_price).strip()
    before_price = re.sub(r'\s+', ' ', before_price).strip()
    return before_price[:40]


def send_discord_hits(hits):
    if not hits:
        print("Discord通知: 新規対象候補0件のため送信スキップ")
        return
    if not WEBHOOK_URL or not WEBHOOK_URL.startswith("http"):
        print("Discord通知: DISCORD_WEBHOOK が未設定または不正のため送信スキップ")
        return

    header = "🚨 **【トレファクが2,000円以上安い候補】**\n\n"
    chunks = []
    current = header

    for item_text in hits[:MAX_NOTIFY_ITEMS]:
        block = item_text + "\n\n---\n\n"
        if len(current) + len(block) > 1900:
            chunks.append(current.rstrip("-\n "))
            current = header + block
        else:
            current += block

    if current.strip() and current.strip() != header.strip():
        chunks.append(current.rstrip("-\n "))

    for idx, msg in enumerate(chunks, start=1):
        try:
            res = requests.post(WEBHOOK_URL, json={"content": msg}, timeout=15)
            print(f"Discord通知 [{idx}/{len(chunks)}] status={res.status_code}")
            if res.status_code >= 400:
                print(f"Discord通知エラー本文: {res.text[:300]}")
        except Exception as e:
            print(f"Discord通知送信例外: {e}")


def main():
    notified_urls = load_notified_urls()
    print(f"通知済み履歴読み込み: {len(notified_urls)}件")
    print(f"DISCORD_WEBHOOK 設定状態: {'あり' if WEBHOOK_URL.startswith('http') else '未設定/不正'}")

    hits = []
    newly_notified_urls = set()
    seen_urls = set()
    checked_count = 0
    already_notified_count = 0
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

                    if full_url in notified_urls:
                        already_notified_count += 1
                        continue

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

                    image_url, detail_hint = fetch_trefac_detail_info(item, full_url)
                    model_kw = build_model_aware_keyword(title, detail_hint)
                    base_kw = clean_search_keyword(title)

                    mercari_sold = get_mercari_sold_price_playwright(mercari_page, model_kw or base_kw)
                    if mercari_sold == 0 and model_kw and model_kw != base_kw:
                        time.sleep(SLEEP_SEC)
                        mercari_sold = get_mercari_sold_price_playwright(mercari_page, base_kw)

                    time.sleep(SLEEP_SEC)
                    yahoo_sold, yahoo_best_info, yahoo_items, used_yahoo_kw = get_yahoo_fleamarket_data(
                        title, detail_hint
                    )
                    time.sleep(SLEEP_SEC)

                    yahoo_search_url = build_yahoo_fleamarket_search_url(used_yahoo_kw or base_kw)
                    mercari_url = build_mercari_search_url(model_kw or base_kw)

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
                        f"[{checked_count}] {title} (kw='{used_yahoo_kw}') | トレファク:{buy_price}円 | "
                        f"メルカリ売切:{mercari_sold}円 | Yahoo売切:{yahoo_sold}円 | "
                        f"基準:{ref_source}({ref_price}円) | トレファク安さ:{trefac_cheaper_by}円 | {full_url}"
                    )

                    if trefac_cheaper_by is not None and trefac_cheaper_by >= MIN_PRICE_DIFF:
                        if detail_hint and yahoo_items:
                            yahoo_best_info = find_best_matching_yahoo_item(
                                yahoo_items, yahoo_sold, title, detail_hint
                            )

                        link_lines = [
                            f"・トレファク: {full_url}",
                            f"・Yahoo!フリマ候補: {yahoo_best_info}" if yahoo_best_info else "",
                            f"・Yahoo!フリマ検索: {yahoo_search_url}" if yahoo_search_url else "",
                            f"・メルカリ(売切)検索: {mercari_url}" if mercari_url else "",
                            f"・商品画像: {image_url}" if image_url else "",
                        ]
                        link_text = "\n".join([line for line in link_lines if line])

                        hits.append(
                            f"**{title}**（検索語: `{used_yahoo_kw}`）\n"
                            f"トレファク: {buy_price:,}円（{ref_source}より **{trefac_cheaper_by:,}円安い**）\n"
                            f"Yahoo!フリマ相場: {yahoo_sold:,}円 / メルカリ売切相場: {mercari_sold:,}円\n"
                            f"{link_text}"
                        )
                        newly_notified_urls.add(full_url)

                if new_items_in_page == 0:
                    break

                time.sleep(SLEEP_SEC)
        finally:
            browser.close()

    print(
        f"集計完了: 相場調査={checked_count}件 / 通知済スキップ={already_notified_count}件 / "
        f"10,000円超除外={over_budget_count}件 / 抽出対象外={skipped_parse_count}件 / "
        f"新規通知候補={len(hits)}件"
    )

    if hits:
        send_discord_hits(hits)
        notified_urls.update(newly_notified_urls)
        save_notified_urls(notified_urls)


if __name__ == "__main__":
    main()
