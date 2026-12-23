"""Run from your project folder (the one with server.py):  python check_install.py
Confirms the support/resistance update is in place and nothing stale is shadowing it."""
import os, sys

here = os.path.dirname(os.path.abspath(__file__))
checks = [
    ("sr_model.py", "def generate_sr_signal"),
    ("sectors.py", "def map_status"),
    (os.path.join("static", "index.html"), "view-sectors"),
    ("server.py", "import sr_model"),
    ("server.py", "signal_model"),
    ("server.py", "the handshake is retried too"),
    ("server.py", "def _scan_universe"),
    ("recommend.py", "QUICK_SIZE = 30"),
    ("recommend.py", "STALE_DAYS = 7"),
    ("breeze_feed.py", "def quote"),
    ("livebar.py", "def with_live_bar"),
    ("alpha.py", "def size_positions"),
    ("alpha.py", "def confirm"),
    ("flow.py", "class Tape"),
    ("confirm.py", "def rank_value"),
    ("netbind.py", "DEFAULT_PORT = 8200"),
    ("alpha.py", "def allocate"),
    ("server.py", "/api/orderflow"),
    ("server.py", "_scan_quote"),
    (os.path.join("static", "index.html"), "function flowBar"),
    ("server.py", "_analysis_extras"),
    ("server.py", "_market_for_analysis"),
    (os.path.join("static", "index.html"), "function renderMoveAlpha"),
    ("server.py", "netbind.resolve()"),
    ("rank_lab.py", "def evaluate"),
    ("server.py", "confirm_rank"),
    (os.path.join("static", "index.html"), "recConfirm"),
    ("livemove.py", "def assess"),
    ("server.py", "/api/livemove"),
    ("agent_tools.py", "current_move"),
    (os.path.join("static", "index.html"), "id=\"movesShow\""),
    ("alpha.py", "vix_confirms"),
    ("marketmood.py", "def vix_point"),
    ("nse_cache.py", "get_market_mood"),
    ("server.py", "_vix_history"),
    (os.path.join("static", "index.html"), "id=\"alVix\""),
    ("alpha_lab.py", "def run"),
    ("server.py", "/api/alpha/lab/start"),
    ("agent_tools.py", "market_regime"),
    (os.path.join("static", "index.html"), "id=\"alRun\""),
    ("server.py", "livebar.with_live_bar"),
    (os.path.join("static", "index.html"), "id=\"anLive\""),
    ("breeze_routes.py", "/api/breeze/connect"),
    ("server.py", "breeze_feed.active()"),
    (os.path.join("static", "index.html"), "id=\"brzConnect\""),
    ("learning.py", "def train"),
    ("db.py", "class SuggestionLog"),
    ("server.py", "def _learning_cycle"),
    (os.path.join("static", "index.html"), "async function loadLearning"),
    (os.path.join("static", "index.html"), "async function analyzeSuggested"),
    (os.path.join("static", "index.html"), "name=\"recSize\""),
    (os.path.join("static", "index.html"), "async function recRun"),
    ("technical.py", "def compare_signals"),
    ("holding.py", "model: str"),
    ("recommend.py", "MODELS ="),
    ("backtest.py", "signal_fn"),
    ("agent_tools.py", "sr_levels"),
    ("agent.py", "sr_levels"),
    (os.path.join("static", "index.html"), "S/R LONG SETUP"),
    (os.path.join("static", "index.html"), "S/R build 2026-10-16.31"),
    (os.path.join("static", "index.html"), "discRun"),
    (os.path.join("static", "index.html"), "view-home"),
    (os.path.join("static", "index.html"), "text-transform: uppercase"),
    (os.path.join("static", "index.html"), "id=\"backbar\""),
    (os.path.join("static", "index.html"), "faqList"),
    ("auth.py", "TradeTheTrend"),
    (os.path.join("static", "index.html"), "function enhanceTable"),
    (os.path.join("static", "index.html"), "TradeTheTrend-User-Manual.pdf"),
    (os.path.join("static", "TradeTheTrend-User-Manual.pdf"), "%PDF"),
    (os.path.join("static", "index.html"), "secRotation"),
    ("agent_tools.py", "sector_rotation"),
    ("agent_tools.py", "sector_picks"),
    (os.path.join("static", "index.html"), "secPicks"),
    (os.path.join("static", "eval-store.js"), 'model === "sr"'),
    (os.path.join("static", "agent-widget.js"), "Which sectors are improving?"),
    (os.path.join("static", "agent-widget.js"), "function showUsed"),
    (os.path.join("static", "agent-widget.js"), "assistant:open"),
]
bad = 0
for rel, needle in checks:
    p = os.path.join(here, rel)
    try:
        ok = needle in open(p, encoding="utf-8", errors="ignore").read()
    except FileNotFoundError:
        ok = False
    print(("OK    " if ok else "MISSING"), rel, "->", needle)
    bad += not ok
for stray in ("index.html", "eval-store.js", "agent-widget.js"):
    if os.path.exists(os.path.join(here, stray)):
        print("WARNING:", stray, "sits next to server.py. The server only serves static/" + stray, "- delete the stray copy.")
        bad += 1
print("\nAll good. Restart the server, then hard-refresh the page (Ctrl+F5)." if not bad else "\nFix the items above, then run this again.")
sys.exit(1 if bad else 0)
