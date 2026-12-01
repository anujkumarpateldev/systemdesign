"""Snip: a URL shortener that grows one system design topic at a time.

Stage 02 (Scalability): a *stateless* API. Nothing lives in process memory, so
any replica can serve any request and we can run N copies behind a load balancer.
"""
import os
import secrets
import socket
import string

from fastapi import FastAPI, HTTPException, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, HttpUrl
from sqlalchemy import Column, DateTime, MetaData, String, Table, create_engine, func, insert, select
from sqlalchemy.exc import IntegrityError, ProgrammingError

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./snip.db")
CODE_LENGTH = 7  # 62^7 ≈ 3.5 trillion codes
ALPHABET = string.ascii_letters + string.digits
HOSTNAME = socket.gethostname()

engine = create_engine(DATABASE_URL, pool_pre_ping=True)
metadata = MetaData()
links = Table(
    "links",
    metadata,
    Column("code", String(16), primary_key=True),  # unique constraint = collision guard
    Column("url", String(2048), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
)
try:
    metadata.create_all(engine)  # fine for a demo; real systems use migrations
except (IntegrityError, ProgrammingError):
    pass  # another replica created the table at the same moment

app = FastAPI(title="Snip")


@app.middleware("http")
async def served_by(request, call_next):
    response = await call_next(request)
    response.headers["X-Served-By"] = HOSTNAME  # lets you *see* the load balancer
    return response


class CreateLink(BaseModel):
    url: HttpUrl


def new_code() -> str:
    # Random codes need no coordination between replicas (unlike a shared counter).
    return "".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH))


@app.get("/healthz")
def healthz():
    return {"status": "ok", "host": HOSTNAME}


@app.post("/links", status_code=201)
def create_link(body: CreateLink):
    for _ in range(5):  # collisions are astronomically rare, but handle them
        code = new_code()
        try:
            with engine.begin() as conn:
                conn.execute(insert(links).values(code=code, url=str(body.url)))
            return {"code": code, "short_url": f"/{code}", "url": str(body.url)}
        except IntegrityError:
            continue
    raise HTTPException(status_code=500, detail="could not allocate a code")


@app.get("/{code}")
def redirect(code: str):
    with engine.connect() as conn:
        row = conn.execute(select(links.c.url).where(links.c.code == code)).first()
    if row is None:
        raise HTTPException(status_code=404, detail="not found")
    return RedirectResponse(row.url, status_code=302)
