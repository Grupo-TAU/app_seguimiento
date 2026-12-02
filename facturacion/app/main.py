"""
App de facturación DICA / GRUPO TAU / REPIPE
FastAPI + Jinja2 + HTMX sobre Supabase (PostgreSQL).

Fase 1 (MVP): dashboard con los resúmenes, listado y detalle de presupuestos,
listado y alta de facturas. Toda la lógica de cálculo vive en la base
(columnas generadas y vistas), acá solo se consulta y se muestra.
"""
import os
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, Form, HTTPException, Request, Depends
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, URLSafeSerializer
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL")
AUTH_ENABLED = os.getenv("AUTH_ENABLED", "true").lower() == "true"
SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_ANON_KEY = os.getenv("SUPABASE_ANON_KEY", "")
SECRET_KEY = os.getenv("SECRET_KEY", "dev-inseguro")

if not DATABASE_URL:
    raise RuntimeError("Falta DATABASE_URL. Copiá .env.example a .env y completalo.")

pool = ConnectionPool(DATABASE_URL, min_size=1, max_size=5, open=False,
                      kwargs={"row_factory": dict_row})
signer = URLSafeSerializer(SECRET_KEY, salt="sesion")


@asynccontextmanager
async def lifespan(app: FastAPI):
    pool.open()
    pool.wait(timeout=30)
    yield
    pool.close()


app = FastAPI(title="Facturación DICA", lifespan=lifespan)
BASE = os.path.dirname(__file__)
app.mount("/static", StaticFiles(directory=os.path.join(BASE, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(BASE, "templates"))


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def q(sql: str, params: tuple = ()) -> list[dict]:
    with pool.connection() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def ejecutar(sql: str, params: tuple = ()) -> dict | None:
    with pool.connection() as conn, conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone() if cur.description else None


def usuario_actual(request: Request) -> dict | None:
    """Lee la cookie de sesión. Si AUTH_ENABLED=false, devuelve un usuario local."""
    if not AUTH_ENABLED:
        return {"email": "local@dev", "modo": "sin-auth"}
    cookie = request.cookies.get("sesion")
    if not cookie:
        return None
    try:
        return signer.loads(cookie)
    except BadSignature:
        return None


def requerir_login(request: Request) -> dict:
    u = usuario_actual(request)
    if not u:
        raise HTTPException(status_code=307, headers={"Location": "/login"})
    return u


def money(v) -> str:
    """Formato uruguayo: 1.234.567,89"""
    if v is None:
        return "—"
    return f"{Decimal(v):,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


templates.env.filters["money"] = money


@app.exception_handler(HTTPException)
async def redirigir_login(request: Request, exc: HTTPException):
    if exc.status_code == 307 and "Location" in (exc.headers or {}):
        return RedirectResponse(exc.headers["Location"], status_code=303)
    return HTMLResponse(f"<h1>{exc.status_code}</h1><p>{exc.detail}</p>",
                        status_code=exc.status_code)


# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------
@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    if not AUTH_ENABLED:
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse(request, "login.html", {"error": None})


@app.post("/login")
async def login(request: Request, email: str = Form(...), password: str = Form(...)):
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.post(
            f"{SUPABASE_URL}/auth/v1/token?grant_type=password",
            headers={"apikey": SUPABASE_ANON_KEY, "Content-Type": "application/json"},
            json={"email": email, "password": password},
        )
    if r.status_code != 200:
        return templates.TemplateResponse(
            request, "login.html", {"error": "Usuario o contraseña incorrectos"},
            status_code=401)
    datos = r.json()
    resp = RedirectResponse("/", status_code=303)
    resp.set_cookie("sesion", signer.dumps({"email": email, "sub": datos["user"]["id"]}),
                    httponly=True, samesite="lax", max_age=60 * 60 * 12)
    return resp


@app.get("/logout")
def logout():
    resp = RedirectResponse("/login", status_code=303)
    resp.delete_cookie("sesion")
    return resp


@app.get("/salud")
def salud():
    try:
        q("select 1 as ok")
        return {"estado": "ok", "db": "conectada", "auth": AUTH_ENABLED}
    except Exception as e:
        return {"estado": "error", "detalle": str(e)}


# --------------------------------------------------------------------------
# Dashboard
# --------------------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def dashboard(request: Request, u: dict = Depends(requerir_login)):
    return templates.TemplateResponse(request, "dashboard.html", {
        "usuario": u,
        "global_": q("select * from v_resumen_global order by moneda"),
        "empresas": q("select * from v_resumen_empresa order by empresa, moneda"),
        "vencidas": q("""select numero, empresa, cliente, fecha, moneda, total, dias_pendiente
                         from v_cobranza
                         where estado_pago <> 'Pagado' and estado <> 'Anulada'
                           and dias_pendiente > 60
                         order by dias_pendiente desc limit 15"""),
    })


# --------------------------------------------------------------------------
# Presupuestos
# --------------------------------------------------------------------------
@app.get("/presupuestos", response_class=HTMLResponse)
def presupuestos(request: Request, empresa: str = "", estado: str = "", buscar: str = "",
                 u: dict = Depends(requerir_login)):
    sql = """
        select p.id, p.numero, p.tipo, e.codigo as empresa, c.razon_social as cliente,
               p.fecha, p.estado, count(i.id) as items,
               string_agg(distinct i.moneda::text, '/') as monedas,
               sum(i.monto_total) as total
        from presupuestos p
        join empresas e on e.id = p.empresa_id
        join clientes c on c.id = p.cliente_id
        left join presupuesto_items i on i.presupuesto_id = p.id
        where (%s = '' or e.codigo = %s)
          and (%s = '' or p.estado::text = %s)
          and (%s = '' or c.razon_social ilike '%%' || %s || '%%'
                       or p.numero ilike '%%' || %s || '%%')
        group by p.id, e.codigo, c.razon_social
        order by p.fecha desc, p.numero desc
        limit 200
    """
    filas = q(sql, (empresa, empresa, estado, estado, buscar, buscar, buscar))
    plantilla = "_tabla_presupuestos.html" if request.headers.get("HX-Request") \
        else "presupuestos.html"
    return templates.TemplateResponse(request, plantilla, {
        "usuario": u, "filas": filas,
        "empresa": empresa, "estado": estado, "buscar": buscar,
        "lista_empresas": q("select codigo from empresas where activo order by codigo"),
    })


@app.get("/presupuestos/{pid}", response_class=HTMLResponse)
def presupuesto_detalle(request: Request, pid: int, u: dict = Depends(requerir_login)):
    cab = q("""select p.*, e.codigo as empresa, c.razon_social as cliente,
                      c.rut, c.mail_factura
               from presupuestos p
               join empresas e on e.id = p.empresa_id
               join clientes c on c.id = p.cliente_id
               where p.id = %s""", (pid,))
    if not cab:
        raise HTTPException(404, "Presupuesto no encontrado")
    return templates.TemplateResponse(request, "presupuesto_detalle.html", {
        "usuario": u, "p": cab[0],
        "items": q("""select i.*, s.nombre as servicio, vf.total_facturado,
                             vf.saldo_por_facturar, vf.cant_facturas
                      from presupuesto_items i
                      join servicios s on s.id = i.servicio_id
                      left join v_item_facturado vf on vf.presupuesto_item_id = i.id
                      where i.presupuesto_id = %s order by i.id""", (pid,)),
        "facturas": q("""select id, numero, fecha, moneda, total, estado, estado_pago
                         from facturas where presupuesto_id = %s
                         order by fecha desc""", (pid,)),
    })


# --------------------------------------------------------------------------
# Facturas
# --------------------------------------------------------------------------
@app.get("/facturas", response_class=HTMLResponse)
def facturas(request: Request, empresa: str = "", pago: str = "", buscar: str = "",
             u: dict = Depends(requerir_login)):
    sql = """
        select f.id, f.numero, e.codigo as empresa, c.razon_social as cliente,
               f.fecha, f.concepto, f.moneda, f.total, f.estado, f.estado_pago,
               f.fecha_cobro, p.numero as presupuesto
        from facturas f
        join empresas e on e.id = f.empresa_id
        join clientes c on c.id = f.cliente_id
        left join presupuestos p on p.id = f.presupuesto_id
        where (%s = '' or e.codigo = %s)
          and (%s = '' or f.estado_pago::text = %s)
          and (%s = '' or c.razon_social ilike '%%' || %s || '%%'
                       or f.numero ilike '%%' || %s || '%%')
        order by f.fecha desc, f.id desc
        limit 200
    """
    filas = q(sql, (empresa, empresa, pago, pago, buscar, buscar, buscar))
    plantilla = "_tabla_facturas.html" if request.headers.get("HX-Request") \
        else "facturas.html"
    return templates.TemplateResponse(request, plantilla, {
        "usuario": u, "filas": filas,
        "empresa": empresa, "pago": pago, "buscar": buscar,
        "lista_empresas": q("select codigo from empresas where activo order by codigo"),
    })


@app.post("/facturas/{fid}/pagar")
def marcar_pagada(request: Request, fid: int, fecha_cobro: str = Form(...),
                  u: dict = Depends(requerir_login)):
    ejecutar("""update facturas set estado_pago = 'Pagado', fecha_cobro = %s
                where id = %s""", (fecha_cobro, fid))
    return RedirectResponse("/facturas", status_code=303)
