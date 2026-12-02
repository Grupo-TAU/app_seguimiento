-- Casos reales tomados de SEGUIMIENTO_TAU para validar el modelo
begin;

insert into clientes (razon_social, rut, contacto) values
  ('Jorge Goñez', null, 'Jorge Goñez'),                                   -- 1
  ('BROU', '210465260012', 'Fabricio Sala'),                              -- 2
  ('Intendencia de Montevideo', '211763350018', null),                    -- 3
  ('Concreto', '219029600018', 'Gonzalo Boix');                           -- 4

-- Caso A: 26080 = UN presupuesto con CUATRO servicios (en el Excel son 4 filas)
insert into presupuestos (numero, empresa_id, cliente_id, fecha, obra_referencia, estado)
values ('26080', 3, 1, '2026-05-26', 'Arapey 1419 ap. 006', 'Enviado');

insert into presupuesto_items
  (presupuesto_id, servicio_id, descripcion, modalidad, moneda, precio_unitario, cantidad_estimada, estado)
values
  (1, 1,  'Inspección y diagnóstico de tubería', 'Cerrado', 'USD', 150.00, 1, 'Enviado'),
  (1, 3,  'Limpieza de tuberías',                'Cerrado', 'USD', 150.00, 1, 'Enviado'),
  (1, 5,  'Rehabilitación de tubería',           'Cerrado', 'USD', 1450.00, 1, 'Enviado'),
  (1, 12, 'Colocación de parche en tubería',     'Cerrado', 'USD', 490.00, 1, 'Enviado');

-- Caso B: 26020 BROU, modalidad Unitario, 18 parches, avance 55,56%
insert into presupuestos (numero, empresa_id, cliente_id, fecha, obra_referencia, estado, orden_compra)
values ('26020', 3, 2, '2026-03-05', 'sede 19 de junio', 'Aceptado', 'GEX 2025/51/13344');

insert into presupuesto_items
  (presupuesto_id, servicio_id, descripcion, modalidad, unidad, moneda,
   precio_unitario, cantidad_estimada, cantidad_final, estado, estado_proyecto, pct_avance)
values
  (2, 12, 'Parches sede 19 de junio', 'Unitario', 'un', 'USD',
   595.00, 18, 18, 'Aceptado', 'Avance facturable', 55.56);

-- Factura parcial contra ese ítem
insert into facturas (numero, empresa_id, cliente_id, presupuesto_id, fecha, concepto,
                      moneda, tipo, base_sin_iva, estado, estado_pago)
values ('220', 3, 2, 2, '2026-06-16', 'Parches avance 55,56%', 'USD', 'Avance', 5950.48,
        'Facturado', 'Pendiente');

insert into factura_lineas (factura_id, presupuesto_item_id, descripcion, monto)
values (1, 5, 'Avance 10 de 18 parches', 7259.58);

-- Caso C: factura directa sin presupuesto (IMM)
insert into facturas (numero, empresa_id, cliente_id, presupuesto_id, fecha, concepto,
                      moneda, tipo, base_sin_iva, estado, estado_pago)
values ('1429', 2, 3, null, '2026-08-11', 'Limpieza de boca de tormenta Municipio E',
        'UYU', 'Total', 1110000.00, 'Facturado', 'Pendiente');

-- Caso D: presupuesto cerrado y cobrado
insert into presupuestos (numero, empresa_id, cliente_id, fecha, obra_referencia, estado)
values ('26012', 2, 4, '2026-02-20', 'Limpieza colectores', 'Aceptado');

insert into presupuesto_items
  (presupuesto_id, servicio_id, descripcion, modalidad, unidad, moneda,
   precio_unitario, cantidad_estimada, cantidad_final, estado, estado_proyecto, pct_avance)
values (3, 8, 'Limpieza colectores', 'Unitario', 'hora', 'UYU',
        7000.00, 42.5, 42.5, 'Aceptado', 'Terminado', 100);

insert into facturas (numero, empresa_id, cliente_id, presupuesto_id, fecha, concepto,
                      moneda, tipo, base_sin_iva, estado, estado_pago, fecha_cobro)
values ('1259', 2, 4, 3, '2026-03-13', 'Limpieza colectores', 'UYU', 'Total',
        297500.00, 'Facturado', 'Pagado', '2026-04-13');

insert into factura_lineas (factura_id, presupuesto_item_id, descripcion, monto)
values (3, 6, 'Limpieza colectores 42,5 hs', 362950.00);

commit;
