/**
 * components/comedores/ComedoresView.jsx
 * Objetivo: Gestión de comedores (COM-21) con ubicación en cascada (COM-27/COM-44).
 * COM-108a: la zona deja de ser texto libre y pasa a seleccionarse del CATÁLOGO de
 * zonas del distrito (selector + alta inline de zona). El listado muestra zona_nombre
 * (con fallback al texto legacy). El payload envía zona_id; el backend sincroniza el
 * texto cache `zona`.
 * Historial:
 *  - COM-21: texto libre de ubicación.
 *  - COM-27: cascada geográfica.
 *  - COM-44: payload solo FK geográficos; columna Ubicación con nombres resueltos.
 *  - COM-108a (este archivo): selector de zona del catálogo + alta inline; zona_id en
 *    payload; columna Zona con zona_nombre || zona.
 * Dependencias: SelectorUbicacionCascada, api.getZonas/createZona.
 * Uso: Montado por App.jsx para usuarios con permiso de gestión de comedores.
 * Referencia: tickets COM-21 / COM-27 / COM-44 / COM-108a.
 */
import React, { useState, useEffect, useCallback } from 'react';
import {
  Store, Plus, Edit3, Search, Loader2, AlertCircle, MapPin,
  UserPlus, UserCheck, UserX, X, Map
} from 'lucide-react';
import { api } from '../../services/api';
import { useAuth } from '../../context/AuthContext';
import { ModalConfirmacion } from '../common/ModalConfirmacion';
import { ModalExito } from '../common/ModalExito';
import { SelectorUbicacionCascada } from '../common/SelectorUbicacionCascada';

const UBICACION_INICIAL = {
  departamento_id: null,
  provincia_id: null,
  distrito_id: null,
  municipalidad_id: null,
};

const FORM_COMEDOR_INICIAL = {
  nombre: '',
  zona_id: null,
  zona: '',
  direccion: '',
  link_ubicacion: '',
  fecha_fundacion: '',
};

export const ComedoresView = () => {
  const { usuario } = useAuth();
  const [comedores, setComedores] = useState([]);
  const [cargando, setCargando] = useState(true);
  const [filtroNombre, setFiltroNombre] = useState('');
  const [filtroDepartamento, setFiltroDepartamento] = useState('');
  const [error, setError] = useState('');
  const [exito, setExito] = useState('');

  const [modalComedorAbierto, setModalComedorAbierto] = useState(false);
  const [comedorEnEdicion, setComedorEnEdicion] = useState(null);
  const [formComedor, setFormComedor] = useState(FORM_COMEDOR_INICIAL);
  const [ubicacion, setUbicacion] = useState(UBICACION_INICIAL);
  const [guardando, setGuardando] = useState(false);

  // COM-108a: catálogo de zonas del distrito seleccionado + alta inline
  const [zonas, setZonas] = useState([]);
  const [nuevaZonaNombre, setNuevaZonaNombre] = useState('');
  const [nuevaZonaTipo, setNuevaZonaTipo] = useState('asentamiento');
  const [guardandoZona, setGuardandoZona] = useState(false);

  const [modalAsociarAbierto, setModalAsociarAbierto] = useState(false);
  const [comedorAsociar, setComedorAsociar] = useState(null);
  const [usuariosComedor, setUsuariosComedor] = useState([]);
  const [documentoBuscar, setDocumentoBuscar] = useState('');
  const [usuarioEncontrado, setUsuarioEncontrado] = useState(null);
  const [rolAsignar, setRolAsignar] = useState('Operador');
  const [buscandoUsuario, setBuscandoUsuario] = useState(false);
  const [confDesactivar, setConfDesactivar] = useState(null);

  const cargarComedores = useCallback(async () => {
    setCargando(true);
    setError('');
    try {
      const params = {};
      if (filtroNombre) params.nombre = filtroNombre;
      if (filtroDepartamento) params.departamento = filtroDepartamento;
      setComedores(await api.getComedores(params));
    } catch (e) {
      setError(e.message);
    } finally {
      setCargando(false);
    }
  }, [filtroNombre, filtroDepartamento]);

  useEffect(() => { cargarComedores(); }, [cargarComedores]);

  // COM-108a: cargar zonas del distrito elegido en la cascada
  useEffect(() => {
    if (!ubicacion.distrito_id) { setZonas([]); return; }
    api.getZonas(ubicacion.distrito_id)
      .then(setZonas)
      .catch(() => setZonas([]));
  }, [ubicacion.distrito_id]);

  const abrirModalCrear = () => {
    setComedorEnEdicion(null);
    setFormComedor(FORM_COMEDOR_INICIAL);
    setUbicacion(UBICACION_INICIAL);
    setNuevaZonaNombre('');
    setModalComedorAbierto(true);
  };

  const abrirModalEditar = (comedor) => {
    setComedorEnEdicion(comedor);
    setFormComedor({
      nombre: comedor.nombre || '',
      zona_id: comedor.zona_id || null,
      zona: comedor.zona || '',
      direccion: comedor.direccion || '',
      link_ubicacion: comedor.link_ubicacion || '',
      fecha_fundacion: comedor.fecha_fundacion ? String(comedor.fecha_fundacion).slice(0, 10) : '',
    });
    setUbicacion({
      departamento_id: comedor.departamento_id || null,
      provincia_id: comedor.provincia_id || null,
      distrito_id: comedor.distrito_id || null,
      municipalidad_id: null,
    });
    setNuevaZonaNombre('');
    setModalComedorAbierto(true);
  };

  // COM-108a: alta inline de zona en el catálogo del distrito
  const crearZonaInline = async () => {
    const nombre = nuevaZonaNombre.trim();
    if (!nombre) { setError('Escriba el nombre de la nueva zona.'); return; }
    if (!ubicacion.distrito_id) { setError('Seleccione primero el distrito.'); return; }
    setGuardandoZona(true);
    setError('');
    try {
      const res = await api.createZona({
        usuario_solicitante_id: usuario.id,
        distrito_id: ubicacion.distrito_id,
        nombre,
        tipo: nuevaZonaTipo,
      });
      const refrescadas = await api.getZonas(ubicacion.distrito_id);
      setZonas(refrescadas);
      setFormComedor(prev => ({ ...prev, zona_id: res.id }));
      setNuevaZonaNombre('');
      setExito('Zona creada y seleccionada.');
    } catch (e) {
      setError(e.message);
    } finally {
      setGuardandoZona(false);
    }
  };

  const guardarComedor = async (e) => {
    e.preventDefault();
    setError('');
    if (!formComedor.nombre.trim()) { setError('El nombre del comedor es obligatorio.'); return; }
    if (!ubicacion.departamento_id || !ubicacion.provincia_id || !ubicacion.distrito_id) {
      setError('Complete la ubicación geográfica (departamento, provincia y distrito).');
      return;
    }
    setGuardando(true);
    try {
      const payload = {
        nombre: formComedor.nombre.trim(),
        zona_id: formComedor.zona_id,
        direccion: formComedor.direccion.trim() || null,
        link_ubicacion: formComedor.link_ubicacion.trim() || null,
        fecha_fundacion: formComedor.fecha_fundacion || null,
        usuario_solicitante_id: usuario.id,
        departamento_id: ubicacion.departamento_id,
        provincia_id: ubicacion.provincia_id,
        distrito_id: ubicacion.distrito_id,
      };
      if (comedorEnEdicion) {
        await api.updateComedor(comedorEnEdicion.id, payload);
        setExito('Comedor actualizado exitosamente.');
      } else {
        await api.createComedor(payload);
        setExito('Comedor creado exitosamente.');
      }
      setModalComedorAbierto(false);
      cargarComedores();
    } catch (err) {
      setError(err.message);
    } finally {
      setGuardando(false);
    }
  };

  const abrirModalAsociar = async (comedor) => {
    setComedorAsociar(comedor);
    setDocumentoBuscar('');
    setUsuarioEncontrado(null);
    setRolAsignar('Operador');
    setModalAsociarAbierto(true);
    try {
      setUsuariosComedor(await api.getUsuariosComedor(comedor.id));
    } catch (e) {
      setError(e.message);
    }
  };

  const buscarUsuarioPorDocumento = async () => {
    if (!documentoBuscar.trim()) return;
    setBuscandoUsuario(true);
    setError('');
    setUsuarioEncontrado(null);
    try {
      setUsuarioEncontrado(await api.buscarUsuarioPorDocumento(documentoBuscar.trim()));
    } catch (e) {
      setError(e.message);
    } finally {
      setBuscandoUsuario(false);
    }
  };

  const asociarUsuario = async () => {
    if (!usuarioEncontrado) return;
    setError('');
    try {
      await api.asociarUsuarioComedor(comedorAsociar.id, {
        usuario_id: usuarioEncontrado.id,
        rol: rolAsignar,
        usuario_solicitante_id: usuario.id,
      });
      setExito('Usuario asociado al comedor exitosamente.');
      setUsuariosComedor(await api.getUsuariosComedor(comedorAsociar.id));
      setDocumentoBuscar('');
      setUsuarioEncontrado(null);
    } catch (e) {
      setError(e.message);
    }
  };

  const confirmarDesactivarUsuario = async () => {
    const { comedorId, usuarioId, activar } = confDesactivar;
    setConfDesactivar(null);
    try {
      await api.cambiarEstadoUsuarioComedor(comedorId, usuarioId, {
        estado_activo: activar,
        usuario_solicitante_id: usuario.id,
      });
      setExito(activar ? 'Usuario activado en el comedor.' : 'Usuario desactivado del comedor.');
      setUsuariosComedor(await api.getUsuariosComedor(comedorId));
    } catch (e) {
      setError(e.message);
    }
  };

  return (
    <div className="animate-in fade-in duration-300">
      <div className="flex flex-wrap justify-between items-center gap-3 mb-5">
        <div>
          <h2 className="text-xl font-bold text-slate-800 flex items-center gap-2">
            <Store className="text-emerald-600" size={22} /> Gestión de Comedores
          </h2>
          <p className="text-sm text-slate-500">
            Administre los comedores, su ubicación geográfica y su zona (catálogo por distrito).
          </p>
        </div>
        <button onClick={abrirModalCrear}
          className="flex items-center gap-2 bg-emerald-600 hover:bg-emerald-700 text-white px-4 py-2 rounded-lg text-sm font-medium transition-colors">
          <Plus size={16} /> Nuevo Comedor
        </button>
      </div>

      {error && (
        <div className="mb-4 p-3 bg-red-50 border border-red-200 rounded-lg text-red-700 flex items-center gap-2 text-sm">
          <AlertCircle size={16} /> {error}
        </div>
      )}

      <div className="flex flex-wrap gap-3 mb-4">
        <div className="relative flex-1 min-w-[220px]">
          <Search size={15} className="absolute left-3 top-2.5 text-slate-400" />
          <input type="text" value={filtroNombre}
            onChange={(e) => setFiltroNombre(e.target.value)}
            placeholder="Buscar por nombre..."
            className="w-full pl-9 pr-3 py-2 border border-slate-300 rounded-lg text-sm outline-none focus:ring-2 focus:ring-emerald-500" />
        </div>
        <input type="text" value={filtroDepartamento}
          onChange={(e) => setFiltroDepartamento(e.target.value)}
          placeholder="Filtrar por departamento..."
          className="flex-1 min-w-[220px] px-3 py-2 border border-slate-300 rounded-lg text-sm outline-none focus:ring-2 focus:ring-emerald-500" />
      </div>

      <div className="overflow-x-auto rounded-lg border border-slate-200">
        <table className="w-full text-left border-collapse whitespace-nowrap text-sm">
          <thead>
            <tr className="bg-slate-100 text-slate-600">
              <th className="p-3 font-semibold">Nombre</th>
              <th className="p-3 font-semibold">Ubicación</th>
              <th className="p-3 font-semibold">Zona</th>
              <th className="p-3 font-semibold">Fundación</th>
              <th className="p-3 font-semibold text-right">Acciones</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-200">
            {cargando ? (
              <tr><td colSpan="5" className="p-8 text-center text-emerald-600"><Loader2 className="animate-spin mx-auto" size={24} /></td></tr>
            ) : comedores.length === 0 ? (
              <tr><td colSpan="5" className="p-8 text-center text-slate-500">No se encontraron comedores.</td></tr>
            ) : comedores.map(c => (
              <tr key={c.id} className="hover:bg-slate-50">
                <td className="p-3 font-medium text-slate-800">{c.nombre}</td>
                <td className="p-3 text-slate-600">
                  <span className="flex items-center gap-1">
                    <MapPin size={13} className="text-emerald-600" />
                    {[c.distrito_nombre || c.distrito,
                      c.provincia_nombre || c.ciudad,
                      c.departamento_nombre || c.departamento]
                      .filter(Boolean).join(', ') || 'Sin ubicación'}
                  </span>
                </td>
                <td className="p-3 text-slate-600">{c.zona_nombre || c.zona || '—'}</td>
                <td className="p-3 text-slate-600">{c.fecha_fundacion || '—'}</td>
                <td className="p-3">
                  <div className="flex justify-end gap-2">
                    <button onClick={() => abrirModalEditar(c)} title="Editar comedor"
                      className="p-1.5 bg-slate-100 text-slate-700 hover:bg-slate-200 rounded-lg transition-colors">
                      <Edit3 size={15} />
                    </button>
                    <button onClick={() => abrirModalAsociar(c)} title="Asociar usuarios"
                      className="p-1.5 bg-blue-50 text-blue-700 hover:bg-blue-100 rounded-lg transition-colors">
                      <UserPlus size={15} />
                    </button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {modalComedorAbierto && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center p-4 bg-slate-900/60 backdrop-blur-sm">
          <div className="bg-white rounded-2xl shadow-2xl w-full max-w-2xl max-h-[92vh] flex flex-col overflow-hidden">
            <div className="flex justify-between items-center px-6 py-4 bg-emerald-700 text-white shrink-0">
              <h3 className="font-bold text-lg flex items-center gap-2">
                <Store size={20} /> {comedorEnEdicion ? 'Editar Comedor' : 'Nuevo Comedor'}
              </h3>
              <button onClick={() => setModalComedorAbierto(false)} className="text-emerald-100 hover:text-white transition-colors" aria-label="Cerrar">
                <X size={22} />
              </button>
            </div>
            <form onSubmit={guardarComedor} className="p-6 space-y-4 overflow-y-auto">
              {error && (
                <div className="p-3 bg-red-50 border border-red-200 rounded-lg text-red-700 flex items-center gap-2 text-sm">
                  <AlertCircle size={16} /> {error}
                </div>
              )}
              <div>
                <label className="block text-xs font-semibold text-slate-600 mb-1">Nombre del comedor *</label>
                <input type="text" value={formComedor.nombre}
                  onChange={(e) => setFormComedor({ ...formComedor, nombre: e.target.value })}
                  className="w-full px-3 py-2 border border-slate-300 rounded-lg text-sm outline-none focus:ring-2 focus:ring-emerald-500" />
              </div>
              <div>
                <label className="flex items-center gap-1 text-xs font-semibold text-slate-600 mb-1">
                  <MapPin size={12} className="text-emerald-600" /> Ubicación geográfica *
                </label>
                <SelectorUbicacionCascada valores={ubicacion} onCambiar={setUbicacion} mostrarMunicipalidad={false} />
              </div>

              {/* COM-108a: zona del catálogo del distrito + alta inline */}
              <div>
                <label className="flex items-center gap-1 text-xs font-semibold text-slate-600 mb-1">
                  <Map size={12} className="text-emerald-600" /> Zona (catálogo del distrito)
                </label>
                <select
                  value={formComedor.zona_id ?? ''}
                  onChange={(e) => setFormComedor({ ...formComedor, zona_id: e.target.value === '' ? null : Number(e.target.value) })}
                  disabled={!ubicacion.distrito_id}
                  className="w-full px-3 py-2 border border-slate-300 rounded-lg text-sm outline-none focus:ring-2 focus:ring-emerald-500 bg-white disabled:bg-slate-100">
                  <option value="">— Sin zona asignada —</option>
                  {zonas.map(z => (
                    <option key={z.id} value={z.id}>{z.nombre} ({z.tipo})</option>
                  ))}
                </select>
                {ubicacion.distrito_id && (
                  <div className="flex flex-wrap gap-2 mt-2">
                    <input type="text" value={nuevaZonaNombre}
                      onChange={(e) => setNuevaZonaNombre(e.target.value)}
                      placeholder="Nueva zona (ej. A.H. Las Flores)"
                      className="flex-1 min-w-[180px] px-3 py-1.5 border border-slate-300 rounded-lg text-xs outline-none focus:ring-2 focus:ring-emerald-500" />
                    <select value={nuevaZonaTipo} onChange={(e) => setNuevaZonaTipo(e.target.value)}
                      className="px-2 py-1.5 border border-slate-300 rounded-lg text-xs bg-white">
                      <option value="asentamiento">Asentamiento</option>
                      <option value="urbanizacion">Urbanización</option>
                    </select>
                    <button type="button" onClick={crearZonaInline} disabled={guardandoZona}
                      className="px-3 py-1.5 bg-slate-100 hover:bg-slate-200 text-slate-700 rounded-lg text-xs font-medium transition-colors disabled:opacity-50 flex items-center gap-1">
                      {guardandoZona ? <Loader2 className="animate-spin" size={12} /> : <Plus size={12} />} Añadir zona
                    </button>
                  </div>
                )}
                {!ubicacion.distrito_id && (
                  <p className="text-[10px] text-slate-400 mt-1">Seleccione el distrito para ver o crear sus zonas.</p>
                )}
              </div>

              <div>
                <label className="block text-xs font-semibold text-slate-600 mb-1">Fecha de fundación</label>
                <input type="date" value={formComedor.fecha_fundacion}
                  onChange={(e) => setFormComedor({ ...formComedor, fecha_fundacion: e.target.value })}
                  className="w-full px-3 py-2 border border-slate-300 rounded-lg text-sm outline-none focus:ring-2 focus:ring-emerald-500" />
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-600 mb-1">Dirección</label>
                <input type="text" value={formComedor.direccion}
                  onChange={(e) => setFormComedor({ ...formComedor, direccion: e.target.value })}
                  className="w-full px-3 py-2 border border-slate-300 rounded-lg text-sm outline-none focus:ring-2 focus:ring-emerald-500" />
              </div>
              <div>
                <label className="block text-xs font-semibold text-slate-600 mb-1">Link de ubicación (mapa)</label>
                <input type="url" value={formComedor.link_ubicacion}
                  onChange={(e) => setFormComedor({ ...formComedor, link_ubicacion: e.target.value })}
                  placeholder="https://maps.google.com/?q=..."
                  className="w-full px-3 py-2 border border-slate-300 rounded-lg text-sm outline-none focus:ring-2 focus:ring-emerald-500" />
              </div>
              <div className="flex justify-end gap-3 pt-2">
                <button type="button" onClick={() => setModalComedorAbierto(false)}
                  className="px-5 py-2 border border-slate-300 text-slate-700 rounded-lg hover:bg-slate-100 transition-colors text-sm">
                  Cancelar
                </button>
                <button type="submit" disabled={guardando}
                  className="px-5 py-2 bg-emerald-600 text-white rounded-lg hover:bg-emerald-700 transition-colors text-sm font-medium disabled:opacity-50 flex items-center gap-2">
                  {guardando && <Loader2 className="animate-spin" size={15} />}
                  {comedorEnEdicion ? 'Guardar cambios' : 'Crear comedor'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {modalAsociarAbierto && comedorAsociar && (
        <div className="fixed inset-0 z-[60] flex items-center justify-center p-4 bg-slate-900/60 backdrop-blur-sm">
          <div className="bg-white rounded-2xl shadow-2xl w-full max-w-xl max-h-[92vh] flex flex-col overflow-hidden">
            <div className="flex justify-between items-center px-6 py-4 bg-blue-700 text-white shrink-0">
              <h3 className="font-bold text-lg flex items-center gap-2">
                <UserPlus size={20} /> Usuarios de: {comedorAsociar.nombre}
              </h3>
              <button onClick={() => setModalAsociarAbierto(false)} className="text-blue-100 hover:text-white transition-colors" aria-label="Cerrar">
                <X size={22} />
              </button>
            </div>
            <div className="p-6 space-y-4 overflow-y-auto">
              {error && (
                <div className="p-3 bg-red-50 border border-red-200 rounded-lg text-red-700 flex items-center gap-2 text-sm">
                  <AlertCircle size={16} /> {error}
                </div>
              )}
              <div className="flex gap-2">
                <input type="text" value={documentoBuscar}
                  onChange={(e) => setDocumentoBuscar(e.target.value)}
                  placeholder="Documento de identidad..."
                  className="flex-1 px-3 py-2 border border-slate-300 rounded-lg text-sm outline-none focus:ring-2 focus:ring-blue-500" />
                <button onClick={buscarUsuarioPorDocumento} disabled={buscandoUsuario}
                  className="px-4 py-2 bg-blue-600 text-white rounded-lg hover:bg-blue-700 transition-colors text-sm disabled:opacity-50 flex items-center gap-2">
                  {buscandoUsuario ? <Loader2 className="animate-spin" size={15} /> : <Search size={15} />}
                  Buscar
                </button>
              </div>
              {usuarioEncontrado && (
                <div className="p-3 bg-blue-50 border border-blue-200 rounded-lg flex flex-wrap items-center justify-between gap-2">
                  <span className="text-sm text-slate-700">
                    {usuarioEncontrado.nombres} {usuarioEncontrado.apellido_paterno} — {usuarioEncontrado.documento_identidad}
                  </span>
                  <div className="flex items-center gap-2">
                    <select value={rolAsignar} onChange={(e) => setRolAsignar(e.target.value)}
                      className="px-2 py-1 border border-slate-300 rounded-lg text-sm bg-white">
                      <option value="Administrador">Administrador</option>
                      <option value="Operador">Operador</option>
                    </select>
                    <button onClick={asociarUsuario}
                      className="px-3 py-1 bg-emerald-600 text-white rounded-lg hover:bg-emerald-700 transition-colors text-sm">
                      Asociar
                    </button>
                  </div>
                </div>
              )}
              <div className="rounded-lg border border-slate-200 overflow-hidden">
                <table className="w-full text-left text-sm">
                  <thead>
                    <tr className="bg-slate-100 text-slate-600">
                      <th className="p-2 font-semibold">Usuario</th>
                      <th className="p-2 font-semibold">Rol</th>
                      <th className="p-2 font-semibold text-center">Estado</th>
                      <th className="p-2 font-semibold text-right">Acción</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-200">
                    {usuariosComedor.length === 0 ? (
                      <tr><td colSpan="4" className="p-4 text-center text-slate-500">Sin usuarios asociados.</td></tr>
                    ) : usuariosComedor.map(uc => (
                      <tr key={uc.id}>
                        <td className="p-2 text-slate-700">{uc.nombres} {uc.apellido_paterno}</td>
                        <td className="p-2 text-slate-600">{uc.rol}</td>
                        <td className="p-2 text-center">
                          <span className={`px-2 py-0.5 rounded-full text-xs font-bold ${uc.estado_activo ? 'bg-emerald-100 text-emerald-700' : 'bg-red-100 text-red-600'}`}>
                            {uc.estado_activo ? 'Activo' : 'Inactivo'}
                          </span>
                        </td>
                        <td className="p-2 text-right">
                          <button
                            onClick={() => setConfDesactivar({ comedorId: comedorAsociar.id, usuarioId: uc.usuario_id, activar: !uc.estado_activo })}
                            className={`p-1 rounded-lg transition-colors ${uc.estado_activo ? 'bg-red-50 text-red-600 hover:bg-red-100' : 'bg-emerald-50 text-emerald-700 hover:bg-emerald-100'}`}
                            title={uc.estado_activo ? 'Desactivar' : 'Activar'}>
                            {uc.estado_activo ? <UserX size={15} /> : <UserCheck size={15} />}
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        </div>
      )}

      <ModalConfirmacion
        isOpen={!!confDesactivar}
        onClose={() => setConfDesactivar(null)}
        onConfirm={confirmarDesactivarUsuario}
        mensaje={confDesactivar ? `¿${confDesactivar.activar ? 'Activar' : 'Desactivar'} al usuario en este comedor?` : ''}
        tipo={confDesactivar?.activar ? 'warning' : 'danger'}
      />
      <ModalExito isOpen={!!exito} onClose={() => setExito('')} mensaje={exito} />
    </div>
  );
};