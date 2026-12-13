　import json
import os
import random
import re
import time
import urllib.parse
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

# ==============================================================================
# 環境変数・ファイルパス設定
# ==============================================================================
WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK", "")
BASE_TARGET_URL = "https://www.trefac.jp/store/search_result.html?srchword="

NOTIFIED_CACHE_FILE = "notified_urls.json"
CHECKED_URLS_FILE = "checked_urls.json"
CHECKED_PAGES_FILE = "checked_pages.json"

# ==============================================================================
# 探索・達成条件・通知のパラメータ設定
# ==============================================================================
MAX_BUY_PRICE = 10000               # トレファク仕入値の上限（10,000円以下）
TARGET_PROFIT_DIFF = 5000           # 強調タグを出す目標差額（5,000円以上）
MIN_PRICE_DIFF = 2000               # 利益候補とする最低差額（2,000円以上）

MIN_NEW_ITEMS_TO_CHECK = 100        # 新しく調査する商品の最低数（100個以上）
MIN_PROFIT_ITEMS_FOUND = 10         # 2,000円以上利益候補の最低発見数（10個以上）
ALWAYS_NOTIFY_BEST_FALLBACK = False # 達成条件を満たすまで終わらないため原則False

TOTAL_PAGE_POOL = 300               # 探すページ番号の上限（必要に応じて増やせる）
MAX_EMPTY_ROUNDS_RESET = 3          # 未調査ページが尽きたときのリセット許容回数
SLEEP_SEC = 0.25                    # リクエスト間の待機秒数
MAX_NOTIFY_ITEMS = 20               # Discordに送る最大件数（10個以上見つかった分も送れるように20に設定）

# ==============================================================================
# HTTPヘッダ・辞書定義
# ==============================================================================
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
    "belt": ["ベルト", "belt"],
    "scarf": ["マフラー", "ストール", "スカーフ", "ネックウォーマー", "ショール"],
    "hat": ["キャップ", "ハット", "ニット帽", "ビーニー", "キャスケット", "ベレー", "帽子"],
    "wallet": ["財布", "ウォレット", "コインケース", "カードケース", "キーケース"],
    "bag": ["バッグ", "トート", "ショルダー", "リュック", "バックパック", "ポーチ", "クラッチ", "ボディバッグ", "ハンドバッグ"],
    "shoes": ["スニーカー", "ブーツ", "ローファー", "サンダル", "パンプス", "革靴", "シューズ"],
    "outer": ["ジャケット", "コート", "ブルゾン", "ダウン", "パーカー", "フーディ", "カーディガン", "ベスト", "ジレ"],
    "knit": ["ニット", "セーター"],
    "tops": ["シャツ", "ブラウス", "スウェット", "トレーナー", "tシャツ", "カットソー", "ポロシャツ"],
    "bottoms": ["パンツ", "ジーンズ", "デニム", "スラックス", "チノ", "スカート", "ワンピース", "サロペット", "オールインワン"],
    "accessory": ["イヤリング", "ピアス", "ネックレス", "リング", "指輪", "ブレスレット", "バングル", "ブローチ", "チャーム"],
}

ALL_CATEGORY_WORDS = {
    w.lower() for words in CATEGORY_GROUPS.values() for w in words
}

NOISE_WORDS = {
    "sale", "new", "size", "サイズ", "レディース", "メンズ", "キッズ",
    "ユニセックス", "アイテム詳細", "トップ", "ブランド", "カラー",
    "状態", "美品", "中古", "送料無料", "即購入", "人気", "定番",
    "タグ表記", "税込", "税抜", "円", "cm", "mm", "kg", "号", "ファッション小物",
    "ログイン", "ログアウト", "新規会員登録", "会員登録", "マイページ",
    "カート", "お気に入り", "店舗検索", "検索", "メニュー", "利用規約",
    "プライバシーポリシー", "ヘルプ", "ガイド", "トレファク", "トレジャーファクトリー",
    "ブラック", "ホワイト", "ネイビー", "グレー", "ベージュ", "ブラウン",
    "レッド", "ブルー", "グリーン", "イエロー", "ピンク", "パープル",
    "オレンジ", "ゴールド", "シルバー",
}

UI_PHRASE_PATTERN = re.compile(
    r"(?:ログイン|ログアウト|新規会員登録|会員登録|マイページ|お気に入り|店舗検索|利用規約|トレジャーファクトリー)"
)


# ==============================================================================
# URL正規化・履歴永続化
# ==============================================================================
def normalize_item_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    u = u.replace("https://www.trefac.jp/smartphone/store/", "https://www.trefac.jp/store/")
    u = u.replace("http://www.trefac.jp/smartphone/store/", "https://www.trefac.jp/store/")
    u = u.split("?")[0].rstrip("/")
    return u


def load_url_set(filepath: str, cap: int = 15000) -> set:
    if not os.path.exists(filepath):
        return set()
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                return {normalize_item_url(u) for u in data[-cap:] if normalize_item_url(u)}
    except Exception as e:
        print(f"履歴ファイルの読み込みエラー（{filepath}）: {e}")
    return set()


def save_url_set(url_set: set, filepath: str, cap: int = 15000) -> None:
    try:
        cleaned = sorted({normalize_item_url(u) for u in url_set if normalize_item_url(u)})[-cap:]
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(cleaned, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"履歴ファイルの保存エラー（{filepath}）: {e}")


def load_checked_pages(filepath: str = CHECKED_PAGES_FILE) -> set:
    if not os.path.exists(filepath):
        return set()
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                return set(int(p) for p in data if int(p) >= 1)
    except Exception as e:
        print(f"調査済ページ履歴の読み込みエラー（新規開始）: {e}")
    return set()


def save_checked_pages(page_set: set, filepath: str = CHECKED_PAGES_FILE) -> None:
    try:
        trimmed = sorted(page_set)
        with open(filepath, "w", encoding="utf-8") as f:
            json.dump(trimmed, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"調査済ページ履歴の保存エラー: {e}")


def get_next_unchecked_pages(checked_pages: set, reset_count: int) -> tuple:
    """見たことあるページは飛ばし、未調査の新しいページだけを返す"""
    all_pages = list(range(1, TOTAL_PAGE_POOL + 1))
    unchecked = [p for p in all_pages if p not in checked_pages]

    if not unchecked:
        if reset_count < MAX_EMPTY_ROUNDS_RESET:
            print(f"未調査ページがなくなったため、調査済ページ履歴をリセットして再探索します（{reset_count + 1}/{MAX_EMPTY_ROUNDS_RESET}）")
            checked_pages.clear()
            unchecked = all_pages
            reset_count += 1
        else:
            print("リセット上限に達したため、未調査ページ探索を終了します")
            return [], reset_count

    random.shuffle(unchecked)
    return unchecked, reset_count


def build_page_url(base_url: str, page_num: int) -> str:
    if page_num <= 1:
        return base_url
    parsed = urllib.parse.urlparse(base_url)
    query = urllib.parse.parse_qs(parsed.query)
    query["page"] = [str(page_num)]
    new_query = urllib.parse.urlencode(query, doseq=True)
    return urllib.parse.unquote(urllib.parse.urlunparse(parsed._replace(query=new_query)))


# ==============================================================================
# テキスト整形・カテゴリ判定・キーワード生成
# ==============================================================================
def clean_search_keyword(title: str) -> str:
    kw = title or ""
    kw = UI_PHRASE_PATTERN.sub(" ", kw)
    kw = re.sub(r"\b(?:SALE|NEW)\b", " ", kw, flags=re.IGNORECASE)
    kw = re.sub(r"(?:レディース|メンズ|キッズ|ユニセックス)", " ", kw)
    kw = re.sub(r"サイズ\s*[:：]?\s*(?:SIZE\s*)?[A-Za-z0-9\-/]*", " ", kw, flags=re.IGNORECASE)
    kw = re.sub(r"(?<![A-Za-z0-9.])(?:XXS|XS|S|M|L|XL|XXL|SM|ML|FREE|F)(?![A-Za-z0-9.])", " ", kw, flags=re.IGNORECASE)
    kw = re.sub(r"[¥￥:：]", " ", kw)
    kw = re.sub(r"(?:^|\s)\.\d+(?=\s|$)", " ", kw)
    kw = re.sub(r"\s+", " ", kw).strip(" .:-")
    return kw[:35]


def detect_category_group(text: str) -> str:
    low = (text or "").lower()
    priority_order = [
        "belt", "scarf", "hat", "wallet", "bag", "shoes",
        "outer", "knit", "tops", "bottoms", "accessory"
    ]
    for group_name in priority_order:
        for w in CATEGORY_GROUPS.get(group_name, []):
            w_low = w.lower()
            if re.fullmatch(r"[a-z]+", w_low):
                if re.search(rf"\b{re.escape(w_low)}\b", low):
                    return group_name
            elif w_low in low:
                return group_name
    return ""


def tokenize_clean(text: str, exclude_category_words: bool = False) -> list:
    cleaned_src = UI_PHRASE_PATTERN.sub(" ", text or "")
    raw_tokens = re.findall(r"[A-Za-z0-9.\-_]{2,}|[一-龠々ぁ-んァ-ヶー]{2,}", cleaned_src)
    tokens = []
    for t in raw_tokens:
        low = t.strip(".").lower()
        if len(low) < 2 or low in NOISE_WORDS or UI_PHRASE_PATTERN.search(low):
            continue
        if exclude_category_words and low in ALL_CATEGORY_WORDS:
            continue
        if re.fullmatch(r"\d+(?:cm|mm|g|kg|ml|l|号)?", low):
            continue
        if low not in tokens:
            tokens.append(low)
    return tokens


def extract_model_tokens(source_title: str, detail_text: str = "") -> tuple:
    title_tokens = tokenize_clean(source_title, exclude_category_words=True)
    detail_tokens = tokenize_clean(detail_text, exclude_category_words=True)
    meaningful_title = [
        t for t in title_tokens
        if t not in {"sale", "new", "レディース", "メンズ", "キッズ", "ユニセックス"}
    ]
    combined = meaningful_title + [t for t in detail_tokens if t not in meaningful_title]
    return title_tokens, combined[:8]


def build_model_aware_keyword(base_title: str, detail_hint: str = "") -> str:
    base_kw = clean_search_keyword(base_title)
    _, model_tokens = extract_model_tokens(base_title, detail_hint)
    if not base_kw or not model_tokens:
        return base_kw

    base_low = base_kw.lower()
    for tok in model_tokens:
        if len(tok) >= 2 and tok.lower() not in base_low and not UI_PHRASE_PATTERN.search(tok):
            combined = f"{base_kw} {tok}".strip()
            return clean_search_keyword(combined)[:45]

    return base_kw


def build_mercari_search_url(keyword: str) -> str:
    q = clean_search_keyword(keyword)
    if not q:
        return ""
    encoded = urllib.parse.quote(q)
    return f"https://jp.mercari.com/search?keyword={encoded}&status=sold_out"


def build_yahoo_fleamarket_search_url(keyword: str) -> str:
    q = clean_search_keyword(keyword)
    if not q:
        return ""
    encoded = urllib.parse.quote(q)
    return f"https://paypayfleamarket.yahoo.co.jp/search/{encoded}"


# ==============================================================================
# トレファク商品詳細・相場取得
# ==============================================================================
def fetch_trefac_detail_info(item_element, item_page_url: str) -> tuple:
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
        res = requests.get(item_page_url, headers=HEADERS, timeout=12)
        if res.status_code == 200:
            soup = BeautifulSoup(res.text, "html.parser")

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

            model_codes = re.findall(r"\b[A-Za-z]{1,6}[-_ ]?\d{2,6}[A-Za-z0-9]*\b", page_text)
            for code in model_codes[:8]:
                if code not in hints and not UI_PHRASE_PATTERN.search(code):
                    hints.append(code)
    except Exception as e:
        print(f"   -> 詳細ページ取得エラー ({item_page_url}): {e}")

    return image_url, " ".join(hints[:15])


def extract_yahoo_items_from_html(html_text: str) -> tuple:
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
        text = parent_text if re.search(r"[\d,]+\s*円", parent_text) else own_text

        m = re.search(r"([\d,]+)\s*円", text)
        if not m:
            continue

        val = int(m.group(1).replace(",", ""))
        if 500 <= val <= 300000:
            seen_urls.add(full_url)
            items.append((val, full_url, text.lower()))

    fallback_prices = []
    for el in soup.select(".Price__value"):
        m = re.search(r"([\d,]+)\s*円", el.get_text())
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


def calc_trimmed_median(prices: list) -> int:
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


def calc_upper_band_price(prices: list) -> int:
    if not prices:
        return 0
    s = sorted(prices)
    idx = min(len(s) - 1, max(0, int(len(s) * 0.75)))
    return s[idx]


def calc_model_priority_median(yahoo_items: list, fallback_prices: list, source_title: str, detail_hint: str = "") -> tuple:
    if not yahoo_items:
        return calc_trimmed_median(fallback_prices), "全体相場"

    _, model_tokens = extract_model_tokens(source_title, detail_hint)
    source_cat = detect_category_group(f"{source_title} {detail_hint}")

    model_matched_prices = []
    same_cat_prices = []
    all_prices = [p for p, _, _ in yahoo_items]

    for price, _, text_lower in yahoo_items:
        cand_cat = detect_category_group(text_lower)
        if source_cat and cand_cat and source_cat != cand_cat:
            continue
        if model_tokens and any(t in text_lower for t in model_tokens):
            model_matched_prices.append(price)
        if source_cat and cand_cat == source_cat:
            same_cat_prices.append(price)

    if len(model_matched_prices) >= 3:
        return calc_trimmed_median(model_matched_prices), f"モデル語一致({len(model_matched_prices)}件)"
    if len(same_cat_prices) >= 3:
        return calc_trimmed_median(same_cat_prices), f"同カテゴリ({len(same_cat_prices)}件)"
    if model_matched_prices:
        return calc_trimmed_median(model_matched_prices), f"モデル語一致少({len(model_matched_prices)}件)"
    return calc_trimmed_median(all_prices), "全体相場"


def find_best_matching_yahoo_item(yahoo_items: list, target_median: int, source_title: str, detail_hint: str = "") -> tuple:
    if not yahoo_items or target_median <= 0:
        return "", False, False

    base_tokens, model_tokens = extract_model_tokens(source_title, detail_hint)
    source_cat = detect_category_group(f"{source_title} {detail_hint}")

    scored = []
    for price, url, text_lower in yahoo_items:
        matched_model = [t for t in model_tokens if len(t) >= 2 and t in text_lower]
        matched_base = [t for t in base_tokens if t in text_lower]
        cand_cat = detect_category_group(text_lower)

        is_diff_cat = bool(source_cat and cand_cat and source_cat != cand_cat)
        is_same_cat = bool(source_cat and cand_cat and source_cat == cand_cat)

        cat_penalty = 800 if is_diff_cat else (0 if is_same_cat else 250)
        no_model_penalty = 200 if (model_tokens and not matched_model) else 0

        score = (
            cat_penalty
            + no_model_penalty
            - (180 * len(matched_model))
            - (10 * len(matched_base))
        )
        price_diff = abs(price - target_median)

        scored.append((
            score,
            price_diff,
            price,
            url,
            matched_model,
            cand_cat,
            is_diff_cat,
            is_same_cat,
        ))

    _, _, best_price, best_url, best_model, best_cat, is_diff_cat, is_same_cat = min(
        scored, key=lambda x: (x[0], x[1])
    )

    has_strong_model_match = bool(is_same_cat and len(best_model) >= 1 and not is_diff_cat)

    if has_strong_model_match:
        match_tag = f"✅モデル語一致({','.join(best_model[:3])})"
    elif is_diff_cat:
        match_tag = f"❌別カテゴリ({source_cat or '不明'} vs {best_cat or '不明'})"
    else:
        match_tag = f"⚠️要目視確認(元:{source_cat or '不明'} / 候補:{best_cat or '不明'})"

    formatted = f"{best_url} （{best_price:,}円 / {match_tag}）"
    return formatted, has_strong_model_match, is_diff_cat


def extract_mercari_prices_from_page(page) -> list:
    prices = []
    try:
        page.wait_for_selector('a[href*="/item/"], [data-testid="item-cell"]', timeout=3000)
    except Exception:
        pass

    blocks = page.evaluate("""() => {
        const els = Array.from(document.querySelectorAll('li[data-testid="item-cell"], a[href*="/item/"]'));
        return els.slice(0, 60).map(el => el.innerText || '');
    }""")

    for block in blocks:
        for m in re.findall(r"(?:¥|￥)\s*([\d,]{3,7})", block):
            val = int(m.replace(",", ""))
            if 800 <= val <= 250000:
                prices.append(val)

    if len(prices) <= 3 and len(set(prices)) == 1:
        return []

    return prices


def fetch_yahoo_raw(keyword: str) -> tuple:
    url = build_yahoo_fleamarket_search_url(keyword)
    if not url:
        return 0, [], []
    res = requests.get(url, headers=HEADERS, timeout=12)
    if res.status_code != 200:
        return res.status_code, [], []
    yahoo_items, fallback_prices = extract_yahoo_items_from_html(res.text)
    return res.status_code, yahoo_items, fallback_prices


def get_yahoo_fleamarket_data(base_title: str, detail_hint: str = "") -> tuple:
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
            return 0, 0, "", False, False, [], used_kw

        med, basis_label = calc_model_priority_median(
            yahoo_items, fallback_prices, base_title, detail_hint
        )
        all_prices = [p for p, _, _ in yahoo_items] if yahoo_items else fallback_prices
        upper_price = calc_upper_band_price(all_prices)

        best_info, has_model_match, is_diff_cat = find_best_matching_yahoo_item(
            yahoo_items, med, base_title, detail_hint
        )
        total_hits = len(yahoo_items) if yahoo_items else len(fallback_prices)
        print(
            f"   -> yahoo_fleamarket(sold) kw='{used_kw}' status={status}, "
            f"hits={total_hits}, trimmed_med={med}, upper75={upper_price} [{basis_label}]"
        )
        return med, upper_price, best_info, has_model_match, is_diff_cat, yahoo_items, used_kw
    except Exception as e:
        print(f"   -> yahoo_fleamarket(sold) error: {e}")
        return 0, 0, "", False, False, [], base_kw


def get_mercari_sold_price_playwright(mercari_page, keyword: str) -> int:
    url = build_mercari_search_url(keyword)
    if not url or mercari_page is None:
        print("   -> mercari(sold) status=skip, hits=0, trimmed_med=0")
        return 0
    try:
        resp = mercari_page.goto(url, wait_until="domcontentloaded", timeout=15000)
        status = resp.status if resp else 0
        mercari_page.wait_for_timeout(600)
        prices = extract_mercari_prices_from_page(mercari_page)
        med = calc_trimmed_median(prices)
        print(f"   -> mercari(sold) status={status}, hits={len(prices)}, trimmed_med={med}")
        return med
    except Exception as e:
        print(f"   -> mercari(sold) error: {e}")
        return 0


def extract_price_and_title(item, full_url: str) -> tuple:
    candidates = []
    own_text = " ".join(item.get_text(" ").split())
    if own_text:
        candidates.append(own_text)

    if item.parent:
        parent_text = " ".join(item.parent.get_text(" ").split())
        if parent_text and parent_text != own_text:
            candidates.append(parent_text)
        if item.parent.parent:
            grand_text = " ".join(item.parent.parent.get_text(" ").split())
            if grand_text and grand_text != parent_text:
                candidates.append(grand_text)

    img = item.select_one("img") or (item.parent.select_one("img") if item.parent else None)
    img_alt = (img.get("alt") or "").strip() if img else ""

    for txt in candidates:
        m = re.search(r"(?:¥|￥)?\s*([\d,]{3,6})\s*(?:円|税込)?", txt)
        if not m:
            continue
        val = int(m.group(1).replace(",", ""))
        if not (500 <= val <= 200000):
            continue

        before_price = txt.split(m.group(0))[0].strip()
        before_price = UI_PHRASE_PATTERN.sub(" ", before_price).strip()
        before_price = re.sub(r"^NEW\s*", "", before_price).strip()
        before_price = re.sub(r"サイズ\s*[:：]?\s*(?:SIZE\s*)?\S*", "", before_price, flags=re.IGNORECASE).strip()
        before_price = re.sub(
            r"^(?!(?:L\.L\.|D\.A\.|A\.P\.C\.))(?:XXS|XS|S|M|L|XL|XXL|\d{1,2})\s+",
            "",
            before_price,
        ).strip()
        before_price = re.sub(r"[¥￥:：]\s*$", "", before_price).strip()
        before_price = re.sub(r"\s+", " ", before_price).strip(" .:-")

        title = before_price[:40]
        if not title and img_alt:
            title = UI_PHRASE_PATTERN.sub(" ", img_alt).strip()[:40]
        if not title:
            slug = full_url.rstrip("/").split("/")[-1]
            if slug and not re.fullmatch(r"[A-Za-z0-9]+", slug):
                title = urllib.parse.unquote(slug)[:40]

        if title:
            return val, title

    return None, ""


def compute_best_price_diff(buy_price: int, mercari_sold: int, yahoo_sold: int, yahoo_upper75: int) -> tuple:
    med_options = []
    if mercari_sold > 0:
        med_options.append(("メルカリ(売切)", mercari_sold, mercari_sold - buy_price))
    if yahoo_sold > 0:
        med_options.append(("Yahoo!フリマ(売切)", yahoo_sold, yahoo_sold - buy_price))

    if med_options:
        best_med = max(med_options, key=lambda x: x[2])
        return best_med[0], best_med[1], best_med[2]

    if yahoo_upper75 > 0:
        return "Yahoo!フリマ(上位75%)", yahoo_upper75, yahoo_upper75 - buy_price

    return "なし", 0, None


def format_diff_str(diff_val: int) -> str:
    if diff_val > 0:
        return f"+{diff_val:,}円"
    return f"{diff_val:,}円"


# ==============================================================================
# Discord通知整形・送信
# ==============================================================================
def format_discord_card(
    title: str,
    used_kw: str,
    buy_price: int,
    ref_source: str,
    trefac_cheaper_by: int,
    yahoo_sold: int,
    mercari_sold: int,
    full_url: str,
    yahoo_best_info: str,
    yahoo_search_url: str,
    mercari_url: str,
    image_url: str,
    has_model_match: bool,
    is_diff_cat: bool,
) -> str:
    if has_model_match and not is_diff_cat:
        badge = "🟢 モデル語一致あり"
    elif is_diff_cat:
        badge = "🔴 別カテゴリ"
    else:
        badge = "🟡 要目視確認"

    if trefac_cheaper_by >= TARGET_PROFIT_DIFF:
        tag = "🔥 5,000円以上差額！"
    elif trefac_cheaper_by >= MIN_PRICE_DIFF:
        tag = "✨ 2,000円以上利益候補！"
    else:
        tag = ""

    diff_text = format_diff_str(trefac_cheaper_by)

    lines = [
        f"{title}  {badge} {tag}".strip(),
        f"💰 トレファク {buy_price:,}円 → 相場より {diff_text}（基準: {ref_source}）",
        f"📊 相場目安: Yahoo {yahoo_sold:,}円 / メルカリ {mercari_sold:,}円（語: {used_kw}）",
        f"🔗 トレファク: {full_url}",
    ]
    if yahoo_best_info:
        lines.append(f"🛒 Yahoo候補: {yahoo_best_info}")
    if yahoo_search_url:
        lines.append(f"🔍 Yahoo一覧: {yahoo_search_url}")
    if mercari_url:
        lines.append(f"🔍 メルカリ売切: {mercari_url}")
    if image_url:
        lines.append(f"🖼 画像: {image_url}")

    return "\n".join(lines)


def send_discord_hits(hits: list) -> None:
    if not hits:
        print("Discord通知: 通知対象候補0件のため送信スキップ")
        return
    if not WEBHOOK_URL or not WEBHOOK_URL.startswith("http"):
        print("Discord通知: DISCORD_WEBHOOK が未設定または不正のため送信スキップ")
        return

    for idx, item_text in enumerate(hits[:MAX_NOTIFY_ITEMS], start=1):
        msg = f"🚨 トレファク仕入候補 ({idx})\n{item_text}".strip()[:1800]
        if not msg:
            continue
        try:
            res = requests.post(WEBHOOK_URL, json={"content": msg}, timeout=15)
            print(f"Discord通知 [{idx}] status={res.status_code}")
            if res.status_code >= 400:
                print(f"Discord通知エラー本文: {res.text[:300]}")
            time.sleep(0.4)
        except Exception as e:
            print(f"Discord通知送信例外: {e}")


# ==============================================================================
# 完了判定（新商品を100個以上調査 かつ 2,000円以上を10個以上発見するまで終わらない）
# ==============================================================================
def is_goal_reached(new_checked_count: int, profit_2000_plus_count: int) -> bool:
    return (
        new_checked_count >= MIN_NEW_ITEMS_TO_CHECK
        and profit_2000_plus_count >= MIN_PROFIT_ITEMS_FOUND
    )


def main() -> None:
    notified_urls = load_url_set(NOTIFIED_CACHE_FILE, cap=15000)
    checked_urls = load_url_set(CHECKED_URLS_FILE, cap=15000)
    checked_pages = load_checked_pages()

    print(
        f"通知済み履歴: {len(notified_urls)}件 / 調査済み履歴: {len(checked_urls)}件 / "
        f"調査済ページ: {len(checked_pages)}ページ"
    )
    print(f"DISCORD_WEBHOOK 設定状態: {'あり' if WEBHOOK_URL.startswith('http') else '未設定/不正'}")
    print(
        f"終了条件: 新規商品 {MIN_NEW_ITEMS_TO_CHECK}件以上調査 かつ "
        f"2,000円以上利益候補 {MIN_PROFIT_ITEMS_FOUND}件以上発見するまで継続"
    )

    profit_candidates = []
    newly_notified_urls = set()
    newly_checked_urls = set()
    newly_checked_pages = set()
    seen_urls = set()

    new_checked_count = 0
    skipped_known_url_count = 0
    skipped_known_page_count = 0
    over_budget_count = 0
    skipped_parse_count = 0
    reset_count = 0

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
            while not is_goal_reached(new_checked_count, len(profit_candidates)):
                candidate_pages, reset_count = get_next_unchecked_pages(
                    checked_pages | newly_checked_pages, reset_count
                )
                if not candidate_pages:
                    print("これ以上巡回できる新しいページが見つからないためループを終了します")
                    break

                for page in candidate_pages:
                    if is_goal_reached(new_checked_count, len(profit_candidates)):
                        break

                    # すでに見たことあるページは飛ばす
                    if page in checked_pages or page in newly_checked_pages:
                        skipped_known_page_count += 1
                        continue

                    page_url = build_page_url(BASE_TARGET_URL, page)
                    try:
                        res = requests.get(page_url, headers=HEADERS, timeout=12)
                    except Exception as e:
                        print(f"[page {page}] 取得エラー: {e}")
                        newly_checked_pages.add(page)
                        continue

                    if res.status_code != 200:
                        print(f"[page {page}] status={res.status_code}（スキップ）")
                        newly_checked_pages.add(page)
                        continue

                    # 新しいページとして記録
                    newly_checked_pages.add(page)

                    soup = BeautifulSoup(res.text, "html.parser")
                    items = soup.select("a[href*='/store/']")
                    print(
                        f"[page {page}] 新規ページ取得 status=200, リンク数={len(items)}件 | "
                        f"新規調査:{new_checked_count}/{MIN_NEW_ITEMS_TO_CHECK}件 | "
                        f"2000円以上:{len(profit_candidates)}/{MIN_PROFIT_ITEMS_FOUND}件"
                    )

                    if not items:
                        continue

                    for item in items:
                        if is_goal_reached(new_checked_count, len(profit_candidates)):
                            break

                        href = item.get("href", "")
                        raw_url = href if href.startswith("http") else f"https://www.trefac.jp{href}"
                        full_url = normalize_item_url(raw_url)
                        if not href or not full_url or full_url in seen_urls:
                            continue

                        seen_urls.add(full_url)

                        if "step=" in full_url or "shop=" in full_url or "/search" in full_url:
                            skipped_parse_count += 1
                            continue

                        # 今までに調べたことがある商品・通知済み商品は飛ばす
                        if full_url in checked_urls or full_url in notified_urls:
                            skipped_known_url_count += 1
                            continue

                        buy_price, title = extract_price_and_title(item, full_url)
                        if not buy_price or not title:
                            skipped_parse_count += 1
                            continue

                        if buy_price > MAX_BUY_PRICE:
                            over_budget_count += 1
                            continue

                        new_checked_count += 1
                        newly_checked_urls.add(full_url)

                        image_url, detail_hint = fetch_trefac_detail_info(item, full_url)
                        model_kw = build_model_aware_keyword(title, detail_hint)
                        base_kw = clean_search_keyword(title)

                        mercari_sold = get_mercari_sold_price_playwright(mercari_page, model_kw or base_kw)
                        if mercari_sold == 0 and model_kw and model_kw != base_kw:
                            time.sleep(SLEEP_SEC)
                            mercari_sold = get_mercari_sold_price_playwright(mercari_page, base_kw)

                        time.sleep(SLEEP_SEC)
                        (
                            yahoo_sold,
                            yahoo_upper75,
                            yahoo_best_info,
                            has_model_match,
                            is_diff_cat,
                            yahoo_items,
                            used_yahoo_kw,
                        ) = get_yahoo_fleamarket_data(title, detail_hint)
                        time.sleep(SLEEP_SEC)

                        yahoo_search_url = build_yahoo_fleamarket_search_url(used_yahoo_kw or base_kw)
                        mercari_url = build_mercari_search_url(model_kw or base_kw)

                        ref_source, ref_price, trefac_cheaper_by = compute_best_price_diff(
                            buy_price, mercari_sold, yahoo_sold, yahoo_upper75
                        )

                        diff_display = format_diff_str(trefac_cheaper_by) if trefac_cheaper_by is not None else "なし"
                        print(
                            f"[新規#{new_checked_count}] (p.{page}) {title} (kw='{used_yahoo_kw}') | "
                            f"トレファク:{buy_price}円 | メルカリ売切:{mercari_sold}円 | "
                            f"Yahoo売切:{yahoo_sold}円 (75%:{yahoo_upper75}円) | "
                            f"基準:{ref_source}({ref_price}円) | 差額:{diff_display} | {full_url}"
                        )

                        if detail_hint and yahoo_items:
                            yahoo_best_info, has_model_match, is_diff_cat = find_best_matching_yahoo_item(
                                yahoo_items, yahoo_sold or yahoo_upper75, title, detail_hint
                            )

                        if trefac_cheaper_by is not None and trefac_cheaper_by >= MIN_PRICE_DIFF:
                            card_payload = {
                                "title": title,
                                "used_kw": used_yahoo_kw,
                                "buy_price": buy_price,
                                "ref_source": ref_source,
                                "trefac_cheaper_by": trefac_cheaper_by,
                                "yahoo_sold": yahoo_sold,
                                "mercari_sold": mercari_sold,
                                "full_url": full_url,
                                "yahoo_best_info": yahoo_best_info,
                                "yahoo_search_url": yahoo_search_url,
                                "mercari_url": mercari_url,
                                "image_url": image_url,
                                "has_model_match": has_model_match,
                                "is_diff_cat": is_diff_cat,
                            }
                            profit_candidates.append((trefac_cheaper_by, card_payload))
                            newly_notified_urls.add(full_url)
                            print(
                                f"   -> ★ 2,000円以上利益候補をキャッチ！ "
                                f"({len(profit_candidates)}/{MIN_PROFIT_ITEMS_FOUND}件, 差額:{diff_display})"
                            )
        finally:
            browser.close()

    profit_candidates.sort(key=lambda x: x[0], reverse=True)
    hits = [format_discord_card(**payload) for _, payload in profit_candidates[:MAX_NOTIFY_ITEMS]]

    if newly_checked_pages:
        checked_pages.update(newly_checked_pages)
        save_checked_pages(checked_pages)

    if newly_checked_urls:
        checked_urls.update(newly_checked_urls)
        save_url_set(checked_urls, CHECKED_URLS_FILE, cap=15000)

    print(
        f"集計完了: 新規相場調査={new_checked_count}件 / 既知商品スキップ={skipped_known_url_count}件 / "
        f"既知ページスキップ={skipped_known_page_count}件 / 10,000円超除外={over_budget_count}件 / "
        f"抽出対象外={skipped_parse_count}件 / 2000円以上発見={len(profit_candidates)}件 / "
        f"通知送信数={len(hits)}件 / 目標達成={is_goal_reached(new_checked_count, len(profit_candidates))}"
    )

    if hits:
        send_discord_hits(hits)
        notified_urls.update(newly_notified_urls)
        save_url_set(notified_urls, NOTIFIED_CACHE_FILE, cap=15000)


if __name__ == "__main__":
    main()
