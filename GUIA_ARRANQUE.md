# Guía de arranque — App de facturación

Del cero a la app andando. Los pasos 1 a 5 se hacen una sola vez.

**Estado actual:** el esquema está validado contra PostgreSQL 16 real y la app arranca,
conecta y sirve las tres pantallas. Lo que falta es tu Supabase y tus datos.

---

## Paso 1 — Proyecto en Supabase (5 min)

1. Entrá a [supabase.com](https://supabase.com) → **New project**.
2. Nombre: `facturacion-dica`.
3. **Región: East US (North Virginia)**. No São Paulo.
   Render no tiene región sudamericana, así que el backend va a estar en US East.
   Lo que importa es la latencia backend↔base, no browser↔base, porque el navegador
   nunca habla directo con Supabase en esta arquitectura.
4. Guardá la contraseña de la base en tu gestor de contraseñas. No la vas a poder ver de nuevo.

**Proyecto separado del de Grupo TAU.** Son dominios distintos y conviene que un
problema en uno no toque al otro. El plan Free permite dos proyectos activos.

---

## Paso 2 — Crear el esquema (2 min)

1. En Supabase: **SQL Editor** → **New query**.
2. Pegá todo el contenido de `schema.sql` y ejecutá (Ctrl+Enter).
3. Tiene que terminar en `Success. No rows returned`.

Verificá en **Table Editor** que aparezcan las 7 tablas: `empresas`, `clientes`,
`servicios`, `presupuestos`, `presupuesto_items`, `facturas`, `factura_lineas`.

El script ya deja cargadas las 3 empresas y los 13 servicios, y activa RLS en todas
las tablas — no vas a ver el cartel de "UNRESTRICTED" que te apareció con Grupo TAU.

> El esquema no usa ninguna extensión de Postgres a propósito. Supabase instala las
> extensiones en el schema `extensions`, que no está en el `search_path` por defecto,
> y eso rompe los índices que dependen de ellas.

---

## Paso 3 — Cadena de conexión (2 min)

En Supabase: **Project Settings → Database → Connection string → Session pooler**.

Copiá esa URI. Tiene esta forma:

```
postgresql://postgres.abcdefgh:TU_PASSWORD@aws-0-us-east-1.pooler.supabase.com:5432/postgres
```

**Session pooler, puerto 5432.** No la conexión directa (`db.xxx.supabase.co`): es
IPv6-only y Render no la alcanza. Este es el mismo problema que ya resolviste en
Grupo TAU.

Si la contraseña tiene caracteres especiales (`@`, `#`, `/`, `:`), hay que
URL-encodearlos o la URI se parte:

```bash
python -c "import urllib.parse; print(urllib.parse.quote('tu#password@raro', safe=''))"
```

---

## Paso 4 — Correr en local (10 min)

```bash
cd facturacion

python -m venv .venv
.venv\Scripts\activate          # Windows
# source .venv/bin/activate     # Linux/Mac

pip install -r requirements.txt

copy .env.example .env          # Windows
# cp .env.example .env          # Linux/Mac
```

Editá `.env`:

```ini
DATABASE_URL=postgresql://postgres.xxx:PASSWORD@aws-0-us-east-1.pooler.supabase.com:5432/postgres
AUTH_ENABLED=false
SECRET_KEY=<generá uno, ver abajo>
```

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Arrancá:

```bash
uvicorn app.main:app --reload
```

Abrí `http://localhost:8000/salud`. Tiene que responder:

```json
{"estado":"ok","db":"conectada","auth":false}
```

Si dice `error`, el problema está en `DATABASE_URL` — el mensaje te dice cuál.

Con `AUTH_ENABLED=false` entrás sin login. Es para que puedas ver la app funcionando
antes de pelearte con la autenticación. **Nunca desplegar así.**

> Si el proyecto queda dentro de una carpeta sincronizada con OneDrive, movelo afuera.
> La sincronización de `.venv` da problemas raros, igual que te pasó con `node_modules`.

---

## Paso 5 — Datos

Sin datos vas a ver la app vacía. Dos opciones.

**A. Probar con datos de ejemplo** — corré `test_datos.sql` en el SQL Editor.
Carga 4 clientes, 3 presupuestos (uno con 4 ítems, que es el caso 26080 real) y
4 facturas, incluida una directa sin presupuesto. Sirve para ver todas las pantallas
con datos y entender el modelo. Después lo borrás con `truncate ... cascade`.

**B. Migrar el histórico** — es el paso grande. El procedimiento completo está en
`MIGRACION.md`. Falta escribir `migrar.py`; te lo armo cuando decidas el punto
pendiente de la sección "Antes de producción".

Recomendación: hacé A primero, mirá la app, y recién después migrás.

---

## Paso 6 — Activar la autenticación

Antes de desplegar, sin excepción.

1. Supabase → **Authentication → Users → Add user**. Creá los ~5 usuarios con
   email y contraseña. Desactivá "Auto Confirm User" solo si querés que confirmen por mail.
2. Supabase → **Project Settings → API**: copiá `Project URL` y la clave `anon public`.
3. En `.env`:

```ini
AUTH_ENABLED=true
SUPABASE_URL=https://xxxxxxxx.supabase.co
SUPABASE_ANON_KEY=eyJhbGci...
```

4. Reiniciá y probá el login.

La app valida las credenciales contra Supabase Auth y guarda una cookie firmada
`httponly`. El token de Supabase no llega nunca al navegador.

---

## Paso 7 — Desplegar en Render

1. Subí el proyecto a GitHub (org `Grupo-TAU`), repo **privado**.
2. Render → **New → Web Service** → conectá el repo.
3. Configuración:

   | Campo | Valor |
   |---|---|
   | Region | **Oregon o Virginia (US)** |
   | Build Command | `pip install -r requirements.txt` |
   | Start Command | `uvicorn app.main:app --host 0.0.0.0 --port $PORT` |
   | Health Check Path | `/salud` |

4. **Environment**: cargá `DATABASE_URL`, `SECRET_KEY`, `SUPABASE_URL`,
   `SUPABASE_ANON_KEY` y `AUTH_ENABLED=true`.

5. Verificá que `.env` esté en `.gitignore`. Si subiste credenciales a GitHub,
   rotá la contraseña de la base en Supabase antes de seguir.

En el plan Free el servicio se duerme tras 15 min sin tráfico y el primer request
tarda ~30 segundos en despertar. Para uso interno de 5 personas es tolerable; si
molesta, son 7 USD/mes.

---

## Qué tenés cuando terminás

- **Dashboard** — totales por moneda y por empresa, y las facturas con más de
  60 días sin cobrar.
- **Presupuestos** — listado con filtros por empresa, estado y búsqueda (HTMX, sin
  recargar), y detalle con los ítems, cuánto se facturó de cada uno y el saldo.
- **Facturas** — listado con filtros y marcado de cobro en un click.

Todos los cálculos salen de la base: los montos son columnas generadas y los
resúmenes son vistas SQL. La app no calcula nada, solo consulta. Por eso no se
puede desincronizar como la planilla.

---

## Antes de producción: dos cosas por definir

**1. `licitaciones` unificada o separada.** El `schema.sql` actual las unifica en
`presupuestos` con un campo `tipo`. En julio habías decidido tenerlas separadas.
Unificadas eliminan el FK polimórfico de `FACTURAS`; separadas te dan campos propios
sin nulos. Es reversible ahora y caro después de migrar.

**2. Numeración de facturas.** Hoy cada empresa lleva su serie (GRUPO TAU por 1400+,
REPIPE por 200+). Definir si el número lo asigna la app o lo copiás del sistema de
facturación electrónica. Cambia si `numero` es generado o de carga manual.

---

## Fases siguientes

| Fase | Qué incluye |
|---|---|
| **2** | Alta y edición de presupuestos, ítems y facturas desde la app |
| **3** | Mail automático al aceptar presupuesto (reemplaza `Correo enviado`) |
| **4** | Cron de recordatorios sobre `v_pendientes_recordatorio` |
| **5** | Exportación a CSV (delimitador `;`, `utf-8-sig`) y a PDF |

---

## Problemas frecuentes

| Síntoma | Causa |
|---|---|
| `/salud` da `db: error` con timeout | Estás usando la conexión directa en vez del Session pooler |
| `password authentication failed` | Caracteres especiales sin URL-encodear |
| `relation "presupuestos" does not exist` | El `schema.sql` no corrió, o corrió en otro proyecto |
| La app anda en local pero no en Render | Faltan variables de entorno en el panel de Render |
| `psycopg` no instala en Windows | Verificá que sea `psycopg[binary]`, no `psycopg2` |
