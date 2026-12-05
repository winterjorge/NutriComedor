"""
routers/precios_venta.py
Objetivo: COM-59A: precios de venta por tipo de comensal con HISTORIAL y política de
          precio único vigente hasta nuevo cambio (estabilidad para el comensal).
          GET  /precios-venta/vigentes            -> precio vigente por tipo (público
                                                     interno: POS, motores y UI).
          GET  /precios-venta/resolucion          -> precio + ORIGEN por tipo para un
                                                     comedor (propio / global / legacy).
          GET  /precios-venta/historial           -> historial completo (o por tipo/comedor).
          POST /precios-venta                     -> nuevo precio (cierra el anterior por
                                                     fecha: rige el más reciente no futuro).
Historial:
 - COM-59A v1: versión original.
 - COM-59A v2: FIX DE SEGURIDAD del historial: exige usuario_solicitante_id y valida
   es_admin_sistema (la v1 ejecutaba un SELECT que no usaba al solicitante).
 - COM-59A v3: ESPEJO DE PRECIOS para consumidores legacy: al registrar un precio nuevo
   se sincroniza el parámetro PRECIO_SOCIAL/PRECIO_AFILIADO/PRECIO_NORMAL de
   parametros_sistema, de modo que POS y cualquier vista que lea parámetros reflejen
   el precio vigente SIN modificar POSView.jsx. precios_venta sigue siendo la fuente de
   verdad (los motores leen precio_venta_vigente()).
 - COM-106 Parte 2 (este archivo): PRECIO POR COMEDOR.
   * /vigentes y /historial aceptan `comedor_id` opcional. Sin él, comportamiento
     legacy exacto (precio global), de modo que POS y motores no cambian.
   * /resolucion (Admin) devuelve por tipo el precio y su ORIGEN: 'comedor' (precio
     propio), 'global' (heredado del distrito) o 'legacy' (parámetro), para que la UI
     muestre de dónde viene cada tarifa.
   * POST acepta `comedor_id` opcional: NULL = precio global/distrital (solo Admin de
     Sistemas); con valor = precio propio de ese comedor (Admin de Sistemas o
     admin/directivo de ese comedor). El espejo legacy en parametros_sistema SOLO se
     actualiza cuando el precio es global, para no pisar la tarifa global con la de un
     comedor particular.
Permisos: POST global y GET /historial y /resolucion exclusivos del Administrador de
          Sistemas; POST de precio propio de comedor admite además al admin/directivo
          de ese comedor. GET /vigentes sin gate (dato de política comercial interno).
Nota: no hay PUT/DELETE: un precio no se edita ni se borra; se registra uno nuevo y el
      historial queda para auditoría/rendición de cuentas.
Uso: Registrado en main.py con prefijo /api/v1.
Referencia: tickets COM-59 / COM-106 (solo trazabilidad).
"""
import traceback
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from psycopg2.extras import RealDictCursor

from database import get_db
from permisos import (
    es_admin_sistema,
    es_admin_comedor,
    es_directivo_de_comedor,
)
from subsidio_motor import precio_venta_vigente

router = APIRouter(prefix="/precios-venta", tags=["Precios de Venta (COM-59A / COM-106)"])

TIPOS_COMENSAL = ('Social', 'Afiliado', 'Normal')

# COM-59A v3: mapa tipo de comensal -> parámetro legacy espejado en parametros_sistema
PARAM_LEGACY_POR_TIPO = {
    'Social': 'PRECIO_SOCIAL',
    'Afiliado': 'PRECIO_AFILIADO',
    'Normal': 'PRECIO_NORMAL',
}


class NuevoPrecioVentaInput(BaseModel):
    usuario_solicitante_id: int
    tipo_comensal: str
    precio: float
    observacion: Optional[str] = None
    # COM-106: NULL = precio global/distrital; con valor = precio propio del comedor.
    comedor_id: Optional[int] = None


def _validar_admin(cur, usuario_id: int) -> None:
    if not usuario_id or not es_admin_sistema(cur, usuario_id):
        raise HTTPException(status_code=403,
                            detail="Sin permiso: los precios de venta globales los define solo el "
                                   "Administrador de Sistemas (política global).")


def _validar_escritura(cur, usuario_id: int, comedor_id) -> None:
    """
    COM-106: global (comedor_id NULL) -> solo Admin de Sistemas.
    Precio propio de comedor -> Admin de Sistemas o admin/directivo de ese comedor.
    """
    if comedor_id is None:
        _validar_admin(cur, usuario_id)
        return
    if not usuario_id:
        raise HTTPException(status_code=403, detail="Sin permiso: identifique al solicitante.")
    if es_admin_sistema(cur, usuario_id):
        return
    if es_admin_comedor(cur, usuario_id, comedor_id) or es_directivo_de_comedor(cur, usuario_id, comedor_id):
        return
    raise HTTPException(status_code=403,
                        detail="Sin permiso: el precio propio de este comedor lo define su "
                               "admin/directivo o el Administrador de Sistemas.")


def _tiene_columna_comedor(cur) -> bool:
    """COM-106: detección defensiva de la columna para degradar si no se ha migrado."""
    cur.execute("""
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = 'precios_venta'
          AND column_name = 'comedor_id';
    """)
    return cur.fetchone() is not None


def _detalle_tipo(cur, tipo: str, comedor_id):
    """
    COM-106: precio y ORIGEN de un tipo para un comedor (o global si comedor_id None).
    Origen: 'comedor' | 'global' | 'legacy' | 'sin_precio'.
    """
    tiene = _tiene_columna_comedor(cur)
    if tiene and comedor_id is not None:
        cur.execute("""
            SELECT id, precio, vigente_desde FROM precios_venta
            WHERE tipo_comensal = %s AND comedor_id = %s
            ORDER BY vigente_desde DESC LIMIT 1;
        """, (tipo, comedor_id))
        f = cur.fetchone()
        if f:
            return {'precio': float(f['precio']), 'origen': 'comedor',
                    'precio_id': f['id'], 'vigente_desde': str(f['vigente_desde'])}
    if tiene:
        cur.execute("""
            SELECT id, precio, vigente_desde FROM precios_venta
            WHERE tipo_comensal = %s AND comedor_id IS NULL
            ORDER BY vigente_desde DESC LIMIT 1;
        """, (tipo,))
    else:
        cur.execute("""
            SELECT id, precio, vigente_desde FROM precios_venta
            WHERE tipo_comensal = %s
            ORDER BY vigente_desde DESC LIMIT 1;
        """, (tipo,))
    f = cur.fetchone()
    if f:
        return {'precio': float(f['precio']), 'origen': 'global',
                'precio_id': f['id'], 'vigente_desde': str(f['vigente_desde'])}
    clave = PARAM_LEGACY_POR_TIPO.get(tipo)
    if clave:
        cur.execute("SELECT valor FROM parametros_sistema WHERE clave = %s;", (clave,))
        leg = cur.fetchone()
        if leg:
            return {'precio': float(leg['valor']), 'origen': 'legacy',
                    'precio_id': None, 'vigente_desde': None}
    return {'precio': 0.0, 'origen': 'sin_precio', 'precio_id': None, 'vigente_desde': None}


@router.get("/vigentes")
def precios_vigentes(comedor_id: Optional[int] = Query(None), db=Depends(get_db)):
    """
    COM-59A + COM-106: precio vigente de cada tipo. Sin comedor_id devuelve el precio
    global (comportamiento legacy exacto para POS y motores). Con comedor_id devuelve
    el precio propio del comedor o, si no tiene, el global heredado.
    """
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        out = {t: precio_venta_vigente(cur, t, comedor_id=comedor_id) for t in TIPOS_COMENSAL}
        return out
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Error al leer precios vigentes ({type(e).__name__}): {e}")
    finally:
        cur.close()


@router.get("/resolucion")
def resolucion_precios(
    usuario_solicitante_id: int = Query(...),
    comedor_id: Optional[int] = Query(None),
    db=Depends(get_db),
):
    """
    COM-106: precio + ORIGEN por tipo para el comedor indicado (o global). Exclusivo
    Admin de Sistemas: alimenta los distintivos propio/heredado/legacy de la vista.
    """
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        _validar_admin(cur, usuario_solicitante_id)
        nombre = None
        if comedor_id is not None:
            cur.execute("SELECT nombre FROM comedores WHERE id = %s;", (comedor_id,))
            row = cur.fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Comedor no encontrado.")
            nombre = row['nombre']
        tipos = {t: _detalle_tipo(cur, t, comedor_id) for t in TIPOS_COMENSAL}
        return {'comedor_id': comedor_id, 'comedor_nombre': nombre, 'tipos': tipos}
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Error al resolver precios ({type(e).__name__}): {e}")
    finally:
        cur.close()


@router.get("/historial")
def historial_precios(
    usuario_solicitante_id: int = Query(..., description="COM-59A v2: obligatorio para auditar al lector"),
    tipo_comensal: Optional[str] = Query(None),
    comedor_id: Optional[int] = Query(None, description="COM-106: filtrar por comedor; NULL=todos"),
    db=Depends(get_db),
):
    """
    COM-59A v2 + COM-106: historial de cambios (auditoría). Exclusivo Admin de Sistemas.
    Con comedor_id filtra solo ese comedor; sin él devuelve global + todos los comedores,
    exponiendo comedor_id y comedor_nombre para la columna Ámbito de la vista.
    """
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        _validar_admin(cur, usuario_solicitante_id)
        tiene = _tiene_columna_comedor(cur)
        if tiene:
            cur.execute("""
                SELECT pv.id, pv.tipo_comensal, pv.precio, pv.vigente_desde, pv.observacion,
                       pv.comedor_id, c.nombre AS comedor_nombre,
                       u.nombres || ' ' || u.apellido_paterno AS creado_por_nombre
                FROM precios_venta pv
                LEFT JOIN usuarios u ON u.id = pv.creado_por
                LEFT JOIN comedores c ON c.id = pv.comedor_id
                WHERE (%s IS NULL OR pv.tipo_comensal = %s)
                  AND (%s IS NULL OR pv.comedor_id = %s)
                ORDER BY pv.vigente_desde DESC;
            """, (tipo_comensal, tipo_comensal, comedor_id, comedor_id))
        else:
            # COM-59A v2 (trazabilidad): consulta original sin columna de comedor.
            cur.execute("""
                SELECT pv.id, pv.tipo_comensal, pv.precio, pv.vigente_desde, pv.observacion,
                       NULL::int AS comedor_id, NULL::text AS comedor_nombre,
                       u.nombres || ' ' || u.apellido_paterno AS creado_por_nombre
                FROM precios_venta pv
                LEFT JOIN usuarios u ON u.id = pv.creado_por
                WHERE (%s IS NULL OR pv.tipo_comensal = %s)
                ORDER BY pv.vigente_desde DESC;
            """, (tipo_comensal, tipo_comensal))
        return cur.fetchall()
    except HTTPException:
        raise
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Error al leer el historial ({type(e).__name__}): {e}")
    finally:
        cur.close()


@router.post("", status_code=201)
def registrar_precio(data: NuevoPrecioVentaInput, db=Depends(get_db)):
    """
    COM-59A v3 + COM-106: registra un nuevo precio vigente (el anterior queda en historial).
    comedor_id NULL = global: espeja el parámetro legacy PRECIO_* (POS y vistas antiguas).
    comedor_id con valor = propio del comedor: NO toca el espejo global.
    """
    if data.tipo_comensal not in TIPOS_COMENSAL:
        raise HTTPException(status_code=400,
                            detail=f"Tipo de comensal inválido: use uno de {TIPOS_COMENSAL}.")
    if data.precio < 0:
        raise HTTPException(status_code=400, detail="El precio no puede ser negativo.")
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        _validar_escritura(cur, data.usuario_solicitante_id, data.comedor_id)
        tiene = _tiene_columna_comedor(cur)
        if data.comedor_id is not None and not tiene:
            raise HTTPException(status_code=400,
                                detail="La columna comedor_id aún no existe: aplique la migración "
                                       "COM-106 (esquema_precios_comedor.py) antes de registrar precios por comedor.")
        if tiene:
            cur.execute("""
                INSERT INTO precios_venta (tipo_comensal, precio, observacion, creado_por, comedor_id)
                VALUES (%s, %s, %s, %s, %s)
                RETURNING id, vigente_desde;
            """, (data.tipo_comensal, data.precio,
                  (data.observacion or '').strip() or None, data.usuario_solicitante_id,
                  data.comedor_id))
        else:
            cur.execute("""
                INSERT INTO precios_venta (tipo_comensal, precio, observacion, creado_por)
                VALUES (%s, %s, %s, %s)
                RETURNING id, vigente_desde;
            """, (data.tipo_comensal, data.precio,
                  (data.observacion or '').strip() or None, data.usuario_solicitante_id))
        nuevo = cur.fetchone()
        espejado = None
        # COM-59A v3 + COM-106: el espejo legacy SOLO para precio global.
        if data.comedor_id is None:
            clave_param = PARAM_LEGACY_POR_TIPO[data.tipo_comensal]
            cur.execute("""
                UPDATE parametros_sistema
                SET valor = %s,
                    fecha_actualizacion = CURRENT_TIMESTAMP - INTERVAL '5 hours'
                WHERE clave = %s;
            """, (f"{data.precio:.2f}", clave_param))
            if cur.rowcount:
                espejado = clave_param
        db.commit()
        ambito = 'global/distrital' if data.comedor_id is None else f'del comedor {data.comedor_id}'
        return {'id': nuevo['id'], 'vigente_desde': str(nuevo['vigente_desde']),
                'comedor_id': data.comedor_id,
                'parametro_reflejado': espejado,
                'message': f"Precio {data.tipo_comensal} = S/ {data.precio:.2f} vigente desde ahora ({ambito})."}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Error al registrar el precio ({type(e).__name__}): {e}")
    finally:
        cur.close()