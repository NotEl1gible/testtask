"""Unit tests for the pure content-rule logic (no network)."""
import validators as v
from models import GeneratedMeta


def test_starts_with_keyword_h1_raw():
    assert v.starts_with_keyword("casino en ligne bonus", "casino en ligne")
    assert not v.starts_with_keyword("Bonus casino en ligne", "casino en ligne")


def test_starts_with_keyword_title_cased():
    assert v.starts_with_keyword("Casino En Ligne Bonus", "casino en ligne", title_case_keyword=True)


def test_force_keyword_prefix_already_there():
    assert v.force_keyword_prefix("casino en ligne x", "casino en ligne") == "casino en ligne x"


def test_force_keyword_prefix_missing_prepends():
    out = v.force_keyword_prefix("great bonus", "casino")
    assert out.lower().startswith("casino")


def test_force_keyword_prefix_dedup_internal():
    out = v.force_keyword_prefix("best casino bonus", "casino")
    assert out.lower().startswith("casino")
    assert out.lower().count("casino") == 1


def test_title_len_boundaries():
    assert not v.title_len_ok("a" * 39)
    assert v.title_len_ok("a" * 40)
    assert v.title_len_ok("a" * 60)
    assert not v.title_len_ok("a" * 61)


def test_desc_len_boundaries():
    assert v.desc_len_ok("a" * 159)
    assert not v.desc_len_ok("a" * 160)


def test_emoji_detect_and_strip():
    assert v.has_emoji("hello 🎰")
    assert not v.has_emoji("hello")
    assert v.strip_emoji("hello 🎰 world") == "hello world"


def test_find_stop_words_case_insensitive_and_multiword():
    found = v.find_stop_words("Discover the best, then DIVE INTO it")
    assert "discover" in found
    assert "dive into" in found


def test_find_stop_words_word_boundary():
    assert v.find_stop_words("experiences are great") == []


def test_remove_stop_words():
    out = v.remove_stop_words("Discover the thrilling game")
    assert "discover" not in out.lower()
    assert "thrilling" not in out.lower()


def test_to_title_case():
    assert v.to_title_case("casino en ligne") == "Casino En Ligne"


def test_to_sentence_case():
    assert v.to_sentence_case("hello world. another one") == "Hello world. Another one"


def test_apply_capitalization_literal():
    m = GeneratedMeta("casino x", "casino en ligne bonus", "fast payouts. big wins")
    out = v.apply_capitalization(m, "literal", "fr")
    assert out.meta_title == "Casino En Ligne Bonus"
    assert out.meta_description == "Fast payouts. Big wins"
    assert out.h1 == "casino x"  # H1 untouched by rule #5


def test_apply_capitalization_ignores_mode_natural_fr():
    """TZ §3.5 is unconditional — every Title word is Title-Cased in every
    language. The previous opt-in 'natural' mode (sentence-case Titles on
    non-English rows) violated §3.5 and has been removed in Action #5; the
    `mode` parameter is now a no-op kept only for API compatibility."""
    m = GeneratedMeta("h", "casino en ligne bonus", "desc")
    out = v.apply_capitalization(m, "natural", "fr")
    assert out.meta_title == "Casino En Ligne Bonus"


def test_postprocess_enforces_all_rules():
    m = GeneratedMeta(
        h1="great 🎰 casino bonus",
        meta_title="discover casino bonus 🎰",
        meta_description="enjoy the thrilling ride",
    )
    out = v.postprocess(m, "casino", "en")
    assert out.h1.startswith("casino")
    assert out.meta_title.startswith("Casino")
    assert not v.has_emoji(out.meta_title) and not v.has_emoji(out.h1)
    assert v.find_stop_words(out.meta_title) == []
    assert v.find_stop_words(out.meta_description) == []


def test_postprocess_then_fallback_always_compliant():
    junk = [
        GeneratedMeta("", "", ""),
        GeneratedMeta("x", "casino", "short"),
        GeneratedMeta("y", "casino " + "verylongword " * 20, "d" * 300),
        GeneratedMeta("z", "discover casino 🎰", "enjoy " + "x" * 200),
    ]
    for jm in junk:
        m = v.fallback(v.postprocess(jm, "casino", "en"), "casino", "en")
        assert v.title_len_ok(m.meta_title), (m.meta_title, len(m.meta_title))
        assert v.desc_len_ok(m.meta_description), len(m.meta_description)
        assert m.meta_title.lower().startswith("casino")
        assert v.find_stop_words(m.meta_title) == []
        assert not v.has_emoji(m.meta_title)


# ---------- Action #2: language-neutral Title padding ----------

def test_fallback_pads_title_for_unsupported_language_ja():
    """Title under TITLE_MIN must reach the minimum for languages outside
    BENEFIT_PHRASES (Action #2). Previously the Japanese / Russian / Polish /
    Dutch / Swedish rows could land Title='Casino' (6 chars) and silently
    violate TZ §3.4."""
    m = v.fallback(GeneratedMeta("h", "casino", "desc"), "casino", "ja")
    assert v.title_len_ok(m.meta_title), (m.meta_title, len(m.meta_title))
    # Keyword still leads
    assert m.meta_title.lower().startswith("casino")


def test_fallback_pads_title_for_unsupported_language_ru():
    m = v.fallback(GeneratedMeta("h", "casino", "desc"), "casino", "ru")
    assert v.title_len_ok(m.meta_title)


def test_fallback_pads_title_for_unsupported_language_pl():
    m = v.fallback(GeneratedMeta("h", "casino", "desc"), "casino", "pl")
    assert v.title_len_ok(m.meta_title)


# ----------------------------------------------------------------- F4 anti-template
def test_collect_problems_flags_missing_anti_template_vocab():
    # generic title + description with no bonus / payout token
    m = GeneratedMeta("casino x", "Casino Best Site Ever Around", "A nice site for players.")
    problems = v.collect_problems(m, "en")
    assert any("Anti-template" in p for p in problems)


def test_collect_problems_passes_when_bonus_token_present():
    m = GeneratedMeta("casino x", "Casino With Big Bonus Inside Here", "Great place.")
    problems = v.collect_problems(m, "en")
    assert not any("Anti-template" in p for p in problems)


def test_collect_problems_uses_french_vocab_for_fr():
    # 'paiement' is in fr vocab but not generic enough to be cliché
    m = GeneratedMeta("casino x", "Casino Paris Top Site Ici", "Bons paiements rapides.")
    problems = v.collect_problems(m, "fr")
    assert not any("Anti-template" in p for p in problems)


def test_collect_problems_fallback_to_en_vocab_for_unknown_lang():
    m = GeneratedMeta("casino x", "Casino Bonus Site Inside Here", "Description.")
    # 'ja' has no vocab -> falls back to en, where 'bonus' is present
    problems = v.collect_problems(m, "ja")
    assert not any("Anti-template" in p for p in problems)


# ----------------------------------------------------------------- F18 per-language BENEFIT_PHRASES
def test_fallback_uses_french_benefit_phrases_for_fr():
    short = GeneratedMeta("h", "casino", "desc")
    out = v.fallback(short, "casino", "fr")
    # title must fit and either include a French phrase or stay short -
    # but it must NOT include the English "Fast Payouts And Big Bonuses".
    assert "Fast Payouts" not in out.meta_title
    assert "Big Bonuses" not in out.meta_title


def test_fallback_unknown_language_uses_language_neutral_padding():
    """`xx` has no BENEFIT_PHRASES, so fallback delegates to
    `_neutral_pad_title` (Action #2). The result must hit TITLE_MIN, must
    keep the keyword in front, and must NOT contain any English benefit
    phrase from the curated EN pool."""
    short = GeneratedMeta("h", "casino", "desc")
    out = v.fallback(short, "casino", "xx")
    # §3.4 length is reached even for unsupported languages.
    assert v.title_len_ok(out.meta_title), (out.meta_title, len(out.meta_title))
    # No English curated phrase glued on.
    assert "Fast Payouts" not in out.meta_title
    assert "Top Bonuses" not in out.meta_title


def test_neutral_pad_is_language_pure_no_english_filler():
    """Post-review purity check: padding for an unsupported language must
    consist of ONLY the keyword (in the row's language) and the year `2026`
    (a language-neutral numeric). An earlier revision added English filler
    tokens `bonus`, `guide`, `top bonus offers` etc., which violated TZ §3
    ("output strictly in Language") on non-English rows."""
    # Pretend the keyword is a Polish/Ukrainian/Japanese word so we can
    # detect English contamination cleanly.
    short = GeneratedMeta("h", "kasyno", "desc")
    out = v.fallback(short, "kasyno", "pl")
    title_lower = out.meta_title.lower()
    # Banned English filler tokens that the old `_neutral_pad_title` used.
    for banned in ("bonus", "guide", "offers", "payout", "verified", "top"):
        assert banned not in title_lower, (
            f"English filler '{banned}' leaked into pl padding: {out.meta_title}"
        )
    # Keyword is still the prefix.
    assert title_lower.startswith("kasyno")


# ----------------------------------------------------------------- F5-clarity is_compliant with keyword
def test_is_compliant_without_keyword_skips_keyword_check():
    # Title doesn't start with keyword "casino" but is_compliant
    # called without keyword still returns True (length/emoji/stopword fine).
    m = GeneratedMeta(
        h1="just a heading",
        meta_title="A" * 50,  # 50 chars, fits 40-60
        meta_description="Short description under limit. " * 4,  # under 160
    )
    # length-only path should be OK
    assert v.is_compliant(m) is True


def test_is_compliant_with_keyword_enforces_prefix():
    m = GeneratedMeta(
        h1="just a heading",
        meta_title="A" * 50,
        meta_description="Short description under limit. " * 4,
    )
    # Adding keyword requirement should now fail because neither H1 nor Title
    # starts with "casino".
    assert v.is_compliant(m, keyword="casino") is False


def test_is_compliant_with_keyword_passes_when_prefix_correct():
    m = GeneratedMeta(
        h1="casino best site for players",
        meta_title="Casino Best Site For All Players Here Now Around",  # ~48 chars, fits
        meta_description="Short description under limit. " * 4,
    )
    assert v.is_compliant(m, keyword="casino") is True
