"""
routers/comedores.py
Objetivo: Endpoints de comedores (COM-21), asociación de usuarios, contexto de
selección (COM-20), búsqueda (COM-26), directivos (COM-39) y catálogo de ZONAS
(COM-108a / COM-108c / COM-110).

COM-110:
* DELETE /comedores/zonas/{id}: elimina una zona; los comedores que la usaban
  quedan sin zona (zona_id y texto cache en NULL) y se reporta cuántos.
* GET/POST/DELETE /comedores/zonas/{id}/mapa: ver / subir / quitar la imagen de
  mapa de referencia de la zona (opcional, máx. 5 MB, solo imágenes).
* GET /comedores/zonas expone tiene_mapa / mapa_nombre / mapa_mime para la UI.
* GET /comedores/zonas/distritos-permitidos: distritos gestionables por el caller.
* POST /comedores/zonas/asignar: asigna o limpia la zona de un comedor, con
  permiso por distrito (permite al municipal gestionar los de su distrito).

COM-110 v3: SANEAMIENTO DE TIPADO (Pylance) SIN CAMBIOS DE CONTRATO.
* Parámetros opcionales de query declarados como Optional[...] en lugar de
  `str = None` / `int = None` (fix de "None is not assignable to str/int"):
  listar_comedores, listar_zonas, verificar_membresia.
* El endpoint de directivos usa el modelo tipado DirectivosUpdateInput en lugar de
  `data: dict` (fix de "Unknown | None" al pasar el solicitante a un parámetro int).
* Helpers con anotaciones de entrada/salida explícitas.
* Requiere schemas/comedor.py con `zona_id` (COM-108a) para ComedorCreate/Update.

COM-110 v4 (este archivo): FIX DEL ALCANCE MUNICIPAL EN ZONAS.
Síntoma reportado: un usuario Administrativo (municipal) de San Juan de Lurigancho
veía el selector con TODOS los distritos del país en lugar de cargar directamente
el distrito de su municipalidad.
Causa raíz: `es_administrativo_global()` devuelve True para TODO miembro del grupo
Administrativo cuya membresía no tiene comedor_id. Como el alcance municipal se
registra en `usuario_municipalidad` (no en `usuario_grupo.comedor_id`), TODOS los
municipales cumplen esa condición y caían en la rama "global = todos los distritos".
Corrección:
* Nuevo helper `_distritos_municipales_del_usuario()`: resuelve los distritos del
  usuario desde usuario_municipalidad activo, por FK municipalidades.distrito_id y,
  para municipalidades legacy sin FK, por texto (distrito + provincia + departamento)
  para evitar homónimos nacionales de distrito.
* PRECEDENCIA en los dos helpers de alcance: Admin de Sistemas -> todos;
  si el usuario tiene vínculo municipal -> SOLO esos distritos (aunque además figure
  como global); sin vínculo municipal y con alcance global real -> todos; si no, ninguno.
* La lógica anterior queda COMENTADA in situ por trazabilidad (convención del proyecto).
Ningún endpoint, clave de payload, comentario ni regla de negocio se elimina o renombra.

Uso: Registrado en main.py con prefijo /api/v1.
Nota: las subrutas /zonas* se declaran ANTES de /{comedor_id} para que FastAPI las
resuelva literalmente y no las interprete como un id de comedor.
Referencia: tickets COM-21 / COM-26 / COM-27 / COM-39 / COM-44 / COM-56 /
COM-108a / COM-108c / COM-110 (trazabilidad).
"""

from typing import Any, Dict, List, Optional

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    UploadFile,
    File,
    Form,
    Response,
)
from pydantic import BaseModel
import psycopg2
from psycopg2.extras import RealDictCursor

from database import get_db
from schemas.comedor import (
    ComedorCreate,
    ComedorUpdate,
    AsociarUsuarioInput,
    CambiarEstadoUsuarioComedorInput,
    DirectivosUpdateInput,
    ROLES_COMEDOR,
)
from permisos import (
    es_admin_sistema,
    es_admin_comedor,
    es_administrativo_global,
    GRUPO_ADMINISTRATIVO,
)

router = APIRouter(prefix="/comedores", tags=["Comedores"])

ROL_SISTEMA = "Administrador Sistema"
ROL_ADMIN_COMEDOR = "Administrador"
TIPOS_ZONA = ("asentamiento", "urbanizacion")
CARGOS_DIRECTIVOS = ("Presidente", "Tesorero", "Secretario")
MAX_MAPA_BYTES = 5 * 1024 * 1024  # 5 MB por imagen de mapa


# ==========================================
# HELPERS INTERNOS
# ==========================================
def _existe_comedor(cur, comedor_id: int) -> bool:
    cur.execute("SELECT 1 FROM comedores WHERE id = %s;", (comedor_id,))
    return cur.fetchone() is not None


def _validar_permiso_admin(cur, usuario_id: int, comedor_id: int) -> None:
    """COM-21/COM-22: admin de sistemas o admin del comedor."""
    if not (
        es_admin_sistema(cur, usuario_id)
        or es_admin_comedor(cur, usuario_id, comedor_id)
    ):
        raise HTTPException(
            status_code=403,
            detail="Sin permiso: solo el administrador del comedor o del sistema puede ejecutar esta acción.",
        )


def _distritos_municipales_del_usuario(cur, usuario_id: int) -> List[Dict[str, Any]]:
    """
    COM-110 v4 / COM-56: distritos a los que el usuario está vinculado por
    `usuario_municipalidad` con membresía ACTIVA. Es la fuente de verdad del alcance
    municipal (el grupo Administrativo no guarda el distrito en usuario_grupo).

    Resolución en dos vías, unidas sin duplicados:
      1) FK directa: municipalidades.distrito_id (municipalidades creadas/editadas
         con la cascada geográfica COM-27/COM-44).
      2) Fallback legacy por texto: para municipalidades sin distrito_id, se compara
         distrito + provincia + departamento. Se exige la jerarquía completa porque
         hay nombres de distrito repetidos a nivel nacional (homónimos).

    Retorna lista de {id, nombre}; vacía si el usuario no tiene vínculo municipal.
    """
    cur.execute(
        """
        SELECT DISTINCT d.id, d.nombre
        FROM usuario_municipalidad um
        JOIN municipalidades m ON m.id = um.municipalidad_id
        JOIN distritos d ON d.id = m.distrito_id
        WHERE um.usuario_id = %s AND um.estado_activo = TRUE
        UNION
        SELECT DISTINCT d.id, d.nombre
        FROM usuario_municipalidad um
        JOIN municipalidades m ON m.id = um.municipalidad_id
        JOIN provincias p ON LOWER(TRIM(p.nombre)) = LOWER(TRIM(m.provincia))
        JOIN departamentos dp ON dp.id = p.departamento_id
                             AND LOWER(TRIM(dp.nombre)) = LOWER(TRIM(m.departamento))
        JOIN distritos d ON d.provincia_id = p.id
                        AND LOWER(TRIM(d.nombre)) = LOWER(TRIM(m.distrito))
        WHERE um.usuario_id = %s AND um.estado_activo = TRUE
          AND m.distrito_id IS NULL
        ORDER BY nombre;
        """,
        (usuario_id, usuario_id),
    )
    return list(cur.fetchall())


def _puede_gestionar_zonas_distrito(cur, usuario_id: int, distrito_id: int) -> bool:
    """
    COM-108a + COM-110 v4: gestión del catálogo de zonas de un distrito.

    PRECEDENCIA (v4):
      1) Admin de Sistemas -> siempre.
      2) Usuario con vínculo municipal activo -> SOLO sus distritos, aunque además
         figure como "global" (ver causa raíz en el docstring del módulo).
      3) Sin vínculo municipal y con alcance global real -> todos.
      4) En cualquier otro caso -> ninguno.

    COM-110 v3 (trazabilidad): orden anterior, que hacía que TODO municipal heredara
    el alcance global y pudiera escribir zonas de cualquier distrito:
        if es_admin_sistema(cur, usuario_id):
            return True
        if es_administrativo_global(cur, usuario_id):
            return True
        cur.execute("SELECT 1 FROM usuario_municipalidad um ... m.distrito_id = %s ...")
        return cur.fetchone() is not None
    """
    if es_admin_sistema(cur, usuario_id):
        return True
    municipales = _distritos_municipales_del_usuario(cur, usuario_id)
    if municipales:
        return int(distrito_id) in {int(d["id"]) for d in municipales}
    if es_administrativo_global(cur, usuario_id):
        return True
    return False


def _distritos_permitidos_zonas(cur, usuario_id: int) -> List[Dict[str, Any]]:
    """
    COM-108c + COM-110 v4: distritos gestionables por el caller.
    Un municipal con un solo distrito recibe exactamente ese distrito, de modo que
    la vista Zonas lo carga automáticamente y no muestra el selector.

    COM-110 v3 (trazabilidad): consulta anterior, con la rama global ANTES del
    vínculo municipal (devolvía el catálogo nacional a los municipales):
        if es_admin_sistema(cur, usuario_id) or es_administrativo_global(cur, usuario_id):
            cur.execute("SELECT id, nombre FROM distritos ORDER BY nombre;")
            return list(cur.fetchall())
        cur.execute("SELECT DISTINCT d.id, d.nombre FROM usuario_municipalidad um
                     JOIN municipalidades m ... JOIN distritos d ON d.id = m.distrito_id ...")
        return list(cur.fetchall())
    """
    if es_admin_sistema(cur, usuario_id):
        cur.execute("SELECT id, nombre FROM distritos ORDER BY nombre;")
        return list(cur.fetchall())
    municipales = _distritos_municipales_del_usuario(cur, usuario_id)
    if municipales:
        return municipales
    if es_administrativo_global(cur, usuario_id):
        cur.execute("SELECT id, nombre FROM distritos ORDER BY nombre;")
        return list(cur.fetchall())
    return []


def _resolver_ubicacion(
    cur, departamento_id: int, provincia_id: int, distrito_id: int
) -> Dict[str, str]:
    """COM-44: resuelve nombres y valida la jerarquía geográfica."""
    cur.execute(
        "SELECT id, nombre FROM departamentos WHERE id = %s;", (departamento_id,)
    )
    dep = cur.fetchone()
    if not dep:
        raise HTTPException(
            status_code=400,
            detail=f"Departamento con id {departamento_id} no existe.",
        )
    cur.execute(
        """
        SELECT id, nombre, departamento_id FROM provincias
        WHERE id = %s AND departamento_id = %s;
        """,
        (provincia_id, departamento_id),
    )
    prov = cur.fetchone()
    if not prov:
        raise HTTPException(
            status_code=400,
            detail=f"La provincia {provincia_id} no pertenece al departamento {departamento_id}.",
        )
    cur.execute(
        """
        SELECT id, nombre, provincia_id FROM distritos
        WHERE id = %s AND provincia_id = %s;
        """,
        (distrito_id, provincia_id),
    )
    dist = cur.fetchone()
    if not dist:
        raise HTTPException(
            status_code=400,
            detail=f"El distrito {distrito_id} no pertenece a la provincia {provincia_id}.",
        )
    return {
        "departamento": dep["nombre"],
        "ciudad": prov["nombre"],
        "distrito": dist["nombre"],
    }


def _resolver_zona(cur, zona_id: Optional[int], distrito_id: int) -> Optional[str]:
    """COM-108a: valida zona existente y del distrito; retorna su nombre o None."""
    if zona_id is None:
        return None
    cur.execute("SELECT id, nombre, distrito_id FROM zonas WHERE id = %s;", (zona_id,))
    z = cur.fetchone()
    if not z:
        raise HTTPException(status_code=400, detail=f"La zona {zona_id} no existe.")
    if int(z["distrito_id"]) != int(distrito_id):
        raise HTTPException(
            status_code=400,
            detail="La zona seleccionada no pertenece al distrito del comedor.",
        )
    return z["nombre"]


# ==========================================
# CATÁLOGO DE ZONAS (subrutas /zonas*, antes de /{comedor_id})
# ==========================================
class ZonaCreate(BaseModel):
    usuario_solicitante_id: int
    distrito_id: int
    nombre: str
    tipo: str = "asentamiento"


class ZonaUpdate(BaseModel):
    usuario_solicitante_id: int
    nombre: Optional[str] = None
    tipo: Optional[str] = None
    estado_activo: Optional[bool] = None


class AsignarZonaInput(BaseModel):
    """COM-108c: asigna (o limpia con null) la zona de un comedor."""

    usuario_solicitante_id: int
    comedor_id: int
    zona_id: Optional[int] = None


@router.get("/zonas/distritos-permitidos")
def distritos_permitidos_zonas(usuario_solicitante_id: int, db=Depends(get_db)):
    """COM-108c + COM-110 v4: distritos gestionables (municipal = solo los suyos)."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        return _distritos_permitidos_zonas(cur, usuario_solicitante_id)
    finally:
        cur.close()


@router.get("/zonas")
def listar_zonas(distrito_id: Optional[int] = None, db=Depends(get_db)):
    """COM-108a + COM-110: catálogo de zonas; expone tiene_mapa para la miniatura."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        query = """
            SELECT z.id, z.distrito_id, z.nombre, z.tipo, z.estado_activo,
                   d.nombre AS distrito_nombre,
                   (z.mapa_imagen IS NOT NULL) AS tiene_mapa,
                   z.mapa_nombre, z.mapa_mime
            FROM zonas z
            JOIN distritos d ON d.id = z.distrito_id
            WHERE 1=1
        """
        params: List[Any] = []
        if distrito_id is not None:
            query += " AND z.distrito_id = %s"
            params.append(distrito_id)
        query += " ORDER BY d.nombre, z.nombre;"
        cur.execute(query, params)
        return cur.fetchall()
    finally:
        cur.close()


@router.post("/zonas", status_code=201)
def crear_zona(data: ZonaCreate, db=Depends(get_db)):
    """COM-108a: crea una zona en el catálogo del distrito."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        nombre = (data.nombre or "").strip()
        if not nombre:
            raise HTTPException(
                status_code=400, detail="El nombre de la zona es obligatorio."
            )
        if data.tipo not in TIPOS_ZONA:
            raise HTTPException(
                status_code=400, detail=f"Tipo inválido: use uno de {TIPOS_ZONA}."
            )
        cur.execute("SELECT 1 FROM distritos WHERE id = %s;", (data.distrito_id,))
        if not cur.fetchone():
            raise HTTPException(
                status_code=400, detail="El distrito indicado no existe."
            )
        if not _puede_gestionar_zonas_distrito(
            cur, data.usuario_solicitante_id, data.distrito_id
        ):
            raise HTTPException(
                status_code=403, detail="Sin permiso sobre el distrito de la zona."
            )
        cur.execute(
            "INSERT INTO zonas (distrito_id, nombre, tipo) VALUES (%s, %s, %s) RETURNING id;",
            (data.distrito_id, nombre, data.tipo),
        )
        nuevo_id = cur.fetchone()["id"]
        db.commit()
        return {"id": nuevo_id, "message": "Zona creada exitosamente."}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        if "unique" in str(e).lower():
            raise HTTPException(
                status_code=400,
                detail="Ya existe una zona con ese nombre en el distrito.",
            )
        raise HTTPException(status_code=400, detail=f"Error al crear la zona: {e}")
    finally:
        cur.close()


@router.put("/zonas/{zona_id}")
def actualizar_zona(zona_id: int, data: ZonaUpdate, db=Depends(get_db)):
    """COM-108a: edita nombre/tipo/estado; sincroniza el texto cache en comedores."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute(
            "SELECT id, distrito_id, nombre FROM zonas WHERE id = %s;", (zona_id,)
        )
        zona = cur.fetchone()
        if not zona:
            raise HTTPException(status_code=404, detail="Zona no encontrada.")
        if not _puede_gestionar_zonas_distrito(
            cur, data.usuario_solicitante_id, zona["distrito_id"]
        ):
            raise HTTPException(
                status_code=403, detail="Sin permiso sobre el distrito de la zona."
            )
        sets: List[str] = []
        params: List[Any] = []
        if data.nombre is not None:
            nombre = data.nombre.strip()
            if not nombre:
                raise HTTPException(
                    status_code=400,
                    detail="El nombre de la zona no puede quedar vacío.",
                )
            sets.append("nombre = %s")
            params.append(nombre)
        if data.tipo is not None:
            if data.tipo not in TIPOS_ZONA:
                raise HTTPException(
                    status_code=400, detail=f"Tipo inválido: use uno de {TIPOS_ZONA}."
                )
            sets.append("tipo = %s")
            params.append(data.tipo)
        if data.estado_activo is not None:
            sets.append("estado_activo = %s")
            params.append(data.estado_activo)
        if not sets:
            raise HTTPException(
                status_code=400, detail="No hay campos para actualizar."
            )
        params.append(zona_id)
        cur.execute(
            f"UPDATE zonas SET {', '.join(sets)} WHERE id = %s RETURNING nombre;",
            params,
        )
        nuevo_nombre = cur.fetchone()["nombre"]
        cur.execute(
            "UPDATE comedores SET zona = %s WHERE zona_id = %s;",
            (nuevo_nombre, zona_id),
        )
        db.commit()
        return {"message": "Zona actualizada exitosamente."}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        if "unique" in str(e).lower():
            raise HTTPException(
                status_code=400,
                detail="Ya existe una zona con ese nombre en el distrito.",
            )
        raise HTTPException(status_code=400, detail=f"Error al actualizar la zona: {e}")
    finally:
        cur.close()


@router.delete("/zonas/{zona_id}")
def eliminar_zona(
    zona_id: int, usuario_solicitante_id: int = Query(...), db=Depends(get_db)
):
    """COM-110: elimina la zona; los comedores que la usaban quedan sin zona."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute(
            "SELECT id, distrito_id, nombre FROM zonas WHERE id = %s;", (zona_id,)
        )
        zona = cur.fetchone()
        if not zona:
            raise HTTPException(status_code=404, detail="Zona no encontrada.")
        if not _puede_gestionar_zonas_distrito(
            cur, usuario_solicitante_id, zona["distrito_id"]
        ):
            raise HTTPException(
                status_code=403, detail="Sin permiso sobre el distrito de la zona."
            )
        cur.execute(
            "SELECT COUNT(*) AS n FROM comedores WHERE zona_id = %s;", (zona_id,)
        )
        desasignados = int(cur.fetchone()["n"])
        cur.execute(
            "UPDATE comedores SET zona_id = NULL, zona = NULL WHERE zona_id = %s;",
            (zona_id,),
        )
        cur.execute("DELETE FROM zonas WHERE id = %s;", (zona_id,))
        db.commit()
        return {
            "message": f"Zona '{zona['nombre']}' eliminada.",
            "comedores_desasignados": desasignados,
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Error al eliminar la zona: {e}")
    finally:
        cur.close()


@router.post("/zonas/asignar")
def asignar_zona_comedor(data: AsignarZonaInput, db=Depends(get_db)):
    """COM-108c: asigna o limpia la zona de un comedor, con permiso por distrito."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute(
            "SELECT id, distrito_id, nombre FROM comedores WHERE id = %s;",
            (data.comedor_id,),
        )
        comedor = cur.fetchone()
        if not comedor:
            raise HTTPException(status_code=404, detail="Comedor no encontrado.")
        if not _puede_gestionar_zonas_distrito(
            cur, data.usuario_solicitante_id, comedor["distrito_id"]
        ):
            raise HTTPException(
                status_code=403, detail="Sin permiso sobre el distrito del comedor."
            )
        zona_nombre = _resolver_zona(cur, data.zona_id, comedor["distrito_id"])
        cur.execute(
            "UPDATE comedores SET zona_id = %s, zona = %s WHERE id = %s RETURNING id;",
            (data.zona_id, zona_nombre, data.comedor_id),
        )
        db.commit()
        return {
            "message": "Zona del comedor actualizada.",
            "comedor_id": data.comedor_id,
            "zona_id": data.zona_id,
            "zona_nombre": zona_nombre,
        }
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Error al asignar la zona: {e}")
    finally:
        cur.close()


# ---- COM-110: imagen de mapa de referencia por zona ----
@router.get("/zonas/{zona_id}/mapa")
def obtener_mapa_zona(zona_id: int, db=Depends(get_db)):
    """COM-110: sirve la imagen de mapa de la zona como bytes con su mime."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute(
            "SELECT mapa_imagen, mapa_mime FROM zonas WHERE id = %s;", (zona_id,)
        )
        row = cur.fetchone()
        if not row or row["mapa_imagen"] is None:
            raise HTTPException(
                status_code=404, detail="La zona no tiene imagen de mapa."
            )
        return Response(
            content=bytes(row["mapa_imagen"]),
            media_type=row["mapa_mime"] or "image/png",
        )
    finally:
        cur.close()


@router.post("/zonas/{zona_id}/mapa")
async def subir_mapa_zona(
    zona_id: int,
    usuario_solicitante_id: int = Form(...),
    file: UploadFile = File(...),
    db=Depends(get_db),
):
    """COM-110: sube o reemplaza la imagen de mapa (máx. 5 MB, solo imágenes)."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute("SELECT id, distrito_id FROM zonas WHERE id = %s;", (zona_id,))
        zona = cur.fetchone()
        if not zona:
            raise HTTPException(status_code=404, detail="Zona no encontrada.")
        if not _puede_gestionar_zonas_distrito(
            cur, usuario_solicitante_id, zona["distrito_id"]
        ):
            raise HTTPException(
                status_code=403, detail="Sin permiso sobre el distrito de la zona."
            )
        mime = (file.content_type or "").lower()
        if not mime.startswith("image/"):
            raise HTTPException(
                status_code=400,
                detail="El archivo debe ser una imagen (PNG, JPG, WEBP...).",
            )
        contenido = await file.read()
        if len(contenido) == 0:
            raise HTTPException(status_code=400, detail="La imagen está vacía.")
        if len(contenido) > MAX_MAPA_BYTES:
            raise HTTPException(
                status_code=400, detail="La imagen supera el máximo de 5 MB."
            )
        cur.execute(
            """
            UPDATE zonas SET mapa_imagen = %s, mapa_mime = %s, mapa_nombre = %s
            WHERE id = %s;
            """,
            (
                psycopg2.Binary(contenido),
                mime,
                (file.filename or "mapa")[:160],
                zona_id,
            ),
        )
        db.commit()
        return {"message": "Mapa de la zona actualizado.", "tiene_mapa": True}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Error al subir el mapa: {e}")
    finally:
        cur.close()


@router.delete("/zonas/{zona_id}/mapa")
def quitar_mapa_zona(
    zona_id: int, usuario_solicitante_id: int = Query(...), db=Depends(get_db)
):
    """COM-110: elimina la imagen de mapa de la zona."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute("SELECT id, distrito_id FROM zonas WHERE id = %s;", (zona_id,))
        zona = cur.fetchone()
        if not zona:
            raise HTTPException(status_code=404, detail="Zona no encontrada.")
        if not _puede_gestionar_zonas_distrito(
            cur, usuario_solicitante_id, zona["distrito_id"]
        ):
            raise HTTPException(
                status_code=403, detail="Sin permiso sobre el distrito de la zona."
            )
        cur.execute(
            "UPDATE zonas SET mapa_imagen = NULL, mapa_mime = NULL, mapa_nombre = NULL WHERE id = %s;",
            (zona_id,),
        )
        db.commit()
        return {"message": "Mapa de la zona eliminado.", "tiene_mapa": False}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Error al quitar el mapa: {e}")
    finally:
        cur.close()


# ==========================================
# ENDPOINTS DE COMEDORES (CATÁLOGO)
# ==========================================
@router.get("")
def listar_comedores(
    departamento: Optional[str] = None,
    distrito: Optional[str] = None,
    nombre: Optional[str] = None,
    db=Depends(get_db),
):
    """COM-44: JOIN geográfico. COM-108a: JOIN zonas (zona_nombre)."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        query = """
            SELECT c.*, d.nombre AS departamento_nombre, p.nombre AS provincia_nombre,
                   di.nombre AS distrito_nombre, z.nombre AS zona_nombre
            FROM comedores c
            LEFT JOIN departamentos d ON d.id = c.departamento_id
            LEFT JOIN provincias p ON p.id = c.provincia_id
            LEFT JOIN distritos di ON di.id = c.distrito_id
            LEFT JOIN zonas z ON z.id = c.zona_id
            WHERE 1=1
        """
        params: List[Any] = []
        if departamento:
            query += " AND (c.departamento ILIKE %s OR d.nombre ILIKE %s)"
            params.extend([f"%{departamento}%", f"%{departamento}%"])
        if distrito:
            query += " AND (c.distrito ILIKE %s OR di.nombre ILIKE %s)"
            params.extend([f"%{distrito}%", f"%{distrito}%"])
        if nombre:
            query += " AND c.nombre ILIKE %s"
            params.append(f"%{nombre}%")
        query += (
            " ORDER BY COALESCE(d.nombre, c.departamento),"
            " COALESCE(p.nombre, c.ciudad),"
            " COALESCE(di.nombre, c.distrito), c.nombre;"
        )
        cur.execute(query, params)
        return cur.fetchall()
    finally:
        cur.close()


# IMPORTANTE: rutas fijas antes de /{comedor_id}
@router.get("/por-usuario/{usuario_id}")
def comedores_de_usuario(usuario_id: int, db=Depends(get_db)):
    """Comedores (y estado/rol) a los que pertenece un usuario."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute(
            """
            SELECT c.*, uc.rol AS rol_comedor, uc.estado_activo
            FROM usuario_comedor uc
            JOIN comedores c ON c.id = uc.comedor_id
            WHERE uc.usuario_id = %s
            ORDER BY c.nombre;
            """,
            (usuario_id,),
        )
        return cur.fetchall()
    finally:
        cur.close()


@router.get("/usuarios/buscar")
def buscar_usuario_por_documento(documento: str, db=Depends(get_db)):
    """COM-21: búsqueda de usuario por documento para el flujo de asociación."""
    if not documento or not documento.strip():
        raise HTTPException(
            status_code=400, detail="Debe indicar un documento de búsqueda."
        )
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute(
            """
            SELECT id, tipo_documento, documento_identidad, nombres,
                   apellido_paterno, apellido_materno, rol, estado_activo
            FROM usuarios WHERE documento_identidad = %s;
            """,
            (documento.strip(),),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(
                status_code=404, detail="Usuario no encontrado con ese documento."
            )
        return row
    finally:
        cur.close()


@router.get("/buscar")
def buscar_comedores(q: str = "", db=Depends(get_db)):
    """COM-26: búsqueda por nombre o ubicación; COM-44: también nombres resueltos."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        like = f"%{q}%" if q.strip() else "%"
        cur.execute(
            """
            SELECT c.id, c.nombre,
                   COALESCE(d.nombre, c.departamento) AS departamento,
                   COALESCE(p.nombre, c.ciudad) AS ciudad,
                   COALESCE(di.nombre, c.distrito) AS distrito, c.zona
            FROM comedores c
            LEFT JOIN departamentos d ON d.id = c.departamento_id
            LEFT JOIN provincias p ON p.id = c.provincia_id
            LEFT JOIN distritos di ON di.id = c.distrito_id
            WHERE c.nombre ILIKE %s OR c.departamento ILIKE %s OR c.ciudad ILIKE %s
               OR c.distrito ILIKE %s OR d.nombre ILIKE %s OR p.nombre ILIKE %s
               OR di.nombre ILIKE %s
            ORDER BY c.nombre LIMIT 15;
            """,
            (like, like, like, like, like, like, like),
        )
        return cur.fetchall()
    finally:
        cur.close()


# ==========================================
# COM-20: CONTEXTO DE SELECCIÓN Y VERIFICACIÓN
# ==========================================
@router.get("/contexto-seleccion")
def contexto_seleccion(usuario_id: int, db=Depends(get_db)):
    """COM-20: perfil, membresías activas y alcance global."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        if es_admin_sistema(cur, usuario_id):
            perfil = "SISTEMA"
        else:
            cur.execute(
                """
                SELECT 1 FROM usuario_grupo ug
                JOIN grupos_usuario g ON g.id = ug.grupo_id
                WHERE ug.usuario_id = %s AND ug.estado_activo = TRUE AND g.nombre = %s
                LIMIT 1;
                """,
                (usuario_id, GRUPO_ADMINISTRATIVO),
            )
            perfil = "ADMINISTRATIVO" if cur.fetchone() else "COMEDOR"
        cur.execute(
            """
            SELECT uc.comedor_id, uc.rol AS rol_comedor,
                   c.departamento, c.ciudad, c.distrito, c.zona, c.nombre
            FROM usuario_comedor uc
            JOIN comedores c ON c.id = uc.comedor_id
            WHERE uc.usuario_id = %s AND uc.estado_activo = TRUE
            ORDER BY c.departamento, c.ciudad, c.distrito, c.nombre;
            """,
            (usuario_id,),
        )
        membresias = cur.fetchall()
        alcance_global = False
        if perfil == "ADMINISTRATIVO":
            cur.execute(
                """
                SELECT 1 FROM usuario_grupo ug
                JOIN grupos_usuario g ON g.id = ug.grupo_id
                WHERE ug.usuario_id = %s AND ug.estado_activo = TRUE AND g.nombre = %s
                  AND ug.comedor_id IS NULL
                LIMIT 1;
                """,
                (usuario_id, GRUPO_ADMINISTRATIVO),
            )
            alcance_global = cur.fetchone() is not None
        return {
            "perfil": perfil,
            "membresias_activas": membresias,
            "alcance_global": alcance_global,
        }
    finally:
        cur.close()


@router.get("/verificar-membresia")
def verificar_membresia(
    usuario_id: int,
    comedor_id: Optional[int] = None,
    perfil: str = "COMEDOR",
    db=Depends(get_db),
):
    """COM-20: verifica que el usuario sigue activo en el contexto recordado."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        if perfil == "SISTEMA":
            activo = es_admin_sistema(cur, usuario_id)
        elif perfil == "ADMINISTRATIVO":
            cur.execute(
                """
                SELECT 1 FROM usuario_grupo ug
                JOIN grupos_usuario g ON g.id = ug.grupo_id
                WHERE ug.usuario_id = %s AND ug.estado_activo = TRUE AND g.nombre = %s
                LIMIT 1;
                """,
                (usuario_id, GRUPO_ADMINISTRATIVO),
            )
            activo = cur.fetchone() is not None
        else:
            if comedor_id is None:
                activo = False
            else:
                cur.execute(
                    """
                    SELECT 1 FROM usuario_comedor
                    WHERE usuario_id = %s AND comedor_id = %s AND estado_activo = TRUE;
                    """,
                    (usuario_id, comedor_id),
                )
                activo = cur.fetchone() is not None
        return {"activo": bool(activo)}
    finally:
        cur.close()


# ==========================================
# CRUD DE COMEDORES (COM-21 + COM-44 + COM-108a)
# ==========================================
@router.post("", status_code=201)
def crear_comedor(data: ComedorCreate, db=Depends(get_db)):
    """Crea un comedor (Admin de Sistemas). COM-108a: zona_id validado por distrito."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        if not es_admin_sistema(cur, data.usuario_solicitante_id):
            raise HTTPException(
                status_code=403,
                detail="Solo el Administrador del Sistema puede crear comedores.",
            )
        nombres = _resolver_ubicacion(
            cur, data.departamento_id, data.provincia_id, data.distrito_id
        )
        zona_nombre = _resolver_zona(cur, data.zona_id, data.distrito_id)
        zona_texto = zona_nombre if zona_nombre is not None else data.zona
        cur.execute(
            """
            INSERT INTO comedores
                (departamento_id, provincia_id, distrito_id, departamento, ciudad, distrito,
                 zona, zona_id, nombre, direccion, link_ubicacion, fecha_fundacion)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id;
            """,
            (
                data.departamento_id,
                data.provincia_id,
                data.distrito_id,
                nombres["departamento"],
                nombres["ciudad"],
                nombres["distrito"],
                zona_texto,
                data.zona_id,
                data.nombre,
                data.direccion,
                data.link_ubicacion,
                data.fecha_fundacion,
            ),
        )
        nuevo_id = cur.fetchone()["id"]
        db.commit()
        return {"id": nuevo_id, "message": "Comedor creado exitosamente."}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        if "unique" in str(e).lower():
            raise HTTPException(
                status_code=400, detail="Ya existe un comedor con ese nombre."
            )
        raise HTTPException(status_code=400, detail=f"Error al crear el comedor: {e}")
    finally:
        cur.close()


@router.get("/{comedor_id}")
def obtener_comedor(comedor_id: int, db=Depends(get_db)):
    """Detalle de comedor. COM-44: nombres geográficos. COM-108a: zona_nombre."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        cur.execute(
            """
            SELECT c.*, d.nombre AS departamento_nombre, p.nombre AS provincia_nombre,
                   di.nombre AS distrito_nombre, z.nombre AS zona_nombre
            FROM comedores c
            LEFT JOIN departamentos d ON d.id = c.departamento_id
            LEFT JOIN provincias p ON p.id = c.provincia_id
            LEFT JOIN distritos di ON di.id = c.distrito_id
            LEFT JOIN zonas z ON z.id = c.zona_id
            WHERE c.id = %s;
            """,
            (comedor_id,),
        )
        row = cur.fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Comedor no encontrado.")
        return row
    finally:
        cur.close()


@router.put("/{comedor_id}")
def actualizar_comedor(comedor_id: int, data: ComedorUpdate, db=Depends(get_db)):
    """
    Actualización parcial (admin de sistemas o quien gestiona el comedor).
    COM-44: si cambian FK geográficos, refresca los textos cache.
    COM-108a: zona_id validado contra el distrito; null explícito limpia la zona.
    """
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        if not _existe_comedor(cur, comedor_id):
            raise HTTPException(status_code=404, detail="Comedor no encontrado.")
        _validar_permiso_admin(cur, data.usuario_solicitante_id, comedor_id)
        crudos = data.model_dump(exclude_unset=True)
        # COM-108a: zona_id se separa del resto para poder distinguir "no enviado"
        # de "enviado en null" (limpiar la zona asignada al comedor).
        zona_id_presente = "zona_id" in crudos
        zona_id_valor = crudos.pop("zona_id", None)
        campos = {
            k: v
            for k, v in crudos.items()
            if k != "usuario_solicitante_id" and v is not None
        }
        if not campos and not zona_id_presente:
            raise HTTPException(
                status_code=400, detail="No hay campos para actualizar."
            )
        cur.execute(
            "SELECT departamento_id, provincia_id, distrito_id FROM comedores WHERE id = %s;",
            (comedor_id,),
        )
        actuales = cur.fetchone()
        distrito_efectivo = actuales["distrito_id"]
        # COM-44: si cambia algún FK geográfico se resuelve la jerarquía completa
        # (usando el valor nuevo o el actual para los que no vienen) y se refrescan
        # los textos cache que consumen los filtros legacy del listado.
        if any(k in campos for k in ("departamento_id", "provincia_id", "distrito_id")):
            dep_id = campos.get("departamento_id", actuales["departamento_id"])
            prov_id = campos.get("provincia_id", actuales["provincia_id"])
            dist_id = campos.get("distrito_id", actuales["distrito_id"])
            if dep_id and prov_id and dist_id:
                nombres = _resolver_ubicacion(cur, dep_id, prov_id, dist_id)
                campos["departamento_id"] = dep_id
                campos["provincia_id"] = prov_id
                campos["distrito_id"] = dist_id
                campos["departamento"] = nombres["departamento"]
                campos["ciudad"] = nombres["ciudad"]
                campos["distrito"] = nombres["distrito"]
                distrito_efectivo = dist_id
        if zona_id_presente:
            zona_nombre = _resolver_zona(cur, zona_id_valor, distrito_efectivo)
            campos["zona_id"] = zona_id_valor
            if zona_nombre is not None:
                campos["zona"] = zona_nombre
        sets = ", ".join([f"{k} = %s" for k in campos.keys()])
        cur.execute(
            f"UPDATE comedores SET {sets} WHERE id = %s RETURNING id;",
            list(campos.values()) + [comedor_id],
        )
        db.commit()
        return {"message": "Comedor actualizado exitosamente."}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=400, detail=f"Error al actualizar el comedor: {e}"
        )
    finally:
        cur.close()


# ==========================================
# ASOCIACIÓN USUARIO-COMEDOR (COM-21)
# ==========================================
@router.get("/{comedor_id}/usuarios")
def usuarios_del_comedor(comedor_id: int, db=Depends(get_db)):
    """Usuarios asociados al comedor con su rol y estado."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        if not _existe_comedor(cur, comedor_id):
            raise HTTPException(status_code=404, detail="Comedor no encontrado.")
        cur.execute(
            """
            SELECT uc.id, uc.usuario_id, uc.rol, uc.estado_activo,
                   uc.desactivado_por, uc.fecha_desactivacion,
                   u.nombres, u.apellido_paterno, u.apellido_materno,
                   u.tipo_documento, u.documento_identidad
            FROM usuario_comedor uc
            JOIN usuarios u ON u.id = uc.usuario_id
            WHERE uc.comedor_id = %s
            ORDER BY u.nombres;
            """,
            (comedor_id,),
        )
        return cur.fetchall()
    finally:
        cur.close()


@router.post("/{comedor_id}/usuarios", status_code=201)
def asociar_usuario(comedor_id: int, data: AsociarUsuarioInput, db=Depends(get_db)):
    """Asocia un usuario existente al comedor con un rol inicial."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        if not _existe_comedor(cur, comedor_id):
            raise HTTPException(status_code=404, detail="Comedor no encontrado.")
        _validar_permiso_admin(cur, data.usuario_solicitante_id, comedor_id)
        if data.rol not in ROLES_COMEDOR:
            raise HTTPException(
                status_code=400,
                detail=f"Rol inválido. Permitidos: {', '.join(ROLES_COMEDOR)}.",
            )
        cur.execute("SELECT 1 FROM usuarios WHERE id = %s;", (data.usuario_id,))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail="Usuario no encontrado.")
        cur.execute(
            "SELECT 1 FROM usuario_comedor WHERE usuario_id = %s AND comedor_id = %s;",
            (data.usuario_id, comedor_id),
        )
        if cur.fetchone():
            raise HTTPException(
                status_code=400, detail="El usuario ya está asociado a este comedor."
            )
        cur.execute(
            """
            INSERT INTO usuario_comedor (usuario_id, comedor_id, rol, estado_activo)
            VALUES (%s, %s, %s, TRUE) RETURNING id;
            """,
            (data.usuario_id, comedor_id, data.rol),
        )
        nuevo_id = cur.fetchone()["id"]
        db.commit()
        return {"id": nuevo_id, "message": "Usuario asociado al comedor exitosamente."}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Error al asociar el usuario: {e}")
    finally:
        cur.close()


@router.put("/{comedor_id}/usuarios/{usuario_id}")
def cambiar_estado_usuario(
    comedor_id: int,
    usuario_id: int,
    data: CambiarEstadoUsuarioComedorInput,
    db=Depends(get_db),
):
    """Activa/desactiva a un usuario DENTRO de un comedor (estado por comedor)."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        if not _existe_comedor(cur, comedor_id):
            raise HTTPException(status_code=404, detail="Comedor no encontrado.")
        _validar_permiso_admin(cur, data.usuario_solicitante_id, comedor_id)
        cur.execute(
            "SELECT * FROM usuario_comedor WHERE usuario_id = %s AND comedor_id = %s;",
            (usuario_id, comedor_id),
        )
        registro = cur.fetchone()
        if not registro:
            raise HTTPException(
                status_code=404, detail="El usuario no está asociado a este comedor."
            )
        if not data.estado_activo and usuario_id == data.usuario_solicitante_id:
            raise HTTPException(
                status_code=400,
                detail="No puedes desactivarte a ti mismo en este comedor.",
            )
        # COM-21: el comedor no puede quedar sin su último administrador activo;
        # el Admin de Sistemas sí puede forjar esa desactivación.
        if (
            not data.estado_activo
            and registro["rol"] == ROL_ADMIN_COMEDOR
            and registro["estado_activo"]
        ):
            if not es_admin_sistema(cur, data.usuario_solicitante_id):
                cur.execute(
                    """
                    SELECT COUNT(*) AS n FROM usuario_comedor
                    WHERE comedor_id = %s AND rol = %s AND estado_activo = TRUE;
                    """,
                    (comedor_id, ROL_ADMIN_COMEDOR),
                )
                if cur.fetchone()["n"] <= 1:
                    raise HTTPException(
                        status_code=400,
                        detail="No se puede desactivar al último administrador activo del comedor.",
                    )
        if data.estado_activo:
            cur.execute(
                """
                UPDATE usuario_comedor
                SET estado_activo = TRUE, desactivado_por = NULL, fecha_desactivacion = NULL
                WHERE usuario_id = %s AND comedor_id = %s;
                """,
                (usuario_id, comedor_id),
            )
        else:
            cur.execute(
                """
                UPDATE usuario_comedor
                SET estado_activo = FALSE, desactivado_por = %s,
                    fecha_desactivacion = CURRENT_TIMESTAMP - INTERVAL '5 hours'
                WHERE usuario_id = %s AND comedor_id = %s;
                """,
                (data.usuario_solicitante_id, usuario_id, comedor_id),
            )
        db.commit()
        accion = "activado" if data.estado_activo else "desactivado"
        return {"message": f"Usuario {accion} en el comedor exitosamente."}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Error al cambiar el estado: {e}")
    finally:
        cur.close()


# ==========================================
# COM-39: DIRECTIVOS DEL COMEDOR (payload tipado, COM-110 v3)
# ==========================================
@router.get("/{comedor_id}/directivos")
def directivos_del_comedor(
    comedor_id: int, usuario_solicitante_id: int, db=Depends(get_db)
):
    """Cargos directivos activos del comedor (Presidente/Tesorero/Secretario)."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        if not _existe_comedor(cur, comedor_id):
            raise HTTPException(status_code=404, detail="Comedor no encontrado.")
        cur.execute(
            """
            SELECT ug.id, ug.usuario_id, ug.rol_id, r.nombre AS rol, ug.estado_activo,
                   u.nombres, u.apellido_paterno, u.apellido_materno, u.documento_identidad
            FROM usuario_grupo ug
            JOIN roles_grupo r ON r.id = ug.rol_id
            JOIN grupos_usuario g ON g.id = r.grupo_id
            JOIN usuarios u ON u.id = ug.usuario_id
            WHERE ug.comedor_id = %s AND g.nombre = 'Directivo' AND ug.estado_activo = TRUE
            ORDER BY r.nombre, u.nombres;
            """,
            (comedor_id,),
        )
        return cur.fetchall()
    finally:
        cur.close()


@router.post("/{comedor_id}/directivos/actualizar")
def actualizar_directivos(
    comedor_id: int, data: DirectivosUpdateInput, db=Depends(get_db)
):
    """
    Reemplaza los cargos directivos (Presidente/Tesorero/Secretario) del comedor.
    COM-110 v3: payload tipado (DirectivosUpdateInput) en lugar de dict sin tipo;
    el contrato JSON que envía el frontend no cambia.
    """
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        if not _existe_comedor(cur, comedor_id):
            raise HTTPException(status_code=404, detail="Comedor no encontrado.")
        _validar_permiso_admin(cur, data.usuario_solicitante_id, comedor_id)
        # Baja lógica de los cargos permanentes vigentes antes de reasignar.
        cur.execute(
            """
            SELECT ug.id FROM usuario_grupo ug
            JOIN roles_grupo r ON r.id = ug.rol_id
            JOIN grupos_usuario g ON g.id = r.grupo_id
            WHERE ug.comedor_id = %s AND g.nombre = 'Directivo'
              AND r.nombre IN ('Presidente', 'Tesorero', 'Secretario');
            """,
            (comedor_id,),
        )
        for row in cur.fetchall():
            cur.execute(
                "UPDATE usuario_grupo SET estado_activo = FALSE WHERE id = %s;",
                (row["id"],),
            )
        for a in data.asignaciones:
            if a.rol not in CARGOS_DIRECTIVOS:
                continue
            cur.execute(
                """
                SELECT r.id FROM roles_grupo r
                JOIN grupos_usuario g ON g.id = r.grupo_id
                WHERE g.nombre = 'Directivo' AND r.nombre = %s;
                """,
                (a.rol,),
            )
            rrow = cur.fetchone()
            if not rrow:
                continue
            cur.execute(
                """
                INSERT INTO usuario_grupo (usuario_id, grupo_id, rol_id, comedor_id, estado_activo)
                SELECT %s, g.id, %s, %s, TRUE FROM grupos_usuario g WHERE g.nombre = 'Directivo'
                ON CONFLICT (usuario_id, grupo_id, rol_id, comedor_id)
                DO UPDATE SET estado_activo = TRUE;
                """,
                (a.usuario_id, rrow["id"], comedor_id),
            )
        db.commit()
        return {"message": "Directivos actualizados."}
    except HTTPException:
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(
            status_code=400, detail=f"Error al actualizar directivos: {e}"
        )
    finally:
        cur.close()
