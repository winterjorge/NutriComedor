"""
routers/planificacion.py
Objetivo: Endpoints para consultar planificaciones guardadas y generar listas de compras.
Historial:
Sprint 2: versión original (listar, detalle, lista-compras con filtro por día, eliminar).
COM-65: trazabilidad. El endpoint /lista-compras ya soporta ?dia=N para generar la
lista consolidada semanal o filtrada por un día específico. El frontend
(PlanificacionesView.jsx) fue corregido para leer data.lista_compras.
COM-67 v2: unidades reales de compra: puente unidad_receta -> gramos vía
ingredientes_equivalencias (o factor_a_base / peso_estimado_g) y conversión final a
la unidad de COMPRA del insumo (kg / L / und), agrupando por insumo.
COM-69: SOLUCIÓN B de subsidio en la lista de compras:
Nuevo parámetro opcional comedor_id. Con él, se lee el stock del subsidio del
mes de la planificación (subsidio_motor.subsidio_gramos_del_mes) y cada ítem se
cubre primero con ese stock: gramos_cubiertos = min(requerido, stock).
El costo estimado se calcula SOLO sobre los gramos que sí se compran
(requerido - cubierto) al mejor precio por gramo vigente
(precios_insumos.precios_por_gramo_por_ingrediente).
Cada ítem expone: subsidio_completo / subsidio_parcial / cantidad_subsidio /
costo_estimado / ahorro_subsidio_estimado, para que la UI muestre "SUBSIDIADO"
en rojo en lugar del precio cuando corresponda.
El resumen incluye el bloque 'subsidio' (mes, comedor, ahorro y costo total).
Regla v1 (documentada): la lista cubre contra el stock mensual COMPLETO; el
control acumulado entre semanas del mismo mes vive en el reporte de uso
(GET /subsidio/reporte-uso, COM-69), que alerta si el consumo supera el stock.
COM-75: FIX de correspondencia ingrediente->insumo y de precios:
* El insumo de cada ítem se toma de la EQUIVALENCIA ACTIVA (ingrediente + unidad
de uso de la receta), no del primer insumo por ID; fallback: insumo con
histórico de precio más reciente.
* El costo usa el precio del INSUMO ESPECÍFICO vinculado (precios_por_gramo_por_insumo,
jerarquía COM-75: scraper día > manual > RF > scraper último); fallback al mejor
precio del ingrediente solo si el insumo no está en el mapa.
* Los nombres se limpian del sufijo "(manual)" para presentación (_limpiar_nombre_insumo).
* Se expone 'ingredientes_requieren_precio_manual' (calculado UNA sola vez, no
dentro del bucle) para que la UI promptee asignar precio manual temporal a
insumos nuevos sin histórico.
* Cada ítem expone 'fuente_precio' para auditoría (SCRAPER_DIA / MANUAL_PERIODO /
PREDICHO / SCRAPER_ULTIMO / LEGACY_INGREDIENTE / None).
COM-75 v2: REGLA DEL DÍA DE COMPRA en la lista: los precios se resuelven UNA sola
vez para el MENOR DÍA planificado de la semana
(fecha_compra = fecha_referencia + min(dias) - 1) y se replican a todos los
ítems, coherente con el motor greedy. La RF se acota a los insumos de la lista
(insumo_ids) y el diagnóstico reutiliza el mismo mapa (precios_mapa), por lo que
la predicción corre una única vez por petición de lista.
COM-80: el FALLBACK de insumo (cuando no hay equivalencia activa) prefiere al
insumo marcado es_principal=TRUE del ingrediente antes que el criterio de
histórico más reciente, coherente con precios_insumos.mejor_opcion_ingrediente
y optimizador.calcular_costo_receta. Sin principal marcado, el orden legacy
(recencia de histórico) se conserva exactamente.
COM-107 (este archivo): AISLAMIENTO POR COMEDOR DE LA LISTA DE COMPRAS.
* El subsidio se resuelve SIEMPRE contra el comedor DUEÑO del plan
  (presupuesto_semanal.comedor_id), no contra el comedor que envíe el caller.
  Antes, un caller podía pedir la lista de un plan ajeno con su propio
  comedor_id y descontar SU subsidio sobre recetas de otro comedor.
* Validación de pertenencia: si el caller envía comedor_id y el plan tiene
  dueño conocido y distinto, se responde 403 (salvo Admin de Sistemas vía
  usuario_solicitante_id). Los planes legacy sin comedor_id conservan el
  comportamiento previo (subsidio del caller si lo envía).
* Auditoría explícita: el payload y el bloque 'subsidio' exponen comedor_id y
  comedor_nombre del dueño del plan.
* Scoping opcional y retrocompatible en listar / detalle / eliminar: aceptan
  comedor_id y usuario_solicitante_id opcionales; si se envían y el plan tiene
  dueño distinto, 403 (salvo Admin). Sin esos parámetros el comportamiento
  legacy se conserva para no romper consumidores actuales; el cierre total de
  estos tres endpoints queda como endurecimiento posterior opcional.
Trazabilidad: el formateo anterior sin subsidio queda comentado al final.
Uso: Registrado en main.py con prefijo /api/v1.
Referencia: tickets COM-65 / COM-67 / COM-69 / COM-75 / COM-75 v2 / COM-80 / COM-107.
"""
import math
from datetime import date, datetime, timedelta
from fastapi import APIRouter, Depends, HTTPException, Query
from psycopg2.extras import RealDictCursor
from database import get_db
# COM-69: stock del subsidio del mes (gramos/ml base por ingrediente)
from subsidio_motor import subsidio_gramos_del_mes
# COM-75: mapa jerarquizado por insumo + diagnóstico de insumos sin fuente de precio
from precios_insumos import (
    precios_por_gramo_por_insumo,
    ingredientes_requieren_precio_manual,
)
# COM-107: override de aislamiento para el Administrador de Sistemas
from permisos import es_admin_sistema

router = APIRouter(prefix="/planificaciones", tags=["Planificaciones"])


# ============================================================================
# COM-107: helper de aislamiento por comedor (retrocompatible)
# ============================================================================
def _validar_acceso_comedor(cur, plan_comedor_id, comedor_id, usuario_solicitante_id):
    """
    COM-107: valida que el caller pueda operar sobre un plan del comedor dueño.
    - Plan legacy sin comedor_id: se permite (comportamiento previo).
    - Admin de Sistemas (usuario_solicitante_id): se permite siempre.
    - Caller envía comedor_id distinto del dueño: 403.
    - Caller no envía contexto: se permite (legacy); el subsidio de la lista se
      resuelve igual contra el dueño del plan, no contra el caller.
    """
    if plan_comedor_id is None:
        return
    if usuario_solicitante_id and es_admin_sistema(cur, usuario_solicitante_id):
        return
    if comedor_id is not None and int(comedor_id) != int(plan_comedor_id):
        raise HTTPException(
            status_code=403,
            detail="Sin permiso: la planificación pertenece a otro comedor.")


def _nombre_comedor(cur, comedor_id):
    """COM-107: nombre del comedor dueño para auditoría del payload."""
    if comedor_id is None:
        return None
    cur.execute("SELECT nombre FROM comedores WHERE id = %s;", (comedor_id,))
    row = cur.fetchone()
    return row['nombre'] if row else None


@router.get("")
def listar_planificaciones(
    comedor_id: int = Query(None, description="COM-107: filtrar por comedor (opcional)"),
    db=Depends(get_db),
):
    """Lista planificaciones guardadas ordenadas por fecha de referencia descendente.
    COM-107: filtro opcional por comedor; sin él, comportamiento legacy (todas)."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        query = """
            SELECT
                ps.id,
                ps.fondo_total as presupuesto,
                ps.dias_operativos,
                ps.fecha_referencia,
                ps.costo_total_semana,
                ps.recoleccion_total_proyectada,
                ps.margen,
                ps.viable,
                ps.fecha_registro,
                ps.comedor_id,
                COUNT(pd.id) as total_dias
            FROM presupuesto_semanal ps
            LEFT JOIN planificacion_dia pd ON ps.id = pd.presupuesto_semanal_id
        """
        params = []
        if comedor_id is not None:
            query += " WHERE ps.comedor_id = %s"
            params.append(comedor_id)
        query += " GROUP BY ps.id ORDER BY ps.fecha_referencia DESC, ps.fecha_registro DESC"
        cur.execute(query, params)
        return cur.fetchall()
    finally:
        cur.close()


@router.get("/{planificacion_id}")
def obtener_planificacion_detalle(
    planificacion_id: int,
    comedor_id: int = Query(None, description="COM-107: contexto de comedor del caller"),
    usuario_solicitante_id: int = Query(None, description="COM-107: override Admin"),
    db=Depends(get_db),
):
    """Obtiene el detalle completo de una planificación específica.
    COM-107: valida pertenencia al comedor cuando el caller envía contexto."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute("""
            SELECT
                ps.id,
                ps.fondo_total as presupuesto,
                ps.dias_operativos,
                ps.fecha_referencia,
                ps.costo_total_semana,
                ps.recoleccion_total_proyectada,
                ps.margen,
                ps.viable,
                ps.fecha_registro,
                ps.comedor_id
            FROM presupuesto_semanal ps
            WHERE ps.id = %s
        """, (planificacion_id,))
        planificacion = cur.fetchone()
        if not planificacion:
            raise HTTPException(status_code=404, detail="Planificación no encontrada")
        _validar_acceso_comedor(cur, planificacion['comedor_id'], comedor_id, usuario_solicitante_id)
        cur.execute("""
            SELECT
                pd.dia,
                pd.dia_nombre,
                pd.comensales_social,
                pd.comensales_afiliado,
                pd.comensales_normal,
                pd.total_comensales,
                pd.receta_id,
                pd.nombre_receta,
                pd.costo_racion,
                pd.costo_total,
                pd.recoleccion_proyectada
            FROM planificacion_dia pd
            WHERE pd.presupuesto_semanal_id = %s
            ORDER BY pd.dia
        """, (planificacion_id,))
        dias = cur.fetchall()
        return {**planificacion, "dias": dias}
    finally:
        cur.close()


# ============================================================================
# COM-67 v2 / COM-69 / COM-75: helpers de conversión
# ============================================================================
def _gramos_de_ingrediente(cur, ing_id, unidad_receta_id, cantidad_total_receta):
    """
    COM-67 v2: convierte la cantidad en unidad de RECETA a GRAMOS (puente universal).
    Prioridad: equivalencia activa -> factor_a_base (masa/volumen) -> peso_estimado_g
    (discretos). Retorna (gramos, origen).
    """
    cur.execute("""
        SELECT ie.gramos_por_unidad_uso
        FROM ingredientes_equivalencias ie
        WHERE ie.ingrediente_id = %s
        AND ie.unidad_uso_id = %s
        AND ie.estado_activo = TRUE
        ORDER BY ie.fecha_registro DESC
        LIMIT 1;
    """, (ing_id, unidad_receta_id))
    row = cur.fetchone()
    if row:
        return cantidad_total_receta * float(row['gramos_por_unidad_uso']), 'equivalencia'
    cur.execute("""
        SELECT um.factor_a_base, um.tipo_magnitud
        FROM unidades_medida um
        WHERE um.id = %s;
    """, (unidad_receta_id,))
    um = cur.fetchone()
    if um and um['tipo_magnitud'] in ('masa', 'volumen'):
        return cantidad_total_receta * float(um['factor_a_base']), 'factor'
    cur.execute("SELECT peso_estimado_g FROM ingredientes WHERE id = %s;", (ing_id,))
    ing = cur.fetchone()
    peso = float(ing['peso_estimado_g']) if ing and ing['peso_estimado_g'] else 10.0
    return cantidad_total_receta * peso, 'peso_estimado'


def _convertir_a_unidad_compra(cur, unidad_compra_id, gramos, cantidad_total_receta, peso_estimado_g):
    """
    COM-67 v2: convierte GRAMOS a la unidad de COMPRA del insumo respetando magnitud:
    masa -> /factor (kg), volumen -> /factor (L), discreto -> /peso_estimado_g (und).
    Retorna (cantidad, abreviatura).
    """
    cur.execute("""
        SELECT um.nombre, um.abreviatura, um.factor_a_base, um.tipo_magnitud
        FROM unidades_medida um
        WHERE um.id = %s;
    """, (unidad_compra_id,))
    um = cur.fetchone()
    if not um:
        return gramos, 'g'
    if um['tipo_magnitud'] in ('masa', 'volumen'):
        return gramos / float(um['factor_a_base'] or 1000.0), um['abreviatura']
    peso_unidad = float(peso_estimado_g) if peso_estimado_g else 0.0
    if peso_unidad > 0:
        return gramos / peso_unidad, um['abreviatura']
    return cantidad_total_receta, um['abreviatura']


def _limpiar_nombre_insumo(nombre: str) -> str:
    """
    COM-75: limpia sufijos como '(manual)' del nombre del insumo para presentación.
    """
    if not nombre:
        return nombre
    return nombre.replace(' (manual)', '').replace('(manual)', '').strip()


@router.get("/{planificacion_id}/lista-compras")
def generar_lista_compras(
    planificacion_id: int,
    dia: int = Query(None, description="Filtrar por día específico (1=Lunes, 7=Domingo)"),
    comedor_id: int = Query(None, description="COM-69/107: contexto de comedor del caller"),
    usuario_solicitante_id: int = Query(None, description="COM-107: override Admin de Sistemas"),
    db=Depends(get_db),
):
    """
    COM-67 v2 + COM-69 + COM-75 + COM-75 v2 + COM-80 + COM-107: lista de compras
    consolidada (semanal o por día) con unidades reales de mercado y cobertura de
    SUBSIDIO (Solución B), AISLADA POR COMEDOR:
    1) requerido en gramos/ml base por ingrediente (equivalencias -> factor -> peso);
    2) COM-107: el subsidio se descuenta contra el stock del comedor DUEÑO del plan
       (presupuesto_semanal.comedor_id), no contra el comedor del caller;
       cubierto = min(requerido, stock_del_dueño); compra = requerido - cubierto;
       el costo estimado va SOLO sobre la compra;
    3) conversión a unidad de compra del insumo (kg/L/und) para mostrar cantidades;
    4) agrupación por insumo con días de uso.
    COM-75: el insumo de cada ítem sale de la EQUIVALENCIA ACTIVA y su precio del mapa
    jerarquizado por insumo_id (scraper día > manual > RF > scraper último); nombres
    limpios de "(manual)"; se expone ingredientes_requieren_precio_manual y fuente_precio.
    COM-75 v2: los precios se resuelven UNA sola vez para el MENOR DÍA planificado de
    la semana (fecha_compra) y se replican a todos los ítems; la RF se acota a los
    insumos de la lista y el diagnóstico reutiliza el mismo mapa.
    COM-80: cuando NO hay equivalencia activa, el insumo fallback del ingrediente es
    el marcado es_principal=TRUE (si existe); solo a falta de principal se usa el
    criterio legacy de histórico de precio más reciente.
    COM-107: valida que el caller pertenezca al comedor dueño (403 si envía un
    comedor_id distinto, salvo Admin). Planes legacy sin comedor_id conservan el
    subsidio del caller si lo envía. El payload audita comedor_id/comedor_nombre.
    """
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        # COM-107: se lee el comedor DUEÑO del plan junto con la fecha.
        cur.execute(
            "SELECT id, fecha_referencia, comedor_id FROM presupuesto_semanal WHERE id = %s",
            (planificacion_id,))
        plan = cur.fetchone()
        if not plan:
            raise HTTPException(status_code=404, detail="Planificación no encontrada")
        owner_comedor_id = plan['comedor_id']
        _validar_acceso_comedor(cur, owner_comedor_id, comedor_id, usuario_solicitante_id)
        fecha_ref = plan['fecha_referencia'] or date.today()

        query = """
            SELECT pd.dia, pd.dia_nombre, pd.total_comensales, pd.receta_id, pd.nombre_receta
            FROM planificacion_dia pd
            WHERE pd.presupuesto_semanal_id = %s
        """
        params = [planificacion_id]
        if dia is not None:
            query += " AND pd.dia = %s"
            params.append(dia)
        query += " ORDER BY pd.dia"
        cur.execute(query, params)
        dias_planificados = cur.fetchall()
        if not dias_planificados:
            raise HTTPException(status_code=404, detail="No hay días planificados")

        # COM-75 v2: fecha de compra = menor día planificado de la semana
        dias_sel = sorted({d['dia'] for d in dias_planificados})
        fecha_compra = fecha_ref + timedelta(days=min(dias_sel) - 1) if dias_sel else fecha_ref

        lista_compras = {}
        for dia_plan in dias_planificados:
            receta_id = dia_plan['receta_id']
            total_comensales = dia_plan['total_comensales']
            cur.execute("SELECT raciones FROM recetas_almuerzo WHERE id = %s", (receta_id,))
            rec = cur.fetchone()
            raciones_receta = rec['raciones'] if rec and rec['raciones'] and rec['raciones'] > 0 else 1
            cur.execute("""
                SELECT ri.ingrediente_id,
                       i.nombre AS ingrediente_nombre,
                       i.peso_estimado_g,
                       ri.cantidad_requerida,
                       ri.unidad_medida_id AS unidad_receta_id
                FROM receta_ingrediente ri
                JOIN ingredientes i ON i.id = ri.ingrediente_id
                WHERE ri.receta_id = %s
            """, (receta_id,))
            ingredientes = cur.fetchall()
            for ing in ingredientes:
                ing_id = ing['ingrediente_id']
                cantidad_total_receta = (float(ing['cantidad_requerida']) / raciones_receta) * total_comensales
                gramos, _origen = _gramos_de_ingrediente(
                    cur, ing_id, ing['unidad_receta_id'], cantidad_total_receta)
                # COM-75: insumo vinculado en la EQUIVALENCIA ACTIVA (ingrediente + unidad de uso)
                cur.execute("""
                    SELECT ie.insumo_id
                    FROM ingredientes_equivalencias ie
                    WHERE ie.ingrediente_id = %s
                    AND ie.unidad_uso_id = %s
                    AND ie.estado_activo = TRUE
                    ORDER BY ie.fecha_registro DESC
                    LIMIT 1;
                """, (ing_id, ing['unidad_receta_id']))
                equiv_row = cur.fetchone()
                if equiv_row:
                    cur.execute("""
                        SELECT ins.id AS insumo_id, ins.nombre AS insumo_nombre,
                               ins.unidad_medida_id AS unidad_compra_id
                        FROM insumos ins
                        WHERE ins.id = %s;
                    """, (equiv_row['insumo_id'],))
                    insumo = cur.fetchone()
                else:
                    # Fallback COM-75 + COM-80: primero el insumo PRINCIPAL del ingrediente
                    # (decisión explícita del Admin); solo si no hay principal marcado se
                    # usa el criterio legacy de histórico de precio más reciente.
                    cur.execute("""
                        SELECT ins.id AS insumo_id, ins.nombre AS insumo_nombre,
                               ins.unidad_medida_id AS unidad_compra_id
                        FROM insumos ins
                        LEFT JOIN historial_precios hp ON hp.insumo_id = ins.id
                        WHERE ins.ingrediente_id = %s
                        GROUP BY ins.id, ins.nombre, ins.unidad_medida_id, ins.es_principal
                        ORDER BY ins.es_principal DESC,
                                 MAX(hp.fecha) DESC NULLS LAST, ins.id
                        LIMIT 1;
                    """, (ing_id,))
                    insumo = cur.fetchone()
                if insumo:
                    clave = ('insumo', insumo['insumo_id'])
                    nombre = _limpiar_nombre_insumo(insumo['insumo_nombre'])
                    unidad_compra_id = insumo['unidad_compra_id']
                    insumo_id = insumo['insumo_id']
                else:
                    clave = ('ingrediente', ing_id)
                    nombre = _limpiar_nombre_insumo(ing['ingrediente_nombre'])
                    unidad_compra_id = None
                    insumo_id = None
                if clave not in lista_compras:
                    lista_compras[clave] = {
                        'ingrediente_id': ing_id,
                        'insumo_id': insumo_id,
                        'unidad_compra_id': unidad_compra_id,
                        'nombre': nombre,
                        'gramos': 0.0,
                        'peso_estimado_g': ing['peso_estimado_g'],
                        'dias_uso': [],
                    }
                lista_compras[clave]['gramos'] += gramos
                if dia_plan['dia_nombre'] not in lista_compras[clave]['dias_uso']:
                    lista_compras[clave]['dias_uso'].append(dia_plan['dia_nombre'])

        # ------------------------------------------------------------------
        # COM-69 + COM-75 + COM-75 v2 + COM-107: stock del subsidio del DUEÑO
        # del plan y mapa de precios del DÍA DE COMPRA, acotado a insumos relevantes
        # ------------------------------------------------------------------
        # COM-107: el subsidio es del comedor DUEÑO; solo si el plan es legacy
        # (sin comedor_id) se usa el comedor que envíe el caller.
        comedor_subsidio = owner_comedor_id if owner_comedor_id is not None else comedor_id
        stock = {}
        if comedor_subsidio:
            try:
                stock = subsidio_gramos_del_mes(cur, comedor_subsidio, fecha_ref.year, fecha_ref.month) or {}
            except Exception as e:
                print(f"[COM-69] No se pudo leer el subsidio del mes: {e}")
                stock = {}

        # COM-75 v2: insumos relevantes = todos los insumos de los ingredientes de la lista
        ing_ids_lista = sorted({data['ingrediente_id'] for data in lista_compras.values()})
        insumos_relevantes = set()
        if ing_ids_lista:
            cur.execute("SELECT id FROM insumos WHERE ingrediente_id = ANY(%s);", (ing_ids_lista,))
            insumos_relevantes = {r['id'] for r in cur.fetchall()}
        try:
            precios_insumo_map = precios_por_gramo_por_insumo(
                cur, fecha_compra.isoformat(), fallback_ultima_fecha=True,
                insumo_ids=insumos_relevantes or None) or {}
        except Exception as e:
            print(f"[COM-75] No se pudieron leer precios por insumo: {e}")
            precios_insumo_map = {}

        # COM-75: mejor ppg por ingrediente derivado del MISMO mapa (sin recalcular RF):
        # para fallback cuando el insumo específico no está en el mapa.
        cur.execute("SELECT id, ingrediente_id FROM insumos WHERE ingrediente_id IS NOT NULL;")
        ing_de_insumo = {r['id']: r['ingrediente_id'] for r in cur.fetchall()}
        mejor_por_ing = {}
        for ins_id, opc in precios_insumo_map.items():
            ing_id = ing_de_insumo.get(ins_id)
            if ing_id is None:
                continue
            act = mejor_por_ing.get(ing_id)
            if act is None or opc['ppg'] < act['ppg']:
                mejor_por_ing[ing_id] = opc

        # COM-75 + COM-75 v2: diagnóstico UNA sola vez reutilizando el mapa (sin 2ª RF)
        try:
            requieren_manual = ingredientes_requieren_precio_manual(
                cur, fecha_compra, insumo_ids=insumos_relevantes or None,
                precios_mapa=precios_insumo_map)
        except Exception as e:
            print(f"[COM-75] No se pudo diagnosticar precios manuales: {e}")
            requieren_manual = []

        lista_formateada = []
        items_subsididados = 0
        ahorro_total = 0.0
        costo_total_compra = 0.0
        for (tipo, key), data in sorted(lista_compras.items(), key=lambda x: x[1]['nombre']):
            requerido = data['gramos']
            ing_id = data['ingrediente_id']
            insumo_id = data.get('insumo_id')
            stock_ing = float(stock.get(ing_id, 0.0) or 0.0)
            # COM-69 (Solución B): cobertura topada por el stock del subsidio del dueño
            cubierto = min(requerido, stock_ing) if stock_ing > 0 else 0.0
            compra = max(0.0, requerido - cubierto)
            subsidio_completo = (cubierto > 0 and compra <= 0.0001)
            subsidio_parcial = (cubierto > 0 and compra > 0.0001)
            if subsidio_completo or subsidio_parcial:
                items_subsididados += 1
            # COM-75: precio del INSUMO ESPECÍFICO vinculado; fallback al mejor del ingrediente
            opc = None
            if insumo_id is not None and insumo_id in precios_insumo_map:
                opc = precios_insumo_map[insumo_id]
            elif ing_id in mejor_por_ing:
                opc = mejor_por_ing[ing_id]
            ppg = opc['ppg'] if opc else None
            fuente_precio = opc['fuente'] if opc else None
            costo_estimado = round(compra * ppg, 2) if (ppg is not None and compra > 0) else None
            ahorro_estimado = round(cubierto * ppg, 2) if (ppg is not None and cubierto > 0) else None
            if costo_estimado:
                costo_total_compra += costo_estimado
            if ahorro_estimado:
                ahorro_total += ahorro_estimado
            # Conversión a unidad de compra (COM-67 v2) de la COMPRA y del CUBIERTO
            if data['unidad_compra_id']:
                cant_compra, unidad = _convertir_a_unidad_compra(
                    cur, data['unidad_compra_id'], compra, compra, data['peso_estimado_g'])
                cant_subsidio, _ = _convertir_a_unidad_compra(
                    cur, data['unidad_compra_id'], cubierto, cubierto, data['peso_estimado_g'])
                cant_req, _ = _convertir_a_unidad_compra(
                    cur, data['unidad_compra_id'], requerido, requerido, data['peso_estimado_g'])
            else:
                cant_compra, unidad = compra / 1000.0, 'kg'
                cant_subsidio = cubierto / 1000.0
                cant_req = requerido / 1000.0

            def _redondear(v, u):
                if u in ('kg', 'l', 'L'):
                    return round(v, 2)
                if u in ('g', 'ml'):
                    return round(v, 1)
                return math.ceil(v)

            lista_formateada.append({
                'id': key,
                'tipo': tipo,
                'ingrediente_id': ing_id,
                'insumo_id': insumo_id,
                'nombre': data['nombre'],
                'cantidad': _redondear(cant_compra, unidad),
                'unidad': unidad,
                'dias_uso': data['dias_uso'],
                # COM-75: fuente del precio usado (auditoría: scraper día/manual/RF/último)
                'fuente_precio': fuente_precio,
                # COM-69: campos de subsidio para la UI (badge SUBSIDIADO en rojo)
                'cantidad_requerida': _redondear(cant_req, unidad),
                'cantidad_subsidio': _redondear(cant_subsidio, unidad),
                'subsidio_completo': subsidio_completo,
                'subsidio_parcial': subsidio_parcial,
                'costo_estimado': costo_estimado,
                'ahorro_subsidio_estimado': ahorro_estimado,
            })

        # COM-107: auditoría explícita del comedor dueño del plan.
        owner_nombre = _nombre_comedor(cur, owner_comedor_id)
        return {
            'planificacion_id': planificacion_id,
            'tipo': 'diaria' if dia is not None else 'semanal',
            'dia_especifico': dia,
            'total_dias': len(dias_planificados),
            'total_ingredientes': len(lista_formateada),
            # COM-75 v2: transparencia de la regla del día de compra
            'fecha_precios_compra': fecha_compra.isoformat(),
            # COM-107: dueño del plan (auditoría de aislamiento)
            'comedor_id': owner_comedor_id,
            'comedor_nombre': owner_nombre,
            'lista_compras': lista_formateada,
            # COM-69 + COM-107: resumen de subsidio aplicado a esta lista (del dueño)
            'subsidio': {
                'comedor_id': comedor_subsidio,
                'comedor_nombre': _nombre_comedor(cur, comedor_subsidio),
                'anio': fecha_ref.year,
                'mes': fecha_ref.month,
                'stock_registrado': bool(stock),
                'items_subsididados': items_subsididados,
                'ahorro_total_estimado': round(ahorro_total, 2),
                'costo_total_compra_estimado': round(costo_total_compra, 2),
            },
            # COM-75: insumos nuevos sin histórico que requieren precio manual temporal
            'ingredientes_requieren_precio_manual': requieren_manual,
        }
    finally:
        cur.close()


@router.delete("/{planificacion_id}")
def eliminar_planificacion(
    planificacion_id: int,
    comedor_id: int = Query(None, description="COM-107: contexto de comedor del caller"),
    usuario_solicitante_id: int = Query(None, description="COM-107: override Admin"),
    db=Depends(get_db),
):
    """Elimina una planificación y sus días asociados.
    COM-107: valida pertenencia al comedor cuando el caller envía contexto."""
    cur = db.cursor()
    try:
        cur.execute("SELECT id, comedor_id FROM presupuesto_semanal WHERE id = %s", (planificacion_id,))
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Planificación no encontrada")
        # cur es cursor plano (tuplas): comedor_id es la segunda columna.
        _validar_acceso_comedor(cur, row[1], comedor_id, usuario_solicitante_id)
        cur.execute("DELETE FROM planificacion_dia WHERE presupuesto_semanal_id = %s", (planificacion_id,))
        cur.execute("DELETE FROM presupuesto_semanal WHERE id = %s RETURNING id", (planificacion_id,))
        db.commit()
        return {"message": "Planificación eliminada exitosamente"}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cur.close()


# ============================================================================
# COM-69 (TRAZABILIDAD): formateo COM-67 v2 sin subsidio, COMENTADO.
# Antes cada ítem se convertía y mostraba sin campos de cobertura:
#   cantidad_display = math.ceil((cantidad / 1000.0) * 10) / 10  # kg o L
#   lista_formateada.append({'ingrediente_id', 'nombre', 'cantidad', 'unidad', 'dias_uso'})
# Desde COM-69 se agregan: cantidad_requerida, cantidad_subsidio, subsidio_completo,
# subsidio_parcial, costo_estimado y ahorro_subsidio_estimado por ítem.
# ============================================================================