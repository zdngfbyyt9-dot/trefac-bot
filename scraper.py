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
# 探索・達成条件・通知のパラメータ設定（10件安定確保・精度重視）
# ==============================================================================
MAX_BUY_PRICE = 10000               # トレファク仕入値の上限（10,000円以下）
TARGET_PROFIT_DIFF = 5000           # 強調タグを出す目標差額（5,000円以上）
MIN_PRICE_DIFF = 2000               # 利益候補とする最低差額（2,000円以上）

MIN_NEW_ITEMS_TO_CHECK = 180        # 新しく調査する商品の目標数（180個以上）
MIN_PROFIT_ITEMS_FOUND = 10         # 2,000円以上利益候補の目標発見数（10個以上）

INITIAL_MAX_PAGE = 300              # 最初の探索ページ上限
PAGE_EXPAND_STEP = 150              # ページが尽きたときに増やすページ数
MAX_EXPANDED_PAGE = 1200            # 探索ページ上限の最大値
MAX_CONSECUTIVE_ZERO_PAGES = 160    # 連続で新規調査0件のページが続いたら打ち切る閾値
MAX_EMPTY_ROUNDS_RESET = 2          # リセット許容回数
SLEEP_SEC = 0.25                    # リクエスト間の待機秒数
MAX_NOTIFY_ITEMS = 15               # Discordに送る最大件数（10件以上しっかり送る）

REQUIRE_TRUE_MODEL_OR_CODE = True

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
    "状態", "美品", "中古", "未使用", "新品", "送料無料", "即購入", "人気", "定番",
    "タグ表記", "税込", "税抜", "円", "cm", "mm", "kg", "号", "ファッション小物",
    "ログイン", "ログアウト", "新規会員登録", "会員登録", "マイページ",
    "カート", "お気に入り", "店舗検索", "検索", "メニュー", "利用規約",
    "プライバシーポリシー", "ヘルプ", "ガイド", "トレファク", "トレジャーファクトリー",
    "ブラック", "ホワイト", "ネイビー", "グレー", "ベージュ", "ブラウン",
    "レッド", "ブルー", "グリーン", "イエロー", "ピンク", "パープル",
    "オレンジ", "ゴールド", "シルバー", "カーキ", "アイボリー", "チャコール",
    "コットン", "綿", "ウール", "毛", "ポリエステル", "ナイロン", "レーヨン",
    "リネン", "麻", "シルク", "絹", "レザー", "本革", "合皮", "スエード",
    "カシミヤ", "アクリル", "ポリウレタン", "キュプラ", "キャンバス",
    "ランク", "程度", "使用感", "汚れ", "傷", "ダメージ", "付属品", "なし", "あり",
    "長袖", "半袖", "無地", "総柄", "チェック", "ストライプ", "ボーダー", "花柄",
    "ショート", "ロング", "ミドル", "オーバーサイズ", "ワイド", "スリム", "ストレート",
    "store", "item", "goods", "detail", "info", "spec", "html", "http", "https",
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


def load_url_set(filepath: str, cap: int = 20000) -> set:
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


def save_url_set(url_set: set, filepath: str, cap: int = 20000) -> None:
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


def get_next_unchecked_pages(checked_pages: set, current_max_page: int, reset_count: int) -> tuple:
    all_pages = list(range(1, current_max_page + 1))
    unchecked = [p for p in all_pages if p not in checked_pages]

    if unchecked:
        random.shuffle(unchecked)
        return unchecked, current_max_page, reset_count

    if current_max_page < MAX_EXPANDED_PAGE:
        next_max = min(MAX_EXPANDED_PAGE, current_max_page + PAGE_EXPAND_STEP)
        print(f"1〜{current_max_page}ページを巡回済みのため、探索上限を{next_max}ページへ拡張します")
        expanded = [p for p in range(current_max_page + 1, next_max + 1) if p not in checked_pages]
        random.shuffle(expanded)
        return expanded, next_max, reset_count

    if reset_count < MAX_EMPTY_ROUNDS_RESET:
        reset_count += 1
        print(f"全ページ巡回済みのため、ページ履歴をリセットして再探索します（{reset_count}/{MAX_EMPTY_ROUNDS_RESET}）")
        checked_pages.clear()
        fresh = list(range(1, INITIAL_MAX_PAGE + 1))
        random.shuffle(fresh)
        return fresh, INITIAL_MAX_PAGE, reset_count

    print("探索上限・リセット上限に達したためループを終了します")
    return [], current_max_page, reset_count


def build_page_url(base_url: str, page_num: int) -> str:
    if page_num <= 1:
        return base_url
    parsed = urllib.parse.urlparse(base_url)
    query = urllib.parse.parse_qs(parsed.query)
    query["page"] = [str(page_num)]
    new_query = urllib.parse.urlencode(query, doseq=True)
    return urllib.parse.unquote(urllib.parse.urlunparse(parsed._replace(query=new_query)))


# ==============================================================================
# テキスト整形・ジャンル/ブランド/モデル/商品コード抽出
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
    return kw[:45]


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
        if re.fullmatch(r"\d{7,}", low):
            continue
        if low not in tokens:
            tokens.append(low)
    return tokens


def extract_product_codes(text: str) -> list:
    src = text or ""
    matches = re.findall(r"\b[A-Za-z]{1,6}[-_ ]?\d{2,6}[A-Za-z0-9\-]*\b", src)
    codes = []
    for m in matches:
        c = m.strip(" -_").lower()
        if len(c) < 4 or UI_PHRASE_PATTERN.search(c):
            continue
        if re.fullmatch(r"(?:19|20)\d{2}(?:ss|aw|fw)?", c):
            continue
        if c not in codes:
            codes.append(c)
    return codes[:5]


def extract_brand_and_model(source_title: str, detail_text: str = "") -> tuple:
    """ブランド語・固有モデル名・型番コードを厳密に分離"""
    title_tokens = tokenize_clean(source_title, exclude_category_words=True)
    detail_tokens = tokenize_clean(detail_text, exclude_category_words=True)

    # 2語以上の英単語ブランド（例: ralph lauren, giuseppe zanotti, new balance）を考慮
    if len(title_tokens) >= 2 and re.fullmatch(r"[a-z]{2,}", title_tokens[0]) and re.fullmatch(r"[a-z]{2,}", title_tokens[1]):
        two_word_brand = f"{title_tokens[0]} {title_tokens[1]}"
        brand_token = two_word_brand
        model_tokens = [t for t in title_tokens[2:] if len(t) >= 2]
    else:
        brand_token = title_tokens[0] if title_tokens else ""
        model_tokens = [t for t in title_tokens[1:] if t != brand_token and len(t) >= 2]

    codes = extract_product_codes(f"{source_title} {detail_text}")

    for dt in detail_tokens:
        if dt != brand_token and dt not in brand_token.split() and dt not in model_tokens and len(dt) >= 3 and len(model_tokens) < 6:
            model_tokens.append(dt)

    return brand_token, model_tokens[:6], codes


def build_strict_search_keyword(base_title: str, detail_hint: str = "") -> str:
    """ブランドだけでなく、型番・固有モデル名・ジャンル語を必ず混ぜた検索語を作る"""
    brand, models, codes = extract_brand_and_model(base_title, detail_hint)
    cat = detect_category_group(f"{base_title} {detail_hint}")
    cat_word = CATEGORY_GROUPS[cat][0] if cat and CATEGORY_GROUPS.get(cat) else ""

    parts = []
    if brand:
        parts.append(brand)

    for c in codes[:1]:
        if c.lower() not in " ".join(parts).lower():
            parts.append(c)

    for m in models[:2]:
        if m.lower() not in " ".join(parts).lower():
            parts.append(m)
            if len(parts) >= 3:
                break

    if cat_word and cat_word.lower() not in " ".join(parts).lower():
        parts.append(cat_word)

    kw = " ".join(parts).strip()
    if not kw:
        kw = clean_search_keyword(base_title)
    return clean_search_keyword(kw)[:45]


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

            for el in soup.select("h1, h2, .item_name, .goods_name, .detail_title, .model_num, .item_code, .item_spec, .item_info, table"):
                txt = " ".join(el.get_text(" ").split())
                txt = UI_PHRASE_PATTERN.sub(" ", txt).strip()
                if 2 <= len(txt) <= 180 and txt not in hints:
                    hints.append(txt)

            full_clean = " ".join(soup.get_text(" ").split())
            for code in extract_product_codes(full_clean):
                if code not in hints:
                    hints.append(code)
    except Exception as e:
        print(f"   -> 詳細ページ取得エラー ({item_page_url}): {e}")

    return image_url, " ".join(hints[:10])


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


def evaluate_item_match(text_lower: str, source_cat: str, brand: str, model_tokens: list, codes: list) -> dict:
    """型番コード一致またはブランド一致＋固有モデル名一致を厳密に判定"""
    cand_cat = detect_category_group(text_lower)
    cat_match = bool(source_cat and cand_cat and source_cat == cand_cat)
    cat_mismatch = bool(source_cat and cand_cat and source_cat != cand_cat)

    brand_match = bool(brand and len(brand) >= 2 and brand.lower() in text_lower)
    matched_codes = [c for c in codes if len(c) >= 4 and c.lower() in text_lower]
    matched_models = [m for m in model_tokens if len(m) >= 3 and m.lower() in text_lower]

    has_code_match = len(matched_codes) >= 1
    has_model_match = bool(brand_match and len(matched_models) >= 1)

    is_true_model_match = bool(
        not cat_mismatch
        and (cat_match or not source_cat)
        and (has_code_match or has_model_match)
    )

    score = 0
    if cat_mismatch:
        score += 2000
    elif cat_match:
        score -= 300
    else:
        score += 300

    if brand_match:
        score -= 300
    else:
        score += 300

    score -= 600 * len(matched_codes)
    score -= 350 * len(matched_models)

    return {
        "cand_cat": cand_cat,
        "cat_match": cat_match,
        "cat_mismatch": cat_mismatch,
        "brand_match": brand_match,
        "matched_codes": matched_codes,
        "matched_models": matched_models,
        "is_true_model_match": is_true_model_match,
        "score": score,
    }


def calc_strict_median(yahoo_items: list, fallback_prices: list, source_title: str, detail_hint: str = "") -> tuple:
    if not yahoo_items:
        return 0, "候補なし"

    brand, model_tokens, codes = extract_brand_and_model(source_title, detail_hint)
    source_cat = detect_category_group(f"{source_title} {detail_hint}")

    true_model_prices = []
    brand_cat_prices = []

    for price, _, text_lower in yahoo_items:
        ev = evaluate_item_match(text_lower, source_cat, brand, model_tokens, codes)
        if ev["cat_mismatch"]:
            continue
        if ev["is_true_model_match"]:
            true_model_prices.append(price)
        elif ev["brand_match"] and (ev["cat_match"] or not source_cat):
            brand_cat_prices.append(price)

    if len(true_model_prices) >= 2:
        return calc_trimmed_median(true_model_prices), f"モデル/型番一致({len(true_model_prices)}件)"
    if true_model_prices:
        return calc_trimmed_median(true_model_prices), f"モデル/型番一致少({len(true_model_prices)}件)"
    if brand_cat_prices:
        return calc_trimmed_median(brand_cat_prices), f"ブランド+ジャンルのみ({len(brand_cat_prices)}件)"
    return 0, "一致相場なし"


def find_best_matching_yahoo_item(yahoo_items: list, target_median: int, source_title: str, detail_hint: str = "") -> tuple:
    if not yahoo_items:
        return "", False, False

    brand, model_tokens, codes = extract_brand_and_model(source_title, detail_hint)
    source_cat = detect_category_group(f"{source_title} {detail_hint}")

    best_entry = None
    for price, url, text_lower in yahoo_items:
        ev = evaluate_item_match(text_lower, source_cat, brand, model_tokens, codes)
        price_diff = abs(price - target_median) if target_median > 0 else 0
        key = (ev["score"], price_diff)
        if best_entry is None or key < best_entry[0]:
            best_entry = (key, price, url, ev)

    _, best_price, best_url, ev = best_entry
    is_true_match = ev["is_true_model_match"]
    is_diff_cat = ev["cat_mismatch"]

    detail_parts = []
    if ev["cat_match"]:
        detail_parts.append(f"ジャンル:{source_cat}")
    if ev["brand_match"] and brand:
        detail_parts.append(f"ブランド:{brand}")
    if ev["matched_codes"]:
        detail_parts.append(f"型番:{','.join(ev['matched_codes'][:2])}")
    if ev["matched_models"]:
        detail_parts.append(f"モデル:{','.join(ev['matched_models'][:2])}")

    if is_true_match:
        match_tag = f"✅モデル/型番一致({' / '.join(detail_parts)})"
    elif is_diff_cat:
        match_tag = f"❌別ジャンル({source_cat or '不明'} vs {ev['cand_cat'] or '不明'})"
    else:
        match_tag = "⚠️ブランド/ジャンルのみ(モデル不一致)"

    formatted = f"{best_url} （{best_price:,}円 / {match_tag}）"
    return formatted, is_true_match, is_diff_cat


def extract_mercari_prices_from_page(page) -> list:
    prices = []
    try:
        page.wait_for_selector('a[href*="/item/"], [data-testid="item-cell"]', timeout=5000)
        page.wait_for_timeout(1000)
    except Exception:
        pass

    blocks = page.evaluate("""() => {
        const els = Array.from(document.querySelectorAll('li[data-testid="item-cell"], a[href*="/item/"], [data-testid="search-result"] a'));
        const texts = els.slice(0, 80).map(el => el.innerText || '');
        if (texts.length > 0) return texts;
        return [document.body ? document.body.innerText : ''];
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
    strict_kw = build_strict_search_keyword(base_title, detail_hint)
    base_kw = clean_search_keyword(base_title)

    try:
        used_kw = strict_kw or base_kw
        status, yahoo_items, fallback_prices = fetch_yahoo_raw(used_kw)

        if status != 200 or (status == 200 and len(yahoo_items) < 2 and base_kw and base_kw != used_kw):
            time.sleep(SLEEP_SEC)
            b_status, b_items, b_fallback = fetch_yahoo_raw(base_kw)
            if b_status == 200 and len(b_items) > len(yahoo_items):
                used_kw = base_kw
                status, yahoo_items, fallback_prices = b_status, b_items, b_fallback

        if status != 200:
            print(f"   -> yahoo_fleamarket(sold) kw='{used_kw}' status={status}, hits=0, trimmed_med=0")
            return 0, 0, "", False, False, [], used_kw

        med, basis_label = calc_strict_median(
            yahoo_items, fallback_prices, base_title, detail_hint
        )
        all_prices = [p for p, _, _ in yahoo_items] if yahoo_items else fallback_prices
        upper_price = calc_upper_band_price(all_prices)

        best_info, has_true_match, is_diff_cat = find_best_matching_yahoo_item(
            yahoo_items, med, base_title, detail_hint
        )
        total_hits = len(yahoo_items) if yahoo_items else len(fallback_prices)
        print(
            f"   -> yahoo_fleamarket(sold) kw='{used_kw}' status={status}, "
            f"hits={total_hits}, trimmed_med={med}, upper75={upper_price} [{basis_label}]"
        )
        return med, upper_price, best_info, has_true_match, is_diff_cat, yahoo_items, used_kw
    except Exception as e:
        print(f"   -> yahoo_fleamarket(sold) error: {e}")
        return 0, 0, "", False, False, [], base_kw


def get_mercari_sold_price_playwright(mercari_page, keyword: str) -> int:
    url = build_mercari_search_url(keyword)
    if not url or mercari_page is None:
        print("   -> mercari(sold) status=skip, hits=0, trimmed_med=0")
        return 0
    try:
        resp = mercari_page.goto(url, wait_until="networkidle", timeout=18000)
        status = resp.status if resp else 0
        mercari_page.wait_for_timeout(800)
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

        title = before_price[:50]
        if not title and img_alt:
            title = UI_PHRASE_PATTERN.sub(" ", img_alt).strip()[:50]
        if not title:
            slug = full_url.rstrip("/").split("/")[-1]
            if slug and not re.fullmatch(r"[A-Za-z0-9]+", slug):
                title = urllib.parse.unquote(slug)[:50]

        if title:
            return val, title

    return None, ""


def build_dedup_product_key(title: str, detail_hint: str = "") -> str:
    brand, models, codes = extract_brand_and_model(title, detail_hint)
    cat = detect_category_group(f"{title} {detail_hint}")
    if codes:
        return f"{brand}|{codes[0]}"
    if brand and models:
        return f"{brand}|{models[0]}|{cat}"
    cleaned = re.sub(r"[\s　\-_/・]+", "", clean_search_keyword(title)).lower()
    return cleaned


def compute_best_price_diff(buy_price: int, mercari_sold: int, yahoo_sold: int) -> tuple:
    med_options = []
    if mercari_sold > 0:
        med_options.append(("メルカリ(売切)", mercari_sold, mercari_sold - buy_price))
    if yahoo_sold > 0:
        med_options.append(("Yahoo!フリマ(売切)", yahoo_sold, yahoo_sold - buy_price))

    if med_options:
        best_med = max(med_options, key=lambda x: x[2])
        return best_med[0], best_med[1], best_med[2]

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
    has_true_match: bool,
    is_diff_cat: bool,
) -> str:
    if has_true_match and not is_diff_cat:
        badge = "🟢 モデル/型番一致"
    elif is_diff_cat:
        badge = "🔴 別ジャンル"
    else:
        badge = "🟡 ブランド/ジャンルのみ"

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
        f"📊 相場目安: Yahoo {yahoo_sold:,}円 / メルカリ {mercari_sold:,}円（検索語: {used_kw}）",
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
# 完了判定
# ==============================================================================
def is_goal_reached(new_checked_count: int, profit_2000_plus_count: int) -> bool:
    return (
        new_checked_count >= MIN_NEW_ITEMS_TO_CHECK
        and profit_2000_plus_count >= MIN_PROFIT_ITEMS_FOUND
    )


def main() -> None:
    notified_urls = load_url_set(NOTIFIED_CACHE_FILE, cap=20000)
    checked_urls = load_url_set(CHECKED_URLS_FILE, cap=20000)
    checked_pages = load_checked_pages()

    print(
        f"通知済み履歴: {len(notified_urls)}件 / 調査済み履歴: {len(checked_urls)}件 / "
        f"調査済ページ: {len(checked_pages)}ページ"
    )
    print(f"DISCORD_WEBHOOK 設定状態: {'あり' if WEBHOOK_URL.startswith('http') else '未設定/不正'}")
    print(
        f"終了条件: 新規商品 {MIN_NEW_ITEMS_TO_CHECK}件以上調査 かつ "
        f"モデル/型番一致の2,000円以上候補 {MIN_PROFIT_ITEMS_FOUND}件以上発見"
    )

    profit_candidates = []
    seen_product_keys_in_run = set()
    newly_notified_urls = set()
    newly_checked_urls = set()
    newly_checked_pages = set()
    seen_urls = set()

    new_checked_count = 0
    skipped_known_url_count = 0
    skipped_known_page_count = 0
    over_budget_count = 0
    skipped_parse_count = 0
    unmatched_skipped_count = 0
    duplicate_product_skipped_count = 0
    consecutive_zero_new_pages = 0
    stop_due_to_stagnation = False
    current_max_page = max(INITIAL_MAX_PAGE, (max(checked_pages) + PAGE_EXPAND_STEP) if checked_pages else INITIAL_MAX_PAGE)
    current_max_page = min(MAX_EXPANDED_PAGE, current_max_page)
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
            while not is_goal_reached(new_checked_count, len(profit_candidates)) and not stop_due_to_stagnation:
                candidate_pages, current_max_page, reset_count = get_next_unchecked_pages(
                    checked_pages | newly_checked_pages, current_max_page, reset_count
                )
                if not candidate_pages:
                    print("これ以上巡回できる新しいページが見つからないためループを終了します")
                    break

                for page in candidate_pages:
                    if is_goal_reached(new_checked_count, len(profit_candidates)):
                        break

                    if page in checked_pages or page in newly_checked_pages:
                        skipped_known_page_count += 1
                        continue

                    page_url = build_page_url(BASE_TARGET_URL, page)
                    try:
                        res = requests.get(page_url, headers=HEADERS, timeout=12)
                    except Exception as e:
                        print(f"[page {page}] 取得エラー: {e}")
                        newly_checked_pages.add(page)
                        consecutive_zero_new_pages += 1
                        if consecutive_zero_new_pages >= MAX_CONSECUTIVE_ZERO_PAGES:
                            stop_due_to_stagnation = True
                            break
                        continue

                    if res.status_code != 200:
                        print(f"[page {page}] status={res.status_code}（スキップ）")
                        newly_checked_pages.add(page)
                        consecutive_zero_new_pages += 1
                        if consecutive_zero_new_pages >= MAX_CONSECUTIVE_ZERO_PAGES:
                            stop_due_to_stagnation = True
                            break
                        continue

                    newly_checked_pages.add(page)

                    soup = BeautifulSoup(res.text, "html.parser")
                    items = soup.select("a[href*='/store/']")
                    print(
                        f"[page {page}] ページ取得 status=200, リンク数={len(items)}件 | "
                        f"新規調査:{new_checked_count}/{MIN_NEW_ITEMS_TO_CHECK}件 | "
                        f"モデル一致2000円以上:{len(profit_candidates)}/{MIN_PROFIT_ITEMS_FOUND}件"
                    )

                    if not items:
                        consecutive_zero_new_pages += 1
                        if consecutive_zero_new_pages >= MAX_CONSECUTIVE_ZERO_PAGES:
                            print(f"連続{MAX_CONSECUTIVE_ZERO_PAGES}ページで新規調査が増えないため探索を終了します")
                            stop_due_to_stagnation = True
                            break
                        continue

                    page_new_items = 0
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
                        page_new_items += 1
                        newly_checked_urls.add(full_url)

                        image_url, detail_hint = fetch_trefac_detail_info(item, full_url)
                        dedup_key = build_dedup_product_key(title, detail_hint)
                        if dedup_key and dedup_key in seen_product_keys_in_run:
                            duplicate_product_skipped_count += 1
                            continue

                        strict_kw = build_strict_search_keyword(title, detail_hint)
                        base_kw = clean_search_keyword(title)

                        mercari_sold = get_mercari_sold_price_playwright(mercari_page, strict_kw or base_kw)
                        if mercari_sold == 0 and strict_kw and strict_kw != base_kw:
                            time.sleep(SLEEP_SEC)
                            mercari_sold = get_mercari_sold_price_playwright(mercari_page, base_kw)

                        time.sleep(SLEEP_SEC)
                        (
                            yahoo_sold,
                            yahoo_upper75,
                            yahoo_best_info,
                            has_true_match,
                            is_diff_cat,
                            yahoo_items,
                            used_yahoo_kw,
                        ) = get_yahoo_fleamarket_data(title, detail_hint)
                        time.sleep(SLEEP_SEC)

                        yahoo_search_url = build_yahoo_fleamarket_search_url(used_yahoo_kw or base_kw)
                        mercari_url = build_mercari_search_url(strict_kw or base_kw)

                        ref_source, ref_price, trefac_cheaper_by = compute_best_price_diff(
                            buy_price, mercari_sold, yahoo_sold
                        )

                        diff_display = format_diff_str(trefac_cheaper_by) if trefac_cheaper_by is not None else "なし"
                        print(
                            f"[新規#{new_checked_count}] (p.{page}) {title} (kw='{used_yahoo_kw}') | "
                            f"トレファク:{buy_price}円 | メルカリ売切:{mercari_sold}円 | "
                            f"Yahoo売切:{yahoo_sold}円 | 基準:{ref_source}({ref_price}円) | "
                            f"差額:{diff_display} | モデル一致:{has_true_match} | {full_url}"
                        )

                        if detail_hint and yahoo_items:
                            yahoo_best_info, has_true_match, is_diff_cat = find_best_matching_yahoo_item(
                                yahoo_items, yahoo_sold, title, detail_hint
                            )

                        if REQUIRE_TRUE_MODEL_OR_CODE and (is_diff_cat or not has_true_match):
                            unmatched_skipped_count += 1
                            continue

                        if trefac_cheaper_by is not None and trefac_cheaper_by >= MIN_PRICE_DIFF:
                            if dedup_key:
                                seen_product_keys_in_run.add(dedup_key)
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
                                "has_true_match": has_true_match,
                                "is_diff_cat": is_diff_cat,
                            }
                            profit_candidates.append((trefac_cheaper_by, card_payload))
                            newly_notified_urls.add(full_url)
                            print(
                                f"   -> ★ モデル/型番一致＆2,000円以上候補をキャッチ！ "
                                f"({len(profit_candidates)}/{MIN_PROFIT_ITEMS_FOUND}件, 差額:{diff_display})"
                            )

                    if page_new_items > 0:
                        consecutive_zero_new_pages = 0
                    else:
                        consecutive_zero_new_pages += 1
                        if consecutive_zero_new_pages >= MAX_CONSECUTIVE_ZERO_PAGES:
                            print(f"連続{MAX_CONSECUTIVE_ZERO_PAGES}ページで新規調査が増えないため探索を終了します")
                            stop_due_to_stagnation = True
                            break
        finally:
            browser.close()

    profit_candidates.sort(key=lambda x: x[0], reverse=True)
    hits = [format_discord_card(**payload) for _, payload in profit_candidates[:MAX_NOTIFY_ITEMS]]

    if newly_checked_pages:
        checked_pages.update(newly_checked_pages)
        save_checked_pages(checked_pages)

    if newly_checked_urls:
        checked_urls.update(newly_checked_urls)
        save_url_set(checked_urls, CHECKED_URLS_FILE, cap=20000)

    print(
        f"集計完了: 新規相場調査={new_checked_count}件 / 既知商品スキップ={skipped_known_url_count}件 / "
        f"既知ページスキップ={skipped_known_page_count}件 / 重複商品除外={duplicate_product_skipped_count}件 / "
        f"10,000円超除外={over_budget_count}件 / 抽出対象外={skipped_parse_count}件 / "
        f"モデル不一致除外={unmatched_skipped_count}件 / 2000円以上発見={len(profit_candidates)}件 / "
        f"通知送信数={len(hits)}件 / 目標達成={is_goal_reached(new_checked_count, len(profit_candidates))}"
    )

    if hits:
        send_discord_hits(hits)
        notified_urls.update(newly_notified_urls)
        save_url_set(notified_urls, NOTIFIED_CACHE_FILE, cap=20000)


if __name__ == "__main__":
    main()
