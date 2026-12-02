-- ============================================================
-- SEGUIMIENTO DICA / GRUPO TAU / REPIPE
-- Modelo relacional - PostgreSQL 15+ (Supabase)
-- Reemplaza la planilla SEGUIMIENTO_TAU y la app AppSheet
-- ============================================================
-- Convenciones:
--   * Montos: numeric(16,2). Nunca float.
--   * Porcentajes: numeric(6,3) en escala 0-100.
--   * Timestamps: timestamptz (UTC en DB, se formatea en el front).
--   * Las monedas NO se consolidan: toda vista corta por moneda.
-- ============================================================

begin;

-- ------------------------------------------------------------
-- 0. Extensiones
-- ------------------------------------------------------------
-- Ninguna extensión requerida: el esquema usa solo tipos y funciones nativas.
-- (La normalización de acentos para deduplicar clientes se hace en el script
--  de migración, no en la base, para no depender del schema donde Supabase
--  instala las extensiones.)

-- ------------------------------------------------------------
-- 1. Tipos enumerados (reemplazan la hoja LISTAS)
-- ------------------------------------------------------------
create type tipo_documento    as enum ('presupuesto', 'licitacion');

create type estado_comercial  as enum ('Enviado', 'Aceptado', 'Rechazado', 'Cancelado');

create type estado_proyecto   as enum ('Pendiente de iniciar',
                                       'En ejecución',
                                       'Avance facturable',
                                       'Terminado',
                                       'Cerrado');

create type modalidad_venta   as enum ('Cerrado', 'Unitario', 'Por avance');

create type unidad_medida     as enum ('hora', 'metro', 'un', 'global');

create type moneda            as enum ('UYU', 'USD', 'UI');

create type estado_factura    as enum ('Pendiente', 'Emitida', 'Facturado',
                                       'Anulada', 'Sin factura');

create type estado_pago       as enum ('Pendiente', 'Parcial', 'Pagado');

create type tipo_factura      as enum ('Total', 'Parcial', 'Avance', 'Ajuste');


-- ------------------------------------------------------------
-- 2. Catálogos
-- ------------------------------------------------------------
create table empresas (
    id          smallserial primary key,
    codigo      text not null unique,          -- DICA | GRUPO TAU | REPIPE
    nombre      text not null,
    rut         text,
    activo      boolean not null default true
);

create table clientes (
    id              bigserial primary key,
    razon_social    text not null,
    rut             text,                       -- solo dígitos, normalizado
    mail_factura    text,
    contacto        text,
    telefono        text,
    direccion       text,
    observaciones   text,                       -- texto libre que hoy ensucia el RUT
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now()
);

-- Un RUT no puede repetirse, pero muchos clientes particulares no tienen.
create unique index clientes_rut_uq on clientes (rut) where rut is not null;
create index clientes_razon_social_idx
    on clientes (lower(razon_social));

create table servicios (
    id          smallserial primary key,
    nombre      text not null unique,           -- Inspección Cámara, Blueligth, Parche...
    activo      boolean not null default true
);


-- ------------------------------------------------------------
-- 3. Presupuestos y licitaciones (una sola tabla, discriminada por tipo)
-- ------------------------------------------------------------
create table presupuestos (
    id                      bigserial primary key,
    tipo                    tipo_documento not null default 'presupuesto',
    numero                  text not null,              -- 26080, L02, 25002
    empresa_id              smallint not null references empresas(id),
    cliente_id              bigint   not null references clientes(id),
    fecha                   date not null,

    nombre                  text,                       -- sobre todo licitaciones
    obra_referencia         text,

    estado                  estado_comercial not null default 'Enviado',

    -- Datos administrativos del cliente/organismo
    orden_compra            text,
    hoja_servicio           text,
    nro_aceptacion          text,
    nro_pedido              text,

    -- Automatizaciones
    mail_enviado_at         timestamptz,
    ultimo_recordatorio_at  timestamptz,

    observaciones           text,
    created_at              timestamptz not null default now(),
    updated_at              timestamptz not null default now(),

    constraint presupuestos_numero_uq unique (tipo, numero)
);

create index presupuestos_empresa_idx  on presupuestos (empresa_id);
create index presupuestos_cliente_idx  on presupuestos (cliente_id);
create index presupuestos_estado_idx   on presupuestos (estado);
create index presupuestos_fecha_idx    on presupuestos (fecha desc);


-- ------------------------------------------------------------
-- 4. Ítems del presupuesto  <-- LA CORRECCIÓN CENTRAL
--    Cada servicio cotizado es una fila acá, no un presupuesto duplicado.
-- ------------------------------------------------------------
create table presupuesto_items (
    id                  bigserial primary key,
    presupuesto_id      bigint not null references presupuestos(id) on delete cascade,
    servicio_id         smallint not null references servicios(id),

    descripcion         text,                        -- texto libre del cotizado
    modalidad           modalidad_venta not null default 'Cerrado',
    unidad              unidad_medida,

    moneda              moneda not null,
    precio_unitario     numeric(16,2) not null check (precio_unitario >= 0),
    cantidad_estimada   numeric(14,3) not null default 1 check (cantidad_estimada >= 0),
    cantidad_final      numeric(14,3) check (cantidad_final >= 0),
    iva_pct             numeric(6,3) not null default 22,

    estado              estado_comercial not null default 'Enviado',
    estado_proyecto     estado_proyecto  not null default 'Pendiente de iniciar',
    pct_avance          numeric(6,3) not null default 0
                        check (pct_avance between 0 and 100),

    observaciones       text,
    created_at          timestamptz not null default now(),
    updated_at          timestamptz not null default now(),

    -- Cantidad efectiva: la final si se cerró, si no la estimada
    cantidad_efectiva   numeric(14,3)
        generated always as (coalesce(cantidad_final, cantidad_estimada)) stored,

    monto_sin_iva       numeric(16,2)
        generated always as (
            round(precio_unitario * coalesce(cantidad_final, cantidad_estimada), 2)
        ) stored,

    monto_total         numeric(16,2)
        generated always as (
            round(precio_unitario * coalesce(cantidad_final, cantidad_estimada)
                  * (1 + iva_pct / 100), 2)
        ) stored,

    -- Reemplaza la columna "Monto a facturar con IVA incluido"
    monto_a_facturar    numeric(16,2)
        generated always as (
            round(precio_unitario * coalesce(cantidad_final, cantidad_estimada)
                  * (1 + iva_pct / 100) * pct_avance / 100, 2)
        ) stored,

    -- Reemplaza "Habilitado facturar", que hoy se carga a mano y se desincroniza
    habilitado_facturar boolean
        generated always as (estado = 'Aceptado' and pct_avance > 0) stored,

    -- Modalidad Unitario exige unidad de medida
    constraint items_unidad_ck check (modalidad <> 'Unitario' or unidad is not null)
);

create index items_presupuesto_idx on presupuesto_items (presupuesto_id);
create index items_servicio_idx    on presupuesto_items (servicio_id);
create index items_facturables_idx on presupuesto_items (habilitado_facturar)
    where habilitado_facturar;


-- ------------------------------------------------------------
-- 5. Facturas
--    Regla de negocio: una factura pertenece a lo sumo a UN presupuesto.
--    presupuesto_id nulo = facturación directa (IMM, OSE, ANCAP, Baderey).
-- ------------------------------------------------------------
create table facturas (
    id              bigserial primary key,
    numero          text not null,
    empresa_id      smallint not null references empresas(id),
    cliente_id      bigint   not null references clientes(id),
    presupuesto_id  bigint   references presupuestos(id) on delete restrict,

    fecha           date not null,
    concepto        text,                            -- descripción libre

    moneda          moneda not null,
    tipo            tipo_factura not null default 'Total',
    base_sin_iva    numeric(16,2) not null check (base_sin_iva >= 0),
    iva_pct         numeric(6,3) not null default 22,

    total           numeric(16,2)
        generated always as (round(base_sin_iva * (1 + iva_pct / 100), 2)) stored,

    estado          estado_factura not null default 'Emitida',
    estado_pago     estado_pago    not null default 'Pendiente',
    fecha_cobro     date,

    observaciones   text,
    created_at      timestamptz not null default now(),
    updated_at      timestamptz not null default now(),

    constraint facturas_numero_uq unique (empresa_id, numero),
    -- Si está pagada tiene que haber fecha de cobro (y viceversa)
    constraint facturas_cobro_ck check (
        (estado_pago = 'Pagado' and fecha_cobro is not null)
        or (estado_pago <> 'Pagado')
    ),
    constraint facturas_fecha_cobro_ck check (fecha_cobro is null or fecha_cobro >= fecha)
);

create index facturas_empresa_idx      on facturas (empresa_id);
create index facturas_cliente_idx      on facturas (cliente_id);
create index facturas_presupuesto_idx  on facturas (presupuesto_id);
create index facturas_fecha_idx        on facturas (fecha desc);
create index facturas_pendientes_idx   on facturas (estado_pago)
    where estado_pago <> 'Pagado';


-- ------------------------------------------------------------
-- 6. Líneas de factura: imputación contra los ítems del presupuesto
-- ------------------------------------------------------------
create table factura_lineas (
    id                   bigserial primary key,
    factura_id           bigint not null references facturas(id) on delete cascade,
    presupuesto_item_id  bigint references presupuesto_items(id) on delete restrict,
    descripcion          text,
    monto                numeric(16,2) not null check (monto > 0),  -- IVA incluido
    created_at           timestamptz not null default now()
);

create index lineas_factura_idx on factura_lineas (factura_id);
create index lineas_item_idx    on factura_lineas (presupuesto_item_id);


-- ------------------------------------------------------------
-- 7. Integridad: la línea debe pertenecer al presupuesto de la factura
-- ------------------------------------------------------------
create or replace function fn_validar_linea_factura()
returns trigger
language plpgsql
as $$
declare
    v_presup_factura bigint;
    v_presup_item    bigint;
    v_moneda_factura moneda;
    v_moneda_item    moneda;
begin
    if new.presupuesto_item_id is null then
        return new;   -- línea suelta (facturación directa)
    end if;

    select f.presupuesto_id, f.moneda
      into v_presup_factura, v_moneda_factura
      from facturas f where f.id = new.factura_id;

    select i.presupuesto_id, i.moneda
      into v_presup_item, v_moneda_item
      from presupuesto_items i where i.id = new.presupuesto_item_id;

    if v_presup_factura is null then
        raise exception
            'La factura % no tiene presupuesto asociado; no puede imputar al ítem %',
            new.factura_id, new.presupuesto_item_id;
    end if;

    if v_presup_factura <> v_presup_item then
        raise exception
            'El ítem % pertenece al presupuesto %, pero la factura apunta al %',
            new.presupuesto_item_id, v_presup_item, v_presup_factura;
    end if;

    if v_moneda_factura <> v_moneda_item then
        raise exception
            'Moneda incompatible: factura en %, ítem en %',
            v_moneda_factura, v_moneda_item;
    end if;

    return new;
end;
$$;

create trigger trg_validar_linea_factura
    before insert or update on factura_lineas
    for each row execute function fn_validar_linea_factura();


-- updated_at automático
create or replace function fn_touch_updated_at()
returns trigger language plpgsql as $$
begin
    new.updated_at := now();
    return new;
end;
$$;

create trigger trg_touch_clientes      before update on clientes
    for each row execute function fn_touch_updated_at();
create trigger trg_touch_presupuestos  before update on presupuestos
    for each row execute function fn_touch_updated_at();
create trigger trg_touch_items         before update on presupuesto_items
    for each row execute function fn_touch_updated_at();
create trigger trg_touch_facturas      before update on facturas
    for each row execute function fn_touch_updated_at();


-- ============================================================
-- 8. VISTAS  (reemplazan FACTURACION, RESUMEN y RESUMEN EMPRESA)
--    Ninguna suma monedas distintas.
-- ============================================================

-- 8.1 Lo facturado contra cada ítem
create or replace view v_item_facturado as
select
    i.id                                    as presupuesto_item_id,
    i.presupuesto_id,
    i.moneda,
    i.monto_total                           as total_referencia,
    i.monto_a_facturar,
    coalesce(sum(fl.monto), 0)              as total_facturado,
    i.monto_a_facturar - coalesce(sum(fl.monto), 0) as saldo_por_facturar,
    count(distinct fl.factura_id)           as cant_facturas
from presupuesto_items i
left join factura_lineas fl on fl.presupuesto_item_id = i.id
group by i.id;


-- 8.2 Hoja FACTURACION: consolidado por presupuesto
create or replace view v_facturacion as
select
    p.id                        as presupuesto_id,
    p.tipo,
    p.numero,
    e.codigo                    as empresa,
    c.razon_social              as cliente,
    i.moneda,
    p.estado                    as estado_comercial,
    max(i.estado_proyecto::text) as estado_proyecto,
    bool_or(i.habilitado_facturar) as habilitado_facturar,
    sum(i.monto_total)          as total_ref_presupuesto,
    sum(i.monto_a_facturar)     as total_a_facturar,
    coalesce(sum(vf.total_facturado), 0) as total_facturado,
    sum(i.monto_a_facturar) - coalesce(sum(vf.total_facturado), 0)
                                as saldo_por_facturar,
    case
        when coalesce(sum(vf.total_facturado), 0) = 0 then 'Sin facturar'
        when coalesce(sum(vf.total_facturado), 0) >= sum(i.monto_a_facturar)
             and sum(i.monto_a_facturar) > 0 then 'Facturado'
        else 'Parcial'
    end                         as estado_facturacion
from presupuestos p
join empresas e              on e.id = p.empresa_id
join clientes c              on c.id = p.cliente_id
join presupuesto_items i     on i.presupuesto_id = p.id
left join v_item_facturado vf on vf.presupuesto_item_id = i.id
group by p.id, p.tipo, p.numero, e.codigo, c.razon_social, i.moneda, p.estado;


-- 8.3 Cobranza por factura
create or replace view v_cobranza as
select
    f.id,
    f.numero,
    e.codigo        as empresa,
    c.razon_social  as cliente,
    f.fecha,
    f.moneda,
    f.total,
    f.estado,
    f.estado_pago,
    f.fecha_cobro,
    case when f.estado_pago = 'Pagado' or f.estado = 'Anulada'
         then 0 else f.total end            as pendiente_cobro,
    case when f.estado_pago <> 'Pagado' and f.estado <> 'Anulada'
         then current_date - f.fecha end    as dias_pendiente
from facturas f
join empresas e on e.id = f.empresa_id
join clientes c on c.id = f.cliente_id;


-- 8.4 Hoja RESUMEN EMPRESA: por empresa x moneda
--     OJO: total_facturado sale de las facturas (documento fiscal, incluye las
--     facturas directas sin presupuesto). saldo_por_facturar sale de lo imputado
--     a items via factura_lineas. Son fuentes distintas a proposito: restar
--     facturacion directa contra presupuestos daria saldos negativos falsos.
create or replace view v_resumen_empresa as
with presup as (
    select e.codigo as empresa, i.moneda,
           count(distinct p.id) filter (where p.estado = 'Aceptado')      as presupuestos_aceptados,
           count(distinct p.id) filter (where i.habilitado_facturar)      as presupuestos_facturables,
           sum(i.monto_total) filter (where p.estado = 'Aceptado')        as monto_ref_aceptado,
           sum(i.monto_a_facturar)                                       as total_a_facturar
    from presupuestos p
    join empresas e          on e.id = p.empresa_id
    join presupuesto_items i on i.presupuesto_id = p.id
    group by e.codigo, i.moneda
),
imputado as (
    select e.codigo as empresa, i.moneda,
           sum(fl.monto) as facturado_imputado
    from factura_lineas fl
    join presupuesto_items i on i.id = fl.presupuesto_item_id
    join presupuestos p      on p.id = i.presupuesto_id
    join empresas e          on e.id = p.empresa_id
    group by e.codigo, i.moneda
),
fact as (
    select e.codigo as empresa, f.moneda,
           sum(f.total) filter (where f.estado <> 'Anulada')              as total_facturado,
           sum(f.total) filter (where f.estado_pago <> 'Pagado'
                                  and f.estado <> 'Anulada')             as pendiente_cobro,
           count(*)     filter (where f.estado_pago <> 'Pagado'
                                  and f.estado <> 'Anulada')             as facturas_pendientes
    from facturas f
    join empresas e on e.id = f.empresa_id
    group by e.codigo, f.moneda
)
select
    coalesce(p.empresa, fa.empresa, im.empresa)     as empresa,
    coalesce(p.moneda,  fa.moneda,  im.moneda)      as moneda,
    coalesce(p.presupuestos_aceptados, 0)           as presupuestos_aceptados,
    coalesce(p.presupuestos_facturables, 0)         as presupuestos_facturables,
    coalesce(p.monto_ref_aceptado, 0)               as monto_ref_aceptado,
    coalesce(fa.total_facturado, 0)                 as total_facturado,
    coalesce(fa.pendiente_cobro, 0)                 as pendiente_cobro,
    coalesce(p.total_a_facturar, 0)                 as total_a_facturar,
    coalesce(im.facturado_imputado, 0)              as facturado_contra_presupuesto,
    coalesce(p.total_a_facturar, 0) - coalesce(im.facturado_imputado, 0)
                                                    as saldo_por_facturar,
    coalesce(fa.facturas_pendientes, 0)             as facturas_pendientes
from presup p
full outer join fact fa on fa.empresa = p.empresa and fa.moneda = p.moneda
full outer join imputado im
     on im.empresa = coalesce(p.empresa, fa.empresa)
    and im.moneda  = coalesce(p.moneda,  fa.moneda);


-- 8.5 Hoja RESUMEN: global por moneda
create or replace view v_resumen_global as
select
    moneda,
    sum(presupuestos_aceptados)   as presupuestos_aceptados,
    sum(presupuestos_facturables) as presupuestos_facturables,
    sum(monto_ref_aceptado)       as monto_ref_aceptado,
    sum(total_facturado)          as total_facturado,
    sum(facturado_contra_presupuesto) as facturado_contra_presupuesto,
    sum(pendiente_cobro)          as pendiente_cobro,
    sum(saldo_por_facturar)       as saldo_por_facturar,
    sum(facturas_pendientes)      as facturas_pendientes
from v_resumen_empresa
group by moneda;


-- 8.6 Cola de recordatorios (reemplaza el trigger horario de Apps Script)
create or replace view v_pendientes_recordatorio as
select
    p.id            as presupuesto_id,
    p.numero,
    e.codigo        as empresa,
    c.razon_social  as cliente,
    c.mail_factura,
    p.ultimo_recordatorio_at,
    sum(i.monto_a_facturar) - coalesce(sum(vf.total_facturado), 0) as saldo_por_facturar,
    i.moneda
from presupuestos p
join empresas e              on e.id = p.empresa_id
join clientes c              on c.id = p.cliente_id
join presupuesto_items i     on i.presupuesto_id = p.id
left join v_item_facturado vf on vf.presupuesto_item_id = i.id
where i.habilitado_facturar
group by p.id, p.numero, e.codigo, c.razon_social, c.mail_factura,
         p.ultimo_recordatorio_at, i.moneda
having sum(i.monto_a_facturar) - coalesce(sum(vf.total_facturado), 0) > 0
   and (p.ultimo_recordatorio_at is null
        or p.ultimo_recordatorio_at < now() - interval '7 days');


-- ------------------------------------------------------------
-- 9. Datos semilla
-- ------------------------------------------------------------
insert into empresas (codigo, nombre) values
    ('DICA',      'DICA & Asociados S.A.S.'),
    ('GRUPO TAU', 'Grupo TAU'),
    ('REPIPE',    'Repipe');

insert into servicios (nombre) values
    ('Inspección Cámara'),
    ('Limp/Insp/CIPP'),
    ('Limpieza Camión'),
    ('Limpieza e Insp.'),
    ('Blueligth'),
    ('Insp. Columna Bajada'),
    ('Packers'),
    ('Limpieza'),
    ('Inspección Robot'),
    ('Colocación Packers'),
    ('Limpieza EB'),
    ('Parche'),
    ('Otro');


-- ------------------------------------------------------------
-- 10. RLS (Supabase). El backend FastAPI usa el rol postgres y lo bypasea;
--     esto protege el caso de acceso directo con anon key.
-- ------------------------------------------------------------
alter table empresas          enable row level security;
alter table clientes          enable row level security;
alter table servicios         enable row level security;
alter table presupuestos      enable row level security;
alter table presupuesto_items enable row level security;
alter table facturas          enable row level security;
alter table factura_lineas    enable row level security;

-- Política base: solo usuarios autenticados leen. La escritura va por el backend.
-- En Supabase el rol 'authenticated' ya existe. Fuera de Supabase (local, CI)
-- hay que crearlo para que este bloque no falle.
do $$
begin
    if not exists (select 1 from pg_roles where rolname = 'authenticated') then
        create role authenticated nologin;
    end if;
end $$;

do $$
declare t text;
begin
    foreach t in array array['empresas','clientes','servicios','presupuestos',
                             'presupuesto_items','facturas','factura_lineas']
    loop
        execute format(
            'create policy %I_select_auth on %I for select to authenticated using (true)',
            t, t);
    end loop;
end $$;

commit;
