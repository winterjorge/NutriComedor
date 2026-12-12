/**
services/api.js
Objetivo: Servicio centralizado de comunicación HTTP con la API del backend.
Todos los componentes consumen este módulo en lugar de hacer fetch directo,
lo que garantiza un manejo uniforme de errores, cabeceras y endpoints.
Uso: Importar `api` en hooks y componentes para consumir los endpoints del sistema.
Historial:
COM-17: parser defensivo `leerErrorSeguro`.
COM-19: endpoints de autenticación (login, cambiar-clave).
COM-20: getContextoSeleccion y verificarMembresia.
COM-21: bloque COMEDORES (CRUD, usuarios por comedor, asociación, estado, búsqueda).
COM-22: bloque GRUPOS (catálogo, membresías, asignación y estado).
COM-23: bloque USUARIOS, MUNICIPALIDADES y extensiones de GRUPOS.
COM-25: bloque VISTAS (módulos, matriz de permisos, módulos efectivos).
COM-26: flujo CRUD de usuarios por perfil + búsquedas de municipalidades/comedores.
COM-5:  bloque KMEANS (clustering nutricional del recetario).
COM-8:  bloque PROPUESTAS (motor greedy de menú semanal).
COM-5 v4 / COM-8 v7: KMEANS con usuarioSolicitanteId + proteínas configurables +
bloque MODELOS_ML (panel de gráficos exclusivo del Admin).
COM-38: resetearClaveUsuario (reset/cambio de clave por Admin de Sistemas).
COM-39: bloque DIRECTIVOS DE COMEDOR (búsqueda por distrito, listado, lotes).
COM-37 v1/v5/v6/v8: bloque GESTION_INGREDIENTES (ingredientes CRUD sin borrado,
insumos del ingrediente con precio de hoy y fuente, búsqueda y vinculación
de insumos, insumos manuales, equivalencias uso->gramos, precios manuales
por insumo, legacy por ingrediente, re-emparejado y duplicados/fusión).
COM-48: en RECETAS: getComponentesReceta, limpiarIngredientesReceta,
getCategoriasAlimentos y createIngredienteDesdeReceta.
COM-50 v1/v2/v3: bloque REPORTES DE GESTIÓN: getAlcanceReportes, getReporteGestion
(nivel/zona) y getPlanesGestion.
COM-57: getObsoletosIngredientes (migración de sinónimos fusionados).
COM-59A: bloques SUBSIDIO DE VÍVERES (getSubsidioMes, registrarSubsidio,
editarSubsidio, eliminarSubsidio) y PRECIOS DE VENTA (getPreciosVentaVigentes,
getHistorialPreciosVenta, registrarPrecioVenta).
COM-59A v2: getHistorialPreciosVenta acepta `params` y envía
`usuario_solicitante_id` (obligatorio tras el fix de seguridad del backend
v2); con esto PreciosVentaView deja de degradar con banner y carga el
historial completo. Ningún otro método se modifica.
COM-62 v2: bloque POS reconstruido como superconjunto del original:
* Nuevos: buscarComensalesPorNombre (autocompletado) y editarComensal
(completar/corregir DNI después).
* buscarComensal / registrarComensal / registrarVenta / modificarVenta /
eliminarVenta pasan a retornar JSON parseado y a lanzar Error con
leerErrorSeguro (fix del bug "l.json is not a function" de
ModalEdicionVenta: las versiones raw-fetch devolvían el Response crudo).
* Las 5 versiones originales raw-fetch quedan COMENTADAS al final del
bloque por trazabilidad (convención del proyecto: nada se elimina).
COM-63: cargaMasivaHistorica (POST /padron/carga-masiva, multipart CSV
fecha;afiliados;publico;sociales;cocineras).
COM-65: getListaCompras documenta el filtro opcional por día (la firma ya lo
traía; se agrega el comentario de trazabilidad en PLANIFICACIONES).
COM-68: reactivarIngrediente (POST /ingredientes-admin/{id}/reactivar): quita el
prefijo [OBSOLETO] y devuelve el canónico al catálogo activo.
COM-69: tres adiciones marcadas, ninguna línea existente se elimina:
* getListaCompras acepta `comedorId` opcional (query comedor_id) para que el
backend aplique la cobertura del subsidio del mes (Solución B).
* getComedoresVisiblesSubsidio (GET /subsidio/comedores-visibles): selector
del reporte municipal según permisos de lectura de subsidio.
* getReporteSubsidio (GET /subsidio/reporte-uso): stock vs consumo proyectado
acumulado del mes por comedor, con estados OK/POR AGOTAR/AGOTADO/SIN CONSUMO.
COM-43: bloque SCRAPER SISAP (ejecutarScraper, getEstadoScraper, getHistorialScraper).
COM-77: bloque REPORTES AVANZADOS (alcance unificado + 5 reportes operativos).
COM-78: bloque REPORTES MUNICIPIO (getDashboardDistrital, getObservatorioPrecios,
getCoberturaFocalizacion).
COM-80: marcarInsumoPrincipal (PUT /ingredientes-admin/insumos/{id}/principal):
marca el insumo canónico del ingrediente; el motor de costeo lo prefiere cuando
tiene precio en la fecha. Ningún método existente se elimina ni se renombra.
COM-86: getVentasHoy y getPadronStats aceptan parámetros opcionales
`fecha` (YYYY-MM-DD) y `comedor_id` para filtrar ventas y estadísticas por
fecha y comedor. Sin parámetros, comportamiento legacy (hoy, todos los comedores).
COM-106: getPreciosVentaVigentes acepta comedorId; getResolucionPreciosVenta;
getHistorialPreciosVenta acepta comedor_id.
COM-108a: bloque CATÁLOGO DE ZONAS (getZonas, createZona, updateZona).
COM-108c: bloque MONITOREO MUNICIPAL (getMonitoreoZonas, getMonitoreoZonaDetalle,
getMonitoreoComedorDia, getMonitoreoAlertas).
COM-108c v2 (este archivo): se AGREGAN al bloque de zonas
getDistritosPermitidosZonas y asignarZonaComedor (fix del error
"getDistritosPermitidosZonas is not a function" del modal de gestión de zonas).
Ningún método existente se elimina ni se renombra.
*/
const API_BASE = '/api/v1';

/**
Parser defensivo de errores: si el cuerpo no es JSON, devuelve un mensaje legible.
*/
const leerErrorSeguro = async (response, mensajePorDefecto) => {
    try {
        const data = await response.json();
        if (typeof data.detail === 'object' && data.detail !== null) {
            return data.detail.mensaje || mensajePorDefecto;
        }
        return data.detail || data.message || mensajePorDefecto;
    } catch (e) {
        return `${mensajePorDefecto} (HTTP ${response.status})`;
    }
};

export const api = {
    // ==========================================
    // AUTENTICACIÓN (COM-19)
    // ==========================================
    login: async (data) => {
        try {
            const response = await fetch(`${API_BASE}/auth/login`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(data)
            });
            const body = await response.json().catch(() => ({}));
            return { ok: response.ok, status: response.status, data: body };
        } catch (err) {
            return { ok: false, status: 0, data: { detail: 'Error de conexión con el servidor.' } };
        }
    },
    cambiarClave: async (data) => {
        try {
            const response = await fetch(`${API_BASE}/auth/cambiar-clave`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(data)
            });
            const body = await response.json().catch(() => ({}));
            return { ok: response.ok, status: response.status, data: body };
        } catch (err) {
            return { ok: false, status: 0, data: { detail: 'Error de conexión con el servidor.' } };
        }
    },
    // ==========================================
    // PARÁMETROS DINÁMICOS
    // ==========================================
    getParametros: async () => {
        const response = await fetch(`${API_BASE}/parametros`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener parámetros'));
        return response.json();
    },
    // ==========================================
    // COMEDORES (COM-21) Y CONTEXTO DE SELECCIÓN (COM-20)
    // ==========================================
    getComedores: async (params = {}) => {
        const qs = new URLSearchParams(params).toString();
        const response = await fetch(`${API_BASE}/comedores?${qs}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener comedores'));
        return response.json();
    },
    getComedorDetalle: async (id) => {
        const response = await fetch(`${API_BASE}/comedores/${id}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener el comedor'));
        return response.json();
    },
    createComedor: async (data) => {
        const response = await fetch(`${API_BASE}/comedores`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al crear el comedor'));
        return response.json();
    },
    updateComedor: async (id, data) => {
        const response = await fetch(`${API_BASE}/comedores/${id}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al actualizar el comedor'));
        return response.json();
    },
    buscarComedores: async (q) => {
        const response = await fetch(`${API_BASE}/comedores/buscar?q=${encodeURIComponent(q || '')}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al buscar comedores'));
        return response.json();
    },
    getComedoresDeUsuario: async (usuarioId) => {
        const response = await fetch(`${API_BASE}/comedores/por-usuario/${usuarioId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener comedores del usuario'));
        return response.json();
    },
    buscarUsuarioPorDocumento: async (documento) => {
        const response = await fetch(`${API_BASE}/comedores/usuarios/buscar?documento=${encodeURIComponent(documento)}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Usuario no encontrado'));
        return response.json();
    },
    getUsuariosComedor: async (comedorId) => {
        const response = await fetch(`${API_BASE}/comedores/${comedorId}/usuarios`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener usuarios del comedor'));
        return response.json();
    },
    asociarUsuarioComedor: async (comedorId, data) => {
        const response = await fetch(`${API_BASE}/comedores/${comedorId}/usuarios`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al asociar el usuario'));
        return response.json();
    },
    cambiarEstadoUsuarioComedor: async (comedorId, usuarioId, data) => {
        const response = await fetch(`${API_BASE}/comedores/${comedorId}/usuarios/${usuarioId}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al cambiar el estado'));
        return response.json();
    },
    getContextoSeleccion: async (usuarioId) => {
        const response = await fetch(`${API_BASE}/comedores/contexto-seleccion?usuario_id=${usuarioId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener el contexto de selección'));
        return response.json();
    },
    verificarMembresia: async (usuarioId, comedorId, perfil) => {
        const params = new URLSearchParams({ usuario_id: String(usuarioId), perfil: perfil || 'COMEDOR' });
        if (comedorId !== null && comedorId !== undefined) {
            params.append('comedor_id', String(comedorId));
        }
        const response = await fetch(`${API_BASE}/comedores/verificar-membresia?${params.toString()}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al verificar la membresía'));
        return response.json();
    },
    // ==========================================
    // DIRECTIVOS DE COMEDOR (COM-39)
    // ==========================================
    buscarComedoresPorDistrito: async (distrito, q, usuarioSolicitanteId) => {
        const params = new URLSearchParams({ usuario_solicitante_id: String(usuarioSolicitanteId) });
        if (distrito) params.append('distrito', distrito);
        if (q) params.append('q', q);
        const response = await fetch(`${API_BASE}/comedores/buscar-por-distrito?${params.toString()}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al buscar comedores del distrito'));
        return response.json();
    },
    getDirectivosComedor: async (comedorId, usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/comedores/${comedorId}/directivos?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener los directivos del comedor'));
        return response.json();
    },
    actualizarDirectivos: async (comedorId, data) => {
        const response = await fetch(`${API_BASE}/comedores/${comedorId}/directivos/actualizar`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al aplicar los cambios de directivos'));
        return response.json();
    },
    // ==========================================
    // GESTIÓN DE INGREDIENTES (COM-37 v1/v5/v6/v8 + COM-57 + COM-68 + COM-80) — exclusivo Admin de Sistemas
    // ==========================================
    getIngredientesAdmin: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener ingredientes'));
        return response.json();
    },
    createIngredienteAdmin: async (data) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al crear el ingrediente'));
        return response.json();
    },
    updateIngredienteAdmin: async (ingredienteId, data) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/${ingredienteId}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al actualizar el ingrediente'));
        return response.json();
    },
    getInsumosDelIngrediente: async (ingredienteId, usuarioSolicitanteId, fecha) => {
        const params = new URLSearchParams({ usuario_solicitante_id: String(usuarioSolicitanteId) });
        if (fecha) params.append('fecha', fecha);
        const response = await fetch(`${API_BASE}/ingredientes-admin/${ingredienteId}/insumos?${params.toString()}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener insumos del ingrediente'));
        return response.json();
    },
    buscarInsumosAdmin: async (q, soloSinVincular, usuarioSolicitanteId) => {
        const params = new URLSearchParams({ usuario_solicitante_id: String(usuarioSolicitanteId) });
        if (q) params.append('q', q);
        if (soloSinVincular) params.append('solo_sin_vincular', 'true');
        const response = await fetch(`${API_BASE}/ingredientes-admin/buscar-insumos?${params.toString()}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al buscar insumos'));
        return response.json();
    },
    vincularInsumo: async (ingredienteId, data) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/${ingredienteId}/vincular-insumo`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al vincular el insumo'));
        return response.json();
    },
    crearInsumoManual: async (ingredienteId, data) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/${ingredienteId}/insumos-manuales`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al crear el insumo manual'));
        return response.json();
    },
    editarInsumoManual: async (insumoId, data) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/insumos/${insumoId}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al editar el insumo manual'));
        return response.json();
    },
    desvincularInsumo: async (insumoId, usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/insumos/${insumoId}/desvincular?usuario_solicitante_id=${usuarioSolicitanteId}`, {
            method: 'PUT'
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al desvincular el insumo'));
        return response.json();
    },
    marcarInsumoPrincipal: async (insumoId, usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/insumos/${insumoId}/principal`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ usuario_solicitante_id: usuarioSolicitanteId })
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al marcar el insumo principal'));
        return response.json();
    },
    getEquivalencias: async (ingredienteId, usuarioSolicitanteId, insumoId) => {
        const params = new URLSearchParams({ usuario_solicitante_id: String(usuarioSolicitanteId) });
        if (insumoId) params.append('insumo_id', insumoId);
        const response = await fetch(`${API_BASE}/ingredientes-admin/${ingredienteId}/equivalencias?${params.toString()}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener equivalencias'));
        return response.json();
    },
    createEquivalencia: async (ingredienteId, data) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/${ingredienteId}/equivalencias`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al crear la equivalencia'));
        return response.json();
    },
    updateEquivalencia: async (eqId, data) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/equivalencias/${eqId}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al actualizar la equivalencia'));
        return response.json();
    },
    desactivarEquivalencia: async (eqId, usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/equivalencias/${eqId}/desactivar?usuario_solicitante_id=${usuarioSolicitanteId}`, {
            method: 'PUT'
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al desactivar la equivalencia'));
        return response.json();
    },
    getPreciosManualesInsumo: async (insumoId, usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/insumos/${insumoId}/precios-manuales?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener precios del insumo'));
        return response.json();
    },
    createPrecioManualInsumo: async (insumoId, data) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/insumos/${insumoId}/precios-manuales`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al crear el precio manual'));
        return response.json();
    },
    updatePrecioManualInsumo: async (periodoId, data) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/precios-manuales/${periodoId}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al actualizar el precio manual'));
        return response.json();
    },
    desactivarPrecioManualInsumo: async (periodoId, usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/precios-manuales/${periodoId}/desactivar?usuario_solicitante_id=${usuarioSolicitanteId}`, {
            method: 'PUT'
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al desactivar el precio manual'));
        return response.json();
    },
    reemparejarInsumos: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/reemparejar-insumos?usuario_solicitante_id=${usuarioSolicitanteId}`, {
            method: 'POST'
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al re-emparejar insumos'));
        return response.json();
    },
    getDuplicadosIngredientes: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/duplicados?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al detectar duplicados'));
        return response.json();
    },
    getObsoletosIngredientes: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/obsoletos?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al listar sinónimos obsoletos'));
        return response.json();
    },
    fusionarIngrediente: async (destinoId, data) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/${destinoId}/fusionar`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al fusionar ingredientes'));
        return response.json();
    },
    reactivarIngrediente: async (ingredienteId, data) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/${ingredienteId}/reactivar`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al reactivar el ingrediente'));
        return response.json();
    },
    getPreciosManuales: async (ingredienteId, usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/${ingredienteId}/precios-manuales?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener precios manuales'));
        return response.json();
    },
    createPrecioManual: async (ingredienteId, data) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/${ingredienteId}/precios-manuales`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al crear el precio manual'));
        return response.json();
    },
    desactivarPrecioManual: async (periodoId, usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/ingredientes-admin/precios-manuales-legacy/${periodoId}/desactivar?usuario_solicitante_id=${usuarioSolicitanteId}`, {
            method: 'PUT'
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al desactivar el precio manual'));
        return response.json();
    },
    // ==========================================
    // GRUPOS, PRIVILEGIOS Y ROLES TEMPORALES (COM-22 / COM-23)
    // ==========================================
    getGrupos: async () => {
        const response = await fetch(`${API_BASE}/grupos`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener grupos'));
        return response.json();
    },
    getGruposDeUsuario: async (usuarioId) => {
        const response = await fetch(`${API_BASE}/grupos/por-usuario/${usuarioId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener grupos del usuario'));
        return response.json();
    },
    getMembresias: async (params = {}) => {
        const qs = new URLSearchParams(params).toString();
        const response = await fetch(`${API_BASE}/grupos/membresias?${qs}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener membresías'));
        return response.json();
    },
    asignarGrupo: async (data) => {
        const response = await fetch(`${API_BASE}/grupos/membresias`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al asignar el grupo'));
        return response.json();
    },
    cambiarEstadoMembresia: async (membresiaId, data) => {
        const response = await fetch(`${API_BASE}/grupos/membresias/${membresiaId}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al cambiar el estado'));
        return response.json();
    },
    getPrivilegios: async () => {
        const response = await fetch(`${API_BASE}/grupos/privilegios`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener privilegios'));
        return response.json();
    },
    createGrupo: async (data) => {
        const response = await fetch(`${API_BASE}/grupos`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al crear el grupo'));
        return response.json();
    },
    asignarPrivilegiosGrupo: async (grupoId, data) => {
        const response = await fetch(`${API_BASE}/grupos/${grupoId}/privilegios`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al asignar privilegios'));
        return response.json();
    },
    getRolesTemporales: async (params = {}) => {
        const qs = new URLSearchParams(params).toString();
        const response = await fetch(`${API_BASE}/grupos/roles-temporales?${qs}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener roles temporales'));
        return response.json();
    },
    otorgarRolTemporal: async (data) => {
        const response = await fetch(`${API_BASE}/grupos/roles-temporales`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al otorgar el rol temporal'));
        return response.json();
    },
    revocarRolTemporal: async (rolTemporalId, data) => {
        const response = await fetch(`${API_BASE}/grupos/roles-temporales/${rolTemporalId}/revocar`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al revocar el rol temporal'));
        return response.json();
    },
    // ==========================================
    // PERMISOS POR VISTAS (COM-25)
    // ==========================================
    getModulosSistema: async () => {
        const response = await fetch(`${API_BASE}/vistas/modulos`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener los módulos del sistema'));
        return response.json();
    },
    getMatrizPermisos: async () => {
        const response = await fetch(`${API_BASE}/vistas/permisos`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener la matriz de permisos'));
        return response.json();
    },
    updatePermisosRol: async (rolId, data) => {
        const response = await fetch(`${API_BASE}/vistas/permisos/${rolId}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al actualizar los permisos del rol'));
        return response.json();
    },
    getMisModulos: async (usuarioId) => {
        const response = await fetch(`${API_BASE}/vistas/mis-modulos?usuario_id=${usuarioId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener sus módulos permitidos'));
        return response.json();
    },
    // ==========================================
    // USUARIOS: FLUJO CRUD POR PERFIL (COM-23 / COM-26 / COM-38 / COM-56)
    // ==========================================
    getUsuarios: async (params = {}) => {
        const qs = new URLSearchParams(params).toString();
        const response = await fetch(`${API_BASE}/usuarios?${qs}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener usuarios'));
        return response.json();
    },
    getContextoCreacion: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/usuarios/contexto-creacion?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener el contexto de creación'));
        return response.json();
    },
    crearUsuario: async (data) => {
        const response = await fetch(`${API_BASE}/usuarios`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al crear el usuario'));
        return response.json();
    },
    editarUsuario: async (usuarioId, data) => {
        const response = await fetch(`${API_BASE}/usuarios/${usuarioId}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al editar el usuario'));
        return response.json();
    },
    getDetalleFlujoUsuario: async (usuarioId, solicitanteId) => {
        const response = await fetch(`${API_BASE}/usuarios/${usuarioId}/detalle-flujo?usuario_solicitante_id=${solicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener el detalle del usuario'));
        return response.json();
    },
    cambiarEstadoCuenta: async (usuarioId, data) => {
        const response = await fetch(`${API_BASE}/usuarios/${usuarioId}/estado-cuenta`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al cambiar el estado de la cuenta'));
        return response.json();
    },
    desbloquearReintentos: async (usuarioId, data) => {
        const response = await fetch(`${API_BASE}/usuarios/${usuarioId}/desbloqueo-reintentos`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al desbloquear por intentos'));
        return response.json();
    },
    resetearClaveUsuario: async (usuarioId, data) => {
        const response = await fetch(`${API_BASE}/usuarios/${usuarioId}/reset-clave`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al resetear la clave'));
        return response.json();
    },
    getPoliticaClave: async () => {
        const response = await fetch(`${API_BASE}/usuarios/politica-clave`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener la política de claves'));
        return response.json();
    },
    updatePoliticaClave: async (data) => {
        const response = await fetch(`${API_BASE}/usuarios/politica-clave`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al actualizar la política'));
        return response.json();
    },
    // ==========================================
    // MUNICIPALIDADES (COM-23)
    // ==========================================
    getMunicipalidades: async (params = {}) => {
        const qs = new URLSearchParams(params).toString();
        const response = await fetch(`${API_BASE}/municipalidades?${qs}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener municipalidades'));
        return response.json();
    },
    getMunicipalidadDetalle: async (id) => {
        const response = await fetch(`${API_BASE}/municipalidades/${id}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener la municipalidad'));
        return response.json();
    },
    getComedoresDeMunicipalidad: async (id) => {
        const response = await fetch(`${API_BASE}/municipalidades/${id}/comedores`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener comedores de la municipalidad'));
        return response.json();
    },
    createMunicipalidad: async (data) => {
        const response = await fetch(`${API_BASE}/municipalidades`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al crear la municipalidad'));
        return response.json();
    },
    updateMunicipalidad: async (id, data) => {
        const response = await fetch(`${API_BASE}/municipalidades/${id}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al actualizar la municipalidad'));
        return response.json();
    },
    buscarMunicipalidades: async (q) => {
        const response = await fetch(`${API_BASE}/municipalidades/buscar?q=${encodeURIComponent(q || '')}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al buscar municipalidades'));
        return response.json();
    },
    // ==========================================
    // UBICACIÓN GEOGRÁFICA (COM-27)
    // ==========================================
    getDepartamentos: async () => {
        const response = await fetch(`${API_BASE}/ubicaciones/departamentos`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener departamentos'));
        return response.json();
    },
    getProvincias: async (departamentoId) => {
        const response = await fetch(`${API_BASE}/ubicaciones/provincias?departamento_id=${departamentoId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener provincias'));
        return response.json();
    },
    getDistritos: async (provinciaId) => {
        const response = await fetch(`${API_BASE}/ubicaciones/distritos?provincia_id=${provinciaId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener distritos'));
        return response.json();
    },
    getMunicipalidadesPorDistrito: async (distritoId) => {
        const response = await fetch(`${API_BASE}/ubicaciones/municipalidades?distrito_id=${distritoId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener municipalidades'));
        return response.json();
    },

    // ==========================================
    // COM-108a / COM-108c / COM-110: CATÁLOGO DE ZONAS POR DISTRITO
    // ==========================================
    getZonas: async (distritoId = null) => {
        const qs = new URLSearchParams();
        if (distritoId !== null && distritoId !== undefined) qs.append('distrito_id', String(distritoId));
        const suffix = qs.toString() ? `?${qs.toString()}` : '';
        const response = await fetch(`${API_BASE}/comedores/zonas${suffix}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener las zonas'));
        return response.json();
    },
    createZona: async (data) => {
        const response = await fetch(`${API_BASE}/comedores/zonas`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al crear la zona'));
        return response.json();
    },
    updateZona: async (zonaId, data) => {
        const response = await fetch(`${API_BASE}/comedores/zonas/${zonaId}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al actualizar la zona'));
        return response.json();
    },
    // COM-110: eliminar zona (los comedores que la usaban quedan sin zona).
    deleteZona: async (zonaId, usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/comedores/zonas/${zonaId}?usuario_solicitante_id=${usuarioSolicitanteId}`, {
            method: 'DELETE'
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al eliminar la zona'));
        return response.json();
    },
    getDistritosPermitidosZonas: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/comedores/zonas/distritos-permitidos?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener los distritos permitidos'));
        return response.json();
    },
    asignarZonaComedor: async (data) => {
        const response = await fetch(`${API_BASE}/comedores/zonas/asignar`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al asignar la zona al comedor'));
        return response.json();
    },
    // COM-110: imagen de mapa de referencia por zona.
    getMapaZonaUrl: (zonaId) => `${API_BASE}/comedores/zonas/${zonaId}/mapa`,
    subirMapaZona: async (zonaId, usuarioSolicitanteId, file) => {
        const fd = new FormData();
        fd.append('usuario_solicitante_id', String(usuarioSolicitanteId));
        fd.append('file', file);
        const response = await fetch(`${API_BASE}/comedores/zonas/${zonaId}/mapa`, {
            method: 'POST',
            body: fd
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al subir el mapa de la zona'));
        return response.json();
    },
    quitarMapaZona: async (zonaId, usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/comedores/zonas/${zonaId}/mapa?usuario_solicitante_id=${usuarioSolicitanteId}`, {
            method: 'DELETE'
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al quitar el mapa de la zona'));
        return response.json();
    },
    
    // ==========================================
    // CLUSTERING K-MEANS DEL RECETARIO (COM-5 / COM-5 v4)
    // ==========================================
    entrenarKmeans: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/kmeans/entrenar?usuario_solicitante_id=${usuarioSolicitanteId}`, {
            method: 'POST',
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al entrenar el modelo'));
        return response.json();
    },
    getResumenKmeans: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/kmeans/resumen?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (response.status === 404) return null;
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener el resumen del modelo'));
        return response.json();
    },
    getClustersKmeans: async (usuarioSolicitanteId, clusterCodigo) => {
        const params = new URLSearchParams({ usuario_solicitante_id: String(usuarioSolicitanteId) });
        if (clusterCodigo) params.append('cluster_codigo', String(clusterCodigo));
        const response = await fetch(`${API_BASE}/kmeans/clusters?${params.toString()}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener recetas del cluster'));
        return response.json();
    },
    getCandidatasKmeans: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/kmeans/candidatas?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener recetas candidatas'));
        return response.json();
    },
    getDiagnosticoKmeans: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/kmeans/diagnostico?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener el diagnóstico'));
        return response.json();
    },
    getProteinasKmeans: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/kmeans/proteinas?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener la configuración de proteínas'));
        return response.json();
    },
    updateProteinasKmeans: async (data) => {
        const response = await fetch(`${API_BASE}/kmeans/proteinas`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al guardar la configuración de proteínas'));
        return response.json();
    },
    // ==========================================
    // MODELOS ML (panel de gráficos, COM-5 v4 / COM-8 v7)
    // ==========================================
    getEstadoModelosML: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/modelos-ml/estado?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al consultar el estado de los modelos'));
        return response.json();
    },
    // COM-92: getScatterRandomForest acepta parámetro modelo ('rf' o 'gbm').
    // COM-105 v2: la UI ya no expone el selector; se llama siempre con 'rf'.
    getScatterRandomForest: async (usuarioSolicitanteId, modelo = 'rf') => {
        const response = await fetch(`${API_BASE}/modelos-ml/random-forest?usuario_solicitante_id=${usuarioSolicitanteId}&modelo=${modelo}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al generar el gráfico'));
        return response.json();
    },
    getScatterKmeans: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/modelos-ml/kmeans-scatter?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al generar el gráfico de K-means'));
        return response.json();
    },
    getGreedyML: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/modelos-ml/greedy?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al generar el gráfico del greedy'));
        return response.json();
    },
    // COM-105 v2: gráfico 4 del panel: dispersión REAL vs PREDICHO de la RF de
    // precios en S/ por kg, métricas out-of-sample, detalle por insumo y series
    // históricas con marcadores de predicción en los cortes evaluados.
    getScatterRFPrecios: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/modelos-ml/random-forest-precios?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al generar el gráfico de precios'));
        return response.json();
    },
    // ==========================================
    // PROPUESTAS DE MENÚ SEMANAL (COM-8)
    // ==========================================
    generarPropuestas: async (data) => {
        const response = await fetch(`${API_BASE}/propuestas/generar`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al generar las propuestas'));
        return response.json();
    },
    getSesionPropuestas: async (sesionId, usuarioId) => {
        const response = await fetch(`${API_BASE}/propuestas/sesion/${sesionId}?usuario_solicitante_id=${usuarioId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener la sesión de propuestas'));
        return response.json();
    },
    seleccionarPropuesta: async (candidataId, data) => {
        const response = await fetch(`${API_BASE}/propuestas/${candidataId}/seleccionar`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al seleccionar la propuesta'));
        return response.json();
    },
    getHistorialPropuestas: async (comedorId, usuarioId) => {
        const response = await fetch(`${API_BASE}/propuestas/historial?comedor_id=${comedorId}&usuario_solicitante_id=${usuarioId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener el historial de propuestas'));
        return response.json();
    },
    getHistorialDias: async (presupuestoId, usuarioId) => {
        const response = await fetch(`${API_BASE}/propuestas/historial/${presupuestoId}/dias?usuario_solicitante_id=${usuarioId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener el detalle del menú'));
        return response.json();
    },
    // ==========================================
    // REPORTES DE GESTIÓN (COM-50 / HU-10) — alcances por perfil (v3)
    // ==========================================
    getAlcanceReportes: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/reportes-gestion/alcance?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) {
            const err = new Error(await leerErrorSeguro(response, 'Error al obtener el alcance de reportería'));
            err.status = response.status;
            throw err;
        }
        return response.json();
    },
    getReporteGestion: async (params = {}) => {
        const qs = new URLSearchParams();
        if (params.usuario_solicitante_id) qs.append('usuario_solicitante_id', params.usuario_solicitante_id);
        if (params.nivel) qs.append('nivel', params.nivel);
        if (params.comedor_id) qs.append('comedor_id', params.comedor_id);
        if (params.zona) qs.append('zona', params.zona);
        if (params.candidata_id) qs.append('candidata_id', params.candidata_id);
        if (params.presupuesto_id) qs.append('presupuesto_id', params.presupuesto_id);
        const response = await fetch(`${API_BASE}/reportes-gestion/resumen?${qs.toString()}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener el reporte de gestión'));
        return response.json();
    },
    getPlanesGestion: async (comedorId, usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/reportes-gestion/planes?comedor_id=${comedorId}&usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener los planes disponibles'));
        return response.json();
    },
    // ==========================================
    // SUBSIDIO DE VÍVERES (COM-59A + COM-69)
    // ==========================================
    getSubsidioMes: async (params) => {
        const qs = new URLSearchParams();
        qs.append('comedor_id', params.comedor_id);
        qs.append('anio', params.anio);
        qs.append('mes', params.mes);
        qs.append('usuario_solicitante_id', params.usuario_solicitante_id);
        const response = await fetch(`${API_BASE}/subsidio?${qs.toString()}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener el subsidio del mes'));
        return response.json();
    },
    registrarSubsidio: async (data) => {
        const response = await fetch(`${API_BASE}/subsidio`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al registrar el subsidio'));
        return response.json();
    },
    editarSubsidio: async (subsidioId, data) => {
        const response = await fetch(`${API_BASE}/subsidio/${subsidioId}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al editar el subsidio'));
        return response.json();
    },
    eliminarSubsidio: async (subsidioId, usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/subsidio/${subsidioId}?usuario_solicitante_id=${usuarioSolicitanteId}`, {
            method: 'DELETE'
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al eliminar el subsidio'));
        return response.json();
    },
    getComedoresVisiblesSubsidio: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/subsidio/comedores-visibles?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al listar comedores visibles'));
        return response.json();
    },
    getReporteSubsidio: async (params) => {
        const qs = new URLSearchParams();
        qs.append('usuario_solicitante_id', params.usuario_solicitante_id);
        qs.append('comedor_id', params.comedor_id);
        qs.append('anio', params.anio);
        qs.append('mes', params.mes);
        const response = await fetch(`${API_BASE}/subsidio/reporte-uso?${qs.toString()}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al generar el reporte de uso del subsidio'));
        return response.json();
    },
    // ==========================================
    // PRECIOS DE VENTA (COM-59A + COM-106) — global: Admin de Sistemas;
    // precio propio de comedor: Admin de Sistemas o admin/directivo del comedor.
    // ==========================================
    // COM-106: comedorId opcional; sin él devuelve el precio global (legacy POS/motores).
    getPreciosVentaVigentes: async (comedorId = null) => {
        const qs = new URLSearchParams();
        if (comedorId !== null && comedorId !== undefined) qs.append('comedor_id', String(comedorId));
        const suffix = qs.toString() ? `?${qs.toString()}` : '';
        const response = await fetch(`${API_BASE}/precios-venta/vigentes${suffix}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener los precios vigentes'));
        return response.json();
    },
    // COM-106: precio + ORIGEN (comedor/global/legacy) por tipo para un comedor.
    getResolucionPreciosVenta: async (comedorId, usuarioSolicitanteId) => {
        const qs = new URLSearchParams({ usuario_solicitante_id: String(usuarioSolicitanteId) });
        if (comedorId !== null && comedorId !== undefined) qs.append('comedor_id', String(comedorId));
        const response = await fetch(`${API_BASE}/precios-venta/resolucion?${qs.toString()}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al resolver los precios por comedor'));
        return response.json();
    },
    getHistorialPreciosVenta: async (params = {}) => {
        const qs = new URLSearchParams();
        if (params.usuario_solicitante_id) qs.append('usuario_solicitante_id', params.usuario_solicitante_id);
        if (params.tipo_comensal) qs.append('tipo_comensal', params.tipo_comensal);
        // COM-106: filtro opcional por comedor (NULL = global + todos).
        if (params.comedor_id !== null && params.comedor_id !== undefined) qs.append('comedor_id', params.comedor_id);
        const response = await fetch(`${API_BASE}/precios-venta/historial?${qs.toString()}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener el historial de precios'));
        return response.json();
    },
    registrarPrecioVenta: async (data) => {
        const response = await fetch(`${API_BASE}/precios-venta`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al registrar el precio'));
        return response.json();
    },
    // ==========================================
    // RECETAS (+ COM-48: componentes, categorías y alta de ingredientes; limpieza)
    // ==========================================
    getRecetas: async (params = {}) => {
        const queryString = new URLSearchParams(params).toString();
        const response = await fetch(`${API_BASE}/recetas?${queryString}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener recetas'));
        return response.json();
    },
    getRecetaDetalle: async (id) => {
        const response = await fetch(`${API_BASE}/recetas/${id}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener detalle'));
        return response.json();
    },
    createReceta: async (data) => {
        const response = await fetch(`${API_BASE}/recetas`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al crear receta'));
        return response.json();
    },
    updateReceta: async (id, data) => {
        const response = await fetch(`${API_BASE}/recetas/${id}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al actualizar receta'));
        return response.json();
    },
    deleteReceta: async (id) => {
        const response = await fetch(`${API_BASE}/recetas/${id}`, { method: 'DELETE' });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al eliminar receta'));
        return response.json();
    },
    getUnidadesMedida: async () => {
        const response = await fetch(`${API_BASE}/unidades-medida`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener unidades'));
        return response.json();
    },
    getIngredientesDisponibles: async () => {
        const response = await fetch(`${API_BASE}/ingredientes-disponibles`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener ingredientes'));
        return response.json();
    },
    addIngredienteReceta: async (recetaId, data) => {
        const response = await fetch(`${API_BASE}/recetas/${recetaId}/ingredientes`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al agregar ingrediente'));
        return response.json();
    },
    deleteIngredienteReceta: async (recetaId, ingredienteId) => {
        const response = await fetch(`${API_BASE}/recetas/${recetaId}/ingredientes/${ingredienteId}`, { method: 'DELETE' });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al eliminar ingrediente'));
        return response.json();
    },
    getComponentesReceta: async () => {
        const response = await fetch(`${API_BASE}/recetas/componentes`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener componentes'));
        return response.json();
    },
    limpiarIngredientesReceta: async (recetaId) => {
        const response = await fetch(`${API_BASE}/recetas/${recetaId}/ingredientes`, { method: 'DELETE' });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al limpiar los ingredientes de la receta'));
        return response.json();
    },
    getCategoriasAlimentos: async () => {
        const response = await fetch(`${API_BASE}/recetas/categorias`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener categorías'));
        return response.json();
    },
    createIngredienteDesdeReceta: async (data) => {
        const response = await fetch(`${API_BASE}/recetas/ingredientes-nuevos`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al crear el ingrediente'));
        return response.json();
    },
    // ==========================================
    // COSTOS Y CATÁLOGO
    // ==========================================
    getCostoReceta: async (id, fecha) => {
        const response = await fetch(`${API_BASE}/recetas/${id}/costo?fecha=${fecha}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener costo'));
        return response.json();
    },
    getIngredientes: async (fecha) => {
        const response = await fetch(`${API_BASE}/ingredientes?fecha=${fecha}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener ingredientes'));
        return response.json();
    },
    getHistoricoPrecios: async (id, rango) => {
        const response = await fetch(`${API_BASE}/ingredientes/${id}/historico?rango=${rango}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener histórico'));
        return response.json();
    },
    // ==========================================
    // PADRÓN Y ESTADÍSTICAS (COM-86: filtros de fecha y comedor)
    // ==========================================
    getPadronStats: async (params = {}) => {
        const qs = new URLSearchParams();
        if (params.fecha) qs.append('fecha', params.fecha);
        if (params.comedor_id) qs.append('comedor_id', params.comedor_id);
        const suffix = qs.toString() ? `?${qs.toString()}` : '';
        const response = await fetch(`${API_BASE}/padron/stats${suffix}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener estadísticas'));
        return response.json();
    },
    // COM-86: getVentasHoy acepta fecha y comedor_id opcionales
    getVentasHoy: async (params = {}) => {
        const qs = new URLSearchParams();
        if (params.fecha) qs.append('fecha', params.fecha);
        if (params.comedor_id) qs.append('comedor_id', params.comedor_id);
        const suffix = qs.toString() ? `?${qs.toString()}` : '';
        const response = await fetch(`${API_BASE}/padron/hoy${suffix}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener ventas'));
        return response.json();
    },
    getPrediccionDemanda: async (fecha) => {
        const response = await fetch(`${API_BASE}/padron/prediccion_demanda?fecha_str=${fecha}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener predicción'));
        return response.json();
    },
    // ==========================================
    // COMENSALES Y VENTAS (POS) — COM-62 v2 + COM-63
    // ==========================================
    buscarComensalesPorNombre: async (q = '', limite = 8) => {
        const response = await fetch(`${API_BASE}/comensales/buscar-por-nombre?q=${encodeURIComponent(q)}&limite=${limite}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al buscar comensales por nombre'));
        return response.json();
    },
    editarComensal: async (comensalId, data) => {
        const response = await fetch(`${API_BASE}/comensales/${comensalId}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al editar el comensal'));
        return response.json();
    },
    buscarComensal: async (doc) => {
        const response = await fetch(`${API_BASE}/comensales/${doc}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Comensal no encontrado'));
        return response.json();
    },
    registrarComensal: async (data) => {
        const response = await fetch(`${API_BASE}/comensales/registrar`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al registrar el comensal'));
        return response.json();
    },
    registrarVenta: async (data) => {
        const response = await fetch(`${API_BASE}/padron`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al registrar la venta'));
        return response.json();
    },
    modificarVenta: async (id, data) => {
        const response = await fetch(`${API_BASE}/padron/${id}`, {
            method: 'PUT',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al modificar la venta'));
        return response.json();
    },
    eliminarVenta: async (id) => {
        const response = await fetch(`${API_BASE}/padron/${id}`, { method: 'DELETE' });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al eliminar la venta'));
        return response.json();
    },
    cargaMasivaHistorica: async (formData) => {
        const response = await fetch(`${API_BASE}/padron/carga-masiva`, {
            method: 'POST',
            body: formData
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al cargar archivo histórico'));
        return response.json();
    },
    // ==========================================
    // PRESUPUESTO
    // ==========================================
    planificarSemana: async (data) => {
        const response = await fetch(`${API_BASE}/presupuesto/planificar`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al planificar semana'));
        return response.json();
    },
    guardarPlanificacion: async (data) => {
        const response = await fetch(`${API_BASE}/presupuesto/guardar`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al guardar planificación'));
        return response.json();
    },
    getTiposPlatos: async () => {
        const response = await fetch(`${API_BASE}/presupuesto/tipos-platos`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener tipos de platos'));
        return response.json();
    },
    calcularPresupuesto: async (data) => {
        const response = await fetch(`${API_BASE}/presupuesto/calcular`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al calcular presupuesto'));
        return response.json();
    },
    // ==========================================
    // PLANIFICACIONES GUARDADAS
    // ==========================================
    getPlanificaciones: async () => {
        const response = await fetch(`${API_BASE}/planificaciones`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener planificaciones'));
        return response.json();
    },
    getPlanificacionDetalle: async (id) => {
        const response = await fetch(`${API_BASE}/planificaciones/${id}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener detalle de planificación'));
        return response.json();
    },
    getListaCompras: async (planificacionId, dia = null, comedorId = null) => {
        const qs = new URLSearchParams();
        if (dia) qs.append('dia', dia);
        if (comedorId) qs.append('comedor_id', comedorId);
        const suffix = qs.toString() ? `?${qs.toString()}` : '';
        const response = await fetch(`${API_BASE}/planificaciones/${planificacionId}/lista-compras${suffix}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al generar lista de compras'));
        return response.json();
    },
    eliminarPlanificacion: async (id) => {
        const response = await fetch(`${API_BASE}/planificaciones/${id}`, { method: 'DELETE' });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al eliminar planificación'));
        return response.json();
    },
    // ==========================================
    // COM-43: SCRAPER SISAP (solo Admin de Sistemas)
    // ==========================================
    ejecutarScraper: async (data) => {
        const response = await fetch(`${API_BASE}/scraper/ejecutar`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al lanzar el scraper'));
        return response.json();
    },
    getEstadoScraper: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/scraper/estado?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al consultar el estado del scraper'));
        return response.json();
    },
    getHistorialScraper: async (usuarioSolicitanteId, limite = 20) => {
        const response = await fetch(`${API_BASE}/scraper/historial?usuario_solicitante_id=${usuarioSolicitanteId}&limite=${limite}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al consultar el historial del scraper'));
        return response.json();
    },
    // ==========================================
    // COM-77: REPORTES OPERATIVOS DEL COMEDOR (y alcance unificado COM-77/78)
    // ==========================================
    getAlcanceReportesAvanzados: async (usuarioSolicitanteId) => {
        const response = await fetch(`${API_BASE}/reportes-avanzados/alcance?usuario_solicitante_id=${usuarioSolicitanteId}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener alcance de reportes'));
        return response.json();
    },
    getReporteEstadoResultados: async (params) => {
        const qs = new URLSearchParams({ usuario_solicitante_id: params.usuario_solicitante_id, comedor_id: params.comedor_id, anio: params.anio, mes: params.mes });
        const response = await fetch(`${API_BASE}/reportes-avanzados/estado-resultados?${qs}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al generar estado de resultados'));
        return response.json();
    },
    getReporteConsumoSubsidio: async (params) => {
        const qs = new URLSearchParams({ usuario_solicitante_id: params.usuario_solicitante_id, comedor_id: params.comedor_id, anio: params.anio, mes: params.mes });
        const response = await fetch(`${API_BASE}/reportes-avanzados/consumo-subsidio?${qs}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al generar tablero de subsidio'));
        return response.json();
    },
    getReporteInteligenciaCompras: async (params) => {
        const qs = new URLSearchParams({ usuario_solicitante_id: params.usuario_solicitante_id, comedor_id: params.comedor_id, anio: params.anio, mes: params.mes });
        const response = await fetch(`${API_BASE}/reportes-avanzados/inteligencia-compras?${qs}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al generar inteligencia de compras'));
        return response.json();
    },
    getReporteMermaDemanda: async (params) => {
        const qs = new URLSearchParams({ usuario_solicitante_id: params.usuario_solicitante_id, comedor_id: params.comedor_id, anio: params.anio, mes: params.mes });
        const response = await fetch(`${API_BASE}/reportes-avanzados/merma-demanda?${qs}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al generar análisis de merma'));
        return response.json();
    },
    getReporteSemaforoNutricional: async (params) => {
        const qs = new URLSearchParams({ usuario_solicitante_id: params.usuario_solicitante_id, comedor_id: params.comedor_id, anio: params.anio, mes: params.mes });
        const response = await fetch(`${API_BASE}/reportes-avanzados/semaforo-nutricional?${qs}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al generar semáforo nutricional'));
        return response.json();
    },
    // ==========================================
    // COM-78: REPORTES MACRO DE MUNICIPIO (dashboard / observatorio / cobertura)
    // ==========================================
    getDashboardDistrital: async (params) => {
        const qs = new URLSearchParams({ usuario_solicitante_id: params.usuario_solicitante_id, anio: params.anio, mes: params.mes });
        if (params.zona) qs.append('zona', params.zona);
        const response = await fetch(`${API_BASE}/reportes-municipio/dashboard?${qs}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al generar dashboard distrital'));
        return response.json();
    },
    getObservatorioPrecios: async (params) => {
        const qs = new URLSearchParams({ usuario_solicitante_id: params.usuario_solicitante_id, dias: params.dias || 90 });
        const response = await fetch(`${API_BASE}/reportes-municipio/observatorio?${qs}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al generar observatorio de precios'));
        return response.json();
    },
    getCoberturaFocalizacion: async (params) => {
        const qs = new URLSearchParams({ usuario_solicitante_id: params.usuario_solicitante_id, anio: params.anio, mes: params.mes });
        if (params.zona) qs.append('zona', params.zona);
        const response = await fetch(`${API_BASE}/reportes-municipio/cobertura?${qs}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al generar cobertura y focalización'));
        return response.json();
    },
    // ==========================================
    // COM-108c: MONITOREO MUNICIPAL EJECUTIVO (tres niveles + alertas)
    // ==========================================
    getMonitoreoZonas: async (usuarioSolicitanteId, fecha = null) => {
        const qs = new URLSearchParams({ usuario_solicitante_id: String(usuarioSolicitanteId) });
        if (fecha) qs.append('fecha', fecha);
        const response = await fetch(`${API_BASE}/monitoreo/zonas?${qs.toString()}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener el monitoreo por zonas'));
        return response.json();
    },
    getMonitoreoZonaDetalle: async (usuarioSolicitanteId, zonaId, fecha = null) => {
        const qs = new URLSearchParams({ usuario_solicitante_id: String(usuarioSolicitanteId) });
        if (fecha) qs.append('fecha', fecha);
        const response = await fetch(`${API_BASE}/monitoreo/zonas/${zonaId}?${qs.toString()}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener el detalle de la zona'));
        return response.json();
    },
    getMonitoreoComedorDia: async (usuarioSolicitanteId, comedorId, fecha = null) => {
        const qs = new URLSearchParams({ usuario_solicitante_id: String(usuarioSolicitanteId) });
        if (fecha) qs.append('fecha', fecha);
        const response = await fetch(`${API_BASE}/monitoreo/comedores/${comedorId}/dia?${qs.toString()}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener el día del comedor'));
        return response.json();
    },
    getMonitoreoAlertas: async (usuarioSolicitanteId, fecha = null) => {
        const qs = new URLSearchParams({ usuario_solicitante_id: String(usuarioSolicitanteId) });
        if (fecha) qs.append('fecha', fecha);
        const response = await fetch(`${API_BASE}/monitoreo/alertas?${qs.toString()}`);
        if (!response.ok) throw new Error(await leerErrorSeguro(response, 'Error al obtener las alertas del día'));
        return response.json();
    },
};