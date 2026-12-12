/**
 * components/comedores/GestionZonasView.jsx
 * Objetivo: COM-110: vista "Zonas" (categoría Configuración). Gestiona el catálogo
 * de zonas por distrito y la asignación de comedores, con imagen de mapa opcional.
 * Reglas COM-110:
 *  1) Se llama "Zonas" (ya vive dentro de Configuración).
 *  2) Admin de Sistemas: selección en cascada Departamento -> Provincia -> Distrito
 *     (mismo selector que el alta de comedores).
 *  3) Perfil municipal: carga automáticamente el distrito de su municipalidad;
 *     si tuviera varios, elige entre los suyos (nunca ve otros distritos).
 *  4) Editar y eliminar zonas desde esta vista (eliminar desasigna comedores).
 *  5) Subir / ver / quitar una imagen de mapa por zona (opcional, previsualizable).
 * Uso: Montada por App.jsx en la pestaña "Zonas" (módulo 'monitoreo_municipal').
 * Referencia: ticket COM-110 (trazabilidad).
 */
import React, { useState, useEffect, useCallback } from 'react';
import {
  Map, MapPin, Plus, Loader2, AlertCircle, Check, Pencil, Trash2, Store,
  Image as ImageIcon, Upload, X, Eye, Building2
} from 'lucide-react';
import { api } from '../../services/api';
import { useAuth } from '../../context/AuthContext';
import { SelectorUbicacionCascada } from '../common/SelectorUbicacionCascada';
import { ModalConfirmacion } from '../common/ModalConfirmacion';
import { ModalExito } from '../common/ModalExito';

const UBICACION_INICIAL = {
  departamento_id: null, provincia_id: null, distrito_id: null, municipalidad_id: null,
};

export const GestionZonasView = () => {
  const { usuario, seleccion } = useAuth();
  const esMunicipal = seleccion?.perfil === 'ADMINISTRATIVO';
  const esAdmin = seleccion?.perfil === 'SISTEMA';

  const [ubicacion, setUbicacion] = useState(UBICACION_INICIAL);   // solo Admin
  const [distritosMunicipales, setDistritosMunicipales] = useState([]);
  const [distritoId, setDistritoId] = useState(null);
  const [zonas, setZonas] = useState([]);
  const [comedores, setComedores] = useState([]);
  const [cargando, setCargando] = useState(false);
  const [error, setError] = useState('');
  const [exito, setExito] = useState('');
  const [mapTs, setMapTs] = useState(Date.now());

  // Alta de zona
  const [nombre, setNombre] = useState('');
  const [tipo, setTipo] = useState('asentamiento');
  const [guardando, setGuardando] = useState(false);
  // Edición inline
  const [editandoId, setEditandoId] = useState(null);
  const [editNombre, setEditNombre] = useState('');
  const [editTipo, setEditTipo] = useState('asentamiento');
  // Eliminación / mapa
  const [confEliminar, setConfEliminar] = useState(null);
  const [mapaModal, setMapaModal] = useState(null);
  const [subiendoId, setSubiendoId] = useState(null);

  // Perfil municipal: distritos de su municipalidad; si es uno, queda fijo.
  useEffect(() => {
    if (!esMunicipal) return;
    api.getDistritosPermitidosZonas(usuario.id)
      .then(d => {
        setDistritosMunicipales(d || []);
        if ((d || []).length === 1) setDistritoId(d[0].id);
      })
      .catch(e => setError(e.message));
  }, [esMunicipal, usuario.id]);

  // Admin: el distrito efectivo sigue a la cascada.
  useEffect(() => {
    if (esAdmin) setDistritoId(ubicacion.distrito_id || null);
  }, [esAdmin, ubicacion.distrito_id]);

  const cargarDatos = useCallback(async () => {
    if (!distritoId) { setZonas([]); setComedores([]); return; }
    setCargando(true);
    setError('');
    try {
      const [z, c] = await Promise.all([api.getZonas(distritoId), api.getComedores()]);
      setZonas(z || []);
      setComedores((c || []).filter(x => x.distrito_id === distritoId));
      setMapTs(Date.now());
    } catch (e) {
      setError(e.message);
    } finally {
      setCargando(false);
    }
  }, [distritoId]);

  useEffect(() => { cargarDatos(); }, [cargarDatos]);

  const crearZona = async () => {
    const n = nombre.trim();
    if (!n) { setError('Escriba el nombre de la zona.'); return; }
    if (!distritoId) { setError('Seleccione primero el distrito.'); return; }
    setGuardando(true); setError('');
    try {
      await api.createZona({ usuario_solicitante_id: usuario.id, distrito_id: distritoId, nombre: n, tipo });
      setNombre(''); setTipo('asentamiento');
      setExito('Zona creada.');
      await cargarDatos();
    } catch (e) { setError(e.message); }
    finally { setGuardando(false); }
  };

  const guardarEdicion = async (id) => {
    const n = editNombre.trim();
    if (!n) { setError('El nombre no puede quedar vacío.'); return; }
    setError('');
    try {
      await api.updateZona(id, { usuario_solicitante_id: usuario.id, nombre: n, tipo: editTipo });
      setEditandoId(null);
      setExito('Zona actualizada.');
      await cargarDatos();
    } catch (e) { setError(e.message); }
  };

  const toggleActiva = async (z) => {
    setError('');
    try {
      await api.updateZona(z.id, { usuario_solicitante_id: usuario.id, estado_activo: !z.estado_activo });
      await cargarDatos();
    } catch (e) { setError(e.message); }
  };

  const confirmarEliminar = async () => {
    const z = confEliminar;
    setConfEliminar(null);
    setError('');
    try {
      const res = await api.deleteZona(z.id, usuario.id);
      setExito(res.message || 'Zona eliminada.');
      await cargarDatos();
    } catch (e) { setError(e.message); }
  };

  const subirMapa = async (zonaId, file) => {
    if (!file) return;
    setSubiendoId(zonaId); setError('');
    try {
      await api.subirMapaZona(zonaId, usuario.id, file);
      setExito('Mapa de la zona actualizado.');
      await cargarDatos();
    } catch (e) { setError(e.message); }
    finally { setSubiendoId(null); }
  };

  const quitarMapa = async (zonaId) => {
    setError('');
    try {
      await api.quitarMapaZona(zonaId, usuario.id);
      setExito('Mapa eliminado.');
      await cargarDatos();
    } catch (e) { setError(e.message); }
  };

  const asignar = async (comedorId, zonaIdValor) => {
    setError('');
    try {
      await api.asignarZonaComedor({
        usuario_solicitante_id: usuario.id,
        comedor_id: comedorId,
        zona_id: zonaIdValor === '' ? null : Number(zonaIdValor),
      });
      setExito('Zona del comedor actualizada.');
      await cargarDatos();
    } catch (e) { setError(e.message); }
  };

  const distritoActualNombre =
    distritosMunicipales.find(d => d.id === distritoId)?.nombre || '';

  return (
    <div className="animate-in fade-in duration-300 space-y-5">
      <div>
        <h2 className="text-xl font-bold text-slate-800 flex items-center gap-2">
          <Map className="text-emerald-600" size={22} /> Zonas
        </h2>
        <p className="text-sm text-slate-500">
          Catálogo de zonas (asentamientos / urbanizaciones) por distrito, asignación de
          comedores y mapa de referencia opcional por zona.
        </p>
      </div>

      {error && (
        <div className="p-3 bg-red-50 border border-red-200 rounded-lg text-red-700 flex items-center gap-2 text-sm">
          <AlertCircle size={16} /> {error}
        </div>
      )}

      {/* Selección de distrito según perfil */}
      <div className="bg-white border border-slate-200 rounded-xl p-4">
        {esAdmin ? (
          <>
            <label className="flex items-center gap-1 text-xs font-semibold text-slate-600 mb-1">
              <MapPin size={12} className="text-emerald-600" /> Ubicación geográfica del distrito *
            </label>
            <SelectorUbicacionCascada
              valores={ubicacion}
              onCambiar={setUbicacion}
              mostrarMunicipalidad={false}
            />
          </>
        ) : esMunicipal ? (
          distritosMunicipales.length > 1 ? (
            <>
              <label className="text-xs font-semibold text-slate-600 mb-1 block">Distrito de su municipalidad</label>
              <select
                value={distritoId ?? ''}
                onChange={(e) => { setDistritoId(e.target.value === '' ? null : Number(e.target.value)); setEditandoId(null); }}
                className="w-full px-3 py-2 border border-slate-300 rounded-lg text-sm bg-white outline-none focus:ring-2 focus:ring-emerald-500">
                <option value="">— Seleccione —</option>
                {distritosMunicipales.map(d => <option key={d.id} value={d.id}>{d.nombre}</option>)}
              </select>
            </>
          ) : (
            <p className="text-sm text-slate-700 flex items-center gap-2">
              <Building2 size={15} className="text-emerald-600" />
              Distrito de trabajo: <span className="font-bold">{distritoActualNombre || '—'}</span>
              <span className="text-xs text-slate-400">(fijo según su municipalidad)</span>
            </p>
          )
        ) : (
          <p className="text-sm text-slate-500">
            La gestión de zonas está disponible para el personal municipal y el Administrador de Sistemas.
          </p>
        )}
      </div>

      {distritoId && (
        <>
          {/* Alta de zona */}
          <div className="bg-white border border-slate-200 rounded-xl p-4">
            <p className="text-sm font-bold text-slate-700 mb-2">Nueva zona del distrito</p>
            <div className="flex flex-wrap gap-2">
              <input
                value={nombre}
                onChange={(e) => setNombre(e.target.value)}
                placeholder="Ej. A.H. Las Flores"
                className="flex-1 min-w-[200px] px-3 py-2 border border-slate-300 rounded-lg text-sm outline-none focus:ring-2 focus:ring-emerald-500" />
              <select value={tipo} onChange={(e) => setTipo(e.target.value)}
                className="px-3 py-2 border border-slate-300 rounded-lg text-sm bg-white">
                <option value="asentamiento">Asentamiento</option>
                <option value="urbanizacion">Urbanización</option>
              </select>
              <button onClick={crearZona} disabled={guardando}
                className="px-4 py-2 bg-emerald-600 hover:bg-emerald-700 text-white rounded-lg text-sm font-bold disabled:opacity-50 flex items-center gap-1">
                {guardando ? <Loader2 className="animate-spin" size={14} /> : <Plus size={14} />} Crear zona
              </button>
            </div>
          </div>

          {cargando ? (
            <div className="p-10 text-center text-emerald-600"><Loader2 className="animate-spin mx-auto" size={26} /></div>
          ) : (
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              {/* Listado / edición / eliminación / mapa de zonas */}
              <div className="bg-white border border-slate-200 rounded-xl p-4">
                <p className="text-sm font-bold text-slate-700 mb-3">Zonas del distrito ({zonas.length})</p>
                <div className="space-y-3 max-h-[480px] overflow-y-auto pr-1">
                  {zonas.length === 0 ? (
                    <p className="text-xs text-slate-400 italic">Sin zonas en este distrito. Cree la primera arriba.</p>
                  ) : zonas.map(z => (
                    <div key={z.id} className="border border-slate-200 rounded-lg p-3">
                      {editandoId === z.id ? (
                        <div className="flex flex-wrap gap-2">
                          <input value={editNombre} onChange={(e) => setEditNombre(e.target.value)}
                            className="flex-1 min-w-[140px] px-2 py-1 border border-slate-300 rounded text-xs" />
                          <select value={editTipo} onChange={(e) => setEditTipo(e.target.value)}
                            className="px-2 py-1 border border-slate-300 rounded text-xs bg-white">
                            <option value="asentamiento">Asentamiento</option>
                            <option value="urbanizacion">Urbanización</option>
                          </select>
                          <button onClick={() => guardarEdicion(z.id)}
                            className="px-2 py-1 bg-emerald-600 text-white rounded text-xs flex items-center gap-1">
                            <Check size={12} /> Guardar
                          </button>
                          <button onClick={() => setEditandoId(null)}
                            className="px-2 py-1 bg-slate-100 rounded text-xs">Cancelar</button>
                        </div>
                      ) : (
                        <div className="flex items-center gap-2">
                          <span className={`w-2 h-2 rounded-full ${z.estado_activo ? 'bg-emerald-500' : 'bg-slate-300'}`} />
                          <span className="text-sm font-semibold text-slate-800 flex-1">{z.nombre}</span>
                          <span className="text-[10px] text-slate-400 capitalize">{z.tipo}</span>
                          <button onClick={() => { setEditandoId(z.id); setEditNombre(z.nombre); setEditTipo(z.tipo); }}
                            className="p-1 text-slate-500 hover:text-slate-700" title="Editar"><Pencil size={13} /></button>
                          <button onClick={() => toggleActiva(z)}
                            className="text-[10px] px-2 py-0.5 rounded-full bg-slate-200 hover:bg-slate-300 text-slate-600">
                            {z.estado_activo ? 'Desactivar' : 'Activar'}
                          </button>
                          <button onClick={() => setConfEliminar(z)}
                            className="p-1 text-red-500 hover:text-red-700" title="Eliminar"><Trash2 size={13} /></button>
                        </div>
                      )}

                      {/* COM-110: mapa de referencia opcional */}
                      <div className="mt-2 pt-2 border-t border-slate-100">
                        {z.tiene_mapa ? (
                          <div className="flex items-center gap-2">
                            <button onClick={() => setMapaModal(z)} className="shrink-0" title="Ver mapa">
                              <img
                                src={`${api.getMapaZonaUrl(z.id)}?t=${mapTs}`}
                                alt={`Mapa de ${z.nombre}`}
                                className="w-16 h-12 object-cover rounded border border-slate-200" />
                            </button>
                            <div className="flex-1 min-w-0">
                              <p className="text-[10px] text-slate-500 truncate">{z.mapa_nombre || 'mapa'}</p>
                              <div className="flex gap-2 mt-1">
                                <button onClick={() => setMapaModal(z)}
                                  className="text-[10px] text-emerald-700 font-bold flex items-center gap-1">
                                  <Eye size={11} /> Ver
                                </button>
                                <label className="text-[10px] text-slate-600 font-bold flex items-center gap-1 cursor-pointer">
                                  <Upload size={11} /> Reemplazar
                                  <input type="file" accept="image/*" className="hidden"
                                    onChange={(e) => subirMapa(z.id, e.target.files?.[0])} />
                                </label>
                                <button onClick={() => quitarMapa(z.id)}
                                  className="text-[10px] text-red-600 font-bold flex items-center gap-1">
                                  <X size={11} /> Quitar
                                </button>
                              </div>
                            </div>
                            {subiendoId === z.id && <Loader2 className="animate-spin text-emerald-600" size={14} />}
                          </div>
                        ) : (
                          <label className="flex items-center gap-2 text-[11px] text-slate-500 cursor-pointer hover:text-emerald-700">
                            {subiendoId === z.id
                              ? <Loader2 className="animate-spin" size={13} />
                              : <ImageIcon size={13} />}
                            {subiendoId === z.id ? 'Subiendo mapa…' : 'Subir imagen de mapa (opcional)'}
                            <input type="file" accept="image/*" className="hidden"
                              onChange={(e) => subirMapa(z.id, e.target.files?.[0])} />
                          </label>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              {/* Asignación de comedores del distrito */}
              <div className="bg-white border border-slate-200 rounded-xl p-4">
                <p className="text-sm font-bold text-slate-700 mb-3 flex items-center gap-1">
                  <Store size={14} className="text-emerald-600" /> Comedores del distrito
                </p>
                <div className="space-y-2 max-h-[480px] overflow-y-auto pr-1">
                  {comedores.length === 0 ? (
                    <p className="text-xs text-slate-400 italic">Sin comedores registrados en este distrito.</p>
                  ) : comedores.map(c => (
                    <div key={c.id} className="flex items-center gap-2">
                      <span className="text-xs text-slate-700 flex-1 truncate" title={c.nombre}>{c.nombre}</span>
                      <select
                        value={c.zona_id ?? ''}
                        onChange={(e) => asignar(c.id, e.target.value)}
                        className="px-2 py-1 border border-slate-300 rounded-lg text-xs bg-white max-w-[170px]">
                        <option value="">— Sin zona —</option>
                        {zonas.filter(z => z.estado_activo).map(z => (
                          <option key={z.id} value={z.id}>{z.nombre}</option>
                        ))}
                      </select>
                    </div>
                  ))}
                </div>
                <p className="text-[10px] text-slate-400 mt-2">
                  Los comedores sin zona aparecen en el monitoreo como "Sin zona asignada".
                </p>
              </div>
            </div>
          )}
        </>
      )}

      {/* Modal de mapa ampliado */}
      {mapaModal && (
        <div className="fixed inset-0 z-[70] flex items-center justify-center p-4 bg-slate-900/70"
          onClick={() => setMapaModal(null)}>
          <div className="bg-white rounded-2xl shadow-2xl max-w-3xl w-full max-h-[90vh] overflow-hidden"
            onClick={(e) => e.stopPropagation()}>
            <div className="flex justify-between items-center px-5 py-3 bg-emerald-700 text-white">
              <p className="font-bold flex items-center gap-2"><Map size={16} /> Mapa de {mapaModal.nombre}</p>
              <button onClick={() => setMapaModal(null)} className="text-emerald-100 hover:text-white"><X size={20} /></button>
            </div>
            <div className="p-4 overflow-auto max-h-[75vh] bg-slate-50">
              <img
                src={`${api.getMapaZonaUrl(mapaModal.id)}?t=${mapTs}`}
                alt={`Mapa de ${mapaModal.nombre}`}
                className="w-full h-auto rounded-lg border border-slate-200" />
            </div>
          </div>
        </div>
      )}

      <ModalConfirmacion
        isOpen={!!confEliminar}
        onClose={() => setConfEliminar(null)}
        onConfirm={confirmarEliminar}
        mensaje={confEliminar
          ? `¿Eliminar la zona "${confEliminar.nombre}"? Los comedores que la usaban quedarán sin zona asignada.`
          : ''}
        tipo="danger"
      />
      <ModalExito isOpen={!!exito} onClose={() => setExito('')} mensaje={exito} />
    </div>
  );
};