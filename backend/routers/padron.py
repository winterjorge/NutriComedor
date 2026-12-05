"""
routers/padron.py
Objetivo: Endpoints para la gestión del padrón, ventas diarias (POS), predicción
de demanda y carga masiva de atenciones históricas.
COM-108b: (a) el POS y la carga masiva registran el COMEDOR de cada atención
(padron_diario.comedor_id); (b) /padron/hoy y /padron/stats prefieren el enlace
directo y conservan la inferencia legacy para filas NULL; (c) endpoints
delgados /monitoreo/* que delegan en ml/monitoreo_municipal (lectura ejecutiva).
Historial:
Sprint 1/2: versión original (predicción, búsqueda/registro de comensales por DNI,
CRUD de ventas y estadísticas del día).
COM-62 v2: atención ágil sin DNI (autocompletado por nombre, DNI opcional, edición
de ficha, Cliente Genérico reservado para cargas masivas).
COM-63: carga masiva de atenciones históricas desde CSV + tipo "Cocinera".
COM-63 v2: carga masiva IDEMPOTENTE por fecha (reemplaza la carga histórica previa).
COM-64: predicción de demanda con datos reales de padron_diario.
COM-64 v3: /padron/prediccion_demanda NULL-SAFE y /padron/hoy con LEFT JOIN.
COM-64 v4: la predicción expuesta es la PURA del modelo + confianza/n_muestras/r2.
COM-86: /padron/hoy y /padron/stats aceptan fecha y comedor_id opcionales.
COM-108b (este archivo):
* registro/modificación de venta aceptan comedor_id opcional (modelos LOCALES que
  extienden schemas.comensal, convención COM-62 v2 de no romper esos schemas).
  Si no llega, se resuelve: comensal con membresía inequívoca -> solicitante con
  un único comedor activo -> NULL (legacy).
* carga masiva acepta comedor_id (Form): el borrado idempotente se ACOTA a ese
  comedor (cargar el comedor B ya no borra la historia del comedor A) y los
  montos se valorizan con los precios vigentes DEL COMEDOR (helper COM-106).
  Sin comedor_id, comportamiento legacy exacto (borrado por fecha y precios fijos).
* /padron/hoy y /padron/stats: WHERE con enlace directo OR inferencia legacy por
  EXISTS (sin fan-out ni duplicados cuando el comensal tiene varios comedores).
* /monitoreo/zonas, /monitoreo/zonas/{zona_id}, /monitoreo/comedores/{id}/dia y
  /monitoreo/alertas: endpoints delgados del monitoreo ejecutivo (la lógica vive
  en ml/monitoreo_municipal.py; este router no tiene prefijo, por eso no requiere
  tocar main.py). Esperado = planificación VIGENTE del día (decisión del usuario).
Uso: Registrado en main.py sin prefijo propio (rutas /padron/*, /comensales/*,
/monitoreo/*).
Referencia: tickets COM-62 / COM-63 / COM-64 / COM-86 / COM-108b (trazabilidad).
"""

from datetime import date, datetime
from typing import Optional
import csv
import io

from fastapi import APIRouter, Depends, HTTPException, Query, UploadFile, File, Form
from pydantic import BaseModel
from psycopg2.extras import RealDictCursor
import psycopg2

from database import get_db, get_parametros_dict
from schemas.comensal import RegistroVentaInput, ModificarVentaInput
from ai_engine import predecir_demanda_raciones

# COM-106: precios vigentes por comedor para valorizar la carga masiva.
from subsidio_motor import precio_venta_vigente

# COM-108b: lógica del monitoreo ejecutivo (módulo propio, router delgado).
try:
    from ml.monitoreo_municipal import (
        resumen_zonas,
        detalle_zona,
        dia_comedor,
        alertas_dia,
    )
except Exception:  # degradación si el paquete se importa como módulo suelto
    from monitoreo_municipal import (
        resumen_zonas,
        detalle_zona,
        dia_comedor,
        alertas_dia,
    )

router = APIRouter(tags=["Padrón y POS"])

# COM-62 v2: documento reservado para comensales atendidos solo por nombre.
DNI_SIN_DATO = "00000000"
TIPOS_COMENSAL_VALIDOS = ("Social", "Afiliado", "Normal", "Cocinera")


# ==========================================
# COM-62 v2: MODELOS DE ENTRADA POS (locales, no rompen schemas.comensal)
# ==========================================
class NuevoComensalPOSInput(BaseModel):
    """Alta de comensal con documento OPCIONAL (sin DNI => '00000000')."""

    tipo_documento: str = "DNI"
    documento_identidad: Optional[str] = ""
    nombres: str
    apellido_paterno: Optional[str] = None
    apellido_materno: Optional[str] = None
    tipo_comensal: str = "Normal"


class EditarComensalPOSInput(BaseModel):
    """Edición de ficha; permite COMPLETAR el DNI tiempo después."""

    nombres: Optional[str] = None
    apellido_paterno: Optional[str] = None
    apellido_materno: Optional[str] = None
    tipo_comensal: Optional[str] = None
    documento_identidad: Optional[str] = None


# ==========================================
# COM-108b: MODELOS LOCALES DE VENTA CON COMEDOR (extienden schemas.comensal)
# ==========================================
class RegistroVentaPadronInput(RegistroVentaInput):
    """COM-108b: venta POS con comedor opcional; sin él se resuelve por inferencia."""

    comedor_id: Optional[int] = None
    usuario_solicitante_id: Optional[int] = None


class ModificarVentaPadronInput(ModificarVentaInput):
    """COM-108b: modificación de venta con reasignación opcional de comedor."""

    comedor_id: Optional[int] = None


# ==========================================
# COM-108b: helpers de atribución de comedor
# ==========================================
_HAY_COMEDOR_ID_CACHE = None


def _hay_comedor_id(cur) -> bool:
    """Detección perezosa de la columna (una vez por proceso), patrón COM-80."""
    global _HAY_COMEDOR_ID_CACHE
    if _HAY_COMEDOR_ID_CACHE is None:
        cur.execute("""
            SELECT 1 FROM information_schema.columns
            WHERE table_name = 'padron_diario' AND column_name = 'comedor_id';
        """)
        _HAY_COMEDOR_ID_CACHE = cur.fetchone() is not None
    return _HAY_COMEDOR_ID_CACHE


def _resolver_comedor_venta(cur, comedor_id, comensal_id, usuario_solicitante_id):
    """
    COM-108b: comedor explícito > comensal con membresía activa inequívoca >
    solicitante con un único comedor activo > None (legacy).
    """
    if comedor_id is not None:
        cur.execute("SELECT 1 FROM comedores WHERE id = %s;", (comedor_id,))
        if not cur.fetchone():
            raise HTTPException(
                status_code=400, detail="El comedor indicado no existe."
            )
        return int(comedor_id)
    if comensal_id is not None:
        cur.execute(
            """
            SELECT MIN(uc.comedor_id) AS comedor_id,
                   COUNT(DISTINCT uc.comedor_id) AS n
            FROM usuario_comedor uc
            WHERE uc.usuario_id = %s AND uc.estado_activo = TRUE;
        """,
            (comensal_id,),
        )
        r = cur.fetchone()
        if r and r["n"] == 1:
            return int(r["comedor_id"])
    if usuario_solicitante_id is not None:
        cur.execute(
            """
            SELECT MIN(uc.comedor_id) AS comedor_id,
                   COUNT(DISTINCT uc.comedor_id) AS n
            FROM usuario_comedor uc
            WHERE uc.usuario_id = %s AND uc.estado_activo = TRUE;
        """,
            (usuario_solicitante_id,),
        )
        r = cur.fetchone()
        if r and r["n"] == 1:
            return int(r["comedor_id"])
    return None


# ==========================================
# PREDICCIÓN DE DEMANDA (COM-64 / v3 null-safe / v4 con confianza)
# ==========================================
@router.get("/padron/prediccion_demanda")
def predecir_demanda_diaria(fecha_str: str = None, db=Depends(get_db)):
    """
    COM-64 v4: predice la demanda diaria con datos reales de padron_diario y expone
    la predicción PURA del modelo más sus indicadores de calidad.
    """
    fecha_eval = (
        datetime.strptime(fecha_str, "%Y-%m-%d").date() if fecha_str else date.today()
    )
    claves_ia = [
        "IA_MIN_SOCIAL",
        "IA_MIN_AFILIADO",
        "IA_MIN_NORMAL",
        "IA_FINDE_SOCIAL",
        "IA_FINDE_AFILIADO",
        "IA_FINDE_NORMAL",
    ]
    params = get_parametros_dict(db, claves_ia)
    limites_minimos = {
        "SOCIAL": params.get("IA_MIN_SOCIAL", 15),
        "AFILIADO": params.get("IA_MIN_AFILIADO", 35),
        "NORMAL": params.get("IA_MIN_NORMAL", 80),
    }
    limites_finde = {
        "SOCIAL": params.get("IA_FINDE_SOCIAL", 10),
        "AFILIADO": params.get("IA_FINDE_AFILIADO", 20),
        "NORMAL": params.get("IA_FINDE_NORMAL", 30),
    }
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        pred = predecir_demanda_raciones(
            fecha_eval.weekday(),
            fecha_eval.day,
            limites_minimos,
            limites_finde,
            cur=cur,
        )
    finally:
        cur.close()
    if pred is None:
        return {
            "fecha": fecha_eval.strftime("%Y-%m-%d"),
            "sin_datos": True,
            "prediccion_social": None,
            "prediccion_afiliado": None,
            "prediccion_normal": None,
            "total_raciones_sugeridas": None,
            "confianza_pct": None,
            "n_muestras": 0,
            "r2": None,
        }
    return {
        "fecha": fecha_eval.strftime("%Y-%m-%d"),
        "sin_datos": False,
        "prediccion_social": pred["prediccion"][0],
        "prediccion_afiliado": pred["prediccion"][1],
        "prediccion_normal": pred["prediccion"][2],
        "total_raciones_sugeridas": sum(pred["prediccion"]),
        "confianza_pct": pred["confianza_pct"],
        "n_muestras": pred["n_muestras"],
        "r2": pred["r2"],
    }


# ==========================================
# COM-62 v2: AUTOCOMPLETADO POR NOMBRE (excluye al Cliente Genérico)
# ==========================================
@router.get("/comensales/buscar-por-nombre")
def buscar_comensales_por_nombre(q: str = "", limite: int = 8, db=Depends(get_db)):
    """
    COM-62 v2: sugerencias de comensales por nombre para la caja del POS. Excluye al
    Cliente Genérico (es_generico=TRUE) y marca cuáles tienen DNI real (tiene_dni).
    """
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute(
            """
            SELECT id, tipo_documento, documento_identidad, nombres,
                   apellido_paterno, apellido_materno, tipo_comensal,
                   (documento_identidad <> '00000000') AS tiene_dni
            FROM comensales
            WHERE es_generico = FALSE
              AND (%s = '' OR LOWER(nombres) LIKE LOWER(%s))
            ORDER BY tiene_dni DESC, nombres
            LIMIT %s;
        """,
            (q or "", f"%{(q or '').strip()}%", max(1, min(limite, 20))),
        )
        return cur.fetchall()
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Error al buscar comensales por nombre: {e}"
        )
    finally:
        cur.close()


# ==========================================
# BÚSQUEDA EXACTA POR DOCUMENTO
# ==========================================
@router.get("/comensales/{documento}")
def buscar_comensal(documento: str, db=Depends(get_db)):
    """
    Búsqueda exacta por documento. COM-62 v2: si el documento es '00000000' se devuelve
    el Cliente Genérico (reservado para cargas masivas); cualquier otro DNI busca la
    fila con ese DNI real.
    """
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        if documento == DNI_SIN_DATO:
            cur.execute("SELECT * FROM comensales WHERE es_generico = TRUE LIMIT 1;")
        else:
            cur.execute(
                "SELECT * FROM comensales WHERE documento_identidad = %s;", (documento,)
            )
        res = cur.fetchone()
        if not res:
            raise HTTPException(status_code=404, detail="Comensal no encontrado")
        return res
    finally:
        cur.close()


# ==========================================
# COM-62 v2: EDICIÓN DE FICHA (incluye completar/corregir DNI después)
# ==========================================
@router.put("/comensales/{comensal_id}")
def editar_comensal(comensal_id: int, data: EditarComensalPOSInput, db=Depends(get_db)):
    """
    COM-62 v2: edita nombre/apellidos/tipo y permite ASIGNAR el DNI real tiempo después.
    Validaciones: DNI real duplicado -> 400; nombre sin DNI duplicado -> 400;
    el Cliente Genérico no se edita (es reserva de cargas masivas).
    """
    if (
        data.tipo_comensal is not None
        and data.tipo_comensal not in TIPOS_COMENSAL_VALIDOS
    ):
        raise HTTPException(
            status_code=400,
            detail=f"Tipo de comensal inválido: use uno de {TIPOS_COMENSAL_VALIDOS}.",
        )
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute("SELECT * FROM comensales WHERE id = %s;", (comensal_id,))
        fila = cur.fetchone()
        if not fila:
            raise HTTPException(status_code=404, detail="Comensal no encontrado.")
        if fila["es_generico"]:
            raise HTTPException(
                status_code=400,
                detail="El Cliente Genérico no se edita: es reserva para cargas masivas.",
            )
        sets = []
        params = []
        if data.nombres is not None:
            nombres = data.nombres.strip()
            if len(nombres) < 2:
                raise HTTPException(
                    status_code=400, detail="El nombre del comensal es obligatorio."
                )
            sets.append("nombres = %s")
            params.append(nombres)
        if data.apellido_paterno is not None:
            sets.append("apellido_paterno = %s")
            params.append(data.apellido_paterno.strip() or None)
        if data.apellido_materno is not None:
            sets.append("apellido_materno = %s")
            params.append(data.apellido_materno.strip() or None)
        if data.tipo_comensal is not None:
            sets.append("tipo_comensal = %s")
            params.append(data.tipo_comensal)
        if data.documento_identidad is not None:
            doc = data.documento_identidad.strip() or DNI_SIN_DATO
            sets.append("documento_identidad = %s")
            params.append(doc)
        if not sets:
            raise HTTPException(status_code=400, detail="No hay campos que actualizar.")
        params.append(comensal_id)
        cur.execute(
            f"UPDATE comensales SET {', '.join(sets)} WHERE id = %s RETURNING *;",
            params,
        )
        db.commit()
        return cur.fetchone()
    except psycopg2.IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=400,
            detail="Conflicto de unicidad: ese DNI ya está registrado, o ya existe "
            "otro comensal sin DNI con ese mismo nombre.",
        )
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cur.close()


# ==========================================
# REGISTRO DE COMENSAL (COM-62 v2: documento OPCIONAL)
# ==========================================
@router.post("/comensales/registrar")
def registrar_comensal_manual(data: NuevoComensalPOSInput, db=Depends(get_db)):
    """
    COM-62 v2: alta de comensal con documento OPCIONAL.
    - Sin DNI: se guarda con '00000000'; si ya existe una ficha sin DNI con el mismo
      nombre normalizado, se R EUTILIZA (creado=False).
    - Con DNI real: unicidad garantizada por uq_comensales_dni_real.
    """
    if data.tipo_comensal not in TIPOS_COMENSAL_VALIDOS:
        raise HTTPException(
            status_code=400,
            detail=f"Tipo de comensal inválido: use uno de {TIPOS_COMENSAL_VALIDOS}.",
        )
    nombres = (data.nombres or "").strip()
    if len(nombres) < 2:
        raise HTTPException(
            status_code=400, detail="El nombre del comensal es obligatorio."
        )
    doc = (data.documento_identidad or "").strip() or DNI_SIN_DATO
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        if doc == DNI_SIN_DATO:
            cur.execute(
                """
                SELECT * FROM comensales
                WHERE es_generico = FALSE
                  AND documento_identidad = %s
                  AND LOWER(BTRIM(nombres)) = LOWER(BTRIM(%s))
                LIMIT 1;
            """,
                (DNI_SIN_DATO, nombres),
            )
            existente = cur.fetchone()
            if existente:
                return {
                    **existente,
                    "creado": False,
                    "message": "Comensal sin DNI ya existía: se reutiliza su ficha.",
                }
        cur.execute(
            """INSERT INTO comensales
               (tipo_documento, documento_identidad, nombres, apellido_paterno, apellido_materno, tipo_comensal)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING *;""",
            (
                data.tipo_documento or "DNI",
                doc,
                nombres,
                (data.apellido_paterno or "").strip() or None,
                (data.apellido_materno or "").strip() or None,
                data.tipo_comensal,
            ),
        )
        db.commit()
        nuevo = cur.fetchone()
        return {
            **nuevo,
            "creado": True,
            "message": (
                "Comensal registrado sin DNI (podrá completarse después)."
                if doc == DNI_SIN_DATO
                else "Comensal registrado con DNI."
            ),
        }
    except psycopg2.IntegrityError:
        db.rollback()
        if doc == DNI_SIN_DATO:
            cur.execute(
                """
                SELECT * FROM comensales
                WHERE es_generico = FALSE AND documento_identidad = %s
                  AND LOWER(BTRIM(nombres)) = LOWER(BTRIM(%s)) LIMIT 1;
            """,
                (DNI_SIN_DATO, nombres),
            )
            existente = cur.fetchone()
            if existente:
                return {
                    **existente,
                    "creado": False,
                    "message": "Comensal sin DNI ya existía: se reutiliza su ficha.",
                }
        raise HTTPException(status_code=400, detail="Documento ya registrado.")
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cur.close()


# ==========================================
# VENTAS (POS) — COM-108b: con comedor
# ==========================================
@router.post("/padron")
def registrar_venta_padron(data: RegistroVentaPadronInput, db=Depends(get_db)):
    """
    COM-108b: registra la venta con el comedor resuelto (explícito > comensal
    inequívoco > solicitante con un único comedor). Sin columna migrada, insert
    legacy exacto.
    """
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        if data.raciones < 1:
            raise HTTPException(
                status_code=400, detail="Las raciones deben ser al menos 1"
            )
        if _hay_comedor_id(cur):
            comedor_id = _resolver_comedor_venta(
                cur, data.comedor_id, data.comensal_id, data.usuario_solicitante_id
            )
            cur.execute(
                """INSERT INTO padron_diario
                   (comensal_id, fecha, raciones, monto_pagado, tipo_menu,
                    tipo_comensal_venta, observacion, comedor_id)
                   VALUES (%s, CURRENT_DATE, %s, %s, %s, %s, %s, %s) RETURNING *;""",
                (
                    data.comensal_id,
                    data.raciones,
                    data.monto_pagado,
                    data.tipo_menu,
                    data.tipo_comensal_venta,
                    data.observacion,
                    comedor_id,
                ),
            )
        else:
            # COM-86 (trazabilidad): insert legacy sin columna de comedor.
            cur.execute(
                """INSERT INTO padron_diario
                   (comensal_id, fecha, raciones, monto_pagado, tipo_menu,
                    tipo_comensal_venta, observacion)
                   VALUES (%s, CURRENT_DATE, %s, %s, %s, %s, %s) RETURNING *;""",
                (
                    data.comensal_id,
                    data.raciones,
                    data.monto_pagado,
                    data.tipo_menu,
                    data.tipo_comensal_venta,
                    data.observacion,
                ),
            )
        db.commit()
        return cur.fetchone()
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cur.close()


@router.put("/padron/{venta_id}")
def modificar_venta_padron(
    venta_id: int, data: ModificarVentaPadronInput, db=Depends(get_db)
):
    """COM-108b: modificación de venta; comedor_id opcional reasigna el comedor."""
    if not data.motivo_modificacion or data.motivo_modificacion.strip() == "":
        raise HTTPException(
            status_code=400, detail="El motivo de modificación es obligatorio."
        )
    if data.raciones < 1:
        raise HTTPException(
            status_code=400,
            detail="Las raciones deben ser al menos 1. Use el botón Eliminar si desea remover la venta.",
        )
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute("SELECT id FROM padron_diario WHERE id = %s;", (venta_id,))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="Venta no encontrada")
        update_fields = [
            "raciones = %s",
            "monto_pagado = %s",
            "tipo_menu = %s",
            "tipo_comensal_venta = %s",
            "observacion = %s",
            "motivo_modificacion = %s",
        ]
        params = [
            data.raciones,
            data.monto_pagado,
            data.tipo_menu,
            data.tipo_comensal_venta,
            data.observacion,
            data.motivo_modificacion,
        ]
        if data.comensal_id is not None:
            update_fields.insert(0, "comensal_id = %s")
            params.insert(0, data.comensal_id)
        # COM-108b: reasignación explícita de comedor (validada).
        if data.comedor_id is not None and _hay_comedor_id(cur):
            cur.execute("SELECT 1 FROM comedores WHERE id = %s;", (data.comedor_id,))
            if not cur.fetchone():
                raise HTTPException(
                    status_code=400, detail="El comedor indicado no existe."
                )
            update_fields.append("comedor_id = %s")
            params.append(data.comedor_id)
        params.append(venta_id)
        query = f"""
            UPDATE padron_diario
            SET {', '.join(update_fields)}
            WHERE id = %s
            RETURNING *;
        """
        cur.execute(query, params)
        db.commit()
        return cur.fetchone()
    except HTTPException:
        raise
    except psycopg2.Error as e:
        db.rollback()
        print(f"Error de base de datos: {e}")
        raise HTTPException(status_code=500, detail=f"Error de base de datos: {str(e)}")
    except Exception as e:
        db.rollback()
        print(f"Error general: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cur.close()


@router.delete("/padron/{venta_id}")
def eliminar_venta_padron(venta_id: int, db=Depends(get_db)):
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute("SELECT id FROM padron_diario WHERE id = %s;", (venta_id,))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="Venta no encontrada")
        cur.execute(
            "DELETE FROM padron_diario WHERE id = %s RETURNING id;", (venta_id,)
        )
        db.commit()
        return {"message": "Venta eliminada exitosamente"}
    except HTTPException:
        raise
    except psycopg2.Error as e:
        db.rollback()
        print(f"Error de base de datos: {e}")
        raise HTTPException(status_code=500, detail=f"Error de base de datos: {str(e)}")
    except Exception as e:
        db.rollback()
        print(f"Error general: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    finally:
        cur.close()


# ==========================================
# COM-86 + COM-108b: VENTAS DEL DÍA (enlace directo OR inferencia legacy)
# ==========================================
@router.get("/padron/hoy")
def obtener_ventas_hoy(
    fecha: str = Query(None, description="Fecha YYYY-MM-DD (default: hoy)"),
    comedor_id: int = Query(None, description="COM-86: filtrar por comedor (opcional)"),
    db=Depends(get_db),
):
    """
    COM-86 + COM-108b: ventas del día. Con comedor_id, se aceptan las filas con
    enlace directo pd.comedor_id y las legacy NULL cuyo comensal tenga membresía
    activa en ese comedor (EXISTS, sin duplicados por multi-membresía).
    """
    fecha_eval = datetime.strptime(fecha, "%Y-%m-%d").date() if fecha else date.today()
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        if comedor_id:
            cur.execute(
                """
                SELECT pd.*,
                       COALESCE(c.nombres, 'Carga masiva (sin comensal)') AS nombres,
                       c.documento_identidad,
                       COALESCE(c.es_generico, FALSE) AS es_generico
                FROM padron_diario pd
                LEFT JOIN comensales c ON pd.comensal_id = c.id
                WHERE pd.fecha = %s
                  AND (
                    pd.comedor_id = %s
                    OR (pd.comedor_id IS NULL AND EXISTS (
                        SELECT 1 FROM usuario_comedor uc
                        WHERE uc.usuario_id = c.id AND uc.comedor_id = %s
                          AND uc.estado_activo = TRUE))
                  )
                ORDER BY pd.id DESC;
            """,
                (fecha_eval, comedor_id, comedor_id),
            )
        else:
            cur.execute(
                """
                SELECT pd.*,
                       COALESCE(c.nombres, 'Carga masiva (sin comensal)') AS nombres,
                       c.documento_identidad,
                       COALESCE(c.es_generico, FALSE) AS es_generico
                FROM padron_diario pd
                LEFT JOIN comensales c ON pd.comensal_id = c.id
                WHERE pd.fecha = %s
                ORDER BY pd.id DESC;
            """,
                (fecha_eval,),
            )
        return cur.fetchall()
    finally:
        cur.close()


# ==========================================
# COM-86 + COM-108b: ESTADÍSTICAS DEL DÍA
# ==========================================
@router.get("/padron/stats")
def obtener_estadisticas_padron(
    fecha: str = Query(None, description="Fecha YYYY-MM-DD (default: hoy)"),
    comedor_id: int = Query(None, description="COM-86: filtrar por comedor (opcional)"),
    db=Depends(get_db),
):
    """COM-86 + COM-108b: totales del día por tipo, con el mismo scoping de /hoy."""
    fecha_eval = datetime.strptime(fecha, "%Y-%m-%d").date() if fecha else date.today()
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        if comedor_id:
            cur.execute(
                """
                SELECT pd.tipo_comensal_venta AS tipo_comensal,
                       SUM(pd.raciones) AS total_raciones,
                       SUM(pd.monto_pagado) AS recaudacion
                FROM padron_diario pd
                LEFT JOIN comensales c ON pd.comensal_id = c.id
                WHERE pd.fecha = %s
                  AND (
                    pd.comedor_id = %s
                    OR (pd.comedor_id IS NULL AND EXISTS (
                        SELECT 1 FROM usuario_comedor uc
                        WHERE uc.usuario_id = c.id AND uc.comedor_id = %s
                          AND uc.estado_activo = TRUE))
                  )
                GROUP BY pd.tipo_comensal_venta;
            """,
                (fecha_eval, comedor_id, comedor_id),
            )
        else:
            cur.execute(
                """
                SELECT pd.tipo_comensal_venta AS tipo_comensal,
                       SUM(pd.raciones) AS total_raciones,
                       SUM(pd.monto_pagado) AS recaudacion
                FROM padron_diario pd
                WHERE pd.fecha = %s
                GROUP BY pd.tipo_comensal_venta;
            """,
                (fecha_eval,),
            )
        resultados = cur.fetchall()
        stats = {
            "Social": 0,
            "Afiliado": 0,
            "Normal": 0,
            "Cocinera": 0,
            "recaudacion_total": 0.0,
        }
        for row in resultados:
            stats[row["tipo_comensal"]] = int(row["total_raciones"])
            stats["recaudacion_total"] += float(row["recaudacion"])
        return stats
    finally:
        cur.close()


# ==========================================
# COM-63 v2 + COM-108b: CARGA MASIVA DE ATENCIONES HISTÓRICAS
# ==========================================
@router.post("/padron/carga-masiva")
async def carga_masiva_historica(
    file: UploadFile = File(...),
    comedor_id: Optional[int] = Form(None),
    db=Depends(get_db),
):
    """
    COM-63 v2 + COM-108b: carga masiva IDEMPOTENTE por fecha (y por comedor cuando
    se envía comedor_id). Estructura CSV: fecha;afiliados;publico;sociales;cocineras.
    * Con comedor_id: el borrado previo se ACOTA a ese comedor (no toca la historia
      de otros comedores) y los montos se valorizan con los precios vigentes DEL
      COMEDOR (COM-106). Las filas se insertan con comedor_id.
    * Sin comedor_id: comportamiento legacy exacto (borrado por fecha de todas las
      filas 'Carga histórica COM-63' y precios fijos históricos).
    """
    if not file.filename.endswith(".csv"):
        raise HTTPException(status_code=400, detail="El archivo debe ser CSV")
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        if comedor_id is not None:
            cur.execute("SELECT 1 FROM comedores WHERE id = %s;", (comedor_id,))
            if not cur.fetchone():
                raise HTTPException(
                    status_code=400, detail="El comedor indicado no existe."
                )
        contenido = await file.read()
        texto = contenido.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(texto), delimiter=";")
        agregado = {}
        filas_omitidas = 0
        detalle_omitidas = []
        for idx, fila in enumerate(reader, start=2):
            try:
                fecha_str = (fila.get("fecha") or "").strip()
                if not fecha_str:
                    detalle_omitidas.append({"fila": idx, "razon": "fecha vacía"})
                    filas_omitidas += 1
                    continue
                try:
                    fecha = datetime.strptime(fecha_str, "%Y-%m-%d").date()
                except ValueError:
                    try:
                        fecha = datetime.strptime(fecha_str, "%d/%m/%Y").date()
                    except ValueError:
                        detalle_omitidas.append(
                            {"fila": idx, "razon": f"fecha inválida: {fecha_str}"}
                        )
                        filas_omitidas += 1
                        continue
                afi = int(fila.get("afiliados", 0) or 0)
                pub = int(fila.get("publico", 0) or 0)
                soc = int(fila.get("sociales", 0) or 0)
                coc = int(fila.get("cocineras", 0) or 0)
                if afi + pub + soc + coc == 0:
                    detalle_omitidas.append(
                        {"fila": idx, "razon": "todos los tipos en 0"}
                    )
                    filas_omitidas += 1
                    continue
                dia = agregado.setdefault(
                    fecha, {"Afiliado": 0, "Normal": 0, "Social": 0, "Cocinera": 0}
                )
                dia["Afiliado"] += afi
                dia["Normal"] += pub
                dia["Social"] += soc
                dia["Cocinera"] += coc
            except Exception as e:
                detalle_omitidas.append({"fila": idx, "razon": str(e)})
                filas_omitidas += 1
        if not agregado:
            raise HTTPException(
                status_code=400, detail="El CSV no contiene filas válidas."
            )
        cur.execute("SELECT id FROM comensales WHERE documento_identidad = 'CO000000';")
        row_coc = cur.fetchone()
        if not row_coc:
            raise HTTPException(
                status_code=500, detail="Comensal genérico 'Cocinera' no existe"
            )
        cocinera_id = row_coc["id"]
        fechas = sorted(agregado.keys())
        # COM-63 v2 + COM-108b: idempotencia acotada al comedor cuando se envía.
        if comedor_id is not None and _hay_comedor_id(cur):
            cur.execute(
                """
                DELETE FROM padron_diario
                WHERE fecha = ANY(%s) AND observacion = 'Carga histórica COM-63'
                  AND comedor_id = %s;
            """,
                (fechas, comedor_id),
            )
        else:
            cur.execute(
                """
                DELETE FROM padron_diario
                WHERE fecha = ANY(%s) AND observacion = 'Carga histórica COM-63';
            """,
                (fechas,),
            )
        filas_reemplazadas = cur.rowcount
        # COM-108b: precios del comedor (COM-106); sin comedor, precios fijos legacy.
        if comedor_id is not None:
            precios = {
                t: float(precio_venta_vigente(cur, t, comedor_id=comedor_id))
                for t in ("Afiliado", "Normal", "Social")
            }
            precios["Cocinera"] = 0.0
        else:
            # COM-63 (trazabilidad): precios fijos históricos del piloto.
            precios = {
                "Afiliado": 3.00,
                "Normal": 5.00,
                "Social": 0.00,
                "Cocinera": 0.00,
            }
        ventas_creadas = 0
        con_columna = _hay_comedor_id(cur)
        for fecha in fechas:
            for tipo, cantidad in agregado[fecha].items():
                if cantidad <= 0:
                    continue
                comensal_id = cocinera_id if tipo == "Cocinera" else None
                monto = precios[tipo] * cantidad
                if con_columna:
                    cur.execute(
                        """
                        INSERT INTO padron_diario
                            (comensal_id, fecha, tipo_comensal_venta, raciones, monto_pagado,
                             tipo_menu, observacion, comedor_id)
                        VALUES (%s, %s, %s, %s, %s, 'Almuerzo regular', 'Carga histórica COM-63', %s)
                        RETURNING id;
                    """,
                        (comensal_id, fecha, tipo, cantidad, monto, comedor_id),
                    )
                else:
                    cur.execute(
                        """
                        INSERT INTO padron_diario
                            (comensal_id, fecha, tipo_comensal_venta, raciones, monto_pagado,
                             tipo_menu, observacion)
                        VALUES (%s, %s, %s, %s, %s, 'Almuerzo regular', 'Carga histórica COM-63')
                        RETURNING id;
                    """,
                        (comensal_id, fecha, tipo, cantidad, monto),
                    )
                if cur.fetchone():
                    ventas_creadas += 1
        db.commit()
        return {
            "filas_procesadas": len(fechas),
            "filas_omitidas": filas_omitidas,
            "ventas_creadas": ventas_creadas,
            "filas_historicas_reemplazadas": filas_reemplazadas,
            "detalle_omitidas": detalle_omitidas[:10],
            "rango_fechas": {
                "desde": fechas[0].isoformat(),
                "hasta": fechas[-1].isoformat(),
            },
            "comedor_id": comedor_id,
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Error al procesar CSV: {str(e)}")
    finally:
        cur.close()


# ==========================================
# COM-108b: MONITOREO MUNICIPAL EJECUTIVO (endpoints delgados)
# La lógica vive en ml/monitoreo_municipal.py. Esperado = plan VIGENTE del día.
# ==========================================
def _fecha_monitoreo(fecha):
    return datetime.strptime(fecha, "%Y-%m-%d").date() if fecha else date.today()


@router.get("/monitoreo/zonas")
def monitoreo_zonas(
    usuario_solicitante_id: int = Query(...),
    fecha: str = Query(None, description="YYYY-MM-DD (default: hoy)"),
    db=Depends(get_db),
):
    """Nivel 1: tarjetas por zona con semáforo, avance vs plan vigente y alertas."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        return resumen_zonas(cur, usuario_solicitante_id, _fecha_monitoreo(fecha))
    except ValueError as ve:
        raise HTTPException(status_code=403, detail=str(ve))
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Error al generar el monitoreo por zonas: {e}"
        )
    finally:
        cur.close()


@router.get("/monitoreo/zonas/{zona_id}")
def monitoreo_zona_detalle(
    zona_id: int,
    usuario_solicitante_id: int = Query(...),
    fecha: str = Query(None),
    db=Depends(get_db),
):
    """Nivel 2: comedores de la zona (0 = sin zona asignada), peor primero."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        return detalle_zona(
            cur, usuario_solicitante_id, zona_id, _fecha_monitoreo(fecha)
        )
    except ValueError as ve:
        raise HTTPException(status_code=404, detail=str(ve))
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Error al generar el detalle de la zona: {e}"
        )
    finally:
        cur.close()


@router.get("/monitoreo/comedores/{comedor_id}/dia")
def monitoreo_comedor_dia(
    comedor_id: int,
    usuario_solicitante_id: int = Query(...),
    fecha: str = Query(None),
    db=Depends(get_db),
):
    """Nivel 3: detalle del día del comedor (barra de progreso + últimas atenciones)."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        return dia_comedor(
            cur, usuario_solicitante_id, comedor_id, _fecha_monitoreo(fecha)
        )
    except ValueError as ve:
        raise HTTPException(status_code=403, detail=str(ve))
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Error al generar el día del comedor: {e}"
        )
    finally:
        cur.close()


@router.get("/monitoreo/alertas")
def monitoreo_alertas(
    usuario_solicitante_id: int = Query(...),
    fecha: str = Query(None),
    db=Depends(get_db),
):
    """Lista plana de alertas ejecutivas de los comedores visibles, peor primero."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        return alertas_dia(cur, usuario_solicitante_id, _fecha_monitoreo(fecha))
    except ValueError as ve:
        raise HTTPException(status_code=403, detail=str(ve))
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Error al generar las alertas: {e}"
        )
    finally:
        cur.close()
