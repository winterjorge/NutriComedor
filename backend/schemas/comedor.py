"""
schemas/comedor.py
Objetivo: Modelos de validación (Pydantic) para Comedores, la asociación
usuario-comedor con estado activo/inactivo por comedor (COM-21) y la actualización
de cargos directivos (COM-39).

Historial:
- COM-21: campos de texto obligatorios (departamento/ciudad/distrito).
- COM-27 (UI): cascada geográfica en frontend sin actualizar el schema => bug COM-44.
- COM-44: FK geográficos obligatorios; textos opcionales (cache resuelta por router).
- COM-108a: `zona_id` (FK al catálogo de zonas del distrito) en ComedorBase y
  ComedorUpdate; `zona_id` / `zona_nombre` en ComedorResponse. El texto `zona` se
  conserva como cache legacy y el router lo sincroniza desde zonas.nombre.
- COM-110 v3 (este archivo):
    * Se documenta y tipa `zona_id` en los tres modelos (fix del Pylance
      "Cannot access attribute zona_id for class ComedorCreate").
    * Nuevos modelos tipados para el endpoint de directivos:
      AsignacionDirectivoInput y DirectivosUpdateInput. Reemplazan el `data: dict`
      sin tipo del router, que producía "Unknown | None" al pasar
      data.get('usuario_solicitante_id') a un parámetro declarado int.

Uso: Importar en routers/comedores.py.
Referencia: tickets COM-21 / COM-27 / COM-39 / COM-44 / COM-108a / COM-110 (trazabilidad).
"""

from pydantic import BaseModel, Field
from typing import List, Optional

# Roles permitidos DENTRO de un comedor (el rol global de sistema vive en usuarios.rol)
ROLES_COMEDOR = ("Administrador", "Operador")

# Cargos directivos permanentes del comedor (COM-26 / COM-39)
CARGOS_DIRECTIVOS = ("Presidente", "Tesorero", "Secretario")


class ComedorBase(BaseModel):
    """
    COM-44 + COM-108a: atributos alineados a la cascada geográfica y al catálogo de
    zonas. Los FK geográficos son obligatorios; los textos (cache) son opcionales
    porque el router los resuelve desde departamentos/provincias/distritos.
    `zona_id` es opcional: FK a zonas(id) del mismo distrito.
    """

    nombre: str
    departamento_id: int
    provincia_id: int
    distrito_id: int
    # COM-108a: zona del catálogo (opcional). El texto `zona` queda como cache legacy.
    zona_id: Optional[int] = None
    zona: Optional[str] = None
    direccion: Optional[str] = None
    link_ubicacion: Optional[str] = None
    fecha_fundacion: Optional[str] = None


class ComedorCreate(ComedorBase):
    """Alta de comedor. Solo lo ejecuta el Administrador del Sistema."""

    usuario_solicitante_id: int


class ComedorUpdate(BaseModel):
    """
    Actualización parcial de comedor. `zona_id` en null explícito limpia la zona
    (el router lo distingue de "no enviado" con model_dump(exclude_unset=True)).
    """

    nombre: Optional[str] = None
    departamento_id: Optional[int] = None
    provincia_id: Optional[int] = None
    distrito_id: Optional[int] = None
    zona_id: Optional[int] = None
    zona: Optional[str] = None
    direccion: Optional[str] = None
    link_ubicacion: Optional[str] = None
    fecha_fundacion: Optional[str] = None
    usuario_solicitante_id: int


class ComedorResponse(BaseModel):
    id: int
    nombre: str
    departamento: Optional[str] = None
    ciudad: Optional[str] = None
    distrito: Optional[str] = None
    departamento_nombre: Optional[str] = None
    provincia_nombre: Optional[str] = None
    distrito_nombre: Optional[str] = None
    # COM-108a: zona del catálogo + nombre resuelto; texto legacy como fallback.
    zona_id: Optional[int] = None
    zona_nombre: Optional[str] = None
    zona: Optional[str] = None
    direccion: Optional[str] = None
    link_ubicacion: Optional[str] = None
    fecha_fundacion: Optional[str] = None

    class Config:
        from_attributes = True


class AsociarUsuarioInput(BaseModel):
    """Asocia un usuario existente a un comedor con un rol inicial."""

    usuario_id: int
    rol: str = "Operador"
    usuario_solicitante_id: int


class CambiarEstadoUsuarioComedorInput(BaseModel):
    """Activa/desactiva a un usuario dentro de un comedor específico (COM-21)."""

    estado_activo: bool
    usuario_solicitante_id: int


class UsuarioComedorResponse(BaseModel):
    """Vista de un usuario dentro de un comedor, con su estado y rol."""

    id: int
    usuario_id: int
    nombres: str
    apellido_paterno: Optional[str] = None
    tipo_documento: str
    documento_identidad: str
    rol: str
    estado_activo: bool


# ==========================================
# COM-39 / COM-110 v3: DIRECTIVOS DEL COMEDOR (payload tipado)
# ==========================================
class AsignacionDirectivoInput(BaseModel):
    """Un cargo directivo a asignar: usuario + rol (Presidente/Tesorero/Secretario)."""

    usuario_id: int
    rol: str


class DirectivosUpdateInput(BaseModel):
    """
    COM-110 v3: reemplaza el `data: dict` sin tipo del endpoint
    POST /comedores/{id}/directivos/actualizar. Mantiene el mismo contrato JSON
    que envía el frontend: {usuario_solicitante_id, asignaciones: [{usuario_id, rol}]}.
    `asignaciones` ausente o vacía = dejar los cargos sin asignar.
    """

    usuario_solicitante_id: int
    asignaciones: List[AsignacionDirectivoInput] = Field(default_factory=list)
