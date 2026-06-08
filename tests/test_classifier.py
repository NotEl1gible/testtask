"""Unit tests for classification heuristics (no network, Gemini not used)."""
import classifier as c
from models import ScrapedPage, SerpResult, SiteStructure


def _serp(domain, url, title=""):
    return SerpResult(position=1, url=url, domain=domain, title=title)


def test_pre_check_excludes_wiki_social_store():
    assert c.pre_check(_serp("en.wikipedia.org", "https://en.wikipedia.org/wiki/Casino"))[0] is False
    assert c.pre_check(_serp("play.google.com", "https://play.google.com/store/apps/x"))[0] is False
    assert c.pre_check(_serp("reddit.com", "https://reddit.com/r/casino"))[0] is False


def test_pre_check_allows_review_domain():
    ok, _ = c.pre_check(_serp("askgamblers.com", "https://askgamblers.com/reviews", "Casino Reviews"))
    assert ok is True


def test_domain_signals_affiliate_token():
    sig = c._domain_signals("foo.com", "https://foo.com/best-casinos-reviews", "Top Casino Reviews")
    assert sig["affiliate_token"] is True
    assert sig["excluded"] is False


def test_domain_signals_regulator_excluded():
    sig = c._domain_signals("gamblingcommission.gov.uk", "https://gamblingcommission.gov.uk")
    assert sig["excluded"] is True


def test_is_affiliate_review_site_heuristic():
    scraped = ScrapedPage(
        url="https://foo.com/best", domain="foo.com",
        html='<a href="/go/c1">Visit</a><a href="/go/c2">Visit</a><a href="/go/c3">Visit</a>',
        text="we review and compare the best online casinos with top bonuses",
        h1="Best Casino Reviews", meta_title="Top Casino Reviews",
        meta_description="", structure=SiteStructure(),
    )
    serp = _serp("foo.com", "https://foo.com/best-casinos", "Best Casino Reviews")
    assert c.is_affiliate(scraped, serp, client=None)[0] is True


def test_is_affiliate_operator_site_heuristic():
    scraped = ScrapedPage(
        url="https://bet.com", domain="bet.com", html="",
        text="sign up and deposit now. play now at the cashier. minimum deposit applies. my account",
        h1="Welcome", meta_title="Bet Casino",
        meta_description="", structure=SiteStructure(),
    )
    serp = _serp("bet.com", "https://bet.com", "Bet Casino")
    assert c.is_affiliate(scraped, serp, client=None)[0] is False


def test_is_affiliate_movie_site_rejected_off_topic():
    """Movie/news review site (no casino content) must be rejected, even if
    its tracking URLs match affiliate link markers — TZ §2.2 requires
    CASINO reviews specifically."""
    scraped = ScrapedPage(
        url="https://allocine.fr/film/aviator", domain="allocine.fr",
        # Three /go/ markers inflate the link-marker score
        html='<a href="/go/share1"></a><a href="/go/share2"></a><a href="/go/share3"></a>',
        text="aviator de martin scorsese avec leonardo dicaprio. film 2004.",
        h1="Aviator de Martin Scorsese", meta_title="Aviator - Film 2004 - AlloCiné",
        meta_description="Aviator est un film réalisé par Scorsese.",
        structure=SiteStructure(),
    )
    serp = _serp("allocine.fr", "https://allocine.fr/film/aviator",
                 "Aviator - Film 2004 - AlloCiné")
    ok, reason = c.is_affiliate(scraped, serp, client=None)
    assert ok is False
    assert "off-topic" in reason


def test_is_affiliate_casino_relevance_keeps_review_sites():
    """Casino-themed content with affiliate signals must still pass the gate."""
    scraped = ScrapedPage(
        url="https://x.com/best-casinos", domain="x.com",
        html='<a href="/go/c1">Visit</a><a href="/go/c2">Visit</a><a href="/go/c3">Visit</a>',
        text="best online casinos 2025 with top bonuses and fast payouts",
        h1="Best Online Casinos 2025", meta_title="Top Casino Reviews",
        meta_description="", structure=SiteStructure(),
    )
    serp = _serp("x.com", "https://x.com/best-casinos", "Top Casino Reviews")
    assert c.is_affiliate(scraped, serp, client=None)[0] is True


# ---------- Action #1: LLM-verdict structural purity verification ----------

class _StubClient:
    """Minimal LLM client that always returns a chosen category."""
    def __init__(self, category):
        self.category = category
    def text(self, prompt, json_output=False, temperature=0.0):
        import json
        return json.dumps({"category": self.category})


def test_llm_affiliate_verdict_rejected_without_structural_signal():
    """Action #1: an LLM that says 'affiliate' on a page that has NO listicle,
    NO outbound affiliate markers, NO strong review-token in title/H1 must
    be overruled. This is the ephpp.ca / livescore.com class of false positive."""
    scraped = ScrapedPage(
        url="https://ephpp.ca/some-page", domain="ephpp.ca",
        html="<a>internal link</a>",
        text="public health practice and gambling research. casino addiction. gambling harm.",
        h1="Some Page", meta_title="Some Page | EPHPP",
        meta_description="", structure=SiteStructure(),
    )
    serp = _serp("ephpp.ca", "https://ephpp.ca/some-page", "Some Page")
    is_aff, reason = c.is_affiliate(scraped, serp, client=_StubClient("affiliate"))
    assert is_aff is False, reason
    assert "no review structure" in reason


def test_llm_affiliate_verdict_accepted_with_listicle():
    """Action #1: LLM 'affiliate' verdict + listicle URL/title is real affiliate."""
    scraped = ScrapedPage(
        url="https://x.com/best-casinos-2026", domain="x.com",
        html="<a>internal</a>",
        text="best online casinos 2026 with top bonuses and fast payouts",
        h1="Top 10 Casinos", meta_title="Best Casino Reviews 2026",
        meta_description="", structure=SiteStructure(),
    )
    serp = _serp("x.com", "https://x.com/best-casinos-2026", "Best Casino Reviews")
    is_aff, reason = c.is_affiliate(scraped, serp, client=_StubClient("affiliate"))
    assert is_aff is True, reason
    # Could trigger listicle, outbound, or strong-token — any is fine
    assert "client: affiliate" in reason


def test_llm_operator_verdict_always_rejected():
    """LLM 'operator' verdict is always rejected (no purity check needed)."""
    scraped = ScrapedPage(
        url="https://casino.example/login", domain="casino.example",
        html="", text="casino bonuses", h1="Login",
        meta_title="Casino Login", meta_description="",
        structure=SiteStructure(),
    )
    serp = _serp("casino.example", "https://casino.example/login", "Login")
    is_aff, reason = c.is_affiliate(scraped, serp, client=_StubClient("operator"))
    assert is_aff is False
    # Note: this URL hits OPERATOR_URL_PATTERNS so it's caught earlier as
    # "operator (URL pattern + tokens, ...)" — either reason is acceptable.
    assert "operator" in reason


# ---------- Action #4: multilingual OPERATOR_TOKENS ----------

def test_operator_tokens_cover_multiple_languages():
    """Action F6: OPERATOR_TOKENS must contain register/deposit/login/etc.
    in fr/de/es/it/pt — otherwise non-Anglophone operator homepages can
    slip through the heuristic with op_score=0."""
    from config import OPERATOR_TOKENS
    blob = " ".join(OPERATOR_TOKENS).lower()
    # French
    assert "inscrivez-vous" in blob or "inscription" in blob
    assert "dépôt" in blob or "depot" in blob
    # German
    assert "registrieren" in blob
    assert "einzahlung" in blob
    # Spanish
    assert "registrate" in blob or "regístrate" in blob
    assert "depósito" in blob or "deposito" in blob
    # Italian
    assert "registrati" in blob or "iscriviti" in blob
    # Portuguese
    assert "cadastre-se" in blob or "cadastrar" in blob


def test_affiliate_tokens_split_into_strong_weak():
    """Action F7: AFFILIATE_TOKENS_STRONG (review/avis/comparatif/vergleich)
    distinct from AFFILIATE_TOKENS_WEAK (best/top/bonus). Strong tokens score
    double in the heuristic; weak tokens are common in operator marketing too."""
    from config import AFFILIATE_TOKENS_STRONG, AFFILIATE_TOKENS_WEAK
    assert "review" in AFFILIATE_TOKENS_STRONG
    assert "avis" in AFFILIATE_TOKENS_STRONG
    assert "comparatif" in AFFILIATE_TOKENS_STRONG
    assert "vergleich" in AFFILIATE_TOKENS_STRONG
    assert "recensione" in AFFILIATE_TOKENS_STRONG
    assert "best" in AFFILIATE_TOKENS_WEAK
    assert "top" in AFFILIATE_TOKENS_WEAK
    assert "bonus" in AFFILIATE_TOKENS_WEAK
    # No overlap
    assert set(AFFILIATE_TOKENS_STRONG).isdisjoint(set(AFFILIATE_TOKENS_WEAK))
