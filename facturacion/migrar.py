#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Migración SEGUIMIENTO_TAU -> PostgreSQL.

Implementa el procedimiento de MIGRACION.md. La fuente son los CSV exportados
desde la planilla (una exportación por hoja).

    python migrar.py --presupuestos PRESUPUESTOS.csv --facturas FACTURAS.csv --dry-run
    python migrar.py --presupuestos PRESUPUESTOS.csv --facturas FACTURAS.csv --commit

En --dry-run se hace todo el trabajo contra la base (para que los constraints
validen de verdad) y al final se hace ROLLBACK. Solo --commit persiste.

Dependencias: las que ya están en requirements.txt (psycopg 3, python-dotenv).
No usa pandas ni openpyxl: al ser CSV alcanza con el módulo csv de la stdlib.
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import sys
import unicodedata
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

import psycopg
from dotenv import load_dotenv


# ============================================================
# 1. Mapeo de columnas
#    Cada campo lógico lista los headers aceptados, en orden de preferencia.
#    La comparación ignora mayúsculas, acentos y espacios repetidos.
#    Si un campo obligatorio no resuelve, el script aborta listando los
#    headers que sí encontró en el archivo.
# ============================================================

COLUMNAS_PRESUPUESTOS = {
    # obligatorias
    "numero":          ["ID / N°", "ID/N°", "ID N°", "ID", "N°", "Numero", "Número"],
    "cliente":         ["Cliente", "Razon social", "Razón social"],
    "fecha":           ["Fecha", "Fecha presupuesto"],
    "servicio":        ["Servicio", "Servicios"],
    # opcionales
    "empresa":         ["Empresa", "Empresa emisora"],
    "nombre":          ["Nombre", "Nombre licitación", "Nombre licitacion"],
    "obra":            ["Obra", "Obra / Referencia", "Obra referencia", "Referencia"],
    "descripcion":     ["Descripción", "Descripcion", "Detalle", "Cotizado"],
    "modalidad":       ["Modalidad", "Modalidad de venta"],
    "unidad":          ["Unidad", "Unidad de medida", "UM"],
    "moneda":          ["Moneda"],
    "cantidad":        ["Cantidad", "Cant", "Cant."],
    "cantidad_final":  ["Cantidad final", "Cant. final"],
    "precio_unitario": ["Precio unitario", "Precio unit", "Precio"],
    "monto_sin_iva":   ["Monto sin iva", "Monto sin IVA"],
    "monto_total":     ["Monto total", "Monto total con IVA"],
    "iva":             ["IVA", "IVA %", "Iva"],
    "estado":          ["Estado", "Estado comercial"],
    "estado_proyecto": ["Estado proyecto", "Estado del proyecto", "Estado obra"],
    "avance":          ["Avance", "% Avance", "Porcentaje avance", "Avance %"],
    "orden_compra":    ["OC", "Orden de compra", "O.C."],
    "hoja_servicio":   ["Hoja de servicio", "Hoja servicio", "HS"],
    "nro_aceptacion":  ["N° aceptación", "Nro aceptación", "Aceptación"],
    "nro_pedido":      ["N° pedido", "Nro pedido", "Nota de pedido"],
    "rut":             ["RUT", "Rut", "RUT / Datos"],
    "mail":            ["Mail_factura", "Mail factura", "Mail", "Correo"],
    "observaciones":   ["Observaciones", "Comentarios", "Notas"],
}

CAMPOS_OBLIGATORIOS_PRESUPUESTOS = ["numero", "cliente", "fecha", "servicio"]

COLUMNAS_FACTURAS = {
    "numero":        ["ID Factura", "N° Factura", "Nro Factura", "Factura"],
    "presupuesto":   ["ID Presupuesto / Licitación", "ID Presupuesto", "Presupuesto"],
    "empresa":       ["Empresa", "Empresa emisora"],
    "cliente":       ["Cliente", "Razon social", "Razón social"],
    "fecha":         ["Fecha", "Fecha factura"],
    "concepto":      ["Concepto", "Descripción", "Descripcion", "Detalle"],
    "servicio":      ["Servicio", "Servicios"],
    "moneda":        ["Moneda"],
    "tipo":          ["Tipo", "Tipo factura"],
    "monto_sin_iva": ["Monto sin iva", "Monto sin IVA", "Base sin IVA"],
    "monto_total":   ["Monto total", "Total", "Monto total con IVA"],
    "iva":           ["IVA", "IVA %", "Iva"],
    "estado":        ["Estado", "Estado factura"],
    "estado_pago":   ["Estado pago", "Cobro", "Estado de pago"],
    "fecha_cobro":   ["Fecha cobro", "Fecha de cobro", "Fecha pago"],
    "observaciones": ["Observaciones", "Comentarios", "Notas"],
}

CAMPOS_OBLIGATORIOS_FACTURAS = ["numero", "cliente", "fecha"]

# Alias de clientes que hay que colapsar a mano (MIGRACION.md §3.1).
# clave = variante normalizada tal cual aparece, valor = razón social final.
ALIAS_CLIENTES: dict[str, str] = {
    # "stiler": "Stiler SA",
}


# ============================================================
# 2. Mapeos de valores (MIGRACION.md §4)
# ============================================================

MAP_ESTADO_COMERCIAL = {
    "enviado": "Enviado",
    "aceptado": "Aceptado",
    "rechazado": "Rechazado",
    "cancelado": "Cancelado",
    "facturar": "Aceptado",            # solo licitaciones
    "": "Enviado",
}

MAP_ESTADO_PROYECTO = {
    "pendiente de iniciar": "Pendiente de iniciar",
    "no iniciado": "Pendiente de iniciar",   # no está en LISTAS pero aparece en datos
    "en ejecucion": "En ejecución",
    "avance facturable": "Avance facturable",
    "terminado": "Terminado",
    "cerrado": "Cerrado",
    "": "Pendiente de iniciar",
}

MAP_ESTADO_FACTURA = {
    "pendiente": "Pendiente",
    "emitida": "Emitida",
    "facturado": "Facturado",
    "anulada": "Anulada",
    "sin factura": "Sin factura",
    "sin_factura": "Sin factura",
    "": "Emitida",
}

MAP_ESTADO_PAGO = {
    "pendiente": "Pendiente",
    "parcial": "Parcial",
    "pagado": "Pagado",
    "cobrado": "Pagado",
    "": "Pendiente",
}

MAP_MODALIDAD = {
    "cerrado": "Cerrado",
    "unitario": "Unitario",
    "por avance": "Por avance",
    "avance": "Por avance",
    "": "Cerrado",
}

MAP_UNIDAD = {
    "hora": "hora", "horas": "hora",
    "metro": "metro", "metros": "metro", "m": "metro", "ml": "metro",
    "un": "un", "unidad": "un", "unidades": "un", "u": "un",
    "global": "global",
}

MAP_MONEDA = {
    "uyu": "UYU", "$": "UYU", "$u": "UYU", "pesos": "UYU", "peso": "UYU",
    "usd": "USD", "u$s": "USD", "us$": "USD", "dolares": "USD", "dolar": "USD",
    "ui": "UI", "unidades indexadas": "UI",
}

MAP_TIPO_FACTURA = {
    "total": "Total", "parcial": "Parcial", "avance": "Avance", "ajuste": "Ajuste",
    "": "Total",
}


# ============================================================
# 3. Parsers y normalizadores
# ============================================================

RE_RUT = re.compile(r"\b(\d{12})\b")
RE_MAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
RE_BARRAS = re.compile(r"[▀-▟]+")
RE_NUM = re.compile(r"-?[\d.,]+")
RE_ERROR_EXCEL = re.compile(r"^#(REF|N/A|VALUE|DIV/0|NAME|NUM|NULL)", re.I)

# Cero de Excel: las fechas se cuentan desde acá (con el bug del año bisiesto 1900).
EXCEL_EPOCH = date(1899, 12, 30)

FORMATOS_FECHA = ("%d/%m/%Y", "%d-%m-%Y", "%Y-%m-%d", "%d/%m/%y", "%Y/%m/%d")


def sin_acentos(txt: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", txt)
                   if not unicodedata.combining(c))


def norm(txt) -> str:
    """Normaliza para comparar: sin acentos, minúsculas, espacios colapsados."""
    if txt is None:
        return ""
    return re.sub(r"\s+", " ", sin_acentos(str(txt)).strip().lower())


def norm_header(txt) -> str:
    """
    Normaliza un nombre de columna: además de acentos y mayúsculas descarta todo
    lo que no sea alfanumérico. Así 'ID / N°', 'id/nº' e 'ID N °' son el mismo
    header (Excel y Sheets exportan ° y º indistintamente).

    El reemplazo previo de º es necesario porque NFKD lo descompone a 'o'
    mientras que ° queda tal cual, y quedarían dos claves distintas.
    """
    if txt is None:
        return ""
    return re.sub(r"[^a-z0-9]", "", norm(str(txt).replace("º", "°")))


def limpiar(txt) -> str | None:
    """Texto tal cual para guardar, o None si está vacío o es basura de fórmula."""
    if txt is None:
        return None
    t = RE_BARRAS.sub("", str(txt)).replace("\xa0", " ").strip()
    if t == "" or RE_ERROR_EXCEL.match(t.lstrip("#¡")) or RE_ERROR_EXCEL.match(t):
        return None
    return t


def parse_decimal(txt) -> Decimal | None:
    """
    Números en formato uruguayo escritos como texto: '1.354.200,00' -> 1354200.00
    Tolera $, U$S, %, espacios y separadores mezclados.
    """
    if txt is None:
        return None
    if isinstance(txt, (int, float, Decimal)):
        return Decimal(str(txt))

    t = RE_BARRAS.sub("", str(txt)).replace("\xa0", " ").strip()
    if t == "" or t.startswith("#"):
        return None

    m = RE_NUM.search(t.replace(" ", ""))
    if not m:
        return None
    s = m.group(0).strip(".,")
    if not s or s == "-":
        return None

    if "," in s and "." in s:
        # el separador que aparece último es el decimal
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    elif s.count(".") > 1:
        s = s.replace(".", "")                       # 1.354.200
    elif "." in s:
        ent, dec = s.rsplit(".", 1)
        if len(dec) == 3 and len(ent.lstrip("-")) <= 3:
            s = s.replace(".", "")                   # 1.354 = mil trescientos cincuenta y cuatro
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def parse_fecha(txt) -> date | None:
    """dd/mm/aaaa, aaaa-mm-dd o serial de Excel. El 30/12/1899 es el cero -> None."""
    if txt is None:
        return None
    t = str(txt).strip()
    if t == "" or t.startswith("#"):
        return None

    # Serial de Excel
    if re.fullmatch(r"\d{1,6}([.,]\d+)?", t):
        n = int(float(t.replace(",", ".")))
        if n <= 0:
            return None
        d = EXCEL_EPOCH + timedelta(days=n)
        return None if d == EXCEL_EPOCH else d

    t = t.split(" ")[0]
    for fmt in FORMATOS_FECHA:
        try:
            d = datetime.strptime(t, fmt).date()
            return None if d == EXCEL_EPOCH else d
        except ValueError:
            continue
    return None


def parse_pct(txt) -> Decimal:
    """Avance: descarta las barras de formato, redondea a 3 y acota a 0-100."""
    crudo = str(txt) if txt is not None else ""
    v = parse_decimal(txt)
    if v is None:
        return Decimal("0")
    if 0 < v <= 1 and "%" not in crudo:
        v = v * 100                                  # venía como fracción
    v = v.quantize(Decimal("0.001"))
    return max(Decimal("0"), min(Decimal("100"), v))


def _limpiar_separadores(txt: str) -> str:
    """Deja presentable lo que queda después de sacar el RUT o el mail:
    colapsa los separadores sueltos ('Gonzalo Boix / .' -> 'Gonzalo Boix')."""
    t = re.sub(r"\s*[/,;.\-]\s*(?=[/,;.\-]|$)", "", txt)
    t = re.sub(r"\s*[/,;]\s*", " / ", t)
    t = re.sub(r"\s{2,}", " ", t)
    return t.strip(" /,;.-")


def extraer_rut(txt) -> tuple[str | None, str | None]:
    """'Sebastian Solari / RUT 216966360019 / Gral. E. Martinez 1186'
       -> ('216966360019', 'Sebastian Solari / Gral. E. Martinez 1186')"""
    t = limpiar(txt)
    if not t:
        return None, None
    plano = re.sub(r"(?<=\d)[.\-](?=\d)", "", t)     # 21.696.636-0019 -> 216966360019
    m = RE_RUT.search(plano)
    if not m:
        return None, t
    rut = m.group(1)
    resto = RE_RUT.sub("", plano, count=1)
    resto = re.sub(r"\brut\b\.?", "", resto, flags=re.I)
    return rut, (_limpiar_separadores(resto) or None)


def extraer_mail(txt) -> tuple[str | None, str | None]:
    """'Mandar a mmonetti@dica.uy y yo la paso por whatsapp'
       -> ('mmonetti@dica.uy', 'Mandar a y yo la paso por whatsapp')"""
    t = limpiar(txt)
    if not t:
        return None, None
    m = RE_MAIL.search(t)
    if not m:
        return None, t
    mail = m.group(0).lower().rstrip(".")
    resto = RE_MAIL.sub("", t, count=1)
    return mail, (_limpiar_separadores(resto) or None)


def juntar(*partes) -> str | None:
    """Concatena fragmentos de observaciones descartando vacíos y repetidos."""
    vals = [str(p).strip() for p in partes if p and str(p).strip()]
    return " | ".join(dict.fromkeys(vals)) or None


# ============================================================
# 4. Lectura de CSV con resolución de headers
# ============================================================

class ErrorMigracion(Exception):
    pass


def resolver_headers(headers: list[str], mapeo: dict, obligatorios: list[str],
                     archivo: str) -> dict[str, str]:
    """Devuelve {campo_logico: header_real}. Aborta si falta un obligatorio."""
    disponibles = {}
    for h in headers:
        if h is not None and norm_header(h) and norm_header(h) not in disponibles:
            disponibles[norm_header(h)] = h

    resuelto: dict[str, str] = {}
    usados: set[str] = set()
    for campo, alias in mapeo.items():
        for a in alias:
            clave = norm_header(a)
            if clave in disponibles and clave not in usados:
                resuelto[campo] = disponibles[clave]
                usados.add(clave)
                break

    faltan = [c for c in obligatorios if c not in resuelto]
    if faltan:
        raise ErrorMigracion(
            f"\n{archivo}: no se pudieron resolver las columnas obligatorias {faltan}.\n"
            f"Headers encontrados en el archivo:\n  "
            + "\n  ".join(repr(h) for h in headers)
            + f"\n\nAgregá el nombre real a COLUMNAS_* en migrar.py."
        )
    return resuelto


def leer_csv(path: Path, mapeo: dict, obligatorios: list[str]) -> tuple[list[dict], dict]:
    """Lee el CSV detectando delimitador y devuelve (filas, headers_resueltos)."""
    if not path.exists():
        raise ErrorMigracion(f"No existe el archivo {path}")

    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        muestra = fh.read(8192)
        fh.seek(0)
        try:
            dialecto = csv.Sniffer().sniff(muestra, delimiters=";,\t|")
        except csv.Error:
            dialecto = csv.excel()
            dialecto.delimiter = ";" if muestra.count(";") > muestra.count(",") else ","
        lector = csv.DictReader(fh, dialect=dialecto)
        headers = lector.fieldnames or []
        cols = resolver_headers(headers, mapeo, obligatorios, path.name)
        filas = [dict(r) for r in lector]

    print(f"  {path.name}: {len(filas)} filas, delimitador {dialecto.delimiter!r}, "
          f"{len(cols)}/{len(mapeo)} columnas reconocidas")
    no_resueltas = [c for c in mapeo if c not in cols]
    if no_resueltas:
        print(f"    sin mapear (se ignoran): {', '.join(no_resueltas)}")
    return filas, cols


def g(fila: dict, cols: dict, campo: str):
    """Lee un campo lógico de una fila ya leída."""
    h = cols.get(campo)
    return fila.get(h) if h else None


# ============================================================
# 5. Logs de revisión (MIGRACION.md §9)
# ============================================================

class Logs:
    ARCHIVOS = {
        "clientes_dudosos":            ["clave", "razon_social_a", "razon_social_b", "motivo"],
        "rut_no_parseado":             ["fila", "cliente", "texto_original"],
        "presupuestos_inconsistentes": ["numero", "campo", "valor_a", "valor_b", "filas"],
        "facturas_huerfanas":          ["fila", "numero_factura", "presupuesto_referenciado"],
        "facturas_sin_imputar":        ["numero_factura", "presupuesto", "motivo"],
        "facturas_duplicadas":         ["fila", "empresa", "numero_factura", "motivo"],
        "montos_faltantes":            ["fila", "presupuesto", "servicio", "motivo"],
        "valores_no_mapeados":         ["campo", "fila", "valor", "detalle"],
    }

    def __init__(self, destino: Path):
        self.destino = destino
        self.datos = {k: [] for k in self.ARCHIVOS}

    def add(self, archivo: str, *valores) -> None:
        self.datos[archivo].append(valores)

    def warn(self, campo, fila, valor, detalle) -> None:
        self.add("valores_no_mapeados", campo, fila, valor, detalle)

    def hay(self, archivo: str) -> bool:
        return bool(self.datos[archivo])

    def volcar(self) -> None:
        self.destino.mkdir(parents=True, exist_ok=True)
        print("\nReportes de revisión:")
        for nombre, cabecera in self.ARCHIVOS.items():
            filas = self.datos[nombre]
            ruta = self.destino / f"{nombre}.csv"
            with ruta.open("w", encoding="utf-8-sig", newline="") as fh:
                w = csv.writer(fh, delimiter=";")
                w.writerow(cabecera)
                w.writerows(filas)
            marca = "  " if not filas else "! "
            print(f"  {marca}{ruta.name:<32} {len(filas):>5}")


def mapear(valor, tabla: dict, campo: str, logs: Logs, fila: int, default: str):
    """Traduce un valor de la planilla; si no está en la tabla, avisa y usa el default."""
    k = norm(valor)
    if k in tabla:
        return tabla[k]
    logs.warn(campo, fila, valor, f"valor no mapeado, se usa '{default}'")
    return default


# ============================================================
# 6. Registro de clientes (deduplicación, MIGRACION.md §3)
# ============================================================

@dataclass
class Cliente:
    razon_social: str
    rut: str | None = None
    mail_factura: str | None = None
    observaciones: str | None = None
    db_id: int | None = None
    filas: list[int] = field(default_factory=list)


class RegistroClientes:
    def __init__(self, logs: Logs):
        self.logs = logs
        self.por_clave: OrderedDict[str, Cliente] = OrderedDict()
        self.por_rut: dict[str, Cliente] = {}

    def upsert(self, razon_social, texto_rut=None, texto_mail=None, fila: int = 0) -> Cliente:
        razon = limpiar(razon_social) or "(sin nombre)"
        clave = norm(ALIAS_CLIENTES.get(norm(razon), razon))

        rut, resto_rut = extraer_rut(texto_rut)
        mail, resto_mail = extraer_mail(texto_mail)
        if texto_rut and not rut and limpiar(texto_rut):
            self.logs.add("rut_no_parseado", fila, razon, limpiar(texto_rut))

        cli = self.por_clave.get(clave)

        # Mismo RUT con otra razón social: gana la más larga (§3.4)
        if rut and rut in self.por_rut:
            otro = self.por_rut[rut]
            if cli is None:
                self.logs.add("clientes_dudosos", rut, otro.razon_social, razon,
                              "mismo RUT, distinta razón social: se unifican")
                if len(razon) > len(otro.razon_social):
                    otro.razon_social = razon
                cli = otro
                self.por_clave[clave] = otro
            elif cli is not otro:
                self.logs.add("clientes_dudosos", rut, otro.razon_social, cli.razon_social,
                              "mismo RUT en dos clientes distintos, revisar a mano")
                rut = None                            # no romper el índice único

        if cli is None:
            cli = Cliente(razon_social=razon)
            self.por_clave[clave] = cli

        # Primera aparición no vacía de cada dato
        cli.rut = cli.rut or rut
        cli.mail_factura = cli.mail_factura or mail
        cli.observaciones = juntar(cli.observaciones, resto_rut, resto_mail)
        cli.filas.append(fila)
        if cli.rut:
            self.por_rut.setdefault(cli.rut, cli)
        return cli

    def unicos(self) -> list[Cliente]:
        vistos, out = set(), []
        for c in self.por_clave.values():
            if id(c) not in vistos:
                vistos.add(id(c))
                out.append(c)
        return out

    def detectar_dudosos(self) -> None:
        """Marca pares donde una razón social es prefijo de la otra (Stiler / Stiler SA)."""
        claves = [norm(c.razon_social) for c in self.unicos()]
        objetos = self.unicos()
        for i, a in enumerate(claves):
            for j in range(i + 1, len(claves)):
                b = claves[j]
                if a != b and (a.startswith(b) or b.startswith(a)):
                    self.logs.add("clientes_dudosos", "",
                                  objetos[i].razon_social, objetos[j].razon_social,
                                  "nombres muy parecidos, ¿agregar a ALIAS_CLIENTES?")


# ============================================================
# 7. Armado de presupuestos e ítems (MIGRACION.md §2)
# ============================================================

@dataclass
class Item:
    servicio: str
    descripcion: str | None
    modalidad: str
    unidad: str | None
    moneda: str
    precio_unitario: Decimal
    cantidad_estimada: Decimal
    cantidad_final: Decimal | None
    iva_pct: Decimal
    estado: str
    estado_proyecto: str
    pct_avance: Decimal
    observaciones: str | None
    fila: int
    db_id: int | None = None


@dataclass
class Presupuesto:
    numero: str
    tipo: str
    empresa: str
    cliente: Cliente
    fecha: date
    nombre: str | None
    obra_referencia: str | None
    estado: str
    orden_compra: str | None
    hoja_servicio: str | None
    nro_aceptacion: str | None
    nro_pedido: str | None
    observaciones: str | None
    items: list[Item] = field(default_factory=list)
    db_id: int | None = None


def _primer_no_vacio(valores):
    for v in valores:
        lv = limpiar(v)
        if lv:
            return lv
    return None


def construir_presupuestos(filas, cols, registro: RegistroClientes, logs: Logs,
                           empresa_default: str) -> list[Presupuesto]:
    # 7.1 Descartar filas fantasma: sin ID y sin cliente (§5)
    utiles = []
    descartadas = 0
    for idx, f in enumerate(filas, start=2):          # 2 = primera fila de datos en Excel
        numero = limpiar(g(f, cols, "numero"))
        cliente = limpiar(g(f, cols, "cliente"))
        if not numero and not cliente:
            descartadas += 1
            continue
        if not numero:
            logs.warn("numero", idx, cliente, "fila con cliente pero sin ID, se descarta")
            descartadas += 1
            continue
        utiles.append((idx, f, numero))
    print(f"  filas útiles: {len(utiles)}  |  descartadas (fantasma/#REF!): {descartadas}")

    # 7.2 Agrupar por ID
    grupos: OrderedDict[str, list] = OrderedDict()
    for idx, f, numero in utiles:
        grupos.setdefault(numero, []).append((idx, f))

    presupuestos: list[Presupuesto] = []
    for numero, entradas in grupos.items():
        idxs = [i for i, _ in entradas]
        rows = [r for _, r in entradas]

        # Colisión: mismo ID con empresa o cliente distinto -> no se agrupa (§2)
        inconsistente = False
        for campo in ("empresa", "cliente"):
            vals = {norm(g(r, cols, campo)) for r in rows if limpiar(g(r, cols, campo))}
            if len(vals) > 1:
                a, b = sorted(vals)[:2]
                logs.add("presupuestos_inconsistentes", numero, campo, a, b,
                         ",".join(map(str, idxs)))
                inconsistente = True
        if inconsistente:
            continue

        cliente = registro.upsert(
            _primer_no_vacio([g(r, cols, "cliente") for r in rows]),
            _primer_no_vacio([g(r, cols, "rut") for r in rows]),
            _primer_no_vacio([g(r, cols, "mail") for r in rows]),
            fila=idxs[0],
        )

        fecha = next((parse_fecha(g(r, cols, "fecha")) for r in rows
                      if parse_fecha(g(r, cols, "fecha"))), None)
        if fecha is None:
            logs.warn("fecha", idxs[0], numero, "presupuesto sin fecha válida, se descarta")
            continue

        empresa = _primer_no_vacio([g(r, cols, "empresa") for r in rows]) or empresa_default

        p = Presupuesto(
            numero=numero,
            tipo="licitacion" if re.match(r"^\s*L", numero, re.I) else "presupuesto",
            empresa=empresa,
            cliente=cliente,
            fecha=fecha,
            nombre=_primer_no_vacio([g(r, cols, "nombre") for r in rows]),
            obra_referencia=_primer_no_vacio([g(r, cols, "obra") for r in rows]),
            estado="Enviado",                          # se deriva más abajo
            orden_compra=_primer_no_vacio([g(r, cols, "orden_compra") for r in rows]),
            hoja_servicio=_primer_no_vacio([g(r, cols, "hoja_servicio") for r in rows]),
            nro_aceptacion=_primer_no_vacio([g(r, cols, "nro_aceptacion") for r in rows]),
            nro_pedido=_primer_no_vacio([g(r, cols, "nro_pedido") for r in rows]),
            observaciones=_primer_no_vacio([g(r, cols, "observaciones") for r in rows]),
        )

        for idx, r in entradas:
            item = construir_item(idx, r, cols, numero, logs)
            if item:
                p.items.append(item)

        if not p.items:
            logs.warn("items", idxs[0], numero, "presupuesto sin ítems válidos, se descarta")
            continue

        # Estado de cabecera: Aceptado si algún ítem lo está, si no el más frecuente
        estados = [i.estado for i in p.items]
        p.estado = "Aceptado" if "Aceptado" in estados else Counter(estados).most_common(1)[0][0]
        presupuestos.append(p)

    return presupuestos


def construir_item(idx: int, r: dict, cols: dict, numero: str, logs: Logs) -> Item | None:
    servicio = limpiar(g(r, cols, "servicio")) or "Otro"
    modalidad = mapear(g(r, cols, "modalidad"), MAP_MODALIDAD, "modalidad", logs, idx, "Cerrado")
    moneda = mapear(g(r, cols, "moneda"), MAP_MONEDA, "moneda", logs, idx, "UYU")

    # Unidad: vacío + Cerrado -> global; Unitario exige unidad (constraint items_unidad_ck)
    unidad_txt = norm(g(r, cols, "unidad"))
    unidad = MAP_UNIDAD.get(unidad_txt)
    if unidad is None:
        if unidad_txt:
            logs.warn("unidad", idx, g(r, cols, "unidad"), "unidad no mapeada")
        unidad = "global" if modalidad == "Cerrado" else None
    if modalidad == "Unitario" and unidad is None:
        unidad = "un"
        logs.warn("unidad", idx, numero, "modalidad Unitario sin unidad, se asume 'un'")

    cantidad = parse_decimal(g(r, cols, "cantidad")) or Decimal("1")
    if cantidad <= 0:
        cantidad = Decimal("1")
    cantidad_final = parse_decimal(g(r, cols, "cantidad_final"))
    if cantidad_final is not None and cantidad_final < 0:
        cantidad_final = None

    iva = parse_decimal(g(r, cols, "iva"))
    if iva is None:
        iva = Decimal("22")
    elif iva < 1:
        iva = iva * 100                                # venía como 0,22
    iva = iva.quantize(Decimal("0.001"))

    # Precio unitario: directo, o derivado de los montos (§5)
    nota_monto = None
    precio = parse_decimal(g(r, cols, "precio_unitario"))
    base = cantidad_final if cantidad_final is not None else cantidad
    if precio is None:
        sin_iva = parse_decimal(g(r, cols, "monto_sin_iva"))
        total = parse_decimal(g(r, cols, "monto_total"))
        if sin_iva is None and total is not None:
            sin_iva = total / (1 + iva / 100)          # monto sin iva vacío -> se deriva
            nota_monto = "monto sin IVA derivado del monto total"
        if sin_iva is not None and base > 0:
            precio = sin_iva / base
        else:
            precio = Decimal("0")
            logs.add("montos_faltantes", idx, numero, servicio,
                     "sin precio unitario ni montos: se carga en 0")
    if precio < 0:
        logs.add("montos_faltantes", idx, numero, servicio,
                 f"precio negativo ({precio}), se carga en 0")
        precio = Decimal("0")

    return Item(
        servicio=servicio,
        descripcion=limpiar(g(r, cols, "descripcion")),
        modalidad=modalidad,
        unidad=unidad,
        moneda=moneda,
        precio_unitario=precio.quantize(Decimal("0.01")),
        cantidad_estimada=cantidad.quantize(Decimal("0.001")),
        cantidad_final=cantidad_final.quantize(Decimal("0.001")) if cantidad_final is not None else None,
        iva_pct=iva,
        estado=mapear(g(r, cols, "estado"), MAP_ESTADO_COMERCIAL, "estado", logs, idx, "Enviado"),
        estado_proyecto=mapear(g(r, cols, "estado_proyecto"), MAP_ESTADO_PROYECTO,
                               "estado_proyecto", logs, idx, "Pendiente de iniciar"),
        pct_avance=parse_pct(g(r, cols, "avance")),
        observaciones=juntar(limpiar(g(r, cols, "observaciones")), nota_monto),
        fila=idx,
    )


# ============================================================
# 8. Armado de facturas (MIGRACION.md §6)
# ============================================================

@dataclass
class Factura:
    numero: str
    empresa: str
    cliente: Cliente
    presupuesto_numero: str | None
    fecha: date
    concepto: str | None
    servicio: str | None
    moneda: str
    tipo: str
    base_sin_iva: Decimal
    iva_pct: Decimal
    estado: str
    estado_pago: str
    fecha_cobro: date | None
    observaciones: str | None
    fila: int
    db_id: int | None = None


def construir_facturas(filas, cols, registro: RegistroClientes, logs: Logs,
                       empresa_default: str) -> list[Factura]:
    facturas: list[Factura] = []
    contador_sd = 0
    vistos: set[tuple[str, str]] = set()
    descartadas = 0

    for idx, r in enumerate(filas, start=2):
        cliente_txt = limpiar(g(r, cols, "cliente"))
        numero_txt = limpiar(g(r, cols, "numero"))
        fecha = parse_fecha(g(r, cols, "fecha"))
        if not cliente_txt and not numero_txt:
            descartadas += 1
            continue
        if fecha is None:
            logs.warn("fecha", idx, numero_txt, "factura sin fecha válida, se descarta")
            descartadas += 1
            continue

        nota = None
        if not numero_txt or norm(numero_txt) in {"s/d", "sd", "s.d.", "sin dato"}:
            contador_sd += 1
            numero = f"SD-{contador_sd:04d}"
            nota = "número de factura sin dato en la planilla (S/D)"
        else:
            numero = numero_txt

        empresa = limpiar(g(r, cols, "empresa")) or empresa_default
        clave = (norm(empresa), norm(numero))
        if clave in vistos:
            logs.add("facturas_duplicadas", idx, empresa, numero,
                     "ya existe una factura con ese número para la empresa, se descarta")
            descartadas += 1
            continue
        vistos.add(clave)

        cliente = registro.upsert(cliente_txt, None, None, fila=idx)

        iva = parse_decimal(g(r, cols, "iva"))
        if iva is None:
            iva = Decimal("22")
        elif iva < 1:
            iva = iva * 100
        iva = iva.quantize(Decimal("0.001"))

        base = parse_decimal(g(r, cols, "monto_sin_iva"))
        total = parse_decimal(g(r, cols, "monto_total"))
        if base is None and total is not None:
            base = total / (1 + iva / 100)
            nota = juntar(nota, "base sin IVA derivada del monto total")
        if base is None:
            base = Decimal("0")
            logs.add("montos_faltantes", idx, numero, "(factura)", "factura sin monto")
        if base < 0:
            logs.add("montos_faltantes", idx, numero, "(factura)",
                     f"monto negativo ({base}), se carga en 0")
            base = Decimal("0")

        estado_pago = mapear(g(r, cols, "estado_pago"), MAP_ESTADO_PAGO,
                             "estado_pago", logs, idx, "Pendiente")
        fecha_cobro = parse_fecha(g(r, cols, "fecha_cobro"))
        if fecha_cobro and fecha_cobro < fecha:
            logs.warn("fecha_cobro", idx, fecha_cobro,
                      "fecha de cobro anterior a la factura, se deja en blanco")
            fecha_cobro = None
        # El constraint facturas_cobro_ck exige fecha si está Pagado. No se inventa
        # una fecha: se deja Pendiente y queda para marcar el cobro desde la app.
        if estado_pago == "Pagado" and fecha_cobro is None:
            nota = juntar(nota, "figuraba como Pagado sin fecha de cobro")
            logs.warn("estado_pago", idx, numero,
                      "Pagado sin fecha de cobro, se carga como Pendiente")
            estado_pago = "Pendiente"

        facturas.append(Factura(
            numero=numero,
            empresa=empresa,
            cliente=cliente,
            presupuesto_numero=limpiar(g(r, cols, "presupuesto")),
            fecha=fecha,
            concepto=limpiar(g(r, cols, "concepto")),
            servicio=limpiar(g(r, cols, "servicio")),
            moneda=mapear(g(r, cols, "moneda"), MAP_MONEDA, "moneda", logs, idx, "UYU"),
            tipo=mapear(g(r, cols, "tipo"), MAP_TIPO_FACTURA, "tipo", logs, idx, "Total"),
            base_sin_iva=base.quantize(Decimal("0.01")),
            iva_pct=iva,
            estado=mapear(g(r, cols, "estado"), MAP_ESTADO_FACTURA, "estado", logs, idx, "Emitida"),
            estado_pago=estado_pago,
            fecha_cobro=fecha_cobro,
            observaciones=juntar(limpiar(g(r, cols, "observaciones")), nota),
            fila=idx,
        ))

    print(f"  facturas útiles: {len(facturas)}  |  descartadas: {descartadas}")
    return facturas


# ============================================================
# 9. Escritura en la base
# ============================================================

TABLAS_DATOS = ["factura_lineas", "facturas", "presupuesto_items",
                "presupuestos", "clientes"]


def cargar_catalogos(cur) -> tuple[dict, dict]:
    cur.execute("select id, codigo from empresas")
    empresas = {norm(c): i for i, c in cur.fetchall()}
    cur.execute("select id, nombre from servicios")
    servicios = {norm(n): i for i, n in cur.fetchall()}
    if not empresas or not servicios:
        raise ErrorMigracion("Faltan las semillas de empresas/servicios: corré schema.sql primero.")
    return empresas, servicios


def escribir(cur, presupuestos: list[Presupuesto], facturas: list[Factura],
             registro: RegistroClientes, logs: Logs) -> None:
    empresas, servicios = cargar_catalogos(cur)

    def id_empresa(codigo, fila, ref):
        eid = empresas.get(norm(codigo))
        if eid is None:
            eid = next(iter(empresas.values()))
            logs.warn("empresa", fila, codigo,
                      f"empresa desconocida en {ref}, se asigna la primera del catálogo")
        return eid

    def id_servicio(nombre, fila, ref):
        sid = servicios.get(norm(nombre))
        if sid is None:
            sid = servicios.get("otro")
            logs.warn("servicio", fila, nombre, f"servicio no está en el catálogo ({ref}) -> Otro")
        return sid

    # 9.1 Clientes
    for c in registro.unicos():
        cur.execute(
            """insert into clientes (razon_social, rut, mail_factura, observaciones)
               values (%s, %s, %s, %s) returning id""",
            (c.razon_social, c.rut, c.mail_factura, c.observaciones))
        c.db_id = cur.fetchone()[0]
    print(f"  clientes            {len(registro.unicos()):>6}")

    # 9.2 Presupuestos + ítems
    total_items = 0
    for p in presupuestos:
        cur.execute(
            """insert into presupuestos
                 (tipo, numero, empresa_id, cliente_id, fecha, nombre, obra_referencia,
                  estado, orden_compra, hoja_servicio, nro_aceptacion, nro_pedido, observaciones)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
            (p.tipo, p.numero, id_empresa(p.empresa, p.items[0].fila, f"presupuesto {p.numero}"),
             p.cliente.db_id, p.fecha, p.nombre, p.obra_referencia, p.estado,
             p.orden_compra, p.hoja_servicio, p.nro_aceptacion, p.nro_pedido, p.observaciones))
        p.db_id = cur.fetchone()[0]

        for it in p.items:
            cur.execute(
                """insert into presupuesto_items
                     (presupuesto_id, servicio_id, descripcion, modalidad, unidad, moneda,
                      precio_unitario, cantidad_estimada, cantidad_final, iva_pct,
                      estado, estado_proyecto, pct_avance, observaciones)
                   values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
                (p.db_id, id_servicio(it.servicio, it.fila, f"presupuesto {p.numero}"),
                 it.descripcion, it.modalidad, it.unidad, it.moneda,
                 it.precio_unitario, it.cantidad_estimada, it.cantidad_final, it.iva_pct,
                 it.estado, it.estado_proyecto, it.pct_avance, it.observaciones))
            it.db_id = cur.fetchone()[0]
            total_items += 1
    print(f"  presupuestos        {len(presupuestos):>6}")
    print(f"  presupuesto_items   {total_items:>6}")

    # 9.3 Facturas + líneas
    por_numero = {norm(p.numero): p for p in presupuestos}
    lineas = 0
    for f in facturas:
        presup = None
        if f.presupuesto_numero:
            presup = por_numero.get(norm(f.presupuesto_numero))
            if presup is None:
                logs.add("facturas_huerfanas", f.fila, f.numero, f.presupuesto_numero)

        cur.execute(
            """insert into facturas
                 (numero, empresa_id, cliente_id, presupuesto_id, fecha, concepto, moneda,
                  tipo, base_sin_iva, iva_pct, estado, estado_pago, fecha_cobro, observaciones)
               values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) returning id""",
            (f.numero, id_empresa(f.empresa, f.fila, f"factura {f.numero}"), f.cliente.db_id,
             presup.db_id if presup else None, f.fecha, f.concepto, f.moneda, f.tipo,
             f.base_sin_iva, f.iva_pct, f.estado, f.estado_pago, f.fecha_cobro, f.observaciones))
        f.db_id = cur.fetchone()[0]

        if presup is None:
            continue

        # Imputación: un solo ítem -> línea por el total; si no, se matchea por servicio
        candidatos = [i for i in presup.items if i.moneda == f.moneda]
        if len(presup.items) == 1 and candidatos:
            objetivo = candidatos[0]
        else:
            match = [i for i in candidatos if norm(i.servicio) == norm(f.servicio)] \
                if f.servicio else []
            if len(match) != 1:
                logs.add("facturas_sin_imputar", f.numero, presup.numero,
                         "no se pudo matchear el ítem: imputar a mano desde la app"
                         if candidatos else "ningún ítem del presupuesto está en la moneda de la factura")
                continue
            objetivo = match[0]

        monto = (f.base_sin_iva * (1 + f.iva_pct / 100)).quantize(Decimal("0.01"))
        if monto <= 0:
            logs.add("facturas_sin_imputar", f.numero, presup.numero,
                     "factura sin monto: no se crea la línea")
            continue
        cur.execute(
            """insert into factura_lineas (factura_id, presupuesto_item_id, descripcion, monto)
               values (%s,%s,%s,%s)""",
            (f.db_id, objetivo.db_id, f.concepto or objetivo.servicio, monto))
        lineas += 1

    print(f"  facturas            {len(facturas):>6}")
    print(f"  factura_lineas      {lineas:>6}")


def verificar(cur) -> None:
    """Checksums de MIGRACION.md §7."""
    print("\nVerificación:")
    cur.execute("""
        select 'clientes' t, count(*) from clientes
        union all select 'presupuestos', count(*) from presupuestos
        union all select 'presupuesto_items', count(*) from presupuesto_items
        union all select 'facturas', count(*) from facturas
        union all select 'factura_lineas', count(*) from factura_lineas
    """)
    for t, n in cur.fetchall():
        print(f"  {t:<20} {n:>6}")

    cur.execute("select moneda, sum(total) from facturas where estado <> 'Anulada' group by moneda order by moneda")
    print("  facturado por moneda:")
    for m, s in cur.fetchall():
        print(f"    {m}  {s:>18,.2f}")

    cur.execute("select count(*) from facturas where presupuesto_id is null")
    print(f"  facturas sin presupuesto (esperable, organismos): {cur.fetchone()[0]}")

    cur.execute("""
        select count(*) from presupuestos p
        where p.estado = 'Aceptado'
          and not exists (select 1 from facturas f where f.presupuesto_id = p.id)
    """)
    print(f"  presupuestos aceptados sin factura:               {cur.fetchone()[0]}")


# ============================================================
# 10. Main
# ============================================================

def main() -> int:
    ap = argparse.ArgumentParser(description="Migra la planilla SEGUIMIENTO_TAU a PostgreSQL.")
    ap.add_argument("--presupuestos", type=Path, required=True,
                    help="CSV de la hoja PRESUPUESTOS")
    ap.add_argument("--facturas", type=Path,
                    help="CSV de la hoja FACTURAS (opcional)")
    ap.add_argument("--commit", action="store_true",
                    help="Persiste los cambios. Sin este flag hace ROLLBACK al final.")
    ap.add_argument("--reset", action="store_true",
                    help="Vacía las tablas de datos antes de cargar (no toca empresas/servicios).")
    ap.add_argument("--empresa-default", default="GRUPO TAU",
                    help="Empresa a usar cuando la fila no la trae (default: GRUPO TAU)")
    ap.add_argument("--logs", type=Path, default=Path("migracion_logs"),
                    help="Carpeta de reportes (default: ./migracion_logs)")
    args = ap.parse_args()

    load_dotenv()
    dsn = os.getenv("DATABASE_URL")
    if not dsn:
        print("Falta DATABASE_URL (ponelo en .env). Ver .env.example.", file=sys.stderr)
        return 2

    logs = Logs(args.logs)
    registro = RegistroClientes(logs)

    print("Leyendo archivos:")
    filas_p, cols_p = leer_csv(args.presupuestos, COLUMNAS_PRESUPUESTOS,
                               CAMPOS_OBLIGATORIOS_PRESUPUESTOS)
    print("\nArmando presupuestos:")
    presupuestos = construir_presupuestos(filas_p, cols_p, registro, logs, args.empresa_default)

    facturas: list[Factura] = []
    if args.facturas:
        print("\nLeyendo facturas:")
        filas_f, cols_f = leer_csv(args.facturas, COLUMNAS_FACTURAS,
                                   CAMPOS_OBLIGATORIOS_FACTURAS)
        facturas = construir_facturas(filas_f, cols_f, registro, logs, args.empresa_default)

    registro.detectar_dudosos()

    if logs.hay("presupuestos_inconsistentes") and args.commit:
        logs.volcar()
        print("\nHay IDs de presupuesto con empresa o cliente distinto entre sus filas.",
              file=sys.stderr)
        print("Corregilos en la planilla antes de correr con --commit "
              "(ver presupuestos_inconsistentes.csv).", file=sys.stderr)
        return 1

    print(f"\nEscribiendo en la base ({'COMMIT' if args.commit else 'dry-run'}):")
    conn = psycopg.connect(dsn, autocommit=False)
    try:
        with conn.cursor() as cur:
            if args.reset:
                cur.execute(f"truncate {', '.join(TABLAS_DATOS)} restart identity cascade")
                print("  tablas de datos vaciadas (--reset)")
            escribir(cur, presupuestos, facturas, registro, logs)
            verificar(cur)

        if args.commit:
            conn.commit()
            print("\nCOMMIT: los datos quedaron en la base.")
        else:
            conn.rollback()
            print("\nROLLBACK: dry-run, no se escribió nada. Revisá los reportes y "
                  "volvé a correr con --commit.")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
        logs.volcar()

    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ErrorMigracion as e:
        print(f"\nERROR: {e}", file=sys.stderr)
        sys.exit(1)
