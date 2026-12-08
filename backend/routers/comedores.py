"""
routers/comedores.py
Objetivo: Endpoints de comedores (COM-21): CRUD, asociación de usuarios, estado por
comedor, contexto de selección (COM-20) y búsqueda para autocompletado (COM-26).
COM-108a: catálogo de ZONAS por distrito y asignación de zona a comedores.
COM-108c v2 (este archivo): dos endpoints para la UI de gestión de zonas:
* GET /comedores/zonas/distritos-permitidos: distritos que el caller puede gestionar
  (Admin de Sistemas / Administrativo global = todos; municipal = los de sus
  municipalidades activas). La UI municipal solo ve su distrito.
* POST /comedores/zonas/asignar: asigna (o limpia) la zona de un comedor, gateado por
  distrito (el municipal puede asignar comedores de SU distrito; antes no podía porque
  PUT /comedores/{id} exige ser admin del comedor). Valida zona y comedor del mismo
  distrito y sincroniza el texto cache `zona`.
Los endpoints de zonas se declaran como subrutas /zonas* ANTES de /{comedor_id}.
Historial:
- COM-21: versión original con campos de texto.
- COM-27: cascada geográfica en frontend.
- COM-44: alineación backend <-> frontend (FK fuente de verdad, textos cache).
- COM-108a: GET/POST/PUT /comedores/zonas; crear/actualizar comedor aceptan zona_id;
  listar/detalle exponen zona_id y zona_nombre.
- COM-108c v2: distritos-permitidos + asignar (ver arriba).
Uso: Registrado en main.py con prefijo /api/v1.
Referencia: tickets COM-21 / COM-27 / COM-44 / COM-108a / COM-108c (trazabilidad).
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import Optional
from psycopg2.extras import RealDictCursor
from database import get_db
from schemas.comedor import (
    ComedorCreate,
    ComedorUpdate,
    AsociarUsuarioInput,
    CambiarEstadoUsuarioComedorInput,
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


# ==========================================
# HELPERS INTERNOS
# ==========================================
def _existe_comedor(cur, comedor_id: int) -> bool:
    cur.execute("SELECT 1 FROM comedores WHERE id = %s;", (comedor_id,))
    return cur.fetchone() is not None


def _validar_permiso_admin(cur, usuario_id: int, comedor_id: int):
    """COM-21/COM-22: admin de sistemas o admin del comedor."""
    if not (
        es_admin_sistema(cur, usuario_id)
        or es_admin_comedor(cur, usuario_id, comedor_id)
    ):
        raise HTTPException(
            status_code=403,
            detail="Sin permiso: solo el administrador del comedor o del sistema puede ejecutar esta acción.",
        )


def _puede_gestionar_zonas_distrito(cur, usuario_id: int, distrito_id: int) -> bool:
    """
    COM-108a: gestión del catálogo de zonas de un distrito.
    Admin de Sistemas, Administrativo global, o Administrativo municipal cuya
    municipalidad (activa) pertenezca al distrito indicado.
    """
    if es_admin_sistema(cur, usuario_id):
        return True
    if es_administrativo_global(cur, usuario_id):
        return True
    cur.execute(
        """
        SELECT 1
        FROM usuario_municipalidad um
        JOIN municipalidades m ON m.id = um.municipalidad_id
        WHERE um.usuario_id = %s AND um.estado_activo = TRUE
          AND m.distrito_id = %s
        LIMIT 1;
    """,
        (usuario_id, distrito_id),
    )
    return cur.fetchone() is not None


def _distritos_permitidos_zonas(cur, usuario_id: int):
    """
    COM-108c v2: distritos gestionables por el caller. Admin/global = todos;
    municipal = los distritos de sus municipalidades activas; resto = vacío.
    """
    if es_admin_sistema(cur, usuario_id) or es_administrativo_global(cur, usuario_id):
        cur.execute("SELECT id, nombre FROM distritos ORDER BY nombre;")
        return cur.fetchall()
    cur.execute(
        """
        SELECT DISTINCT d.id, d.nombre
        FROM usuario_municipalidad um
        JOIN municipalidades m ON m.id = um.municipalidad_id
        JOIN distritos d ON d.id = m.distrito_id
        WHERE um.usuario_id = %s AND um.estado_activo = TRUE
        ORDER BY d.nombre;
    """,
        (usuario_id,),
    )
    return cur.fetchall()


def _resolver_ubicacion(cur, departamento_id, provincia_id, distrito_id):
    """COM-44: resuelve nombres y valida jerarquía geográfica."""
    cur.execute(
        "SELECT id, nombre FROM departamentos WHERE id = %s;", (departamento_id,)
    )
    dep = cur.fetchone()
    if not dep:
        raise HTTPException(
            status_code=400, detail=f"Departamento con id {departamento_id} no existe."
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


def _resolver_zona(cur, zona_id, distrito_id):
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
# COM-108a / COM-108c v2: CATÁLOGO DE ZONAS (subrutas /zonas*, antes de /{comedor_id})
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
    """COM-108c v2: asigna (o limpia con null) la zona de un comedor."""

    usuario_solicitante_id: int
    comedor_id: int
    zona_id: Optional[int] = None


@router.get("/zonas/distritos-permitidos")
def distritos_permitidos_zonas(usuario_solicitante_id: int, db=Depends(get_db)):
    """COM-108c v2: distritos que el caller puede gestionar (municipal=solo los suyos)."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        return _distritos_permitidos_zonas(cur, usuario_solicitante_id)
    finally:
        cur.close()


@router.get("/zonas")
def listar_zonas(distrito_id: int = None, db=Depends(get_db)):
    """COM-108a: lista zonas (catálogo) opcionalmente filtradas por distrito."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        query = """
            SELECT z.id, z.distrito_id, z.nombre, z.tipo, z.estado_activo,
                   d.nombre AS distrito_nombre
            FROM zonas z
            JOIN distritos d ON d.id = z.distrito_id
            WHERE 1=1
        """
        params = []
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
    """COM-108a: crea una zona en el catálogo del distrito (Admin / municipal del distrito)."""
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
                status_code=403,
                detail="Sin permiso: solo el Admin de Sistemas o el personal municipal del distrito puede crear zonas.",
            )
        cur.execute(
            """
            INSERT INTO zonas (distrito_id, nombre, tipo)
            VALUES (%s, %s, %s)
            RETURNING id;
        """,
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


@router.post("/zonas/asignar")
def asignar_zona_comedor(data: AsignarZonaInput, db=Depends(get_db)):
    """
    COM-108c v2: asigna (o limpia) la zona de un comedor, gateado por DISTRITO.
    Permite al municipal asignar comedores de su distrito (antes no podía porque
    PUT /comedores/{id} exige ser admin del comedor). Valida zona y comedor del
    mismo distrito y sincroniza el texto cache `zona`.
    """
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
                status_code=403,
                detail="Sin permiso: solo el Admin de Sistemas o el personal municipal del distrito puede asignar zonas.",
            )
        zona_nombre = _resolver_zona(cur, data.zona_id, comedor["distrito_id"])
        cur.execute(
            """
            UPDATE comedores SET zona_id = %s, zona = %s WHERE id = %s RETURNING id;
        """,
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


@router.put("/zonas/{zona_id}")
def actualizar_zona(zona_id: int, data: ZonaUpdate, db=Depends(get_db)):
    """COM-108a: edita nombre/tipo/estado de una zona; sincroniza el texto cache en comedores."""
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
                status_code=403,
                detail="Sin permiso: solo el Admin de Sistemas o el personal municipal del distrito puede editar zonas.",
            )
        sets, params = [], []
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


# ==========================================
# ENDPOINTS DE COMEDORES (CATÁLOGO)
# ==========================================
@router.get("")
def listar_comedores(
    departamento: str = None,
    distrito: str = None,
    nombre: str = None,
    db=Depends(get_db),
):
    """Lista comedores con filtros opcionales. COM-44: JOIN geográfico. COM-108a: JOIN zonas."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        query = """
            SELECT c.*,
                   d.nombre AS departamento_nombre,
                   p.nombre AS provincia_nombre,
                   di.nombre AS distrito_nombre,
                   z.nombre AS zona_nombre
            FROM comedores c
            LEFT JOIN departamentos d ON d.id = c.departamento_id
            LEFT JOIN provincias p ON p.id = c.provincia_id
            LEFT JOIN distritos di ON di.id = c.distrito_id
            LEFT JOIN zonas z ON z.id = c.zona_id
            WHERE 1=1
        """
        params = []
        if departamento:
            query += " AND (c.departamento ILIKE %s OR d.nombre ILIKE %s)"
            params.extend([f"%{departamento}%", f"%{departamento}%"])
        if distrito:
            query += " AND (c.distrito ILIKE %s OR di.nombre ILIKE %s)"
            params.extend([f"%{distrito}%", f"%{distrito}%"])
        if nombre:
            query += " AND c.nombre ILIKE %s"
            params.append(f"%{nombre}%")
        query += " ORDER BY COALESCE(d.nombre, c.departamento), COALESCE(p.nombre, c.ciudad), COALESCE(di.nombre, c.distrito), c.nombre;"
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
    """COM-21: búsqueda de usuario por documento."""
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
            FROM usuarios
            WHERE documento_identidad = %s;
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
                   COALESCE(di.nombre, c.distrito) AS distrito,
                   c.zona
            FROM comedores c
            LEFT JOIN departamentos d ON d.id = c.departamento_id
            LEFT JOIN provincias p ON p.id = c.provincia_id
            LEFT JOIN distritos di ON di.id = c.distrito_id
            WHERE c.nombre ILIKE %s OR c.departamento ILIKE %s
               OR c.ciudad ILIKE %s OR c.distrito ILIKE %s
               OR d.nombre ILIKE %s OR p.nombre ILIKE %s OR di.nombre ILIKE %s
            ORDER BY c.nombre
            LIMIT 15;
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
                WHERE ug.usuario_id = %s AND ug.estado_activo = TRUE
                  AND g.nombre = %s AND ug.comedor_id IS NULL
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
    usuario_id: int, comedor_id: int = None, perfil: str = "COMEDOR", db=Depends(get_db)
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
    """Crea un comedor (Admin de Sistemas). COM-108a: zona_id validado contra el distrito."""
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
                (departamento_id, provincia_id, distrito_id,
                 departamento, ciudad, distrito, zona, zona_id, nombre, direccion, link_ubicacion, fecha_fundacion)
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
            SELECT c.*,
                   d.nombre AS departamento_nombre,
                   p.nombre AS provincia_nombre,
                   di.nombre AS distrito_nombre,
                   z.nombre AS zona_nombre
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
    """Actualización parcial. COM-108a: zona_id validado; null explícito limpia la zona."""
    cur = db.cursor(cursor_factory=RealDictCursor)
    try:
        if not _existe_comedor(cur, comedor_id):
            raise HTTPException(status_code=404, detail="Comedor no encontrado.")
        _validar_permiso_admin(cur, data.usuario_solicitante_id, comedor_id)
        crudos = data.model_dump(exclude_unset=True)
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
        fk_keys = ("departamento_id", "provincia_id", "distrito_id")
        if any(k in campos for k in fk_keys):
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
    """Usuarios asociados al comedor con rol y estado."""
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
    """Asocia un usuario existente al comedor."""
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
                status_code=400,
                detail="El usuario ya está asociado a este comedor. Use el endpoint de estado para reactivarlo.",
            )
        cur.execute(
            """
            INSERT INTO usuario_comedor (usuario_id, comedor_id, rol, estado_activo)
            VALUES (%s, %s, %s, TRUE)
            RETURNING id;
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
    """Activa/desactiva usuario DENTRO de un comedor (estado por comedor)."""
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
