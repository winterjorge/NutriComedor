"""
ml/monitoreo_municipal.py
Objetivo: COM-108b: capa de LECTURA EJECUTIVA del monitoreo municipal por zonas.
El usuario es gerencial, no técnico: este módulo devuelve SOLO KPIs de decisión
(raciones de hoy, esperado del plan vigente, avance %, recaudación, semáforo y
alertas en lenguaje natural con acción sugerida). Nada de métricas de modelo,
dispersiones ni curvas horarias (decisión del usuario: barra de progreso).
Reglas de negocio acordadas:
  * ESPERADO = planificación VIGENTE del día (presupuesto_semanal VIGENTE +
    planificacion_dia del día calendario consultado). Sin plan -> estado SIN_PLAN
    (gris) con alerta informativa, no se inventa un esperado.
  * Semáforo de avance: VERDE >= 90%, AMBAR 60-89%, ROJO < 60% (solo se exige
    avance pasado la hora de corte; el comedor opera 11:30-13:30 y el registro
    en línea no es continuo).
  * Alertas ejecutivas: sin_registro (posible no apertura), sub_atencion,
    tarifa_fuera_rango (recaudación por ración pagante fuera del rango de precios
    vigentes DEL COMEDOR, helper COM-106) y sin_plan (informativa).
  * Visibilidad: Admin de Sistemas y Administrativo global ven todo; el personal
    municipal ve los comedores del distrito de sus municipalidades; el personal
    de comedor ve solo sus comedores. Sin alcance -> 403 en el router.
Atribución de atenciones: se prefiere padron_diario.comedor_id (COM-108b); las
filas legacy NULL se infieren por comensales->usuario_comedor SOLO si la
membresía es inequívoca (un único comedor activo), sin duplicar filas.
Uso: Importado por routers/padron.py (endpoints delgados /monitoreo/*).
Referencia: ticket COM-108b (trazabilidad).
"""

from datetime import date, datetime, timedelta

from permisos import es_admin_sistema, es_administrativo_global
from subsidio_motor import precio_venta_vigente

# Umbrales del semáforo ejecutivo (diseño acordado con el usuario).
UMBRAL_VERDE_PCT = 90.0
UMBRAL_AMBAR_PCT = 60.0
# Tolerancias del control de tarifa promedio pagante vs precios vigentes.
TOL_TARIFA_MIN = 0.80
TOL_TARIFA_MAX = 1.20
# Prioridad para el semáforo agregado de una zona (el peor comedor manda).
PRIORIDAD_SEMAFORO = {"ROJO": 3, "AMBAR": 2, "VERDE": 1, "GRIS": 0}


def _ahora_peru():
    """Hora local del comedor (convención del proyecto: UTC-5, como fecha_registro)."""
    return datetime.utcnow() - timedelta(hours=5)


def _minutos_de_hhmm(texto, default):
    try:
        h, m = str(texto or default).split(":")
        return int(h) * 60 + int(m)
    except Exception:
        h, m = default.split(":")
        return int(h) * 60 + int(m)


def _horario_monitoreo(cur):
    cur.execute("""
        SELECT clave, valor FROM parametros_sistema
        WHERE clave IN ('MONITOREO_HORA_APERTURA', 'MONITOREO_HORA_CORTE');
    """)
    p = {r["clave"]: r["valor"] for r in cur.fetchall()}
    apertura = _minutos_de_hhmm(p.get("MONITOREO_HORA_APERTURA"), "11:30")
    corte = _minutos_de_hhmm(p.get("MONITOREO_HORA_CORTE"), "12:30")
    return apertura, corte


def _comedores_visibles(cur, usuario_id):
    """Comedores que el solicitante puede monitorear, con su zona de catálogo."""
    base = """
        SELECT c.id, c.nombre, c.zona_id, c.zona,
               z.nombre AS zona_nombre, z.tipo AS zona_tipo, c.distrito_id
        FROM comedores c
        LEFT JOIN zonas z ON z.id = c.zona_id
    """
    if es_admin_sistema(cur, usuario_id) or es_administrativo_global(cur, usuario_id):
        cur.execute(base + " ORDER BY c.nombre;")
        return cur.fetchall()
    cur.execute(
        base + """
        WHERE EXISTS (
                SELECT 1 FROM usuario_comedor uc
                WHERE uc.comedor_id = c.id AND uc.usuario_id = %s
                  AND uc.estado_activo = TRUE)
           OR EXISTS (
                SELECT 1 FROM usuario_municipalidad um
                JOIN municipalidades m ON m.id = um.municipalidad_id
                WHERE um.usuario_id = %s AND um.estado_activo = TRUE
                  AND m.distrito_id = c.distrito_id)
        ORDER BY c.nombre;
    """,
        (usuario_id, usuario_id),
    )
    return cur.fetchall()


def _kpis_padron_del_dia(cur, fecha, comedor_ids):
    """
    KPIs de atención del día por comedor. Dos consultas sin fan-out:
    (a) filas con comedor_id directo; (b) filas legacy NULL con inferencia
    inequívoca (comensal con un único comedor activo). Se suman en Python.
    """
    out = {
        cid: {
            "raciones": 0,
            "recaudacion": 0.0,
            "raciones_pagantes": 0,
            "recaudacion_pagantes": 0.0,
            "ultima_atencion": None,
        }
        for cid in comedor_ids
    }
    if not comedor_ids:
        return out
    cur.execute(
        """
        SELECT pd.comedor_id,
               SUM(pd.raciones)::int AS raciones,
               SUM(pd.monto_pagado) AS recaudacion,
               SUM(CASE WHEN pd.tipo_comensal_venta IN ('Afiliado','Normal')
                        THEN pd.raciones ELSE 0 END)::int AS raciones_pagantes,
               SUM(CASE WHEN pd.tipo_comensal_venta IN ('Afiliado','Normal')
                        THEN pd.monto_pagado ELSE 0 END) AS recaudacion_pagantes,
               MAX(pd.fecha_registro) AS ultima_atencion
        FROM padron_diario pd
        WHERE pd.fecha = %s AND pd.comedor_id = ANY(%s)
        GROUP BY pd.comedor_id;
    """,
        (fecha, list(comedor_ids)),
    )
    filas = list(cur.fetchall())
    cur.execute(
        """
        SELECT m.comedor_id,
               SUM(pd.raciones)::int AS raciones,
               SUM(pd.monto_pagado) AS recaudacion,
               SUM(CASE WHEN pd.tipo_comensal_venta IN ('Afiliado','Normal')
                        THEN pd.raciones ELSE 0 END)::int AS raciones_pagantes,
               SUM(CASE WHEN pd.tipo_comensal_venta IN ('Afiliado','Normal')
                        THEN pd.monto_pagado ELSE 0 END) AS recaudacion_pagantes,
               MAX(pd.fecha_registro) AS ultima_atencion
        FROM padron_diario pd
        JOIN (
            SELECT c.id AS comensal_id, MIN(uc.comedor_id) AS comedor_id
            FROM comensales c
            JOIN usuario_comedor uc ON uc.usuario_id = c.id AND uc.estado_activo = TRUE
            GROUP BY c.id
            HAVING COUNT(DISTINCT uc.comedor_id) = 1
        ) m ON m.comensal_id = pd.comensal_id
        WHERE pd.fecha = %s AND pd.comedor_id IS NULL AND m.comedor_id = ANY(%s)
        GROUP BY m.comedor_id;
    """,
        (fecha, list(comedor_ids)),
    )
    filas += list(cur.fetchall())
    for r in filas:
        cid = r["comedor_id"]
        if cid not in out:
            continue
        o = out[cid]
        o["raciones"] += int(r["raciones"] or 0)
        o["recaudacion"] += float(r["recaudacion"] or 0)
        o["raciones_pagantes"] += int(r["raciones_pagantes"] or 0)
        o["recaudacion_pagantes"] += float(r["recaudacion_pagantes"] or 0)
        ua = r["ultima_atencion"]
        if ua is not None and (
            o["ultima_atencion"] is None or ua > o["ultima_atencion"]
        ):
            o["ultima_atencion"] = ua
    for o in out.values():
        o["recaudacion"] = round(o["recaudacion"], 2)
        o["recaudacion_pagantes"] = round(o["recaudacion_pagantes"], 2)
        o["ultima_atencion"] = (
            o["ultima_atencion"].strftime("%H:%M")
            if o["ultima_atencion"] is not None
            else None
        )
    return out


def _esperado_del_dia(cur, fecha, comedor_ids):
    """
    ESPERADO = planificación VIGENTE del día (decisión del usuario). Para cada
    comedor, el plan VIGENTE cuya semana cubre la fecha y su planificacion_dia
    del día calendario exacto. DISTINCT ON prioriza la semana más reciente.
    """
    if not comedor_ids:
        return {}
    cur.execute(
        """
        SELECT DISTINCT ON (ps.comedor_id)
               ps.comedor_id, ps.id AS plan_id, ps.fecha_referencia,
               pd.dia, pd.dia_nombre, pd.nombre_receta,
               pd.total_comensales, pd.recoleccion_proyectada,
               pd.costo_racion, pd.costo_total,
               pd.comensales_social, pd.comensales_afiliado,
               pd.comensales_normal, pd.comensales_cocinera
        FROM presupuesto_semanal ps
        JOIN planificacion_dia pd ON pd.presupuesto_semanal_id = ps.id
        WHERE ps.estado = 'VIGENTE'
          AND ps.comedor_id = ANY(%s)
          AND pd.dia = (%s::date - ps.fecha_referencia) + 1
        ORDER BY ps.comedor_id, ps.fecha_referencia DESC, ps.id DESC;
    """,
        (list(comedor_ids), fecha),
    )
    out = {}
    for r in cur.fetchall():
        out[r["comedor_id"]] = {
            "plan_id": r["plan_id"],
            "semana": (
                r["fecha_referencia"].isoformat() if r["fecha_referencia"] else None
            ),
            "dia": r["dia"],
            "dia_nombre": r["dia_nombre"],
            "receta": r["nombre_receta"],
            "total_comensales": int(r["total_comensales"] or 0),
            "recoleccion_proyectada": float(r["recoleccion_proyectada"] or 0),
            "costo_racion": float(r["costo_racion"] or 0),
            "costo_total": float(r["costo_total"] or 0),
            "comensales_social": int(r["comensales_social"] or 0),
            "comensales_afiliado": int(r["comensales_afiliado"] or 0),
            "comensales_normal": int(r["comensales_normal"] or 0),
            "comensales_cocinera": int(r["comensales_cocinera"] or 0),
        }
    return out


def _rango_tarifas(cur, comedor_id):
    """Rango [min, max] de precios vigentes pagantes DEL COMEDOR (COM-106)."""
    valores = []
    for tipo in ("Afiliado", "Normal"):
        try:
            p = float(precio_venta_vigente(cur, tipo, comedor_id=comedor_id))
        except Exception:
            p = 0.0
        if p > 0:
            valores.append(p)
    if not valores:
        return None
    return min(valores), max(valores)


def _evaluar_comedor(
    cur, cid, kpi, esperado, es_hoy, ahora_min, apertura_min, corte_min
):
    """Semáforo + alertas ejecutivas de un comedor para el día consultado."""
    alertas = []
    raciones = kpi["raciones"]
    esperado_r = esperado["total_comensales"] if esperado else None
    avance = (
        round(raciones / esperado_r * 100.0, 1)
        if esperado_r and esperado_r > 0
        else None
    )

    if esperado is None:
        semaforo, estado = "GRIS", "SIN_PLAN"
        alertas.append(
            {
                "codigo": "sin_plan",
                "texto": "Sin planificación vigente para este día.",
                "accion": "Registrar o seleccionar el menú semanal del comedor.",
            }
        )
    elif raciones == 0:
        if es_hoy and ahora_min < apertura_min:
            semaforo, estado = "GRIS", "POR_ABRIR"
        elif es_hoy and ahora_min < corte_min:
            semaforo, estado = "AMBAR", "EN_CURSO"
        else:
            semaforo, estado = "ROJO", "SIN_REGISTRO"
            alertas.append(
                {
                    "codigo": "sin_registro",
                    "texto": "Sin registro de atenciones (posible no apertura).",
                    "accion": "Llamar al comedor para confirmar la apertura de hoy.",
                }
            )
    else:
        estado = "ATENDIENDO"
        if avance is None:
            semaforo = "VERDE"
        elif avance >= UMBRAL_VERDE_PCT:
            semaforo = "VERDE"
        elif avance >= UMBRAL_AMBAR_PCT:
            semaforo = "AMBAR"
        else:
            semaforo = "ROJO"
        if (
            avance is not None
            and avance < UMBRAL_AMBAR_PCT
            and (not es_hoy or ahora_min >= corte_min)
        ):
            alertas.append(
                {
                    "codigo": "sub_atencion",
                    "texto": f"Atendió {avance}% de lo planificado para este día.",
                    "accion": "Verificar la causa (feriado, falta de insumos o menor afluencia).",
                }
            )

    tarifa = None
    if kpi["raciones_pagantes"] > 0:
        tarifa = round(kpi["recaudacion_pagantes"] / kpi["raciones_pagantes"], 2)
        rango = _rango_tarifas(cur, cid)
        if rango and tarifa is not None:
            lo, hi = rango
            if tarifa < lo * TOL_TARIFA_MIN or tarifa > hi * TOL_TARIFA_MAX:
                alertas.append(
                    {
                        "codigo": "tarifa_fuera_rango",
                        "texto": (
                            f"Recaudación por ración pagante S/ {tarifa:.2f} fuera del "
                            f"rango configurado S/ {lo:.2f} - S/ {hi:.2f}."
                        ),
                        "accion": "Revisar el cobro y los precios de venta del comedor.",
                    }
                )
                if PRIORIDAD_SEMAFORO[semaforo] < PRIORIDAD_SEMAFORO["AMBAR"]:
                    semaforo = "AMBAR"

    return {
        "raciones_hoy": raciones,
        "raciones_esperadas": esperado_r,
        "avance_pct": avance,
        "recaudacion_hoy": kpi["recaudacion"],
        "tarifa_promedio_pagantes": tarifa,
        "ultima_atencion": kpi["ultima_atencion"],
        "semaforo": semaforo,
        "estado": estado,
        "alertas": alertas,
    }


def _contexto_dia(cur, usuario_id, fecha):
    """Visibles + KPIs + esperados + horario, compartidos por los 4 endpoints."""
    visibles = _comedores_visibles(cur, usuario_id)
    if not visibles:
        raise ValueError("Sin alcance: su perfil no tiene comedores para monitorear.")
    ids = [c["id"] for c in visibles]
    kpis = _kpis_padron_del_dia(cur, fecha, ids)
    esperados = _esperado_del_dia(cur, fecha, ids)
    apertura, corte = _horario_monitoreo(cur)
    ahora = _ahora_peru()
    es_hoy = fecha == date.today()
    ahora_min = ahora.hour * 60 + ahora.minute
    filas = []
    for c in visibles:
        ev = _evaluar_comedor(
            cur,
            c["id"],
            kpis[c["id"]],
            esperados.get(c["id"]),
            es_hoy,
            ahora_min,
            apertura,
            corte,
        )
        filas.append(
            {
                "comedor_id": c["id"],
                "comedor_nombre": c["nombre"],
                "zona_id": c["zona_id"] or 0,
                "zona_nombre": c["zona_nombre"] or "Sin zona asignada",
                "zona_tipo": c["zona_tipo"],
                "plan": esperados.get(c["id"]),
                **ev,
            }
        )
    return filas, ahora


def _peor_semaforo(semaforos):
    if not semaforos:
        return "GRIS"
    return max(semaforos, key=lambda s: PRIORIDAD_SEMAFORO.get(s, 0))


def _agregar(filas):
    con_plan = [f for f in filas if f["raciones_esperadas"]]
    esperado = sum(f["raciones_esperadas"] for f in con_plan)
    raciones = sum(f["raciones_hoy"] for f in filas)
    return {
        "comedores_total": len(filas),
        "comedores_activos": sum(1 for f in filas if f["raciones_hoy"] > 0),
        "raciones_hoy": raciones,
        "raciones_esperadas": esperado or None,
        "avance_pct": round(raciones / esperado * 100.0, 1) if esperado else None,
        "recaudacion_hoy": round(sum(f["recaudacion_hoy"] for f in filas), 2),
        "n_alertas": sum(len(f["alertas"]) for f in filas),
        "semaforo": _peor_semaforo([f["semaforo"] for f in filas]),
    }


def resumen_zonas(cur, usuario_id, fecha):
    """Nivel 1: tarjetas por zona (empeor primero, para priorizar la supervisión)."""
    filas, ahora = _contexto_dia(cur, usuario_id, fecha)
    buckets = {}
    for f in filas:
        b = buckets.setdefault(
            f["zona_id"],
            {
                "zona_id": f["zona_id"],
                "zona_nombre": f["zona_nombre"],
                "zona_tipo": f["zona_tipo"],
                "filas": [],
            },
        )
        b["filas"].append(f)
    zonas = []
    for b in buckets.values():
        agg = _agregar(b["filas"])
        zonas.append({k: v for k, v in b.items() if k != "filas"} | agg)
    zonas.sort(
        key=lambda z: (-PRIORIDAD_SEMAFORO.get(z["semaforo"], 0), z["zona_nombre"])
    )
    return {
        "fecha": fecha.isoformat(),
        "actualizado_a": ahora.isoformat(timespec="seconds"),
        "totales": _agregar(filas),
        "zonas": zonas,
    }


def detalle_zona(cur, usuario_id, zona_id, fecha):
    """Nivel 2: comedores de la zona (0 = sin zona asignada), peor avance primero."""
    filas, ahora = _contexto_dia(cur, usuario_id, fecha)
    de_zona = [f for f in filas if f["zona_id"] == int(zona_id)]
    if not de_zona:
        raise ValueError("La zona no existe o no tiene comedores en su alcance.")
    de_zona.sort(
        key=lambda f: (
            -PRIORIDAD_SEMAFORO.get(f["semaforo"], 0),
            f["avance_pct"] if f["avance_pct"] is not None else 999,
        )
    )
    return {
        "fecha": fecha.isoformat(),
        "actualizado_a": ahora.isoformat(timespec="seconds"),
        "zona_id": int(zona_id),
        "zona_nombre": de_zona[0]["zona_nombre"],
        "zona_tipo": de_zona[0]["zona_tipo"],
        "totales": _agregar(de_zona),
        "comedores": [{k: v for k, v in f.items() if k != "plan"} for f in de_zona],
    }


def _desglose_tipos(cur, fecha, comedor_id):
    cur.execute(
        """
        SELECT pd.tipo_comensal_venta AS tipo,
               SUM(pd.raciones)::int AS raciones,
               SUM(pd.monto_pagado) AS recaudacion
        FROM padron_diario pd
        WHERE pd.fecha = %s AND (
            pd.comedor_id = %s
            OR (pd.comedor_id IS NULL AND EXISTS (
                SELECT 1 FROM usuario_comedor uc
                WHERE uc.usuario_id = pd.comensal_id AND uc.comedor_id = %s
                  AND uc.estado_activo = TRUE))
        )
        GROUP BY pd.tipo_comensal_venta;
    """,
        (fecha, comedor_id, comedor_id),
    )
    out = {
        t: {"raciones": 0, "recaudacion": 0.0}
        for t in ("Social", "Afiliado", "Normal", "Cocinera")
    }
    for r in cur.fetchall():
        if r["tipo"] in out:
            out[r["tipo"]] = {
                "raciones": int(r["raciones"] or 0),
                "recaudacion": round(float(r["recaudacion"] or 0), 2),
            }
    return out


def _ultimas_atenciones(cur, fecha, comedor_id, limite=10):
    cur.execute(
        """
        SELECT to_char(pd.fecha_registro, 'HH24:MI') AS hora,
               pd.tipo_comensal_venta AS tipo, pd.raciones, pd.monto_pagado
        FROM padron_diario pd
        WHERE pd.fecha = %s AND (
            pd.comedor_id = %s
            OR (pd.comedor_id IS NULL AND EXISTS (
                SELECT 1 FROM usuario_comedor uc
                WHERE uc.usuario_id = pd.comensal_id AND uc.comedor_id = %s
                  AND uc.estado_activo = TRUE))
        )
        ORDER BY pd.id DESC
        LIMIT %s;
    """,
        (fecha, comedor_id, comedor_id, limite),
    )
    return [
        {
            "hora": r["hora"],
            "tipo": r["tipo"],
            "raciones": int(r["raciones"]),
            "monto": round(float(r["monto_pagado"] or 0), 2),
        }
        for r in cur.fetchall()
    ]


def dia_comedor(cur, usuario_id, comedor_id, fecha):
    """Nivel 3: detalle del día de un comedor (barra de progreso + últimas atenciones)."""
    filas, ahora = _contexto_dia(cur, usuario_id, fecha)
    f = next((x for x in filas if x["comedor_id"] == int(comedor_id)), None)
    if f is None:
        raise ValueError(
            "El comedor no existe o no pertenece a su alcance de monitoreo."
        )
    return {
        "fecha": fecha.isoformat(),
        "actualizado_a": ahora.isoformat(timespec="seconds"),
        "comedor_id": f["comedor_id"],
        "comedor_nombre": f["comedor_nombre"],
        "zona_id": f["zona_id"],
        "zona_nombre": f["zona_nombre"],
        "kpis": {
            k: f[k]
            for k in (
                "raciones_hoy",
                "raciones_esperadas",
                "avance_pct",
                "recaudacion_hoy",
                "tarifa_promedio_pagantes",
                "ultima_atencion",
                "semaforo",
                "estado",
            )
        },
        "plan_del_dia": f["plan"],
        "desglose_tipos": _desglose_tipos(cur, fecha, int(comedor_id)),
        "alertas": f["alertas"],
        "ultimas_atenciones": _ultimas_atenciones(cur, fecha, int(comedor_id)),
    }


def alertas_dia(cur, usuario_id, fecha):
    """Lista plana de alertas de los comedores visibles, peor primero."""
    filas, ahora = _contexto_dia(cur, usuario_id, fecha)
    filas.sort(key=lambda f: -PRIORIDAD_SEMAFORO.get(f["semaforo"], 0))
    alertas = []
    for f in filas:
        for a in f["alertas"]:
            alertas.append(
                {
                    "comedor_id": f["comedor_id"],
                    "comedor_nombre": f["comedor_nombre"],
                    "zona_id": f["zona_id"],
                    "zona_nombre": f["zona_nombre"],
                    "semaforo": f["semaforo"],
                    **a,
                }
            )
    return {
        "fecha": fecha.isoformat(),
        "actualizado_a": ahora.isoformat(timespec="seconds"),
        "total": len(alertas),
        "alertas": alertas,
    }
