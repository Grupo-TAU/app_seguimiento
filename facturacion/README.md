# App de facturación — DICA / GRUPO TAU / REPIPE

Reemplaza el workflow Excel + AppSheet de `SEGUIMIENTO_TAU.xlsx`.

**Stack:** FastAPI + Jinja2 + HTMX · PostgreSQL (Supabase) · Render

## Arranque rápido

Ver **`GUIA_ARRANQUE.md`** — paso a paso desde cero.

```bash
pip install -r requirements.txt
cp .env.example .env      # completar DATABASE_URL
uvicorn app.main:app --reload
```

## Archivos

| Archivo | Qué es |
|---|---|
| `schema.sql` | Esquema completo: tablas, enums, triggers, vistas, RLS |
| `test_datos.sql` | Datos de ejemplo con casos reales del Excel |
| `GUIA_ARRANQUE.md` | Instalación y despliegue paso a paso |
| `MIGRACION.md` | Procedimiento de migración del histórico |
| `app/main.py` | Toda la aplicación |

## Principio de diseño

Los cálculos viven en la base, no en Python: los montos son columnas `GENERATED`
y los resúmenes son vistas SQL. La app solo consulta y muestra. Es lo que evita
que se desincronice como la planilla.
