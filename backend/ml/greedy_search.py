"""
ml/greedy_search.py
Objetivo: Motor de búsqueda heurística (Greedy Search) del ticket COM-8. Genera 3
propuestas de menú semanal (NutriMax, EconoMax, BalanceMax) combinando valor
nutricional y precio, respetando la rotación de clusters K-means (COM-5),
la variedad de platos y el presupuesto del comedor.
Historial:
COM-8 v1/v2/v3: días seleccionables, top-3 por categorías, FIX de formatos legacy.
COM-37 v2: regla de PRECIOS COMPLETOS para el flujo del comedor.
COM-37 v4/v5: validación de reglas de proteína VIGENTES (R1/R2 de K-means); costeo
sobre precios_insumos.py con equivalencias uso->gramos.
COM-37 v7: la predicción RF cuenta como fuente de precio válida para completitud;
fallback_ultima_fecha para días sin corrida del scraper.
COM-47 v3: la nutrición de recetas_almuerzo YA ESTÁ POR RACIÓN; se usa SIN dividir.
COM-50 v3: costeo sin fallback legacy y aislamiento por receta.
COM-59A: modelo autogestionado: recolección vía precio_venta_vigente; costo real
post-subsidio; auditoría de subsidio y margen semanal objetivo.
COM-60: prioridad Anemia Cero (cuota por deadline) y desempate Fe/S/.
COM-71: elegibilidad costeable, costeo por día, stock remanente y holgura FLEX.
COM-72: HOTFIX KeyError 'propuestas' y guarda anti-repetición intra-semana.
COM-61 / HU-11: variedad entre semanas (exclusión de platos del menú vigente anterior).
COM-74: comensales proyectados por día (IA + cocineras); costo con cocineras y
recolección solo pagantes.
COM-75 / v2: jerarquía única de precios y REGLA DEL DÍA DE COMPRA (mapa único replicado).
COM-103: rendimiento (lote de demanda + caché) y variedad entre variantes (exclusión dura).
COM-104: regeneración que siempre explora (top-K estocástico + reintento vs sesión previa).
COM-106 Parte 3 (este archivo): PRECIO DE VENTA POR COMEDOR.
    * cargar_parametros(cur, comedor_id=None): las tarifas Social/Afiliado/Normal se
      resuelven con precio_venta_vigente(..., comedor_id=comedor_id), de modo que la
      recolección proyectada de cada propuesta usa la tarifa PROPIA del comedor (o la
      global heredada si no tiene). El kwarg es aditivo: sin comedor_id el resultado es
      idéntico al legacy (precio global), preservando COM-59A/COM-75.
    * generar_tres_propuestas pasa su comedor_id a cargar_parametros.
Uso: Importado por routers/propuestas_menu.py.
Referencia: tickets COM-8 / COM-37 / COM-47 / COM-50 / COM-59 / COM-60 / COM-71 /
COM-72 / COM-61 / COM-74 / COM-75 / COM-103 / COM-104 / COM-106 (trazabilidad).
"""
import json
import hashlib
import random
from datetime import date, timedelta
from collections import Counter

from precios_insumos import (
    precios_por_gramo_por_insumo,
    mejor_opcion_ingrediente,
    gramos_por_unidad_estandar,
    gramos_por_unidad_compra,
    ingredientes_requieren_precio_manual,
)
from optimizador import predecir_precio_con_confianza
from subsidio_motor import (
    costo_con_subsidio,
    precio_venta_vigente,
    margen_semanal_objetivo,
    subsidio_gramos_del_mes,
    stock_remanente_mes,
)
from ai_engine import predecir_demanda_raciones
try:
    from ai_engine import predecir_demanda_lote
except ImportError:
    predecir_demanda_lote = None
try:
    from ml.kmeans_recetas import cargar_reglas_proteinas, _normalizar
except Exception:
    from kmeans_recetas import cargar_reglas_proteinas, _normalizar

# ==========================================
# METADATOS DE LAS 3 VARIANTES DE PONDERACIÓN
# ==========================================
VARIANTES = {
    'NUTRI': {
        'codigo': 'NUTRI',
        'etiqueta': '🩸 NutriMax',
        'descripcion': 'Prioriza combatir la anemia: máximo hierro y proteína.',
        'parametro': 'PLANIFICACION_VARIANTE_NUTRI_W',
    },
    'ECONO': {
        'codigo': 'ECONO',
        'etiqueta': '💰 EconoMax',
        'descripcion': 'Prioriza el presupuesto: menor costo por ración.',
        'parametro': 'PLANIFICACION_VARIANTE_ECONO_W',
    },
    'BALANCE': {
        'codigo': 'BALANCE',
        'etiqueta': '⚖️ BalanceMax',
        'descripcion': 'Balance óptimo entre nutrición y costo.',
        'parametro': 'PLANIFICACION_VARIANTE_BALANCE_W',
    },
}

DIAS_NOMBRE = ['Lunes', 'Martes', 'Miércoles', 'Jueves', 'Viernes', 'Sábado', 'Domingo']
CLAVES_PESOS = ['hierro', 'proteina', 'energia', 'precio', 'variedad']
TOLERANCIA_PRESUPUESTO = 1.05
CATEGORIAS_TOP_INGREDIENTE = ('Vegetales y Hortalizas', 'Frutas', 'Proteinas')
DIAS_DEFAULT = [1, 2, 3, 4, 5]
PREFIJO_CLUSTER_ANEMIA = 'Anti-Anemia'
FLEX_DIA_MIN = 1.0
FLEX_DIA_DEFAULT = 2.0
COCINERAS_DEFAULT = 20
# COM-104: exploración estocástica del Pase 1 y reintentos vs sesión previa
K_AZAR = 3
PESOS_AZAR = [0.6, 0.25, 0.15]
MAX_REINTENTOS_VARIEDAD = 3


# ==========================================
# UTILIDADES
# ==========================================
def _lunes_de(fecha_referencia: date) -> date:
    return fecha_referencia - timedelta(days=fecha_referencia.weekday())


def _z(valor, minimo, maximo):
    if maximo == minimo:
        return 0.5
    return (float(valor) - minimo) / (maximo - minimo)


def _jitter_weights(base: dict, seed: int, idx_variante: int) -> dict:
    """
    COM-103/104: jitter determinista ±0.15 por (seed, variante). Con los pesos NUTRI y
    BALANCE tan parecidos, el jitter solo no garantiza menús distintos; la exclusión dura
    entre variantes y el top-K estocástico hacen el resto.
    """
    if not isinstance(base, dict):
        base = {}
    out = {}
    for i, clave in enumerate(CLAVES_PESOS):
        delta = (((seed or 0) * 7 + idx_variante * 13 + i * 5) % 31) - 15
        out[clave] = max(0.0, float(base.get(clave, 0.0)) + delta * 0.01)
    total = sum(out.values()) or 1.0
    return {k: round(v / total, 4) for k, v in out.items()}


# ==========================================
# CARGA DE PARÁMETROS Y CONTEXTO
# ==========================================
def cargar_parametros(cur, comedor_id=None) -> dict:
    """
    Lee los parámetros COM-8 y los comensales por tipo.
    COM-59A: los PRECIOS DE VENTA se resuelven con precio_venta_vigente().
    COM-106 Parte 3: se pasa `comedor_id` para usar la tarifa PROPIA del comedor (o la
    global heredada). Sin comedor_id el resultado es el precio global (legacy exacto).
    COM-60: cuota anti-anemia y desempate Fe/S/. COM-71: holgura FLEX. COM-74: cocineras.
    """
    cur.execute("""
        SELECT clave, valor FROM parametros_sistema
        WHERE clave LIKE 'PLANIFICACION_%'
           OR clave IN ('KMEANS_CUOTA_CLUSTER_FEO', 'KMEANS_FE_SO_DESEMPATE');
    """)
    p = {r['clave']: r['valor'] for r in cur.fetchall()}
    ponderaciones = {}
    for codigo, meta in VARIANTES.items():
        base = {}
        crudo = p.get(meta['parametro'], '{}')
        try:
            parsed = json.loads(crudo)
            if isinstance(parsed, dict):
                base = parsed
        except Exception:
            base = {}
        ponderaciones[codigo] = base
    rotacion = [1, 2, 4, 1, 3, 2, 4]
    try:
        parsed_rot = json.loads(p.get('PLANIFICACION_ROTACION_CLUSTERS', '[1,2,4,1,3,2,4]'))
        if isinstance(parsed_rot, list) and parsed_rot:
            rotacion = [int(x) for x in parsed_rot]
    except Exception:
        pass
    try:
        cuota_feo = int(float(p.get('KMEANS_CUOTA_CLUSTER_FEO', 2)))
    except Exception:
        cuota_feo = 2
    desempate_fe_so = str(p.get('KMEANS_FE_SO_DESEMPATE', 'true')).strip().lower() in ('true', '1', 'si', 'sí')
    try:
        flex_dia = float(p.get('PLANIFICACION_FLEX_DIA', FLEX_DIA_DEFAULT))
    except Exception:
        flex_dia = FLEX_DIA_DEFAULT
    if flex_dia < FLEX_DIA_MIN:
        flex_dia = FLEX_DIA_MIN
    try:
        cocineras = int(float(p.get('PLANIFICACION_COCINERAS', COCINERAS_DEFAULT)))
    except Exception:
        cocineras = COCINERAS_DEFAULT
    return {
        'dias': int(float(p.get('PLANIFICACION_DIAS_SEMANA', 7))),
        'rotacion': rotacion,
        'ponderaciones': ponderaciones,
        'com_social': int(float(p.get('PLANIFICACION_COMENSALES_SOCIAL', 22))),
        'com_afiliado': int(float(p.get('PLANIFICACION_COMENSALES_AFILIADO', 48))),
        'com_normal': int(float(p.get('PLANIFICACION_COMENSALES_NORMAL', 50))),
        # COM-59A (trazabilidad): lectura anterior de parámetros fijos, comentada:
        # 'precio_social': float(p.get('PRECIO_SOCIAL', 0)),
        # 'precio_afiliado': float(p.get('PRECIO_AFILIADO', 3)),
        # 'precio_normal': float(p.get('PRECIO_NORMAL', 5)),
        # COM-106 Parte 3: tarifa del comedor consultado (propia o global heredada).
        'precio_social': precio_venta_vigente(cur, 'Social', comedor_id=comedor_id),
        'precio_afiliado': precio_venta_vigente(cur, 'Afiliado', comedor_id=comedor_id),
        'precio_normal': precio_venta_vigente(cur, 'Normal', comedor_id=comedor_id),
        'cuota_feo': cuota_feo,
        'desempate_fe_so': desempate_fe_so,
        'flex_dia': flex_dia,
        'cocineras': cocineras,
    }


# ==========================================
# COM-74 + COM-103: COMENSALES PROYECTADOS POR DÍA (IA + cocineras)
# ==========================================
def _limites_ia(cur):
    cur.execute("SELECT clave, valor FROM parametros_sistema WHERE clave LIKE 'IA_%';")
    p = {r['clave']: r['valor'] for r in cur.fetchall()}
    limites_minimos = {
        'SOCIAL': int(float(p.get('IA_MIN_SOCIAL', 15))),
        'AFILIADO': int(float(p.get('IA_MIN_AFILIADO', 35))),
        'NORMAL': int(float(p.get('IA_MIN_NORMAL', 80))),
    }
    limites_finde = {
        'SOCIAL': int(float(p.get('IA_FINDE_SOCIAL', 10))),
        'AFILIADO': int(float(p.get('IA_FINDE_AFILIADO', 20))),
        'NORMAL': int(float(p.get('IA_FINDE_NORMAL', 30))),
    }
    return limites_minimos, limites_finde


def _comensales_por_dia(cur, params, fecha_inicio, dias) -> dict:
    """
    COM-74 + COM-103: comensales por día de cocina. Con predecir_demanda_lote se predice
    todo en un solo entrenamiento cacheado; si no, bucle por día. Fallback a parámetros
    estáticos con fuente_comensales='parametro'.
    """
    limites_minimos, limites_finde = _limites_ia(cur)
    fechas = [fecha_inicio + timedelta(days=d - 1) for d in dias]
    preds = {}
    if predecir_demanda_lote is not None:
        try:
            preds = predecir_demanda_lote(fechas, limites_minimos, limites_finde, cur=cur) or {}
        except Exception as e:
            print(f"[COM-103] Predicción por lote falló; caigo al bucle por día: {e}")
            preds = {}
    out = {}
    for d, fd in zip(dias, fechas):
        pred = preds.get(fd.isoformat())
        if pred is None and predecir_demanda_lote is None:
            try:
                pred = predecir_demanda_raciones(
                    fd.weekday(), fd.day, limites_minimos, limites_finde, cur=cur)
            except Exception as e:
                print(f"[COM-74] Predicción de comensales falló para {fd}: {e}")
                pred = None
        if pred:
            prediccion = pred['prediccion']
            soc, afi, nor = int(prediccion[0]), int(prediccion[1]), int(prediccion[2])
            fuente = 'prediccion_ia'
        else:
            soc, afi, nor = params['com_social'], params['com_afiliado'], params['com_normal']
            fuente = 'parametro'
        coc = params['cocineras']
        out[d] = {
            'social': soc, 'afiliado': afi, 'normal': nor, 'cocineras': coc,
            'total': soc + afi + nor + coc,
            'pagantes': soc + afi + nor,
            'fuente': fuente,
            'fecha': fd.isoformat(),
        }
    return out


def _cargar_equivalencias(cur):
    cur.execute("""
        SELECT ingrediente_id, insumo_id, unidad_uso_id, gramos_por_unidad_uso
        FROM ingredientes_equivalencias
        WHERE estado_activo = TRUE;
    """)
    return {(r['ingrediente_id'], r['insumo_id'], r['unidad_uso_id']):
            float(r['gramos_por_unidad_uso']) for r in cur.fetchall()}


def _opcion_con_prediccion(cur, ing_id, fecha, precios_insumo, peso_estimado_g):
    """
    COM-37 v7 + COM-75: mejor opción con la jerarquía única; el bloque RF explícito es
    doble seguro si el mapa viniera vacío. COM-103: se beneficia de la caché de RF.
    """
    opc = mejor_opcion_ingrediente(cur, ing_id, fecha, precios_insumo)
    if opc:
        return opc
    cur.execute("""
        SELECT ins.id, ins.nombre, ins.origen,
               um.abreviatura, um.tipo_magnitud, um.factor_a_base
        FROM insumos ins
        JOIN unidades_medida um ON um.id = ins.unidad_medida_id
        WHERE ins.ingrediente_id = %s;
    """, (ing_id,))
    mejor = None
    for ins in cur.fetchall():
        pred, conf, ok = predecir_precio_con_confianza(ins['id'], fecha, None, cur)
        if not (ok and pred):
            continue
        g_compra = gramos_por_unidad_compra(
            ins['abreviatura'], ins['tipo_magnitud'], ins['factor_a_base'], peso_estimado_g)
        if g_compra <= 0:
            continue
        ppg = float(pred) / g_compra
        if mejor is None or ppg < mejor['ppg']:
            mejor = {
                'insumo_id': ins['id'], 'insumo_nombre': ins['nombre'], 'origen': ins['origen'],
                'ppg': ppg, 'fuente': 'PREDICHO',
                'detalle': f"S/ {pred} por {ins['abreviatura']} (PREDICHO {conf}%)",
            }
    return mejor


def _cargar_recetas_cluster(cur):
    """Recetas del modelo activo con nutrición por ración y flag costeable (COM-71)."""
    cur.execute("SELECT id FROM kmeans_modelos WHERE activo = TRUE ORDER BY id DESC LIMIT 1;")
    fila = cur.fetchone()
    if not fila:
        return [], None
    modelo_id = fila['id']
    cur.execute("""
        SELECT rc.receta_id, rc.cluster_codigo, rc.cluster_etiqueta,
               COALESCE(rc.costeable, TRUE) AS costeable,
               r.nombre,
               COALESCE(NULLIF(r.raciones, 0), 4) AS raciones,
               r.hierro_mg, r.proteina_g, r.energia_kcal
        FROM recetas_clusters rc
        JOIN recetas_almuerzo r ON r.id = rc.receta_id
        WHERE rc.modelo_id = %s;
    """, (modelo_id,))
    recetas = []
    for r in cur.fetchall():
        if r['energia_kcal'] is None:
            continue
        recetas.append({
            'receta_id': r['receta_id'], 'nombre': r['nombre'],
            'cluster_codigo': r['cluster_codigo'], 'cluster_etiqueta': r['cluster_etiqueta'],
            'costeable': bool(r['costeable']), 'raciones': float(r['raciones']),
            'hierro_mg': float(r['hierro_mg'] or 0), 'proteina_g': float(r['proteina_g'] or 0),
            'energia_kcal': float(r['energia_kcal'] or 0),
            'costo_racion': 0.0, 'costo_racion_bruto': 0.0, 'ahorro_subsidio_racion': 0.0,
            'fe_por_sol': 0.0, 'precio_completo': False, 'ingredientes_sin_precio': [],
            'ingredientes': [], 'repetida_semana_previa': False,
        })
    return recetas, modelo_id


# ==========================================
# COM-61 (HU-11): MENÚ DE LA SEMANA ANTERIOR
# ==========================================
def _recetas_semana_anterior(cur, comedor_id: int, fecha_inicio: date):
    cur.execute("""
        SELECT ps.id, ps.fecha_referencia
        FROM presupuesto_semanal ps
        WHERE ps.comedor_id = %s AND ps.estado = 'VIGENTE' AND ps.fecha_referencia < %s
        ORDER BY ps.fecha_referencia DESC, ps.id DESC LIMIT 1;
    """, (comedor_id, fecha_inicio))
    fila = cur.fetchone()
    if not fila:
        return set(), None
    cur.execute("""
        SELECT DISTINCT pd.receta_id FROM planificacion_dia pd
        WHERE pd.presupuesto_semanal_id = %s AND pd.receta_id IS NOT NULL;
    """, (fila['id'],))
    return {r['receta_id'] for r in cur.fetchall()}, fila['fecha_referencia']


# ==========================================
# COM-104: MENÚS DE LA ÚLTIMA SESIÓN (reintento de variedad)
# ==========================================
def _menus_sesion_previa(cur, comedor_id: int, sesion_id_actual: str) -> dict:
    cur.execute("""
        SELECT sesion_id FROM planificaciones_candidatas
        WHERE comedor_id = %s AND sesion_id <> %s
        ORDER BY fecha DESC, id DESC LIMIT 1;
    """, (comedor_id, sesion_id_actual))
    fila = cur.fetchone()
    if not fila:
        return {}
    cur.execute("""
        SELECT variante, menu FROM planificaciones_candidatas
        WHERE sesion_id = %s ORDER BY id;
    """, (fila['sesion_id'],))
    out = {}
    for r in cur.fetchall():
        menu = r['menu'] if isinstance(r['menu'], list) else (r['menu'] or [])
        out[r['variante']] = [d.get('receta_id') for d in menu]
    return out


# ==========================================
# COM-71 + COM-75 v2: MAPEO DE COSTOS CON STOCK REMANENTE
# ==========================================
def _mapa_costos_dia(cur, recetas, fecha: date, comedor_id=None, stock_override=None,
                     precios_insumo=None):
    ids = [r['receta_id'] for r in recetas]
    if not ids:
        return {}
    if precios_insumo is None:
        precios_insumo = precios_por_gramo_por_insumo(cur, fecha, fallback_ultima_fecha=True)
    eq_map = _cargar_equivalencias(cur)
    opciones_cache = {}

    def _opcion(ing_id, peso_estimado_g):
        if ing_id not in opciones_cache:
            opciones_cache[ing_id] = _opcion_con_prediccion(
                cur, ing_id, fecha, precios_insumo, peso_estimado_g)
        return opciones_cache[ing_id]

    cur.execute("""
        SELECT ri.receta_id, ri.ingrediente_id, ri.cantidad_requerida,
               ri.unidad_medida_id AS unidad_uso_id,
               um.abreviatura AS unidad_abrev, um.tipo_magnitud, um.factor_a_base,
               ing.peso_estimado_g, ing.nombre AS ing_nombre, ca.nombre AS categoria
        FROM receta_ingrediente ri
        JOIN unidades_medida um ON um.id = ri.unidad_medida_id
        JOIN ingredientes ing ON ing.id = ri.ingrediente_id
        LEFT JOIN categorias_alimentos ca ON ca.id = ing.categoria_id
        WHERE ri.receta_id = ANY(%s);
    """, (ids,))
    costo_acum, nombres_acum, lineas_tot, lineas_con_precio = {}, {}, {}, {}
    sin_precio_nom, lineas_detalle = {}, {}
    for fila in cur.fetchall():
        rid = fila['receta_id']
        lineas_tot[rid] = lineas_tot.get(rid, 0) + 1
        opc = _opcion(fila['ingrediente_id'], fila['peso_estimado_g'])
        if opc is None:
            sin_precio_nom.setdefault(rid, []).append(fila['ing_nombre'])
        else:
            g = eq_map.get((fila['ingrediente_id'], opc['insumo_id'], fila['unidad_uso_id']))
            if g is None:
                g = gramos_por_unidad_estandar(
                    fila['unidad_abrev'], fila['tipo_magnitud'],
                    fila['factor_a_base'], fila['peso_estimado_g'])
            gramos = g * float(fila['cantidad_requerida'])
            costo_linea = gramos * opc['ppg']
            costo_acum[rid] = costo_acum.get(rid, 0.0) + costo_linea
            lineas_con_precio[rid] = lineas_con_precio.get(rid, 0) + 1
            lineas_detalle.setdefault(rid, []).append({
                'ingrediente_id': fila['ingrediente_id'],
                'gramos_totales': gramos, 'costo_parcial': costo_linea,
            })
        nombres_acum.setdefault(rid, []).append({
            'nombre': fila['ing_nombre'], 'categoria': fila['categoria'] or '',
        })
    mapa = {}
    for r in recetas:
        rid = r['receta_id']
        raciones = r['raciones'] or 4.0
        lineas = lineas_detalle.get(rid, [])
        total_bruto = costo_acum.get(rid, 0.0)
        bruto_racion = total_bruto / raciones
        ahorro_racion, real_racion, n_subv = 0.0, bruto_racion, 0
        if comedor_id is not None and lineas:
            res_sub = costo_con_subsidio(cur, comedor_id, fecha, lineas,
                                         stock_inicial=stock_override)
            real_racion = res_sub['costo_total'] / raciones
            ahorro_racion = bruto_racion - real_racion
            n_subv = sum(1 for l in res_sub['detalle'] if l.get('subvencionado'))
        tot, conp = lineas_tot.get(rid, 0), lineas_con_precio.get(rid, 0)
        mapa[rid] = {
            'costo_racion_bruto': round(bruto_racion, 2),
            'costo_racion': round(real_racion, 2),
            'ahorro_subsidio_racion': round(ahorro_racion, 2),
            'lineas_subvencionadas': n_subv,
            'fe_por_sol': round(r['hierro_mg'] / real_racion, 4) if real_racion > 0 else 0.0,
            'detalle_gramos_racion': {l['ingrediente_id']: (l['gramos_totales'] / raciones) for l in lineas},
            'ingredientes': nombres_acum.get(rid, []),
            'precio_completo': (tot > 0 and conp == tot),
            'ingredientes_sin_precio': sorted(set(sin_precio_nom.get(rid, []))),
        }
    return mapa


def _costear_recetas(cur, recetas, fecha: date, comedor_id=None):
    mapa = _mapa_costos_dia(cur, recetas, fecha, comedor_id, stock_override=None)
    for r in recetas:
        r.update(mapa.get(r['receta_id'], {}))


# ==========================================
# COM-37 v4/v5: REGLAS DE PROTEÍNA VIGENTES
# ==========================================
def _validar_reglas_proteinas_vigentes(cur, recetas):
    re_permitida, re_vetada, _, _ = cargar_reglas_proteinas(cur)
    validas, excluidas = [], []
    for r in recetas:
        tiene_permitida, tiene_vetada = False, False
        for ing in r['ingredientes']:
            nombre = ing.get('nombre') if isinstance(ing, dict) else ing
            nn = _normalizar(nombre)
            if not nn:
                continue
            if re_permitida.search(nn):
                tiene_permitida = True
            elif re_vetada.search(nn):
                tiene_vetada = True
        if tiene_permitida and not tiene_vetada:
            validas.append(r)
        else:
            detalles = []
            if not tiene_permitida:
                detalles.append('sin_proteina_permitida')
            if tiene_vetada:
                detalles.append('contiene_ingrediente_vetado')
            excluidas.append({'receta_id': r['receta_id'], 'nombre': r['nombre'],
                              'motivo': 'no_cumple_reglas_proteina_vigentes', 'detalle': detalles})
    return validas, excluidas


def _minmax(recetas) -> dict:
    if not recetas:
        return {k: (0, 1) for k in ('hierro', 'proteina', 'energia', 'precio')}
    return {
        'hierro': (min(r['hierro_mg'] for r in recetas), max(r['hierro_mg'] for r in recetas)),
        'proteina': (min(r['proteina_g'] for r in recetas), max(r['proteina_g'] for r in recetas)),
        'energia': (min(r['energia_kcal'] for r in recetas), max(r['energia_kcal'] for r in recetas)),
        'precio': (min(r['costo_racion'] for r in recetas), max(r['costo_racion'] for r in recetas)),
    }


def _codigos_anti_anemia(recetas_por_cluster) -> set:
    return {codigo for codigo, filas in recetas_por_cluster.items()
            if filas and str(filas[0].get('cluster_etiqueta') or '').startswith(PREFIJO_CLUSTER_ANEMIA)}


# ==========================================
# SCORING GREEDY
# ==========================================
def _score(rec, pesos, mm, usada: bool) -> float:
    s = (pesos.get('hierro', 0) * _z(rec['hierro_mg'], *mm['hierro']) +
         pesos.get('proteina', 0) * _z(rec['proteina_g'], *mm['proteina']) +
         pesos.get('energia', 0) * _z(rec['energia_kcal'], *mm['energia']) -
         pesos.get('precio', 0) * _z(rec['costo_racion'], *mm['precio']))
    if not usada:
        s += pesos.get('variedad', 0)
    return s


def _generar_menu_variante(recetas_por_cluster, todas, pesos, params,
                           presupuesto_semanal, fecha_inicio, dias,
                           costos_por_dia, comensales_por_dia, permitir_repetidos=False,
                           recetas_excluidas_sesion=None,
                           seed=0, idx_variante=0, azar_offset=0):
    """
    Greedy por día con cuota Anemia Cero, holgura FLEX, frescura COM-61, exclusión dura
    entre variantes (COM-103) y top-K estocástico + (COM-104).
    """
    comensales_por_dia = comensales_por_dia or {}
    recetas_excluidas_sesion = set(recetas_excluidas_sesion or [])
    usadas, menu, acumulado, sobrepaso, conteo_anemia = set(), [], 0.0, False, 0
    anemia_codes = _codigos_anti_anemia(recetas_por_cluster)
    cuota = int(params.get('cuota_feo', 2))
    desempate = bool(params.get('desempate_fe_so', True))
    flex = float(params.get('flex_dia', FLEX_DIA_DEFAULT))
    limite = presupuesto_semanal * TOLERANCIA_PRESUPUESTO

    for i, d in enumerate(dias):
        info_dia = costos_por_dia.get(d, {})
        costo_map = info_dia.get('mapa', {}) if isinstance(info_dia, dict) else {}
        stock_rem_aplicado = bool(info_dia.get('stock_remanente_aplicado', False)) if isinstance(info_dia, dict) else False
        fecha_precios = info_dia.get('fecha_precios') if isinstance(info_dia, dict) else None
        cd = comensales_por_dia.get(d) or {
            'social': params['com_social'], 'afiliado': params['com_afiliado'],
            'normal': params['com_normal'], 'cocineras': params.get('cocineras', COCINERAS_DEFAULT),
            'total': params['com_social'] + params['com_afiliado'] + params['com_normal'] + params.get('cocineras', COCINERAS_DEFAULT),
            'pagantes': params['com_social'] + params['com_afiliado'] + params['com_normal'],
            'fuente': 'parametro',
        }
        total_dia = cd['total']
        recoleccion_dia = (cd['social'] * params['precio_social'] +
                           cd['afiliado'] * params['precio_afiliado'] +
                           cd['normal'] * params['precio_normal'])

        def _merge(r):
            m = dict(r)
            m.update(costo_map.get(r['receta_id'], {}))
            return m
        elegibles = [
            _merge(r) for r in todas
            if r.get('costeable', True)
            and costo_map.get(r['receta_id'], {}).get('precio_completo', False)
            and costo_map.get(r['receta_id'], {}).get('costo_racion', 0) > 0
        ]
        mm = _minmax(elegibles) if elegibles else _minmax(todas)
        por_cluster_dia = {}
        for m in elegibles:
            por_cluster_dia.setdefault(m['cluster_codigo'], []).append(m)

        restantes = len(dias) - i
        faltante = cuota - conteo_anemia
        forzar_anemia = (faltante > 0 and restantes == faltante and bool(anemia_codes))
        cluster_obj = params['rotacion'][(d - 1) % len(params['rotacion'])]
        if forzar_anemia:
            cluster_forzado = next((c for c in params['rotacion'] if c in anemia_codes), None)
            if cluster_forzado is not None and por_cluster_dia.get(cluster_forzado):
                cluster_obj = cluster_forzado
        candidatas = list(por_cluster_dia.get(cluster_obj, [])) or list(elegibles)
        if not candidatas:
            continue

        if not permitir_repetidos:
            frescas = [c for c in candidatas if not c.get('repetida_semana_previa')]
            candidatas = frescas if frescas else candidatas

        repeticion_entre_variantes = False
        if recetas_excluidas_sesion:
            sin_excluir = [c for c in candidatas if c['receta_id'] not in recetas_excluidas_sesion]
            if sin_excluir:
                candidatas = sin_excluir
            else:
                repeticion_entre_variantes = True

        if forzar_anemia and all(c['receta_id'] in usadas for c in candidatas):
            sin_usar = [e for e in elegibles
                        if e['receta_id'] not in usadas
                        and (permitir_repetidos or not e.get('repetida_semana_previa'))]
            if not sin_usar:
                sin_usar = [e for e in elegibles if e['receta_id'] not in usadas]
            if sin_usar:
                candidatas = sin_usar

        candidatas.sort(key=lambda r: (
            _score(r, pesos, mm, r['receta_id'] in usadas),
            (r.get('fe_por_sol') or 0.0) if desempate else 0.0,
            r['receta_id'] not in usadas), reverse=True)

        share = (limite - acumulado) / restantes if restantes > 0 else limite
        cap_dia = share * flex

        def _guardia_repeticion(r):
            return not (r['receta_id'] in usadas and any(c['receta_id'] not in usadas for c in candidatas))

        elegida, flex_excedido_dia = None, False
        # COM-104: Pase 1 con top-K estocástico entre las que cumplen holgura y límite.
        aptas_dia = []
        for r in candidatas:
            if not _guardia_repeticion(r):
                continue
            costo_dia = r['costo_racion'] * total_dia
            if acumulado + costo_dia <= limite and costo_dia <= cap_dia:
                aptas_dia.append(r)
        if aptas_dia:
            if len(aptas_dia) == 1:
                elegida = aptas_dia[0]
            else:
                rng = random.Random(
                    (seed * 1000003) + (idx_variante * 97) + (i * 7) + (azar_offset * 7919))
                k = min(K_AZAR, len(aptas_dia))
                elegida = rng.choices(aptas_dia[:k], weights=PESOS_AZAR[:k], k=1)[0]
        if elegida is None:
            for r in candidatas:
                if not _guardia_repeticion(r):
                    continue
                costo_dia = r['costo_racion'] * total_dia
                if acumulado + costo_dia <= limite:
                    elegida = r
                    flex_excedido_dia = True
                    break
        if elegida is None:
            elegida = min(candidatas, key=lambda r: r['costo_racion'])
            if acumulado + elegida['costo_racion'] * total_dia > limite:
                sobrepaso = True

        costo_dia = round(elegida['costo_racion'] * total_dia, 2)
        acumulado += costo_dia
        usadas.add(elegida['receta_id'])
        es_anemia = elegida['cluster_codigo'] in anemia_codes
        if es_anemia:
            conteo_anemia += 1
        menu.append({
            'dia_semana': d, 'dia_nombre': DIAS_NOMBRE[(d - 1) % 7],
            'fecha': (fecha_inicio + timedelta(days=d - 1)).isoformat(),
            'receta_id': elegida['receta_id'], 'receta_nombre': elegida['nombre'],
            'cluster_codigo': elegida['cluster_codigo'], 'cluster_etiqueta': elegida['cluster_etiqueta'],
            'costo_racion': elegida['costo_racion'],
            'costo_racion_bruto': elegida.get('costo_racion_bruto', elegida['costo_racion']),
            'ahorro_subsidio': elegida.get('ahorro_subsidio_racion', 0.0),
            'es_anti_anemia': es_anemia, 'fe_por_sol': elegida.get('fe_por_sol', 0.0),
            'flex_cap_dia': round(cap_dia, 2), 'flex_excedido': flex_excedido_dia,
            'stock_remanente_aplicado': stock_rem_aplicado, 'costeable': True,
            'repite_semana_anterior': bool(elegida.get('repetida_semana_previa', False)),
            'repeticion_inevitable': bool(elegida.get('repetida_semana_previa', False)) and not permitir_repetidos,
            'repeticion_entre_variantes': repeticion_entre_variantes,
            'comensales_social': cd['social'], 'comensales_afiliado': cd['afiliado'],
            'comensales_normal': cd['normal'], 'comensales_cocinera': cd['cocineras'],
            'comensales_total': cd['total'], 'comensales_pagantes': cd['pagantes'],
            'fuente_comensales': cd['fuente'], 'fecha_precios_compra': fecha_precios,
            'costo_total_dia': costo_dia,
            'energia_kcal': round(elegida['energia_kcal'], 2),
            'proteina_g': round(elegida['proteina_g'], 2),
            'hierro_mg': round(elegida['hierro_mg'], 2),
            'recoleccion_proyectada': round(recoleccion_dia, 2),
        })
    return menu, sobrepaso, conteo_anemia


def _top_ingredientes(menu, ingredientes_por_id, n=3):
    contador, nombres_vistos = Counter(), {}
    for dia in menu:
        for ing in ingredientes_por_id.get(dia['receta_id'], []):
            if not isinstance(ing, dict):
                continue
            categoria = (ing.get('categoria') or '').strip()
            if categoria not in CATEGORIAS_TOP_INGREDIENTE:
                continue
            nombre = (ing.get('nombre') or '').strip()
            if not nombre:
                continue
            clave = nombre.lower()
            contador[clave] += 1
            nombres_vistos[clave] = nombre
    return [nombres_vistos[k] for k, _ in contador.most_common(n)]


# ==========================================
# API PÚBLICA DEL MOTOR
# ==========================================
def generar_tres_propuestas(cur, comedor_id: int, presupuesto_semanal: float,
                            creado_por_id: int, fecha_referencia: date = None,
                            seed: int = 0, dias_semana: list = None,
                            permitir_repetidos: bool = False):
    """
    Genera y persiste las 3 propuestas para los días de cocina indicados.
    COM-106 Parte 3: cargar_parametros recibe comedor_id para usar su tarifa de venta.
    """
    if presupuesto_semanal is None or float(presupuesto_semanal) <= 0:
        raise ValueError("El presupuesto semanal debe ser mayor a cero.")
    presupuesto_semanal = float(presupuesto_semanal)
    fecha_referencia = fecha_referencia or date.today()
    dias = sorted(set(int(d) for d in (dias_semana or DIAS_DEFAULT)))
    if not dias or any(d < 1 or d > 7 for d in dias):
        raise ValueError("Los días de cocina deben estar entre 1 (Lunes) y 7 (Domingo).")
    # COM-106 Parte 3: tarifas del comedor consultado (propia o global heredada).
    params = cargar_parametros(cur, comedor_id)
    recetas, modelo_id = _cargar_recetas_cluster(cur)
    if not recetas:
        raise ValueError(
            "No hay un modelo K-means activo con recetas aptas. Entrene el modelo en "
            "la pestaña 'Clusters K-Means' antes de generar propuestas de menú.")
    no_costeables = [r for r in recetas if not r.get('costeable', True)]
    seleccionables = [r for r in recetas if r.get('costeable', True)]

    fecha_inicio = _lunes_de(fecha_referencia)
    comensales_por_dia = _comensales_por_dia(cur, params, fecha_inicio, dias)

    dia_compra = min(dias)
    fecha_compra = fecha_inicio + timedelta(days=dia_compra - 1)

    meses = sorted({((fecha_inicio + timedelta(days=d - 1)).year,
                     (fecha_inicio + timedelta(days=d - 1)).month) for d in dias})
    stock_rem_por_mes, stock_full_por_mes = {}, {}
    for (yy, mm_) in meses:
        stock_rem_por_mes[(yy, mm_)] = stock_remanente_mes(cur, comedor_id, yy, mm_,
                                                           antes_de=fecha_inicio)
        stock_full_por_mes[(yy, mm_)] = subsidio_gramos_del_mes(cur, comedor_id, yy, mm_)
    rem_compra = stock_rem_por_mes.get((fecha_compra.year, fecha_compra.month), {})

    ids_recetas = [r['receta_id'] for r in seleccionables]
    insumos_relevantes = set()
    if ids_recetas:
        cur.execute("""
            SELECT DISTINCT ingrediente_id FROM receta_ingrediente WHERE receta_id = ANY(%s);
        """, (ids_recetas,))
        ing_ids = [r['ingrediente_id'] for r in cur.fetchall()]
        if ing_ids:
            cur.execute("SELECT id FROM insumos WHERE ingrediente_id = ANY(%s);", (ing_ids,))
            insumos_relevantes = {r['id'] for r in cur.fetchall()}

    try:
        precios_compra = precios_por_gramo_por_insumo(
            cur, fecha_compra, fallback_ultima_fecha=True,
            insumo_ids=insumos_relevantes or None) or {}
    except Exception as e:
        print(f"[COM-75 v2] No se pudo construir el mapa de precios de compra: {e}")
        precios_compra = {}

    try:
        requieren_manual = ingredientes_requieren_precio_manual(
            cur, fecha_compra, insumo_ids=insumos_relevantes or None,
            precios_mapa=precios_compra)
    except Exception as e:
        print(f"[COM-75] No se pudo diagnosticar precios manuales requeridos: {e}")
        requieren_manual = []

    mapa_unico = _mapa_costos_dia(cur, seleccionables, fecha_compra, comedor_id,
                                  stock_override=rem_compra, precios_insumo=precios_compra)
    costos_por_dia = {}
    for d in dias:
        costos_por_dia[d] = {
            'mapa': mapa_unico,
            'stock_remanente_aplicado': bool(rem_compra),
            'fecha_precios': fecha_compra.isoformat(),
        }

    primer_mapa = mapa_unico
    for r in seleccionables:
        r.update(primer_mapa.get(r['receta_id'], {}))

    seleccionables, excluidas_reglas = _validar_reglas_proteinas_vigentes(cur, seleccionables)
    if len(seleccionables) < len(dias):
        detalle_reglas = "; ".join(
            f"{e['nombre']} ({'/'.join(e['detalle'])})" for e in excluidas_reglas[:5])
        detalle_nc = "; ".join(
            f"{r['nombre']} (sin precio: {', '.join(r.get('ingredientes_sin_precio') or ['?'])[:60]})"
            for r in no_costeables[:5])
        raise ValueError(
            f"Solo hay {len(seleccionables)} recetas costeables y con reglas de proteína "
            f"vigentes; se requieren al menos {len(dias)} para cubrir los días seleccionados. "
            f"No costeables (R4 como flag, COM-71): {detalle_nc or 'ninguna'}. "
            f"Excluidas por reglas de proteína: {detalle_reglas or 'ninguna'}. "
            f"Cargue precios manuales en Gestión de Ingredientes (COM-37) o espere la "
            f"corrida del scraper; al completarse el precio la receta vuelve a ser "
            f"seleccionable SIN re-entrenar el modelo.")

    recetas_previas, fecha_previa = _recetas_semana_anterior(cur, comedor_id, fecha_inicio)
    for r in seleccionables:
        r['repetida_semana_previa'] = r['receta_id'] in recetas_previas

    recetas_por_cluster = {}
    for r in seleccionables:
        recetas_por_cluster.setdefault(r['cluster_codigo'], []).append(r)
    recetas_por_id = {r['receta_id']: r for r in seleccionables}
    marca = f"{comedor_id}|{fecha_inicio.isoformat()}|{creado_por_id}|{seed}|{'-'.join(map(str, dias))}"
    sesion_id = hashlib.sha256(marca.encode()).hexdigest()[:32]
    menus_previos = _menus_sesion_previa(cur, comedor_id, sesion_id)
    margen_objetivo = margen_semanal_objetivo(cur)
    propuestas = []
    usadas_sesion = set()

    for idx, (codigo, meta) in enumerate(VARIANTES.items()):
        pesos = _jitter_weights(params['ponderaciones'].get(codigo, {}), seed, idx)
        menu, sobrepaso, conteo_anemia = None, False, 0
        reintentos = 0
        ids_previos = menus_previos.get(codigo)
        for intento in range(MAX_REINTENTOS_VARIEDAD):
            menu, sobrepaso, conteo_anemia = _generar_menu_variante(
                recetas_por_cluster, seleccionables, pesos, params,
                presupuesto_semanal, fecha_inicio, dias, costos_por_dia,
                comensales_por_dia=comensales_por_dia,
                permitir_repetidos=permitir_repetidos,
                recetas_excluidas_sesion=usadas_sesion,
                seed=seed, idx_variante=idx, azar_offset=intento)
            reintentos = intento
            ids_menu = [d['receta_id'] for d in menu]
            if ids_previos is None or ids_menu != ids_previos:
                break
        usadas_sesion.update(d['receta_id'] for d in menu)

        costo_total = round(sum(d['costo_total_dia'] for d in menu), 2)
        recoleccion_total = round(sum(d['recoleccion_proyectada'] for d in menu), 2)
        consumo_por_mes = {}
        for d in menu:
            fd = date.fromisoformat(d['fecha'])
            clave_mes = (fd.year, fd.month)
            rec = recetas_por_id.get(d['receta_id'])
            if not rec:
                continue
            total_dia = d.get('comensales_total', params['com_social'] + params['com_afiliado'] + params['com_normal'])
            for ing_id, g_racion in (rec.get('detalle_gramos_racion') or {}).items():
                if ing_id in stock_rem_por_mes.get(clave_mes, {}):
                    consumo_por_mes.setdefault(clave_mes, {}).setdefault(ing_id, 0.0)
                    consumo_por_mes[clave_mes][ing_id] += g_racion * total_dia
        agotados_ids = set()
        for clave_mes, cons in consumo_por_mes.items():
            rem = stock_rem_por_mes.get(clave_mes, {})
            for ing_id, g in cons.items():
                if g > rem.get(ing_id, 0.0):
                    agotados_ids.add(ing_id)
        agotados_nombres = []
        if agotados_ids:
            cur.execute("SELECT nombre FROM ingredientes WHERE id = ANY(%s);", (sorted(agotados_ids),))
            agotados_nombres = [f['nombre'] for f in cur.fetchall()]
        ahorro_subsidio_semana = round(
            sum(d.get('ahorro_subsidio', 0.0) * d.get('comensales_total', 1) for d in menu), 2)
        margen_semana_pct = round(((recoleccion_total - costo_total) / costo_total) * 100, 2) \
            if costo_total else None
        cumple_margen = bool(margen_semana_pct is not None and
                             margen_semana_pct >= margen_objetivo * 100)
        dias_flex_excedido = sum(1 for d in menu if d.get('flex_excedido'))
        stock_rem_usado = any(bool(costos_por_dia[d].get('stock_remanente_aplicado')) for d in dias)
        repeticiones = [
            {'dia_nombre': d['dia_nombre'], 'receta_id': d['receta_id'],
             'receta_nombre': d['receta_nombre'],
             'inevitable': bool(d.get('repeticion_inevitable', False))}
            for d in menu if d.get('repite_semana_anterior')
        ]
        variedad_pct = round(100.0 * (len(menu) - len(repeticiones)) / len(menu), 1) if menu else 100.0
        dias_con_ia = sum(1 for d in menu if d.get('fuente_comensales') == 'prediccion_ia')
        total_comensales_prom = round(sum(d.get('comensales_total', 0) for d in menu) / max(len(menu), 1), 1)
        resumen = {
            'costo_total_semana': costo_total,
            'costo_racion_promedio': round(costo_total / max(sum(d.get('comensales_total', 0) for d in menu), 1), 2),
            'calorias_promedio_dia': round(sum(d['energia_kcal'] for d in menu) / max(len(menu), 1), 2),
            'hierro_promedio_dia': round(sum(d['hierro_mg'] for d in menu) / max(len(menu), 1), 2),
            'proteina_promedio_dia': round(sum(d['proteina_g'] for d in menu) / max(len(menu), 1), 2),
            'top_ingredientes': _top_ingredientes(menu, recetas_por_id, n=3),
            'presupuesto_semanal': presupuesto_semanal,
            'dias_seleccionados': dias,
            'total_comensales_dia': total_comensales_prom,
            'dias_con_prediccion_ia': dias_con_ia,
            'fecha_compra_insumos': fecha_compra.isoformat(),
            'dia_compra': dia_compra,
            'recoleccion_total_semana': recoleccion_total,
            'margen_proyectado': round(recoleccion_total - costo_total, 2),
            'dentro_de_presupuesto': not sobrepaso and costo_total <= presupuesto_semanal,
            'n_dias': len(menu),
            'costo_semana_sin_subsidio': round(costo_total + ahorro_subsidio_semana, 2),
            'ahorro_subsidio_semana': ahorro_subsidio_semana,
            'subsidio_agotado_semana': agotados_nombres,
            'margen_semanal_pct': margen_semana_pct,
            'margen_semanal_objetivo_pct': round(margen_objetivo * 100, 2),
            'cumple_margen_semanal': cumple_margen,
            'alerta_margen': None if cumple_margen else (
                f"El margen semanal proyectado ({margen_semana_pct}%) está por debajo del "
                f"objetivo ({margen_objetivo * 100:.0f}%). Revise precios de venta, el subsidio "
                f"del mes o aplique las sugerencias de ahorro del reporte."),
            'dias_anti_anemia': conteo_anemia,
            'cuota_anti_anemia': params['cuota_feo'],
            'cumple_cuota_anemia': bool(conteo_anemia >= params['cuota_feo']),
            'flex_dia': params['flex_dia'],
            'dias_con_flex_excedido': dias_flex_excedido,
            'stock_remanente_usado': stock_rem_usado,
            'recetas_no_costeables_omitidas': len(no_costeables),
            'semana_anterior_fecha': fecha_previa.isoformat() if fecha_previa else None,
            'n_recetas_semana_anterior': len(recetas_previas),
            'repeticiones_semana_anterior': repeticiones,
            'variedad_pct': variedad_pct,
            'permitir_repetidos': bool(permitir_repetidos),
            'repeticiones_entre_variantes': sum(1 for d in menu if d.get('repeticion_entre_variantes')),
            'reintentos_variedad': reintentos,
            # COM-106 Parte 3: tarifas usadas para la recolección (auditoría por comedor).
            'precios_venta_usados': {
                'Social': params['precio_social'],
                'Afiliado': params['precio_afiliado'],
                'Normal': params['precio_normal'],
            },
        }
        cur.execute("""
            INSERT INTO planificaciones_candidatas
                (comedor_id, sesion_id, variante, etiqueta, descripcion,
                 ponderacion, resumen, menu, creado_por_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id;
        """, (comedor_id, sesion_id, codigo, meta['etiqueta'], meta['descripcion'],
              json.dumps(pesos), json.dumps(resumen), json.dumps(menu), creado_por_id))
        candidata_id = cur.fetchone()['id']
        propuestas.append({
            'candidata_id': candidata_id, 'variante': codigo, 'etiqueta': meta['etiqueta'],
            'descripcion': meta['descripcion'], 'ponderacion': pesos,
            'resumen': resumen, 'menu': menu,
        })
    detalle_no_costeables = [
        {'receta_id': r['receta_id'], 'nombre': r['nombre'],
         'ingredientes_sin_precio': r.get('ingredientes_sin_precio', [])}
        for r in no_costeables
    ]
    return {
        'sesion_id': sesion_id, 'comedor_id': comedor_id,
        'semana_inicio': fecha_inicio.isoformat(), 'dias_seleccionados': dias,
        'modelo_kmeans_id': modelo_id, 'seed': seed,
        'fecha_compra_insumos': fecha_compra.isoformat(),
        'propuestas': propuestas,
        'recetas_con_precio_completo': len(seleccionables) + len(excluidas_reglas),
        'recetas_no_costeables': detalle_no_costeables,
        'recetas_excluidas_precio_incompleto': detalle_no_costeables,
        'recetas_excluidas_reglas_proteina': excluidas_reglas,
        'semana_anterior': {
            'fecha_referencia': fecha_previa.isoformat() if fecha_previa else None,
            'receta_ids': sorted(recetas_previas),
        },
        'permitir_repetidos': bool(permitir_repetidos),
        'comensales_por_dia': comensales_por_dia,
        'ingredientes_requieren_precio_manual': requieren_manual,
    }


# ==========================================
# CONSULTAS DE APOYO PARA EL ROUTER
# ==========================================
def obtener_candidatas_sesion(cur, sesion_id: str):
    cur.execute("""
        SELECT id, variante, etiqueta, descripcion, ponderacion, resumen, menu, estado, fecha
        FROM planificaciones_candidatas WHERE sesion_id = %s ORDER BY id;
    """, (sesion_id,))
    return cur.fetchall()


def obtener_candidata(cur, candidata_id: int):
    cur.execute("""
        SELECT id, comedor_id, sesion_id, variante, etiqueta, descripcion,
               ponderacion, resumen, menu, estado, creado_por_id, fecha
        FROM planificaciones_candidatas WHERE id = %s;
    """, (candidata_id,))
    return cur.fetchone()