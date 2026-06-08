"""Central configuration: env-driven secrets + static tunables.

Single source of truth for every knob in the project. No logic beyond reading
the environment and building the proxy dict.
"""
from __future__ import annotations

import os

from dotenv import load_dotenv

load_dotenv()

# ---------------------------------------------------------------- Google APIs
SHEET_ID = os.getenv("SHEET_ID", "")
SHEET_TAB = os.getenv("SHEET_TAB", "Sheet1")
CREDENTIALS_FILE = os.getenv("CREDENTIALS_FILE", "credentials.json")
TOKEN_FILE = os.getenv("TOKEN_FILE", "token.json")

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/documents",
    "https://www.googleapis.com/auth/drive",
]

# Sheet column order (0-based). Row 1 is assumed to be the header.
COLUMNS = ["Keyword", "GEO", "Language", "Result", "Status"]

# ---------------------------------------------------------------- AI provider
# Which LLM writes the meta: "gemini" or "claude".
AI_PROVIDER = os.getenv("AI_PROVIDER", "gemini")

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-4-5")

# ---------------------------------------------------------------- Meta rules
TITLE_MIN = 40
TITLE_MAX = 60
DESC_MAX = 160
MAX_GEN_ITERATIONS = 4

# TZ §3.5 — "все слова в Title с заглавной буквы" — unconditional.
# Previously an env-knob CAPITALIZATION_MODE accepted "natural" as an opt-in
# escape hatch that gave sentence-case Titles for non-English rows. That mode
# violated §3.5 for fr/de/es/it/pt outputs, so it has been removed: every
# Title is now Title-Cased word-by-word in every language. The constant is
# kept as a literal so existing callers `apply_capitalization(..., mode=...)`
# keep working; the env variable is no longer read.
CAPITALIZATION_MODE = "literal"

# Forbidden stop-words (exact English list from the assignment).
STOP_WORDS = ["discover", "thrilling", "enjoy", "excitement", "dive into", "experience"]

# Deterministic, stop-word-free benefit phrases used by the fallback to pad a
# too-short Title (emphasis on bonuses / payout speed, per the anti-template rule).
# Keyed by ISO language code. For languages absent from this dict the fallback
# skips padding rather than inserting a wrong-language phrase (F18).
BENEFIT_PHRASES = {
    "en": [
        "Fast Payouts And Big Bonuses",
        "Top Bonuses And Quick Cashouts",
        "Best Bonuses And Fast Withdrawals",
    ],
    "fr": [
        "Paiements Rapides Et Gros Bonus",
        "Top Bonus Et Retraits Rapides",
        "Meilleurs Bonus Et Cashout Rapide",
    ],
    "de": [
        "Schnelle Auszahlungen Und Top Bonus",
        "Beste Bonus Und Schnelle Auszahlung",
        "Top Bonus Und Schneller Cashout",
    ],
    "es": [
        "Pagos Rápidos Y Grandes Bonos",
        "Mejores Bonos Y Retiros Rápidos",
        "Top Bonos Y Cashout Rápido",
    ],
    "it": [
        "Pagamenti Rapidi E Grandi Bonus",
        "Top Bonus E Prelievi Rapidi",
        "Migliori Bonus E Cashout Veloce",
    ],
    "pt": [
        "Pagamentos Rápidos E Grandes Bônus",
        "Top Bônus E Saques Rápidos",
        "Melhores Bônus E Cashout Rápido",
    ],
}

# Anti-template vocab (rule 3.4 — differentiate via bonuses or payout speed).
# `collect_problems` checks Title+Description for at least one of these tokens;
# if none present, the LLM is asked to differentiate. Falls back to English
# vocab for unknown languages.
ANTI_TEMPLATE_VOCAB = {
    "en": ("bonus", "bonuses", "payout", "payouts", "withdrawal", "withdrawals",
           "cashout", "cashouts", "fast", "quick", "instant", "free spin"),
    "fr": ("bonus", "paiement", "paiements", "retrait", "retraits",
           "rapide", "rapides", "instantané", "cashout"),
    "de": ("bonus", "boni", "auszahlung", "auszahlungen", "gewinn",
           "schnell", "sofortig", "sofort", "blitz"),
    "es": ("bono", "bonos", "pago", "pagos", "retiro", "retiros",
           "rápido", "rápida", "rápidos", "rápidas", "instantáneo"),
    "it": ("bonus", "pagamento", "pagamenti", "prelievo", "prelievi",
           "rapido", "rapida", "veloce", "veloci", "istantaneo"),
    "pt": ("bônus", "bonus", "pagamento", "pagamentos", "saque", "saques",
           "rápido", "rápida", "instantâneo"),
}

# ---------------------------------------------------------------- Scraping
HEADLESS = os.getenv("HEADLESS", "true").lower() != "false"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
VIEWPORT = {"width": 1366, "height": 768}
NAV_TIMEOUT_MS = 20_000
PER_SITE_TIMEOUT_MS = 25_000
SITEMAP_TIMEOUT_MS = 8_000
MIN_DELAY_S = 1.5
MAX_DELAY_S = 4.0
# Inter-row pause: sustainable Google scraping is ~30 queries/hour, so we
# pace at ~60 s between rows by default (randomised so the rhythm isn't a
# bot signal itself). Lower at your own rate-limit risk.
INTER_ROW_DELAY_MIN_S = float(os.getenv("INTER_ROW_DELAY_MIN_S", "45"))
INTER_ROW_DELAY_MAX_S = float(os.getenv("INTER_ROW_DELAY_MAX_S", "90"))
SITEMAP_URL_CAP = 50


def _proxy_from_env():
    """Proxy stub: returns a Playwright proxy dict, or None when unset.

    This is the single injection point for a residential proxy (GEO accuracy /
    anti-bot). Default is None, so scraping runs from the local IP.
    """
    server = os.getenv("PROXY_SERVER")
    if not server:
        return None
    proxy = {"server": server}
    if os.getenv("PROXY_USERNAME"):
        proxy["username"] = os.getenv("PROXY_USERNAME", "")
    if os.getenv("PROXY_PASSWORD"):
        proxy["password"] = os.getenv("PROXY_PASSWORD", "")
    return proxy


PROXY = _proxy_from_env()

# ---------------------------------------------------------------- Capsolver
# Single switch: if CAPSOLVER_API_KEY is set, SERP & scraper attempt to solve
# CAPTCHAs (Google /sorry reCAPTCHA v2, Cloudflare Turnstile on competitor
# pages) instead of immediately recording the row as blocked. Without a key
# the behavior is unchanged.
CAPSOLVER_API_KEY = os.getenv("CAPSOLVER_API_KEY", "")
CAPSOLVER_ENABLED = bool(CAPSOLVER_API_KEY)
CAPSOLVER_API_BASE = os.getenv("CAPSOLVER_API_BASE", "https://api.capsolver.com")
CAPSOLVER_POLL_INTERVAL_S = float(os.getenv("CAPSOLVER_POLL_INTERVAL_S", "2.0"))
CAPSOLVER_TIMEOUT_S = float(os.getenv("CAPSOLVER_TIMEOUT_S", "180"))

# ---------------------------------------------------------------- SERP backend
# "nodriver" (default) uses the CDP-based undetected browser — it gets past
# Google's JS-shell anti-bot probe that fingerprints Playwright contexts.
# "playwright" falls back to the original sync Playwright path (still works
# for scraping competitor pages; mostly useful as an escape hatch).
SERP_BACKEND = os.getenv("SERP_BACKEND", "nodriver").lower()
# Headful Chrome with the window moved off-screen — invisible to the user
# but Google sees it as a real desktop browser. Disable only if running on a
# system with a real display you want to see (or to debug).
NODRIVER_OFFSCREEN = os.getenv("NODRIVER_OFFSCREEN", "true").lower() != "false"
NODRIVER_RENDER_WAIT_S = float(os.getenv("NODRIVER_RENDER_WAIT_S", "4"))
# Round-robin Google edge IPs via Chrome --host-resolver-rules so each call
# hits a different frontend. Bypasses the per-(client_ip, edge_ip) rate-limit
# on /sorry/index — after one IP gets 429'd, the next fresh edge is clean.
NODRIVER_DNS_ROTATION = os.getenv("NODRIVER_DNS_ROTATION", "true").lower() != "false"
NODRIVER_DNS_REFRESH_S = float(os.getenv("NODRIVER_DNS_REFRESH_S", "300"))
# When a forced edge IP returns /sorry, rotate to the next IP in the pool
# and retry. Capped low because spamming attempts back-to-back triggers
# wider rate-limiting; the inter-attempt sleep is what actually unblocks us.
NODRIVER_MAX_IP_ATTEMPTS = int(os.getenv("NODRIVER_MAX_IP_ATTEMPTS", "3"))
# Sleep between /sorry-driven retries so the per-edge rate-limit window
# can roll over. ~30 s matches the observed Google /sorry window in tests.
NODRIVER_RETRY_DELAY_S = float(os.getenv("NODRIVER_RETRY_DELAY_S", "30"))
# Persistent Chrome profile path — cookie continuity (NID, CONSENT, SOCS)
# makes us look like a returning visitor instead of a fresh-incognito bot.
# Empty string = ephemeral temp profile per run.
# F07: anchor to an absolute path at import time so running main.py from a
# different working directory doesn't silently split the profile into two
# separate ".nodriver_profile" trees (and Chrome's SingletonLock complain).
_user_data_dir = os.getenv("NODRIVER_USER_DATA_DIR", ".nodriver_profile")
NODRIVER_USER_DATA_DIR = os.path.abspath(_user_data_dir) if _user_data_dir else ""
# Per-search timeout for the worker-thread submit() bridge. The previous
# value (600 s) was an opaque magic number; lifting it to config and lowering
# it to ~3 min keeps a dead Chrome from stalling the run for 10 minutes
# (F10 / NODRIVER-003).
NODRIVER_SUBMIT_TIMEOUT_S = float(os.getenv("NODRIVER_SUBMIT_TIMEOUT_S", "180"))

# ---------------------------------------------------------------- GEO maps
GEO_DOMAIN = {
    "FR": "www.google.fr",
    "IN": "www.google.co.in",
    "IE": "www.google.ie",
    "DE": "www.google.de",
    "ES": "www.google.es",
    "IT": "www.google.it",
    "GB": "www.google.co.uk",
    "US": "www.google.com",
    "CA": "www.google.ca",
    "BR": "www.google.com.br",
}
DEFAULT_DOMAIN = "www.google.com"

# UI language (hl) per GEO — the search is done in the country's primary language.
GEO_LANG = {
    "FR": "fr", "IN": "en", "IE": "en", "DE": "de", "ES": "es",
    "IT": "it", "GB": "en", "US": "en", "CA": "en", "BR": "pt",
}
DEFAULT_LANG = "en"

# Canonical location name per GEO for the uule parameter.
GEO_CANONICAL = {
    "FR": "France", "IN": "India", "IE": "Ireland", "DE": "Germany",
    "ES": "Spain", "IT": "Italy", "GB": "United Kingdom",
    "US": "United States", "CA": "Canada", "BR": "Brazil",
}

# ---------------------------------------------------------------- Classification
# Hard-exclude domains (never a competitor): wiki / forums / social / stores / news.
# The news list is the big one — major national newspapers and sports tabloids
# regularly publish casino-comparison advertorial content with affiliate links,
# and the classifier was happily picking them as "review sites" because their
# pages do contain enough casino vocab + tracking links to score (B1 fix).
EXCLUDE_DOMAINS = (
    # Wiki / forums / social / stores
    "wikipedia.org", "wikimedia.org", "fandom.com",
    "reddit.com", "quora.com", "trustpilot.com",
    "facebook.com", "instagram.com", "twitter.com", "x.com",
    "youtube.com", "tiktok.com", "linkedin.com",
    "play.google.com", "apps.apple.com",
    # International / English news
    "bbc.", "cnn.com", "reuters.com", "forbes.com", "theguardian.com",
    "bloomberg.com", "wsj.com", "nytimes.com", "usatoday.com",
    # UK
    "dailymail.co.uk", "thesun.co.uk", "mirror.co.uk", "telegraph.co.uk",
    "express.co.uk", "metro.co.uk", "standard.co.uk",
    # Italian sports / general
    "gazzetta.it", "corriere.it", "repubblica.it", "tuttosport.com",
    "calciomercato.com", "sky.it", "calcioefinanza.it", "fanpage.it",
    # German national / tabloid
    "bild.de", "welt.de", "spiegel.de", "faz.net", "focus.de",
    "stern.de", "augsburger-allgemeine.de", "tagesspiegel.de",
    # French sports / general
    "lequipe.fr", "lemonde.fr", "lefigaro.fr", "leparisien.fr",
    "ouest-france.fr", "tribuna.com", "besoccer.com", "grazia.fr",
    # Spanish sports / general
    "marca.com", "as.com", "elpais.com", "sport.es", "mundodeportivo.com",
    "elmundo.es", "abc.es",
    # Brazilian / Portuguese news
    "globo.com", "uol.com.br", "metropoles.com", "gazetadopovo.com.br",
    "lance.com.br", "terra.com.br", "g1.globo.com", "folha.uol.com.br",
    # Canadian news
    "nationalpost.com", "globalnews.ca", "thestar.com", "cbc.ca",
    "ctvnews.ca",
    # Streaming / sports broadcast (often rank for casino terms via gambling content)
    "dazn.com",
)
# Regulator / government / research markers (hard-exclude).
# Added .edu / .ac. / health policy / public-health to catch academic and
# health-research orgs that occasionally rank because their pages mention
# "gambling", "betting", "addiction" in a research context (B3 fix —
# ephpp.ca was the trigger case).
EXCLUDE_TOKENS = (
    ".gov", ".gouv", ".edu", ".ac.", ".gob.", ".gov.uk", ".govt.",
    "gamblingcommission", "begambleaware", "mga.org.mt",
    "publichealth", "healthsystems", "responsiblegambling",
)

# Operator URL path markers (B2/B6 fix). When a candidate's URL contains any
# of these path tokens it's almost certainly the operator's own funnel page
# (registration, deposit, login, in-play, cashier) rather than a review
# site. We treat this as a strong operator signal — added to op_score and,
# above a threshold, short-circuits the classification.
OPERATOR_URL_PATTERNS = (
    "/login", "/signin", "/sign-in",
    "/register", "/signup", "/sign-up", "/registration",
    "/account", "/myaccount", "/my-account", "/useraccount",
    "/cashier", "/banking", "/deposit", "/withdraw", "/withdrawal",
    "/in-play", "/inplay", "/livecasino", "/live-casino",
)

# Affiliate / review signals split into STRONG and WEAK buckets (Action F7).
# STRONG tokens (`review`, `avis`, `comparatif`, `recensione` ...) explicitly
# describe review/comparison content — almost never appear as ambient marketing
# copy on an operator homepage. WEAK tokens (`best`, `top`, `bonus`, `mejores`
# ...) are common in both review sites AND operator promo banners — they're
# evidence but not proof. Scoring in classifier.py weighs strong > weak.
AFFILIATE_TOKENS_STRONG = (
    # English
    "review", "reviews", "rating", "ratings", "compare", "comparison",
    "ranked", "ranking", "rankings",
    # French
    "avis", "comparatif", "comparatifs", "classement", "classements",
    # Spanish
    "opiniones", "reseñas", "resena", "resenas", "ranking",
    # Italian
    "recensione", "recensioni", "classifica", "classifiche", "confronto",
    # Portuguese
    "análise", "analises", "análises", "avaliação", "avaliacao",
    "avaliações", "avaliacoes",
    # German
    "vergleich", "vergleiche", "bewertung", "bewertungen", "test",
    "testbericht", "testberichte",
)
AFFILIATE_TOKENS_WEAK = (
    "best", "top", "guide", "bonus", "bonuses", "casinos",
    # French
    "meilleur", "meilleurs", "meilleure", "meilleures",
    # Spanish
    "mejores", "mejor",
    # Italian
    "migliori", "migliore",
    # Portuguese
    "melhores", "melhor",
    # German
    "beste", "besten", "top",
)
# Union kept for backward-compatibility (_domain_signals + casino-relevance gate
# both consume the flat tuple).
AFFILIATE_TOKENS = AFFILIATE_TOKENS_STRONG + AFFILIATE_TOKENS_WEAK

# On-page operator signals — extended multilingually (F6 fix). Operator
# brand pages have register/deposit/play CTAs in the row's target language.
# Without these tokens, op_score stays at 0 on non-Anglophone operator
# homepages (gioconews.it, novibet.gr, unibet.ie, etc.) and the fast-path
# can accept them as affiliate.
OPERATOR_TOKENS = (
    # English
    "sign up", "register now", "create account", "my account",
    "deposit", "cashier", "play now", "claim your bonus",
    "minimum deposit", "log out", "logout", "log in",
    # French
    "inscrivez-vous", "inscription", "créer un compte", "creer un compte",
    "mon compte", "dépôt", "depot", "caisse", "jouer maintenant",
    "déconnexion", "deconnexion", "se connecter", "connexion",
    # German
    "registrieren", "anmelden", "konto erstellen", "mein konto",
    "einzahlung", "kasse", "jetzt spielen", "abmelden", "einloggen",
    # Spanish
    "regístrate", "registrate", "registrarse", "crear cuenta", "crear una cuenta",
    "mi cuenta", "depósito", "deposito", "caja", "jugar ahora",
    "cerrar sesión", "cerrar sesion", "iniciar sesión", "iniciar sesion",
    # Italian
    "registrati", "iscriviti", "crea account", "crea un account",
    "il mio account", "deposito", "cassa", "gioca ora", "esci",
    "accedi", "accesso",
    # Portuguese
    "cadastre-se", "cadastrar", "criar conta", "criar uma conta",
    "minha conta", "depósito", "deposito", "caixa", "jogue agora",
    "sair", "entrar", "fazer login",
)

# Outbound affiliate-link path markers (review sites link out to operators).
# We intentionally avoid the bare `ref=` query param — every social-share
# button, every analytics URL, every news-site share-pixel matches it, so
# it gave us 2-point aff bumps on plain movie / news pages.
AFFILIATE_LINK_MARKERS = ("/go/", "/out/", "/visit", "/aff", "/redirect", "?affid=", "&affid=")

# Casino-relevance vocab: TZ §2.2 requires affiliate sites to be CASINO
# reviews specifically. Without this gate the classifier happily picks up
# movie-review or news pages whose URLs match generic affiliate markers.
# Flat multilingual list — we check ANY token presence in the scraped page
# text / H1 / meta, irrespective of the row's target Language.
CASINO_RELEVANCE_TOKENS = (
    "casino", "casinos", "casinò", "cassino", "kasino",
    "bonus", "bonuses", "boni", "bonos", "bônus",
    "slots", "slot", "tragamonedas", "spielautomaten",
    "jackpot", "blackjack", "roulette", "poker", "baccarat", "crash game",
    "betting", "wagering", "gambling", "glücksspiel",
    "paris sportifs", "pari sportif", "apuestas", "scommesse", "apostas",
    "free spin", "free spins", "tours gratuits", "giri gratis", "rodadas grátis",
    "withdrawal", "cashout", "payout",
)
