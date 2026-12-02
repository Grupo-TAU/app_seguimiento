# Migración SEGUIMIENTO_TAU.xlsx → PostgreSQL

Procedimiento para pasar la planilla actual al modelo relacional definido en `schema.sql`.

> **Regla de oro:** la migración se corre primero en una base descartable, se verifican
> los checksums contra la planilla, y recién después se corre en producción.
> El Excel original nunca se modifica.

---

## 1. Orden de carga

Las dependencias obligan este orden:

```
empresas (semilla)
servicios (semilla)
   └── clientes
         └── presupuestos
               └── presupuesto_items
                     └── facturas
                           └── factura_lineas
```

---

## 2. Cambio estructural principal

En la planilla, el `ID / N°` de PRESUPUESTOS **no es clave primaria**: se repite una vez
por cada servicio cotizado. Ejemplos reales:

| ID | Filas | Servicios |
|----|-------|-----------|
| 26080 | 4 | Inspección Cámara, Limpieza Camión, Blueligth, Parche |
| 26082 | 4 | ídem |
| 26083 | 4 | ídem |
| 26062 | 2 | Limpieza e Insp., Blueligth |
| 26063 | 2 | Inspección Cámara, Blueligth |

La migración **agrupa por `ID / N°`** y produce:

- **1 fila en `presupuestos`** con los datos de cabecera (empresa, cliente, fecha,
  obra, OC, RUT, mail). Se toma la primera aparición no vacía de cada campo.
- **N filas en `presupuesto_items`**, una por fila original, con servicio, modalidad,
  moneda, precio, cantidad, estado y avance.

El estado de cabecera se deriva: `Aceptado` si al menos un ítem está aceptado,
si no el estado más frecuente entre los ítems.

**Colisión a vigilar:** si un mismo `ID / N°` aparece con empresas o clientes distintos,
el script no agrupa y emite un error. Hay que resolverlo a mano en el Excel antes de migrar.

---

## 3. Normalización de clientes

`Cliente` es texto libre y mezcla tres cosas: razón social, nombre de contacto y dirección
(`Camino Carrasco 4914`, `Libertad 2704`, `Arapey 1419 ap. 006`).

Reglas:

1. **Deduplicación** por `lower(unaccent(trim(cliente)))`. Colapsa `Stiler` / `Stiler SA`
   solo si se agregan a mano al diccionario de alias (ver `ALIAS_CLIENTES` en el script).
2. **RUT**: el campo trae basura mezclada. Se extrae con regex `\b\d{12}\b` y se guarda
   solo el número; el resto del texto va a `clientes.observaciones`. Casos reales:
   - `"Sebastian Solari / RUT 216966360019 / Gral. Enrique Martínez 1186"` → RUT `216966360019`
   - `"Rut. 100455100019 / Dirección, Ruta 10 y osa menor Pda. 33 mansa"` → RUT `100455100019`
   - `"poner en adenda GEX 2025/51/13344"` → sin RUT, todo a observaciones
   - `"Sin factura"` → sin RUT, todo a observaciones
   - `"Nota de pedido 102279387  RUT 218058470013"` → RUT `218058470013`
3. **Mail**: `Mail_factura` a veces trae instrucciones
   (`"Mandar a mmonetti@dica.uy y yo la paso por whatsapp"`). Se extrae el mail con regex;
   el resto va a observaciones.
4. Si dos filas comparten RUT pero distinta razón social, gana la más larga y la otra
   se registra en el log de revisión.

---

## 4. Mapeos de valores

### Estado comercial
| Excel | DB |
|---|---|
| Enviado | `Enviado` |
| Aceptado | `Aceptado` |
| Rechazado | `Rechazado` |
| Cancelado | `Cancelado` |
| Facturar *(solo licitaciones)* | `Aceptado` |
| *(vacío)* | `Enviado` |

### Estado proyecto
| Excel | DB |
|---|---|
| Pendiente de iniciar | `Pendiente de iniciar` |
| **No iniciado** *(no está en LISTAS pero aparece en datos)* | `Pendiente de iniciar` |
| En ejecución | `En ejecución` |
| Avance facturable | `Avance facturable` |
| Terminado | `Terminado` |
| Cerrado | `Cerrado` |
| *(vacío)* | `Pendiente de iniciar` |

### Estado factura
`Sin_Factura` → `Sin factura` (se saca el guión bajo).

### Unidad
`hora`, `metro` → tal cual. `un` → `un`. Vacío con modalidad Cerrado → `global`.

---

## 5. Limpieza de datos sucios

| Problema | Tratamiento |
|---|---|
| Filas fantasma con fórmulas arrastradas (`22%`, `0,00`, `No`, `0%` y todo lo demás vacío) | Se descarta toda fila sin `ID / N°` **y** sin cliente |
| `#REF!` en las últimas filas de PRESUPUESTOS | Se descarta |
| Fecha `30/12/1899` en FACTURACION | Es el cero de Excel → `NULL` |
| Avance `55.555555600000005` | `round(x, 3)` |
| Barras `████████ 100%` | Se descartan, la columna es puro formato |
| Números como texto (`"1.354.200,00"`) | Parser explícito: quitar puntos, coma → punto |
| `Monto sin iva` vacío con `Monto total` presente | `monto_total / 1.22` |
| Ambos vacíos | Ítem con precio 0 y flag en el log |

---

## 6. Facturas

- Cada fila de la hoja `FACTURAS` es **una factura**.
- `ID Presupuesto / Licitación` vacío → `presupuesto_id = NULL`
  (facturación directa: IMM, OSE, ANCAP, Baderey, CSI, Stiler).
- `ID Presupuesto / Licitación` con valor → se busca por `numero`. Si no existe,
  la factura se carga igual con `presupuesto_id = NULL` y se registra en el log.
- `S/D` en ID Factura → se genera `SD-0001`, `SD-0002`, … y se marca en observaciones.
- **Líneas**: si el presupuesto tiene un solo ítem, se crea una línea por el total de la
  factura. Si tiene varios, se intenta matchear por `Servicio`; si no matchea de forma
  unívoca, la factura queda sin líneas y va al log para imputación manual desde la app.

---

## 7. Verificación post-migración

Después de correr la migración, comparar contra la planilla. Los números de la planilla
tienen errores conocidos (ver sección 8), así que las diferencias hay que leerlas.

```sql
-- Conteos
select 'presupuestos' t, count(*) from presupuestos
union all select 'items',    count(*) from presupuesto_items
union all select 'clientes', count(*) from clientes
union all select 'facturas', count(*) from facturas;

-- Contra hoja RESUMEN EMPRESA
select * from v_resumen_empresa order by empresa, moneda;

-- Contra hoja RESUMEN
select * from v_resumen_global order by moneda;

-- Facturas sin presupuesto (esperable: las de organismos)
select count(*) from facturas where presupuesto_id is null;

-- Presupuestos aceptados sin ninguna factura
select p.numero, e.codigo, c.razon_social
from presupuestos p
join empresas e on e.id = p.empresa_id
join clientes c on c.id = p.cliente_id
where p.estado = 'Aceptado'
  and not exists (select 1 from facturas f where f.presupuesto_id = p.id);
```

---

## 8. Discrepancias esperadas contra la planilla

La planilla tiene bugs de fórmula. Estas diferencias **son correcciones, no errores de migración**:

1. **`RESUMEN EMPRESA`, bloque "Indicadores generales en UI"**: duplica exactamente los
   valores del bloque USD. Fórmula copiada mal. En la app el bloque UI va en cero
   (no hay operaciones en UI).
2. **Columna `Facturas pendientes`**: en la planilla sale formateada como monto (`77,00`)
   cuando es un conteo.
3. **`RESUMEN` total UYU facturado (`77.687.862,59`)** vs. la suma de
   `RESUMEN EMPRESA` (`77.442.512,59` de GRUPO TAU + `20.000` DICA + `75.350` REPIPE
   = `77.537.862,59`). Los rangos de las fórmulas no coinciden.
4. **Saldos por presupuesto**: los de `FACTURACION` están calculados agrupando por ID
   sobre filas que son ítems distintos, así que van a cambiar. Los nuevos son los correctos.

Documentar las diferencias finales en un anexo antes de dar de baja la planilla.

---

## 9. Corrida

La fuente son los CSV exportados de la planilla, **una exportación por hoja**
(`PRESUPUESTOS.csv` y `FACTURAS.csv`). El script no necesita dependencias nuevas:
usa las que ya están en `requirements.txt` (psycopg 3 + python-dotenv) y el módulo
`csv` de la stdlib. No hace falta pandas ni openpyxl.

```bash
# 1. Esquema (incluye las semillas de empresas y servicios)
psql "$DATABASE_URL" -f schema.sql

# 2. Dry-run: hace toda la carga contra la DB para que los constraints validen
#    de verdad, y al final hace ROLLBACK. No deja nada escrito.
python migrar.py --presupuestos PRESUPUESTOS.csv --facturas FACTURAS.csv --dry-run

# 3. Revisar los CSV de log en ./migracion_logs/
#    (delimitador ';', encoding utf-8-sig, se abren directo en Excel)

# 4. Corrida real
python migrar.py --presupuestos PRESUPUESTOS.csv --facturas FACTURAS.csv --commit
```

Flags útiles:

| Flag | Para qué |
|---|---|
| `--reset` | Vacía las tablas de datos antes de cargar (no toca `empresas` ni `servicios`). Para reintentar la migración desde cero. |
| `--empresa-default` | Empresa a asignar cuando la fila no la trae. Default `GRUPO TAU`. |
| `--logs` | Carpeta de reportes. Default `./migracion_logs`. |

**Headers**: el script resuelve las columnas por nombre, ignorando mayúsculas,
acentos y puntuación (`ID / N°`, `id/nº` e `ID N °` son la misma columna). Si no
encuentra una columna obligatoria aborta listando los headers reales del archivo;
ahí se agrega el nombre a `COLUMNAS_PRESUPUESTOS` / `COLUMNAS_FACTURAS` en
`migrar.py`. Las columnas que no reconoce las ignora y las lista al arrancar.

Reportes que genera:

| Archivo | Contenido |
|---|---|
| `clientes_dudosos.csv` | Posibles duplicados por similitud de nombre |
| `rut_no_parseado.csv` | Campos RUT de los que no se pudo extraer número |
| `presupuestos_inconsistentes.csv` | Mismo ID con empresa o cliente distinto |
| `facturas_huerfanas.csv` | Referencian un presupuesto inexistente |
| `facturas_sin_imputar.csv` | No se pudo matchear el ítem, requieren carga manual |
| `facturas_duplicadas.csv` | Mismo número de factura repetido en la misma empresa |
| `montos_faltantes.csv` | Ítems sin precio |
| `valores_no_mapeados.csv` | Valores fuera de las tablas de mapeo de la sección 4 |

Si `presupuestos_inconsistentes.csv` sale con filas, `--commit` aborta: esas
colisiones se arreglan en la planilla antes de migrar (sección 2).

---

## 10. Congelamiento

1. Correr la migración con la planilla en estado final.
2. Verificar los checksums de la sección 7.
3. Poner la planilla en **solo lectura** para todos, dejando una copia
   `SEGUIMIENTO_TAU_CONGELADO_<fecha>.xlsx`.
4. Desactivar los triggers de Apps Script (mail y recordatorios) para que no haya
   envíos duplicados desde los dos sistemas.
5. Recién ahí habilitar la carga en la app.

El paso 4 es el que más se olvida y genera mails duplicados a clientes.
