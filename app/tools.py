import asyncio
import re
from typing import Any

import httpx
from ddgs import DDGS

QURAN_CACHE: dict[str, dict[str, Any]] = {}
MAX_QURAN_CACHE = 300

BENGALI_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")

SKIP_SEARCH_WORDS = {
    "hi", "hello", "hey", "ok", "okay", "yes", "no", "ha", "haa", "na", "nah",
    "hmm", "thanks", "thank you", "bye", "হ্যাঁ", "হ্যা", "না", "ওহ", "আচ্ছা", "ঠিক আছে", "ধন্যবাদ",
}

AYATUL_KURSI_KEYWORDS = (
    "ayatul kursi", "ayatul qursi", "ayatul qurshi", "ayatul kurshi",
    "ayat al kursi", "ayat-ul-kursi", "আয়াতুল কুরসি", "আয়াতুল কুরসি",
    "আয়াতুল কুরসী", "আয়াতুল কুরসী", "আয়াতুল কুরশি", "আয়াতুল কুরশি",
)

SURAH_ALIASES: dict[str, int] = {
    "fatiha": 1, "fateha": 1, "fatihah": 1, "ফাতিহা": 1, "ফাতেহা": 1,
    "baqara": 2, "baqarah": 2, "bakara": 2, "বাকারা": 2, "বাকারাহ": 2,
    "imran": 3, "ইমরান": 3,
    "nisa": 4, "নিসা": 4,
    "maidah": 5, "মায়েদা": 5, "মায়েদা": 5,
    "tawba": 9, "tawbah": 9, "taubah": 9, "তাওবা": 9,
    "yusuf": 12, "ইউসুফ": 12,
    "ibrahim": 14, "ইবরাহীম": 14, "ইব্রাহিম": 14,
    "kahf": 18, "kahaf": 18, "কাহাফ": 18, "কাহফ": 18,
    "maryam": 19, "মারইয়াম": 19, "মরিয়ম": 19,
    "taha": 20, "ত্বহা": 20, "তোহা": 20,
    "nur": 24, "noor": 24, "নূর": 24,
    "luqman": 31, "লুকমান": 31, "লোকমান": 31,
    "sajda": 32, "sajdah": 32, "সাজদাহ": 32,
    "yasin": 36, "yaseen": 36, "ইয়াসিন": 36, "ইয়াসিন": 36,
    "rahman": 55, "রহমান": 55,
    "waqia": 56, "waqiah": 56, "ওয়াকিয়া": 56, "ওয়াকিয়া": 56,
    "hadid": 57, "হাদীদ": 57,
    "hashr": 59, "হাশর": 59,
    "jumua": 62, "jumuah": 62, "জুমুআ": 62,
    "mulk": 67, "মুলক": 67,
    "naba": 78, "নাবা": 78,
    "ala": 87, "আলা": 87,
    "ghashiya": 88, "গাশিয়াহ": 88,
    "fajr": 89, "ফজর": 89,
    "shams": 91, "শামস": 91,
    "layl": 92, "লাইল": 92,
    "duha": 93, "দুহা": 93,
    "sharh": 94, "inshirah": 94, "ইনশিরাহ": 94,
    "tin": 95, "তীন": 95,
    "alaq": 96, "আলাক": 96,
    "qadr": 97, "kadr": 97, "কদর": 97,
    "zalzala": 99, "যিলযাল": 99,
    "takathur": 102, "তাকাসুর": 102,
    "asr": 103, "আসর": 103,
    "humaza": 104, "হুমাযাহ": 104,
    "fil": 105, "feel": 105, "ফিল": 105,
    "quraish": 106, "quraysh": 106, "কুরাইশ": 106,
    "maun": 107, "মাউন": 107,
    "kawthar": 108, "kawsar": 108, "কাউসার": 108,
    "kafirun": 109, "কাফিরুন": 109,
    "nasr": 110, "নাসর": 110,
    "masad": 111, "lahab": 111, "লাহাব": 111, "মাসাদ": 111,
    "ikhlas": 112, "ekhlas": 112, "ইখলাস": 112, "এখলাস": 112, "কুল হুয়াল্লাহ": 112, "কুল হুয়াল্লাহ": 112,
    "falaq": 113, "falak": 113, "ফালাক": 113,
    "nas": 114, "naas": 114, "নাস": 114,
}


def _normalize_digits(text: str) -> str:
    return text.translate(BENGALI_DIGITS)


def _detect_quran_reference(query: str) -> tuple[int, int | None] | None:
    norm = _normalize_digits(query.lower()).strip()

    for kw in AYATUL_KURSI_KEYWORDS:
        if kw in norm:
            return (2, 255)

    m_colon = re.search(r"\b(\d{1,3})\s*:\s*(\d{1,3})\b", norm)
    if m_colon:
        s, a = int(m_colon.group(1)), int(m_colon.group(2))
        if 1 <= s <= 114 and 1 <= a <= 286:
            return (s, a)

    m_pair = re.search(r"(?:surah|sura|সূরা|সুরা)\s+(\d{1,3})\D{1,15}(?:ayah|ayat|verse|আয়াত|আয়াত)\s+(\d{1,3})", norm)
    if m_pair:
        s, a = int(m_pair.group(1)), int(m_pair.group(2))
        if 1 <= s <= 114 and 1 <= a <= 286:
            return (s, a)

    m_surah_num = re.search(r"(?:surah|sura|সূরা|সুরা)\s+(\d{1,3})\b", norm)
    if m_surah_num:
        s = int(m_surah_num.group(1))
        if 1 <= s <= 114:
            return (s, None)

    for alias, surah_num in SURAH_ALIASES.items():
        if alias in norm:
            m_ayah = re.search(r"(?:ayah|ayat|verse|আয়াত|আয়াত)\s+(\d{1,3})", norm)
            if m_ayah:
                a = int(m_ayah.group(1))
                if 1 <= a <= 286:
                    return (surah_num, a)
            return (surah_num, None)

    return None


async def lookup_verified_quran(http_client: httpx.AsyncClient, query: str) -> dict[str, str] | None:
    """Fetch exact Arabic + Bengali + English Quran text from AlQuran Cloud API."""
    ref = _detect_quran_reference(query)
    if not ref:
        return None

    surah_num, ayah_num = ref
    cache_key = f"{surah_num}:{ayah_num or 'all'}"
    if cache_key in QURAN_CACHE:
        return QURAN_CACHE[cache_key]

    try:
        if ayah_num is not None:
            url = f"https://api.alquran.cloud/v1/ayah/{surah_num}:{ayah_num}/editions/quran-uthmani,bn.bengali,en.sahih"
            resp = await http_client.get(url, timeout=8.0)
            resp.raise_for_status()
            editions = resp.json().get("data", [])
            if not isinstance(editions, list) or len(editions) < 2:
                return None

            ar_data = editions[0]
            bn_data = editions[1]
            en_data = editions[2] if len(editions) > 2 else {}
            surah_info = ar_data.get("surah", {})
            title = f"{surah_info.get('englishName', f'Surah {surah_num}')} ({surah_num}:{ayah_num})"

            verified_md = (
                f"> **Verified Quran ({title}):**\n"
                f"> {ar_data.get('text', '').strip()}\n>\n"
                f"> **বাংলা অর্থ:** {bn_data.get('text', '').strip()}\n"
            )
            if en_data.get("text"):
                verified_md += f"> **English:** {en_data['text'].strip()}\n"
            verified_md += "\n"

            context = (
                f"[VERIFIED QURAN REFERENCE: {title}]\n"
                f"Arabic: {ar_data.get('text', '').strip()}\n"
                f"Bengali: {bn_data.get('text', '').strip()}\n"
                f"English: {en_data.get('text', '').strip()}\n"
                "INSTRUCTION: The verified Quran text above has already been shown directly to the user. "
                "Do NOT rewrite or alter the Arabic words. Briefly explain its context/lesson in clear Bengali or the user's language."
            )
        else:
            url = f"https://api.alquran.cloud/v1/surah/{surah_num}/editions/quran-uthmani,bn.bengali"
            resp = await http_client.get(url, timeout=10.0)
            resp.raise_for_status()
            editions = resp.json().get("data", [])
            if not isinstance(editions, list) or len(editions) < 2:
                return None

            ar_surah = editions[0]
            bn_surah = editions[1]
            ar_ayahs = ar_surah.get("ayahs", [])
            bn_ayahs = bn_surah.get("ayahs", [])
            total_ayahs = len(ar_ayahs)
            show_count = min(total_ayahs, 10)
            title = f"Surah {ar_surah.get('englishName', surah_num)} ({surah_num})"

            lines = [f"> **Verified Quran — {title} (Total {total_ayahs} Ayahs):**"]
            for idx in range(show_count):
                ar_t = ar_ayahs[idx].get("text", "").strip()
                bn_t = bn_ayahs[idx].get("text", "").strip() if idx < len(bn_ayahs) else ""
                num = ar_ayahs[idx].get("numberInSurah", idx + 1)
                lines.append(f"> **{num}.** {ar_t}")
                if bn_t:
                    lines.append(f"> *অর্থ:* {bn_t}")
            if total_ayahs > show_count:
                lines.append(f"> *(Showing first {show_count} of {total_ayahs} ayahs — ask e.g. `{surah_num}:15` for any specific ayah)*")
            verified_md = "\n".join(lines) + "\n\n"

            summary_bn = " ".join(bn_ayahs[i].get("text", "") for i in range(show_count))
            context = (
                f"[VERIFIED QURAN SURAH: {title}]\n"
                f"Bengali meaning: {summary_bn[:3500]}\n"
                "INSTRUCTION: The exact Arabic & Bengali text above has already been displayed to the user. "
                "Do NOT rewrite Arabic from memory. Give a concise, helpful summary/tafsir note based strictly on the meaning above."
            )

        result = {"verified_markdown": verified_md, "context": context, "title": title}
        if len(QURAN_CACHE) >= MAX_QURAN_CACHE:
            QURAN_CACHE.clear()
        QURAN_CACHE[cache_key] = result
        return result
    except Exception:
        return None


def _google_search_sync(query: str, max_results: int = 5) -> list[dict[str, str]]:
    """Query Google search via DDGS first, falling back to auto backends if Google throttles."""
    results = []
    try:
        results = DDGS(timeout=5).text(query, region="wt-wt", max_results=max_results, backend="google")
    except Exception:
        results = []

    if not results:
        try:
            results = DDGS(timeout=5).text(query, region="wt-wt", max_results=max_results, backend="auto")
        except Exception:
            results = []

    cleaned: list[dict[str, str]] = []
    for r in results or []:
        title = re.sub(r"[\x00-\x1f]+", " ", str(r.get("title", ""))).strip()[:160]
        href = str(r.get("href", "")).strip()[:300]
        body = re.sub(r"[\x00-\x1f]+", " ", str(r.get("body", ""))).strip()[:420]
        if title or body:
            cleaned.append({"title": title, "href": href, "body": body})
    return cleaned


async def search_live_web(query: str, max_results: int = 5) -> dict[str, str] | None:
    """Fetch live Google search results without blocking the event loop."""
    clean_q = query.strip()
    if len(clean_q) < 4 or clean_q.lower().rstrip("?!.") in SKIP_SEARCH_WORDS:
        return None
    try:
        items = await asyncio.to_thread(_google_search_sync, clean_q, max_results)
        if not items:
            return None

        ctx_lines = ["[LIVE GOOGLE SEARCH RESULTS]"]
        src_lines = ["\n\n---\n**Google Search Sources:**"]
        for idx, item in enumerate(items, start=1):
            ctx_lines.append(f"[{idx}] {item['title']} ({item['href']})\n{item['body']}")
            src_lines.append(f"- [{idx}] {item['title']} — `{item['href']}`")

        ctx_lines.append(
            "WEB SEARCH RULES: Answer accurately using the verified Google search results above. "
            "Cite source numbers like [1], [2]. Do not invent facts or dates absent from these results. "
            "Reply clearly in the user's language (Bengali if asked in Bengali/Banglish)."
        )
        return {
            "context": "\n".join(ctx_lines),
            "sources_markdown": "\n".join(src_lines),
        }
    except Exception:
        return None