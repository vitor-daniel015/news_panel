# ".venv\Scripts\python.exe" news_panel.py

import hashlib, sqlite3, time, textwrap
from datetime import datetime, timezone
from typing import List, Dict
import feedparser, requests
from fastapi import FastAPI, Response
from pydantic import BaseModel
from threading import Thread

DB = "news.db"
REFRESH_MINUTES = 10

RSS_SOURCES = [
    # Feeds nacionais válidos
    "https://g1.globo.com/dynamo/rss2.xml",
    "https://rss.uol.com.br/feed/noticias.xml",
    "https://feeds.folha.uol.com.br/emcimadahora/rss091.xml",
    "https://www.estadao.com.br/rss/ultimas",
    "https://valor.globo.com/rss/ultimas",
    # Região de Sorocaba (Webnode, RSS válido)
    "https://sorocaba-online.webnode.page/rss/all.xml",
    "https://sorocaba-online.webnode.page/rss/noticias.xml",
]

KEYWORDS = [
    # opcional: filtre por temas/locais (deixe [] para tudo)
    "Capela do Alto", "Sorocaba", "várzea", "Esportes", "economia", "Brasil",
]

app = FastAPI()

def init_db():
    con = sqlite3.connect(DB)
    cur = con.cursor()
    cur.execute("""
    CREATE TABLE IF NOT EXISTS news(
      id TEXT PRIMARY KEY,
      title TEXT,
      link TEXT,
      summary TEXT,
      source TEXT,
      published TEXT,
      created_at TEXT
    )
    """)
    con.commit()
    con.close()

def hash_id(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]

def simple_summarize(text: str, max_chars: int = 260) -> str:
    # Resumo local e simples (sem IA): limpa, corta e mantém sentido básico
    t = " ".join(text.replace("\n", " ").split())
    if len(t) <= max_chars: 
        return t
    cut = t[:max_chars]
    last_dot = cut.rfind(".")
    if last_dot > 120:  # tenta terminar frase
        return cut[:last_dot+1]
    return cut.rstrip() + "…"

def passes_keyword_filter(title: str, summary: str) -> bool:
    if not KEYWORDS: 
        return True
    blob = f"{title} {summary}".lower()
    return any(k.lower() in blob for k in KEYWORDS)

def fetch_and_store():
    con = sqlite3.connect(DB)
    cur = con.cursor()
    inserted = 0
    for feed_url in RSS_SOURCES:
        try:
            d = feedparser.parse(feed_url)
            for e in d.entries[:30]:
                link = getattr(e, "link", "")
                title = getattr(e, "title", "").strip()
                raw_summary = getattr(e, "summary", getattr(e, "description", "")).strip()
                published = getattr(e, "published", getattr(e, "updated", "")) or datetime.now(timezone.utc).isoformat()
                if not link or not title:
                    continue
                _id = hash_id(link)
                cur.execute("SELECT 1 FROM news WHERE id = ?", (_id,))
                if cur.fetchone():  # já temos
                    continue
                # gera resumo local
                summary = simple_summarize(raw_summary or title, max_chars=260)
                # filtro opcional por keywords
                if not passes_keyword_filter(title, summary):
                    continue
                cur.execute("""
                  INSERT INTO news(id, title, link, summary, source, published, created_at)
                  VALUES (?,?,?,?,?,?,?)
                """, (_id, title, link, summary, d.feed.get("title", feed_url), published, datetime.utcnow().isoformat()))
                inserted += 1
        except Exception:
            continue
    con.commit()
    con.close()
    return inserted

def background_refresher():
    while True:
        try:
            fetch_and_store()
        except Exception:
            pass
        time.sleep(REFRESH_MINUTES * 60)

class NewsItem(BaseModel):
    title: str
    link: str
    summary: str
    source: str
    published: str

def query_latest(limit=20) -> List[NewsItem]:
    con = sqlite3.connect(DB)
    cur = con.cursor()
    cur.execute("""
    SELECT title, link, summary, source, published
    FROM news
    ORDER BY datetime(created_at) DESC
    LIMIT ?
    """, (limit,))
    rows = cur.fetchall()
    con.close()
    items = []
    for r in rows:
        items.append(NewsItem(
            title=r[0], link=r[1], summary=r[2], source=r[3], published=r[4]
        ))
    return items

# ====== TEMPLATE BARRA (marquee com CSS, fundo branco e só títulos) ======
HTML_TEMPLATE = """
<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  :root {
    --bar-bg: #ffffff;     /* fundo branco */
    --text: #111111;       /* texto escuro */
    --sep:  #999999;       /* cor do separador "•" */
    --height: 52px;        /* altura da barra */
    --gap: 48px;           /* espaço entre títulos */
    --speed: 350s;          /* velocidade do scroll (maior = mais lento) */
  }
  html, body { margin:0; padding:0; background: var(--bar-bg); }
  .ticker {
    position: relative;
    width: 771px
    height: var(--height);
    overflow: hidden;
    background: var(--bar-bg);
  }
  .track {
    white-space: nowrap;
    will-change: transform;
    display: inline-block;
    padding-left: 100vw; /* empurra a primeira passada para fora da tela */
    animation: scroll var(--speed) linear infinite;
  }
  .item {
    display: inline-block;
    color: var(--text);
    font-family: open-sans, -apple-system, Segoe UI, Roboto, Ubuntu, Helvetica, Arial;
    font-size: 40px;
    line-height: var(--height);
    padding-right: var(--gap);
  }
  .sep {
    color: var(--sep);
    padding-right: var(--gap);
  }
  @keyframes scroll {
    0%   { transform: translateX(0); }
    100% { transform: translateX(-50%); } /* metade porque duplicamos o conteúdo */
  }
  @media (max-width: 640px) {
    :root { --height: 44px; }
    .item { font-size: 14px; }
  }
</style>
</head>
<body>
  <div class="ticker">
    <div class="track">
      {content_duplicated}
    </div>
  </div>
</body>
</html>
"""

def render_titles_marquee(items: List[NewsItem]) -> str:
    # Monta: Título • Título • Título ... e duplica para loop contínuo
    pieces = []
    for it in items:
        # saneamento simples
        safe_title = it.title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        pieces.append(f'<span class="item">{safe_title}</span><span class="sep">•</span>')
    if not pieces:
        pieces = ['<span class="item">Sem notícias no momento</span>']
    content_once = "".join(pieces)
    content_duplicated = content_once + content_once
    return HTML_TEMPLATE.replace("{content_duplicated}", content_duplicated)

@app.get("/panel")
def panel():
    items = query_latest(30)  # pegue mais itens para uma faixa mais “cheia”
    html = render_titles_marquee(items)
    return Response(content=html, media_type="text/html")

@app.get("/api/news")
def api_news():
    items = [i.dict() for i in query_latest(50)]
    return {"items": items, "generated_at": datetime.utcnow().isoformat()}

if __name__ == "__main__":
    init_db()
    # primeira coleta imediata
    fetch_and_store()
    # inicia o worker em background
    Thread(target=background_refresher, daemon=True).start()
    # sobe o server
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
