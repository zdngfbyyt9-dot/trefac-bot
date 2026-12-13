import builtins
import json
import os
import re
import time
import urllib.parse
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

# すべての print をリアルタイム出力（flush=True）にする
_orig_print = builtins.print


def print(*args, **kwargs):
    kwargs.setdefault("flush", True)
    _orig_print(*args, **kwargs)


# ==============================================================================
# 環境変数・ファイルパス設定
# ==============================================================================
WEBHOOK_URL = os.environ.get("DISCORD_WEBHOOK", "")
BASE_TARGET_URL = "https://www.trefac.jp/store/search_result.html?srchword="

NOTIFIED_CACHE_FILE = "notified_urls.json"
CHECKED_URLS_FILE = "checked_urls.json"
CHECKED_PAGES_FILE = "checked_pages.json"

# ==============================================================================
# 探索・達成条件・安全終了ガードのパラメータ設定（5個以上を確実に拾う）
# ==============================================================================
MAX_BUY_PRICE = 10000               # トレファク仕入値の上限（10,000円以下）
TARGET_PROFIT_DIFF = 5000           # 強調タグを出す目標差額（5,000円以上）
MIN_PRICE_DIFF = 2000               # 利益候補とする最低差額（2,000円以上）

MIN_PROFIT_ITEMS_FOUND = 5          # 最低ライン目安（5個以上を狙う）
MAX_NOTIFY_ITEMS = 15               # Discordに送る最大件数（5個以上対応）

MAX_RUN_SECONDS = 540               # 1回の実行上限時間（9分＝540秒）で必ず終了
MAX_NEW_CHECKS_PER_RUN = 240        # 1回の実行で新規調査する上限件数

FRONT_PRIORITY_MAX_PAGE = 150       # まず優先的に巡回する前方ページ上限
INITIAL_MAX_PAGE = 250              # 最初の探索ページ上限
PAGE_EXPAND_STEP = 200              # ページが尽きたときに増やすページ数
MAX_EXPANDED_PAGE = 1200            # 探索ページ上限の最大値
MAX_EMPTY_ROUNDS_RESET = 20         # 5個以上を目指して再探索するリセット上限
SLEEP_SEC = 0.02                    # リクエスト間の待機秒数

# ==============================================================================
# HTTPヘッダ・除外/無視ワード定義（色・サイズは無視、ノイズ/原産国/表ラベル除外）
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
    "accessory": ["イヤリング", "ピアス", "ネックレス", "リング", "指輪", "ブレスレット", "バングル", "ブローチ", "チャーム", "ネクタイ", "蝶ネクタイ"],
}

ALL_CATEGORY_WORDS = {
    w.lower() for words in CATEGORY_GROUPS.values() for w in words
}

IGNORED_ATTR_AND_NOISE_WORDS = {
    # 原産国・製造国表記
    "イタリア製", "日本製", "中国製", "韓国製", "ベトナム製", "アメリカ製", "米国製",
    "フランス製", "スペイン製", "ドイツ製", "インド製", "トルコ製", "タイ製", "台湾製",
    # 詳細表ラベル・UI文言
    "アイテム", "アイテム名", "ブランド名", "性別", "カテゴリ", "送料", "コンディション", "付属品",
    "カラー", "素材", "製造国", "状態", "サイズ", "参考サイズ", "実寸", "全長", "特になし",
    "税込", "税抜", "円", "ポイント", "獲得", "詳細", "カートに入れる",
    # 状態・性別・サイズ（色・サイズは同一商品判定で無視）
    "メンズ", "レディース", "キッズ", "ユニセックス", "中古", "中古品", "美品", "新品", "未使用",
    "xxs", "xs", "s", "m", "l", "xl", "xxl", "free", "f", "sale", "new", "size", "cm", "mm",
    # 色表記（色は無視して同一商品として扱う）
    "ブラック", "ホワイト", "ネイビー", "グレー", "ベージュ", "ブラウン", "レッド", "ブルー",
    "グリーン", "イエロー", "ピンク", "パープル", "オレンジ", "ゴールド", "シルバー",
    "黒", "白", "紺", "灰", "茶", "赤", "青", "緑", "黄", "桃", "紫", "橙", "金", "銀",
    "black", "white", "navy", "gray", "grey", "beige", "brown", "red", "blue",
    "green", "yellow", "pink", "purple", "orange", "gold", "silver",
}

SOLD_OUT_PATTERN = re.compile(
    r"(?:\bSOLD\b|売約済|売り切れ|売切れ|在庫なし|販売終了|SOLD\s*OUT)",
    re.IGNORECASE,
)

UI_PHRASE_PATTERN = re.compile(
    r"(?:ログイン|ログアウト|新規会員登録|会員登録|マイページ|お気に入り|店舗検索|利用規約|トレジャーファクトリー|アイテム説明|ご購入時の注意点|タグ表記サイズ|計測サイズ|カートに入れる)"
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


def normalize_image_key(img_url: str) -> str:
    u = (img_url or "").strip()
    if not u:
        return ""
    parsed = urllib.parse.urlparse(u)
    path = parsed.path.lower().rstrip("/")
    filename = path.split("/")[-1] if "/" in path else path
    if not filename or filename.startswith("noimage") or filename.startswith("blank"):
        return ""
    filename = re.sub(r"_(?:thumb|small|medium|large|\d+x\d+|w\d+)(?=\.[a-z0-9]+$)", "", filename)
    return filename


def load_url_set(filepath: str, cap: int = 30000) -> set:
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


def save_url_set(url_set: set, filepath: str, cap: int = 30000) -> None:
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
    # 1. まずは前方（1〜FRONT_PRIORITY_MAX_PAGE）の未調査ページを優先
    front_unchecked = [p for p in range(1, FRONT_PRIORITY_MAX_PAGE + 1) if p not in checked_pages]
    if front_unchecked:
        return front_unchecked, max(current_max_page, INITIAL_MAX_PAGE), reset_count, False

    # 2. 現在の探索上限内の未調査ページ
    unchecked = [p for p in range(1, current_max_page + 1) if p not in checked_pages]
    if unchecked:
        return unchecked, current_max_page, reset_count, False

    # 3. 探索上限を拡張
    if current_max_page < MAX_EXPANDED_PAGE:
        next_max = min(MAX_EXPANDED_PAGE, current_max_page + PAGE_EXPAND_STEP)
        print(f"1〜{current_max_page}ページを巡回済みのため、探索上限を{next_max}ページへ拡張します")
        expanded = [p for p in range(current_max_page + 1, next_max + 1) if p not in checked_pages]
        if expanded:
            return expanded, next_max, reset_count, False

    # 4. 5個以上を目指してページ履歴をリセットし、1ページ目から再探索
    if reset_count < MAX_EMPTY_ROUNDS_RESET:
        reset_count += 1
        print(f"5個以上を目指してページ履歴をリセットし、1ページ目から再探索します（{reset_count}/{MAX_EMPTY_ROUNDS_RESET}）")
        fresh = list(range(1, INITIAL_MAX_PAGE + 1))
        return fresh, INITIAL_MAX_PAGE, reset_count, True

    print("リセット上限に達したためループを終了します")
    return [], current_max_page, reset_count, False


def build_page_url(base_url: str, page_num: int) -> str:
    if page_num <= 1:
        return base_url
    parsed = urllib.parse.urlparse(base_url)
    query = urllib.parse.parse_qs(parsed.query)
    query["page"] = [str(page_num)]
    new_query = urllib.parse.urlencode(query, doseq=True)
    return urllib.parse.unquote(urllib.parse.urlunparse(parsed._replace(query=new_query)))


# ==============================================================================
# テキスト整形・同一商品抽出（色・サイズは無視、ブランド語をモデル語に混ぜない）
# ==============================================================================
def strip_color_size_and_noise(text: str) -> str:
    s = UI_PHRASE_PATTERN.sub(" ", text or "")
    s = re.sub(r"\(\s*[WL]?\d{1,3}(?:\.\d)?\s*\)", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\b[WL]\d{1,3}\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"\b\d{2,3}(?:\.\d)?\s*(?:cm|mm)\b", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"(?:^|\s)\.\d+(?:\s*cm)?(?=\s|$)", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"サイズ\s*[:：]?\s*(?:SIZE\s*)?[A-Za-z0-9.\-/]*", " ", s, flags=re.IGNORECASE)
    s = re.sub(r"カラー\s*[:：]?\s*[^\s/]+", " ", s, flags=re.IGNORECASE)

    for w in IGNORED_ATTR_AND_NOISE_WORDS:
        if re.fullmatch(r"[A-Za-z]+", w):
            s = re.sub(rf"\b{re.escape(w)}\b", " ", s, flags=re.IGNORECASE)
        else:
            s = s.replace(w, " ")

    s = re.sub(r"[¥￥:：]", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" .:-")
    return s


def clean_search_keyword(title: str) -> str:
    kw = strip_color_size_and_noise(title or "")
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


def tokenize_item_tokens(text: str) -> list:
    cleaned = strip_color_size_and_noise(text or "")
    raw_tokens = re.findall(r"[A-Za-z0-9.\-_]{2,}|[一-龠々ぁ-んァ-ヶー]{2,}", cleaned)
    tokens = []
    ignored_low = {w.lower() for w in IGNORED_ATTR_AND_NOISE_WORDS}
    for t in raw_tokens:
        low = t.strip(".").lower()
        if len(low) < 2 or low in ignored_low or low in ALL_CATEGORY_WORDS:
            continue
        if re.fullmatch(r"[wl]?\d{1,3}(?:\.\d)?", low):
            continue
        if re.fullmatch(r"\d+(?:cm|mm|g|kg|ml|l|号)?", low):
            continue
        if re.fullmatch(r"\d{7,}", low):
            continue
        if low not in tokens:
            tokens.append(low)
    return tokens


def extract_product_codes(text: str) -> list:
    src = strip_color_size_and_noise(text or "")
    matches = re.findall(r"\b[A-Za-z]{1,6}[-_ ]?\d{2,6}[A-Za-z0-9\-]*\b", src)
    codes = []
    for m in matches:
        c = m.strip(" -_").lower()
        if re.fullmatch(r"[wl]\d{1,3}", c):
            continue
        if re.fullmatch(r"\d{1,4}", c):
            continue
        if len(c) < 4:
            continue
        if re.fullmatch(r"(?:19|20)\d{2}(?:ss|aw|fw)?", c):
            continue
        if c not in codes:
            codes.append(c)
    return codes[:5]


def extract_brand_and_model_tokens(source_title: str, detail_hint: str = "") -> tuple:
    title_toks = tokenize_item_tokens(source_title)
    detail_toks = tokenize_item_tokens(detail_hint)

    brand_parts = []
    if len(title_toks) >= 3 and re.fullmatch(r"[a-z]{2,}", title_toks[0]) and title_toks[1] in {"des", "de", "la", "du", "and", "&"} and re.fullmatch(r"[a-z]{2,}", title_toks[2]):
        brand = f"{title_toks[0]} {title_toks[1]} {title_toks[2]}"
        brand_parts = [title_toks[0], title_toks[1], title_toks[2]]
        model_tokens = [t for t in title_toks[3:] if len(t) >= 2 and t not in brand_parts]
    elif len(title_toks) >= 2 and re.fullmatch(r"[a-z]{2,}", title_toks[0]) and re.fullmatch(r"[a-z]{2,}", title_toks[1]):
        brand = f"{title_toks[0]} {title_toks[1]}"
        brand_parts = [title_toks[0], title_toks[1]]
        model_tokens = [t for t in title_toks[2:] if len(t) >= 2 and t not in brand_parts]
    else:
        brand = title_toks[0] if title_toks else ""
        brand_parts = [brand] if brand else []
        model_tokens = [t for t in title_toks[1:] if len(t) >= 2 and t not in brand_parts]

    for dt in detail_toks:
        if dt not in brand_parts and dt not in model_tokens and len(dt) >= 2 and len(model_tokens) < 6:
            model_tokens.append(dt)

    return brand, model_tokens[:6]


def build_search_keyword(base_title: str, detail_hint: str = "") -> str:
    codes = extract_product_codes(f"{base_title} {detail_hint}")
    brand, model_tokens = extract_brand_and_model_tokens(base_title, detail_hint)

    parts = []
    if brand:
        parts.append(brand)

    if codes:
        parts.append(codes[0])
        kw = clean_search_keyword(" ".join(parts))
        return kw[:45] if kw else clean_search_keyword(base_title)[:45]

    cat = detect_category_group(f"{base_title} {detail_hint}")
    cat_word = CATEGORY_GROUPS[cat][0] if cat and CATEGORY_GROUPS.get(cat) else ""

    for m in model_tokens[:2]:
        if m.lower() not in " ".join(parts).lower():
            parts.append(m)
            if len(parts) >= 3:
                break
    if cat_word and cat_word.lower() not in " ".join(parts).lower() and len(parts) < 4:
        parts.append(cat_word)

    kw = clean_search_keyword(" ".join(parts))
    if not kw:
        kw = clean_search_keyword(base_title)
    return kw[:45]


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
# トレファク商品詳細・売り切れ判定・相場取得
# ==============================================================================
def is_trefac_sold_out(text: str, soup=None) -> bool:
    if SOLD_OUT_PATTERN.search(text or ""):
        return True
    if soup is not None:
        if soup.select_one(".soldout, .sold_out, .is-soldout, [class*='soldout'], [class*='sold-out']"):
            return True
    return False


def fetch_trefac_detail_info(item_element, item_page_url: str) -> tuple:
    image_url = ""
    hints = []

    elem_text = " ".join(item_element.get_text(" ").split())
    if is_trefac_sold_out(elem_text):
        return "", "", True

    img = item_element.select_one("img")
    if not img and item_element.parent:
        img = item_element.parent.select_one("img")

    if img:
        src = img.get("data-src") or img.get("src") or ""
        if src and not src.startswith("data:"):
            image_url = src if src.startswith("http") else f"https://www.trefac.jp{src}"

    try:
        res = requests.get(item_page_url, headers=HEADERS, timeout=5)
        if res.status_code == 200:
            soup = BeautifulSoup(res.text, "html.parser")
            for tag in soup.select("header, footer, nav, script, style, noscript"):
                tag.decompose()

            body_text = " ".join(soup.get_text(" ").split())
            if is_trefac_sold_out(body_text, soup):
                return "", "", True

            main_img = soup.select_one(".item_photo img, .goods_photo img, .detail_img img, img[src*='/image/item/']")
            if main_img:
                src = main_img.get("data-src") or main_img.get("src") or ""
                if src and not src.startswith("data:"):
                    image_url = src if src.startswith("http") else f"https://www.trefac.jp{src}"
            elif not image_url:
                og = soup.select_one('meta[property="og:image"]')
                if og and og.get("content"):
                    image_url = og["content"]

            for el in soup.select("h1, h2, .item_name, .goods_name, .detail_title, .model_num, .item_code"):
                txt = strip_color_size_and_noise(" ".join(el.get_text(" ").split()))
                if 2 <= len(txt) <= 120 and txt not in hints:
                    hints.append(txt)

            for code in extract_product_codes(body_text):
                if code not in hints:
                    hints.append(code)
    except Exception as e:
        print(f"   -> 詳細ページ取得エラー ({item_page_url}): {e}")

    return image_url, " ".join(hints[:10]), False


def extract_yahoo_items_from_html(html_text: str) -> list:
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
            img = a.select_one("img") or (a.parent.select_one("img") if a.parent else None)
            img_src = (img.get("data-src") or img.get("src") or "") if img else ""
            img_key = normalize_image_key(img_src)
            seen_urls.add(full_url)
            items.append((val, full_url, text.lower(), img_key))

    return items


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


def evaluate_same_item_match(
    text_lower: str,
    img_key: str,
    source_cat: str,
    brand: str,
    model_tokens: list,
    codes: list,
    source_img_key: str,
) -> dict:
    cand_cat = detect_category_group(text_lower)
    cat_mismatch = bool(source_cat and cand_cat and source_cat != cand_cat)
    cat_match = bool(source_cat and cand_cat and source_cat == cand_cat)

    matched_codes = [c for c in codes if len(c) >= 4 and c.lower() in text_lower]
    brand_match = bool(brand and len(brand) >= 2 and brand.lower() in text_lower)
    matched_models = [m for m in model_tokens if len(m) >= 2 and m.lower() in text_lower]

    code_match = bool(not cat_mismatch and len(matched_codes) >= 1)
    image_match = bool(not cat_mismatch and source_img_key and img_key and source_img_key == img_key)
    model_match = bool(not cat_mismatch and brand_match and (cat_match or not source_cat) and len(matched_models) >= 1)
    brand_cat_match = bool(not cat_mismatch and brand_match and cat_match and not model_tokens)

    matched = bool(code_match or image_match or model_match or brand_cat_match)

    if code_match:
        match_type = f"型番一致({','.join(matched_codes[:2])})"
    elif image_match:
        match_type = "同一画像一致"
    elif model_match:
        match_type = f"同一モデル一致({','.join(matched_models[:2])})"
    elif brand_cat_match:
        match_type = f"ブランド+カテゴリ一致({brand}/{cand_cat})"
    else:
        match_type = ""

    return {
        "cand_cat": cand_cat,
        "cat_mismatch": cat_mismatch,
        "matched": matched,
        "match_type": match_type,
    }


def evaluate_yahoo_candidates(yahoo_items: list, source_title: str, detail_hint: str, source_image_url: str) -> tuple:
    codes = extract_product_codes(f"{source_title} {detail_hint}")
    brand, model_tokens = extract_brand_and_model_tokens(source_title, detail_hint)
    source_cat = detect_category_group(f"{source_title} {detail_hint}")
    source_img_key = normalize_image_key(source_image_url)

    matched_prices = []
    best_match = None

    for price, url, text_lower, img_key in yahoo_items:
        ev = evaluate_same_item_match(
            text_lower, img_key, source_cat, brand, model_tokens, codes, source_img_key
        )
        if not ev["matched"]:
            continue
        matched_prices.append(price)
        if best_match is None:
            best_match = (price, url, ev["match_type"])

    if matched_prices:
        med = calc_trimmed_median(matched_prices)
        best_price, best_url, mtype = best_match
        best_info = f"{best_url} （代表候補 {best_price:,}円 / 一致中央値 {med:,}円 / ✅{mtype}）"
        return med, best_info, True, False

    return 0, "", False, False


def extract_mercari_prices_from_page(page) -> list:
    prices = []
    try:
        page.wait_for_selector('a[href*="/item/"], [data-testid="item-cell"]', timeout=1200)
        page.wait_for_timeout(150)
    except Exception:
        pass

    blocks = page.evaluate("""() => {
        const els = Array.from(document.querySelectorAll('li[data-testid="item-cell"], a[href*="/item/"], [data-testid="search-result"] a'));
        const texts = els.slice(0, 60).map(el => el.innerText || '');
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


def get_yahoo_fleamarket_data(base_title: str, detail_hint: str, source_image_url: str) -> tuple:
    kw = build_search_keyword(base_title, detail_hint)
    url = build_yahoo_fleamarket_search_url(kw)
    if not url:
        return 0, "", False, False, kw

    try:
        res = requests.get(url, headers=HEADERS, timeout=5)
        if res.status_code != 200:
            print(f"   -> yahoo_fleamarket(sold) kw='{kw}' status={res.status_code}, hits=0, matched_med=0")
            return 0, "", False, False, kw

        yahoo_items = extract_yahoo_items_from_html(res.text)
        med, best_info, has_match, is_diff_cat = evaluate_yahoo_candidates(
            yahoo_items, base_title, detail_hint, source_image_url
        )
        print(
            f"   -> yahoo_fleamarket(sold) kw='{kw}' status=200, "
            f"hits={len(yahoo_items)}, matched_med={med}, match={has_match}"
        )
        return med, best_info, has_match, is_diff_cat, kw
    except Exception as e:
        print(f"   -> yahoo_fleamarket(sold) error: {e}")
        return 0, "", False, False, kw


def get_mercari_sold_price_playwright(mercari_page, keyword: str) -> int:
    url = build_mercari_search_url(keyword)
    if not url or mercari_page is None:
        print("   -> mercari(sold) status=skip, hits=0, trimmed_med=0")
        return 0
    try:
        resp = mercari_page.goto(url, wait_until="domcontentloaded", timeout=6000)
        status = resp.status if resp else 0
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

    img = item.select_one("img") or (item.parent.select_one("img") if item.parent else None)
    img_alt = (img.get("alt") or "").strip() if img else ""

    for txt in candidates:
        if is_trefac_sold_out(txt):
            return None, ""
        m = re.search(r"(?:¥|￥)?\s*([\d,]{3,6})\s*(?:円|税込)?", txt)
        if not m:
            continue
        val = int(m.group(1).replace(",", ""))
        if not (500 <= val <= 200000):
            continue

        before_price = txt.split(m.group(0))[0].strip()
        before_price = clean_search_keyword(before_price)
        title = before_price[:50] or clean_search_keyword(img_alt)[:50]
        if title:
            return val, title

    return None, ""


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
    return f"+{diff_val:,}円" if diff_val > 0 else f"{diff_val:,}円"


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
    rank: int,
    total: int,
) -> str:
    tag = "🔥 5,000円以上差額！" if trefac_cheaper_by >= TARGET_PROFIT_DIFF else "✨ 2,000円以上利益候補！"
    diff_text = format_diff_str(trefac_cheaper_by)

    lines = [
        f"🚨 トレファク仕入候補 ({rank}/{total})",
        f"{title}  🟢 同一商品一致 {tag}".strip(),
        f"💰 トレファク {buy_price:,}円 → 相場より {diff_text}（基準: {ref_source}）",
        f"📊 一致中央値: Yahoo {yahoo_sold:,}円 / メルカリ {mercari_sold:,}円（検索語: {used_kw}）",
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

    for idx, msg in enumerate(hits[:MAX_NOTIFY_ITEMS], start=1):
        payload_text = (msg or "").strip()[:1800]
        if not payload_text:
            continue
        try:
            res = requests.post(WEBHOOK_URL, json={"content": payload_text}, timeout=10)
            print(f"Discord通知 [{idx}] status={res.status_code}")
            if res.status_code >= 400:
                print(f"Discord通知エラー本文: {res.text[:300]}")
            time.sleep(0.2)
        except Exception as e:
            print(f"Discord通知送信例外: {e}")


# ==============================================================================
# 完了判定（5個以上を拾う・時間/新規調査数の安全上限で必ず終了）
# ==============================================================================
def should_stop_run(start_time: float, new_checked_count: int) -> tuple:
    elapsed = time.monotonic() - start_time
    if elapsed >= MAX_RUN_SECONDS:
        return True, f"実行上限時間({MAX_RUN_SECONDS}秒)に到達"
    if new_checked_count >= MAX_NEW_CHECKS_PER_RUN:
        return True, f"新規調査上限({MAX_NEW_CHECKS_PER_RUN}件)に到達"
    return False, ""


def main() -> None:
    start_time = time.monotonic()
    notified_urls = load_url_set(NOTIFIED_CACHE_FILE, cap=30000)
    checked_urls = load_url_set(CHECKED_URLS_FILE, cap=30000)
    checked_pages = load_checked_pages()

    print(
        f"通知済み履歴: {len(notified_urls)}件 / 調査済み履歴: {len(checked_urls)}件 / "
        f"調査済ページ: {len(checked_pages)}ページ"
    )
    print(f"DISCORD_WEBHOOK 設定状態: {'あり' if WEBHOOK_URL.startswith('http') else '未設定/不正'}")
    print(
        f"条件: 仕入{MAX_BUY_PRICE:,}円以下・差額{MIN_PRICE_DIFF:,}円以上・未調査URL・色/サイズ無視・"
        f"{MIN_PROFIT_ITEMS_FOUND}個以上を収集（最大{MAX_RUN_SECONDS}秒/新規{MAX_NEW_CHECKS_PER_RUN}件で終了）"
    )

    profit_candidates = []
    newly_notified_urls = set()
    newly_checked_urls = set()
    newly_checked_pages = set()
    seen_urls = set()

    new_checked_count = 0
    over_budget_count = 0
    sold_skipped_count = 0
    unmatched_skipped_count = 0
    current_max_page = min(MAX_EXPANDED_PAGE, INITIAL_MAX_PAGE)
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
            while True:
                stop_now, stop_reason = should_stop_run(start_time, new_checked_count)
                if stop_now:
                    print(f"{stop_reason}したため探索を終了します")
                    break

                candidate_pages, current_max_page, reset_count, did_reset = get_next_unchecked_pages(
                    checked_pages | newly_checked_pages, current_max_page, reset_count
                )
                if did_reset:
                    checked_pages.clear()
                    newly_checked_pages.clear()

                if not candidate_pages:
                    break

                for page in candidate_pages:
                    stop_now, stop_reason = should_stop_run(start_time, new_checked_count)
                    if stop_now:
                        print(f"{stop_reason}したため探索を終了します")
                        break

                    if page in checked_pages or page in newly_checked_pages:
                        continue

                    page_url = build_page_url(BASE_TARGET_URL, page)
                    try:
                        res = requests.get(page_url, headers=HEADERS, timeout=5)
                    except Exception as e:
                        print(f"[page {page}] 取得エラー: {e}")
                        newly_checked_pages.add(page)
                        continue

                    if res.status_code != 200:
                        newly_checked_pages.add(page)
                        continue

                    newly_checked_pages.add(page)
                    soup = BeautifulSoup(res.text, "html.parser")
                    items = soup.select("a[href*='/store/']")
                    print(
                        f"[page {page}] status=200, リンク={len(items)}件 | "
                        f"発見:{len(profit_candidates)}件（目標:{MIN_PROFIT_ITEMS_FOUND}件以上）"
                    )

                    if not items:
                        continue

                    for item in items:
                        stop_now, stop_reason = should_stop_run(start_time, new_checked_count)
                        if stop_now:
                            print(f"{stop_reason}したため探索を終了します")
                            break

                        href = item.get("href", "")
                        raw_url = href if href.startswith("http") else f"https://www.trefac.jp{href}"
                        full_url = normalize_item_url(raw_url)
                        if not href or not full_url or full_url in seen_urls:
                            continue

                        seen_urls.add(full_url)

                        if "step=" in full_url or "shop=" in full_url or "/search" in full_url:
                            continue

                        if full_url in checked_urls or full_url in notified_urls:
                            continue

                        buy_price, title = extract_price_and_title(item, full_url)
                        if not buy_price or not title:
                            continue

                        if buy_price > MAX_BUY_PRICE:
                            over_budget_count += 1
                            continue

                        new_checked_count += 1
                        newly_checked_urls.add(full_url)
                        print(f"   -> 新規調査 [{new_checked_count}] {title} ({buy_price:,}円) {full_url}")

                        image_url, detail_hint, sold_out = fetch_trefac_detail_info(item, full_url)
                        if sold_out:
                            sold_skipped_count += 1
                            print("   -> 売切のため除外")
                            continue

                        yahoo_sold, yahoo_best_info, has_match, is_diff_cat, used_kw = get_yahoo_fleamarket_data(
                            title, detail_hint, image_url
                        )
                        time.sleep(SLEEP_SEC)

                        if is_diff_cat or not has_match:
                            unmatched_skipped_count += 1
                            continue

                        mercari_sold = get_mercari_sold_price_playwright(mercari_page, used_kw)
                        time.sleep(SLEEP_SEC)

                        ref_source, ref_price, trefac_cheaper_by = compute_best_price_diff(
                            buy_price, mercari_sold, yahoo_sold
                        )

                        if trefac_cheaper_by is not None and trefac_cheaper_by >= MIN_PRICE_DIFF:
                            card_payload = {
                                "title": title,
                                "used_kw": used_kw,
                                "buy_price": buy_price,
                                "ref_source": ref_source,
                                "trefac_cheaper_by": trefac_cheaper_by,
                                "yahoo_sold": yahoo_sold,
                                "mercari_sold": mercari_sold,
                                "full_url": full_url,
                                "yahoo_best_info": yahoo_best_info,
                                "yahoo_search_url": build_yahoo_fleamarket_search_url(used_kw),
                                "mercari_url": build_mercari_search_url(used_kw),
                                "image_url": image_url,
                            }
                            profit_candidates.append((trefac_cheaper_by, card_payload))
                            newly_notified_urls.add(full_url)
                            status_mark = "5個以上達成！" if len(profit_candidates) >= MIN_PROFIT_ITEMS_FOUND else f"{MIN_PROFIT_ITEMS_FOUND}個まであと{MIN_PROFIT_ITEMS_FOUND - len(profit_candidates)}個"
                            print(
                                f"   -> ★ {len(profit_candidates)}件目キャッチ！"
                                f"（差額:{format_diff_str(trefac_cheaper_by)} / {status_mark}）"
                            )

                    if should_stop_run(start_time, new_checked_count)[0]:
                        break
        finally:
            browser.close()

    profit_candidates.sort(key=lambda x: x[0], reverse=True)
    selected_payloads = [payload for _, payload in profit_candidates[:MAX_NOTIFY_ITEMS]]
    total_to_send = len(selected_payloads)
    hits = [
        format_discord_card(**payload, rank=idx, total=total_to_send)
        for idx, payload in enumerate(selected_payloads, start=1)
    ]

    if newly_checked_pages:
        checked_pages.update(newly_checked_pages)
        save_checked_pages(checked_pages)

    if newly_checked_urls:
        checked_urls.update(newly_checked_urls)
        save_url_set(checked_urls, CHECKED_URLS_FILE, cap=30000)

    reached_five_plus = len(profit_candidates) >= MIN_PROFIT_ITEMS_FOUND
    print(
        f"集計完了: 新規調査={new_checked_count}件 / 売切除外={sold_skipped_count}件 / "
        f"10,000円超除外={over_budget_count}件 / 一致除外={unmatched_skipped_count}件 / "
        f"2000円以上発見={len(profit_candidates)}件 / 通知送信数={len(hits)}件 / "
        f"5個以上達成={reached_five_plus}"
    )

    if hits:
        send_discord_hits(hits)
        notified_urls.update(newly_notified_urls)
        save_url_set(notified_urls, NOTIFIED_CACHE_FILE, cap=30000)


if __name__ == "__main__":
    main()
