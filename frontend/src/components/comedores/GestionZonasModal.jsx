/**
 * components/comedores/GestionZonasModal.jsx
 * Objetivo: COM-108c v2: pantalla de gestión del CATÁLOGO DE ZONAS por distrito y de
 * asignación de comedores a zonas. Reutilizable; montada en Monitoreo Municipal para
 * el perfil SISTEMA (todos los distritos) y ADMINISTRATIVO municipal (solo sus
 * distritos). El alcance se enforce en backend (distritos-permitidos + asignar).
 * Funciones: elegir distrito gestionable, crear/editar/activar zonas, y asignar cada
 * comedor del distrito a una zona (o dejarlo sin zona).
 * Uso: <GestionZonasModal abierto onCerrar usuarioId onCambio />
 * Referencia: ticket COM-108c (trazabilidad).
 */
import React, { useState, useEffect, useCallback } from 'react';
import { X, Map, Plus, Loader2, AlertCircle, Store, Pencil, Check } from 'lucide-react';
import { api } from '../../services/api';

export const GestionZonasModal = ({ abierto, onCerrar, usuarioId, onCambio }) => {
  const [distritos, setDistritos] = useState([]);
  const [distritoId, setDistritoId] = useState(null);
  const [zonas, setZonas] = useState([]);
  const [comedores, setComedores] = useState([]);
  const [cargando, setCargando] = useState(false);
  const [error, setError] = useState('');
  const [exito, setExito] = useState('');

  // formulario de nueva zona / edición
  const [nombre, setNombre] = useState('');
  const [tipo, setTipo] = useState('asentamiento');
  const [editandoId, setEditandoId] = useState(null);
  const [guardando, setGuardando] = useState(false);

  const cargarDistritos = useCallback(async () => {
    setCargando(true);
    setError('');
    try {
      const d = await api.getDistritosPermitidosZonas(usuarioId);
      setDistritos(d || []);
      if ((d || []).length && distritoId === null) setDistritoId(d[0].id);
      if (!(d || []).length) setDistritoId(null);
    } catch (e) {
      setError(e.message);
    } finally {
      setCargando(false);
    }
  }, [usuarioId, distritoId]);

  const cargarDetalle = useCallback(async () => {
    if (distritoId === null) { setZonas([]); setComedores([]); return; }
    setCargando(true);
    setError('');
    try {
      const [z, c] = await Promise.all([
        api.getZonas(distritoId),
        api.getComedores(),
      ]);
      setZonas(z || []);
      setComedores((c || []).filter(x => x.distrito_id === distritoId));
    } catch (e) {
      setError(e.message);
    } finally {
      setCargando(false);
    }
  }, [distritoId]);

  useEffect(() => { if (abierto) cargarDistritos(); }, [abierto, cargarDistritos]);
  useEffect(() => { if (abierto) cargarDetalle(); }, [abierto, cargarDetalle]);

  const guardarZona = async () => {
    const n = nombre.trim();
    if (!n) { setError('Escriba el nombre de la zona.'); return; }
    if (distritoId === null) { setError('Seleccione un distrito.'); return; }
    setGuardando(true);
    setError('');
    try {
      if (editandoId !== null) {
        await api.updateZona(editandoId, { usuario_solicitante_id: usuarioId, nombre: n, tipo });
        setExito('Zona actualizada.');
      } else {
        await api.createZona({ usuario_solicitante_id: usuarioId, distrito_id: distritoId, nombre: n, tipo });
        setExito('Zona creada.');
      }
      setNombre(''); setTipo('asentamiento'); setEditandoId(null);
      await cargarDetalle();
      if (onCambio) onCambio();
    } catch (e) {
      setError(e.message);
    } finally {
      setGuardando(false);
    }
  };

  const toggleActiva = async (z) => {
    setError('');
    try {
      await api.updateZona(z.id, { usuario_solicitante_id: usuarioId, estado_activo: !z.estado_activo });
      await cargarDetalle();
      if (onCambio) onCambio();
    } catch (e) {
      setError(e.message);
    }
  };

  const asignar = async (comedorId, zonaId) => {
    setError('');
    try {
      await api.asignarZonaComedor({
        usuario_solicitante_id: usuarioId,
        comedor_id: comedorId,
        zona_id: zonaId === '' ? null : Number(zonaId),
      });
      setExito('Zona del comedor actualizada.');
      await cargarDetalle();
      if (onCambio) onCambio();
    } catch (e) {
      setError(e.message);
    }
  };

  if (!abierto) return null;

  return (
    <div className="fixed inset-0 z-[70] flex items-center justify-center p-4 bg-slate-900/60 backdrop-blur-sm">
      <div className="bg-white rounded-2xl shadow-2xl w-full max-w-4xl max-h-[92vh] flex flex-col overflow-hidden">
        <div className="flex justify-between items-center px-6 py-4 bg-emerald-700 text-white shrink-0">
          <h3 className="font-bold text-lg flex items-center gap-2">
            <Map size={20} /> Zonas del distrito y asignación de comedores
          </h3>
          <button onClick={onCerrar} className="text-emerald-100 hover:text-white" aria-label="Cerrar">
            <X size={22} />
          </button>
        </div>

        <div className="p-6 space-y-4 overflow-y-auto">
          {error && (
            <div className="p-3 bg-red-50 border border-red-200 rounded-lg text-red-700 flex items-center gap-2 text-sm">
              <AlertCircle size={16} /> {error}
            </div>
          )}
          {exito && (
            <div className="p-3 bg-emerald-50 border border-emerald-200 rounded-lg text-emerald-700 flex items-center gap-2 text-sm">
              <Check size={16} /> {exito}
            </div>
          )}

          <div>
            <label className="text-xs font-semibold text-slate-600 mb-1 block">Distrito</label>
            {cargando && !distritos.length ? (
              <Loader2 className="animate-spin text-emerald-600" size={18} />
            ) : distritos.length === 0 ? (
              <p className="text-sm text-slate-400 italic">No tiene distritos asignados para gestionar zonas.</p>
            ) : (
              <select value={distritoId ?? ''}
                onChange={(e) => { setDistritoId(e.target.value === '' ? null : Number(e.target.value)); setEditandoId(null); setNombre(''); }}
                className="w-full px-3 py-2 border border-slate-300 rounded-lg text-sm bg-white outline-none focus:ring-2 focus:ring-emerald-500">
                {distritos.map(d => <option key={d.id} value={d.id}>{d.nombre}</option>)}
              </select>
            )}
          </div>

          {distritoId !== null && (
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
              {/* Catálogo de zonas */}
              <div className="border border-slate-200 rounded-xl p-4">
                <p className="text-sm font-bold text-slate-700 mb-2">Zonas del distrito</p>
                <div className="flex gap-2 mb-3">
                  <input value={nombre} onChange={(e) => setNombre(e.target.value)}
                    placeholder={editandoId !== null ? 'Nuevo nombre de la zona' : 'Nueva zona (ej. A.H. Las Flores)'}
                    className="flex-1 px-3 py-1.5 border border-slate-300 rounded-lg text-xs outline-none focus:ring-2 focus:ring-emerald-500" />
                  <select value={tipo} onChange={(e) => setTipo(e.target.value)}
                    className="px-2 py-1.5 border border-slate-300 rounded-lg text-xs bg-white">
                    <option value="asentamiento">Asentamiento</option>
                    <option value="urbanizacion">Urbanización</option>
                  </select>
                  <button onClick={guardarZona} disabled={guardando}
                    className="px-3 py-1.5 bg-emerald-600 hover:bg-emerald-700 text-white rounded-lg text-xs font-bold disabled:opacity-50 flex items-center gap-1">
                    {guardando ? <Loader2 className="animate-spin" size={12} /> : (editandoId !== null ? <Check size={12} /> : <Plus size={12} />)}
                    {editandoId !== null ? 'Guardar' : 'Crear'}
                  </button>
                  {editandoId !== null && (
                    <button onClick={() => { setEditandoId(null); setNombre(''); setTipo('asentamiento'); }}
                      className="px-2 py-1.5 bg-slate-100 hover:bg-slate-200 rounded-lg text-xs">Cancelar</button>
                  )}
                </div>
                <div className="space-y-1 max-h-64 overflow-y-auto">
                  {zonas.length === 0 ? (
                    <p className="text-xs text-slate-400 italic">Sin zonas en este distrito.</p>
                  ) : zonas.map(z => (
                    <div key={z.id} className="flex items-center gap-2 p-2 bg-slate-50 rounded-lg">
                      <span className={`w-2 h-2 rounded-full ${z.estado_activo ? 'bg-emerald-500' : 'bg-slate-300'}`} />
                      <span className="text-xs font-semibold text-slate-700 flex-1">{z.nombre}</span>
                      <span className="text-[10px] text-slate-400 capitalize">{z.tipo}</span>
                      <button onClick={() => { setEditandoId(z.id); setNombre(z.nombre); setTipo(z.tipo); }}
                        className="p-1 text-slate-500 hover:text-slate-700" title="Editar"><Pencil size={12} /></button>
                      <button onClick={() => toggleActiva(z)}
                        className="text-[10px] px-2 py-0.5 rounded-full bg-slate-200 hover:bg-slate-300 text-slate-600">
                        {z.estado_activo ? 'Desactivar' : 'Activar'}
                      </button>
                    </div>
                  ))}
                </div>
              </div>

              {/* Asignación de comedores */}
              <div className="border border-slate-200 rounded-xl p-4">
                <p className="text-sm font-bold text-slate-700 mb-2 flex items-center gap-1">
                  <Store size={14} className="text-emerald-600" /> Comedores del distrito
                </p>
                <div className="space-y-2 max-h-72 overflow-y-auto">
                  {comedores.length === 0 ? (
                    <p className="text-xs text-slate-400 italic">Sin comedores en este distrito.</p>
                  ) : comedores.map(c => (
                    <div key={c.id} className="flex items-center gap-2">
                      <span className="text-xs text-slate-700 flex-1 truncate" title={c.nombre}>{c.nombre}</span>
                      <select value={c.zona_id ?? ''}
                        onChange={(e) => asignar(c.id, e.target.value)}
                        className="px-2 py-1 border border-slate-300 rounded-lg text-xs bg-white max-w-[160px]">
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
        </div>
      </div>
    </div>
  );
};